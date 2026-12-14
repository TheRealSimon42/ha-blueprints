"""Harness: startet ein echtes Home Assistant in Docker und steuert es per API.

Nur Standardbibliothek (Python >= 3.9) plus die Docker-CLI. Die HA-Konfiguration
liegt in `tests/.ha-config/` (gitignored), weil Colima nur das Home-Verzeichnis
in Container einhängt.

Parallele Läufe: `BPTEST_CONTAINER` (Standard `blueprint-test`) und `BPTEST_PORT`
(Standard 18126) setzen. Bei einem anderen Containernamen liegt die Konfiguration in
`tests/.ha-config-<name>/`, damit sich gleichzeitige Läufe nicht überschreiben.

Sicherheitsregeln:
- Es wird ausschliesslich der eine Container mit dem Namen aus `BPTEST_CONTAINER`
  (Standard `blueprint-test`) angelegt und entfernt.
- Das Passwort des Test-Benutzers wird zufällig erzeugt, nie ausgegeben und nie
  gespeichert; der Zugriff läuft über ein langlebiges Token, das nur im Speicher bleibt.
"""

from __future__ import annotations

import base64
import json
import os
import re
import secrets
import shutil
import socket
import struct
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

REPO = Path(__file__).resolve().parent.parent
DEFAULT_CONTAINER = "blueprint-test"
# Nur dieser eine Container wird je angelegt und entfernt. Eigener Name je Lauf erlaubt
# parallele Läufe (z. B. mehrere Agenten); Docker-Namensregeln gelten.
CONTAINER = os.environ.get("BPTEST_CONTAINER", "").strip() or DEFAULT_CONTAINER
if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", CONTAINER):
    raise SystemExit("BPTEST_CONTAINER=%r ist kein gültiger Containername" % CONTAINER)
# Eigener Config-Ordner je Container, damit gleichzeitige Läufe sich nicht überschreiben.
CONFIG_DIR = REPO / "tests" / (".ha-config" if CONTAINER == DEFAULT_CONTAINER else ".ha-config-" + CONTAINER)
IMAGE = os.environ.get("BPTEST_IMAGE", "ghcr.io/home-assistant/home-assistant:stable")
PORT = int(os.environ.get("BPTEST_PORT", "18126"))
HOST = "127.0.0.1"
RIGS = 128  # Anzahl vorbereiteter, voneinander unabhängiger Prüfstände (Rigs)


class HAError(RuntimeError):
    pass


def slug(text: str) -> str:
    """Vereinfachtes slugify für Test-Namen (nur Buchstaben, Ziffern, Unterstrich)."""
    return re.sub(r"[^a-z0-9]+", "_", text.lower()).strip("_")


# --------------------------------------------------------------------------
# Minimaler WebSocket-Client (nur Text-Frames, genug für die HA-API)
# --------------------------------------------------------------------------
class WSClient:
    def __init__(self, token: str, on_event=None):
        self._sock = socket.create_connection((HOST, PORT), timeout=15)
        key = base64.b64encode(os.urandom(16)).decode()
        self._sock.sendall(
            (
                "GET /api/websocket HTTP/1.1\r\nHost: %s:%d\r\nUpgrade: websocket\r\n"
                "Connection: Upgrade\r\nSec-WebSocket-Key: %s\r\n"
                "Sec-WebSocket-Version: 13\r\n\r\n" % (HOST, PORT, key)
            ).encode()
        )
        head = b""
        while b"\r\n\r\n" not in head:
            chunk = self._sock.recv(4096)
            if not chunk:
                raise HAError("WebSocket-Handshake abgebrochen")
            head += chunk
        header, _, rest = head.partition(b"\r\n\r\n")
        if b" 101 " not in header.split(b"\r\n")[0]:
            raise HAError("WebSocket-Handshake abgelehnt: %r" % header[:80])
        self._buf = rest
        self._sock.settimeout(None)
        self._send_lock = threading.Lock()
        self._id = 0
        self._id_lock = threading.Lock()
        self._pending: Dict[int, Tuple[threading.Event, list]] = {}
        self._handlers: Dict[int, Any] = {}
        self._closed = False
        msg = self._recv_message()
        if msg.get("type") != "auth_required":
            raise HAError("Unerwartete WebSocket-Begrüßung: %r" % msg)
        self._send({"type": "auth", "access_token": token})
        msg = self._recv_message()
        if msg.get("type") != "auth_ok":
            raise HAError("WebSocket-Authentifizierung fehlgeschlagen")
        self._thread = threading.Thread(target=self._reader, daemon=True)
        self._thread.start()

    # -- Frames ------------------------------------------------------------
    def _read_exact(self, n: int) -> bytes:
        while len(self._buf) < n:
            chunk = self._sock.recv(65536)
            if not chunk:
                raise HAError("WebSocket geschlossen")
            self._buf += chunk
        out, self._buf = self._buf[:n], self._buf[n:]
        return out

    def _send_frame(self, opcode: int, payload: bytes) -> None:
        header = bytearray([0x80 | opcode])
        n = len(payload)
        if n < 126:
            header.append(0x80 | n)
        elif n < 65536:
            header.append(0x80 | 126)
            header += struct.pack(">H", n)
        else:
            header.append(0x80 | 127)
            header += struct.pack(">Q", n)
        mask = os.urandom(4)
        header += mask
        masked = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
        with self._send_lock:
            self._sock.sendall(bytes(header) + masked)

    def _send(self, obj: dict) -> None:
        self._send_frame(0x1, json.dumps(obj).encode())

    def _recv_message(self) -> dict:
        data = b""
        while True:
            b1, b2 = self._read_exact(2)
            fin, opcode = b1 & 0x80, b1 & 0x0F
            length = b2 & 0x7F
            if length == 126:
                length = struct.unpack(">H", self._read_exact(2))[0]
            elif length == 127:
                length = struct.unpack(">Q", self._read_exact(8))[0]
            payload = self._read_exact(length)
            if opcode == 0x9:  # Ping
                self._send_frame(0xA, payload)
                continue
            if opcode == 0x8:
                raise HAError("WebSocket vom Server geschlossen")
            data += payload
            if fin:
                return json.loads(data.decode())

    def _reader(self) -> None:
        try:
            while True:
                msg = self._recv_message()
                mid = msg.get("id")
                if msg.get("type") == "event" and mid in self._handlers:
                    self._handlers[mid](msg["event"])
                elif mid in self._pending:
                    ev, box = self._pending[mid]
                    box.append(msg)
                    ev.set()
        except Exception:  # noqa: BLE001 - Verbindung weg, wartende Aufrufe wecken
            self._closed = True
            for ev, box in list(self._pending.values()):
                box.append({"success": False, "error": {"message": "WebSocket geschlossen"}})
                ev.set()

    # -- API ---------------------------------------------------------------
    def call(self, payload: dict, timeout: float = 30) -> Any:
        if self._closed:
            raise HAError("WebSocket ist geschlossen")
        ev, box = threading.Event(), []
        # Vergabe der ID und Senden unter einer Sperre: HA verlangt steigende IDs, parallele
        # Fälle dürfen sich dazwischen nicht überholen
        with self._id_lock:
            self._id += 1
            mid = self._id
            self._pending[mid] = (ev, box)
            self._send(dict(payload, id=mid))
        if not ev.wait(timeout):
            raise HAError("WebSocket-Timeout bei %s" % payload.get("type"))
        msg = box[0]
        if not msg.get("success", True):
            raise HAError("WebSocket-Fehler bei %s: %s" % (payload.get("type"), msg.get("error")))
        return msg.get("result")

    def subscribe_command(self, payload: dict, handler) -> None:
        """Abo mit beliebigem Befehl (z. B. mobile_app/push_notification_channel)."""
        ev, box = threading.Event(), []
        with self._id_lock:
            self._id += 1
            mid = self._id
            self._handlers[mid] = handler
            self._pending[mid] = (ev, box)
            self._send(dict(payload, id=mid))
        if not ev.wait(15):
            raise HAError("%s ohne Antwort" % payload.get("type"))
        if not box[0].get("success", True):
            raise HAError("%s abgelehnt: %s" % (payload.get("type"), box[0].get("error")))

    def subscribe(self, event_type: str, handler) -> None:
        ev, box = threading.Event(), []
        with self._id_lock:
            self._id += 1
            mid = self._id
            self._handlers[mid] = handler
            self._pending[mid] = (ev, box)
            self._send({"id": mid, "type": "subscribe_events", "event_type": event_type})
        if not ev.wait(15):
            raise HAError("subscribe_events ohne Antwort")

    def close(self) -> None:
        try:
            self._sock.close()
        except OSError:
            pass


# --------------------------------------------------------------------------
# Konfiguration der Testinstanz
# --------------------------------------------------------------------------
def build_configuration() -> str:
    """configuration.yaml mit RIGS voneinander unabhängigen Prüfständen.

    Pro Rig (i): Rollladen `cover.c<i>` (Template-Cover, Position hängt an
    `input_number.pos_<i>`), Helfer für Nachtmodus, Beschattungs-/Sonnenheiz-Status,
    Pausieren, Bewegungs-Tagesmerker und Morgens-Uhrzeit (normal und an freien Tagen). Fenster, Wetter, Temperatur und `sun.sun` setzen
    die Tests per `POST /api/states` (kein Integrations-Eigentümer, nichts überschreibt sie).
    """
    lines = [
        "homeassistant:",
        "  name: Blueprint Test",
        "  latitude: 52.52",
        "  longitude: 13.405",
        "  elevation: 34",
        "  unit_system: metric",
        "  time_zone: Europe/Berlin",
        "  currency: EUR",
        "  country: DE",
        "logger:",
        "  default: warning",
        "http:",
        "api:",
        "config:",
        "websocket_api:",
        "onboarding:",
        "scene:",
        "mobile_app:",  # Benachrichtigungs-Geräte (Registrierung per API, bringt person: mit)
        "automation: !include automations.yaml",
    ]
    rig_range = range(1, RIGS + 1)
    lines.append("input_boolean:")
    for i in rig_range:
        for kind in ("night", "shade", "heat", "pause", "motion_done"):
            lines.append("  %s_%d:" % (kind, i))
    lines.append("input_text:")
    for i in rig_range:
        lines += ["  motion_done_text_%d:" % i, "    max: 32"]
    lines.append("input_number:")
    for i in rig_range:
        lines += ["  pos_%d:" % i, "    min: 0", "    max: 100", "    step: 1", "    initial: 0"]
    lines.append("input_datetime:")
    for i in rig_range:
        lines += ["  morning_%d:" % i, "    has_time: true", "    has_date: false"]
        lines += ["  morning_we_%d:" % i, "    has_time: true", "    has_date: false"]
    lines.append("template:")
    lines.append("  - cover:")
    for i in rig_range:
        lines += [
            "      - name: c%d" % i,
            "        unique_id: c%d" % i,
            "        position: \"{{ states('input_number.pos_%d') | int(0) }}\"" % i,
            "        open_cover:",
            "          - action: input_number.set_value",
            "            target: {entity_id: input_number.pos_%d}" % i,
            "            data: {value: 100}",
            "        close_cover:",
            "          - action: input_number.set_value",
            "            target: {entity_id: input_number.pos_%d}" % i,
            "            data: {value: 0}",
            "        set_cover_position:",
            "          - action: input_number.set_value",
            "            target: {entity_id: input_number.pos_%d}" % i,
            '            data: {value: "{{ position }}"}',
        ]
    return "\n".join(lines) + "\n"


# --------------------------------------------------------------------------
class HomeAssistant:
    def __init__(self, blueprint_text: str):
        self.blueprint_text = blueprint_text
        self.token: Optional[str] = None
        self.ws: Optional[WSClient] = None
        self.log_path = CONFIG_DIR / "home-assistant.log"
        self._events: List[Tuple[float, str, str, Optional[float]]] = []
        self._cover_calls: List[Tuple[float, str, str]] = []
        self._pushes: List[Tuple[float, str, dict]] = []
        self._ev_lock = threading.Lock()
        self._install_lock = threading.Lock()
        self.clock_offset = 0.0  # HA-Zeit minus Host-Zeit

    # -- Docker ------------------------------------------------------------
    @staticmethod
    def _docker(*args: str, check: bool = True) -> subprocess.CompletedProcess:
        return subprocess.run(["docker", *args], capture_output=True, text=True, check=check)

    def remove_container(self) -> None:
        self._docker("rm", "-f", CONTAINER, check=False)  # einziger Löschbefehl des Harness

    def start(self) -> None:
        self.remove_container()
        try:
            socket.create_connection((HOST, PORT), timeout=1).close()
        except OSError:
            pass
        else:
            raise HAError(
                "Port %d ist belegt (nicht von diesem Test). Anderen Port wählen: BPTEST_PORT=..." % PORT
            )
        # Das Verzeichnis selbst bleibt bestehen (Colima hängt es per Bind-Mount ein; ein
        # neu angelegtes Verzeichnis gleichen Namens sah der Container als "nicht vorhanden").
        CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        for child in CONFIG_DIR.iterdir():
            shutil.rmtree(child) if child.is_dir() else child.unlink()
        (CONFIG_DIR / "blueprints" / "automation" / "bptest").mkdir(parents=True)
        (CONFIG_DIR / "configuration.yaml").write_text(build_configuration())
        (CONFIG_DIR / "automations.yaml").write_text("[]\n")
        (CONFIG_DIR / "blueprints" / "automation" / "bptest" / "cover.yaml").write_text(self.blueprint_text)
        res = self._docker(
            "run", "-d", "--name", CONTAINER, "-p", "%d:8123" % PORT,
            "-v", "%s:/config" % CONFIG_DIR, "-e", "TZ=Europe/Berlin", IMAGE,
            check=False,
        )  # fmt: skip
        if res.returncode != 0:
            raise HAError("docker run fehlgeschlagen: %s" % res.stderr.strip())
        self._wait_http()
        self._onboard()
        self._wait_running()
        self.ws = WSClient(self.token)
        self.ws.subscribe("state_changed", self._on_state_changed)
        self.ws.subscribe("call_service", self._on_call_service)
        offset = self.utc_now() - time.time()
        self.clock_offset = offset

    def stop(self, keep: bool = False) -> None:
        if self.ws:
            self.ws.close()
        if keep:
            return
        self.remove_container()
        # Temporäre Konfiguration aufräumen (sonst findet `yamllint .` die generierten Dateien)
        if CONFIG_DIR.exists():
            for child in CONFIG_DIR.iterdir():
                shutil.rmtree(child, ignore_errors=True) if child.is_dir() else child.unlink()

    # -- Start-Ablauf --------------------------------------------------------
    def _wait_http(self, timeout: float = 180) -> None:
        end = time.time() + timeout
        while time.time() < end:
            try:
                urllib.request.urlopen("http://%s:%d/api/onboarding" % (HOST, PORT), timeout=3).read()
                return
            except Exception:  # noqa: BLE001
                running = self._docker("inspect", "-f", "{{.State.Running}}", CONTAINER, check=False).stdout.strip()
                if running != "true":
                    tail = self._docker("logs", "--tail", "15", CONTAINER, check=False)
                    raise HAError("Container beendet sich beim Start:\n" + (tail.stdout + tail.stderr)[-1500:])
                time.sleep(1)
        raise HAError("Home Assistant startet nicht (Log: docker logs %s)" % CONTAINER)

    def _raw(self, method: str, path: str, body=None, token: Optional[str] = None, form: Optional[str] = None):
        headers = {}
        data = None
        if form is not None:
            data = form.encode()
            headers["Content-Type"] = "application/x-www-form-urlencoded"
        elif body is not None:
            data = json.dumps(body).encode()
            headers["Content-Type"] = "application/json"
        if token:
            headers["Authorization"] = "Bearer " + token
        req = urllib.request.Request("http://%s:%d%s" % (HOST, PORT, path), data=data, method=method, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=40) as resp:
                return resp.status, resp.read().decode()
        except urllib.error.HTTPError as err:
            return err.code, err.read().decode()

    def _onboard(self) -> None:
        client_id = "http://%s:%d/" % (HOST, PORT)
        password = secrets.token_urlsafe(24)  # nur im Speicher, wird nie ausgegeben
        status, body = self._raw(
            "POST", "/api/onboarding/users",
            {"client_id": client_id, "name": "Test", "username": "bptest", "password": password, "language": "de"},
        )  # fmt: skip
        if status != 200:
            raise HAError("Onboarding (Benutzer) fehlgeschlagen: HTTP %d" % status)
        code = json.loads(body)["auth_code"]
        status, body = self._raw(
            "POST", "/auth/token",
            form=urllib.parse.urlencode({"grant_type": "authorization_code", "code": code, "client_id": client_id}),
        )  # fmt: skip
        if status != 200:
            raise HAError("Token-Abruf fehlgeschlagen: HTTP %d" % status)
        short = json.loads(body)["access_token"]
        for step in ("core_config", "analytics"):
            self._raw("POST", "/api/onboarding/" + step, {}, short)
        self._raw("POST", "/api/onboarding/integration", {"client_id": client_id, "redirect_uri": client_id + "?auth_callback=1"}, short)
        # Das kurzlebige Token (30 Min.) reicht für einen Lauf mit echten 5-Minuten-Ticks
        # nicht sicher: ein langlebiges Token (1 Tag) über die WebSocket-API holen.
        tmp = WSClient(short)
        try:
            self.token = tmp.call({"type": "auth/long_lived_access_token", "client_name": "bptest", "lifespan": 1})
        finally:
            tmp.close()

    def _wait_running(self, timeout: float = 120) -> None:
        end = time.time() + timeout
        while time.time() < end:
            try:
                if self.rest("GET", "/api/config").get("state") == "RUNNING" and self.try_state("cover.c%d" % RIGS):
                    return
            except HAError:
                pass
            time.sleep(1)
        raise HAError("Home Assistant erreicht den Zustand RUNNING nicht")

    # -- REST --------------------------------------------------------------
    def rest(self, method: str, path: str, body=None):
        status, text = self._raw(method, path, body, self.token)
        if status >= 400:
            raise HAError("%s %s -> HTTP %d: %s" % (method, path, status, text[:300]))
        try:
            return json.loads(text) if text else None
        except ValueError:
            return text

    def try_state(self, entity_id: str) -> Optional[dict]:
        status, text = self._raw("GET", "/api/states/" + entity_id, token=self.token)
        return json.loads(text) if status == 200 else None

    def state(self, entity_id: str) -> str:
        st = self.try_state(entity_id)
        return st["state"] if st else "<fehlt>"

    def attr(self, entity_id: str, name: str):
        st = self.try_state(entity_id)
        return (st or {}).get("attributes", {}).get(name)

    def set_state(self, entity_id: str, state: str, attrs: Optional[dict] = None) -> None:
        self.rest("POST", "/api/states/" + entity_id, {"state": state, "attributes": attrs or {}})

    def service(self, domain: str, service: str, data: Optional[dict] = None) -> None:
        self.rest("POST", "/api/services/%s/%s" % (domain, service), data or {})

    def fire_event(self, event_type: str, data: Optional[dict] = None) -> None:
        self.rest("POST", "/api/events/" + event_type, data or {})

    def template(self, tpl: str) -> str:
        status, text = self._raw("POST", "/api/template", {"template": tpl}, self.token)
        if status != 200:
            raise HAError("Template-Fehler: %s" % text[:200])
        return text

    def utc_now(self) -> float:
        return float(self.template("{{ utcnow().timestamp() }}"))

    def ha_now(self) -> float:
        return time.time() + self.clock_offset

    # -- Automationen --------------------------------------------------------
    def install_automation(self, auto_id: str, alias: str, inputs: dict) -> str:
        cfg = {"alias": alias, "description": "", "use_blueprint": {"path": "bptest/cover.yaml", "input": inputs}}
        with self._install_lock:  # die Konfigurations-API schreibt automations.yaml: seriell halten
            self.rest("POST", "/api/config/automation/config/" + auto_id, cfg)
        entity = "automation." + alias
        end = time.time() + 20
        while time.time() < end:
            if self.state(entity) == "on":
                break
            time.sleep(0.2)
        return entity

    def remove_automation(self, auto_id: str, entity: Optional[str] = None) -> None:
        try:
            with self._install_lock:
                self.rest("DELETE", "/api/config/automation/config/" + auto_id)
        except HAError:
            return
        if entity:
            end = time.time() + 20
            while time.time() < end:
                if self.state(entity) in ("<fehlt>", "unavailable"):
                    break
                time.sleep(0.2)

    # -- Benachrichtigungs-Geräte (mobile_app) -----------------------------------
    def register_phone(self, device_name: str) -> Tuple[str, str, str]:
        """Registriert ein Companion-App-Gerät wie die App selbst (REST-API von mobile_app).

        Liefert (device_id, webhook_id, device_tracker-Entität). Mit `push_websocket_channel` legt HA
        den Dienst notify.mobile_app_<name> an und stellt über den lokalen Push-Kanal zu, den der
        Test wie die App abonniert: Was dort ankommt, steht in `pushes_since`.
        """
        reg = self.rest(
            "POST", "/api/mobile_app/registrations",
            {"app_id": "io.bptest", "app_name": "bptest", "app_version": "1", "device_name": device_name,
             "manufacturer": "bptest", "model": "phone", "os_name": "test", "os_version": "1",
             "supports_encryption": False, "app_data": {"push_websocket_channel": True}},
        )  # fmt: skip
        webhook_id = reg["webhook_id"]
        end = time.time() + 30
        while time.time() < end:
            devices = self.ws.call({"type": "config/device_registry/list"})
            dev = [d for d in devices if d.get("name") == device_name]
            if dev:
                entities = self.ws.call({"type": "config/entity_registry/list"})
                trackers = [
                    e["entity_id"] for e in entities
                    if e.get("device_id") == dev[0]["id"] and e["entity_id"].startswith("device_tracker.")
                ]  # fmt: skip
                services = self.rest("GET", "/api/services")
                notify = [s for s in services if s["domain"] == "notify"]
                has_service = notify and ("mobile_app_" + slug(device_name)) in notify[0]["services"]
                if trackers and has_service:
                    self._detach_from_persons(trackers[0])

                    def on_push(event: dict, name: str = device_name) -> None:
                        with self._ev_lock:
                            self._pushes.append((time.monotonic(), name, event))

                    self.ws.subscribe_command(
                        {"type": "mobile_app/push_notification_channel", "webhook_id": webhook_id}, on_push
                    )
                    return dev[0]["id"], webhook_id, trackers[0]
            time.sleep(0.3)
        raise HAError("mobile_app-Gerät %r nicht vollständig eingerichtet" % device_name)

    def _detach_from_persons(self, tracker: str) -> None:
        """mobile_app hängt den Tracker an die Person des registrierenden Benutzers (hier: der eine
        Testbenutzer für alle Fälle). Die Fälle legen ihre Personen selbst an, deshalb wieder lösen."""
        with self._install_lock:
            for person in self.ws.call({"type": "person/list"})["storage"]:
                if tracker in person.get("device_trackers", []):
                    self.ws.call({
                        "type": "person/update", "person_id": person["id"], "name": person["name"],
                        "user_id": person.get("user_id"), "picture": person.get("picture"),
                        "device_trackers": [d for d in person["device_trackers"] if d != tracker],
                    })  # fmt: skip

    def set_phone_location(self, webhook_id: str, location_name: str) -> None:
        """Standort wie die App melden ("home" / "not_home")."""
        self._raw(
            "POST", "/api/webhook/" + webhook_id,
            {"type": "update_location", "data": {"gps": [52.52, 13.405], "gps_accuracy": 10, "location_name": location_name}},
        )  # fmt: skip

    def create_person(self, name: str, device_trackers: List[str]) -> str:
        res = self.ws.call({"type": "person/create", "name": name, "device_trackers": device_trackers})
        return "person." + slug(res["name"])

    # -- Ereignisprotokoll -----------------------------------------------------
    def _on_state_changed(self, event: dict) -> None:
        data = event.get("data", {})
        new = data.get("new_state")
        if not new:
            return
        pos = new.get("attributes", {}).get("current_position")
        with self._ev_lock:
            self._events.append((time.monotonic(), data["entity_id"], new["state"], pos))

    def _on_call_service(self, event: dict) -> None:
        data = event.get("data", {})
        if data.get("domain") != "cover":
            return
        targets = data.get("service_data", {}).get("entity_id", [])
        with self._ev_lock:
            for entity_id in [targets] if isinstance(targets, str) else targets:
                self._cover_calls.append((time.monotonic(), entity_id, data["service"]))

    def cover_calls_since(self, t0: float, entity_id: str) -> List[str]:
        """Fahrbefehle an einen Rollladen, auch solche ohne Positionsänderung."""
        with self._ev_lock:
            return [s for (t, e, s) in self._cover_calls if e == entity_id and t >= t0]

    def pushes_since(self, t0: float) -> List[Tuple[str, dict]]:
        """Am Gerät angekommene Benachrichtigungen (Gerätename, Inhalt) seit t0."""
        with self._ev_lock:
            return [(n, d) for (t, n, d) in self._pushes if t >= t0]

    def events_since(self, t0: float, entity_id: str) -> List[Tuple[float, Optional[float]]]:
        with self._ev_lock:
            return [(t, p) for (t, e, s, p) in self._events if e == entity_id and t >= t0]

    def states_since(self, t0: float, entity_id: str) -> List[str]:
        """Zustandsübergänge (neue Zustände) einer Entität seit t0."""
        with self._ev_lock:
            return [s for (t, e, s, _p) in self._events if e == entity_id and t >= t0]

    # -- Traces ------------------------------------------------------------------
    def trace_report(self, auto_id: str, limit: int = 8) -> str:
        """Kompakter Ablauf der letzten Läufe (Trigger, gewählte Zweige, Fehler)."""
        try:
            runs = self.ws.call({"type": "trace/list", "domain": "automation", "item_id": auto_id})
        except HAError as err:
            return "(Trace nicht lesbar: %s)" % err
        out = []
        for run in runs[-limit:]:
            try:
                full = self.ws.call(
                    {"type": "trace/get", "domain": "automation", "item_id": auto_id, "run_id": run["run_id"]}
                )
            except HAError:
                continue
            trig = full.get("trigger", "?")
            line = "  Lauf %s  Trigger: %s  Ende: %s" % (run["timestamp"]["start"][11:23], trig, run.get("state"))
            if full.get("error"):
                line += "  FEHLER: %s" % full["error"]
            out.append(line)
            steps = []
            for path, items in full.get("trace", {}).items():
                for it in items:
                    steps.append((it.get("timestamp", ""), path, it))
            for ts, path, it in sorted(steps, key=lambda s: s[0]):
                if not path.startswith("action/"):
                    continue
                res = it.get("result")
                extra = ""
                if res:
                    keys = {k: v for k, v in res.items() if k in ("choice", "result", "params", "running_script")}
                    if "params" in keys:
                        keys["params"] = {k: v for k, v in keys["params"].items() if k in ("domain", "service", "service_data")}
                    extra = "  " + json.dumps(keys, ensure_ascii=False)[:200]
                if it.get("error"):
                    extra += "  FEHLER: %s" % it["error"]
                out.append("    %s%s" % (path, extra))
        return "\n".join(out) if out else "(keine Läufe)"

    # -- Log -------------------------------------------------------------------------
    def log_mark(self) -> int:
        try:
            return self.log_path.stat().st_size
        except OSError:
            return 0

    def log_problems_since(self, mark: int) -> List[str]:
        time.sleep(2.0)  # HA schreibt das Log asynchron
        try:
            with open(self.log_path, "rb") as fh:
                fh.seek(mark)
                text = fh.read().decode(errors="replace")
        except OSError:
            return []
        return [ln for ln in text.splitlines() if " WARNING " in ln or " ERROR " in ln or " CRITICAL " in ln]

#!/usr/bin/env python3
"""Verhaltenstest für die Rollladensteuerung V2 gegen ein echtes Home Assistant.

Aufruf:  python3 tests/cover_behaviour_test.py [--blueprint DATEI] [--real-ticks]
                                               [-k TEIL] [--list] [--keep] [--mutate NAME]

Jeder Fall legt aus dem Blueprint eine Automation mit Test-Entitäten an, treibt Zustände
(Fenster, Nachtmodus, Sonne, Wind, Temperatur, Uhrzeit) und liest die Rollladen-Position.
Die Erwartung stammt aus docs/cover_automation_v2.md bzw. den Input-Beschreibungen des
Blueprints, nicht aus dem Code. Siehe tests/README.md.
"""

from __future__ import annotations

import argparse
import math
import os
import re
import sys
import threading
import time
import traceback
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from typing import Callable, Dict, List, Optional

sys.path.insert(0, str(Path(__file__).resolve().parent))
from ha_harness import CONTAINER, PORT, REPO, RIGS, HAError, HomeAssistant  # noqa: E402

DEFAULT_BLUEPRINT = REPO / "automations" / "cover_automation_v2.yaml"


class CaseFailure(AssertionError):
    pass


# --------------------------------------------------------------------------
# Referenzrechnung Beschattung (aus docs/cover_automation_v2.md, "Sichtfeld und Geometrie")
# --------------------------------------------------------------------------
def shading_target(
    elev: float, az: float, window_az: float = 180, depth: float = 1.0, sill: float = 0.9,
    height: float = 1.3, min_pos: int = 0, bottom: int = 0, top: int = 100,
) -> int:  # fmt: skip
    """Position, bei der die Sonne höchstens `depth` Meter in den Raum fällt."""
    diff = ((az - window_az + 180) % 360) - 180
    ray = depth * math.tan(math.radians(elev)) / max(math.cos(math.radians(diff)), 0.087)
    free = min(max((ray - sill) / height * 100, 0), 100)
    pos = int(math.floor(bottom + free * (top - bottom) / 100 + 0.5))
    return min(max(pos, min_pos), 100)


# Sonnenstand je Tick-Phase (global, weil es nur eine sun.sun gibt)
SUN_PHASES = [(50, 150), (50, 200)]


# --------------------------------------------------------------------------
# Tick-Gruppe: alle Fälle mit Beschattung/Sonnenheizen tickern gemeinsam
# --------------------------------------------------------------------------
class TickGroup:
    """Synchronisiert Fälle, die auf den 5-Minuten-Takt (shading_tick) warten.

    Standard ("schnell"): Der Tick-Trigger des Blueprints wird im Testexemplar durch ein
    Event ersetzt, das hier ausgelöst wird. Mit --real-ticks bleibt der echte
    time_pattern-Trigger erhalten und die Gruppe wartet auf die echte Minute :00/:05/...
    """

    def __init__(self, ha: HomeAssistant, real: bool):
        self.ha, self.real = ha, real
        self.cv = threading.Condition()
        self.registered = self.arrived = self.generation = self.phase = 0

    def register(self) -> None:
        with self.cv:
            self.registered += 1

    def _fire(self) -> None:
        sun_el, sun_az = SUN_PHASES[min(self.phase, len(SUN_PHASES) - 1)]
        set_sun(self.ha, sun_el, sun_az)
        if self.real:
            now = self.ha.ha_now()
            nxt = (math.floor(now / 300) + 1) * 300
            time.sleep(max(0.0, nxt - now) + 2.0)
        else:
            for tick in ("shading_tick", "solar_heating_tick"):
                self.ha.fire_event("bp_test_tick", {"tick": tick})
        self.phase += 1

    def _maybe_fire(self) -> None:
        if self.registered > 0 and self.arrived >= self.registered:
            self.arrived = 0
            self._fire()
            self.generation += 1
            self.cv.notify_all()

    def tick(self, timeout: float = 1500) -> None:
        with self.cv:
            gen = self.generation
            self.arrived += 1
            self._maybe_fire()
            end = time.time() + timeout
            while self.generation == gen:
                if not self.cv.wait(max(0.1, end - time.time())) and time.time() > end:
                    raise CaseFailure("Tick-Gruppe: Zeitüberschreitung beim Warten auf die anderen Fälle")

    def leave(self) -> None:
        with self.cv:
            self.registered -= 1
            self._maybe_fire()


def set_sun(ha: HomeAssistant, elevation: float, azimuth: float) -> None:
    ha.set_state(
        "sun.sun", "above_horizon",
        {"elevation": elevation, "azimuth": azimuth, "next_rising": "2099-01-01T05:00:00+00:00",
         "next_setting": "2099-01-01T20:00:00+00:00", "friendly_name": "Sun"},
    )  # fmt: skip


# --------------------------------------------------------------------------
# Kontext pro Fall (ein eigener Prüfstand/Rig)
# --------------------------------------------------------------------------
class Ctx:
    def __init__(self, ha: HomeAssistant, name: str, idx: int, group: TickGroup):
        self.ha, self.name, self.idx, self.group = ha, name, idx, group
        i = idx
        self.cover = "cover.c%d" % i
        self.pos_helper = "input_number.pos_%d" % i
        self.night = "input_boolean.night_%d" % i
        self.shade = "input_boolean.shade_%d" % i
        self.heat = "input_boolean.heat_%d" % i
        self.morning = "input_datetime.morning_%d" % i
        self.morning_we = "input_datetime.morning_we_%d" % i  # Uhrzeit an freien Tagen
        self.workday = "binary_sensor.workday_%d" % i  # Arbeitstag-Sensor (an = Arbeitstag)
        self.win = "binary_sensor.win_%d" % i  # binärer Kontakt (on/off)
        self.win3 = "sensor.win3_%d" % i  # Drei-Zustands-Sensor (open/tilted/closed)
        self.weather = "weather.w_%d" % i
        self.lux = "sensor.lux_%d" % i
        self.temp = "sensor.temp_%d" % i
        self.frost = "sensor.frost_%d" % i
        self.smoke = "binary_sensor.smoke_%d" % i
        self.pause = "input_boolean.pause_%d" % i
        self.motion = "binary_sensor.motion_%d" % i
        self.motion_done = "input_boolean.motion_done_%d" % i
        self.motion_done_text = "input_text.motion_done_text_%d" % i
        self.auto_id = "bptest_%s" % name
        self.auto_entity = "automation.t_%s" % name
        self.t0 = time.monotonic()
        self.installed = False

    # -- Aufbau ------------------------------------------------------------------
    def install(self, **inputs) -> None:
        data = {"cover": self.cover}
        data.update(inputs)
        self.ha.install_automation(self.auto_id, "t_%s" % self.name, data)
        self.installed = True
        state = self.ha.state(self.auto_entity)
        if state != "on":
            raise CaseFailure(
                "Automation wurde nicht aktiv (Zustand %r). Blueprint ungültig oder Eingaben abgelehnt?" % state
            )
        self.t0 = time.monotonic()

    def cleanup(self) -> None:
        if self.installed:
            self.ha.remove_automation(self.auto_id)

    def set_cover(self, position: int) -> None:
        self.ha.service("input_number", "set_value", {"entity_id": self.pos_helper, "value": position})
        self._wait(lambda: self.position() == position, 5, "Rollladen auf %d setzen" % position)

    def virtual(self, entity_id: str, state: str, attrs: Optional[dict] = None) -> None:
        self.ha.set_state(entity_id, state, attrs)

    def turn_on(self, entity_id: str) -> None:
        self.ha.service("homeassistant", "turn_on", {"entity_id": entity_id})

    def turn_off(self, entity_id: str) -> None:
        self.ha.service("homeassistant", "turn_off", {"entity_id": entity_id})

    def wall_time(self, offset_seconds: int) -> str:
        return self.ha.template("{{ (now() + timedelta(seconds=%d)).strftime('%%H:%%M:%%S') }}" % offset_seconds).strip()

    def set_morning(self, offset_seconds: int, entity_id: Optional[str] = None) -> None:
        self.ha.service(
            "input_datetime", "set_datetime", {"entity_id": entity_id or self.morning, "time": self.wall_time(offset_seconds)}
        )

    def avoid_midnight(self) -> None:
        """Uhrzeit-Fälle nicht über die Tagesgrenze rechnen (today_at-Vergleich)."""
        hms = self.ha.template("{{ now().strftime('%H:%M:%S') }}").strip()
        if hms >= "23:58:30" or hms <= "00:02:00":
            time.sleep(150)

    def tick(self) -> None:
        self.group.tick()
        self.t0 = time.monotonic()

    # -- Lesen -----------------------------------------------------------------------
    def position(self) -> Optional[int]:
        p = self.ha.attr(self.cover, "current_position")
        return None if p is None else int(p)

    def timeline(self) -> str:
        events = self.ha.events_since(self.t0 - 1, self.cover)
        if not events:
            return "  (keine Positionsänderung seit Start)"
        return "\n".join("  %+6.1fs  Position %s" % (t - self.t0, p) for t, p in events)

    def _fail(self, msg: str) -> None:
        raise CaseFailure("%s\n  Position jetzt: %s\n%s" % (msg, self.position(), self.timeline()))

    def _wait(self, cond: Callable[[], bool], timeout: float, what: str, hold: float = 0.0) -> None:
        end = time.time() + timeout
        while time.time() < end:
            if cond():
                break
            time.sleep(0.25)
        else:
            self._fail("Zeitüberschreitung (%.0fs): %s" % (timeout, what))
        hold_end = time.time() + hold
        while time.time() < hold_end:
            if not cond():
                self._fail("Zustand hielt nicht (%.1fs lang erwartet): %s" % (hold, what))
            time.sleep(0.25)

    # -- Prüfungen -------------------------------------------------------------------
    def expect_position(self, expected: int, timeout: float = 15, hold: float = 2.0, tol: int = 0) -> None:
        self._wait(
            lambda: self.position() is not None and abs(self.position() - expected) <= tol,
            timeout, "Rollladen-Position %d (±%d)" % (expected, tol), hold,
        )  # fmt: skip

    def expect_stays(self, expected: int, seconds: float = 5.0) -> None:
        """Position bleibt `seconds` lang unverändert (Negativprobe: es darf nichts passieren)."""
        if self.position() != expected:
            self._fail("Rollladen steht nicht auf der erwarteten Ausgangsposition %d" % expected)
        end = time.time() + seconds
        while time.time() < end:
            if self.position() != expected:
                self._fail("Rollladen bewegte sich, obwohl er auf %d bleiben sollte" % expected)
            time.sleep(0.25)

    def expect_never_above(self, limit: int, since: float) -> None:
        over = [(t, p) for (t, p) in self.ha.events_since(since, self.cover) if p is not None and p > limit]
        if over:
            self._fail("Rollladen fuhr über %d%% (zu weit geöffnet), z.B. auf %s" % (limit, over[0][1]))

    def expect_state(self, entity_id: str, expected: str, timeout: float = 10, hold: float = 0.0) -> None:
        self._wait(lambda: self.ha.state(entity_id) == expected, timeout, "%s = %s" % (entity_id, expected), hold)

    def notifications(self) -> List[dict]:
        return self.ha.ws.call({"type": "persistent_notification/get"}) or []

    def now_marker(self) -> float:
        return time.monotonic()


# --------------------------------------------------------------------------
# Fälle
# --------------------------------------------------------------------------
class Case:
    def __init__(self, fn: Callable[[Ctx], None], serial: bool = False, ticks: bool = False, slow: bool = False):
        self.fn, self.serial, self.ticks, self.slow = fn, serial, ticks, slow
        self.name = fn.__name__.replace("case_", "")
        self.doc = (fn.__doc__ or "").strip().split("\n")[0]


CASES: List[Case] = []


def case(serial: bool = False, ticks: bool = False, slow: bool = False):
    def deco(fn):
        CASES.append(Case(fn, serial, ticks, slow))
        return fn

    return deco


# Bekannte Abweichungen zwischen Doku und Verhalten: Fall -> kurze Beschreibung.
# Der Fall bleibt scharf (Erwartung nach Doku); schlägt er fehl, zählt er als "bekannt"
# statt als Fehler, und ein unerwartetes Bestehen wird gemeldet (Liste pflegen).
KNOWN_DEVIATIONS: Dict[str, str] = {}


# ---- Nachtmodus -----------------------------------------------------------
@case()
def case_night_closes(t: Ctx) -> None:
    """Doku (Features): Nachtmodus schließt beim Einschalten des Helfers."""
    t.virtual(t.win, "off")
    t.set_cover(100)
    t.install(window_sensor=t.win, night_mode_boolean=t.night)
    t.turn_on(t.night)
    t.expect_position(0)


@case()
def case_night_target_position(t: Ctx) -> None:
    """Doku: Nachtmodus fährt wahlweise auf eine Nacht-Zielposition statt ganz zu."""
    t.virtual(t.win, "off")
    t.set_cover(100)
    t.install(window_sensor=t.win, night_mode_boolean=t.night, night_position=30)
    t.turn_on(t.night)
    t.expect_position(30)


@case()
def case_night_window_open(t: Ctx) -> None:
    """Doku: offene Fenster bekommen im Nachtmodus die Lüftungsposition (Standard 15 %)."""
    t.virtual(t.win, "on")
    t.set_cover(100)
    t.install(window_sensor=t.win, night_mode_boolean=t.night)
    t.turn_on(t.night)
    t.expect_position(15)


@case()
def case_night_window_tilted(t: Ctx) -> None:
    """Input-Beschreibung: bei gekipptem Fenster wird nachts die Kipp-Position (Standard 20 %) verwendet."""
    t.virtual(t.win3, "tilted")
    t.set_cover(100)
    t.install(window_sensor=t.win3, night_mode_boolean=t.night)
    t.turn_on(t.night)
    t.expect_position(20)


@case()
def case_night_window_opened_at_night(t: Ctx) -> None:
    """Doku (Prioritäten): nachts wird beim Fensteröffnen nur bis zur Lüftungsposition geöffnet."""
    t.virtual(t.win, "off")
    t.set_cover(0)
    t.turn_on(t.night)
    t.install(window_sensor=t.win, night_mode_boolean=t.night)
    mark = t.now_marker()
    t.virtual(t.win, "on")
    t.expect_position(15)
    t.virtual(t.win, "off")
    t.expect_position(0)
    t.expect_never_above(15, mark)


# ---- Nacht-Zielposition nur abwärts (#65) --------------------------------------------
def _night_down_only(t: Ctx, **extra) -> None:
    t.install(night_mode_boolean=t.night, night_position=30, night_position_down_only=True, **extra)


def _expect_no_night_command(t: Ctx, mark: float, position: int) -> None:
    t.expect_stays(position, 4)
    _expect_calls(t, t.ha.cover_calls_since(mark, t.cover), [])
    if "FEHLER" in t.ha.trace_report(t.auto_id):
        t._fail("Fehler im Trace beim Prüfen der Nacht-Zielposition")


@case()
def case_night_down_only_default(t: Ctx) -> None:
    """Ohne die Option öffnet der Nachtmodus wie bisher von 0 auf 30 %."""
    t.set_cover(0)
    t.install(night_mode_boolean=t.night, night_position=30)
    t.turn_on(t.night)
    t.expect_position(30)


@case()
def case_night_down_only_target(t: Ctx) -> None:
    """Nur abwärts fährt von 80 auf 30 %. Am Ziel und darunter bleibt auch der Fahrbefehl aus."""
    t.virtual(t.win3, "Closed")
    t.set_cover(80)
    _night_down_only(t, window_sensor=t.win3)
    t.turn_on(t.night)
    t.expect_position(30)
    for position in (30, 0):
        t.turn_off(t.night)
        t.set_cover(position)
        mark = t.now_marker()
        t.turn_on(t.night)
        _expect_no_night_command(t, mark, position)


@case()
def case_night_down_only_resume(t: Ctx) -> None:
    """Pause und Alarm enden nachts. Die Option verhindert das Hochfahren, die Notöffnung bleibt aktiv."""
    t.virtual(t.smoke, "off")
    t.set_cover(10)
    t.turn_on(t.pause)
    _night_down_only(t, pause_boolean=[t.pause], emergency_sensors=[t.smoke])
    t.turn_on(t.night)
    t.expect_stays(10, 2)
    mark = t.now_marker()
    t.turn_off(t.pause)
    _expect_no_night_command(t, mark, 10)
    t.virtual(t.smoke, "on")
    t.expect_position(100)
    t.set_cover(10)  # Testposition vor dem Alarm-Ende
    mark = t.now_marker()
    t.virtual(t.smoke, "off")
    _expect_no_night_command(t, mark, 10)


@case()
def case_night_down_only_ventilation(t: Ctx) -> None:
    """Die Lüftungsposition bleibt erreichbar. Beim Schließen öffnen beide Nachtpfade nicht weiter."""
    t.virtual(t.win, "off")
    t.turn_on(t.night)
    t.set_cover(0)
    _night_down_only(t, window_sensor=t.win)
    t.virtual(t.win, "on")
    t.expect_position(15)
    mark = t.now_marker()
    t.virtual(t.win, "off")
    _expect_no_night_command(t, mark, 15)


@case()
def case_night_down_only_tilted(t: Ctx) -> None:
    """Bei echter Kippmeldung und gewähltem Nachtziel bleibt der tiefer stehende Rollladen unten."""
    t.virtual(t.win3, "closed")
    t.turn_on(t.night)
    t.set_cover(0)
    _night_down_only(t, window_sensor=t.win3, night_position_when_tilted=True)
    mark = t.now_marker()
    t.virtual(t.win3, "tilted")
    _expect_no_night_command(t, mark, 0)


@case()
def case_night_down_only_open_door(t: Ctx) -> None:
    """Eine offene Tür kann nachts weiterhin bis 100 % öffnen, auch bei als Kippen gewertetem Öffnen."""
    t.virtual(t.win, "off")
    t.turn_on(t.night)
    t.set_cover(0)
    t.install(night_mode_boolean=t.night, window_sensor=t.win, night_position=100,
              treat_open_as_tilted=True, night_position_when_tilted=True, night_position_down_only=True)
    t.virtual(t.win, "on")
    t.expect_position(100)


# ---- Fenster-Interaktion / Rückfahren ---------------------------------------------
@case()
def case_window_open_close_restore(t: Ctx) -> None:
    """Doku: Öffnen -> ganz auf; nach dem Schließen zurück in die Ausgangsposition (hier 40 %)."""
    t.virtual(t.win, "off")
    t.set_cover(40)
    t.install(window_sensor=t.win)
    t.virtual(t.win, "on")
    t.expect_position(100)
    t.virtual(t.win, "off")
    t.expect_position(40)


@case()
def case_window_tilt_close_restore(t: Ctx) -> None:
    """Doku: Kippen -> Lüftungsposition (20 %); nach dem Schließen zurück auf 0 %."""
    t.virtual(t.win3, "closed")
    t.set_cover(0)
    t.install(window_sensor=t.win3)
    t.virtual(t.win3, "tilted")
    t.expect_position(20)
    t.virtual(t.win3, "closed")
    t.expect_position(0)


@case()
def case_window_open_day_night_then_close(t: Ctx) -> None:
    """patterns.md/Doku: Fenster tagsüber auf, Nachtmodus kommt, Fenster zu -> darf nachts NICHT öffnen."""
    t.virtual(t.win, "off")
    t.set_cover(100)
    t.install(window_sensor=t.win, night_mode_boolean=t.night)
    t.virtual(t.win, "on")
    t.expect_stays(100, 3)
    t.turn_on(t.night)
    t.expect_position(15)
    mark = t.now_marker()
    t.virtual(t.win, "off")
    t.expect_position(0)
    t.expect_never_above(15, mark)


# ---- Sturmschutz ----------------------------------------------------------------------
def _storm_setup(t: Ctx, window_state: str, cover_pos: int, **inputs) -> None:
    t.virtual(t.win, window_state)
    t.virtual(t.weather, "sunny", {"wind_speed": 10, "temperature": 15})
    t.set_cover(cover_pos)
    t.install(window_sensor=t.win, storm_enabled=True, weather_entity=t.weather, **inputs)


@case()
def case_storm_opens(t: Ctx) -> None:
    """Doku: Sturmschutz fährt bei Starkwind (> 55) hoch."""
    _storm_setup(t, "off", 0)
    t.virtual(t.weather, "windy", {"wind_speed": 80, "temperature": 15})
    t.expect_position(100)


@case()
def case_storm_below_threshold(t: Ctx) -> None:
    """Negativprobe: Wind unter dem Grenzwert löst keinen Sturmschutz aus."""
    _storm_setup(t, "off", 0)
    t.virtual(t.weather, "windy", {"wind_speed": 40, "temperature": 15})
    t.expect_stays(0, 5)


@case()
def case_storm_panzer_closes(t: Ctx) -> None:
    """Doku: Panzer-Modus schließt bei Sturm statt zu öffnen."""
    _storm_setup(t, "off", 100, panzer_mode=True)
    t.virtual(t.weather, "windy", {"wind_speed": 80, "temperature": 15})
    t.expect_position(0)


@case()
def case_storm_window_open_blocked(t: Ctx) -> None:
    """Input-Beschreibung: bei offenem Fenster wird ohne 'Aktion bei Sturm erzwingen' nicht bewegt."""
    _storm_setup(t, "on", 50, panzer_mode=True)
    t.virtual(t.weather, "windy", {"wind_speed": 80, "temperature": 15})
    t.expect_stays(50, 5)


@case()
def case_storm_window_open_forced(t: Ctx) -> None:
    """Input-Beschreibung: mit 'Aktion bei Sturm erzwingen' wird auch bei offenem Fenster bewegt."""
    _storm_setup(t, "on", 50, panzer_mode=True, force_storm_action=True)
    t.virtual(t.weather, "windy", {"wind_speed": 80, "temperature": 15})
    t.expect_position(0)


# ---- Frostschutz --------------------------------------------------------------------------
@case()
def case_frost_limits_window_open(t: Ctx) -> None:
    """Doku: bei Frost begrenzt der Frostschutz das Hochfahren beim Lüften auf 90 %."""
    t.virtual(t.win, "off")
    t.virtual(t.frost, "-5")
    t.set_cover(0)
    t.install(window_sensor=t.win, frost_temp_sensor=t.frost)
    t.virtual(t.win, "on")
    t.expect_position(90)


@case()
def case_frost_limits_storm(t: Ctx) -> None:
    """Doku: Frostschutz begrenzt sogar die Sturm-Öffnung auf 90 %."""
    t.virtual(t.frost, "-5")
    t.virtual(t.weather, "sunny", {"wind_speed": 10, "temperature": -5})
    t.set_cover(0)
    t.install(storm_enabled=True, weather_entity=t.weather, frost_temp_sensor=t.frost)
    t.virtual(t.weather, "windy", {"wind_speed": 80, "temperature": -5})
    t.expect_position(90)


@case()
def case_storm_frost_never_lowers(t: Ctx) -> None:
    """Eine Sturm-Öffnung darf weder auf die Frostgrenze absenken noch am Ziel neu anfahren."""
    t.virtual(t.frost, "-5")
    _storm_setup(t, "off", 97, frost_temp_sensor=t.frost, frost_max_position=85)
    for position in (97, 85, 100):
        t.virtual(t.weather, "sunny", {"wind_speed": 10})
        t.set_cover(position)
        mark = t.now_marker()
        t.virtual(t.weather, "windy", {"wind_speed": 80})
        t.expect_stays(position, 2)
        _expect_calls(t, t.ha.cover_calls_since(mark, t.cover), [])


@case()
def case_storm_frost_below_limit(t: Ctx) -> None:
    """Auch einen Prozentpunkt unter der Frostgrenze fährt der Sturmschutz noch hoch."""
    t.virtual(t.frost, "0")
    _storm_setup(t, "off", 84, frost_temp_sensor=t.frost, frost_max_position=85)
    mark = t.now_marker()
    t.virtual(t.weather, "windy", {"wind_speed": 80})
    t.expect_position(85)
    _expect_calls(t, t.ha.cover_calls_since(mark, t.cover), ["set_cover_position"])


@case()
def case_storm_frost_uncertain(t: Ctx) -> None:
    """Bewegte, geschätzte oder ungültige Positionen erlauben keine blinde Zielanfahrt bei Frost."""
    cover = t.cover
    t.virtual(t.frost, "-5")
    t.virtual(t.weather, "sunny", {"wind_speed": 10})
    t.virtual(cover, "open", {"current_position": 30})
    t.install(storm_enabled=True, weather_entity=t.weather, frost_temp_sensor=t.frost)
    for state, position, assumed in [
        ("open", 30, True), ("opening", 30, False), ("closing", 30, False),
        ("unavailable", 30, False), ("open", "unknown", False), ("open", -1, False),
    ]:
        t.virtual(t.weather, "sunny", {"wind_speed": 10})
        t.virtual(cover, state, {"current_position": position, "assumed_state": assumed})
        mark = t.now_marker()
        t.virtual(t.weather, "windy", {"wind_speed": 80})
        time.sleep(1)
        _expect_calls(t, t.ha.cover_calls_since(mark, cover), [])


@case()
def case_storm_frost_without_position(t: Ctx) -> None:
    """Reine Auf/Zu-Geräte bekommen bei Sturm wie bisher den Öffnungsbefehl."""
    cover = t.cover
    t.virtual(cover, "closed", {})
    t.virtual(t.frost, "-5")
    t.virtual(t.weather, "sunny", {"wind_speed": 10})
    t.install(storm_enabled=True, weather_entity=t.weather, frost_temp_sensor=t.frost)
    mark = t.now_marker()
    t.virtual(t.weather, "windy", {"wind_speed": 80})
    time.sleep(2)
    _expect_calls(t, t.ha.cover_calls_since(mark, cover), ["open_cover"])


@case()
def case_frost_limits_morning(t: Ctx) -> None:
    """Doku: Frostschutz begrenzt das Morgens-Öffnen auf die Maximal-Position (90 %)."""
    t.avoid_midnight()
    t.virtual(t.frost, "-5")
    t.set_cover(0)
    t.set_morning(8)
    t.install(morning_time=t.morning, frost_temp_sensor=t.frost)
    t.expect_position(90, timeout=25)


@case()
def case_no_frost_opens_fully(t: Ctx) -> None:
    """Gegenprobe: ohne Frost (+5 Grad) fährt das Fenster-Öffnen ganz auf 100 %."""
    t.virtual(t.win, "off")
    t.virtual(t.frost, "5")
    t.set_cover(0)
    t.install(window_sensor=t.win, frost_temp_sensor=t.frost)
    t.virtual(t.win, "on")
    t.expect_position(100)


# ---- Morgens öffnen ---------------------------------------------------------------------------
@case()
def case_morning_opens_at_time(t: Ctx) -> None:
    """Doku: Morgens öffnen fährt zur Uhrzeit des input_datetime-Helfers auf die Zielposition."""
    t.avoid_midnight()
    t.set_cover(0)
    t.set_morning(12)
    t.install(morning_time=t.morning)
    t.expect_stays(0, 3)
    t.expect_position(100, timeout=30)


@case()
def case_morning_blocked_by_night(t: Ctx) -> None:
    """Doku: ein aktiver Nachtmodus hat Vorrang - zur Uhrzeit öffnet nichts."""
    t.avoid_midnight()
    t.set_cover(0)
    t.turn_on(t.night)
    t.set_morning(6)
    t.install(morning_time=t.morning, night_mode_boolean=t.night)
    time.sleep(10)  # Uhrzeit ist 6 s nach Setzen erreicht
    t.expect_stays(0, 3)


@case()
def case_morning_night_end_catches_up(t: Ctx) -> None:
    """Doku: das Ende des Nachtmodus holt ein im Nacht-Block verpasstes Öffnen nach."""
    t.avoid_midnight()
    t.set_cover(0)
    t.turn_on(t.night)
    t.set_morning(-60)  # Uhrzeit liegt schon hinter uns
    t.install(morning_time=t.morning, night_mode_boolean=t.night)
    t.expect_stays(0, 2)
    t.turn_off(t.night)
    t.expect_position(100)


@case()
def case_window_capitalized_states(t: Ctx) -> None:
    """Doku (FAQ): Sensoren mit Groß-Schreibung (Tilted/Closed) werden verstanden."""
    t.virtual(t.win3, "Closed")
    t.set_cover(0)
    t.install(window_sensor=t.win3)
    t.virtual(t.win3, "Tilted")
    t.expect_position(20)
    t.virtual(t.win3, "Closed")
    t.expect_position(0)


# ---- Zufallsversatz morgens -----------------------------------------------------------------------
def _run_ids(t: Ctx) -> set:
    return {r["run_id"] for r in (t.ha.ws.call({"type": "trace/list", "domain": "automation", "item_id": t.auto_id}) or [])}


def _drawn_delay_step(t: Ctx, known: set, timeout: float) -> Optional[tuple]:
    """(Wartezeit in s, Beginn als UTC-Zeitstempel) des Warteschritts, den ein neuer Lauf gewürfelt hat,
    aus dessen Trace (auch während er noch wartet).

    None, wenn innerhalb von `timeout` ein neuer Lauf ohne Warteschritt fertig wurde oder keiner kam."""
    end = time.time() + timeout
    while time.time() < end:
        for run_id in _run_ids(t) - known:
            full = t.ha.ws.call({"type": "trace/get", "domain": "automation", "item_id": t.auto_id, "run_id": run_id})
            for items in full.get("trace", {}).values():
                for item in items:
                    result = item.get("result") or {}
                    if "delay" in result:
                        started = datetime.fromisoformat(item["timestamp"]).timestamp()
                        return float(result["delay"]), started
            if full.get("state") == "stopped":
                return None
        time.sleep(0.3)
    return None


def _drawn_delay(t: Ctx, known: set, timeout: float) -> Optional[float]:
    step = _drawn_delay_step(t, known, timeout)
    return None if step is None else step[0]


def _morning_with_delay(t: Ctx, min_wait: float = 0, **inputs) -> tuple:
    """Morgens-Öffnen mit "Zufällige Verzögerung (max.)" = 1 Minute auslösen.

    Gibt (gewürfelte Wartezeit in s, Ende der Wartezeit als UTC-Zeitstempel in HA) zurück. Mit `min_wait`
    wird neu ausgelöst, bis die Wartezeit lang genug ist, um darin etwas zu ändern (je Versuch ist das mit
    15 s zu ~75 % der Fall). Die Automation wird vor dem Setzen der Uhrzeit angelegt: Das Anlegen läuft
    über eine gemeinsame Sperre aller Fälle und kann unter Last länger dauern als der Vorlauf der Uhrzeit."""
    inputs.setdefault("morning_random_delay", 1)
    for attempt in range(6):
        t.avoid_midnight()
        t.set_cover(0)
        if not t.installed:
            t.set_morning(-3600)  # eine Stunde entfernt: feuert während des Falls nicht
            t.install(morning_time=t.morning, **inputs)
        known = _run_ids(t)
        t.set_morning(4)
        step = _drawn_delay_step(t, known, 20)
        if step is None:
            t._fail("Morgens-Öffnen hat keinen Warteschritt (Zufallsverzögerung fehlt)")
        drawn, started = step
        if not 0 <= drawn <= 60:
            t._fail("Gewürfelte Wartezeit %.0f s liegt außerhalb von 0 bis 60 s" % drawn)
        if drawn >= min_wait:
            return drawn, started + drawn
        t.expect_position(100, timeout=drawn + 10, hold=0)  # zu kurz: abwarten und neu würfeln
    t._fail("Sechsmal hintereinander unter %.0f s gewürfelt" % min_wait)
    return 0.0, 0.0


def _wait_run_stopped(t: Ctx, known: set, timeout: float = 90) -> None:
    end = time.time() + timeout
    while time.time() < end:
        runs = t.ha.ws.call({"type": "trace/list", "domain": "automation", "item_id": t.auto_id}) or []
        if all(r.get("state") == "stopped" for r in runs if r["run_id"] not in known):
            return
        time.sleep(0.5)
    t._fail("Lauf mit Zufallsverzögerung wurde nicht fertig")


def _blocked_during_delay(t: Ctx, block: Callable[[], None], unblock: Callable[[], None], **inputs) -> None:
    """Während der gewürfelten Wartezeit `block()` ausführen; danach darf sich der Rollladen nicht bewegen.

    Die Aussage gilt nur, wenn `block()` mit Abstand vor dem Ende der Wartezeit in HA angekommen ist. Unter
    Last (viele Fälle parallel, eine gemeinsame Websocket-Verbindung) kann schon das Erkennen der Wartezeit
    im Trace mehrere Sekunden dauern. Das wird an der HA-Uhr geprüft; kam `block()` zu spät, ist der
    Versuch nicht aussagekräftig: aufheben, den Lauf zu Ende laufen lassen und neu würfeln."""
    for attempt in range(4):
        _, delay_end = _morning_with_delay(t, min_wait=15, **inputs)
        block()
        margin = delay_end - t.ha.utc_now()
        if margin >= 3:
            t.expect_stays(0, margin + 4)
            return
        unblock()
        _wait_run_stopped(t, set())
    t._fail("Viermal kam die Änderung nicht rechtzeitig vor dem Ende der Wartezeit an (HA überlastet?)")


@case(slow=True)
def case_morning_random_delay_within_bounds(t: Ctx) -> None:
    """Input-Beschreibung (Zufällige Verzögerung): öffnet zufällig 0 bis X Minuten später, nie früher."""
    started = time.time()
    drawn, delay_end = _morning_with_delay(t)
    waited = time.time() - started
    left = delay_end - t.ha.utc_now()
    if left > 1:
        t.expect_stays(0, left - 1)  # vor Ablauf der Wartezeit bleibt er zu
    t.expect_position(100, timeout=12)
    if waited > 30:
        t._fail("Unerwartet lange bis zum Auslösen (%.0f s)" % waited)


@case()
def case_morning_random_delay_zero_unchanged(t: Ctx) -> None:
    """Input-Beschreibung: 0 = sofort, bisheriges Verhalten - kein Warteschritt, Öffnen zur Uhrzeit."""
    t.avoid_midnight()
    t.set_cover(0)
    t.set_morning(-3600)
    # Erst anlegen, dann die Uhrzeit setzen: Das Anlegen wartet unter Last auf die anderen Fälle
    t.install(morning_time=t.morning, morning_random_delay=0)
    t.set_morning(8)
    due = float(t.ha.template("{{ today_at(states('%s').split(' ')[-1]).timestamp() }}" % t.morning).strip())
    left = due - t.ha.utc_now()
    if left > 1:
        t.expect_stays(0, left - 1)  # vor der Uhrzeit bleibt er zu
    t.expect_position(100, timeout=8)
    if _drawn_delay(t, set(), 2) is not None:
        t._fail("Trace enthält einen Warteschritt, obwohl die Verzögerung 0 ist")


@case(slow=True)
def case_morning_random_delay_night_on_cancels(t: Ctx) -> None:
    """Input-Beschreibung: ist der Nachtmodus nach der Wartezeit wieder an, entfällt das Öffnen."""
    t.turn_off(t.night)
    _blocked_during_delay(t, lambda: t.turn_on(t.night), lambda: t.turn_off(t.night), night_mode_boolean=t.night)


@case(slow=True)
def case_morning_random_delay_pause_cancels(t: Ctx) -> None:
    """Input-Beschreibung: ist die Automatik nach der Wartezeit pausiert, entfällt das Öffnen."""
    t.turn_off(t.pause)
    _blocked_during_delay(t, lambda: t.turn_on(t.pause), lambda: t.turn_off(t.pause), pause_boolean=[t.pause])


def _frost_during_delay(t: Ctx, before: str, after: str, target: int) -> None:
    """Der Temperaturwechsel muss nach Beginn und deutlich vor Ende der Wartezeit ankommen."""
    for _ in range(6):
        t.virtual(t.frost, before)
        _, delay_end = _morning_with_delay(
            t, morning_position=94, frost_temp_sensor=t.frost, frost_max_position=85
        )
        mark = t.now_marker()
        t.virtual(t.frost, after)
        margin = delay_end - t.ha.utc_now()
        if margin >= 3:
            t.expect_position(target, timeout=margin + 10)
            _expect_calls(t, t.ha.cover_calls_since(mark, t.cover), ["set_cover_position"])
            return
        # Bei zu kurzem Los erst den laufenden Versuch abschließen, dann neu würfeln.
        _wait_run_stopped(t, set())
    t._fail("Temperaturwechsel sechsmal zu spät für eine aussagekräftige Prüfung")


@case(slow=True)
def case_morning_random_delay_frost_starts(t: Ctx) -> None:
    """Fällt die Temperatur während der Wartezeit auf die Frostschwelle, gilt die Begrenzung."""
    _frost_during_delay(t, "10", "0", 85)


@case(slow=True)
def case_morning_random_delay_frost_ends(t: Ctx) -> None:
    """Taut es während der Wartezeit, gilt wieder das eingestellte Morgenziel."""
    _frost_during_delay(t, "-4", "5", 94)


# serial: Mit eingeschaltetem Sonnenschutz (sonst blendet HA den Status-Helfer aus, er bleibt leer)
# würde ein Test-Tick anderer Fälle den Beschattungs-Zweig dieser Automation mitlaufen lassen.
# Geprüft wird die Neubewertung nach der Wartezeit: Status-Helfer seit Beginn der Wartezeit "an".
@case(serial=True)
def case_morning_random_delay_shading_started_cancels(t: Ctx) -> None:
    """Input-Beschreibung: hat die Beschattung während der Wartezeit begonnen, entfällt das Öffnen."""
    t.turn_off(t.shade)
    _blocked_during_delay(
        t, lambda: t.turn_on(t.shade), lambda: t.turn_off(t.shade), shading_enabled=True, shading_status_helper=t.shade
    )


@case()
def case_morning_random_delay_not_for_motion(t: Ctx) -> None:
    """Input-Beschreibung: das Öffnen bei Bewegung reagiert trotz Zufallsverzögerung sofort."""
    t.avoid_midnight()
    t.virtual(t.motion, "off")
    t.set_cover(0)
    t.set_morning(-60)
    t.install(morning_time=t.morning, morning_motion_sensor=t.motion, morning_random_delay=60)
    t.virtual(t.motion, "on")
    t.expect_position(100, timeout=5)


# ---- Uhrzeit an freien Tagen ------------------------------------------------------------------------
def set_weekday(ha, weekday: Optional[int]) -> None:
    """Wochentag für die Blueprint-Kopie im Test (0 = Montag ... 6 = Sonntag, None = echte Uhr).

    Gilt für alle Automationen der Testinstanz, deshalb laufen die Fälle damit seriell."""
    ha.set_state(WEEKDAY_SENSOR, "unknown" if weekday is None else str(weekday))


def _avoid_midnight_within(t: Ctx, seconds: int) -> None:
    """Fälle mit Uhrzeiten bis `seconds` in der Zukunft nicht über die Tagesgrenze rechnen."""
    t.avoid_midnight()
    left = float(t.ha.template("{{ (today_at('23:59:59') - now()).total_seconds() }}").strip())
    if left < seconds + 30:
        time.sleep(left + 125)


def _weekend_run(t: Ctx, weekday: Optional[int], normal: int, weekend: Optional[int], **inputs) -> None:
    """Normale Uhrzeit `normal` s und Wochenend-Uhrzeit `weekend` s ab jetzt; Wochentag fest."""
    t.avoid_midnight()
    if weekday is not None:
        set_weekday(t.ha, weekday)
    t.set_cover(0)
    t.set_morning(normal)
    if weekend is not None:
        t.set_morning(weekend, t.morning_we)
        inputs["morning_time_weekend"] = t.morning_we
    t.install(morning_time=t.morning, **inputs)


@case(serial=True)
def case_morning_weekend_time_on_weekend(t: Ctx) -> None:
    """Input-Beschreibung: samstags gilt die Uhrzeit für freie Tage statt der normalen Uhrzeit."""
    try:
        _weekend_run(t, 5, normal=5, weekend=16)
        t.expect_stays(0, 10)  # normale Uhrzeit (5 s) ist vorbei, nichts passiert
        t.expect_position(100, timeout=20)
    finally:
        set_weekday(t.ha, None)


@case(serial=True)
def case_morning_weekend_time_not_on_workday(t: Ctx) -> None:
    """Gegenprobe: mittwochs gilt die normale Uhrzeit, die für freie Tage wirkt nicht."""
    try:
        _weekend_run(t, 2, normal=14, weekend=4)
        t.expect_stays(0, 8)  # Wochenend-Uhrzeit (4 s) ist vorbei, nichts passiert
        t.expect_position(100, timeout=20)
    finally:
        set_weekday(t.ha, None)


@case(serial=True)
def case_morning_weekend_empty_keeps_time(t: Ctx) -> None:
    """Gegenprobe: ohne Helfer für freie Tage öffnet auch sonntags die normale Uhrzeit (bisheriges Verhalten)."""
    try:
        _weekend_run(t, 6, normal=6, weekend=None)
        t.expect_position(100, timeout=20)
    finally:
        set_weekday(t.ha, None)


@case()
def case_morning_workday_sensor_free_day(t: Ctx) -> None:
    """Input-Beschreibung: meldet der Arbeitstag-Sensor "aus" (Feiertag), gilt die Uhrzeit für freie Tage."""
    t.virtual(t.workday, "off")
    _weekend_run(t, None, normal=5, weekend=16, morning_workday_sensor=t.workday)
    t.expect_stays(0, 10)
    t.expect_position(100, timeout=20)


@case()
def case_morning_weekend_time_gates_night_end(t: Ctx) -> None:
    """Input-Beschreibung: am freien Tag holt das Nachtmodus-Ende vor der Uhrzeit für freie Tage nichts nach."""
    _avoid_midnight_within(t, 300)
    t.virtual(t.workday, "off")
    t.turn_on(t.night)
    _weekend_run(t, None, normal=-60, weekend=300, morning_workday_sensor=t.workday, night_mode_boolean=t.night)
    t.turn_off(t.night)
    t.expect_stays(0, 6)


@case()
def case_morning_weekend_time_gates_motion(t: Ctx) -> None:
    """Input-Beschreibung: am freien Tag öffnet Bewegung erst ab der Uhrzeit für freie Tage."""
    _avoid_midnight_within(t, 300)
    t.virtual(t.workday, "off")
    t.virtual(t.motion, "off")
    _weekend_run(t, None, normal=-60, weekend=300, morning_workday_sensor=t.workday, morning_motion_sensor=t.motion)
    t.virtual(t.motion, "on")
    t.expect_stays(0, 6)


@case()
def case_morning_weekend_time_ends_timed_night(t: Ctx) -> None:
    """Doku (freie Tage): mit Nachtmodus-Quelle "Feste Uhrzeit" endet die Nacht am freien Tag erst zur Uhrzeit für freie Tage."""
    _avoid_midnight_within(t, 300)
    t.virtual(t.workday, "off")
    t.virtual(t.win, "off")
    _weekend_run(
        t, None, normal=-60, weekend=300, morning_workday_sensor=t.workday, window_sensor=t.win,
        night_mode_source="time", night_close_time=t.wall_time(-120),
    )  # fmt: skip
    t.virtual(t.win, "on")  # nachts: nur Lüftungsposition statt ganz auf
    t.expect_position(15, timeout=10)


# ---- Sanftes Wecken ------------------------------------------------------------------------------------
# Kürzeste Dauer 1 Minute: von 0 auf 100 % sind das zwei Schritte (50 % zur Weckzeit, 100 % nach 60 s).
@case(slow=True)
def case_morning_soft_wakeup_in_steps(t: Ctx) -> None:
    """Doku (Sanftes Wecken): erster Schritt zur Weckzeit, die Zielposition erst nach Ablauf der Dauer."""
    t.avoid_midnight()
    t.set_cover(0)
    t.set_morning(8)
    t.install(morning_time=t.morning, morning_soft_duration=1)
    t.expect_position(50, timeout=30, hold=20)  # nicht in einem Zug auf 100
    t.expect_position(100, timeout=60)


@case(slow=True)
def case_morning_soft_wakeup_stops_on_manual_move(t: Ctx) -> None:
    """Doku (Sanftes Wecken): wird der Rollladen zwischen zwei Schritten bewegt, wird der Rest nicht mehr gefahren."""
    t.avoid_midnight()
    t.set_cover(0)
    t.set_morning(8)
    t.install(morning_time=t.morning, morning_soft_duration=1)
    t.expect_position(50, timeout=30, hold=2)
    t.set_cover(20)  # Wandtaster: wieder ein Stück herunter
    t.expect_stays(20, 70)  # der zweite Schritt (100 %) käme nach 60 s


@case(slow=True)
def case_window_open_beyond_timeout_no_restore(t: Ctx) -> None:
    """Doku: nur innerhalb des Zeitfensters (hier 1 Min.) fährt der Rollladen zurück; danach bleibt er offen."""
    t.virtual(t.win, "off")
    t.set_cover(40)
    t.install(window_sensor=t.win, reclose_timeout=1)
    t.virtual(t.win, "on")
    t.expect_position(100)
    time.sleep(64)  # Zeitfenster (1 Minute) abwarten
    t.virtual(t.win, "off")
    t.expect_stays(100, 5)


@case(slow=True)
def case_force_close_after_timeout(t: Ctx) -> None:
    """Input-Beschreibung: 'Schließen erzwingen' schließt nach Ablauf des Zeitfensters, auch bei offenem Fenster."""
    t.virtual(t.win, "off")
    t.set_cover(40)
    t.install(window_sensor=t.win, reclose_timeout=1, force_close=True)
    t.virtual(t.win, "on")
    t.expect_position(100)
    t.expect_position(0, timeout=70, hold=1)


@case()
def case_morning_motion_opens_only_on_motion(t: Ctx) -> None:
    """Doku: mit Bewegungssensor öffnet der Rollladen morgens nicht zur Uhrzeit, sondern erst bei Bewegung."""
    t.avoid_midnight()
    t.virtual("binary_sensor.motion_%d" % t.idx, "off")
    t.set_cover(0)
    t.set_morning(5)
    t.install(morning_time=t.morning, morning_motion_sensor="binary_sensor.motion_%d" % t.idx)
    time.sleep(9)  # Uhrzeit ist erreicht
    t.expect_stays(0, 3)
    t.virtual("binary_sensor.motion_%d" % t.idx, "on")
    t.expect_position(100)


def _motion_open_then_close_by_hand(t: Ctx, **inputs) -> None:
    """Bewegung öffnet morgens; danach schließt jemand den Rollladen von Hand wieder ganz."""
    t.avoid_midnight()
    t.virtual(t.motion, "off")
    t.set_cover(0)
    t.set_morning(-60)  # Uhrzeit-Untergrenze liegt schon hinter uns
    t.install(morning_time=t.morning, morning_motion_sensor=t.motion, **inputs)
    t.expect_stays(0, 2)
    t.virtual(t.motion, "on")
    t.expect_position(100)
    t.virtual(t.motion, "off")
    t.set_cover(0)  # tagsüber von Hand zu (z.B. Beamer)


@case()
def case_morning_motion_marker_date(t: Ctx) -> None:
    """Ein Datum von gestern sperrt nicht. Heute bleibt der Rollladen nach manuellem Schließen zu."""
    t.avoid_midnight()
    yesterday = t.ha.template("{{ (now() - timedelta(days=1)).date().isoformat() }}").strip()
    today = t.ha.template("{{ now().date().isoformat() }}").strip()
    t.ha.service("input_text", "set_value", {"entity_id": t.motion_done_text, "value": yesterday})
    t.expect_state(t.motion_done_text, yesterday)
    _motion_open_then_close_by_hand(t, morning_motion_status_helper=t.motion_done_text)
    t.expect_state(t.motion_done_text, today, timeout=3)
    t.virtual(t.motion, "on")
    t.expect_stays(0, 3)


@case()
def case_morning_motion_marker_already_at_target(t: Ctx) -> None:
    """Bei 15 % Ziel und 15 % Ist bleibt der Merker frei. Erst die Fahrt von 0 auf 15 % setzt ihn."""
    t.avoid_midnight()
    t.virtual(t.motion, "off")
    t.set_cover(15)
    t.set_morning(-60)
    t.install(morning_time=t.morning, morning_motion_sensor=t.motion,
              morning_motion_status_helper=t.motion_done, morning_position=15)
    t.virtual(t.motion, "on")
    t.expect_stays(15, 2)
    t.expect_state(t.motion_done, "off", timeout=2)
    t.virtual(t.motion, "off")
    t.set_cover(0)
    t.virtual(t.motion, "on")
    t.expect_position(15)
    t.expect_state(t.motion_done, "on")


@case()
def case_morning_motion_marker_night(t: Ctx) -> None:
    """Der Nachtmodus darf die heutige Öffnung nicht vergessen, auch wenn er tagsüber kurz aktiv ist."""
    t.avoid_midnight()
    today = t.ha.template("{{ now().date().isoformat() }}").strip()
    _motion_open_then_close_by_hand(t, morning_motion_status_helper=t.motion_done_text,
                                    night_mode_boolean=t.night)
    t.turn_on(t.night)
    t.expect_stays(0, 2)
    t.turn_off(t.night)
    t.virtual(t.motion, "on")
    t.expect_stays(0, 3)
    t.expect_state(t.motion_done_text, today)


# serial: das Mitternachts-Event gilt für alle Automationen der Testinstanz
@case(serial=True)
def case_morning_motion_once_per_day_with_helper(t: Ctx) -> None:
    """Input-Beschreibung: mit Status-Helfer öffnet die Bewegung nur einmal am Tag; ab 00:00 Uhr wieder."""
    _motion_open_then_close_by_hand(t, morning_motion_status_helper=t.motion_done)
    t.virtual(t.motion, "on")  # zweite Bewegung am selben Tag
    t.expect_stays(0, 5)
    t.expect_state(t.motion_done, "on")
    t.virtual(t.motion, "off")
    t.ha.fire_event(MIDNIGHT_EVENT, {})  # Tageswechsel
    t.expect_state(t.motion_done, "off")
    t.virtual(t.motion, "on")
    t.expect_position(100)


# serial: das Mitternachts-Event gilt für alle Automationen der Testinstanz
@case(serial=True)
def case_morning_motion_reopens_without_helper(t: Ctx) -> None:
    """Doku (Grenzen): ohne Status-Helfer öffnet nach dem Schließen von Hand die nächste Bewegung erneut."""
    _motion_open_then_close_by_hand(t)
    t.ha.fire_event(MIDNIGHT_EVENT, {})  # Tageswechsel darf ohne Helfer nichts bewegen
    t.expect_stays(0, 3)
    t.virtual(t.motion, "on")
    t.expect_position(100)
    runs = t.ha.trace_report(t.auto_id)
    if "FEHLER" in runs:
        t._fail("Trace enthält Fehler:\n" + runs)


@case()
def case_restore_blocked_by_storm(t: Ctx) -> None:
    """Doku (Prioritäten): bei Starkwind fährt auch das Zurückfahren nach dem Lüften den Rollladen nicht."""
    t.virtual(t.win, "off")
    t.virtual(t.weather, "sunny", {"wind_speed": 10, "temperature": 15})
    t.set_cover(40)
    t.install(window_sensor=t.win, storm_enabled=True, weather_entity=t.weather)
    t.virtual(t.win, "on")
    t.expect_position(100)
    t.virtual(t.weather, "windy", {"wind_speed": 80, "temperature": 15})
    time.sleep(1)
    t.virtual(t.win, "off")
    t.expect_stays(100, 5)


@case()
def case_pause_off_pauses_mode(t: Ctx) -> None:
    """Doku (FAQ): Logik 'AUS pausiert' - der Helfer ist ein Aktiv-Schalter; steht er auf aus, ruht die Automatik."""
    t.set_cover(100)
    t.install(night_mode_boolean=t.night, pause_boolean=[t.pause], pause_mode="off_pauses")
    t.turn_on(t.night)  # Helfer ist aus -> pausiert
    t.expect_stays(100, 5)
    t.turn_on(t.pause)  # Automatik wieder aktiv -> Nachtmodus wird nachgeholt
    t.expect_position(0)


@case()
def case_notification_button_works_during_pause(t: Ctx) -> None:
    """Doku (FAQ): der 'Rollladen schließen'-Knopf einer Benachrichtigung funktioniert auch während der Pause."""
    t.virtual(t.win, "off")
    t.set_cover(100)
    t.install(window_sensor=t.win, pause_boolean=[t.pause])
    t.turn_on(t.pause)
    t.ha.fire_event("mobile_app_notification_action", {"action": "CLOSE_SHUTTER__" + t.win})
    t.expect_position(0)


@case()
def case_morning_never_closes_open_cover(t: Ctx) -> None:
    """Input-Beschreibung: morgens wird nur gefahren, wenn der Rollladen geschlossener ist als die Zielposition."""
    t.avoid_midnight()
    t.set_cover(100)
    t.set_morning(5)
    t.install(morning_time=t.morning, morning_position=60)
    time.sleep(9)
    t.expect_stays(100, 3)


@case()
def case_morning_open_invalidates_snapshot(t: Ctx) -> None:
    """Doku (FAQ): wurde der Rollladen inzwischen legitim bewegt (Morgens-Öffnen), gilt die gemerkte Position als veraltet."""
    t.avoid_midnight()
    t.virtual(t.win, "off")
    t.set_cover(0)
    t.turn_on(t.night)
    t.set_morning(-60)
    t.install(window_sensor=t.win, night_mode_boolean=t.night, morning_time=t.morning)
    t.virtual(t.win, "on")
    t.expect_position(15)  # Nacht: nur Lüftungsposition
    t.turn_off(t.night)  # Nachtmodus-Ende holt das Öffnen nach
    t.expect_position(100)
    t.virtual(t.win, "off")
    t.expect_stays(100, 5)  # nicht zurück auf die alte Nacht-Position 0


# ---- Sonnenschutz (Ticks) ------------------------------------------------------------------------
def _shading_inputs(t: Ctx, **extra) -> dict:
    inputs = dict(
        window_sensor=t.win, shading_enabled=True, shading_status_helper=t.shade,
        shading_temp_sensor=t.temp, morning_enabled=False,
    )  # fmt: skip
    inputs.update(extra)
    return inputs


@case(ticks=True)
def case_shading_start_and_end_by_temperature(t: Ctx) -> None:
    """Doku: Sonnenschutz beschattet bei Sonne im Fenster + Temperatur über Schwelle, öffnet nach Ende wieder."""
    t.virtual(t.win, "off")
    t.virtual(t.temp, "28")
    t.set_cover(100)
    t.install(**_shading_inputs(t))
    t.tick()
    t.expect_position(shading_target(*SUN_PHASES[0]), tol=1, timeout=30)
    t.expect_state(t.shade, "on")
    t.virtual(t.temp, "20")  # unter Schwelle (25) minus Hysterese (2)
    t.tick()
    t.expect_position(100, timeout=30)
    t.expect_state(t.shade, "off")


def _end_shading_in_frost(t: Ctx, start: int, end: int, limit: int = 90) -> None:
    t.virtual(t.win, "off")
    t.virtual(t.temp, "20")  # unter der Abschaltschwelle der Beschattung
    t.virtual(t.frost, "0")  # genau auf der Frost-Schwelle
    t.set_cover(start)
    t.turn_on(t.shade)
    t.install(**_shading_inputs(t, frost_temp_sensor=t.frost, frost_max_position=limit, shading_end_position=end))
    t.tick()
    t.expect_state(t.shade, "off")


@case(ticks=True)
def case_shading_end_frost_caps_opening(t: Ctx) -> None:
    """Frostschutz begrenzt das Öffnen am Beschattungs-Ende auf die eingestellte Grenze."""
    _end_shading_in_frost(t, start=30, end=100, limit=85)
    t.expect_position(85)


@case(ticks=True)
def case_shading_end_frost_keeps_lower_target(t: Ctx) -> None:
    """Eine niedrigere Zielposition bleibt auch bei Frost erhalten."""
    _end_shading_in_frost(t, start=30, end=80)
    t.expect_position(80)


@case(ticks=True)
def case_shading_end_frost_never_reverses(t: Ctx) -> None:
    """Ein schon weiter geöffneter Rollladen fährt wegen der Frostgrenze nicht herunter."""
    mark = t.now_marker()
    _end_shading_in_frost(t, start=95, end=100)
    t.expect_stays(95)
    _expect_calls(t, t.ha.cover_calls_since(mark, t.cover), [])


@case(ticks=True)
def case_shading_end_frost_without_position(t: Ctx) -> None:
    """Ohne Positionsmeldung löst die Frostgrenze beim Beschattungs-Ende keine blinde Fahrt aus."""
    cover = "cover.virtual_%d" % t.idx
    t.virtual(cover, "open", {})
    t.virtual(t.win, "off")
    t.virtual(t.temp, "20")
    t.virtual(t.frost, "-5")
    t.turn_on(t.shade)
    t.install(**_shading_inputs(t, cover=cover, frost_temp_sensor=t.frost))
    mark = t.now_marker()
    t.tick()
    t.expect_state(t.shade, "off", hold=2)
    _expect_calls(t, t.ha.cover_calls_since(mark, cover), [])


@case(ticks=True)
def case_shading_end_frost_preserves_descent(t: Ctx) -> None:
    """Eine gewollte Abwärtsfahrt endet am eingestellten Ziel, auch oberhalb der Frostgrenze."""
    _end_shading_in_frost(t, start=100, end=95)
    t.expect_position(95)


@case(ticks=True)
def case_shading_ends_when_sun_leaves(t: Ctx) -> None:
    """Doku: die Beschattung endet, wenn die Sonne das Sichtfeld verlässt; Position nach Beschattung (hier 60 %)."""
    t.virtual(t.win, "off")
    t.virtual(t.temp, "28")
    t.set_cover(100)
    t.install(**_shading_inputs(t, window_azimuth=90, shading_depth=0.5, shading_end_position=60))
    t.tick()
    t.expect_position(shading_target(*SUN_PHASES[0], window_az=90, depth=0.5), tol=1, timeout=30)
    t.tick()  # Sonne wandert auf 200 Grad: 110 Grad neben dem Ostfenster, außerhalb des Sichtfelds
    t.expect_position(60, timeout=30)
    t.expect_state(t.shade, "off")


@case(ticks=True)
def case_shading_respects_manual_change(t: Ctx) -> None:
    """Doku: Abweichung über 20 % gilt als manueller Eingriff; der Rollladen bleibt in Ruhe."""
    t.virtual(t.win, "off")
    t.virtual(t.temp, "28")
    t.set_cover(100)
    t.install(**_shading_inputs(t))
    t.tick()
    t.expect_position(shading_target(*SUN_PHASES[0]), tol=1, timeout=30)
    t.set_cover(90)  # von Hand fast ganz auf
    t.tick()
    t.expect_stays(90, 6)
    t.expect_state(t.shade, "on")


@case(ticks=True)
def case_shading_follows_sun(t: Ctx) -> None:
    """Doku: Abweichung 5-20 % ist normales Nachführen der Sonne (Rollladen fährt zur neuen Sollposition)."""
    t.virtual(t.win, "off")
    t.virtual(t.temp, "28")
    t.set_cover(100)
    t.install(**_shading_inputs(t))
    t.tick()
    t.expect_position(shading_target(*SUN_PHASES[0]), tol=1, timeout=30)
    target2 = shading_target(*SUN_PHASES[1])
    t.set_cover(target2 + 12)  # kleine Abweichung von der nächsten Sollposition
    t.tick()
    t.expect_position(target2, tol=1, timeout=30)


@case(ticks=True)
def case_shading_no_start_when_cold(t: Ctx) -> None:
    """Negativprobe: unter der Temperatur-Schwelle (25) wird nicht beschattet."""
    t.virtual(t.win, "off")
    t.virtual(t.temp, "20")
    t.set_cover(100)
    t.install(**_shading_inputs(t))
    t.tick()
    t.expect_stays(100, 5)
    t.expect_state(t.shade, "off")


@case(ticks=True)
def case_shading_pauses_when_window_open(t: Ctx) -> None:
    """Doku (FAQ): bei komplett offenem Fenster wird nicht beschattet (ohne 'Beschattung erzwingen')."""
    t.virtual(t.win, "on")
    t.virtual(t.temp, "28")
    t.set_cover(100)
    t.install(**_shading_inputs(t))
    t.tick()
    t.expect_stays(100, 5)
    t.expect_state(t.shade, "off")


@case(ticks=True)
def case_shading_weather_filter(t: Ctx) -> None:
    """Doku: mit Wetterlagen-Filter (nur sonnig) wird bei 'cloudy' nicht beschattet."""
    t.virtual(t.win, "off")
    t.virtual(t.temp, "28")
    t.virtual(t.weather, "cloudy", {"wind_speed": 5, "temperature": 28})
    t.set_cover(100)
    t.install(**_shading_inputs(t, weather_entity=t.weather, shading_weather_states=["sunny"]))
    t.tick()
    t.expect_stays(100, 5)
    t.expect_state(t.shade, "off")


def _shading_lux(t: Ctx, lux: str, weather: Optional[str] = None, contact: str = "off", **extra) -> None:
    t.virtual(t.win, contact)
    t.virtual(t.temp, "28")
    t.virtual(t.lux, lux)
    t.set_cover(100)
    if weather is not None:
        t.virtual(t.weather, weather)
        extra.update(weather_entity=t.weather, shading_weather_states=["sunny"])
    t.install(**_shading_inputs(t, shading_illuminance_sensor=t.lux, **extra))


def _expect_shading_holds(t: Ctx, position: int, state: str) -> None:
    mark = t.now_marker()
    t.tick()
    t.expect_stays(position, 3)
    t.expect_state(t.shade, state)
    _expect_calls(t, t.ha.cover_calls_since(mark, t.cover), [])
    if "FEHLER" in t.ha.trace_report(t.auto_id):
        t._fail("Fehler im Trace beim Prüfen des Helligkeitsfilters")


@case(ticks=True)
def case_shading_lux_no_weather(t: Ctx) -> None:
    """Ohne Wetter-Entität zählt nur Lux, auch mit gewählten Wetterlagen. Eigene Schwelle und Hysterese."""
    _shading_lux(t, "4999", shading_weather_states=["sunny"],
                 shading_illuminance_threshold=5000, shading_illuminance_hysteresis=500)
    _expect_shading_holds(t, 100, "off")
    t.virtual(t.lux, "5000")
    t.tick()
    t.expect_position(shading_target(*SUN_PHASES[1]), tol=1)
    t.virtual(t.lux, "4501")
    _expect_shading_holds(t, t.position(), "on")
    t.virtual(t.lux, "4500")
    t.tick()
    t.expect_position(100)
    t.expect_state(t.shade, "off")


@case(ticks=True)
def case_shading_lux_low_threshold(t: Ctx) -> None:
    """Bei 500 lx Start und 2.000 lx Hysterese liegt das Ende bei 0 lx."""
    _shading_lux(t, "500", shading_illuminance_threshold=500)
    t.tick()
    t.expect_position(shading_target(*SUN_PHASES[0]), tol=1)
    t.virtual(t.lux, "1")
    _expect_shading_holds(t, t.position(), "on")
    t.virtual(t.lux, "0")
    t.tick()
    t.expect_position(100)
    t.expect_state(t.shade, "off")


@case(ticks=True)
def case_shading_lux_zero_hysteresis(t: Ctx) -> None:
    """Bei Hysterese 0 startet der Grenzwert die Beschattung. Erst darunter endet sie."""
    _shading_lux(t, "10000", shading_illuminance_hysteresis=0)
    t.tick()
    t.expect_position(shading_target(*SUN_PHASES[0]), tol=1)
    t.tick()
    t.expect_state(t.shade, "on", hold=2)
    t.virtual(t.lux, "9999")
    t.tick()
    t.expect_position(100)
    t.expect_state(t.shade, "off")


@case(ticks=True)
def case_shading_lux_sources_switch(t: Ctx) -> None:
    """Von hell bei Wolken zu dunkel bei Sonne. Die Beschattung führt ohne Unterbrechung nach."""
    _shading_lux(t, "10000", "cloudy", shading_min_change=1, shading_override_threshold=50)
    t.tick()
    t.expect_position(shading_target(*SUN_PHASES[0]), tol=1)
    t.virtual(t.lux, "100")
    t.virtual(t.weather, "sunny")
    t.tick()
    t.expect_position(shading_target(*SUN_PHASES[1]), tol=1)
    t.expect_state(t.shade, "on")
    t.virtual(t.weather, "unavailable")  # jetzt entscheidet allein der dunkle Sensor
    t.tick()
    t.expect_position(100)
    t.expect_state(t.shade, "off")


@case(ticks=True)
def case_shading_lux_outage(t: Ctx) -> None:
    """Ausfall beider Quellen gibt keine Freigabe und beendet eine laufende Beschattung nicht."""
    _shading_lux(t, "unavailable", "unknown")
    _expect_shading_holds(t, 100, "off")
    t.virtual(t.weather, "sunny")
    t.tick()
    t.expect_position(shading_target(*SUN_PHASES[1]), tol=1)
    t.virtual(t.weather, "unavailable")
    t.virtual(t.lux, "kein Messwert")
    _expect_shading_holds(t, t.position(), "on")
    t.virtual(t.lux, "8000")
    t.tick()
    t.expect_position(100)
    t.expect_state(t.shade, "off")


@case(ticks=True)
def case_shading_lux_legacy(t: Ctx) -> None:
    """Ohne Lux-Sensor lässt eine ausgefallene Wetterquelle die Beschattung wie bisher zu."""
    t.virtual(t.win, "off")
    t.virtual(t.temp, "28")
    t.virtual(t.weather, "unavailable")
    t.set_cover(100)
    t.install(**_shading_inputs(t, weather_entity=t.weather, shading_weather_states=["sunny"]))
    t.tick()
    t.expect_position(shading_target(*SUN_PHASES[0]), tol=1)
    t.expect_state(t.shade, "on")


@case(ticks=True)
def case_shading_lux_gate(t: Ctx) -> None:
    """Helles Licht ersetzt weder die zusätzliche Freigabe noch die Temperaturbedingung."""
    _shading_lux(t, "50000", "cloudy", shading_enable_entity=t.pause)
    _expect_shading_holds(t, 100, "off")
    t.virtual(t.temp, "18")
    t.turn_on(t.pause)
    _expect_shading_holds(t, 100, "off")
    t.virtual(t.temp, "28")
    t.tick()
    t.expect_position(shading_target(*SUN_PHASES[1]), tol=1)


@case(ticks=True)
def case_shading_lux_door(t: Ctx) -> None:
    """Ein heller Sensor fährt bei offener Tür und bei fehlender Kontaktmeldung nicht herunter."""
    _shading_lux(t, "50000", contact="on")
    _expect_shading_holds(t, 100, "off")
    t.virtual(t.win, "unavailable")
    _expect_shading_holds(t, 100, "off")


@case(ticks=True)
def case_shading_lux_end_open(t: Ctx) -> None:
    """Das Ende per Lux senkt bei offener Tür nicht auf eine niedrigere Endposition ab."""
    t.turn_on(t.shade)
    _shading_lux(t, "100", contact="on", shading_end_position=60)
    _expect_shading_holds(t, 100, "off")


@case(ticks=True)
def case_shading_missing_helper_notifies(t: Ctx) -> None:
    """Doku (Einrichtung): fehlt der Status-Helfer bei aktivem Sonnenschutz, meldet sich die Automation per Benachrichtigung."""
    t.virtual(t.win, "off")
    t.virtual(t.temp, "28")
    t.set_cover(100)
    inputs = _shading_inputs(t)
    del inputs["shading_status_helper"]
    t.install(**inputs)
    t.tick()
    t._wait(
        lambda: any("rollladen_helfer_fehlt" in n["notification_id"] for n in t.notifications()),
        20, "Benachrichtigung 'Status-Helfer fehlt'",
    )  # fmt: skip
    note = [n for n in t.notifications() if "rollladen_helfer_fehlt" in n["notification_id"]][0]
    if t.cover.split(".")[1] not in note["message"]:
        t._fail("Benachrichtigung nennt das betroffene Fenster/den Rollladen nicht: %r" % note["message"])
    t.expect_stays(100, 3)


@case(ticks=True)
def case_shading_hysteresis_keeps_shading(t: Ctx) -> None:
    """Doku: die Beschattung endet erst bei Schwelle minus Hysterese (25 - 2 = 23); bei 24 Grad endet sie noch nicht.

    Beobachtung (kein Widerspruch zur Doku): Im Band 23-25 Grad ist die Beschattung zwar nicht beendet, die
    Sonne wird aber auch nicht nachgeführt - der Rollladen hält die letzte Position.
    """
    t.virtual(t.win, "off")
    t.virtual(t.temp, "28")
    t.set_cover(100)
    t.install(**_shading_inputs(t))
    t.tick()
    first = shading_target(*SUN_PHASES[0])
    t.expect_position(first, tol=1, timeout=30)
    t.virtual(t.temp, "24")
    t.tick()
    t.expect_stays(t.position(), 5)  # nicht auf 100 (Ende-Position) gefahren
    if t.position() > first + 1:
        t._fail("Beschattung wurde bei 24 Grad (über 25 - 2) beendet bzw. geöffnet")
    t.expect_state(t.shade, "on")
    t.virtual(t.temp, "22")  # unter 23: jetzt endet sie
    t.tick()
    t.expect_position(100, timeout=30)
    t.expect_state(t.shade, "off")


@case(ticks=True)
def case_shading_glass_calibration(t: Ctx) -> None:
    """Doku: mit Glas-Kalibrierung (Aufsetz-Punkt 20, oberer Endpunkt 90) rechnet die Beschattung in Glasfläche."""
    t.virtual(t.win, "off")
    t.virtual(t.temp, "28")
    t.set_cover(100)
    t.install(**_shading_inputs(t, glass_bottom_position=20, glass_top_position=90))
    t.tick()
    t.expect_position(shading_target(*SUN_PHASES[0], bottom=20, top=90), tol=1, timeout=30)


@case(ticks=True)
def case_shading_glare_ignores_temperature(t: Ctx) -> None:
    """Doku (FAQ): 'Unabhängig von der Außentemperatur beschatten' (Blendschutz) beschattet auch bei 10 Grad."""
    t.virtual(t.win, "off")
    t.virtual(t.temp, "10")
    t.set_cover(100)
    t.install(**_shading_inputs(t, shading_ignore_temperature=True))
    t.tick()
    t.expect_position(shading_target(*SUN_PHASES[0]), tol=1, timeout=30)
    t.expect_state(t.shade, "on")


@case(ticks=True)
def case_shading_enable_entity_blocks(t: Ctx) -> None:
    """Doku: mit Freigabe-Entität wird nur beschattet, solange sie 'on' ist."""
    t.virtual(t.win, "off")
    t.virtual(t.temp, "28")
    t.virtual("binary_sensor.enable_%d" % t.idx, "off")
    t.set_cover(100)
    t.install(**_shading_inputs(t, shading_enable_entity="binary_sensor.enable_%d" % t.idx))
    t.tick()
    t.expect_stays(100, 5)
    t.expect_state(t.shade, "off")


@case(ticks=True)
def case_shading_schedule_enable(t: Ctx) -> None:
    """Ein Zeitplan ist als Freigabe wählbar, erlaubt den Start nur im Block und beendet nicht sofort."""
    # Die Automations-API allein prüft den Auswahlfilter im Editor nicht.
    blueprints = t.ha.ws.call({"type": "blueprint/list", "domain": "automation"})
    inputs = blueprints["bptest/cover.yaml"]["metadata"]["input"]["shading_section"]["input"]
    filters = inputs["shading_enable_entity"]["selector"]["entity"]["filter"]
    if not any("schedule" in item["domain"] for item in filters):
        raise CaseFailure("Zeitplan fehlt im Freigabe-Selektor: %r" % filters)

    # Echten Helfer umkonfigurieren statt die Uhr vorzustellen oder seinen Zustand zu überschreiben.
    helper = t.ha.ws.call({"type": "schedule/create", "name": "BP Shading"})
    schedule = "schedule." + helper["id"]
    update = {"type": "schedule/update", "schedule_id": helper["id"], "name": helper["name"]}
    days = "monday tuesday wednesday thursday friday saturday sunday".split()
    t.expect_state(schedule, "off")
    t.virtual(t.win, "off")
    t.virtual(t.temp, "28")
    t.set_cover(100)
    t.install(**_shading_inputs(t, shading_enable_entity=schedule))
    t.tick()
    t.expect_stays(100)
    t.expect_state(t.shade, "off")

    block = [{"from": "00:00:00", "to": "24:00:00"}]
    t.ha.ws.call({**update, **{day: block for day in days}})
    t.expect_state(schedule, "on")
    t.tick()
    target = shading_target(*SUN_PHASES[1])
    t.expect_position(target, tol=1, timeout=30)
    t.expect_state(t.shade, "on")

    t.ha.ws.call({**update, **{day: [] for day in days}})
    t.expect_state(schedule, "off")
    t.tick()  # weniger als 10 Minuten stabil aus
    t.expect_position(target, tol=1)
    t.expect_state(t.shade, "on")


# ---- Zeitfenster der Beschattung -------------------------------------------------------------------------
# Die Uhrzeiten liegen relativ zur aktuellen HA-Uhrzeit: "jetzt - 1 h bis jetzt + 1 h" enthält jetzt immer,
# "jetzt + 1 h bis jetzt + 2 h" und "jetzt + 1 h bis jetzt - 1 h" nie - auch über Mitternacht.
@case(ticks=True)
def case_shading_time_window_blocks_start(t: Ctx) -> None:
    """Doku (Zeitfenster): außerhalb von "frühestens ab"/"spätestens bis" startet keine Beschattung."""
    t.virtual(t.win, "off")
    t.virtual(t.temp, "28")
    t.set_cover(100)
    t.install(**_shading_inputs(t, shading_time_from=t.wall_time(3600), shading_time_until=t.wall_time(7200)))
    t.tick()
    t.expect_stays(100, 5)
    t.expect_state(t.shade, "off")


@case(ticks=True)
def case_shading_time_window_ends_shading(t: Ctx) -> None:
    """Doku (Zeitfenster): im Zeitfenster wird beschattet; endet es, fährt der nächste Tick auf die Position nach der Beschattung."""
    t.virtual(t.win, "off")
    t.virtual(t.temp, "28")
    t.set_cover(100)
    inside = dict(shading_time_from=t.wall_time(-3600), shading_time_until=t.wall_time(3600))
    t.install(**_shading_inputs(t, shading_end_position=60, **inside))
    t.tick()
    t.expect_position(shading_target(*SUN_PHASES[0]), tol=1, timeout=30)
    t.expect_state(t.shade, "on")
    # Zeitfenster liegt jetzt außerhalb (über Mitternacht gerechnet: ab > bis); Sonne und Temperatur bleiben
    outside = dict(shading_time_from=t.wall_time(3600), shading_time_until=t.wall_time(-3600))
    t.install(**_shading_inputs(t, shading_end_position=60, **outside))
    t.tick()
    t.expect_position(60, timeout=30)
    t.expect_state(t.shade, "off")


# ---- Dauer für manuelle Eingriffe --------------------------------------------------------------------------
# Die Wartezeit zählt ab last_updated des Rollladens. Damit ein Fall nicht Minuten wartet, rechnet die
# Blueprint-Kopie die Dauer in Sekunden statt Minuten (override_duration_variant): 5 "Minuten" = 5 Sekunden.
@case(ticks=True)
def case_shading_override_duration_returns(t: Ctx) -> None:
    """Doku (Dauer für manuelle Eingriffe): steht der Rollladen nach einem Eingriff lange genug still, fährt die Beschattung wieder auf ihre Sollposition."""
    t.virtual(t.win, "off")
    t.virtual(t.temp, "28")
    t.set_cover(100)
    t.install(**_shading_inputs(t, shading_override_duration=5))
    t.tick()
    t.expect_position(shading_target(*SUN_PHASES[0]), tol=1, timeout=30)
    t.set_cover(90)  # von Hand fast ganz auf: Abweichung über der Toleranz
    time.sleep(OVERRIDE_DURATION_FACTOR * 5 + 2)  # Dauer abgelaufen
    t.tick()
    t.expect_position(shading_target(*SUN_PHASES[1]), tol=1, timeout=30)
    t.expect_state(t.shade, "on")


@case(ticks=True)
def case_shading_override_duration_waits(t: Ctx) -> None:
    """Doku (Dauer für manuelle Eingriffe): innerhalb der Dauer bleibt der Eingriff respektiert (wie ohne Dauer)."""
    t.virtual(t.win, "off")
    t.virtual(t.temp, "28")
    t.set_cover(100)
    t.install(**_shading_inputs(t, shading_override_duration=120))
    t.tick()
    t.expect_position(shading_target(*SUN_PHASES[0]), tol=1, timeout=30)
    t.set_cover(90)
    t.tick()  # die Tick-Gruppe wartet höchstens Sekunden, die Dauer beträgt im Test 120 Sekunden
    t.expect_stays(90, 6)
    t.expect_state(t.shade, "on")


@case(ticks=True)
def case_shading_override_duration_respects_min_interval(t: Ctx) -> None:
    """Doku (Dauer für manuelle Eingriffe): ein eingestellter Mindestabstand gilt zusätzlich - vor seinem Ablauf keine Rückfahrt."""
    t.virtual(t.win, "off")
    t.virtual(t.temp, "28")
    t.set_cover(100)
    t.install(**_shading_inputs(t, shading_override_duration=5, min_move_interval=15))
    t.tick()
    t.expect_position(shading_target(*SUN_PHASES[0]), tol=1, timeout=30)
    t.set_cover(90)
    time.sleep(OVERRIDE_DURATION_FACTOR * 5 + 2)  # Dauer abgelaufen, Mindestabstand (15 Minuten) nicht
    t.tick()
    t.expect_stays(90, 6)
    t.expect_state(t.shade, "on")


# ---- Maximale Sonnenhöhe (Vordach/Balkon) ------------------------------------------------------------------
# Die Sonne steht in allen Tick-Phasen auf 50 Grad; die Grenze liegt je Fall darüber oder darunter.
@case(ticks=True)
def case_shading_max_elevation_blocks_start(t: Ctx) -> None:
    """Doku (maximale Sonnenhöhe): steht die Sonne über der Grenze (50 > 45 Grad), startet keine Beschattung."""
    t.virtual(t.win, "off")
    t.virtual(t.temp, "28")
    t.set_cover(100)
    t.install(**_shading_inputs(t, shading_max_elevation=45))
    t.tick()
    t.expect_stays(100, 5)
    t.expect_state(t.shade, "off")


@case(ticks=True)
def case_shading_max_elevation_ends_shading(t: Ctx) -> None:
    """Doku (maximale Sonnenhöhe): unter der Grenze wird beschattet; liegt die Sonne darüber, endet die Beschattung regulär."""
    t.virtual(t.win, "off")
    t.virtual(t.temp, "28")
    t.set_cover(100)
    t.install(**_shading_inputs(t, shading_end_position=60, shading_max_elevation=60))
    t.tick()
    t.expect_position(shading_target(*SUN_PHASES[0]), tol=1, timeout=30)
    t.expect_state(t.shade, "on")
    # Grenze unter die Sonnenhöhe gesetzt (statt die Sonne steigen zu lassen: sun.sun gilt für alle Fälle)
    t.install(**_shading_inputs(t, shading_end_position=60, shading_max_elevation=45))
    t.tick()
    t.expect_position(60, timeout=30)
    t.expect_state(t.shade, "off")


@case(ticks=True)
def case_solar_heating_max_elevation_blocks(t: Ctx) -> None:
    """Doku (maximale Sonnenhöhe): die Grenze gilt auch für Sonnenheizen - über ihr wird nicht geöffnet."""
    t.virtual(t.win, "off")
    t.virtual(t.temp, "5")
    t.set_cover(0)
    t.install(
        window_sensor=t.win, solar_heating_enabled=True, solar_heating_status_helper=t.heat,
        shading_temp_sensor=t.temp, morning_enabled=False, shading_max_elevation=45,
    )  # fmt: skip
    t.tick()
    t.expect_stays(0, 6)
    t.expect_state(t.heat, "off")


# ---- Mindestabstand zwischen Nachführ-Fahrten ------------------------------------------------------------
# Der Abstand zählt ab last_updated des Rollladens. Ein Fall läuft nur Sekunden, darum prüfen die Fälle das
# Zurückhalten direkt nach einer Bewegung; das Nachholen nach Ablauf (frühestens 4 Minuten) prüfen sie nicht.
@case(ticks=True)
def case_shading_min_interval_holds_tracking(t: Ctx) -> None:
    """Doku (Mindestabstand): Beginn der Beschattung sofort, das Nachführen wartet, bis der Rollladen so lange stillsteht."""
    t.virtual(t.win, "off")
    t.virtual(t.temp, "28")
    t.set_cover(100)  # gerade bewegt: der Beginn der Beschattung fährt trotzdem sofort
    t.install(**_shading_inputs(t, min_move_interval=15))
    t.tick()
    t.expect_position(shading_target(*SUN_PHASES[0]), tol=1, timeout=30)
    t.expect_state(t.shade, "on")
    held = shading_target(*SUN_PHASES[1]) + 12  # wie case_shading_follows_sun, aber eben erst bewegt
    t.set_cover(held)
    t.tick()
    t.expect_stays(held, 6)
    t.expect_state(t.shade, "on")


@case(ticks=True)
def case_solar_heating_min_interval_waits(t: Ctx) -> None:
    """Doku (Mindestabstand): auch das Öffnen durch Sonnenheizen wartet; der Status-Helfer bleibt dabei aus."""
    t.virtual(t.win, "off")
    t.virtual(t.temp, "5")
    t.set_cover(10)
    t.set_cover(0)  # gerade bewegt
    t.install(
        window_sensor=t.win, solar_heating_enabled=True, solar_heating_status_helper=t.heat,
        shading_temp_sensor=t.temp, morning_enabled=False, min_move_interval=15,
    )  # fmt: skip
    t.tick()
    t.expect_stays(0, 6)
    t.expect_state(t.heat, "off")


@case(ticks=True)
def case_solar_heating_opens(t: Ctx) -> None:
    """Doku: Sonnenheizen öffnet einen heruntergelassenen Rollladen bei Sonne und Kälte."""
    t.virtual(t.win, "off")
    t.virtual(t.temp, "5")
    t.set_cover(0)
    t.install(
        window_sensor=t.win, solar_heating_enabled=True, solar_heating_status_helper=t.heat,
        shading_temp_sensor=t.temp, morning_enabled=False,
    )  # fmt: skip
    t.tick()
    t.expect_position(100, timeout=30)
    t.expect_state(t.heat, "on")


def _solar_frost_tick(t: Ctx, start: int, goal: int = 100) -> float:
    t.virtual(t.temp, "0")  # genau auf der Frost-Schwelle
    t.set_cover(start)
    t.install(
        solar_heating_enabled=True, solar_heating_status_helper=t.heat, solar_heating_min_position=95,
        solar_heating_position=goal, shading_temp_sensor=t.temp, morning_enabled=False,
        frost_temp_sensor=t.temp, frost_max_position=85,
    )  # fmt: skip
    mark = t.now_marker()
    t.tick()
    t._wait(lambda: bool(_run_ids(t)), 10, "Sonnenheizen ausgelöst")
    return mark


@case(ticks=True)
def case_solar_frost_never_reverses(t: Ctx) -> None:
    """Frost darf das Öffnen nicht umkehren. Nach dem Auftauen kann Sonnenheizen noch starten."""
    mark = _solar_frost_tick(t, 94)
    t.expect_stays(94)
    t.expect_state(t.heat, "off")
    _expect_calls(t, t.ha.cover_calls_since(mark, t.cover), [])
    t.virtual(t.temp, "3")
    t.tick()
    t.expect_position(100)
    t.expect_state(t.heat, "on")


@case(ticks=True)
def case_solar_frost_at_limit(t: Ctx) -> None:
    """Genau auf der Frostgrenze bleiben Motor und Sonnenheiz-Helfer aus."""
    mark = _solar_frost_tick(t, 85)
    t.expect_stays(85)
    t.expect_state(t.heat, "off")
    _expect_calls(t, t.ha.cover_calls_since(mark, t.cover), [])


@case(ticks=True)
def case_solar_frost_below_limit(t: Ctx) -> None:
    """Einen Prozentpunkt unter der Frostgrenze öffnet Sonnenheizen bis zur Grenze."""
    mark = _solar_frost_tick(t, 84)
    t.expect_position(85)
    t.expect_state(t.heat, "on")
    _expect_calls(t, t.ha.cover_calls_since(mark, t.cover), ["set_cover_position"])


@case(ticks=True)
def case_solar_frost_keeps_lower_goal(t: Ctx) -> None:
    """Eine gewollte Abwärtsfahrt endet am eingestellten Ziel, auch oberhalb der Frostgrenze."""
    mark = _solar_frost_tick(t, 94, goal=90)
    t.expect_position(90)
    t.expect_state(t.heat, "on")
    _expect_calls(t, t.ha.cover_calls_since(mark, t.cover), ["set_cover_position"])


# ---- Pausieren / Notfall / Öffnen wie Kippen ----------------------------------------------------
@case()
def case_pause_holds_night_until_end(t: Ctx) -> None:
    """Doku: während der Pause passiert nichts; beim Ende der Pause wird ein aktiver Nachtmodus nachgeholt."""
    t.set_cover(100)
    t.install(night_mode_boolean=t.night, pause_boolean=[t.pause])
    t.turn_on(t.pause)  # Standard "AN pausiert"
    t.turn_on(t.night)
    t.expect_stays(100, 5)
    t.turn_off(t.pause)
    t.expect_position(0)


@case()
def case_pause_does_not_stop_storm(t: Ctx) -> None:
    """Doku: der Sturmschutz greift auch während der Pause."""
    t.virtual(t.weather, "sunny", {"wind_speed": 10, "temperature": 15})
    t.set_cover(0)
    t.install(storm_enabled=True, weather_entity=t.weather, pause_boolean=[t.pause])
    t.turn_on(t.pause)
    t.virtual(t.weather, "windy", {"wind_speed": 80, "temperature": 15})
    t.expect_position(100)


@case()
def case_emergency_opens_and_holds(t: Ctx) -> None:
    """Doku: Rauchalarm fährt ganz auf und hält oben (auch gegen Nachtmodus); danach wird die Nacht nachgeholt."""
    t.virtual(t.smoke, "off")
    t.set_cover(0)
    t.install(emergency_sensors=[t.smoke], night_mode_boolean=t.night)
    t.virtual(t.smoke, "on")
    t.expect_position(100)
    t.turn_on(t.night)
    t.expect_stays(100, 5)
    t.virtual(t.smoke, "off")
    t.expect_position(0)


@case()
def case_emergency_overrides_everything(t: Ctx) -> None:
    """Doku (Prioritäten): Notfall-Öffnen fährt ganz auf - trotz Pause, offenem Fenster, Sturm (Panzer) und Frost."""
    t.virtual(t.smoke, "off")
    t.virtual(t.win, "on")
    t.virtual(t.frost, "-5")
    t.virtual(t.weather, "windy", {"wind_speed": 80, "temperature": -5})
    t.set_cover(0)
    t.turn_on(t.pause)
    t.install(
        window_sensor=t.win, emergency_sensors=[t.smoke], pause_boolean=[t.pause], frost_temp_sensor=t.frost,
        storm_enabled=True, weather_entity=t.weather, panzer_mode=True,
    )  # fmt: skip
    t.virtual(t.smoke, "on")
    t.expect_position(100)  # ganz auf, nicht auf die Frost-Grenze 90


@case()
def case_open_treated_as_tilted(t: Ctx) -> None:
    """Doku: 'Öffnen wie Kippen behandeln' fährt beim Öffnen nur auf die Kipp-Position (20 %)."""
    t.virtual(t.win, "off")
    t.set_cover(0)
    t.install(window_sensor=t.win, treat_open_as_tilted=True)
    t.virtual(t.win, "on")
    t.expect_position(20)
    t.virtual(t.win, "off")
    t.expect_position(0)


@case(ticks=True)
def case_solar_heating_not_forced_twice(t: Ctx) -> None:
    """Input-Beschreibung: ein von Hand wieder heruntergelassener Rollladen wird im selben Zeitraum nicht erneut aufgedrängt."""
    t.virtual(t.win, "off")
    t.virtual(t.temp, "5")
    t.set_cover(0)
    t.install(
        window_sensor=t.win, solar_heating_enabled=True, solar_heating_status_helper=t.heat,
        shading_temp_sensor=t.temp, morning_enabled=False,
    )  # fmt: skip
    t.tick()
    t.expect_position(100, timeout=30)
    t.set_cover(0)  # Nutzer fährt wieder runter
    t.tick()
    t.expect_stays(0, 6)


# ---- Zielposition für nachts auch bei gekipptem Fenster (#121) -----------------------------------
def _night_tilted_inputs(t: Ctx, **extra) -> dict:
    inputs = dict(window_sensor=t.win3, night_mode_boolean=t.night, night_position_when_tilted=True)
    inputs.update(extra)
    return inputs


@case()
def case_night_tilted_option_closes(t: Ctx) -> None:
    """Input-Beschreibung: mit dem Schalter schließt der Nachtmodus auch bei gekipptem Fenster ganz."""
    t.virtual(t.win3, "tilted")
    t.set_cover(100)
    t.install(**_night_tilted_inputs(t))
    t.turn_on(t.night)
    t.expect_position(0)


@case()
def case_night_tilted_option_target_position(t: Ctx) -> None:
    """Input-Beschreibung: es gilt die Zielposition für nachts (hier 10 %), nicht die Kipp-Position."""
    t.virtual(t.win3, "tilted")
    t.set_cover(100)
    t.install(**_night_tilted_inputs(t, night_position=10))
    t.turn_on(t.night)
    t.expect_position(10)


@case()
def case_night_tilted_option_open_window(t: Ctx) -> None:
    """Input-Beschreibung: ein komplett offenes Fenster bekommt weiterhin die Lüftungsposition (Aussperr-Schutz)."""
    t.virtual(t.win3, "open")
    t.set_cover(100)
    t.install(**_night_tilted_inputs(t))
    t.turn_on(t.night)
    t.expect_position(15)


@case()
def case_night_tilted_option_tilting_at_night(t: Ctx) -> None:
    """Input-Beschreibung: Kippen während der Nacht fährt nicht hoch und sendet in der Endlage keinen Befehl."""
    t.virtual(t.win3, "closed")
    t.set_cover(0)
    t.turn_on(t.night)
    t.install(**_night_tilted_inputs(t))
    mark = t.now_marker()
    t.virtual(t.win3, "tilted")
    t.expect_stays(0, 6)
    _expect_calls(t, t.ha.cover_calls_since(mark, t.cover), [])


@case()
def case_night_tilted_option_open_to_tilted(t: Ctx) -> None:
    """PR #121: wird das Fenster nachts von offen auf gekippt gestellt, geht es auf die Nacht-Zielposition."""
    t.virtual(t.win3, "open")
    t.set_cover(100)
    t.install(**_night_tilted_inputs(t))
    t.turn_on(t.night)
    t.expect_position(15)
    t.virtual(t.win3, "tilted")
    t.expect_position(0)


@case()
def case_night_tilted_option_by_day(t: Ctx) -> None:
    """Input-Beschreibung: tagsüber bleibt es bei der Kipp-Position."""
    t.virtual(t.win3, "closed")
    t.set_cover(0)
    t.install(**_night_tilted_inputs(t))
    t.virtual(t.win3, "tilted")
    t.expect_position(20)
    t.virtual(t.win3, "closed")
    t.expect_position(0)


@case()
def case_night_tilted_option_after_pause(t: Ctx) -> None:
    """PR #121: auch das Nachholen nach der Pause nutzt bei gekipptem Fenster die Nacht-Zielposition."""
    t.virtual(t.win3, "tilted")
    t.set_cover(100)
    t.turn_on(t.pause)
    t.install(**_night_tilted_inputs(t, pause_boolean=[t.pause]))
    t.turn_on(t.night)
    t.expect_stays(100, 4)
    t.turn_off(t.pause)
    t.expect_position(0)


# ---- Automatik-Fahrten während des Lüftens (#34, #72) --------------------------------------------
@case(ticks=True)
def case_shading_end_invalidates_snapshot(t: Ctx) -> None:
    """Doku (FAQ): endet die Beschattung während des Lüftens, gilt die gemerkte Position als veraltet."""
    t.virtual(t.win3, "closed")
    t.virtual(t.temp, "28")
    t.set_cover(100)
    t.install(**_shading_inputs(t, window_sensor=t.win3))
    t.tick()
    t.expect_position(shading_target(*SUN_PHASES[0]), tol=1, timeout=30)
    t.virtual(t.win3, "tilted")
    time.sleep(4)  # Fenster-Trigger (2 s) merkt sich die Beschattungs-Position
    t.virtual(t.temp, "20")
    t.tick()
    t.expect_position(100, timeout=30)
    t.virtual(t.win3, "closed")
    t.expect_stays(100, 6)


@case(ticks=True)
def case_solar_heating_invalidates_snapshot(t: Ctx) -> None:
    """Doku (FAQ): öffnet das Sonnenheizen während des Lüftens, fährt der Rollladen danach nicht wieder zu."""
    t.virtual(t.win3, "closed")
    t.virtual(t.temp, "5")
    t.set_cover(0)
    t.install(
        window_sensor=t.win3, solar_heating_enabled=True, solar_heating_status_helper=t.heat,
        shading_temp_sensor=t.temp, morning_enabled=False,
    )  # fmt: skip
    t.virtual(t.win3, "tilted")
    t.expect_position(20)
    t.tick()
    t.expect_position(100, timeout=30)
    t.virtual(t.win3, "closed")
    t.expect_stays(100, 6)


@case()
def case_deleted_pause_helper_does_not_pause(t: Ctx) -> None:
    """Doku (FAQ): es pausiert nur, wenn alle Helfer im Pausier-Zustand stehen; ein gelöschter tut das nie (#19)."""
    t.set_cover(100)
    t.turn_on(t.pause)
    t.install(night_mode_boolean=t.night, pause_boolean=[t.pause, "input_boolean.geloescht"])
    t.turn_on(t.night)
    t.expect_position(0)


# ---- Leerfahrten in der Endlage (#107) ------------------------------------------------------------
def _calls_when_window_opens(t: Ctx, state: str, attrs: dict) -> List[str]:
    """Befehle an einen gemeldeten (nicht echten) Rollladen, wenn das Fenster aufgeht."""
    cover = "cover.virtual_%d" % t.idx
    t.virtual(t.win, "off")
    t.virtual(cover, state, attrs)
    t.install(cover=cover, window_sensor=t.win)
    mark = t.now_marker()
    t.virtual(t.win, "on")
    time.sleep(5)  # 2 s Verzögerung des Fenster-Triggers plus Reserve
    return t.ha.cover_calls_since(mark, cover)


def _expect_calls(t: Ctx, calls: List[str], expected: List[str]) -> None:
    if calls != expected:
        raise CaseFailure("Fahrbefehle %r statt %r" % (calls, expected))


@case()
def case_no_open_command_when_open(t: Ctx) -> None:
    """Doku (FAQ): steht der Rollladen schon auf 100 %, sendet das Fensteröffnen keinen Fahrbefehl."""
    _expect_calls(t, _calls_when_window_opens(t, "open", {"current_position": 100}), [])


@case()
def case_open_command_while_closing(t: Ctx) -> None:
    """Sicherheit: fährt der Rollladen gerade zu, wird geöffnet, auch wenn er noch 100 % meldet."""
    _expect_calls(t, _calls_when_window_opens(t, "closing", {"current_position": 100}), ["open_cover"])


@case()
def case_open_command_with_assumed_state(t: Ctx) -> None:
    """Doku (FAQ): Rollläden, die ihre Position nur schätzen, bekommen den Befehl immer."""
    attrs = {"current_position": 100, "assumed_state": True}
    _expect_calls(t, _calls_when_window_opens(t, "open", attrs), ["open_cover"])


@case()
def case_open_command_without_position(t: Ctx) -> None:
    """Doku (FAQ): Rollläden ohne Positionsangabe bekommen den Befehl immer ("open" kann halb offen heißen)."""
    _expect_calls(t, _calls_when_window_opens(t, "open", {}), ["open_cover"])


@case()
def case_no_close_command_when_closed(t: Ctx) -> None:
    """Doku (FAQ): steht der Rollladen schon auf 0 %, sendet der Nachtmodus keinen Fahrbefehl."""
    t.set_cover(0)
    t.install(night_mode_boolean=t.night)
    mark = t.now_marker()
    t.turn_on(t.night)
    time.sleep(4)
    _expect_calls(t, t.ha.cover_calls_since(mark, t.cover), [])


# ---- Benachrichtigungen ---------------------------------------------------------------------------
# Die Wartezeit "Benachrichtigung nach X Min." ersetzt der Test durch NOTIFY_DELAY Sekunden
# (notify_delay_variant). Die Test-Handys sind echte mobile_app-Registrierungen; der Test
# abonniert ihren lokalen Push-Kanal wie die App und prüft, was dort ankommt.
def _phones(t: Ctx, *places: str) -> List[dict]:
    """Legt je Eintrag ein Companion-App-Gerät an und meldet seinen Standort ("home"/"not_home")."""
    out = []
    for n, place in enumerate(places):
        name = "phone %d %s" % (t.idx, chr(ord("a") + n))
        device_id, webhook_id, tracker = t.ha.register_phone(name)
        t.ha.set_phone_location(webhook_id, place)
        t.expect_state(tracker, place)
        out.append({
            "device_id": device_id, "tracker": tracker, "webhook_id": webhook_id,
            "service": "mobile_app_" + name.replace(" ", "_"),
        })  # fmt: skip
    return out


def _notified(t: Ctx, since: float, message: Optional[str] = None) -> List[str]:
    """Geräte dieses Falls, bei denen seit `since` eine Meldung ankam (andere Fälle laufen parallel)."""
    own = "phone %d " % t.idx
    pushes = [(n, d) for (n, d) in t.ha.pushes_since(since) if n.startswith(own)]
    return sorted(
        "mobile_app_" + n.replace(" ", "_")
        for (n, d) in pushes
        if (d.get("message") == message if message else d.get("message") != "clear_notification")
    )


def _open_window_and_collect(t: Ctx, wait: float) -> List[str]:
    mark = t.now_marker()
    t.virtual(t.win, "on")
    time.sleep(wait)
    return _notified(t, mark)


def _expect_recipients(t: Ctx, got: List[str], expected: List[str]) -> None:
    if got != sorted(expected):
        t._fail("Benachrichtigt wurden %s, erwartet %s" % (got, sorted(expected)))


def _expect_window_title(t: Ctx, mark: float, title: str) -> None:
    t._wait(lambda: bool(_notified(t, mark)), NOTIFY_DELAY + 10, title)
    titles = [d.get("title") for n, d in t.ha.pushes_since(mark) if n.startswith("phone %d " % t.idx)]
    if titles != [title]:
        t._fail("Benachrichtigung %r, erwartet %r" % (titles, [title]))


@case()
def case_notify_tilt_binary_contact(t: Ctx) -> None:
    """#145: Ein Binärkontakt meldet offen, auch mit „Öffnen wie Kippen behandeln“."""
    (phone,) = _phones(t, "home")
    t.virtual(t.win, "off")
    t.install(window_sensor=t.win, notification_device=[phone["device_id"]], treat_open_as_tilted=True)
    mark = t.now_marker()
    t.virtual(t.win, "on")
    _expect_window_title(t, mark, "Fenster offen")
    mark = t.now_marker()
    t.virtual(t.win, "off")
    t._wait(lambda: bool(_notified(t, mark, "clear_notification")), 10, "Meldung beim Schließen abräumen")
    # Nur die Test-API kann einem binary_sensor diesen unmöglichen Zustand geben.
    # So erkennen wir einen fälschlich registrierten reinen Kipp-Auslöser.
    mark = t.now_marker()
    t.virtual(t.win, "tilted")
    time.sleep(NOTIFY_DELAY + 4)
    _expect_recipients(t, _notified(t, mark), [])


@case()
def case_notify_tilt_three_states(t: Ctx) -> None:
    """#145: Schließen bricht die Wartezeit ab, Tilted und tilted melden weiter gekippt."""
    (phone,) = _phones(t, "home")
    t.virtual(t.win3, "Closed")
    t.install(window_sensor=t.win3, notification_device=[phone["device_id"]])
    mark = t.now_marker()
    t.virtual(t.win3, "Tilted")
    time.sleep(1)
    t.virtual(t.win3, "Closed")
    time.sleep(NOTIFY_DELAY + 2)
    _expect_recipients(t, _notified(t, mark), [])
    for state, title in [("Tilted", "Fenster gekippt"), ("Open", "Fenster offen"), ("tilted", "Fenster gekippt")]:
        mark = t.now_marker()
        t.virtual(t.win3, state)
        _expect_window_title(t, mark, title)


@case()
def case_notify_all_devices_by_default(t: Ctx) -> None:
    """Doku (Benachrichtigungen): ohne "Nur anwesend" geht die Fenster-offen-Meldung an alle Geräte, auch an Abwesende."""
    home, away = _phones(t, "home", "not_home")
    t.virtual(t.win, "off")
    t.set_cover(0)
    t.install(window_sensor=t.win, notification_device=[home["device_id"], away["device_id"]])
    _expect_recipients(t, _open_window_and_collect(t, NOTIFY_DELAY + 6), [home["service"], away["service"]])


@case()
def case_notify_only_when_home(t: Ctx) -> None:
    """Doku (Nur anwesend): nur Geräte, deren Person bzw. Tracker 'home' ist; die Person zählt vor dem Tracker."""
    home, away, via_person = _phones(t, "home", "not_home", "not_home")
    # Person mit dem (abwesenden) Handy-Tracker und einem Router-Tracker, der 'home' meldet:
    # die Person ist zuhause, obwohl der Handy-Tracker 'not_home' zeigt.
    router = "device_tracker.router_%d" % t.idx
    t.virtual(router, "home", {"source_type": "router"})
    person = t.ha.create_person("Person %d" % t.idx, [via_person["tracker"], router])
    t.expect_state(person, "home")
    t.virtual(t.win, "off")
    t.set_cover(0)
    devices = [home["device_id"], away["device_id"], via_person["device_id"]]
    t.install(window_sensor=t.win, notification_device=devices, notify_only_when_home=True)
    _expect_recipients(t, _open_window_and_collect(t, NOTIFY_DELAY + 6), [home["service"], via_person["service"]])
    # Abräumen beim Schließen geht weiterhin an alle Geräte
    mark = t.now_marker()
    t.virtual(t.win, "off")
    time.sleep(5)
    _expect_recipients(
        t, _notified(t, mark, "clear_notification"), [home["service"], away["service"], via_person["service"]]
    )


@case()
def case_notify_only_when_home_nobody_home(t: Ctx) -> None:
    """Doku (Nur anwesend): ist niemand zuhause, wird nichts gesendet, und der Lauf endet ohne Fehler."""
    (away,) = _phones(t, "not_home")
    t.virtual(t.win, "off")
    t.set_cover(0)
    t.install(window_sensor=t.win, notification_device=[away["device_id"]], notify_only_when_home=True)
    _expect_recipients(t, _open_window_and_collect(t, NOTIFY_DELAY + 6), [])
    runs = t.ha.trace_report(t.auto_id)
    if "FEHLER" in runs:
        t._fail("Trace enthält Fehler:\n" + runs)


# ---- Erinnerungen und Zusatz-Dienste ------------------------------------------------------------------
# Den Abstand der Erinnerungen ersetzt der Test durch REPEAT_DELAY Sekunden (repeat_delay_variant).
@case()
def case_notify_reminders(t: Ctx) -> None:
    """Doku (Erinnerungen): bleibt das Fenster offen, kommt die Meldung im Abstand erneut, höchstens so oft wie eingestellt."""
    (home,) = _phones(t, "home")
    t.virtual(t.win, "off")
    t.set_cover(0)
    t.install(
        window_sensor=t.win, notification_device=[home["device_id"]],
        notification_repeat_interval=5, notification_repeat_max=2,
    )  # fmt: skip
    got = _open_window_and_collect(t, NOTIFY_DELAY + 3 * REPEAT_DELAY + 4)  # Platz für eine dritte Erinnerung
    _expect_recipients(t, got, [home["service"]] * 3)  # erste Meldung + 2 Erinnerungen
    texts = [d.get("message", "") for (n, d) in t.ha.pushes_since(t.t0) if n.startswith("phone %d " % t.idx)]
    if not any("seit über 50 Minuten" in x for x in texts):
        t._fail("Letzte Erinnerung nennt nicht die aufgelaufene Dauer (45 + 5 + 5 Minuten): %r" % texts)


@case()
def case_notify_reminders_end_when_closed(t: Ctx) -> None:
    """Doku (Erinnerungen): sie enden sofort, wenn das Fenster geschlossen wird."""
    (home,) = _phones(t, "home")
    t.virtual(t.win, "off")
    t.set_cover(0)
    t.install(
        window_sensor=t.win, notification_device=[home["device_id"]],
        notification_repeat_interval=5, notification_repeat_max=3,
    )  # fmt: skip
    _expect_recipients(t, _open_window_and_collect(t, NOTIFY_DELAY + 2), [home["service"]])
    mark = t.now_marker()
    t.virtual(t.win, "off")
    time.sleep(2 * REPEAT_DELAY + 2)
    _expect_recipients(t, _notified(t, mark), [])


@case()
def case_notify_reminder_reaches_who_came_home(t: Ctx) -> None:
    """Doku (Nur anwesend + Erinnerungen): vor jeder Erinnerung wird neu bestimmt, wer zuhause ist."""
    (phone,) = _phones(t, "not_home")
    t.virtual(t.win, "off")
    t.set_cover(0)
    t.install(
        window_sensor=t.win, notification_device=[phone["device_id"]], notify_only_when_home=True,
        notification_repeat_interval=5, notification_repeat_max=2,
    )  # fmt: skip
    _expect_recipients(t, _open_window_and_collect(t, NOTIFY_DELAY + 1), [])  # unterwegs: nichts
    mark = t.now_marker()
    t.ha.set_phone_location(phone["webhook_id"], "home")
    t.expect_state(phone["tracker"], "home")
    time.sleep(REPEAT_DELAY + 3)
    got = _notified(t, mark)
    if not got or set(got) != {phone["service"]}:
        t._fail("Nach dem Heimkommen kam keine Erinnerung an: %s" % got)


@case()
def case_notify_extra_service(t: Ctx) -> None:
    """Doku (Zusatz-Dienste): ein eingetragener Notify-Dienst bekommt Titel und Text, auch ohne Handy."""
    t.virtual(t.win, "off")
    t.set_cover(0)
    t.install(window_sensor=t.win, notification_extra_targets=["notify.persistent_notification", "kein gültiger"])
    t.virtual(t.win, "on")

    def arrived() -> bool:
        return any(t.win in (n.get("message") or "") for n in t.notifications())

    t._wait(arrived, NOTIFY_DELAY + 15, "Meldung über notify.persistent_notification")
    note = [n for n in t.notifications() if t.win in (n.get("message") or "")][0]
    if note.get("title") != "Fenster offen":
        t._fail("Titel der Zusatz-Meldung: %r" % note.get("title"))


# ---- Nachtmodus-Quelle: feste Uhrzeit, Sonnenhöhe; "Spätestens öffnen" (#82) ----------------------
# Uhrzeit-Fälle laufen parallel (die Nacht hängt dort nicht an sun.sun). Die Nacht endet mit dem
# morgendlichen Öffnen; die Morgens-Uhrzeit liegt deshalb eine Stunde zurück, damit "jetzt" im
# Nacht-Fenster liegt. Sonnen-Fälle verändern sun.sun und laufen deshalb seriell (vor den
# Beschattungs-Fällen) und stellen den Sonnenstand danach zurück.
def _night_time_inputs(t: Ctx, close_offset: int, **extra) -> dict:
    t.set_morning(-3600)
    inputs = dict(night_mode_source="time", night_close_time=t.wall_time(close_offset), morning_time=t.morning)
    inputs.update(extra)
    return inputs


@case()
def case_night_time_closes(t: Ctx) -> None:
    """Input-Beschreibung (#82): Quelle "Feste Uhrzeit" schließt zur Uhrzeit, ohne Helfer."""
    t.avoid_midnight()
    t.virtual(t.win, "off")
    t.set_cover(100)
    t.install(**_night_time_inputs(t, 8, window_sensor=t.win))
    t.expect_stays(100, 3)
    t.expect_position(0, timeout=20)


@case()
def case_night_time_window_open(t: Ctx) -> None:
    """Doku: auch mit fester Uhrzeit bekommt ein offenes Fenster die Lüftungsposition (15 %)."""
    t.avoid_midnight()
    t.virtual(t.win, "on")
    t.set_cover(100)
    t.install(**_night_time_inputs(t, 6, window_sensor=t.win))
    t.expect_position(15, timeout=20)


@case()
def case_night_time_window_tilted(t: Ctx) -> None:
    """Doku: auch mit fester Uhrzeit bekommt ein gekipptes Fenster die Kipp-Position (20 %)."""
    t.avoid_midnight()
    t.virtual(t.win3, "tilted")
    t.set_cover(100)
    t.install(**_night_time_inputs(t, 6, window_sensor=t.win3))
    t.expect_position(20, timeout=20)


@case()
def case_night_time_default_source_unchanged(t: Ctx) -> None:
    """Gegenprobe: ohne Wahl der Quelle (Standard "Helfer") schließt die Uhrzeit nichts - Verhalten wie bisher."""
    t.avoid_midnight()
    t.virtual(t.win, "off")
    t.set_cover(100)
    t.set_morning(-3600)
    t.install(window_sensor=t.win, night_close_time=t.wall_time(5), morning_time=t.morning)
    t.expect_stays(100, 10)


@case()
def case_night_time_after_restart(t: Ctx) -> None:
    """Neustart: die Nacht per Uhrzeit ist ein Zustand - frisch gestartet (Uhrzeit vorbei) gilt sie weiter."""
    # Ein HA-Neustart lässt sich hier nicht auslösen; gleichwertig für die Automation: sie startet
    # frisch (kein Lauf, keine Variablen), nachdem die Uhrzeit schon vorbei ist.
    t.avoid_midnight()
    t.virtual(t.win, "off")
    t.set_cover(100)
    t.install(**_night_time_inputs(t, -60, window_sensor=t.win))
    t.expect_stays(100, 4)  # kein erneutes Schließen beim Start (wie from: "off" beim Helfer)
    t.set_cover(0)
    t.virtual(t.win, "on")
    t.expect_position(15)  # Nacht erkannt: nur bis zur Lüftungsposition, nicht ganz auf


@case()
def case_night_time_restore_closes(t: Ctx) -> None:
    """Doku: beginnt die Nacht (Uhrzeit) während des Lüftens, fährt der Rollladen danach zu statt zurück."""
    t.avoid_midnight()
    t.virtual(t.win, "off")
    t.set_cover(30)
    t.install(**_night_time_inputs(t, 10, window_sensor=t.win))
    t.virtual(t.win, "on")
    t.expect_position(100)  # tagsüber ganz auf
    time.sleep(10)  # Uhrzeit vorbei; Nacht-Zweig: Fenster offen -> Lüftungsposition
    t.expect_position(15, timeout=10)
    t.virtual(t.win, "off")
    t.expect_position(0)  # nicht zurück auf 30


@case()
def case_night_time_pause_end(t: Ctx) -> None:
    """Doku: beim Ende der Pause wird die inzwischen begonnene Nacht (Uhrzeit) nachgeholt."""
    t.avoid_midnight()
    t.set_cover(100)
    t.turn_on(t.pause)
    t.install(**_night_time_inputs(t, 5, pause_boolean=[t.pause]))
    t.expect_stays(100, 9)
    t.turn_off(t.pause)
    t.expect_position(0)


@case()
def case_night_time_emergency_end(t: Ctx) -> None:
    """Doku: nach dem Rauchalarm wird die inzwischen begonnene Nacht (Uhrzeit) nachgeholt."""
    t.avoid_midnight()
    t.virtual(t.smoke, "off")
    t.set_cover(0)
    t.install(**_night_time_inputs(t, 6, emergency_sensors=[t.smoke]))
    t.virtual(t.smoke, "on")
    t.expect_position(100)
    t.expect_stays(100, 7)  # Uhrzeit fällt in den Alarm: keine Fahrt
    t.virtual(t.smoke, "off")
    t.expect_position(0)


@case(ticks=True)
def case_night_time_blocks_shading(t: Ctx) -> None:
    """Doku: in der Nacht (Uhrzeit, schon begonnen) wird nicht beschattet."""
    t.virtual(t.win, "off")
    t.virtual(t.temp, "28")
    t.set_cover(100)
    t.set_morning(-3600)
    # morning_enabled an: sonst blendet Home Assistant die Morgens-Uhrzeit aus (visible), und die Nacht
    # endet mit dem Sonnenaufgang, den der Test nicht steuert. Die Uhrzeit liegt zurück, öffnet also nicht
    t.install(**_shading_inputs(
        t, night_mode_source="time", night_close_time=t.wall_time(-60), morning_time=t.morning,
        morning_enabled=True,
    ))  # fmt: skip
    t.tick()
    t.expect_stays(100, 4)
    t.expect_state(t.shade, "off")


def _night_sun_inputs(t: Ctx, earliest: int, latest: int, **extra) -> dict:
    t.set_morning(-7200)
    inputs = dict(
        night_mode_source="sun", night_sun_elevation=-3, morning_time=t.morning,
        night_earliest=t.wall_time(earliest), night_latest=t.wall_time(latest),
    )  # fmt: skip
    inputs.update(extra)
    return inputs


def _sun_case(t: Ctx, body: Callable[[], None]) -> None:
    try:
        body()
    finally:
        set_sun(t.ha, *SUN_PHASES[0])


@case(serial=True)
def case_night_sun_crosses_threshold(t: Ctx) -> None:
    """Input-Beschreibung (#82): zwischen frühestens und spätestens schließt die Sonnenhöhe (-3 Grad)."""

    def body() -> None:
        t.avoid_midnight()
        set_sun(t.ha, 5, 270)
        t.virtual(t.win, "off")
        t.set_cover(100)
        t.install(**_night_sun_inputs(t, -3600, 3600, window_sensor=t.win))
        t.expect_stays(100, 3)
        set_sun(t.ha, -1, 280)  # noch über der Schwelle
        t.expect_stays(100, 3)
        set_sun(t.ha, -5, 290)
        t.expect_position(0)

    _sun_case(t, body)


@case(serial=True)
def case_night_sun_window_tilted(t: Ctx) -> None:
    """Doku: auch nach Sonnenhöhe bekommt ein gekipptes Fenster die Kipp-Position (20 %)."""

    def body() -> None:
        t.avoid_midnight()
        set_sun(t.ha, 5, 270)
        t.virtual(t.win3, "tilted")
        t.set_cover(100)
        t.install(**_night_sun_inputs(t, -3600, 3600, window_sensor=t.win3))
        set_sun(t.ha, -5, 290)
        t.expect_position(20)

    _sun_case(t, body)


@case(serial=True)
def case_night_sun_earliest_bound(t: Ctx) -> None:
    """Input-Beschreibung (#82): steht die Sonne schon tief, beginnt die Nacht erst zu "frühestens"."""

    def body() -> None:
        t.avoid_midnight()
        set_sun(t.ha, -5, 290)
        t.set_cover(100)
        t.install(**_night_sun_inputs(t, 8, 3600))
        t.expect_stays(100, 4)
        t.expect_position(0, timeout=20)

    _sun_case(t, body)


@case(serial=True)
def case_night_sun_latest_bound(t: Ctx) -> None:
    """Input-Beschreibung (#82): steht die Sonne noch hoch, beginnt die Nacht spätestens zu "spätestens"."""

    def body() -> None:
        t.avoid_midnight()
        set_sun(t.ha, 5, 270)
        t.set_cover(100)
        t.install(**_night_sun_inputs(t, -3600, 8))
        t.expect_stays(100, 4)
        t.expect_position(0, timeout=20)

    _sun_case(t, body)


@case(serial=True)
def case_morning_latest_opens(t: Ctx) -> None:
    """Input-Beschreibung (#82): liegt der Sonnenaufgang später, öffnet "Spätestens öffnen um"."""

    def body() -> None:
        t.avoid_midnight()
        rising = t.ha.template("{{ (utcnow() + timedelta(hours=2)).isoformat() }}").strip()
        t.ha.set_state(
            "sun.sun", "below_horizon",
            {"elevation": -10, "azimuth": 90, "next_rising": rising,
             "next_setting": "2099-01-01T20:00:00+00:00", "friendly_name": "Sun"},
        )  # fmt: skip
        t.set_cover(0)
        t.install(morning_use_sun=True, morning_latest=t.wall_time(8))
        t.expect_stays(0, 4)
        t.expect_position(100, timeout=20)

    _sun_case(t, body)


# ---- Nur Pflichtfelder --------------------------------------------------------------------------------
@case(serial=True)
def case_minimal_inputs_no_errors(t: Ctx) -> None:
    """Doku: einziges Pflichtfeld ist der Rollladen - alles andere darf leer bleiben, ohne Fehler im Log."""
    t.set_cover(100)
    mark = t.ha.log_mark()
    t.install()  # nur der Rollladen
    t.expect_state(t.auto_entity, "on", hold=2)
    # Einziger Trigger, der mit leeren optionalen Feldern erreichbar ist: die Notification-Aktion
    # (window_sensor leer -> Action-ID "CLOSE_SHUTTER__[]"). Sie rendert alle Variablen.
    t.ha.fire_event("mobile_app_notification_action", {"action": "CLOSE_SHUTTER__[]"})
    t.expect_position(0)
    problems = t.ha.log_problems_since(mark)
    if problems:
        t._fail("HA-Log enthält Warnungen/Fehler:\n    " + "\n    ".join(problems[:10]))
    runs = t.ha.trace_report(t.auto_id)
    if "FEHLER" in runs:
        t._fail("Trace enthält Fehler:\n" + runs)


# --------------------------------------------------------------------------
# Mutationen (Selbsttest): jede muss mindestens einen Fall rot machen
# --------------------------------------------------------------------------
MUTATIONS: Dict[str, tuple] = {
    # Nachtprüfung beim Zurückfahren entfernen (der schwerste Bug der V2-Entwicklung)
    "restore-ignores-night": ('- "{{ night_mode_on_now }}"', '- "{{ false }}"'),
    # Position nach der Beschattung ignorieren
    "shading-end-position": (
        'position: "{{ shading_end_target }}"',
        "position: 0",
    ),
    # Frostschutz beim Fenster-Öffnen abschalten
    "frost-ignored-on-window": (
        '- "{{ frost_active and state_attr(cover_entity, \'current_position\') is not none }}"\n                    then:\n                      - if:\n                          - "{{ state_attr(cover_entity',
        '- "{{ false }}"\n                    then:\n                      - if:\n                          - "{{ state_attr(cover_entity',
    ),
    # Sturmschutz ignoriert offene Fenster
    "storm-ignores-window": ("{{ force_storm_action\n               or window_sensor is not string", "{{ true\n               or window_sensor is not string"),
}  # fmt: skip


def apply_mutation(text: str, name: str) -> str:
    old, new = MUTATIONS[name]
    if text.count(old) != 1:
        raise SystemExit("Mutation %r passt nicht (%d Treffer) - Blueprint hat sich geändert." % (name, text.count(old)))
    return text.replace(old, new)


TICK_RE = re.compile(r'  - trigger: time_pattern\n    minutes: "/5"\n    id: (shading_tick|solar_heating_tick)\n')


def fast_tick_variant(text: str) -> str:
    """Ersetzt die beiden /5-Minuten-Trigger durch Test-Events (nur im schnellen Modus)."""
    found = TICK_RE.findall(text)
    if sorted(found) != ["shading_tick", "solar_heating_tick"]:
        raise SystemExit(
            "Die /5-Minuten-Trigger sehen anders aus als erwartet - Tick-Ersatz nicht möglich. "
            "Mit --real-ticks laufen lassen (wartet auf die echten Ticks)."
        )
    return TICK_RE.sub(
        lambda m: '  - trigger: event\n    event_type: bp_test_tick\n    event_data:\n      tick: %s\n    id: %s\n'
        % (m.group(1), m.group(1)),
        text,
    )


NOTIFY_DELAY = 3  # Sekunden statt "Benachrichtigung nach X Min." (mindestens 5 Minuten)
NOTIFY_DELAY_RE = re.compile(r"(    for:\n      )minutes: !input (notification_timeout|notification_timeout_tilted)\n")


def notify_delay_variant(text: str) -> str:
    """Ersetzt die Wartezeit der Fenster-offen-Meldung durch NOTIFY_DELAY Sekunden."""
    if len(NOTIFY_DELAY_RE.findall(text)) != 2:
        raise SystemExit("Die Trigger der Fenster-offen-Meldung sehen anders aus als erwartet - Ersatz nicht möglich.")
    return NOTIFY_DELAY_RE.sub(lambda m: "%sseconds: %d\n" % (m.group(1), NOTIFY_DELAY), text)


REPEAT_DELAY = 4  # Sekunden statt "Erinnerung alle X Min. wiederholen" (mindestens 5 Minuten)
REPEAT_DELAY_RE = re.compile(r"(\n +timeout:\n +)minutes: !input notification_repeat_interval\n")


def repeat_delay_variant(text: str) -> str:
    """Ersetzt den Abstand der Erinnerungen durch REPEAT_DELAY Sekunden (nur die Wartezeit, nicht den Text).

    Fehlt die Option (ältere Blueprint-Fassung), bleibt der Text unverändert."""
    return REPEAT_DELAY_RE.sub(lambda m: "%sseconds: %d\n" % (m.group(1), REPEAT_DELAY), text)


OVERRIDE_DURATION_FACTOR = 1  # Sekunden je eingestellter "Minute" der Dauer für manuelle Eingriffe
OVERRIDE_DURATION_RE = re.compile(r"shading_override_duration \| int\(0\) \* 60\b")


def override_duration_variant(text: str) -> str:
    """Rechnet die "Dauer für manuelle Eingriffe" in Sekunden statt Minuten (die Uhr lässt sich nicht vorstellen).

    Fehlt die Option (ältere Blueprint-Fassung), bleibt der Text unverändert."""
    if len(OVERRIDE_DURATION_RE.findall(text)) > 1:
        raise SystemExit("Die Dauer für manuelle Eingriffe kommt mehrfach vor - Ersatz nicht eindeutig.")
    return OVERRIDE_DURATION_RE.sub("shading_override_duration | int(0) * %d" % OVERRIDE_DURATION_FACTOR, text)


WEEKDAY_SENSOR = "sensor.bptest_weekday"
WEEKDAY_RE = re.compile(r"now\(\)\.weekday\(\)")


def weekday_variant(text: str) -> str:
    """Macht den Wochentag steuerbar: `now().weekday()` liest zuerst WEEKDAY_SENSOR (die Uhr lässt sich nicht vorstellen).

    Ist der Sensor nicht gesetzt, gilt der echte Wochentag. Fehlt der Ausdruck (ältere Blueprint-Fassung),
    bleibt der Text unverändert."""
    if len(WEEKDAY_RE.findall(text)) > 1:
        raise SystemExit("now().weekday() kommt mehrfach vor - Wochentag-Ersatz nicht eindeutig.")
    return WEEKDAY_RE.sub("(states('%s') | int(now().weekday()))" % WEEKDAY_SENSOR, text)


MIDNIGHT_EVENT = "bp_test_midnight"
MIDNIGHT_RE = re.compile(r'  - trigger: time\n    at: "00:00:00"\n')


def midnight_variant(text: str) -> str:
    """Ersetzt den festen 00:00-Uhr-Trigger durch ein Test-Event (die Uhr lässt sich nicht vorstellen).

    Fehlt der Trigger (ältere Blueprint-Fassung), bleibt der Text unverändert."""
    return MIDNIGHT_RE.sub('  - trigger: event\n    event_type: %s\n' % MIDNIGHT_EVENT, text)


# --------------------------------------------------------------------------
# Lauf
# --------------------------------------------------------------------------
def run_case(ha: HomeAssistant, group: TickGroup, c: Case, idx: int) -> dict:
    t = Ctx(ha, c.name, idx, group)
    started = time.time()
    status, detail = "PASS", ""
    try:
        c.fn(t)
    except CaseFailure as err:
        status, detail = "FAIL", str(err)
    except HAError as err:
        status, detail = "ERROR", "Harness/HA-Fehler: %s" % err
    except Exception:  # noqa: BLE001
        status, detail = "ERROR", traceback.format_exc()
    finally:
        if c.ticks:
            group.leave()
    if status in ("FAIL", "ERROR") and t.installed:
        detail += "\n  Trace der Automation:\n" + ha.trace_report(t.auto_id)
    t.cleanup()
    return {"name": c.name, "status": status, "detail": detail, "secs": time.time() - started, "doc": c.doc}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--blueprint", default=os.environ.get("BPTEST_BLUEPRINT", str(DEFAULT_BLUEPRINT)),
                    help="Pfad zum Blueprint (Standard: automations/cover_automation_v2.yaml; env BPTEST_BLUEPRINT)")  # fmt: skip
    ap.add_argument("--real-ticks", action="store_true", help="auf die echten 5-Minuten-Ticks warten (langsam, ehrlich)")
    ap.add_argument("-k", dest="pattern", default="", help="nur Fälle, deren Name diesen Text enthält")
    ap.add_argument("--list", action="store_true", help="Fälle auflisten (T = wartet auf Tick, L = langsam) und beenden")
    ap.add_argument("--keep", action="store_true", help="Container am Ende nicht entfernen")
    ap.add_argument("--mutate", choices=sorted(MUTATIONS), help="Selbsttest: Blueprint-Kopie absichtlich kaputtmachen")
    ap.add_argument("--jobs", type=int, default=16, help="parallele Fälle (Standard 16)")
    args = ap.parse_args()

    selected = [c for c in CASES if args.pattern in c.name]
    if args.list:
        for c in CASES:
            flags = ("T" if c.ticks else "-") + ("L" if c.slow else "-")
            print("%-42s %s  %s" % (c.name, flags, c.doc))
        return 0
    if not selected:
        print("Kein Fall passt auf -k %r" % args.pattern)
        return 2
    if len(CASES) > RIGS:
        raise SystemExit("Mehr Fälle als Rigs")

    text = Path(args.blueprint).read_text()
    if args.mutate:
        text = apply_mutation(text, args.mutate)
    if not args.real_ticks:
        text = fast_tick_variant(text)
    text = midnight_variant(text)
    text = weekday_variant(text)
    text = notify_delay_variant(text)
    text = repeat_delay_variant(text)
    text = override_duration_variant(text)

    ha = HomeAssistant(text)
    began = time.time()
    print("Blueprint: %s%s" % (args.blueprint, "  [MUTATION %s]" % args.mutate if args.mutate else ""))
    print("Ticks:     %s" % ("ECHT (time_pattern, wartet auf :00/:05/...)" if args.real_ticks else "schnell (Test-Event statt time_pattern)"))
    print("Starte Home Assistant im Container '%s' auf Port %d ..." % (CONTAINER, PORT))
    try:
        ha.start()
        print("Home Assistant läuft (%.0fs). Starte %d Fälle." % (time.time() - began, len(selected)))
        set_sun(ha, *SUN_PHASES[0])
        group = TickGroup(ha, args.real_ticks)
        if args.real_ticks and any(c.ticks for c in selected):
            now = ha.ha_now()
            to_boundary = (math.floor(now / 300) + 1) * 300 - now
            if to_boundary < 100:  # Aufbau der Tick-Fälle darf den echten Tick nicht überlappen
                print("Warte %.0fs bis nach dem nächsten 5-Minuten-Tick ..." % (to_boundary + 3))
                time.sleep(to_boundary + 3)
        for c in selected:
            if c.ticks:
                group.register()
        index = {c.name: n + 1 for n, c in enumerate(CASES)}
        results: List[dict] = []
        serial = [c for c in selected if c.serial]
        parallel = [c for c in selected if not c.serial]

        def report(res: dict) -> None:
            results.append(res)
            print("  %-5s %-42s %5.1fs" % (res["status"], res["name"], res["secs"]), flush=True)

        for c in serial:
            report(run_case(ha, group, c, index[c.name]))
        # Lange Fälle zuerst, damit die Tick-Gruppe nicht auf spät gestartete Fälle wartet
        parallel.sort(key=lambda c: (not c.ticks, not c.slow))
        workers = max(args.jobs, len([c for c in parallel if c.ticks]) + 2)
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futures = [pool.submit(run_case, ha, group, c, index[c.name]) for c in parallel]
            for fut in futures:
                report(fut.result())

        # Selbstprüfung der Testumgebung: HA darf die per API gesetzten Sonnenwerte nicht überschrieben haben
        last = SUN_PHASES[min(max(group.phase - 1, 0), len(SUN_PHASES) - 1)]
        sun = ha.try_state("sun.sun") or {}
        sun_attrs = sun.get("attributes", {})
        sun_ok = (sun_attrs.get("elevation"), sun_attrs.get("azimuth")) == last and "next_dawn" not in sun_attrs
        # Gesamt-Log nach dem Lauf (Information; Pflicht-Prüfung steht im Fall minimal_inputs)
        problems = ha.log_problems_since(0)
        failed, known, xpass = [], [], []
        for res in sorted(results, key=lambda r: r["name"]):
            dev = KNOWN_DEVIATIONS.get(res["name"])
            if res["status"] in ("FAIL", "ERROR") and dev and res["status"] == "FAIL":
                known.append(res)
            elif res["status"] in ("FAIL", "ERROR"):
                failed.append(res)
            elif dev:
                xpass.append(res)
        print()
        for res in failed + known:
            tag = "BEKANNTE ABWEICHUNG" if res in known else res["status"]
            print("=== %s: %s ===\n%s" % (tag, res["name"], res["detail"]))
            if res in known:
                print("  Bekannt: %s" % KNOWN_DEVIATIONS[res["name"]])
            print()
        for res in xpass:
            print("=== UNERWARTET BESTANDEN: %s (steht in KNOWN_DEVIATIONS) ===\n" % res["name"])
        ok = len(results) - len(failed) - len(known) - len(xpass)
        if not sun_ok:
            print("TESTUMGEBUNG: sun.sun wurde von Home Assistant verändert (erwartet %s, gelesen %s)\n" % (last, sun_attrs))
        if problems:
            print("HA-Log des gesamten Laufs: %d Warnung(en)/Fehler (Information):" % len(problems))
            for ln in problems[:8]:
                print("   ", ln[:220])
            print()
        print(
            "Ergebnis: %d bestanden, %d fehlgeschlagen, %d bekannte Abweichung(en), %d unerwartet bestanden in %.0fs"
            % (ok, len(failed), len(known), len(xpass), time.time() - began)
        )
        if failed:
            print("Rot: " + ", ".join(r["name"] for r in failed))
        return 1 if (failed or xpass or not sun_ok) else 0
    except HAError as err:
        print("Abbruch: %s" % err)
        return 2
    finally:
        ha.stop(keep=args.keep)
        if args.keep:
            print("Container '%s' bleibt (--keep). Entfernen: docker rm -f %s" % (CONTAINER, CONTAINER))


if __name__ == "__main__":
    sys.exit(main())

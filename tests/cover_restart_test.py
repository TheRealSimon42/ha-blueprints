#!/usr/bin/env python3
"""Echter Neustart im isolierten Docker-HA, ohne Änderungen am Blueprint."""
import argparse
import time
from pathlib import Path

from ha_harness import CONTAINER, PORT, REPO, HAError, HomeAssistant, WSClient


class RestartHA(HomeAssistant):
    """Docker nur lokal veröffentlichen und nur den eigenen Container entfernen."""
    owned = None

    def _docker(self, *args, check=True):
        if args[0] == "run":
            args = tuple(f"127.0.0.1:{PORT}:8123" if a == f"{PORT}:8123" else a for a in args)
        result = super()._docker(*args, check=check)
        if args[0] == "run" and not result.returncode:
            self.owned = result.stdout.strip()
        return result

    def remove_container(self):
        if self.owned:
            self._docker("rm", "-f", self.owned)
            self.owned = None


def restart(ha, due):
    ha.ws.close()
    ha.ws = None
    ha._docker("stop", "--timeout", "30", ha.owned)
    if ha.ha_now() >= due:
        raise HAError("Container zu spät gestoppt")
    time.sleep(due + 2 - ha.ha_now())
    ha._docker("start", ha.owned)
    end = time.monotonic() + 120
    while time.monotonic() < end:
        try:
            if ha.rest("GET", "/api/config")["state"] == "RUNNING" and ha.try_state("cover.c1"):
                break
        except (OSError, HAError):
            pass  # HTTP-Endpunkt während des Hochfahrens noch nicht bereit
        time.sleep(1)
    else:
        raise HAError("HA nach Neustart nicht betriebsbereit")
    ha.ws = WSClient(ha.token)
    ha.ws.subscribe("call_service", ha._on_call_service)


def run(ha, evening):
    ha.start()
    print("HA", ha.rest("GET", "/api/config")["version"], CONTAINER, PORT)
    meta = ha.ws.call({"type": "blueprint/list", "domain": "automation"})["bptest/cover.yaml"]["metadata"]
    supported = "restart_catch_up" in meta["input"]["morning_section"]["input"]

    def clock(seconds):
        return ha.template("{{ (now() + timedelta(seconds=%d)).strftime('%%H:%%M:%%S') }}" % seconds).strip()

    # Ein echter 5-Minuten-Tick würde den gesetzten Beschattungsstatus beenden.
    until_tick = 300 - ha.ha_now() % 300
    if until_tick < 140:
        time.sleep(until_tick + 1)
    if not "00:02:00" <= clock(0) < "23:45:00":
        raise HAError("Test außerhalb des Tageswechsels starten")
    morning = "input_datetime.morning_1"
    later = "input_datetime.morning_we_1"
    past = "input_datetime.morning_2"
    cases = [
        # Name, erwartete Position, Eingaben. Alle starten bei 0 %.
        ("normal", 100, {}),
        ("default", 0, {}),
        ("disabled", 0, {"morning_enabled": False}),
        ("motion", 0, {"morning_motion_sensor": "binary_sensor.motion_1"}),
        ("soft", 0, {"morning_soft_duration": 5}),
        ("random", 0, {"morning_random_delay": 1}),
        ("elapsed", 0, {"morning_time": past}),
        ("frost", 85, {"frost_temp_sensor": "sensor.frost", "frost_max_position": 85}),
        ("pause", 0, {"pause_boolean": ["input_boolean.pause_1"]}),
        ("inverse", 0, {"pause_boolean": ["input_boolean.pause_2"], "pause_mode": "off_pauses"}),
        ("missing", 100, {"pause_boolean": ["input_boolean.pause_1", "input_boolean.deleted"]}),
        ("workday", 100, {"morning_time_weekend": later, "morning_workday_sensor": "binary_sensor.job"}),
        ("holiday", 0, {"morning_time_weekend": later, "morning_workday_sensor": "binary_sensor.holiday"}),
        ("manual", 40, {}),
        ("night", 0, {"night_mode_boolean": "input_boolean.night_1"}),
        ("time", 75, {"night_mode_source": "time", "night_close_time": clock(300), "morning_position": 75}),
        ("weather", 0, {"storm_enabled": True, "weather_entity": "weather.wind"}),
        ("shade", 0, {"shading_enabled": True, "shading_status_helper": "input_boolean.shade_1"}),
        ("heat", 0, {"solar_heating_enabled": True, "solar_heating_status_helper": "input_boolean.heat_1"}),
        ("door", 0, {"window_sensor": "binary_sensor.door"}),
        ("alarm", 100, {"emergency_sensors": ["binary_sensor.smoke"]}),
        ("timeout", 0, {"night_mode_source": "time", "night_close_time": clock(50)}),
        ("dusk", 0, {"night_mode_source": "sun", "night_earliest": clock(50), "night_latest": clock(120)}),
        ("nofrost", 0, {"frost_temp_sensor": "sensor.missing"}),
        ("no_wind", 0, {"storm_enabled": True, "storm_wind_sensor": "sensor.missing_wind"}),
        ("target", 0, {"morning_position": 0}),
        ("changed", 0, {"morning_time": "input_datetime.morning_3"}),
        ("rise", 0, {"morning_use_sun": True, "morning_sun_offset": 15}),
        ("latest", 0 if evening else 100, {"morning_use_sun": True, "morning_latest": clock(-60)}),
        ("offset", 0 if evening else 100, {"morning_use_sun": True, "morning_sun_offset": -60}),
    ]
    ha.set_state("sun.sun", "below_horizon", {"elevation": -10})
    for i, (name, _, extra) in enumerate(cases, 1):
        inputs = {"cover": f"cover.c{i}", "morning_time": morning, **extra}
        if name != "default" and supported:
            inputs["restart_catch_up"] = True
        ha.install_automation(name, name, inputs)
    for helper, seconds in [(later, 300), ("input_datetime.morning_3", 300), (past, -10800), (morning, 20)]:
        ha.service("input_datetime", "set_datetime", {"entity_id": helper, "time": clock(seconds)})
    original = ha.state(morning)
    due = float(ha.template("{{ as_timestamp(today_at(states('input_datetime.morning_1'))) }}"))
    restart(ha, due)
    mark = time.monotonic()
    if ha.state(morning) != original:
        raise HAError("Uhrzeit nicht wiederhergestellt")
    # Erst NACH dem Neustart ändern, damit die Schutzprüfungen nach der Wartezeit zählen.
    if evening:
        # Der heutige Sonnenaufgang war schon lange vor der Obergrenze.
        rise = ha.template("{{ (today_at('08:00') + timedelta(days=1)).isoformat() }}").strip()
    else:
        rise = ha.template("{{ (utcnow() + timedelta(minutes=10)).isoformat() }}").strip()
    ha.service("input_datetime", "set_datetime", {"entity_id": "input_datetime.morning_3", "time": original})
    ha.set_state("sun.sun", "below_horizon", {"elevation": -5, "next_rising": rise})
    ha.set_state("binary_sensor.job", "on")
    ha.set_state("binary_sensor.holiday", "off")
    ha.set_state("sensor.frost", "-5")
    ha.set_state("binary_sensor.smoke", "on")
    ha.set_state("weather.wind", "windy", {"wind_speed": 55})
    ha.set_state("binary_sensor.door", "unavailable")
    manual = next(i for i, (name, _, _) in enumerate(cases, 1) if name == "manual")
    ha.service("input_number", "set_value", {"entity_id": f"input_number.pos_{manual}", "value": 40})
    for key in ("pause", "night", "shade", "heat"):
        ha.service("input_boolean", "turn_on", {"entity_id": f"input_boolean.{key}_1"})
    if time.monotonic() - mark > 30:
        raise HAError("Testdaten zu spät gesetzt")
    time.sleep(68)
    failures = 0
    for i, (name, expected, _) in enumerate(cases, 1):
        cover = f"cover.c{i}"
        pos = ha.attr(cover, "current_position")
        calls = ha.cover_calls_since(mark, cover)
        trace = ha.trace_report(name)
        want = ["set_cover_position"] if expected and name != "manual" else []
        if name == "alarm":
            want = ["open_cover"]
        ok = (ha.state("automation." + name) == "on" and pos == expected and calls == want
              and "FEHLER" not in trace)
        print("PASS" if ok else "FAIL", name, pos, calls)
        if not ok:
            failures += 1
            print(trace)
    print(f"{len(cases)-failures}/{len(cases)} OK")
    return int(bool(failures))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--blueprint", default=REPO / "automations" / "cover_automation_v2.yaml", type=Path)
    parser.add_argument("--after-sunset", action="store_true", help="Sonnenaufgang erst am Folgetag simulieren")
    args = parser.parse_args()
    ha = RestartHA(args.blueprint.read_text())
    if ha._docker("ps", "-aq", "--filter", f"name=^/{CONTAINER}$").stdout.strip():
        raise SystemExit("Containername belegt")
    try:
        raise SystemExit(run(ha, args.after_sunset))
    finally:
        ha.stop()

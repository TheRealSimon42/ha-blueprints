# Home Assistant Blueprints by simon42

A collection of Home Assistant automation blueprints.

## Automations

### Intelligente Rollladensteuerung

**File:** `automations/cover_automation_v2.yaml`

Pro Fenster/Rollladen wird eine eigene Automation erstellt — gemeinsame Helfer
(Uhrzeit, Nachtmodus) wählen alle Instanzen identisch aus. Einziges Pflichtfeld
ist der Rollladen; der Fenstersensor ist optional (festverglaste Fenster!).

- Morgens öffnen: zur Uhrzeit (input_datetime-Helfer), zum Sonnenaufgang mit
  Verschiebung ("später von beiden", optional mit Obergrenze "spätestens um"), oder
  erst bei Bewegung im Raum; optional als sanftes Wecken in Schritten, mit Zufallsversatz
  (Anwesenheitssimulation) und an freien Tagen (Wochenende, Workday-Sensor) zu einer anderen Uhrzeit
- Fenster-Interaktion (offen/gekippt → Position, mit Rückfahr-Logik)
- Nachtmodus inkl. Lüftungsposition bei offenem Fenster und optionaler
  Nacht-Zielposition; Quelle wählbar: Helfer (input_boolean, Schedule oder
  Binärsensor), feste Uhrzeit oder Sonnenhöhe mit frühester und spätester Uhrzeit
- Notfall-Öffnen bei Rauch-/CO-/Gasalarm (fährt ganz auf und bleibt oben, solange der
  Alarm anliegt) — hat Vorrang vor allem
- Sturmschutz (Wetter-Entität oder Wind-Sensor, optionaler Panzer-Modus) — hat Vorrang
  vor allem außer dem Notfall-Öffnen
- Sonnenschutz/Beschattung anhand des Sonnenstands (Fenster-Geometrie, Temperatur-Schwelle
  mit Hysterese oder temperaturunabhängig als Blendschutz, optionaler Wetterlagen-Filter
  und Freigabe-Entität für PV/Lux/eigene Bedingungen, erkennt manuelle Eingriffe)
- Sonnenheizen für die Heizperiode (öffnet vergessene Rollos bei Sonne und Kälte,
  optional nur bei passender Wetterlage)
- Frostschutz (begrenzt Aufwärtsfahrten bei Frost — schützt festgefrorene Panzer)
- Moskito-Modus (Licht aus im Raum, wenn das Fenster nach Sonnenuntergang geöffnet wird)
- Actionable Notifications bei zu lange offenen/gekippten Fenstern

Mindestversion: Home Assistant 2026.11 (bedingte Formularfelder).

📖 **[Ausführliche Dokumentation](docs/cover_automation_v2.md)** — Einrichtung,
Funktionsweise (Sichtfeld-Geometrie, manuelle Eingriffe, Prioritäten), bekannte
Grenzen und FAQ.

[![Import Blueprint](https://my.home-assistant.io/badges/blueprint_import.svg)](https://my.home-assistant.io/redirect/blueprint_import/?blueprint_url=https://github.com/TheRealSimon42/ha-blueprints/blob/main/automations/cover_automation_v2.yaml)

> **Import-Hinweis:** Beim manuellen Import die URL der Blueprint-**Datei** verwenden
> (`https://github.com/TheRealSimon42/ha-blueprints/blob/main/automations/cover_automation_v2.yaml`),
> nicht die Repository-Adresse — sonst endet der Import in einem YAML-Fehler.
> Am einfachsten den Button oben nutzen.

> Hinweis: Die frühere Version (`cover_automation.yaml`, Zuordnung mehrerer Rollläden
> über zwei parallele Listen) wurde entfernt. Bereits importierte Kopien laufen lokal
> unverändert weiter; für Neues bitte die aktuelle Version oben verwenden.

### Synchronisiere Datum+Uhrzeit zu Uhrzeit-Helfer

**File:** `automations/convert_datetime_helper_to_time_helper.yaml`

Synchronisiert die Uhrzeit eines `input_datetime`-Helfers (mit Datum+Uhrzeit) in einen reinen Uhrzeit-Helfer. Nützlich, wenn man nur die Zeitkomponente braucht.

[![Import Blueprint](https://my.home-assistant.io/badges/blueprint_import.svg)](https://my.home-assistant.io/redirect/blueprint_import/?blueprint_url=https://github.com/TheRealSimon42/ha-blueprints/blob/main/automations/convert_datetime_helper_to_time_helper.yaml)

## Entwicklung

### Agent-Skill für die Blueprint-Entwicklung

**Folder:** `skills/ha-blueprint-dev/`

Ein Agent Skill für Claude (Code), der die Arbeitsweise, Patterns und Learnings aus der
Entwicklung dieser Blueprints destilliert — damit Weiterentwicklungen auf demselben
Niveau passieren, unabhängig davon, wer (oder welches Modell) sie umsetzt. Enthält:

- `SKILL.md` — Workflow, Kern-Regeln und die typischen Fallen (1-basierter `repeat.index`,
  `!input` in Templates, Selector-Defaults, Blueprint-Cache, Race Conditions bei `mode: parallel`)
- `references/patterns.md` — erprobte Baupläne (Status-Helfer, Manual-Override-Erkennung,
  Snapshot/Restore, Beschattungs-Geometrie, Notification-Routing u.a.)
- `scripts/validate_blueprint.py` — Linter für Blueprint-YAML, findet die häufigsten
  Fehlerklassen vor dem Deploy:
  `python3 skills/ha-blueprint-dev/scripts/validate_blueprint.py <blueprint.yaml>`

Installation für Claude Code: Ordner nach `~/.claude/skills/ha-blueprint-dev/` kopieren.
Einige Angaben in `SKILL.md` (HA-Share-Pfad, MCP-Tools, Repo-Workflow) sind auf das Setup
des Repo-Autors zugeschnitten und müssen ggf. ans eigene Setup angepasst werden.

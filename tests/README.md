# Verhaltenstest für die Rollladensteuerung V2

Der CI-Lauf prüft nur Syntax und Blueprint-Regeln (yamllint, prettier, `validate_blueprint.py`).
Dieser Test prüft das **Verhalten**: Er startet ein echtes Home Assistant in Docker, legt aus
dem Blueprint Automationen mit Test-Entitäten an, setzt Zustände (Fenster, Nachtmodus, Sonne,
Wind, Temperatur, Uhrzeit) und liest die Position des Rollladens. Er soll **vor jedem Merge**
laufen, weil Änderungen am Blueprint sofort in echten Wohnungen ankommen.

Die Erwartungen stammen aus `docs/cover_automation_v2.md` und den Input-Beschreibungen, nicht
aus dem Code des Blueprints. Jeder Fall nennt in seiner Beschreibung, was er prüft
(`python3 tests/cover_behaviour_test.py --list`).

## Voraussetzungen

- Docker läuft (hier: Colima), Image `ghcr.io/home-assistant/home-assistant:stable` ist lokal
  vorhanden oder wird beim ersten Lauf geladen.
- Python ab 3.9, keine zusätzlichen Pakete (nur Standardbibliothek).
- Der Container heißt standardmäßig `blueprint-test` (anders mit `BPTEST_CONTAINER=...`) und ist
  der einzige, den der Test anlegt und entfernt. Host-Port 18126 (anders mit `BPTEST_PORT=...`).
  Die temporäre HA-Konfiguration liegt in `tests/.ha-config/`, bei einem anderen Containernamen in
  `tests/.ha-config-<name>/` (gitignored, wird nach dem Lauf geleert) — Colima bindet nur das
  Home-Verzeichnis ein.

## Aufruf

```bash
python3 tests/cover_behaviour_test.py                       # alle Fälle, Blueprint aus dem Repo
python3 tests/cover_behaviour_test.py --blueprint /pfad/zur/cover_automation_v2.yaml
BPTEST_BLUEPRINT=/pfad/zur/datei.yaml python3 tests/cover_behaviour_test.py   # gleiches per Umgebung
python3 tests/cover_behaviour_test.py -k night              # nur Fälle, deren Name "night" enthält
python3 tests/cover_behaviour_test.py --real-ticks          # mit den echten 5-Minuten-Ticks
python3 tests/cover_behaviour_test.py --list                # Fälle mit Beschreibung
python3 tests/cover_behaviour_test.py --keep                # Container nach dem Lauf behalten
```

Mehrere Läufe gleichzeitig (z. B. zwei PR-Stände nebeneinander) brauchen je einen eigenen
Containernamen und Port; Konfiguration und Container kommen sich dann nicht in die Quere:

```bash
BPTEST_CONTAINER=bp-a BPTEST_PORT=18150 python3 tests/cover_behaviour_test.py &
BPTEST_CONTAINER=bp-b BPTEST_PORT=18151 python3 tests/cover_behaviour_test.py --blueprint /tmp/pr.yaml &
wait
```

Zwei Läufe mit demselben Namen entfernen sich gegenseitig den Container. Ist der Port beim Start
schon belegt, bricht der Test mit einer Meldung ab.

Laufzeit im schnellen Modus: gut eineinhalb Minuten (Start von Home Assistant etwa 4 Sekunden, der
Rest sind echte Wartezeiten). Ausgang `0` = alles grün, `1` = mindestens ein Fall rot, `2` = Testumgebung nicht startbar.
Mit `--blueprint` lässt sich dieselbe Fallliste gegen die Datei eines PR-Branches laufen
(`git show origin/<branch>:automations/cover_automation_v2.yaml > /tmp/pr.yaml`).

Die Fälle laufen parallel (jeder auf einem eigenen Prüfstand mit eigenem Rollladen und eigenen
Helfern), das Gesamtergebnis steht am Ende. Bei einem roten Fall gibt der Test die
Positionsverläufe und den Trace der Automation (Trigger, gewählte Zweige) aus.

## Was geprüft wird

Die Fälle decken folgende Gruppen ab: Nachtmodus (schließen, Zielposition, nur abwärts, offenes/gekipptes Fenster; Quelle
Helfer, feste Uhrzeit oder Sonnenhöhe mit frühester/spätester Uhrzeit),
Fenster-Interaktion (öffnen/kippen, Zurückfahren, Zeitfenster, „Schließen erzwingen“, Großschreibung,
„Öffnen wie Kippen“), Sturmschutz (Wetter-Entität, Panzer-Modus, erzwingen), Frostschutz, Morgens öffnen
(Uhrzeit, Nachtmodus-Vorrang, Nachholen, Bewegung mit Schalter oder Datum im Text-Helfer,
„Spätestens öffnen um“, Zufallsversatz, Uhrzeit an freien Tagen), Sonnenschutz (Start, Ende, manueller Eingriff,
Nachführen, Hysterese, Wetterlage, Lux-Sensor mit Quellenwechsel und Ausfall, Freigabe-Entität, Blendschutz, Glas-Kalibrierung, Dauer für manuelle Eingriffe), Sonnenheizen,
Pausieren, Notfall-Öffnen, Benachrichtigungen (Empfänger der Fenster-offen-Meldung, „Nur anwesend“, Abräumen
beim Schließen, Erinnerungen, Zusatz-Dienste) und ein Lauf mit nur dem Pflichtfeld, bei dem das HA-Log frei von Warnungen
und Fehlern sein muss. Mehrere Fälle sind Negativproben („es darf nichts passieren“) oder Gegenproben.

## Wie die Zeit behandelt wird

- **Sonnenhöhe (Nachtmodus nach Sonnenhöhe, „Spätestens öffnen um“):** `sun.sun` setzt der Test per API. Weil
  es nur eine `sun.sun` gibt, laufen diese Fälle seriell vor den übrigen und stellen den Sonnenstand danach
  zurück.
- **Uhrzeit-Fälle (Morgens öffnen):** echte Uhr. Der `input_datetime`-Helfer wird auf „jetzt + 5–12
  Sekunden“ gesetzt (HA-Ortszeit, abgefragt per Template) und der echte `time`-Trigger feuert.
  Grenze: Kurz vor Mitternacht warten die Fälle bis nach der Tagesgrenze.
  Die Fälle zum Zufallsversatz legen die Automation an, bevor sie die Uhrzeit setzen (das Anlegen
  wartet unter Last auf die anderen Fälle), und prüfen an der HA-Uhr, dass eine Änderung während der
  gewürfelten Wartezeit mindestens 3 Sekunden vor deren Ende ankam; sonst würfeln sie neu.
- **Fenster-Verzögerungen (2 s), Rückfahr-Zeitfenster (1 Minute):** echte Wartezeiten. Die
  beiden Fälle zum Zeitfenster (`window_open_beyond_timeout_no_restore`, `force_close_after_timeout`)
  brauchen deshalb je gut eine Minute und bestimmen die Gesamtlaufzeit.
- **5-Minuten-Takt (Sonnenschutz, Sonnenheizen):** Standard ist der **schnelle Modus**. Der Test
  ersetzt in einer Kopie des Blueprints die beiden `time_pattern`-Trigger `shading_tick` und
  `solar_heating_tick` durch ein Event und löst es selbst aus; alles andere (Bedingungen, Zweige,
  Aktionen) ist unverändert. Grenze: Der `time_pattern`-Trigger selbst und sein `enabled:` sind in diesem
  Modus nicht geprüft. Passt die Struktur der beiden Trigger nicht mehr zum erwarteten Text, bricht der
  Test mit einer Meldung ab, statt still etwas anderes zu testen. Mit `--real-ticks` bleibt der
  echte Trigger, und der Test wartet auf die echten Minuten :00/:05/:10 …, das dauert wegen drei
  aufeinanderfolgender Ticks 10 bis 15 Minuten (gemessen: 14 Minuten).
- **Benachrichtigung nach X Minuten:** Die Wartezeit der Fenster-offen-Meldung (mindestens 5 Minuten) ersetzt
  der Test in der Blueprint-Kopie durch 3 Sekunden. Die Test-Handys sind echte `mobile_app`-Registrierungen
  über die REST-API der App; ihren Standort melden sie per Webhook wie die App, und der Test abonniert ihren
  lokalen Push-Kanal (`mobile_app/push_notification_channel`) und prüft, was dort ankommt. `mobile_app` hängt
  neue Tracker an die Person des registrierenden Benutzers; der Test löst sie wieder und legt die Personen
  je Fall selbst an. Den Abstand der Erinnerungen (mindestens 5 Minuten) ersetzt der Test ebenso durch
  4 Sekunden; der Text der Erinnerung rechnet weiter mit den eingestellten Minuten.
- **Dauer für manuelle Eingriffe:** Die Blueprint-Kopie rechnet die eingestellte Dauer in Sekunden statt
  Minuten (5 Minuten = 5 Sekunden), damit der Fall das Ablaufen abwarten kann. Gemessen wird weiter ab
  `last_updated` des Rollladens.
- **Tageswechsel (00:00 Uhr):** Der feste Mitternachts-Trigger (Zurücksetzen des
  Bewegungs-Tagesmerkers beim Schalter) wird in der Blueprint-Kopie durch das Event `bp_test_midnight` ersetzt,
  das der Fall selbst auslöst. Beim Text-Helfer setzt der Test das Datum von gestern.
  Grenze wie beim Tick: der `time`-Trigger selbst ist nicht geprüft.
- **Wochentag (Uhrzeit an freien Tagen):** `now().weekday()` liest in der Blueprint-Kopie zuerst den
  Test-Zustand `sensor.bptest_weekday` (0 = Montag … 6 = Sonntag), sonst gilt der echte Wochentag. Weil
  das für alle Automationen der Testinstanz gilt, laufen die Fälle mit festem Wochentag seriell und setzen
  den Zustand danach zurück. Der Arbeitstag-Sensor ist dagegen ein gewöhnlicher Test-Zustand je Rig.
- Eine kontrollierte Uhr (z. B. libfaketime im Container) wurde nicht ausprobiert: Sie müsste in das
  Image nachinstalliert werden, und ein Zeitsprung auf der Monotonic-Uhr des asyncio-Loops gilt als
  heikel. Der Test kommt ohne aus.

## Neustart mit verpasster Morgenöffnung

`BPTEST_CONTAINER=bp-restart BPTEST_PORT=18162 python3 tests/cover_restart_test.py`
prüft den unveränderten Blueprint separat. Der Test stoppt seinen Docker-Container
vor der Öffnungszeit, startet ihn danach wieder und beobachtet die echten 60 Sekunden
Wartezeit. Auch hier wählt `--blueprint DATEI` eine Vergleichsfassung. Die Fälle
prüfen Positionen und die Fahrbefehle ab der erneuten WebSocket-Verbindung. Der
Sonnenstand ist simuliert. Mit `--after-sunset` den Lauf für den Sonderfall
wiederholen, dass der nächste Sonnenaufgang erst morgen ist. Den Test mit
eigenem Container und freiem Port außerhalb des Tageswechsels starten. Er wartet bei Bedarf den nächsten Fünfminutentakt ab,
damit der reguläre Sonnenschutz den gesetzten Testzustand nicht zurücksetzt.

## Selbsttest: erkennt der Test Fehler?

`--mutate NAME` macht an der Blueprint-Kopie absichtlich eine Stelle kaputt (die Datei im Repo bleibt
unverändert). Jede Mutation muss mindestens einen Fall rot machen:

| Name                      | Mutation                                                     |
| ------------------------- | ------------------------------------------------------------ |
| `restore-ignores-night`   | Nachtprüfung beim Zurückfahren nach dem Lüften entfernt      |
| `shading-end-position`    | Beschattung fährt am Ende auf 0 % statt auf die Zielposition |
| `frost-ignored-on-window` | Frostschutz beim Fenster-Öffnen abgeschaltet                 |
| `storm-ignores-window`    | Sturmschutz ignoriert offene Fenster                         |

## Bekannte Abweichungen

Zeigt ein Fall, dass das Verhalten der Doku widerspricht, wird er nicht angepasst, sondern in
`KNOWN_DEVIATIONS` (in `cover_behaviour_test.py`) mit Begründung eingetragen. Er zählt dann als
„bekannte Abweichung“ statt als Fehler; besteht er später unerwartet, meldet der Test das, damit der
Eintrag entfernt wird. Aktuell ist die Liste leer.

## Nicht abgedeckt

- Zustellung über die Push-Server von Apple/Google und der „Rollladen schließen“-Knopf direkt aus der
  Meldung (nur das Ereignis `mobile_app_notification_action` ist geprüft), der Moskito-Modus (Lichter eines
  Bereichs).
- Öffnen zum Sonnenaufgang (`sun`-Trigger, Offset) — der Sonnenaufgang lässt sich ohne Uhrsteuerung
  nicht herbeiführen.
- Echte Rollladen-Hardware: Der Test-Rollladen fährt sofort (Template-Cover über `input_number`),
  Fahrzeiten, `opening`/`closing` und Funkausfälle gibt es nicht.
- Neustart während des Lüftens (verlorene Szenen). Der Fall
  `night_time_after_restart` startet nur die Automation frisch, nachdem die Nacht-Uhrzeit vorbei ist.
- `unavailable`-Blips von Sensoren und mehrere Instanzen gleichzeitig am selben Status-Helfer.
- Kombinationen jenseits der einzelnen Fälle (Beschattung + Sonnenheizen am selben Fenster u. a.).

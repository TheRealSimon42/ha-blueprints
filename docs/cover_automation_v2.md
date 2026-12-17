# Intelligente Rollladensteuerung — Dokumentation

**Blueprint:** `automations/cover_automation_v2.yaml` · Mindestversion: Home Assistant 2026.11

[![Import Blueprint](https://my.home-assistant.io/badges/blueprint_import.svg)](https://my.home-assistant.io/redirect/blueprint_import/?blueprint_url=https://github.com/TheRealSimon42/ha-blueprints/blob/main/automations/cover_automation_v2.yaml)

## Konzept

**Eine Automation pro Fenster/Rollladen-Paar.** Du legst für jedes Fenster eine eigene
Instanz aus diesem Blueprint an und wählst dort genau einen Rollladen und — wenn
vorhanden — genau einen Fensterkontakt aus. Als Fensterkontakt funktionieren klassische
binäre Sensoren (offen/geschlossen) genauso wie Drei-Zustands-Sensoren
(offen/gekippt/geschlossen, auch mit großgeschriebenen Zuständen wie `Tilted`).
Gemeinsame Einstellungen — die Uhrzeit fürs morgendliche Öffnen, der Nachtmodus-Helfer,
die Wetter-Entität — sind Helfer, die du einfach in allen Instanzen identisch auswählst.

Warum so? Weil jedes Fenster eigene Eigenschaften hat (Ausrichtung, Größe, Balkontür
oder nicht) und weil damit jede Instanz für sich verständlich, testbar und abschaltbar
bleibt. Nur **ein** Feld ist Pflicht: der Rollladen. Der Fenstersensor ist optional —
festverglaste Fenster ohne Kontakt bekommen trotzdem Morgens-Öffnen, Nachtmodus,
Sturmschutz, Beschattung, Sonnenheizen und Frostschutz; nur die fensterbezogenen
Funktionen (Fenster-Interaktion, Benachrichtigungen, Moskito-Modus) entfallen dann.
Jedes Feature darüber hinaus ist per Schalter zuschaltbar.

## Einrichtung

1. **Blueprint importieren** (Button oben) und unter _Einstellungen → Automatisierungen
   & Szenen → Blueprints_ eine Instanz pro Fenster anlegen.
   Wichtig beim manuellen Import: die **URL der Blueprint-Datei** verwenden
   (`https://github.com/TheRealSimon42/ha-blueprints/blob/main/automations/cover_automation_v2.yaml`),
   nicht die Adresse des Repositories — die Repo-URL liefert eine HTML-Seite und
   endet in einem YAML-Fehler ("mapping values are not allowed here").
2. **Rollladen zuordnen** (und den Fenstersensor, falls es einen gibt) — mehr braucht
   es für den Start nicht.
3. **Je nach gewünschten Features Helfer anlegen** (_Einstellungen → Geräte & Dienste →
   Helfer_):
   - Morgens öffnen: ein `input_datetime`-Helfer, **nur mit Uhrzeit, ohne Datum**
     (ein Datum+Zeit-Helfer feuert nur ein einziges Mal!). Einer für alle Instanzen.
     Alternativ oder zusätzlich: "Mit dem Sonnenaufgang öffnen" aktivieren — es gilt
     dann der spätere der beiden Zeitpunkte. Wer an freien Tagen später öffnen will,
     legt einen zweiten solchen Helfer an (siehe "Abweichende Uhrzeit an freien Tagen").
   - Nachtmodus: ein `input_boolean` (z. B. "Nacht-Modus"), ein **Zeitplan-Helfer**
     (Schedule) oder ein beliebiger Binärsensor. Einer für alle Instanzen; "an" heißt
     Nacht. Mit einem Zeitplan-Helfer schließen die Rollläden automatisch zum
     Blockbeginn — ganz ohne eigene Zusatz-Automation. Ganz ohne Helfer geht es mit
     der **Quelle des Nachtmodus** "Feste Uhrzeit" oder "Sonnenhöhe" (siehe
     [Abends schließen](#abends-schließen-helfer-feste-uhrzeit-oder-sonnenhöhe)).
   - Sonnenschutz: ein `input_boolean` **pro Fenster** als Status-Speicher,
     Namensvorschlag: "Beschattung <Fenstername>".
   - Sonnenheizen: ein **weiterer** `input_boolean` pro Fenster (nicht denselben wie
     für den Sonnenschutz verwenden!).
4. Für Sonnenschutz/Sonnenheizen die **Fenstergeometrie** eintragen (Ausrichtung in
   Grad, Sichtfeld, Fensterhöhe, Brüstungshöhe; bei Vordach oder Balkon darüber die
   maximale Sonnenhöhe) — Details unten.

Das Formular zeigt nur, was gerade gebraucht wird: Die Detail-Felder von "Morgens
öffnen", Sonnenschutz, Sonnenheizen, Moskito-Modus und Sturmschutz erscheinen erst,
wenn der jeweilige Schalter "… aktivieren" eingeschaltet ist ("Verschiebung zum
Sonnenaufgang" zusätzlich erst mit "Mit dem Sonnenaufgang öffnen"). Ausgeblendete
Felder verwendet Home Assistant mit ihrem Standardwert; bereits eingetragene Werte
gelten wieder, sobald der Schalter an ist. Die Wetter-Entität (Abschnitt Sturmschutz)
und der Außentemperatur-Sensor (Abschnitt "Fenstergeometrie & Sonnenausrichtung")
bleiben immer sichtbar, weil mehrere Features sie nutzen.

Fehlt ein zwingend nötiger Helfer bei aktiviertem Feature, meldet sich die Automation
selbst: Eine dauerhafte Benachrichtigung in Home Assistant benennt das betroffene
Fenster, bis der Helfer gesetzt oder das Feature deaktiviert ist.

## Die Features im Überblick

| Feature             | Was es tut                                                                                                                                                                                           | Voraussetzung                                                        |
| ------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | -------------------------------------------------------------------- |
| Morgens öffnen      | Fährt zur eingestellten Uhrzeit und/oder zum Sonnenaufgang auf die Zielposition (nur wenn geschlossener); optional erst bei der ersten Bewegung im Raum und an freien Tagen zu einer anderen Uhrzeit | `input_datetime`-Helfer (nur Uhrzeit) und/oder Sonnenaufgangs-Option |
| Sanftes Wecken      | Öffnet morgens in Schritten über eine wählbare Dauer statt in einem Zug (nicht beim Öffnen per Bewegung)                                                                                             | Rollladen mit Positionsangabe                                        |
| Zufallsversatz      | Öffnet morgens zufällig bis zu X Minuten später (nicht beim Öffnen per Bewegung) — wirkt bei Abwesenheit bewohnt                                                                                     | — (Regler, Standard 0 = aus)                                         |
| Fenster-Interaktion | Kippen → Lüftungsposition, Öffnen → ganz auf (optional: wie Kippen behandeln); nach dem Schließen zurück in die Ausgangsposition                                                                     | Fenstersensor                                                        |
| Nachtmodus          | Schließt beim Einschalten des Helfers, zur festen Uhrzeit oder nach Sonnenhöhe (wahlweise auf eine Nacht-Zielposition); offene/gekippte Fenster bekommen eine Lüftungsposition                       | Helfer (`input_boolean`, Zeitplan, Binärsensor) oder keiner          |
| Sturmschutz         | Fährt bei Starkwind hoch (oder im Panzer-Modus herunter)                                                                                                                                             | Wetter-Entität oder Wind-Sensor                                      |
| Sonnenschutz        | Beschattet anhand des Sonnenstands so, dass die Sonne höchstens X m in den Raum fällt; öffnet nach Ende wieder; optional an eine Freigabe-Entität (PV, Lux, …) gekoppelt                             | Status-Helfer, Geometrie, Temperaturquelle; optional Zeitfenster     |
| Sonnenheizen        | Öffnet im Winter vergessene Rollos, wenn Sonne ins Fenster scheint und es kalt ist                                                                                                                   | eigener Status-Helfer, Geometrie                                     |
| Notfall-Öffnen      | Fährt bei Rauch-/CO-/Gasalarm sofort ganz auf und hält den Rollladen oben, solange der Alarm anliegt (Fluchtweg, Zugang für die Feuerwehr)                                                           | Rauchmelder o. Ä. als Binärsensor (optional)                         |
| Frostschutz         | Begrenzt bei Frost alle automatischen Aufwärts-Fahrten auf eine schonende Maximal-Position (festgefrorener Panzer)                                                                                   | Außentemperatur-Sensor                                               |
| Moskito-Modus       | Schaltet beim Fensteröffnen nach Sonnenuntergang die Lichter im Raum aus (mit Ausnahmen)                                                                                                             | Fenstersensor                                                        |
| Benachrichtigungen  | Meldet zu lange offene/gekippte Fenster aufs Handy, mit "Rollladen schließen"-Button; verschwindet automatisch beim Schließen; optional Erinnerungen, Alexa & Co.                                    | Companion-App-Geräte oder Notify-Dienste, Fenstersensor              |
| Pausieren           | Hält die komplette Automation an, solange ein Helfer eingeschaltet ist — z.B. während Videoaufnahmen oder wenn Gäste schlafen                                                                        | `input_boolean`-Helfer (optional)                                    |

**Prioritäten:** Ganz oben steht das **Notfall-Öffnen**: Meldet ein Rauchmelder
Alarm, fährt der Rollladen ganz auf — ohne Rücksicht auf Pause, Fensterzustand,
Sturm (auch Panzer-Modus) und Frost — und bleibt oben, bis alle Melder wieder aus
sind. Danach kommt der **Sturmschutz**: Bei Starkwind bewegen weder Morgens-Öffnen
noch der Start einer Beschattung, Sonnenheizen oder das Zurückfahren nach dem Lüften
den Rollladen, und auch der Pausier-Helfer hält ihn nicht auf (Schutz der Hardware
geht vor). Einige Schließ- und End-Fahrten prüfen den Wind allerdings nicht und fahren
auch bei Sturm, vor allem der Beginn des Nachtmodus (Details unter
[Bekannte Grenzen](#bekannte-grenzen)). Danach kommt die Pause (solange ihr Helfer an ist, passiert sonst gar nichts),
dann der Nachtmodus (nachts wird nicht beschattet, nicht geheizt und beim
Fensteröffnen nur bis zur Lüftungsposition geöffnet), dann der Frostschutz als
Begrenzer aller Öffnungs-Fahrten, dann erst die Komfort-Features.

## Verhalten verstehen

### Morgens öffnen: Uhrzeit, Sonnenaufgang, Bewegung

Der Klassiker ist die feste Uhrzeit über den `input_datetime`-Helfer. Mit
**"Mit dem Sonnenaufgang öffnen"** kommt die Astro-Variante dazu: Geöffnet wird zum
Sonnenaufgang (plus/minus einstellbarer Verschiebung), aber **nie vor** der
eingestellten Uhrzeit — es gilt der spätere der beiden Zeitpunkte. Im Sommer schützt
die Uhrzeit also vor dem 5-Uhr-Sonnenaufgang, im Winter wartet das Öffnen auf die
tatsächliche Helligkeit. Ohne gesetzten Uhrzeit-Helfer zählt allein der Sonnenaufgang.

Nach oben begrenzt **"Spätestens öffnen um"** den Sonnenaufgangs-Modus: Liegt der
Sonnenaufgang (plus Verschiebung) später, öffnet der Rollladen spätestens zu dieser
Uhrzeit. Beispiel mit Uhrzeit 07:00, Obergrenze 08:00 und ohne Verschiebung: Im Juni
öffnet er um 07:00, Anfang Oktober mit dem Sonnenaufgang gegen 07:30, im Dezember um
08:00 statt erst gegen 08:15. Liegt die Obergrenze vor oder gleich der Uhrzeit, gilt
die Uhrzeit. Der Standard 00:00:00 bedeutet: keine Obergrenze.

Ein aktiver **Nachtmodus hat dabei Vorrang**: Liegt der Öffnungszeitpunkt noch im
Nacht-Block (Sommer-Sonnenaufgang um 5, Schedule sagt bis 6:30 Nacht), öffnet der
Rollladen nicht — stattdessen holt das **Ende des Nachtmodus** das verpasste Öffnen
nach. Ein Zeitplan-Helfer als Nachtmodus steuert damit beides: Schließen zum
Blockbeginn, Öffnen zum Blockende (sofern der reguläre Öffnungszeitpunkt schon
vorbei ist).

Für selten genutzte Räume (Gästezimmer, Hobbyraum) gibt es **"Morgens nur bei
Bewegung öffnen"**: Mit gesetztem Bewegungs-/Präsenzsensor öffnet der Rollladen
morgens nicht automatisch, sondern erst bei der ersten Bewegung im Raum — frühestens
zur Uhrzeit-Untergrenze, nur tagsüber, nicht bei aktivem Nachtmodus und nur, solange
der Rollladen noch (nacht-)geschlossen ist. Wird der Raum den ganzen Tag nicht
betreten, bleibt der Rollladen unten und auch die Abend-Fahrt entfällt (er ist ja
schon zu).

Mit einem eigenen **"Status-Helfer für Bewegungs-Öffnen"** pro Rollladen
öffnet er bei Bewegung nur einmal am Tag. Schließt du danach von Hand, etwa zum
Filmeschauen, bleibt er bei der nächsten Bewegung zu. Steht der Rollladen
bereits auf der Zielposition oder höher, bleibt die Öffnung für später frei.

- Ein Text-Helfer (`input_text`) speichert das lokale Datum der letzten
  Bewegungsöffnung (`JJJJ-MM-TT`). Nur das heutige Datum sperrt eine weitere
  Öffnung. So klappt es auch, wenn Home Assistant um Mitternacht aus ist.
  Der Helfer sollte zehn Zeichen zulassen und keinen festen Startwert haben.
- Ein Schalter (`input_boolean`) funktioniert wie bisher. Die Automation
  schaltet ihn um 00:00 Uhr aus.

### Abweichende Uhrzeit an freien Tagen (Wochenende, Feiertage, Ferien)

Mit einem zweiten `input_datetime`-Helfer (nur Uhrzeit) im Feld **"Abweichende Uhrzeit
an freien Tagen"** öffnet der Rollladen an freien Tagen zu dieser Uhrzeit statt zur
normalen, z. B. werktags 6:30 und am Wochenende 9:00. Die Uhrzeit für freie Tage ersetzt
die normale an diesen Tagen überall, wo sie wirkt: beim Öffnen zur Uhrzeit, als
"frühestens ab" für den Sonnenaufgang und für das Öffnen bei Bewegung und beim Nachholen
am Ende des Nachtmodus (endet die Nacht samstags um 7:00 und die Uhrzeit für freie Tage
ist 9:00, öffnet der Rollladen um 9:00). Mit der Nachtmodus-Quelle "Feste Uhrzeit" oder
"Sonnenhöhe" endet die Nacht an freien Tagen entsprechend erst zur Uhrzeit für freie Tage.

Freie Tage sind ohne weitere Einstellung **Samstag und Sonntag**. Mit dem
**Arbeitstag-Sensor** bestimmt stattdessen ein Sensor, welche Tage frei sind: Er meldet
an Arbeitstagen "an" und an freien Tagen "aus". Der Binärsensor der
[Workday-Integration](https://www.home-assistant.io/integrations/workday/) kennt
Wochenende und Feiertage deines Bundeslands. Schulferien oder Urlaub kommen über einen
eigenen Template-Binärsensor dazu, der z. B. Workday und einen Kalender oder einen
`input_boolean` "Urlaub" verknüpft. Weil die Helfer pro Instanz gewählt werden, kann das
Kinderzimmer einen anderen Arbeitstag-Sensor nutzen als das Elternschlafzimmer
(Schulferien hier, Arbeitstage dort).

Leer gelassen gilt wie bisher die normale Uhrzeit an allen Tagen. Ist der Helfer für
freie Tage nicht verfügbar, gilt ebenfalls die normale Uhrzeit, und ist der
Arbeitstag-Sensor nicht verfügbar, gelten Samstag und Sonntag als frei.

### Morgens nach einem Neustart öffnen

Fällt die Öffnungszeit in ein Update von Home Assistant, kannst du die Fahrt
mit **"Morgens nach einem Neustart öffnen"** nachholen lassen. Der Schalter ist
standardmäßig aus. Eine Minute nach dem Start prüft die Automation einmalig,
ob die heutige Öffnungszeit schon vor dem Start lag und höchstens zwei Stunden
zurückliegt. Das Neuladen der Automationen löst die Prüfung nicht aus.

Es gilt die Uhrzeit für den heutigen Tag, bei Bedarf mit Sonnenaufgang,
Verschiebung und „Spätestens öffnen um“. Ist die Sonne schon aufgegangen, schätzt
die Automation den heutigen Aufgang aus dem nächsten Aufgang minus 24 Stunden.
Das kann um einige Minuten abweichen. Nach Sonnenuntergang oder bei unklaren
Sonnendaten holt der Sonnenaufgangs-Modus keine Fahrt nach. Ändert sich die
gewählte Uhrzeit während der Wartezeit, entfällt das Nachholen ebenfalls.

Der Rollladen fährt nur nach oben, höchstens bis zur Zielposition oder zur
niedrigeren Frostgrenze. Er muss eine verlässliche Position melden und während
der Wartezeit unverändert bleiben. Auch eine bloße Aktualisierung eines Attributs
kann das Nachholen verhindern. Ein eingerichteter Fensterkontakt muss „zu“ melden.
Bei Nachtmodus, Pause, Alarm, Sturm, laufender Beschattung oder Sonnenheizen
entfällt die Fahrt. Das gilt auch bei fehlenden Werten der gewählten Wind- oder
Frostquelle. Mit Bewegungssensor, sanftem Öffnen oder Zufallsverzögerung bleibt
es beim bisherigen Verhalten ohne Nachholen nach einem Neustart.

**Wichtig für Schlafräume:** Home Assistant kann die verpasste Fahrt nicht von
einem absichtlich geschlossenen Rollladen unterscheiden. Wenn du ihn vor einem
Neustart von Hand geschlossen hast, kann er sich im Zeitfenster wieder öffnen.
Lass die Option aus, wenn er in diesem Fall unten bleiben soll.

### Abends schließen: Helfer, feste Uhrzeit oder Sonnenhöhe

Die **Quelle des Nachtmodus** legt fest, was die Nacht beginnen lässt:

- **Helfer** (Standard, wie bisher): ein `input_boolean`, Zeitplan-Helfer oder
  Binärsensor, gemeinsam für alle Fenster. Die Nacht dauert, solange er an ist; sein
  Ende holt ein blockiertes Morgens-Öffnen nach (siehe oben). Für alles Seltenere
  (Werktage, Ferien, zweistufiges Schließen) bleibt der Helfer der Weg.
- **Feste Uhrzeit**: Dieser Rollladen schließt zur eingestellten Uhrzeit ("Nachtmodus
  um", Standard 22:00), ganz ohne Helfer.
- **Sonnenhöhe**: Die Nacht beginnt, sobald die Sonne abends unter die eingestellte
  Höhe sinkt — nie vor "Nachtmodus frühestens um" (Standard 18:00) und spätestens zu
  "Nachtmodus spätestens um" (Standard 22:30).

Bei Uhrzeit und Sonnenhöhe endet die Nacht mit dem morgendlichen Öffnen: zur Uhrzeit
für morgendliches Hochfahren, mit "Mit dem Sonnenaufgang öffnen" zum späteren von
Uhrzeit und Sonnenaufgang (plus Verschiebung, höchstens bis "Spätestens öffnen um"),
ohne beides zum Sonnenaufgang. Ist "Morgens öffnen" ausgeschaltet, endet sie mit dem
Sonnenaufgang. Weil diese Nacht genau mit dem Öffnen endet, blockiert sie es nie.

In allen drei Fällen verhält sich die Nacht gleich: keine Beschattung, kein
Sonnenheizen, kein Bewegungs-Öffnen, ein offenes Fenster bekommt die Lüftungsposition,
ein gekipptes die Kipp-Position (oder mit dem Schalter die Zielposition für nachts),
und nach dem Lüften fährt der Rollladen wieder in die Nachtposition. Endet eine Pause
oder ein Notfall in der Nacht, wird das Schließen nachgeholt. Uhrzeit und Sonnenhöhe
sind dafür als **Zustand** umgesetzt, nicht nur als Auslöser: Nach einem Neustart von
Home Assistant gilt die Nacht weiter. Wie beim Helfer schließt ein Neustart den
Rollladen aber nicht erneut, ein nachts von Hand geöffneter Rollladen bleibt offen.

**Nacht-Zielposition nur abwärts anfahren** ist standardmäßig aus. Hast du
beispielsweise 30 % als Ziel eingestellt, fährt ein schon geschlossener
Rollladen nachts wieder auf 30 %. Mit dem Schalter bleibt er zu. Steht er schon
auf 30 %, bekommt er keinen weiteren Befehl. Von 80 % fährt er auf 30 %.

Das gilt auch nach einer Pause, nach einem Alarm, beim Schließen des Fensters
und bei einer Kippmeldung, wenn du dafür die Nacht-Zielposition gewählt hast.
Die Lüftungspositionen und das Notfall-Öffnen bleiben unverändert. Meldet ein
eingerichteter Kontakt offen oder ist sein Zustand unklar, gilt das bisherige
Verhalten, damit eine vorgesehene Öffnung an einer Tür möglich bleibt.
Der Schalter schützt nicht vor dem Aussperren. Bei Ziel 0 % oder ohne
Positionsangabe schließt der Rollladen wie bisher ganz.

Anhaltswerte für die Sonnenhöhe (Elevation aus der Standard-Integration "Sonne",
`sun.sun`); eine Gradzahl entspricht übers Jahr etwa derselben Helligkeit:

| Sonnenhöhe | Bedeutung                                                          |
| ---------- | ------------------------------------------------------------------ |
| +5° … +10° | Sonne noch ein Stück über dem Horizont, es ist hell                |
| 0°         | etwa Sonnenuntergang (offiziell: −0,83°)                           |
| −3°        | mitten in der bürgerlichen Dämmerung (Standard für den Nachtmodus) |
| −6°        | Ende der bürgerlichen Dämmerung — ohne Licht wird es dunkel        |
| −12°       | Ende der nautischen Dämmerung, praktisch Nacht                     |

Beispiel mit 18:00, 22:30 und −3°: Im Winter steht die Sonne um 18:00 längst tief
genug, der Rollladen schließt um 18:00. Im Juni sinkt sie gegen 22:00 unter −3°, dann
schließt er um 22:00. Wo es im Hochsommer kaum dunkel wird, schließt er spätestens um
22:30. Liegt "frühestens" nicht vor "spätestens", gilt "frühestens". Home Assistant
aktualisiert die Sonnenhöhe nur alle paar Minuten, der Rollladen fährt deshalb ein
paar Minuten nach dem rechnerischen Zeitpunkt. Helligkeit (Lux-Sensor) als weitere
Quelle ist geplant; bis dahin geht das über einen Template-Binärsensor als Helfer.

### Sanftes Wecken

Gedacht fürs Schlafzimmer: Statt dass es zur Weckzeit schlagartig hell wird, fährt der
Rollladen über die eingestellte Dauer ("Sanftes Öffnen über" im Abschnitt _Morgens
öffnen_) in Schritten nach oben — ein Lichtwecker mit echtem Tageslicht. Der erste
Schritt kommt zur Weckzeit (Uhrzeit, Sonnenaufgang oder Ende des Nachtmodus), die
Zielposition ist nach Ablauf der Dauer erreicht. Damit der Motor nicht im Sekundentakt
anläuft, ist jeder Schritt mindestens 5 % groß und es gibt höchstens einen pro Minute:
Bei 30 Minuten von 0 auf 100 % sind das 20 Schritte zu 5 %, etwa alle eineinhalb
Minuten. 0 Minuten (Standard) öffnet wie bisher in einem Zug. Das Öffnen bei Bewegung
fährt immer in einem Zug: Dann ist schon jemand im Raum und will Licht — und jede
weitere Bewegung würde ein zweites Wecken anstoßen, solange der Rollladen noch fast zu
ist.

Gefahren wird von der aktuellen Position bis zur **Zielposition für morgens** (bei
Frost höchstens bis zur Maximal-Position des Frostschutzes) — beide Einstellungen
ergänzen sich. Wer nur bis 60 % wecken möchte, stellt die Zielposition auf 60 %. Wie
beim normalen Öffnen passiert nichts, wenn der Rollladen schon mindestens so weit offen
steht.

Das sanfte Öffnen bricht ab, sobald etwas anderes übernimmt — der Rest wird dann nicht
mehr gefahren:

- Der Rollladen wird zwischen zwei Schritten bewegt (Wandtaster, App, andere
  Automatik): Die Ist-Position weicht um 5 % oder mehr — also mindestens eine
  Schrittweite — vom zuletzt befohlenen Schritt ab. Geprüft wird erst, wenn der
  Rollladen wieder steht.
- Sturm kommt auf — der Sturmschutz hat Vorrang.
- Die Pause wird aktiv (nach ihrem Ende wird nicht weitergeweckt).
- Der Nachtmodus wird wieder eingeschaltet.
- Das Fenster wird geöffnet oder gekippt — dann übernimmt die Fenster-Interaktion.
- Die Beschattung setzt ein (heißer Sommermorgen) — sie übernimmt und läuft ganz normal
  weiter.

War der Nachtmodus beim Start noch an oder das Fenster über Nacht gekippt, stört das
nicht: Es zählt nur, was sich während des Weckens ändert. Öffnet Sonnenheizen den
Rollladen, endet das Wecken ebenfalls (die Fahrt zählt als Eingriff) — der Rollladen
steht dann auf der Sonnenheizen-Position.

Nach einem Abbruch bleibt der Rollladen dort, wo ihn der Eingriff hingefahren hat. Beim
Fenster heißt das: Wird es während des Weckens gekippt oder geöffnet und später wieder
geschlossen, fährt die Fenster-Interaktion wie gewohnt auf ihre gemerkte
Ausgangsposition zurück — typischerweise den zuletzt erreichten Schritt. Der Rest des
Weckens wird nicht nachgeholt.

Grenzen:

- Ein **Neustart** von Home Assistant oder ein **Neuladen der Automation** (z. B. nach dem
  Speichern) während des Weckens bricht es ab. Der Rollladen bleibt auf dem zuletzt
  erreichten Schritt stehen, nachgeholt wird nicht.
- **Mehrere Instanzen laufen unabhängig:** Wählen mehrere Fenster denselben
  Uhrzeit-Helfer, starten alle gleichzeitig, jede mit ihrer eigenen Dauer und
  Zielposition. Ein Eingriff an einem Rollladen bricht nur dessen Wecken ab.
- Nötig ist ein Rollladen, der seine Position und seinen Fahrzustand verlässlich meldet.
  Ohne Positionsangabe wird wie bisher in einem Zug geöffnet. Meldet ein Rollladen nach
  der Fahrt eine deutlich andere Position als befohlen oder bleibt er auf "öffnet"
  hängen, bricht das Wecken nach dem ersten Schritt ab.

### Zufallsversatz morgens (Anwesenheitssimulation)

Mit **"Zufällige Verzögerung (max.)"** im Abschnitt _Morgens öffnen_ würfelt jede
Instanz jeden Morgen neu eine Wartezeit zwischen 0 und dem eingestellten Wert
(sekundengenau) und öffnet erst danach, nur später, nie früher. Bei Abwesenheit wirkt
das Haus dadurch bewohnt, weil die Rollläden nicht jeden Tag zur selben Minute fahren,
und mehrere Rollläden fahren nicht im Gleichschritt los (manche Funk-Systeme
verschlucken gleichzeitige Befehle). Die Verzögerung gilt für Uhrzeit, Sonnenaufgang
und das Ende des Nachtmodus, nicht für das Öffnen bei Bewegung: Wer den Raum betritt,
ist da und will Licht. Standard ist 0, dann gibt es keinen Warteschritt (bisheriges
Verhalten). Mit sanftem Wecken beginnt das schrittweise Öffnen nach der Wartezeit.

Nach der Wartezeit bewertet die Automation die Lage neu, statt blind zu fahren:

- **Pause oder Notfall:** Ist die Automatik inzwischen pausiert oder meldet ein
  Notfall-Sensor, entfällt das Öffnen. Es wird nicht nachgeholt.
- **Nachtmodus wieder an** (Quelle "Helfer"): Das Öffnen entfällt, der Nachtmodus hat
  wie beim Öffnen ohne Verzögerung Vorrang.
- **Beschattung begonnen:** Hat die Beschattung erst während der Wartezeit eingesetzt,
  entfällt das Öffnen, sonst führe der Rollladen hoch und beim nächsten Takt gleich
  wieder herunter.
- **Sturm, Frostschutz, Position:** werden wie immer erst direkt vor der Fahrt geprüft,
  also nach der Wartezeit. Fällt die Temperatur in dieser Zeit auf oder unter die
  Frostschwelle, öffnet der Rollladen höchstens bis zur Frostgrenze. Steigt sie
  wieder darüber, gilt die eingestellte Morgenposition.

Abends gibt es (noch) keinen Zufallsversatz; der Nachtmodus schließt wie bisher sofort.

### Frostschutz

Bei Minusgraden frieren Rollladenpanzer gern am Fensterbrett oder in den
Führungsschienen fest; fährt der Motor dann auf Anschlag, reißen Gurt oder Lamellen.
Sobald ein Außentemperatur-Sensor im Frostschutz-Abschnitt gesetzt ist (es darf
derselbe sein wie beim Sonnenschutz), werden bei Temperaturen auf/unter der Schwelle
**automatische Aufwärtsfahrten** am Morgen, beim Lüften, am Ende der Beschattung,
beim Sonnenheizen und bei Sturm auf die eingestellte Maximal-Position
(Standard 90 %) begrenzt. Die letzten Prozent, die den festgefrorenen Panzer
abreißen würden, entfallen. Schließen ist immer uneingeschränkt erlaubt; eine
Hysterese braucht es nicht, weil nur einzelne Fahrten begrenzt werden und nichts
zyklisch nachregelt.

**Bei Sturm** fährt der Rollladen bei Frost nur dann zur Grenze, wenn er
stillsteht und eine verlässliche Position darunter meldet. Bei einer Grenze
von 85 % öffnet er von 84 % auf 85 %. Bei 85 % oder 97 % bleibt er stehen.
Während einer Fahrt oder bei geschätzter oder ungültiger Position entfällt
die Zielfahrt. Reine Auf/Zu-Geräte ohne Positionsangabe erhalten weiterhin
den Öffnungsbefehl. Der Panzer-Modus und das Notfall-Öffnen bleiben unverändert.

**Beim Sonnenheizen** begrenzt Frost nur die Aufwärtsfahrt. Mit dem Grenzwert
„heruntergelassen“ bei 95 %, Ziel 100 % und Frostgrenze 85 % öffnet der
Rollladen von 84 % auf 85 %. Bei 85 % oder 94 % bleibt er stehen. Auch bei
laufendem Motor oder unzuverlässiger Position entfällt bei Frost die Fahrt.
Ohne Fahrbefehl bleibt der Status-Helfer aus. Nach dem Auftauen kann das
Sonnenheizen bei der nächsten Prüfung öffnen.

Wählst du ein Ziel unter dem Grenzwert „heruntergelassen“, kann der Rollladen
auch abwärts fahren. Von 94 % auf 90 % fährt er dann genau bis 90 %, selbst
bei einer Frostgrenze von 85 %. ⚠️ **Aussperr-Gefahr!** Das gilt auch bei
geöffneter Tür. Wenn er nur öffnen soll, wähle das Ziel mindestens so hoch
wie den Grenzwert.

**Am Ende der Beschattung** begrenzt der Frostschutz nur das Öffnen. Bei einer
Grenze von 90 % und einer Zielposition von 100 % öffnet ein Rollladen von 30 %
auf 90 %. Steht er schon bei 95 %, bleibt er dort. Eine gewünschte Fahrt von
100 % auf 95 % endet bei 95 %. Fehlt die Positionsmeldung, entfällt bei Frost
die Fahrt zu einem Ziel oberhalb der Grenze.

### Sichtfeld und Geometrie

![Sichtfeld-Erklärung](https://cdn.jsdelivr.net/gh/TheRealSimon42/ha-blueprints@main/images/sichtfeld_beschattung.svg)

Die Ausrichtung ist die Himmelsrichtung des Fensters in Grad (180 = Süd). Das
Sichtfeld (Standard 90° je Seite) beschreibt das geometrische Maximum: Bei 90°
Abweichung steht die Sonne in der Fassadenebene und kann das Fenster gerade noch
treffen. Verkleinere es nur, wenn real etwas im Weg steht (Laibung, Balkon,
Nachbarhaus). Sehr flach einfallende Sonne wird automatisch milder behandelt — je
schräger der Winkel, desto weiter oben bleibt der Rollladen. Links/rechts gilt von
innen am Fenster stehend: Beim Südfenster ist links die Vormittagsseite (Osten).

Nach oben begrenzt die **maximale Sonnenhöhe** (Standard 90° = keine Einschränkung)
das Sichtfeld — gedacht für Fenster mit Vordach, Balkon oder Dachüberstand darüber.
Steht die Sonne höher, gilt sie als nicht "im Fenster": Das Vordach schattet die
steile Mittagssonne ohnehin ab, Verdunkeln wäre unnötig. Steigt die Sonne mittags
über die Grenze, endet eine laufende Beschattung regulär (Fahrt auf die Position nach
der Beschattung, eine Eingriffs-Sperre fällt weg) und beginnt am Nachmittag neu,
sobald die Sonne wieder darunter sinkt. Für Sonnenheizen gilt die Grenze genauso:
Der Nachmittag zählt dort als neuer Durchgang, ein zwischendurch wieder
heruntergelassener Rollladen wird dann erneut geöffnet.

Den Wert ermittelst du am einfachsten durch Beobachten: Ab welcher Sonnenhöhe
(Attribut `elevation` von `sun.sun`) liegt die Glasfläche komplett im Schatten? Als
Faustformel: arctan(Höhe der Vordachkante über der Glas-Unterkante ÷ Vordach-Tiefe)
— ein 1,5 m tiefer Balkon, dessen Unterkante 1,6 m über der Glas-Unterkante liegt,
schattet das Glas ab etwa 47° komplett ab. Die maximale muss über der minimalen
Sonnenhöhe liegen. Die Grenze wirkt auf die reine Sonnenhöhe, nicht auf den Winkel zur
Fassade: Bei sehr schräg einfallender Sonne schattet ein Vordach real etwas früher ab.

Eine Hysterese gibt es an dieser Grenze bewusst nicht: Die Sonnenhöhe wird berechnet,
nicht gemessen, und überschreitet die Grenze höchstens einmal pro Tag in jede
Richtung — ein Pendeln ist ausgeschlossen. An Tagen, an denen die Sonne mittags nur
knapp über die Grenze steigt, ist die Mittagspause entsprechend kurz.

Aus Fensterhöhe, Brüstungshöhe und der maximal erlaubten Sonneneinfall-Tiefe berechnet
die Automation alle 5 Minuten die Position, bei der die Sonne höchstens bis zur
eingestellten Tiefe auf den Boden fällt, und führt den Rollladen der Sonne nach.

Standardmäßig nimmt die Berechnung an, dass die Motor-Prozente des Rollladens linear
der freien Glasfläche entsprechen. Real hat der Laufweg aber Totzonen: Unten sitzt der
Panzer irgendwann auf und nur noch die Lamellen schließen sich, oben wird nur noch in
den Kasten eingezogen. Mit der **Glas-Kalibrierung** (Aufsetz-Punkt und oberer
Glas-Endpunkt im Sonnenschutz-Abschnitt) rechnet die Beschattung in echter Glasfläche:
Aufsetz-Punkt ermitteln = Rollladen langsam herunterfahren, bis der Lichtspalt unten
gerade verschwindet. Netter Nebeneffekt: Die Beschattung fährt dann nie unter den
Aufsetz-Punkt — die Lamellen bleiben immer offen.

### Sonnenschutz nach Helligkeit oder Wetterlage

Wähle im Sonnenschutz einen **Helligkeitssensor** aus, der Lux meldet. Bei
den Standardwerten beginnt die Beschattung ab 10.000 lx. Sinkt die Helligkeit,
hält der Rollladen seine Position, bis der Sensor 8.000 lx oder weniger meldet.
Dann endet die Beschattung. Den Abstand von 2.000 lx kannst du als Hysterese
einstellen. Wähle ihn kleiner als die Startschwelle. Bei einem Startwert
von 500 lx und 2.000 lx Hysterese endet die Beschattung durch Helligkeit
erst bei 0 lx. Stellst du 100 lx Hysterese ein, endet sie schon bei 400 lx.
Bei einer Hysterese von 0 endet die Beschattung unterhalb der Startschwelle.

Mit ausgewählten Wetterlagen gilt **Helligkeit oder Wetter**. So darf der
Rollladen auch bei gemeldeter Bewölkung beschatten, wenn vor Ort die Sonne
scheint. Umgekehrt reicht eine passende Wetterlage, etwa „sonnig“, auch bei
niedrigem Messwert. Beim Wechsel der Quelle läuft die Beschattung weiter.
Für das Ende durch diesen Filter muss es dunkel genug sein und die Wetterlage
seit über zehn Minuten unverändert unpassend sein.

- Ohne Wetter-Entität oder ohne ausgewählte Wetterlagen zählt nur der Lux-Wert.
- Fällt eine Quelle aus, entscheidet die verbleibende. Liefert bei gewähltem
  Lux-Sensor keine Quelle brauchbare Werte, startet der Filter keine Beschattung,
  führt sie nicht nach und beendet sie auch nicht. Ein ungültiger oder negativer
  Lux-Wert zählt als Ausfall.
- Lässt du den Helligkeitssensor leer, bleibt das bisherige Verhalten erhalten.
  Bei fehlender Wetterinformation lässt der Wetterfilter die Beschattung zu.

Sonnenstand, Zeitfenster, Temperatur und eine zusätzliche Freigabe gelten
weiterhin. Ohne Wetter-Entität brauchst du also einen Temperatursensor oder
den Blendschutz. Die Prüfung erfolgt alle fünf Minuten. Sonnenheizen bleibt
unverändert.

Mit ausgewähltem Helligkeitssensor blockiert ein unklarer Fensterkontakt
Start und Nachführen. Ein niedrigeres Endziel wird bei eingerichtetem Kontakt
nur angefahren, wenn dieser geschlossen meldet. Bei offener Tür können
„Beschattung erzwingen“ und „Öffnen wie Kippen behandeln“ weiterhin eine
Beschattung erlauben. Lass beide Optionen bei Terrassentüren aus.

### Freigabe-Entität: PV, Helligkeit & Co. an die Beschattung koppeln

Mit der **Freigabe-Entität** kannst du eine zusätzliche Bedingung für die
Beschattung wählen. Die Automatik startet und führt den Rollladen nur nach,
wenn die Entität "on" ist. Steht sie länger als 10 Minuten durchgehend auf "off",
endet die Beschattung bei der nächsten Prüfung (alle 5 Minuten).

Für unterschiedliche Zeiten je Wochentag kannst du einen **Zeitplan-Helfer**
(`schedule`) direkt auswählen. Lege zum Beispiel für Montag bis Freitag jeweils
einen Block von 9 bis 17 Uhr an. Innerhalb der Blöcke darf die Beschattung starten,
sofern auch die übrigen Bedingungen erfüllt sind. Am Blockende gilt die gleiche
Wartezeit wie bei anderen Freigaben. Soll die Beschattung jeden Tag zur gleichen
Zeit ohne diese Wartezeit enden, nutze das [Zeitfenster](#zeitfenster-für-die-beschattung).

Wenn die Helligkeit zusätzlich zur Wetterlage passen muss, verwende einen
Binärsensor als Freigabe. Das geht auch für PV-Leistung.
Zwei Beispiele als Template-Binärsensor in der `configuration.yaml`:

```yaml
template:
  - binary_sensor:
      # Beschattung nur bei echter Einstrahlung (PV-Leistung als Sonnen-Beweis)
      - name: "Beschattung erlaubt (PV)"
        state: "{{ states('sensor.pv_leistung') | float(0) > 2000 }}"
        delay_off: "00:10:00"
      # Beschattung nur ab einer Helligkeit (Lux-Sensor)
      - name: "Beschattung erlaubt (Helligkeit)"
        state: "{{ states('sensor.helligkeit_terrasse') | float(0) > 40000 }}"
        delay_off: "00:10:00"
```

Ein `delay_off` im Sensor glättet zusätzlich; die 10-Minuten-Trägheit im Blueprint
verhindert in jedem Fall, dass eine flatternde Quelle den Rollladen im
5-Minuten-Takt fahren lässt. Bei "unavailable" startet keine neue Beschattung, eine
laufende bleibt bestehen.

### Zeitfenster für die Beschattung

Mit **"Beschattung frühestens ab"** und **"Beschattung spätestens bis"** (Abschnitt
Sonnenschutz) lässt sich die Beschattung auf eine Tageszeit begrenzen. Nur innerhalb
dieses Zeitfensters startet sie und wird der Sonne nachgeführt. Endet das Zeitfenster
während einer laufenden Beschattung, beendet der nächste Tick sie regulär — genau wie
beim Verlassen des Sichtfelds: Der Status-Helfer geht aus, und der Rollladen fährt auf
die "Position nach der Beschattung". Typische Anwendungen:

- **Morgens nicht wecken:** "frühestens ab" auf 09:00 — das Ostfenster im
  Schlafzimmer fährt nicht schon beim ersten Sonnenstrahl um 6 Uhr herunter.
- **Abendsonne genießen:** "spätestens bis" auf 18:00 — danach wird nicht mehr
  beschattet, auch wenn die tiefe Westsonne noch ins Fenster scheint.

Stehen beide Felder auf derselben Uhrzeit (Standard: beide 00:00), gibt es keine
Einschränkung. Es genügt, nur eines der Felder zu setzen: "bis" auf 00:00 bedeutet
"bis Mitternacht". Die "bis"-Uhrzeit selbst gehört nicht mehr zum Zeitfenster (bei
18:00 endet die Beschattung mit dem Tick um 18:00). Liegt "ab" später als "bis",
reicht das Zeitfenster über Mitternacht. Sonnenheizen ignoriert das Zeitfenster.

### Manuelle Eingriffe während der Beschattung

Die Automation weiß nie, _wer_ den Rollladen bewegt hat — sie vergleicht bei jedem
Tick nur die Ist-Position mit ihrem berechneten Sollwert:

- Abweichung **unter 5 %**: nichts zu tun (Motorschonung).
- **5–20 %**: normales Nachführen der Sonne.
- **über 20 %**: Das kann keine Sonnenwanderung sein — ein Mensch war am Werk. Der
  Rollladen wird in Ruhe gelassen.

Diese "Sperre" gilt standardmäßig **bis zum Ende der laufenden Beschattungs-Episode** (Sonne
verlässt das Sichtfeld, es kühlt ab, das Zeitfenster endet oder der Nachtmodus
kommt). Das Episoden-Ende öffnet den Rollladen dann regulär — auch über die manuelle Position hinweg. Am
nächsten Tag beginnt alles bei null; die Anfangsbewegung ist von der Toleranz
ausgenommen. Stellst du den Rollladen manuell ungefähr dorthin, wo die Beschattung
ihn haben will, übernimmt das Nachführen wieder stillschweigend. Sturm, Lüften und
Morgens-Öffnen zählen dagegen nicht als manuelle Eingriffe — nach ihnen darf sofort
wieder beschattet werden.

Soll ein Handgriff nicht die ganze Episode lang gelten, begrenzt die **Dauer für
manuelle Eingriffe** die Sperre zeitlich (z. B. 60 Minuten): Steht der Rollladen
seit mindestens dieser Dauer still, fährt die Beschattung wieder auf ihre
Sollposition und führt danach normal nach. Jede weitere Bewegung — etwa ein
erneuter Handgriff — startet die Wartezeit neu. Das gilt in beide Richtungen: Auch
ein von Hand weiter geschlossener Rollladen fährt danach wieder auf die
Sollposition. Geprüft wird im 5-Minuten-Takt der Beschattung, die Rückkehr erfolgt
also bis zu 5 Minuten nach Ablauf. Gemessen wird wie beim
[Mindestabstand](#mindestabstand-zwischen-nachführ-fahrten-motorschonung) ab der
letzten Bewegung (`last_updated`); ist zusätzlich ein Mindestabstand eingestellt,
muss auch der abgelaufen sein. Mit 0 (Standard) bleibt es beim bisherigen Verhalten.

Wer die Beschattung dauerhaft nicht will, deaktiviert den Schalter "Sonnenschutz
aktivieren" in der Instanz — der Status-Helfer ist **kein** Ausschalter, er ist das
interne Gedächtnis der Automation und stellt sich bei Handbetätigung einfach zurück.

### Mindestabstand zwischen Nachführ-Fahrten (Motorschonung)

Beim Nachführen fährt der Rollladen vor allem an Ost- und Westfenstern gern alle 5 bis
10 Minuten ein Stück. Wer das seltener möchte, hat im Sonnenschutz-Abschnitt zwei
Stellschrauben: Die **Minimale Positionsänderung** legt fest, wie groß ein
Nachführ-Schritt mindestens sein muss, der **Mindestabstand zwischen
Nachführ-Fahrten** (Standard 0 = aus), wie lange der Rollladen vorher stillgestanden
haben muss.

Gemessen wird die Zeit seit der letzten Bewegung — egal, wer sie ausgelöst hat
(Automatik, Wandtaster, App). Grundlage ist der Zeitstempel `last_updated` des
Rollladens, weil Teilfahrten bei vielen Aktoren nur das Attribut `current_position`
ändern und den Zustand ("offen") stehen lassen. Fällt eine Fahrt in den Abstand, wird
sie übersprungen; die erste Prüfung nach Ablauf holt sie nach. Geprüft wird im
5-Minuten-Takt, deshalb lässt sich der Abstand in 5er-Schritten einstellen.

Der Abstand gilt bewusst nur für die beiden periodischen Komfort-Fahrten: das
**Nachführen** einer laufenden Beschattung und das **Öffnen durch Sonnenheizen**.
Alles, was schützt oder auf ein Ereignis reagiert, fährt weiterhin sofort:
Sturmschutz, Nachtmodus, Morgens öffnen, Fenster-Interaktion, der "Rollladen
schließen"-Knopf — und **Beginn und Ende einer Beschattung**. Diese beiden sind
keine Feinkorrektur, sondern der eigentliche Zustandswechsel und schalten den
Status-Helfer um: Verzögert hieße das Sonne im Raum bzw. unnötig lange Dunkelheit,
und eine ausgelassene Fahrt bei schon umgeschaltetem Helfer sähe beim nächsten Tick
wie ein manueller Eingriff aus (Beginn) bzw. ließe den Rollladen unten (Ende).

**Wechselwirkung mit der Eingriffs-Erkennung:** Während des Abstands wandert die
Sonne weiter, der nachgeholte Schritt fällt also größer aus als sonst. Überschreitet
er die _Toleranz für manuelle Eingriffe_ (Standard 20 %), wertet die Automation ihn
als Handbetätigung und lässt den Rollladen bis zum Beschattungs-Ende stehen. Als
Richtwert (Deutschland, Standard-Geometrie): Bei Ost- und Westfenstern verschiebt
sich die Sollposition morgens bzw. abends um bis zu etwa 25 % in 10 Minuten und 35 %
in 15 Minuten, bei Südfenstern deutlich weniger. Eine kleinere Sonneneinfall-Tiefe
und sehr schräg einfallende Sonne beschleunigen das. Bei längeren Abständen also die
Toleranz anheben (bis 60 %) oder den Abstand kürzer wählen.

### Warum die Status-Helfer nötig sind

Blueprints haben keinen eigenen Speicher, und bei Funk-Rollläden lässt sich aus den
Zustandsdaten nicht ablesen, ob die letzte Bewegung von der Automation oder vom
Wandtaster kam (die Positions-Rückmeldung kommt immer vom Gerät selbst). Ein
`input_boolean` pro Fenster ist der einzige Weg, "die Beschattung läuft gerade"
neustartfest zu speichern — und genau darauf bauen das automatische Wiederöffnen,
die Einmal-Logik des Sonnenheizens und die Eingriffs-Erkennung auf.

### Benachrichtigungen, Erinnerungen und Zusatz-Dienste

Die erste Meldung kommt, wenn das Fenster länger als die eingestellte Zeit offen
bzw. gekippt ist (beide Zeiten getrennt einstellbar). Auf dem Handy trägt sie
einen "Rollladen schließen"-Knopf und verschwindet von selbst, sobald das Fenster
geschlossen wird.

Bei einem binären Fensterkontakt ist nur die Wartezeit für „offen“ relevant.
„Öffnen wie Kippen behandeln“ ändert die Fahrt des Rollladens, die Meldung
lautet weiterhin „Fenster offen“. Die separate Wartezeit für „gekippt“ greift
bei einem Sensor, der tatsächlich `tilted` oder `Tilted` meldet.

**Erinnerungen:** Ist "Erinnerung alle X Min. wiederholen" größer als 0, kommt die
Meldung erneut, solange das Fenster in derselben Stellung bleibt — höchstens so oft
wie unter "Maximale Anzahl Erinnerungen" eingestellt. Beispiel: offen nach 45
Minuten, Abstand 15, maximal 3 → Meldungen nach 45, 60, 75 und 90 Minuten. Der Text
nennt jeweils die aktuelle Dauer ("seit über 75 Minuten offen"). Auf dem Handy
ersetzt jede Erinnerung die vorherige, der Knopf bleibt. Die Erinnerungen enden:

- **sofort**, wenn das Fenster geschlossen wird,
- wenn das Fenster von offen auf gekippt wechselt (oder umgekehrt) oder der Sensor
  kurz aussetzt — für die neue Stellung kommt nach deren eigener Wartezeit wieder
  eine erste Meldung mit eigenen Erinnerungen,
- nach der letzten erlaubten Erinnerung.

Der "Rollladen schließen"-Knopf schließt nur den Rollladen — solange das Fenster
offen bleibt, kommen die Erinnerungen weiter.

Fällt eine Erinnerung in den Schlafmodus oder eine Pause, entfällt sie, zählt aber
mit; ist danach noch eine übrig, kommt sie ganz normal. Ist der Schlafmodus (oder
die Pause) schon aktiv, wenn die erste Meldung fällig wird, entfallen die Meldung
und ihre Erinnerungen ganz — wie bisher.

**Zusatz-Dienste:** Unter "Zusätzliche Benachrichtigungs-Dienste" lassen sich
weitere Notify-Dienste eintragen, z. B. `notify.alexa_media_kueche`,
`notify.persistent_notification` oder der Dienst eines Telegram-Bots — mit oder ohne
`notify.`-Präfix. Integrationen, die statt eines Dienstes eine
Benachrichtigungs-Entität (`notify.…`) anlegen, funktionieren ebenfalls; die
Automation erkennt das selbst. Zusatz-Dienste bekommen Titel und Text, bei der
ersten Meldung und bei jeder Erinnerung, aber keinen Knopf und keine Tag-Daten
(fremde Dienste kennen sie nicht). Schlafmodus und Pause gelten auch für sie.

Ein falscher Eintrag stört die übrigen Ziele nicht: Einträge im falschen Format
(Leerzeichen, Umlaute, anderer Bereich als `notify`) werden übersprungen und im
Home-Assistant-Log als Warnung genannt. Gibt es einen Dienst nicht (Tippfehler),
steht der Fehler im Log und im Trace — die übrigen Ziele und die Erinnerungen
laufen weiter. Dafür wird jeder Zusatz-Dienst in einem eigenen, kurzen Lauf der
Automation bedient; diese Läufe tauchen deshalb zusätzlich in den Traces auf.

Hängen mehrere Rollläden an einem Fenster (mehrere Instanzen mit demselben
Fenstersensor), meldet jede Instanz für sich. Auf dem Handy ersetzt die zweite
Meldung dank gleichem Tag die erste, Zusatz-Dienste bekämen die Nachricht aber
mehrfach — trage sie dann nur in einer der Instanzen ein.

### Benachrichtigungen nur an Anwesende

Standardmäßig geht die Fenster-offen-Meldung an alle ausgewählten Geräte. Mit dem
Schalter "Nur anwesend" im Abschnitt Benachrichtigungen bekommt ein Gerät sie nur
noch, wenn seine Person gerade zuhause ist — wer unterwegs ist, kann am Fenster
ohnehin nichts ändern. Ein zusätzlicher Helfer ist dafür nicht nötig: Die Automation
sucht zu jedem ausgewählten Gerät den Geräte-Tracker der Companion App. Ist dieser
Tracker einer Person zugeordnet, zählt der Status der Person (`person.*`), sonst der
des Trackers selbst — gesendet wird nur bei `home`. Geräte ohne Tracker bekommen die
Meldung weiterhin immer. Das automatische Entfernen der Meldung beim Schließen des
Fensters geht unabhängig davon an alle Geräte, damit nichts auf einem Handy hängen
bleibt. Mit Erinnerungen wird vor jeder Erinnerung neu bestimmt, wer zuhause ist; ist
gerade niemand da, entfällt diese Erinnerung, zählt aber mit. Die Zusatz-Dienste
prüfen keine Anwesenheit.

## Bekannte Grenzen

- **Wind-Sensor kurz nicht verfügbar** zählt als "windstill". Bewusste Entscheidung:
  Ein dauerhaft toter Sensor soll nicht sämtliche Komfort-Funktionen lahmlegen. Der
  Sturmschutz selbst hat beim Überschreiten des Grenzwerts längst ausgelöst.
- **Wetterlagen-Filter:** Flattert das Wetter zwischen zwei _nicht_ erlaubten Lagen
  (z. B. Regen ↔ Starkregen), beendet erst Sonnenstand oder Temperatur die
  Beschattung. Der Filter beendet nur bei mindestens 10 Minuten stabil schlechter Lage.
- **Cover ohne Positions-Angabe** (nur auf/zu): Morgens-Öffnen funktioniert,
  Kipp-Position, Beschattung, Nacht-Zielposition und Frost-Begrenzung werden
  übersprungen — sie brauchen Positionsdaten.
- **Windgeschwindigkeit** wird roh mit dem Grenzwert verglichen — liefert deine Quelle
  m/s statt km/h, muss der Grenzwert entsprechend gesetzt werden.
- **Sturm-Ende:** Nach dem Sturm bleibt der Rollladen in der Schutzposition, bis das
  nächste reguläre Ereignis (Nachtmodus, Morgens, Beschattung) ihn übernimmt.
- **Sanftes Wecken** übersteht keinen Neustart und kein Neuladen der Automation — der
  Rollladen bleibt auf dem erreichten Zwischenstand (Details unter
  [Sanftes Wecken](#sanftes-wecken)).
- **Neustart während der Zufallsverzögerung:** Startet Home Assistant während der
  Wartezeit neu oder wird die Automation neu geladen bzw. gespeichert, entfällt das
  Öffnen an diesem Morgen; der Rollladen bleibt zu, bis das nächste Ereignis ihn
  übernimmt.
- **Zufallsversatz je Instanz:** Jede Instanz würfelt für sich. Rollläden, die
  gemeinsam fahren sollen (z. B. eine Fensterfront), lassen sich nicht gemeinsam
  verzögern, dort den Regler auf 0 lassen.
- **Bewegungs-Öffnen ohne Status-Helfer** reagiert auf jede Bewegung, solange seine
  Bedingungen stimmen: Wird der Rollladen tagsüber von Hand wieder komplett
  geschlossen und dann der Raum betreten, öffnet er erneut. Abhilfe: den
  "Status-Helfer für Bewegungs-Öffnen" setzen (oder den Pausier-Helfer nutzen).
- **Schalter als Status-Helfer für Bewegungs-Öffnen** wird um 00:00 Uhr zurückgesetzt. Läuft Home
  Assistant um Mitternacht nicht (Neustart, Update), bleibt er an, und die Bewegung
  öffnet an diesem Tag nicht. Schalte den Helfer dann von Hand aus.
- **Frostschutz** begrenzt die automatischen Fahrten, nicht das Zurückfahren auf eine
  gemerkte Ausgangsposition nach dem Lüften (die war ja bereits erreicht).
- **Mindestabstand und `last_updated`:** Für den Mindestabstand zählt jede
  Aktualisierung des Rollladens als Bewegung — auch ein kurzes `unavailable`
  (Funk-Aussetzer, Reconnect), ein Neustart von Home Assistant oder Attribute, die
  sich ohne Fahrt ändern (manche Integrationen hängen z. B. Signalstärke oder "zuletzt
  gesehen" an). Ändern sich solche Attribute ständig, bleibt `last_updated` dauerhaft
  jung, und Nachführen bzw. Sonnenheizen-Öffnen kommen nie zum Zug — dann den
  Mindestabstand auf 0 lassen. Prüfen lässt sich das unter _Entwicklerwerkzeuge →
  Template_ mit `{{ states['cover.dein_rollladen'].last_updated }}`.
- **Mindestabstand und Eingriffs-Erkennung:** Ein großer Abstand bei kleiner
  _Toleranz für manuelle Eingriffe_ lässt den nachgeholten Schritt wie eine
  Handbetätigung aussehen — das Nachführen ruht dann bis zum Beschattungs-Ende
  (Richtwerte siehe "Mindestabstand zwischen Nachführ-Fahrten") oder, mit gesetzter
  _Dauer für manuelle Eingriffe_, bis diese abgelaufen ist.
- **Dauer für manuelle Eingriffe und `last_updated`:** Die Wartezeit zählt ab der
  letzten Aktualisierung des Rollladens, mit denselben Grenzen wie beim Mindestabstand:
  Ändern sich Attribute ständig (Signalstärke, "zuletzt gesehen") oder schwankt die
  Positionsmeldung dauernd um ein Prozent, läuft sie nie ab — der Eingriff gilt dann
  wie bisher bis zum Beschattungs-Ende. Ein Neustart von Home Assistant oder ein
  kurzes "nicht verfügbar" startet sie neu.
- **"Nur anwesend" holt nichts nach:** Kommt jemand erst nach Ablauf des Timeouts nach
  Hause, während das Fenster noch offen ist, gibt es keine nachträgliche Meldung — der
  Trigger feuert nur einmal. Mit Erinnerungen bekommt er die nächste Erinnerung: Wer
  zuhause ist, wird vor jeder Erinnerung neu bestimmt. Die Zusatz-Dienste prüfen keine
  Anwesenheit, sie bekommen jede Meldung.
- **Zusatz-Dienste werden nicht abgeräumt:** Beim Schließen des Fensters verschwindet
  nur die Meldung auf den Companion-App-Geräten. Was an Zusatz-Dienste ging
  (Telegram-Nachricht, dauerhafte Benachrichtigung …), bleibt stehen, und jede
  Erinnerung kommt dort als eigene Nachricht an.
- **Erinnerungen überleben keinen Neustart:** Ein Neustart von Home Assistant (ebenso
  das Speichern dieser Automation) beendet laufende Erinnerungen; sie werden danach
  nicht fortgesetzt.

- **Nachtmodus per Uhrzeit oder Sonnenhöhe — verpasster Moment:** Läuft Home
  Assistant genau dann nicht (Neustart, Update), wenn die Uhrzeit erreicht ist oder die
  Sonne die Schwelle unterschreitet, wird die Fahrt nicht nachgeholt. Der
  Nacht-_Zustand_ stimmt trotzdem (keine Beschattung, Lüftungsposition), nur die
  Schließfahrt fehlt. "Nachtmodus spätestens um" nicht in die Morgendämmerung legen,
  sonst schließt der Rollladen ein zweites Mal.
- **Sturm hat nicht überall Vorrang.** Diese Fahrten prüfen den Wind nicht und finden
  auch bei Starkwind statt, mit oder ohne Panzer-Modus:
  - Der Nachtmodus beginnt (Helfer, Uhrzeit oder Sonnenhöhe): Der Rollladen fährt auf
    die Nacht-Zielposition bzw. bei offenem oder gekipptem Fenster auf die
    Lüftungsposition. Das Nachholen des Nachtmodus nach Pause- oder Notfall-Ende wartet
    dagegen, bis der Wind unter dem Grenzwert liegt.
  - Eine laufende Beschattung endet: Der Rollladen fährt auf die "Position nach der
    Beschattung". Die Sturm-Fahrt beendet eine Beschattung selbst; das betrifft vor
    allem eine Beschattung, bei der der Sturmschutz wegen offenem Fenster nicht
    gefahren ist.
  - "Schließen erzwingen" nach Ablauf des "Zeitfensters für automatisches
    Zurückfahren".
  - Das Fenster wird nachts geschlossen, solange dieses Zeitfenster noch läuft:
    Der Rollladen fährt auf die Nacht-Zielposition. Nach Ablauf des Zeitfensters
    schließt das Fenster-Schließen nachts bei Sturm nur noch im Panzer-Modus.
- **Aussperr-Gefahr an Terrassen- und Balkontüren:** Die Automation kennt nur den
  Türkontakt, nicht, ob jemand draußen ist.
  - Beginnt der Nachtmodus bei offener Tür, fährt der Rollladen auf die "Nachtposition
    bei offenem Fenster" (Standard 15 %), bei gekippter Tür auf die Kipp-Position
    (Standard 20 %). Das ist kein Durchgang mehr. Abhilfe: Für Türen die "Nachtposition
    bei offenem Fenster" auf 100 % stellen; sie gilt auch, wenn die Tür nachts geöffnet
    wird.
  - Wird die Tür nachts von außen zugezogen, schließt der Rollladen gut 2 Sekunden
    später, genauso wie bei jedem anderen Schließen des Fensters bei Nacht. Abhilfe:
    einen Pausier-Helfer einschalten, solange jemand draußen ist. Die Pause hält den
    Sturmschutz aber nicht auf: Der Panzer-Modus schließt bei Sturm auch eine von außen
    zugezogene Tür. An Türen deshalb Panzer-Modus, "Schließen erzwingen" und
    "Aktion bei Sturm erzwingen" aus lassen.

## FAQ

**Der Import schlägt fehl mit "mapping values are not allowed here"?** Dann wurde die
Repository-URL statt der Blueprint-URL importiert. Richtig ist die Datei-URL:
`https://github.com/TheRealSimon42/ha-blueprints/blob/main/automations/cover_automation_v2.yaml`
— am einfachsten über den Import-Button oben.

**Was bedeuten 0 % und 100 % bei den Positionen?** Das Blueprint folgt der
Home-Assistant-Konvention: 100 % = ganz offen, 0 % = ganz geschlossen. Die Prozente
sind dabei die Werte deines Cover-Aktors, also Motor-Laufweg — nicht zwingend
Glasfläche. Für die Beschattung lässt sich dieser Unterschied über die
Glas-Kalibrierung (siehe oben) ausgleichen; alle anderen Positions-Eingaben
(morgens, Kipp-Position, Nachtlüftung) sind bewusst direkte Aktor-Werte.

**Ich habe gar keinen Fenstersensor — geht das?** Ja, das Feld einfach leer lassen.
Morgens-Öffnen, Nachtmodus, Sturmschutz, Beschattung, Sonnenheizen und Frostschutz
funktionieren ohne; nur Fenster-Interaktion, Benachrichtigungen und Moskito-Modus
brauchen den Sensor. Der früher nötige "Fake-Fensterkontakt"-Workaround ist damit
überflüssig.

**Mehrere Kontakte an einem Rollladen (Doppelflügel, Fliegengittertür)?** In Home
Assistant eine **Binärsensor-Gruppe** anlegen (_Helfer → Gruppe → Binärsensor-Gruppe_)
und der Gruppe die Geräteklasse "Fenster" geben — dann taucht sie im Sensor-Feld auf.
Die Gruppe ist "offen", sobald ein Kontakt offen ist: Der Rollladen fährt erst zu,
wenn alle Flügel (und die Fliegengittertür) geschlossen sind. Drei-Zustands-Logik
(gekippt) geht dabei verloren — die Gruppe kennt nur offen/zu.

**Mein Sensor meldet `Open`/`Closed`/`Tilted` mit Großbuchstaben?** Wird ab dieser
Version automatisch verstanden — Groß-/Kleinschreibung spielt keine Rolle mehr.

**Abends automatisch schließen — auch mit Sonnenuntergang?** Am einfachsten über die
**Quelle des Nachtmodus** "Sonnenhöhe" (mit frühester und spätester Uhrzeit) oder
"Feste Uhrzeit", ganz ohne Helfer (siehe
[Abends schließen](#abends-schließen-helfer-feste-uhrzeit-oder-sonnenhöhe)). Für mehr
Spielraum bleibt der Nachtmodus-Helfer, und der kann mehr als `input_boolean`: Ein
**Zeitplan-Helfer** schließt zur festen Uhrzeit (auch mit unterschiedlichen Zeiten je
Wochentag — Wochenende!) und öffnet zum Blockende, falls der reguläre
Öffnungszeitpunkt in den Nacht-Block fiel. Für Sonnenuntergangs-Logik einen Template-Binärsensor
anlegen und als Nachtmodus-Helfer auswählen, z. B. "an ab 30 min nach Sonnenuntergang,
aus ab 07:00":

```yaml
template:
  - binary_sensor:
      - name: "Nacht (Sonnenuntergang bis 7 Uhr)"
        state: >
          {{ state_attr('sun.sun', 'elevation') | float(0) < -4
             or now().hour < 7 }}
```

**Urlaubsmodus / Anwesenheitssimulation?** Über den Pausier-Helfer lösbar: Ein
`input_boolean` "Urlaub" (von der eigenen Anwesenheits-Logik geschaltet) pausiert mit
"AN pausiert" die normale Instanz. Wer im Urlaub andere Zeiten fahren will, legt eine
zweite Instanz desselben Fensters mit eigenem Zeit-Helfer an und trägt dort denselben
Urlaubs-Helfer mit "AUS pausiert" ein — so läuft immer genau eine der beiden. Geht es nur
um eine spätere Öffnungszeit im Urlaub, reicht die "Abweichende Uhrzeit an freien Tagen"
mit einem Arbeitstag-Sensor, der im Urlaub "aus" meldet. Damit die Rollläden morgens nicht jeden
Tag zur selben Minute öffnen, hilft die "Zufällige Verzögerung (max.)" (siehe "Zufallsversatz morgens").

**Rauchmelder / Alarm — alle Rollos hoch?** Ja, über den Abschnitt "Notfall-Öffnen
(Rauchmelder)": Dort Rauch-, CO- oder Gasmelder auswählen (in allen Instanzen
dieselben, wenn das ganze Haus öffnen soll — eine Gruppe oder ein `input_boolean`,
der den Alarm bündelt, geht auch). Bei Alarm fährt der Rollladen sofort ganz auf und
bleibt oben, solange der Alarm anliegt; Nachtmodus, Beschattung, Sturmschutz und das
Zurückfahren nach dem Lüften bewegen ihn in dieser Zeit nicht. Sind alle Melder
wieder aus, wird ein inzwischen aktiver Nachtmodus nachgeholt. Wichtig: Das ist eine
Komfort-Hilfe, kein Brandschutz — fällt im Brandfall Strom oder Funk aus, fährt kein
Rollladen mehr. Licht an oder Türen entriegeln gehört weiterhin in eine eigene
kleine Automation.

**Beschattung gegen Blendung, auch wenn es draußen kühl ist?** Im Sonnenschutz
"Unabhängig von der Außentemperatur beschatten (Blendschutz)" aktivieren. Dann zählt
weiterhin der Sonnenstand. Helligkeits- und Wetterfilter sowie die Freigabe-Entität
gelten weiter (z. B. nur bei "sonnig" oder nur bei Anwesenheit am Schreibtisch). Nicht
mit Sonnenheizen am selben Fenster kombinieren.

**Sonnenheizen öffnet, obwohl es bedeckt ist?** Unter "Wetterlagen für Sonnenheizen"
die Lagen auswählen, bei denen geöffnet werden soll (z. B. sonnig, teilweise bewölkt).
Braucht eine Wetter-Entität im Sturmschutz-Abschnitt.

**Die Beschattung tut nichts — warum?** Prüfe in dieser Reihenfolge: Gibt es eine
Benachrichtigung wegen fehlendem Status-Helfer? Ist eine Temperaturquelle gesetzt
(eigener Sensor oder Wetter-Entität im Sturmschutz-Abschnitt)? Liegt die
Außentemperatur über der Schwelle, steht die Sonne im Sichtfeld (Ausrichtung
korrekt?) und zwischen minimaler und maximaler Sonnenhöhe, ist eine gesetzte Freigabe-Entität "on", liegt die Uhrzeit im Zeitfenster
("frühestens ab"/"spätestens bis"), und ist das Fenster nicht komplett offen?

**Über dem Fenster ist ein Balkon oder Vordach — mittags wird trotzdem verdunkelt?**
Die maximale Sonnenhöhe im Abschnitt "Fenstergeometrie & Sonnenausrichtung" auf den
Wert setzen, ab dem das Vordach die Glasfläche abschattet (siehe
[Sichtfeld und Geometrie](#sichtfeld-und-geometrie)). Darüber fährt der Rollladen auf
die Position nach der Beschattung; am Nachmittag beschattet die Automation bei Bedarf
wieder.

**Der Rollladen fährt morgens zur Beschattung herunter und weckt mich — oder abends,
obwohl ich die Abendsonne genießen will?** Dafür gibt es im Sonnenschutz-Abschnitt
das Zeitfenster: "Beschattung frühestens ab" (z. B. 09:00) verhindert den frühen Start,
"Beschattung spätestens bis" (z. B. 18:00) beendet eine laufende Beschattung zur
eingestellten Uhrzeit und fährt auf die "Position nach der Beschattung". Details
unter [Zeitfenster für die Beschattung](#zeitfenster-für-die-beschattung).

**Warum fährt der Rollladen nach dem Lüften zurück?** Beim Öffnen des Fensters merkt
sich die Automation die Ausgangsposition und stellt sie nach dem Schließen wieder her
(innerhalb des einstellbaren Zeitfensters). Kam inzwischen Nachtmodus, Sturm, das
morgendliche Öffnen, das Ende der Beschattung oder das Sonnenheizen, wird stattdessen
deren Zustand hergestellt — die gemerkte Position gilt als veraltet, sobald die
Automatik den Rollladen aus anderem Grund legitim bewegt hat.

**Fährt der Rollladen auch, wenn er schon ganz offen oder zu ist?** Nein. Meldet er 0 %
bzw. 100 %, spart sich die Automation den Fahrbefehl, weil manche Aktoren den Motor
sonst kurz gegen die Endlage laufen lassen. Notfall-Öffnen, der
"Rollladen schließen"-Knopf und die reinen Auf-/Zu-Befehle bei Sturm bleiben
davon ausgenommen. Das gilt auch für Rollläden, die ihre Position nicht melden
oder nur schätzen. Für die Fahrt zur Frostgrenze bei Sturm gelten die Regeln
unter [Frostschutz](#frostschutz).

**Der Rollladen fährt beim Nachführen ständig ein kleines Stück — geht das
seltener?** Ja, mit zwei Einstellungen im Sonnenschutz-Abschnitt: "Minimale
Positionsänderung" (größere, dafür seltenere Schritte) und "Mindestabstand zwischen
Nachführ-Fahrten" (Ruhezeit seit der letzten Bewegung, gilt auch fürs
Sonnenheizen-Öffnen). Beim Mindestabstand die Toleranz für manuelle Eingriffe im
Blick behalten — Details unter "Mindestabstand zwischen Nachführ-Fahrten".

**Kann ich denselben Status-Helfer für mehrere Fenster verwenden?** Nein — er
speichert den Zustand genau eines Fensters. Ein geteilter Helfer führt zu falschem
Öffnen/Schließen.

**Sonnenschutz und Sonnenheizen gleichzeitig aktiv — geht das?** Ja, das ist der
Normalfall. Die Temperatur-Schwellen trennen sie (Standard: beschatten über 25 °C,
heizen unter 12 °C); die Schwellen sollten sich nicht überlappen.

**Die Fenster-offen-Meldung bleibt auf dem Handy stehen?** Sie verschwindet
automatisch, sobald das Fenster geschlossen wird — vorausgesetzt, die Companion-App
ist aktuell (das Aufräumen nutzt `clear_notification` mit Tags). Für Zusatz-Dienste
gilt das nicht, siehe Bekannte Grenzen.

**Kann ich zusätzlich per Alexa oder Telegram gewarnt werden?** Ja, über
"Zusätzliche Benachrichtigungs-Dienste" im Abschnitt Benachrichtigungen. Alexa
(Integration Alexa Media Player): `notify.alexa_media_<gerät>` eintragen, z. B.
`notify.alexa_media_kueche` — Alexa liest den Text vor, der Titel entfällt dabei.
Telegram: den Notify-Dienst deines Bots eintragen (z. B. `notify.telegram_familie`)
oder, falls deine Telegram-Integration eine Benachrichtigungs-Entität pro Chat
anlegt, deren Entitäts-ID. Den genauen Namen findest du unter _Entwicklerwerkzeuge →
Aktionen_ (nach "notify." suchen) bzw. bei den Entitäten. Beide bekommen die erste
Meldung und jede Erinnerung, aber keinen "Rollladen schließen"-Knopf.

**Mein Kontakt kennt nur offen/geschlossen, das Fenster wird aber eigentlich nur
gekippt?** Dafür gibt es in der Fenster-Interaktion den Schalter "Öffnen wie Kippen
behandeln": Jedes "offen" gilt dann als "gekippt" — der Rollladen fährt auf die
Kipp-Position statt komplett auf, und die Beschattung läuft weiter, statt zu
pausieren. Typischer Fall: das Badfenster mit einfachem binärem Kontakt.

**Ich schlafe bei gekipptem Fenster — kann der Rollladen nachts trotzdem auf die
Nacht-Zielposition?** Ja — im Abschnitt Nachtmodus "Zielposition für nachts auch bei
gekipptem Fenster" aktivieren. Gekippt zählt nachts dann wie geschlossen: Der
Nachtmodus fährt auf die Nacht-Zielposition statt auf die Kipp-Position, und Kippen
während der Nacht fährt den Rollladen nicht mehr hoch, sondern ebenfalls auf die
Nacht-Zielposition. Ein komplett geöffnetes Fenster bekommt weiterhin die
Nachtposition bei offenem Fenster, tagsüber bleibt die Kipp-Position. Mit "Öffnen wie
Kippen behandeln" gilt das auch für jedes "offen" — dann nicht an Balkon- oder
Terrassentüren verwenden (Aussperr-Gefahr).

**Kann ich die Automation zeitweise anhalten?** Ja — im Abschnitt "Pausieren" einen
oder mehrere `input_boolean`-Helfer auswählen. Die Logik ist wählbar: "AN
pausiert" für Helfer wie "Aufnahme läuft", oder "AUS pausiert" für Aktiv-Schalter
fürs Dashboard ("Rollladensteuerung aktiv" — an heißt: die Automatik läuft). Bei
mehreren Helfern pausiert die Automatik nur, wenn alle gleichzeitig im
Pausier-Zustand stehen — bei "AUS pausiert" läuft sie also, sobald einer an ist. Während
der Pause macht die Automatik nichts:
keine Fahrten, keine Lichter, keine Meldungen. Zwei Ausnahmen: Der Sturmschutz
greift weiterhin, und der "Rollladen schließen"-Knopf einer Benachrichtigung
funktioniert wie der Wandtaster — bewusste Befehle werden nicht blockiert.
Praktisch für Videoaufnahmen (konstantes Licht!), schlafende Gäste oder den
Fensterputzer. Beim Ausschalten holt die Automation einen inzwischen aktiven
Nachtmodus nach und bewertet die Beschattung neu; verpasste Einzelereignisse
(morgendliches Öffnen, Zurückfahren nach dem Lüften) werden nicht nachgeholt.

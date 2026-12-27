# Dashboard-Karte

Zurück zur [Übersicht](../README.md).

![Scanner-Karte in verschiedenen Zuständen](card-preview.png)

Die Integration bringt eine eigene Karte mit, die Home Assistant automatisch lädt (nach einem Update einmal den Browser neu laden). Karte hinzufügen → *Scan to Paperless* wählen, oder per YAML:

```yaml
type: custom:ha-airscan-card
entity: sensor.epson_et_3950_series_status   # der Status-Sensor deines Scanners
```

Statt YAML gibt es einen **visuellen Editor** mit Status-Sensor, optionalem Titel und Anordnung. Optional in der YAML: `name` (Titel, ersetzt den Gerätenamen in der Kopfzeile), `config_entry` (bei mehreren Scannern) und `layout`:

```yaml
type: custom:ha-airscan-card
entity: sensor.epson_et_3950_series_status
layout: horizontal   # auto (Standard) | vertical | horizontal
```

- `vertical` (Hochformat): immer alles untereinander, wie bisher.
- `horizontal` (Querformat): zwei Spalten nebeneinander (links Gerät und Status, rechts Scanart, Optionen und Scannen). Die Karte ist dann deutlich flacher, etwa 40 bis 50 % niedriger. Das braucht **mindestens etwa 520 px Breite**. Ist die Karte schmaler, zum Beispiel auf dem Handy oder in einem schmalen Bereich, steht automatisch alles untereinander. Zwischen 520 und 640 px wird kompakter dargestellt (Feeder-Chip unter dem Namen, Optionen dürfen umbrechen).
- `auto`: Hochformat, ab etwa 600 px Breite automatisch Querformat.

(Die älteren Namen `single` und `two` funktionieren weiter.)

In der **Bereiche-Ansicht (Sections)** belegt die Karte bei `auto` und `horizontal` die **volle Breite ihres Bereichs** (bei `vertical` wie bisher eine Spalte). Ein Bereich ist oft nur eine Spalte (etwa 500 px) breit; für die Queransicht den Bereich verbreitern: Bereich bearbeiten → Spaltenbreite 2 oder mehr. Die Höhe richtet sich nach dem Inhalt. Welche Kartenversion im Browser läuft, steht in der Browser-Konsole (`AIRSCAN-CARD …`).

## Aufbau

Die Karte ändert ihre Größe nicht, egal in welchem Zustand sie ist.

- **Kopfzeile:** Gerätename und Zustand des Einzugs (geladen, leer, arbeitet, Papierstau …; er kann nach dem Standby veraltet sein).
- **Nach dem Hochladen:** Während Paperless das Dokument noch verarbeitet (OCR), zeigt die Karte „Verarbeitet“ mit dem Hinweis. Der Scanner ist dann frei, alle Knöpfe bleiben bedienbar, du kannst sofort den nächsten Scan starten.
- **Statusbereich:** ein Bereich mit Zustandsmarke, Überschrift und Detailtext: Scan läuft, Stapel offen (mit Restzeit), Ergebnis mit Link zu Paperless, wartende Scans mit „Jetzt senden“, Fehler, Hinweis „Leere Seite erkannt“, Drucker nicht erreichbar.
- **Einseitig/beidseitig ist ein gemeinsamer Zustand:** Die Karte zeigt den Schalter „Einzug beidseitig (Taster)“. Schaltest du per Taster um, springt die Karte mit; klickst du auf der Karte auf „einseitig“ oder „beidseitig“, setzt sie denselben Schalter (gilt dann auch für den Taster und alle Geräte). Ohne diesen Schalter (Scanner ohne Duplex) merkt sich die Karte die Wahl nur im Browser.
- **Scanart** in drei Segmenten: **Einzug einseitig**, **Einzug beidseitig** (nur wenn der Scanner Duplex kann) oder **Flachbett**.
- **Optionen** (Auflösung, Farbe, Format, Leerseiten) für den **nächsten Scan** über das Zahnrad; sie werden im Browser gemerkt, die Integrationsoptionen bleiben unverändert.
- **Scannen über die Scanart:** Es gibt keinen eigenen Scan-Knopf. Der ausgewählte Modus ist farbig und zeigt **▶ Scannen**. Ein Tipp auf einen anderen Modus wählt ihn nur aus, ein Tipp auf den ausgewählten startet den Scan (einmal tippen zum Wählen, noch einmal zum Scannen; der schon ausgewählte Modus startet mit einem Tipp).
- **Zeile darunter:** die Optionen. Bei offenem Stapel stehen dort **Senden** und **Verwerfen** (die nächste Seite kommt über **+ Seite** im Flachbett-Feld), während des Scannens **Abbrechen** (löscht den Auftrag am Scanner, auch beim Aufwärmen).

Farben und Schrift folgen dem Theme.

## Drucker nicht erreichbar

Antwortet der Drucker auf zwei Statusabfragen in Folge (alle 30 s) nicht, zeigt die Karte „Offline“ mit einem Hinweis. Der Scan-Knopf bleibt aktiv, denn ein Drucker im Standby wird beim Scan geweckt. Meldet der Drucker selbst einen Fehler (`Stopped`/`Down`), steht das ebenfalls dort. Während eines laufenden Scans wird nie gewarnt, weil der Drucker dann Abfragen oft verzögert beantwortet. Die Angaben stehen als Attribute `printer_online` und `printer_state` am Status-Sensor und lassen sich für Automationen nutzen.

## Ohne eigene Karte

Mit Standard-Karten funktioniert das Beispiel in [`examples/dashboard.yaml`](../examples/dashboard.yaml).

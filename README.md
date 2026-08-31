# PlentyTour

Automatischer Vertriebs-Routenplaner fuer den Aussendienst - eigenstaendige
Neuimplementierung der Funktionen, fuer die wir bisher eine Portatour-Lizenz
bezahlt haben. Kein fremder Code, keine fremden Marken oder Daten: nachgebaut
sind die *Funktionen*, nicht das Produkt.

Kern ist derselbe Gedanke wie beim Original: Nicht der Mensch sucht sich aus,
wen er besucht, sondern das System schlaegt anhand von **Besuchsrhythmus,
Kundenwert und Fahrzeit** vor, wer wann besucht wird - und legt die Reihenfolge
so, dass moeglichst wenig Zeit im Auto verloren geht.

```
┌────────────┐   Score je Kunde/Tag    ┌──────────────┐   Fahrzeiten   ┌──────────┐
│ Kundenstamm│ ──────────────────────► │ Tourenplaner │ ◄───────────── │ OSRM /   │
│ + Historie │   (Rhythmus, ABC,       │ (Insertion + │                │ Schaetz- │
│ + Termine  │    Potenzial)           │  2-opt/Or-opt)│               │ modell   │
└────────────┘                         └──────┬───────┘                └──────────┘
                                              │ Tagesplaene, ICS, CSV, Karte
                                              ▼
                                     Weboberflaeche / REST-API
```

## Schnellstart

Zuerst das Repository holen - die Befehle laufen immer **im Projektordner**,
nicht im Benutzerverzeichnis.

**Windows (Eingabeaufforderung)**

```bat
git clone https://github.com/karlewaczko/Python.git plentytour
cd plentytour
git checkout claude/portatour-tool-nachbau-g7v7yq

python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt

python -m plentytour.cli demo
python -m plentytour.cli serve
```

Kein Git installiert? Auf GitHub im Branch `claude/portatour-tool-nachbau-g7v7yq`
ueber *Code → Download ZIP* herunterladen, entpacken und in den entpackten Ordner
wechseln. In der Eingabeaufforderung keine `#`-Kommentare mitkopieren - `cmd`
kennt sie nicht und reicht sie als Argumente an das Programm weiter.

**Linux / macOS**

```bash
git clone https://github.com/karlewaczko/Python.git plentytour
cd plentytour
git checkout claude/portatour-tool-nachbau-g7v7yq

python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt

python -m plentytour.cli demo            # 90 Demokunden + Fixtermine anlegen
python -m plentytour.cli plan --days 10  # Tourenplan in der Konsole
python -m plentytour.cli serve           # Weboberflaeche auf http://127.0.0.1:8000
```

`serve` laeuft, bis man es mit Strg+C beendet; die Oberflaeche oeffnet man im
Browser unter http://127.0.0.1:8000.

Ohne Demodaten: eigene Kundenliste importieren (`sample_data/kunden_beispiel.csv`
zeigt das Format), Startadresse unter *Einstellungen* eintragen, *Route berechnen*.

```bash
python -m plentytour.cli import sample_data/kunden_beispiel.csv --geocode
```

## Einzeldatei (ohne Projektordner)

`dist/Plentytour.py` enthaelt Programm und Weboberflaeche in einer Datei -
praktisch, wenn nur ein Skript irgendwo liegen soll (z. B. `C:\YOLO\`).

```bat
curl -L -o C:\YOLO\Plentytour.py https://raw.githubusercontent.com/karlewaczko/Python/claude/portatour-tool-nachbau-g7v7yq/dist/Plentytour.py

pip install fastapi uvicorn sqlalchemy python-multipart openpyxl requests

python C:\YOLO\Plentytour.py                 REM Oberflaeche, oeffnet den Browser
python C:\YOLO\Plentytour.py demo            REM 90 Demokunden anlegen
python C:\YOLO\Plentytour.py plan --days 10  REM Plan in der Konsole
python C:\YOLO\Plentytour.py --help
```

Die Datenbank `plentytour.db` legt die Datei neben sich selbst an, egal aus
welchem Ordner sie gestartet wird. Ohne Argumente startet sie den Webserver und
oeffnet den Browser - ein Doppelklick genuegt also auch.

Von den Paketen sind nur `fastapi`, `uvicorn`, `sqlalchemy` und
`python-multipart` zwingend; `openpyxl` braucht der Excel-Import, `requests`
das Geocoding und der OSRM-Anschluss. Fehlt etwas, sagt die Datei beim Start,
was zu installieren ist.

Nach Aenderungen am Paket neu bauen:

```bash
python tools/build_single_file.py
```

## Funktionsumfang

| Portatour-Funktion | in PlentyTour | wo |
|---|---|---|
| Besuchsfrequenz je Kunde, Dringlichkeit aus letztem Besuch | ja | `planning/scoring.py` |
| ABC-Einstufung + Umsatzpotenzial in der Priorisierung | ja | `planning/scoring.py` |
| Automatischer Mehrtagesplan auf Knopfdruck | ja | `planning/planner.py` |
| Fixtermine als Anker, Rest drumherum planen | ja | `planner._resolve_anchors` |
| Terminkonflikte erkennen und melden | ja | `PlanResult.conflicts` |
| Arbeitszeiten je Wochentag, Pause, Feiertage | ja | `Rep.work_hours`, `holidays` |
| Oeffnungszeiten je Kunde (auch mehrere Fenster/Tag) | ja | `Customer.business_hours` |
| Besuchsdauer je Kunde | ja | `Customer.visit_minutes` |
| Mindestabstand / Sperrzeitraum (nicht vor / nicht nach) | ja | `Customer.min_interval_days`, `not_before/after` |
| Pflichtbesuche und Einmalbesuche (z. B. Neukunden, Aktionen) | ja | `must_visit`, `one_time` |
| Echte Fahrzeiten ueber Strassennetz | ja, via OSRM oder OpenRouteService | `geo/providers.py` |
| Tatsaechlicher Streckenverlauf auf der Karte | ja (Fallback: direkte Verbindung, gestrichelt) | `GET /api/plan/{id}/days/{id}/geometry` |
| Karte mit ABC-Farbcodierung und Tagesroute | ja | `web/static/app.js` |
| "Kunden in meiner Naehe" | ja | `GET /api/customers/near` |
| Faelligkeitsliste / wer ist dran | ja | `GET /api/customers/due` |
| Besuchsberichte, Historie, Rhythmus fortschreiben | ja | `POST /api/visits` |
| Import aus Excel/CSV (deutsche Spaltennamen) | ja | `services/importer.py` |
| Export CSV + Kalender (ICS) fuer Outlook/Google | ja | `services/exporter.py` |
| Gebietsoptimierung / Territory Optimization (Add-on) | ja, arbeitslastbalanciert | `services/territory.py` |
| Adressen geokodieren | ja, via Nominatim | `geo/geocode.py` |
| REST-API fuer CRM-Anbindung | ja, OpenAPI unter `/docs` | `api/routes.py` |
| Live-Verkehrslage in der Fahrzeit | nein (siehe Roadmap) | - |
| Fertige Konnektoren fuer Salesforce/Dynamics/Veeva | nein, aber API vorhanden | - |
| Native Mobile-App | nein, Weboberflaeche ist responsiv | - |

## Wie geplant wird

1. **Nutzen je Kunde und Tag.** `score = (ABC-Gewicht x Potenzialfaktor + Bonus) x Dringlichkeit`.
   Dringlichkeit steigt linear mit der Ueberfaelligkeit (gedeckelt bei drei Intervallen)
   und faellt, wenn ein Besuch deutlich zu frueh waere. Pflichtbesuche bekommen
   einen festen Zuschlag und keinen Zu-frueh-Abschlag.
2. **Tage aufbauen.** Arbeitszeitfenster je Wochentag, Pause als verschiebbarer
   Zeitfenster-Stopp, Fixtermine als harte Anker (nicht erreichbare Termine werden
   als Konflikt gemeldet statt still zu verschwinden).
3. **Greedy-Insertion (Solomon).** Wiederholt wird der Kunde/Tag/Position mit dem
   besten Verhaeltnis `Nutzen / zusaetzlich benoetigte Zeit` eingefuegt. Jede
   Kandidatenposition wird komplett durchgerechnet, damit Oeffnungszeiten,
   Fixtermine, Fahrzeit- und Arbeitszeitbudget garantiert eingehalten werden.
4. **Lokale Suche.** Or-opt (Stopp verschieben) und 2-opt (Teilstueck umdrehen),
   solange Fahrzeit gespart wird. Einfuegen und Verbessern wechseln sich ab -
   eine kuerzere Route schafft Platz fuer weitere Besuche.

Alle Restriktionen sind hart: ein Plan, der eine davon verletzt, wird gar nicht
erst erzeugt (`RoutePlanner._simulate` gibt dann `None` zurueck).

## Fahrzeiten, Routen und Geocoding

Ohne Routing-Dienst rechnet PlentyTour mit einem Luftlinienmodell (Umwegfaktor
1,32 + geschwindigkeitsabhaengige Klassen) und zeichnet auf der Karte die
direkte Verbindung zwischen den Stopps - gestrichelt und mit dem Hinweis
"Fahrzeiten geschaetzt" ueber der Tagesliste. Fuer den Echtbetrieb einen Dienst
hinterlegen, dann kommen Fahrzeiten, Kilometer **und** der gezeichnete
Streckenverlauf aus dem Strassennetz:

*Einstellungen → Fahrzeiten / Routing → Dienst waehlen → Verbindung testen → Speichern*

| Dienst | Aufwand | Grenzen |
|---|---|---|
| **OSRM, selbst gehostet** (empfohlen) | ein Docker-Container | keine, laeuft auch im Firmennetz ohne Internet |
| **OpenRouteService** | kostenloser API-Key, keine Installation | Tages-/Minutenlimits der freien Stufe |
| **OSRM-Demoserver** (`https://router.project-osrm.org`) | nichts | nur zum Ausprobieren - laut Betreiber nicht fuer den Produktivbetrieb |

Eigener OSRM-Server (einmalig, danach nur noch Container starten):

```bash
wget https://download.geofabrik.de/europe/austria-latest.osm.pbf
docker run -t -v "${PWD}:/data" osrm/osrm-backend osrm-extract -p /opt/car.lua /data/austria-latest.osm.pbf
docker run -t -v "${PWD}:/data" osrm/osrm-backend osrm-partition /data/austria-latest.osrm
docker run -t -v "${PWD}:/data" osrm/osrm-backend osrm-customize /data/austria-latest.osrm
docker run -d -p 5000:5000 -v "${PWD}:/data" osrm/osrm-backend osrm-routed --algorithm mld /data/austria-latest.osrm
```

Danach in den Einstellungen `osrm` mit `http://localhost:5000` eintragen - oder
per Umgebungsvariable `PT_OSRM_URL=http://localhost:5000`.

| Variable | Bedeutung | Default |
|---|---|---|
| `PT_DB_URL` | Datenbank (SQLite oder PostgreSQL) | `sqlite:///plentytour.db` |
| `PT_ROUTING_PROVIDER` | `osrm`, `ors` oder leer (Schaetzung) | leer |
| `PT_OSRM_URL` | URL des OSRM-Servers | leer |
| `PT_ROUTING_API_KEY` | API-Key fuer OpenRouteService | leer |
| `PT_NOMINATIM_URL` | Geocoding-Dienst | `https://nominatim.openstreetmap.org` |
| `PT_NOMINATIM_EMAIL` | Kontaktadresse fuer die Nominatim-Nutzungsbedingungen | leer |
| `PT_ONLINE` | `0` schaltet alle externen Aufrufe ab | `1` |
| `PT_DETOUR_FACTOR` | Umwegfaktor des Schaetzmodells | `1.32` |

Die Einstellungen in der Datenbank haben Vorrang vor den Umgebungsvariablen.
Faellt der Dienst waehrend einer Planung aus, wird geschaetzt statt abgebrochen -
die Statistik zeigt dann `routing: estimate_fallback` samt Fehlermeldung.

Fahrzeiten, Streckenverlaeufe und Geocoding-Ergebnisse werden in der Datenbank
zwischengespeichert (`travel_cache`, `plan_days.geometry`, `geo_cache`), ein
zweiter Lauf im selben Gebiet braucht daher kaum noch externe Aufrufe. Der
oeffentliche Nominatim-Dienst erlaubt nur eine Abfrage pro Sekunde - fuer grosse
Kundenstaemme besser selbst hosten.

## Kommandozeile

```bash
python -m plentytour.cli demo [--customers 90]
python -m plentytour.cli import kunden.xlsx [--geocode]
python -m plentytour.cli geocode --limit 50
python -m plentytour.cli plan --start 2026-09-07 --days 10 --out tour.ics
python -m plentytour.cli stats
python -m plentytour.cli export customers kunden.csv
python -m plentytour.cli serve --host 0.0.0.0 --port 8000
```

## REST-API (Auszug)

| Methode | Pfad | Zweck |
|---|---|---|
| `POST` | `/api/plan` | Tourenplan berechnen (Zeitraum, Gebiet, max. Stopps) |
| `GET` | `/api/plan` | zuletzt berechneter Plan |
| `GET` | `/api/plan/{id}/export.ics` | Kalenderdatei fuer Outlook/Google |
| `GET` | `/api/customers/due` | Faelligkeitsliste nach Dringlichkeit |
| `GET` | `/api/customers/near` | Kunden im Umkreis einer Position |
| `POST` | `/api/visits` | Besuch dokumentieren, Rhythmus fortschreiben |
| `POST` | `/api/import` | CSV/XLSX-Import |
| `POST` | `/api/territories/optimize` | Gebiete auf N Mitarbeiter aufteilen |
| `GET` | `/api/routing/status` | womit gerechnet wird: Strassennetz oder Schaetzung |
| `POST` | `/api/routing/test` | Verbindungstest gegen OSRM/OpenRouteService |

Vollstaendige Doku unter `/docs` (OpenAPI).

## Importformat

Erkannt werden deutsche und englische Spaltenueberschriften, u. a.
`Kundennummer, Name, Strasse, PLZ, Ort, Einstufung, Jahresumsatz,
Besuchsintervall, Besuchsdauer, Letzter Besuch, Oeffnungszeiten, lat, lon`.
Oeffnungszeiten im Format `Mo-Fr 08:00-12:00,13:00-17:00; Sa 09:00-12:00`.
Ohne `lat`/`lon` werden Adressen beim Import (`--geocode`) oder spaeter ueber
*Kunden → Geokodieren* aufgeloest. Bestehende Kunden werden ueber die
Kundennummer erkannt und aktualisiert.

## Tests

```bash
pip install -r requirements-dev.txt
pytest -q          # 44 Tests, laufen komplett offline
```

Die Tests decken Zeitfensterlogik, Scoring, alle harten Planungsrestriktionen
(Arbeitszeit, Oeffnungszeiten, Fixtermine, Mindestabstand, Feiertage),
Import/Export, Gebietsoptimierung und die REST-API ab.

## Roadmap

- Verkehrslage/Tageszeit in den Fahrzeiten (OSRM mit Zeitprofilen oder HERE/TomTom)
- Mehrtagestouren mit Uebernachtung (aktuell startet und endet jeder Tag zuhause)
- Kunden-Umplanung zwischen Tagen in der lokalen Suche (aktuell nur innerhalb eines Tages)
- Mehrbenutzerbetrieb mit Login je Aussendienstmitarbeiter
- Konnektoren fuer das eingesetzte CRM auf Basis der REST-API

## Abhaengigkeiten

Backend: FastAPI, SQLAlchemy, Pydantic, requests (siehe `requirements.txt`).
Frontend: reines JavaScript ohne Build-Schritt, Leaflet ist lokal unter
`plentytour/web/static/vendor/` eingebunden (BSD-2-Clause), damit die Oberflaeche
auch ohne Internetzugang startet. Kartenkacheln kommen von OpenStreetMap.

## Rechtliches

PlentyTour ist eine unabhaengige Eigenentwicklung. Uebernommen wurden nur
allgemein bekannte Konzepte der Aussendienstplanung (Besuchsrhythmus,
ABC-Klassifikation, Tourenoptimierung mit Zeitfenstern) - kein Quellcode, keine
Datenbestaende, keine Namensrechte Dritter. Vor der Kuendigung einer bestehenden
Lizenz die Vertragslaufzeit und Kuendigungsfrist pruefen; Kundendaten vorher aus
dem Altsystem exportieren (CSV/Excel), der Import liest sie direkt ein.

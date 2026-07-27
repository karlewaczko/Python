# Python

## SPX 0DTE Flow Monitor

`spx_0dte_flow_monitor.py` fragt alle 2 Minuten ueber den **Unusual Whales MCP**
den SPX-Optionsflow der heute auslaufenden Expiry ab und schickt eine
**Telegram-Nachricht**, sobald ein starker Volumen-Anstieg mit klarer Call-
oder Put-Dominanz zusammenfaellt.

### Funktionsweise

Das MCP-Tool `get_flow_per_expiry` liefert die **kumulierten Tageswerte** je
Expiry. Der Monitor bildet die Differenz zwischen zwei Abfragen und erhaelt so
den Flow des jeweiligen 2-Minuten-Fensters:

1. **Volumen-Anstieg** – das Fenster-Volumen liegt bei mindestens
   `SURGE_FACTOR` (Standard 2,5) des rollierenden **Medians** der letzten 15
   Fenster (30 Minuten) und ueberschreitet zusaetzlich einen absoluten Boden
   von `MIN_INTERVAL_VOLUME` Kontrakten. Der Median statt des Mittelwerts
   sorgt dafuer, dass eine einzelne Spitze die Vergleichsbasis nicht anhebt;
   die Spitze selbst wird erst *nach* der Bewertung in die Baseline
   aufgenommen.
2. **Klare Dominanz** – Calls oder Puts stellen mindestens `DOMINANCE_RATIO`
   (Standard 65 %) des Fenster-Volumens, und die Praemie dieser Seite liegt
   ueber `MIN_SIDE_PREMIUM`.

Nur wenn **beide** Bedingungen erfuellt sind, geht ein Alarm raus. Danach
greift je Richtung ein Cooldown (Standard 10 Minuten), damit ein laenger
laufender Impuls nicht im Minutentakt meldet.

### Wichtig: SPXW statt SPX

Die **taeglichen** SPX-Verfaelle laufen unter dem Ticker **`SPXW`**. Der Ticker
`SPX` enthaelt nur die AM-gesettelten Monatsverfaelle (3. Freitag) und hat an
normalen Tagen gar keine 0DTE-Zeile. Standard ist deshalb `UW_TICKERS=SPXW,SPX`:
An einem 3. Freitag traegt `SPX` zusaetzlich bei, an allen anderen Tagen wird er
stillschweigend uebersprungen.

### Installation

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
cp .env.example .env      # ausfuellen
set -a && . ./.env && set +a
```

### Anmeldung am MCP

Der Server liegt unter `https://mcp.unusualwhales.com/mcp` und verlangt OAuth
(Autorisierungsserver `https://phx.unusualwhales.com/auth`, Scopes `openid`,
`email`, `mcp:tools`, `mcp:resources`). Zwei Wege:

* **Fertiges Token** – `UW_MCP_TOKEN` setzen. Wird direkt als
  `Authorization: Bearer …` geschickt, kein Browser noetig. Einfachster Weg,
  laeuft aber mit dem Token ab.
* **Browser-Anmeldung** – `UW_OAUTH_CLIENT_ID` setzen und einmalig
  `python spx_0dte_flow_monitor.py --login` aufrufen. Es laeuft ein
  Authorization-Code-Flow mit PKCE; Access- und Refresh-Token landen in
  `UW_OAUTH_STORE` (Standard `~/.config/spx0dte/uw_oauth.json`, Rechte `600`)
  und werden danach automatisch erneuert.

Der Autorisierungsserver bietet **keine** dynamische Client-Registrierung an –
die Client-ID muss von Unusual Whales ausgestellt sein. Fehlt sie, bricht der
Monitor sofort mit einem entsprechenden Hinweis ab, statt endlos zu
wiederholen.

> Der MCP-Server beantwortet eine fehlende Anmeldung nicht mit HTTP 401,
> sondern mit einem Tool-Fehler bei Status 200. Der reaktive OAuth-Ablauf des
> MCP-SDK greift dadurch nicht – das Skript besorgt den Token deshalb aktiv vor
> dem Verbinden.

### Nutzung

```bash
# Einmalig am MCP anmelden (nur bei Browser-Variante)
python spx_0dte_flow_monitor.py --login

# Telegram-Anbindung testen
python spx_0dte_flow_monitor.py --test-telegram

# Logik mit synthetischen Daten pruefen (kein MCP, kein Versand)
python spx_0dte_flow_monitor.py --simulate --dry-run --interval 1 --max-cycles 14

# Scharf schalten
python spx_0dte_flow_monitor.py

# Empfindlicher stellen
python spx_0dte_flow_monitor.py --surge-factor 2.0 --dominance 0.60
```

Ausserhalb von 09:30–16:15 ET pausiert der Monitor und schlaeft bis zur
naechsten Eroeffnung (`--ignore-market-hours` deaktiviert das). Feiertage kennt
er nicht – an denen liefert die API keine heutige Expiry und der Monitor bleibt
still.

### Optionen

| CLI | Env | Standard | Bedeutung |
| --- | --- | --- | --- |
| `--ticker` | `UW_TICKERS` | `SPXW,SPX` | Serie(n), kommagetrennt |
| `--interval` | `POLL_SECONDS` | `120` | Abfrageintervall in Sekunden |
| `--surge-factor` | `SURGE_FACTOR` | `2.5` | Vielfaches der Median-Baseline |
| `--min-volume` | `MIN_INTERVAL_VOLUME` | `15000` | Mindestvolumen je Fenster |
| `--dominance` | `DOMINANCE_RATIO` | `0.65` | Mindestanteil einer Seite |
| `--min-premium` | `MIN_SIDE_PREMIUM` | `5000000` | Mindestpraemie der dominanten Seite |
| `--cooldown` | `ALERT_COOLDOWN_SECONDS` | `600` | Sperre je Richtung |
| `--dry-run` | – | aus | Alarme nur loggen |
| `--simulate` | – | aus | synthetische Daten statt MCP |

Die Standardwerte orientieren sich an der realen Groessenordnung von SPXW 0DTE:
rund 3,3 Mio. Kontrakte und ueber 2 Mrd. USD Praemie pro Tag, also grob 17.000
Kontrakte je 2-Minuten-Fenster.

### Beispielnachricht

```
🟢 SPX 0DTE Flow-Alarm - CALL-Dominanz

Serie: SPXW   Expiry: 2026-07-27 (0DTE)
Fenster: 14:32-14:34 ET (2.0 Min.)

Volumen: 82,238 Kontrakte (4.8x Median 16,998)
Calls: 75,524 (92%) - $105.7M
Puts: 6,714 (8%) - $9.1M

Dominante Seite: CALL 92% | Praemie $105.7M
Netto Ask-Bid: $45.3M (ueberwiegend am Ask gekauft)
Trades im Fenster: 12,587 Calls / 1,119 Puts
```

`Netto Ask-Bid` ist die am Ask gehandelte Praemie minus der am Bid gehandelten.
Positiv heisst aggressiv gekauft, negativ aggressiv verkauft – das
unterscheidet echtes Aufnehmen von Praemienverkauf.

### Robustheit

* Verbindungsabbrueche zum MCP werden mit exponentiellem Backoff neu
  aufgebaut; nach fuenf Fehlversuchen in Folge kommt eine Telegram-Warnung.
* Springen die kumulierten Zaehler zurueck (neuer Handelstag, Datenkorrektur)
  oder aendert sich die Zusammensetzung der Serien, wird die Baseline verworfen
  und neu aufgebaut, statt eine Scheinspitze zu melden.
* Ungleichmaessige Abstaende zwischen den Abfragen werden herausgerechnet: das
  Volumen wird auf ein Standardfenster normiert, bevor es mit der Baseline
  verglichen wird.
* Nach einem Neustart dient die erste Abfrage nur als Ausgangspunkt – es wird
  bewusst kein Zustand auf die Platte geschrieben, sonst wuerde die erste
  Differenz nach einer laengeren Pause einen falschen Alarm ausloesen.

### Tests

```bash
python -m unittest -v test_spx_0dte_flow_monitor
```

44 Tests decken das Parsen der API-Antwort (inklusive der als Strings
gelieferten Praemien), die Differenzbildung, die Aggregation ueber mehrere
Serien, alle Alarmbedingungen samt Cooldown, die Marktzeiten-Logik sowie
OAuth-Discovery, Token-Speicher und Refresh ab.

### Noch offen

Die Groessenordnung der Schwellen stammt aus echten Tagesdaten, aber ob
`get_flow_per_expiry` **untertaegig** fortlaufend aktualisiert wird, liess sich
bei geschlossenem Markt nicht pruefen. Beim ersten Lauf waehrend der Handelszeit
zeigt `--verbose` je Zyklus das Fenster-Volumen: bleiben die Differenzen bei
null, aktualisiert die Quelle nur zum Handelsschluss und es muesste auf
`get_option_trades` (Tape-Ebene, mit `newer_than`-Filter) umgestellt werden.

#!/usr/bin/env python3
"""SPX 0DTE Flow Monitor.

Fragt alle 2 Minuten ueber den Unusual Whales MCP den SPX-Optionsflow der
heute auslaufenden Expiry (0DTE) ab und schickt eine Telegram-Nachricht,
sobald zwei Bedingungen gleichzeitig erfuellt sind:

  1. Volumen-Anstieg  - das im letzten Intervall gehandelte 0DTE-Volumen
     liegt deutlich ueber dem rollierenden Median der letzten Intervalle.
  2. Klare Dominanz   - Calls oder Puts stellen einen klar ueberwiegenden
     Anteil dieses Intervall-Volumens.

Datenquelle ist das MCP-Tool `get_flow_per_expiry`. Es liefert die *kumulierten*
Tageswerte je Expiry; der Monitor bildet daraus die Differenz zwischen zwei
Abfragen und erhaelt so den Flow des jeweiligen Zeitfensters.

Beispiel:
    export UW_MCP_URL=https://api.unusualwhales.com/mcp
    export UW_MCP_TOKEN=...
    export TELEGRAM_BOT_TOKEN=...
    export TELEGRAM_CHAT_ID=...
    python spx_0dte_flow_monitor.py
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import html
import json
import logging
import os
import random
import signal
import statistics
import sys
import urllib.error
import urllib.parse
import urllib.request
from collections import deque
from contextlib import AsyncExitStack
from dataclasses import dataclass, field
from datetime import date, datetime, time as dtime, timedelta
from typing import Any, Deque, Iterable, Optional, Sequence

try:  # ab Python 3.9 in der Standardbibliothek
    from zoneinfo import ZoneInfo
except ImportError:  # pragma: no cover
    print("Python 3.9+ mit zoneinfo wird benoetigt.", file=sys.stderr)
    raise

LOG = logging.getLogger("spx0dte")

NY_TZ = ZoneInfo("America/New_York")

# SPX-Indexoptionen handeln regulaer von 09:30 bis 16:15 ET.
MARKET_OPEN = dtime(9, 30)
MARKET_CLOSE = dtime(16, 15)

DEFAULT_MCP_URL = "https://mcp.unusualwhales.com/mcp"
FLOW_TOOL_NAME = "get_flow_per_expiry"

# Der Standard-Agent von urllib ("Python-urllib/3.x") wird von den
# Unusual-Whales-Endpunkten mit HTTP 403 abgewiesen.
USER_AGENT = "spx-0dte-flow-monitor/1.0"


# --------------------------------------------------------------------------
# Konfiguration
# --------------------------------------------------------------------------


def _env_float(name: str, default: float) -> float:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        return float(raw)
    except ValueError:
        LOG.warning("Umgebungsvariable %s=%r ist keine Zahl, nutze %s", name, raw, default)
        return default


def _env_int(name: str, default: int) -> int:
    return int(_env_float(name, float(default)))


@dataclass
class Config:
    """Alle Stellschrauben des Monitors."""

    # Datenquelle. Die taeglichen SPX-Verfaelle laufen unter SPXW; der Ticker
    # SPX enthaelt nur die AM-gesettelten Monatsverfaelle (3. Freitag). An
    # einem 3. Freitag traegt SPX zusaetzlich bei, sonst liefert er keine
    # heutige Expiry und wird stillschweigend uebersprungen.
    tickers: tuple[str, ...] = ("SPXW", "SPX")
    mcp_url: str = DEFAULT_MCP_URL
    mcp_token: Optional[str] = None
    mcp_command: Optional[str] = None  # alternativ: lokaler stdio-MCP-Server
    mcp_args: Sequence[str] = field(default_factory=tuple)

    # Der entfernte Server verlangt OAuth. Ist kein statisches Token gesetzt,
    # laeuft beim ersten Start eine Browser-Anmeldung; die Tokens landen in
    # oauth_store und werden danach automatisch erneuert.
    oauth_client_id: Optional[str] = None
    oauth_client_secret: Optional[str] = None
    oauth_port: int = 8765
    oauth_store: str = os.path.expanduser("~/.config/spx0dte/uw_oauth.json")

    # Telegram
    telegram_token: Optional[str] = None
    telegram_chat_id: Optional[str] = None

    # Takt
    poll_seconds: int = 120

    # Schwellen
    # Groessenordnung SPXW 0DTE: ca. 3,3 Mio. Kontrakte und > 2 Mrd. $ Praemie
    # pro Tag, also grob 17.000 Kontrakte und ~11 Mio. $ je 2-Minuten-Fenster.
    surge_factor: float = 2.5  # Intervall-Volumen >= Faktor * Median-Baseline
    min_interval_volume: int = 15_000  # absoluter Boden gegen Rauschen (Kontrakte)
    dominance_ratio: float = 0.65  # Anteil einer Seite am Intervall-Volumen
    min_side_premium: float = 5_000_000.0  # Mindestpraemie der dominanten Seite ($)
    baseline_window: int = 15  # Anzahl Intervalle im rollierenden Fenster
    min_baseline_samples: int = 5  # vorher wird nicht alarmiert
    alert_cooldown_seconds: int = 600  # Sperre je Richtung nach einem Alarm

    # Verhalten
    ignore_market_hours: bool = False
    dry_run: bool = False  # Alarme nur loggen, nicht senden

    @property
    def use_stdio(self) -> bool:
        return bool(self.mcp_command)

    @property
    def ticker_label(self) -> str:
        return "/".join(self.tickers)

    @classmethod
    def from_env(cls) -> "Config":
        raw_args = os.getenv("UW_MCP_ARGS", "").split()
        return cls(
            tickers=parse_tickers(os.getenv("UW_TICKERS", "SPXW,SPX")),
            mcp_url=os.getenv("UW_MCP_URL", DEFAULT_MCP_URL),
            mcp_token=os.getenv("UW_MCP_TOKEN") or os.getenv("UNUSUAL_WHALES_API_KEY"),
            mcp_command=os.getenv("UW_MCP_COMMAND") or None,
            mcp_args=tuple(raw_args),
            oauth_client_id=os.getenv("UW_OAUTH_CLIENT_ID") or None,
            oauth_client_secret=os.getenv("UW_OAUTH_CLIENT_SECRET") or None,
            oauth_port=_env_int("UW_OAUTH_PORT", 8765),
            oauth_store=os.getenv(
                "UW_OAUTH_STORE", os.path.expanduser("~/.config/spx0dte/uw_oauth.json")
            ),
            telegram_token=os.getenv("TELEGRAM_BOT_TOKEN"),
            telegram_chat_id=os.getenv("TELEGRAM_CHAT_ID"),
            poll_seconds=_env_int("POLL_SECONDS", 120),
            surge_factor=_env_float("SURGE_FACTOR", 2.5),
            min_interval_volume=_env_int("MIN_INTERVAL_VOLUME", 15_000),
            dominance_ratio=_env_float("DOMINANCE_RATIO", 0.65),
            min_side_premium=_env_float("MIN_SIDE_PREMIUM", 5_000_000.0),
            baseline_window=_env_int("BASELINE_WINDOW", 15),
            min_baseline_samples=_env_int("MIN_BASELINE_SAMPLES", 5),
            alert_cooldown_seconds=_env_int("ALERT_COOLDOWN_SECONDS", 600),
        )

    def validate(self, *, live: bool = True) -> None:
        if not self.tickers:
            raise ValueError("Mindestens ein Ticker muss gesetzt sein")
        if not 0.5 < self.dominance_ratio < 1.0:
            raise ValueError("DOMINANCE_RATIO muss zwischen 0.5 und 1.0 liegen")
        if self.surge_factor <= 1.0:
            raise ValueError("SURGE_FACTOR muss groesser als 1.0 sein")
        if self.poll_seconds < 1:
            raise ValueError("POLL_SECONDS muss positiv sein")
        if live and self.poll_seconds < 30:
            raise ValueError("POLL_SECONDS unter 30 belastet die API unnoetig")
        if self.baseline_window < 3:
            raise ValueError("BASELINE_WINDOW muss mindestens 3 sein")
        if self.min_baseline_samples > self.baseline_window:
            raise ValueError("MIN_BASELINE_SAMPLES darf BASELINE_WINDOW nicht ueberschreiten")


# --------------------------------------------------------------------------
# Datenmodell
# --------------------------------------------------------------------------


def parse_tickers(raw: str) -> tuple[str, ...]:
    seen: list[str] = []
    for part in raw.replace(";", ",").split(","):
        symbol = part.strip().upper()
        if symbol and symbol not in seen:
            seen.append(symbol)
    return tuple(seen)


def _num(value: Any) -> float:
    """Wandelt die teils als String gelieferten Zahlenfelder robust in float."""
    if value is None:
        return 0.0
    if isinstance(value, (int, float)):
        return float(value)
    try:
        return float(str(value).strip())
    except ValueError:
        return 0.0


@dataclass(frozen=True)
class Snapshot:
    """Kumulierte Tageswerte einer Expiry zu einem Abfragezeitpunkt."""

    taken_at: datetime
    trading_date: str
    expiry: str
    call_volume: float
    put_volume: float
    call_premium: float
    put_premium: float
    call_premium_ask: float
    call_premium_bid: float
    put_premium_ask: float
    put_premium_bid: float
    call_trades: float
    put_trades: float
    sources: tuple[str, ...] = ()

    @classmethod
    def from_row(cls, row: dict, taken_at: datetime) -> "Snapshot":
        return cls(
            taken_at=taken_at,
            trading_date=str(row.get("date", "")),
            expiry=str(row.get("expiry", "")),
            sources=(str(row.get("ticker", "")),) if row.get("ticker") else (),
            call_volume=_num(row.get("call_volume")),
            put_volume=_num(row.get("put_volume")),
            call_premium=_num(row.get("call_premium")),
            put_premium=_num(row.get("put_premium")),
            call_premium_ask=_num(row.get("call_premium_ask_side")),
            call_premium_bid=_num(row.get("call_premium_bid_side")),
            put_premium_ask=_num(row.get("put_premium_ask_side")),
            put_premium_bid=_num(row.get("put_premium_bid_side")),
            call_trades=_num(row.get("call_trades")),
            put_trades=_num(row.get("put_trades")),
        )

    @property
    def total_volume(self) -> float:
        return self.call_volume + self.put_volume


def aggregate_snapshots(snapshots: Sequence[Snapshot]) -> Snapshot:
    """Fasst die 0DTE-Zeilen mehrerer Ticker-Serien zu einem Snapshot zusammen."""
    if len(snapshots) == 1:
        return snapshots[0]

    first = snapshots[0]
    return Snapshot(
        taken_at=first.taken_at,
        trading_date=first.trading_date,
        expiry=first.expiry,
        call_volume=sum(s.call_volume for s in snapshots),
        put_volume=sum(s.put_volume for s in snapshots),
        call_premium=sum(s.call_premium for s in snapshots),
        put_premium=sum(s.put_premium for s in snapshots),
        call_premium_ask=sum(s.call_premium_ask for s in snapshots),
        call_premium_bid=sum(s.call_premium_bid for s in snapshots),
        put_premium_ask=sum(s.put_premium_ask for s in snapshots),
        put_premium_bid=sum(s.put_premium_bid for s in snapshots),
        call_trades=sum(s.call_trades for s in snapshots),
        put_trades=sum(s.put_trades for s in snapshots),
        sources=tuple(src for s in snapshots for src in s.sources),
    )


@dataclass(frozen=True)
class FlowDelta:
    """Flow, der zwischen zwei Snapshots dazugekommen ist."""

    start: datetime
    end: datetime
    expiry: str
    call_volume: float
    put_volume: float
    call_premium: float
    put_premium: float
    call_net_aggressive: float  # Ask-Praemie minus Bid-Praemie (Calls)
    put_net_aggressive: float  # Ask-Praemie minus Bid-Praemie (Puts)
    call_trades: float
    put_trades: float
    sources: tuple[str, ...] = ()

    @property
    def elapsed_seconds(self) -> float:
        return max((self.end - self.start).total_seconds(), 1.0)

    @property
    def total_volume(self) -> float:
        return self.call_volume + self.put_volume

    @property
    def call_share(self) -> float:
        total = self.total_volume
        return self.call_volume / total if total > 0 else 0.0

    @property
    def put_share(self) -> float:
        total = self.total_volume
        return self.put_volume / total if total > 0 else 0.0

    def normalized_volume(self, poll_seconds: float) -> float:
        """Volumen auf ein Standardintervall skaliert.

        Antwortzeiten und uebersprungene Zyklen verzerren sonst den Vergleich
        mit der Baseline.
        """
        return self.total_volume / self.elapsed_seconds * poll_seconds


def diff_snapshots(previous: Snapshot, current: Snapshot) -> Optional[FlowDelta]:
    """Bildet die Differenz zweier Snapshots derselben Expiry.

    Gibt ``None`` zurueck, wenn die Zaehler zurueckgesprungen sind (neuer
    Handelstag, Datenkorrektur) - dann muss die Baseline neu aufgebaut werden.
    """
    if previous.expiry != current.expiry or previous.trading_date != current.trading_date:
        return None
    # Kommt eine Serie dazu oder faellt weg, sind die Summen nicht vergleichbar.
    if previous.sources != current.sources:
        return None
    if current.call_volume < previous.call_volume or current.put_volume < previous.put_volume:
        return None

    return FlowDelta(
        start=previous.taken_at,
        end=current.taken_at,
        expiry=current.expiry,
        call_volume=current.call_volume - previous.call_volume,
        put_volume=current.put_volume - previous.put_volume,
        call_premium=max(current.call_premium - previous.call_premium, 0.0),
        put_premium=max(current.put_premium - previous.put_premium, 0.0),
        call_net_aggressive=(
            (current.call_premium_ask - previous.call_premium_ask)
            - (current.call_premium_bid - previous.call_premium_bid)
        ),
        put_net_aggressive=(
            (current.put_premium_ask - previous.put_premium_ask)
            - (current.put_premium_bid - previous.put_premium_bid)
        ),
        call_trades=max(current.call_trades - previous.call_trades, 0.0),
        put_trades=max(current.put_trades - previous.put_trades, 0.0),
        sources=current.sources,
    )


@dataclass
class Alert:
    direction: str  # "CALL" oder "PUT"
    delta: FlowDelta
    normalized_volume: float
    baseline: float
    surge_multiple: float
    share: float
    side_premium: float
    net_aggressive: float
    session_totals: Snapshot


# --------------------------------------------------------------------------
# Erkennung
# --------------------------------------------------------------------------


class SurgeDetector:
    """Haelt die rollierende Baseline und entscheidet ueber Alarme."""

    def __init__(self, config: Config) -> None:
        self.config = config
        self._previous: Optional[Snapshot] = None
        self._baseline: Deque[float] = deque(maxlen=config.baseline_window)
        self._last_alert_at: dict[str, datetime] = {}

    def reset(self, reason: str) -> None:
        if self._previous is not None or self._baseline:
            LOG.info("Baseline zurueckgesetzt (%s)", reason)
        self._previous = None
        self._baseline.clear()

    @property
    def baseline_samples(self) -> int:
        return len(self._baseline)

    def baseline_value(self) -> Optional[float]:
        if len(self._baseline) < self.config.min_baseline_samples:
            return None
        return statistics.median(self._baseline)

    def update(self, snapshot: Snapshot) -> tuple[Optional[FlowDelta], Optional[Alert]]:
        """Nimmt einen Snapshot auf und prueft auf Alarm.

        Rueckgabe: (Intervall-Delta oder None, Alarm oder None).
        """
        previous, self._previous = self._previous, snapshot

        if previous is None:
            LOG.info("Erster Snapshot fuer %s - Baseline wird aufgebaut", snapshot.expiry)
            return None, None

        delta = diff_snapshots(previous, snapshot)
        if delta is None:
            self._baseline.clear()
            LOG.info("Zaehler-Sprung erkannt - Baseline wird neu aufgebaut")
            return None, None

        normalized = delta.normalized_volume(self.config.poll_seconds)
        baseline = self.baseline_value()
        alert = (
            self._evaluate(delta, normalized, baseline, snapshot)
            if baseline is not None
            else None
        )

        # Baseline erst nach der Bewertung fuettern, damit die Spitze selbst
        # den Vergleichswert nicht schon anhebt.
        self._baseline.append(normalized)
        return delta, alert

    def _evaluate(
        self,
        delta: FlowDelta,
        normalized: float,
        baseline: float,
        snapshot: Snapshot,
    ) -> Optional[Alert]:
        cfg = self.config

        # Absoluter Boden zuerst: in ruhigen Phasen ist ein Vielfaches einer
        # winzigen Baseline noch kein nennenswerter Flow.
        if normalized < cfg.min_interval_volume:
            return None
        if baseline > 0 and normalized < cfg.surge_factor * baseline:
            return None

        if delta.call_share >= cfg.dominance_ratio:
            direction, share = "CALL", delta.call_share
            side_premium, net_aggressive = delta.call_premium, delta.call_net_aggressive
        elif delta.put_share >= cfg.dominance_ratio:
            direction, share = "PUT", delta.put_share
            side_premium, net_aggressive = delta.put_premium, delta.put_net_aggressive
        else:
            LOG.debug(
                "Volumen-Spitze ohne klare Dominanz (Calls %.0f%%)", delta.call_share * 100
            )
            return None

        if side_premium < cfg.min_side_premium:
            LOG.debug("Dominanz %s, aber Praemie %.0f unter Schwelle", direction, side_premium)
            return None

        if self._in_cooldown(direction, delta.end):
            LOG.info("%s-Alarm unterdrueckt (Cooldown laeuft)", direction)
            return None

        self._last_alert_at[direction] = delta.end
        return Alert(
            direction=direction,
            delta=delta,
            normalized_volume=normalized,
            baseline=baseline,
            surge_multiple=normalized / baseline if baseline > 0 else float("inf"),
            share=share,
            side_premium=side_premium,
            net_aggressive=net_aggressive,
            session_totals=snapshot,
        )

    def _in_cooldown(self, direction: str, now: datetime) -> bool:
        last = self._last_alert_at.get(direction)
        if last is None:
            return False
        return (now - last).total_seconds() < self.config.alert_cooldown_seconds


# --------------------------------------------------------------------------
# Telegram
# --------------------------------------------------------------------------


class TelegramNotifier:
    """Minimaler Telegram-Client (nur Standardbibliothek)."""

    API = "https://api.telegram.org/bot{token}/sendMessage"

    def __init__(self, token: Optional[str], chat_id: Optional[str], dry_run: bool = False) -> None:
        self.token = token
        self.chat_id = chat_id
        self.dry_run = dry_run

    @property
    def configured(self) -> bool:
        return bool(self.token and self.chat_id)

    async def send(self, text: str, retries: int = 3) -> bool:
        if self.dry_run or not self.configured:
            LOG.info("[kein Versand] Telegram-Nachricht:\n%s", text)
            return False
        return await asyncio.to_thread(self._send_blocking, text, retries)

    def _send_blocking(self, text: str, retries: int) -> bool:
        payload = urllib.parse.urlencode(
            {
                "chat_id": self.chat_id,
                "text": text,
                "parse_mode": "HTML",
                "disable_web_page_preview": "true",
            }
        ).encode()
        url = self.API.format(token=self.token)

        for attempt in range(1, retries + 1):
            try:
                request = urllib.request.Request(
                    url, data=payload, method="POST", headers={"User-Agent": USER_AGENT}
                )
                with urllib.request.urlopen(request, timeout=20) as response:
                    body = json.loads(response.read().decode())
                if body.get("ok"):
                    return True
                LOG.error("Telegram-API meldet Fehler: %s", body.get("description"))
            except urllib.error.HTTPError as exc:
                detail = exc.read().decode(errors="replace")[:400]
                LOG.error("Telegram HTTP %s: %s", exc.code, detail)
                if exc.code in (400, 401, 403, 404):
                    return False  # Konfigurationsfehler - Wiederholung sinnlos
            except Exception as exc:  # Netzwerk, Timeout, JSON
                LOG.error("Telegram-Versand fehlgeschlagen (%s/%s): %s", attempt, retries, exc)

            if attempt < retries:
                import time as _time

                _time.sleep(2 ** attempt)

        return False


def _fmt_money(value: float) -> str:
    sign = "-" if value < 0 else ""
    value = abs(value)
    if value >= 1_000_000_000:
        return f"{sign}${value / 1_000_000_000:.2f}B"
    if value >= 1_000_000:
        return f"{sign}${value / 1_000_000:.1f}M"
    if value >= 1_000:
        return f"{sign}${value / 1_000:.0f}K"
    return f"{sign}${value:.0f}"


def format_alert(alert: Alert, config: Config) -> str:
    """Baut die Telegram-Nachricht (HTML)."""
    delta = alert.delta
    is_call = alert.direction == "CALL"
    emoji = "\U0001f7e2" if is_call else "\U0001f534"
    label = "CALL-Dominanz" if is_call else "PUT-Dominanz"
    minutes = delta.elapsed_seconds / 60
    totals = alert.session_totals

    # Ask-Seite minus Bid-Seite zeigt, ob die Praemie aggressiv gekauft wurde.
    if alert.net_aggressive > 0:
        aggression = "ueberwiegend am Ask gekauft"
    elif alert.net_aggressive < 0:
        aggression = "ueberwiegend am Bid verkauft"
    else:
        aggression = "ausgeglichen"

    session_total = totals.total_volume
    session_call_share = totals.call_volume / session_total if session_total > 0 else 0.0

    series = "/".join(delta.sources) or config.ticker_label
    lines = [
        f"{emoji} <b>SPX 0DTE Flow-Alarm - {label}</b>",
        "",
        f"<b>Serie:</b> {html.escape(series)}   "
        f"<b>Expiry:</b> {html.escape(delta.expiry)} (0DTE)",
        f"<b>Fenster:</b> {delta.start.strftime('%H:%M')}-{delta.end.strftime('%H:%M')} ET "
        f"({minutes:.1f} Min.)",
        "",
        f"<b>Volumen:</b> {delta.total_volume:,.0f} Kontrakte "
        f"({alert.surge_multiple:.1f}x Median {alert.baseline:,.0f})",
        f"<b>Calls:</b> {delta.call_volume:,.0f} ({delta.call_share * 100:.0f}%) - "
        f"{_fmt_money(delta.call_premium)}",
        f"<b>Puts:</b> {delta.put_volume:,.0f} ({delta.put_share * 100:.0f}%) - "
        f"{_fmt_money(delta.put_premium)}",
        "",
        f"<b>Dominante Seite:</b> {alert.direction} {alert.share * 100:.0f}% "
        f"| Praemie {_fmt_money(alert.side_premium)}",
        f"<b>Netto Ask-Bid:</b> {_fmt_money(alert.net_aggressive)} ({aggression})",
        f"<b>Trades im Fenster:</b> {delta.call_trades:,.0f} Calls / "
        f"{delta.put_trades:,.0f} Puts",
        "",
        f"<i>Tageskumuliert: {session_total:,.0f} Kontrakte, "
        f"{session_call_share * 100:.0f}% Calls | "
        f"Call-Praemie {_fmt_money(totals.call_premium)}, "
        f"Put-Praemie {_fmt_money(totals.put_premium)}</i>",
    ]
    return "\n".join(lines)


# --------------------------------------------------------------------------
# Datenquellen
# --------------------------------------------------------------------------


class OAuthError(RuntimeError):
    """Fehler waehrend der OAuth-Anmeldung."""


class TokenStore:
    """Legt Tokens auf der Platte ab.

    Ohne Persistenz waere bei jedem Neustart eine Browser-Anmeldung noetig -
    fuer einen dauerhaft laufenden Monitor untauglich.
    """

    def __init__(self, path: str) -> None:
        self.path = path

    def load(self) -> dict:
        try:
            with open(self.path, "r", encoding="utf-8") as handle:
                return json.load(handle)
        except (FileNotFoundError, json.JSONDecodeError, OSError):
            return {}

    def save(self, data: dict) -> None:
        directory = os.path.dirname(os.path.abspath(self.path))
        os.makedirs(directory, exist_ok=True)
        with open(self.path, "w", encoding="utf-8") as handle:
            json.dump(data, handle, indent=2)
        with contextlib.suppress(OSError):
            os.chmod(self.path, 0o600)  # enthaelt Zugangsdaten


class _CallbackCatcher:
    """Nimmt den OAuth-Redirect auf einem lokalen Port entgegen."""

    def __init__(self, port: int) -> None:
        self.port = port
        self.result: tuple[Optional[str], Optional[str]] = (None, None)

    def wait_for_code(self) -> tuple[str, Optional[str]]:
        from http.server import BaseHTTPRequestHandler, HTTPServer

        catcher = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802 - von BaseHTTPRequestHandler vorgegeben
                query = urllib.parse.urlparse(self.path).query
                params = urllib.parse.parse_qs(query)
                catcher.result = (
                    params.get("code", [None])[0],
                    params.get("state", [None])[0],
                )
                body = (
                    "<html><body style='font-family:sans-serif'>"
                    "<h3>Unusual Whales verbunden.</h3>"
                    "<p>Dieses Fenster kann geschlossen werden.</p>"
                    "</body></html>"
                ).encode()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args: Any) -> None:
                return  # kein Zugriffslog auf stdout

        with HTTPServer(("127.0.0.1", self.port), Handler) as server:
            server.timeout = 300
            server.handle_request()

        code, state = self.result
        if not code:
            raise RuntimeError("OAuth-Redirect enthielt keinen Code")
        return code, state


def _post_form(url: str, fields: dict, timeout: float = 30.0) -> dict:
    data = urllib.parse.urlencode({k: v for k, v in fields.items() if v is not None}).encode()
    request = urllib.request.Request(
        url,
        data=data,
        method="POST",
        headers={"Accept": "application/json", "User-Agent": USER_AGENT},
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return json.loads(response.read().decode())
    except urllib.error.HTTPError as exc:
        raise OAuthError(f"{url} -> HTTP {exc.code}: {exc.read().decode(errors='replace')[:300]}")


def _get_json(url: str, timeout: float = 30.0) -> dict:
    request = urllib.request.Request(
        url, headers={"Accept": "application/json", "User-Agent": USER_AGENT}
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.loads(response.read().decode())


class UWOAuth:
    """OAuth 2.0 mit PKCE gegen den Unusual Whales Autorisierungsserver.

    Der MCP-Server beantwortet fehlende Anmeldung nicht mit HTTP 401, sondern
    mit einem Tool-Fehler. Der reaktive OAuth-Ablauf des MCP-SDK greift daher
    nicht - der Token wird hier aktiv vor dem Verbinden besorgt.
    """

    def __init__(self, config: "Config") -> None:
        self.config = config
        self.store = TokenStore(config.oauth_store)
        self._metadata: Optional[dict] = None

    @property
    def redirect_uri(self) -> str:
        return f"http://localhost:{self.config.oauth_port}/callback"

    # -- Discovery ---------------------------------------------------------

    def _discover(self) -> dict:
        if self._metadata is not None:
            return self._metadata

        parts = urllib.parse.urlsplit(self.config.mcp_url)
        origin = f"{parts.scheme}://{parts.netloc}"
        resource_doc = _get_json(f"{origin}/.well-known/oauth-protected-resource")
        resource = resource_doc.get("resource", origin)
        servers = resource_doc.get("authorization_servers") or []
        if not servers:
            raise OAuthError("Der MCP-Server nennt keinen Autorisierungsserver")

        issuer = servers[0].rstrip("/")
        issuer_parts = urllib.parse.urlsplit(issuer)
        # RFC 8414 schiebt den Pfad hinter das well-known-Segment; einige
        # Server bieten zusaetzlich das OIDC-Dokument an.
        candidates = [
            f"{issuer_parts.scheme}://{issuer_parts.netloc}"
            f"/.well-known/oauth-authorization-server{issuer_parts.path}",
            f"{issuer}/.well-known/openid-configuration",
            f"{issuer_parts.scheme}://{issuer_parts.netloc}/.well-known/oauth-authorization-server",
        ]

        errors: list[str] = []
        for url in candidates:
            try:
                metadata = _get_json(url)
            except Exception as exc:
                errors.append(f"{url}: {exc}")
                continue
            if metadata.get("authorization_endpoint") and metadata.get("token_endpoint"):
                metadata["_resource"] = resource
                metadata["_scopes"] = " ".join(
                    resource_doc.get("scopes_supported")
                    or metadata.get("scopes_supported")
                    or ["openid", "mcp:tools"]
                )
                self._metadata = metadata
                LOG.debug("OAuth-Metadaten von %s", url)
                return metadata

        raise OAuthError(
            f"Keine OAuth-Metadaten unter {issuer} gefunden:\n  " + "\n  ".join(errors)
        )

    # -- Token besorgen ----------------------------------------------------

    async def access_token(self) -> str:
        return await asyncio.to_thread(self._access_token_blocking)

    def _access_token_blocking(self) -> str:
        stored = self.store.load()
        now = datetime.now().timestamp()

        token = stored.get("access_token")
        expires_at = float(stored.get("expires_at") or 0)
        if token and expires_at - 60 > now:
            return token

        if stored.get("refresh_token"):
            try:
                return self._refresh(stored["refresh_token"])
            except OAuthError as exc:
                LOG.warning("Token-Refresh fehlgeschlagen (%s) - neue Anmeldung noetig", exc)

        return self._authorize()

    def _store_tokens(self, payload: dict) -> str:
        access_token = payload.get("access_token")
        if not access_token:
            raise OAuthError(f"Antwort enthaelt kein access_token: {str(payload)[:200]}")

        data = self.store.load()
        data["access_token"] = access_token
        data["expires_at"] = datetime.now().timestamp() + float(payload.get("expires_in") or 3600)
        if payload.get("refresh_token"):
            data["refresh_token"] = payload["refresh_token"]
        self.store.save(data)
        return access_token

    def _refresh(self, refresh_token: str) -> str:
        metadata = self._discover()
        LOG.info("Erneuere OAuth-Token")
        payload = _post_form(
            metadata["token_endpoint"],
            {
                "grant_type": "refresh_token",
                "refresh_token": refresh_token,
                "client_id": self.config.oauth_client_id,
                "client_secret": self.config.oauth_client_secret,
                "resource": metadata.get("_resource"),
            },
        )
        return self._store_tokens(payload)

    def _authorize(self) -> str:
        import base64
        import hashlib
        import secrets
        import webbrowser

        metadata = self._discover()
        if not self.config.oauth_client_id:
            raise OAuthError(
                "UW_OAUTH_CLIENT_ID fehlt. Der Unusual-Whales-Autorisierungsserver bietet "
                "keine dynamische Client-Registrierung an - die Client-ID muss von Unusual "
                "Whales ausgestellt werden. Alternativ ein fertiges Zugriffstoken in "
                "UW_MCP_TOKEN hinterlegen."
            )

        verifier = base64.urlsafe_b64encode(secrets.token_bytes(64)).decode().rstrip("=")
        challenge = (
            base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest())
            .decode()
            .rstrip("=")
        )
        state = secrets.token_urlsafe(24)

        params = {
            "response_type": "code",
            "client_id": self.config.oauth_client_id,
            "redirect_uri": self.redirect_uri,
            "scope": metadata["_scopes"],
            "state": state,
            "code_challenge": challenge,
            "code_challenge_method": "S256",
            "resource": metadata.get("_resource"),
        }
        auth_url = (
            metadata["authorization_endpoint"] + "?"
            + urllib.parse.urlencode({k: v for k, v in params.items() if v is not None})
        )

        LOG.info("Browser-Anmeldung noetig. Falls sich nichts oeffnet, aufrufen:\n%s", auth_url)
        with contextlib.suppress(Exception):
            webbrowser.open(auth_url)

        LOG.info("Warte auf Redirect an %s ...", self.redirect_uri)
        code, returned_state = _CallbackCatcher(self.config.oauth_port).wait_for_code()
        if returned_state != state:
            raise OAuthError("State stimmt nicht ueberein - Anmeldung abgebrochen")

        payload = _post_form(
            metadata["token_endpoint"],
            {
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": self.redirect_uri,
                "client_id": self.config.oauth_client_id,
                "client_secret": self.config.oauth_client_secret,
                "code_verifier": verifier,
                "resource": metadata.get("_resource"),
            },
        )
        LOG.info("OAuth-Anmeldung erfolgreich, Token gespeichert in %s", self.store.path)
        return self._store_tokens(payload)


class FlowSource:
    """Schnittstelle fuer Flow-Datenquellen."""

    async def __aenter__(self) -> "FlowSource":
        return self

    async def __aexit__(self, *exc_info: Any) -> None:
        return None

    async def fetch_rows(self, ticker: str) -> list[dict]:
        raise NotImplementedError


class UnusualWhalesMCPSource(FlowSource):
    """Liest `get_flow_per_expiry` ueber den Unusual Whales MCP.

    Unterstuetzt den entfernten Server (Streamable HTTP) und einen lokal
    gestarteten Server (stdio). Die Session wird gehalten und bei Fehlern
    automatisch neu aufgebaut.
    """

    def __init__(self, config: Config) -> None:
        self.config = config
        self._stack: Optional[AsyncExitStack] = None
        self._session: Any = None
        self._tool_name: Optional[str] = None
        self._oauth = UWOAuth(config)

    async def __aexit__(self, *exc_info: Any) -> None:
        await self._disconnect()

    async def _disconnect(self) -> None:
        if self._stack is not None:
            with contextlib.suppress(Exception):
                await self._stack.aclose()
        self._stack = None
        self._session = None
        self._tool_name = None

    async def _connect(self) -> None:
        from mcp import ClientSession, StdioServerParameters
        from mcp.client.stdio import stdio_client

        stack = AsyncExitStack()
        try:
            if self.config.use_stdio:
                LOG.info("Verbinde mit lokalem MCP-Server: %s", self.config.mcp_command)
                params = StdioServerParameters(
                    command=self.config.mcp_command,
                    args=list(self.config.mcp_args),
                    env=os.environ.copy(),
                )
                read, write = await stack.enter_async_context(stdio_client(params))
            else:
                from mcp.client.streamable_http import streamablehttp_client

                LOG.info("Verbinde mit MCP-Server: %s", self.config.mcp_url)
                # Statisches Token hat Vorrang, sonst OAuth (gecached auf Platte).
                token = self.config.mcp_token
                if not token:
                    token = await self._oauth.access_token()
                read, write, _ = await stack.enter_async_context(
                    streamablehttp_client(
                        self.config.mcp_url, headers={"Authorization": f"Bearer {token}"}
                    )
                )

            session = await stack.enter_async_context(ClientSession(read, write))
            await session.initialize()
            self._tool_name = await self._resolve_tool_name(session)
            self._stack = stack
            self._session = session
            LOG.info("MCP verbunden, nutze Tool '%s'", self._tool_name)
        except BaseException:
            with contextlib.suppress(Exception):
                await stack.aclose()
            raise

    async def _resolve_tool_name(self, session: Any) -> str:
        """Findet den Tool-Namen; Server praefixen ihn teils unterschiedlich."""
        listing = await session.list_tools()
        names = [tool.name for tool in listing.tools]
        if FLOW_TOOL_NAME in names:
            return FLOW_TOOL_NAME
        for name in names:
            if name.endswith(FLOW_TOOL_NAME):
                return name
        raise RuntimeError(
            f"Tool '{FLOW_TOOL_NAME}' nicht gefunden. Verfuegbar: {', '.join(sorted(names)[:20])}"
        )

    async def fetch_rows(self, ticker: str) -> list[dict]:
        if self._session is None:
            await self._connect()

        try:
            result = await self._session.call_tool(self._tool_name, {"ticker": ticker})
        except Exception:
            LOG.warning("MCP-Aufruf fehlgeschlagen - Verbindung wird erneuert")
            await self._disconnect()
            raise

        if getattr(result, "isError", False):
            raise RuntimeError(f"MCP-Tool meldet Fehler: {_result_text(result)[:300]}")

        return _extract_rows(result)


def _result_text(result: Any) -> str:
    parts = []
    for block in getattr(result, "content", []) or []:
        text = getattr(block, "text", None)
        if text:
            parts.append(text)
    return "\n".join(parts)


def _extract_rows(result: Any) -> list[dict]:
    """Holt die Datenzeilen aus einem MCP-Tool-Ergebnis."""
    payload: Any = getattr(result, "structuredContent", None)

    if payload is None:
        text = _result_text(result)
        if not text.strip():
            return []
        try:
            payload = json.loads(text)
        except json.JSONDecodeError as exc:
            raise RuntimeError(f"Antwort ist kein JSON: {text[:200]}") from exc

    return _rows_from_payload(payload)


def _rows_from_payload(payload: Any) -> list[dict]:
    if isinstance(payload, list):
        return [row for row in payload if isinstance(row, dict)]
    if isinstance(payload, dict):
        for key in ("data", "result", "rows", "chains"):
            if key in payload:
                return _rows_from_payload(payload[key])
        if "expiry" in payload:
            return [payload]
    return []


class SimulatedFlowSource(FlowSource):
    """Erzeugt synthetischen Flow - fuer Tests ohne Marktdaten/Zugang."""

    def __init__(self, spike_after: int = 6) -> None:
        self.spike_after = spike_after
        self.calls = 600_000.0
        self.puts = 610_000.0
        self.call_premium = 340_000_000.0
        self.put_premium = 430_000_000.0
        self.call_ask = 130_000_000.0
        self.call_bid = 135_000_000.0
        self.put_ask = 155_000_000.0
        self.put_bid = 175_000_000.0
        self.call_trades = 235_000.0
        self.put_trades = 240_000.0
        self.calls_count = 0

    async def fetch_rows(self, ticker: str) -> list[dict]:
        self.calls_count += 1
        spike = self.calls_count >= self.spike_after and self.calls_count % 6 == 0

        # ca. 8.500 Kontrakte je Seite und Fenster entspricht einem normalen
        # 2-Minuten-Takt in SPXW 0DTE.
        base = random.uniform(7_500, 9_500)
        if spike:
            call_add, put_add = base * 9, base * 0.8
        else:
            call_add = base * random.uniform(0.85, 1.15)
            put_add = base * random.uniform(0.85, 1.15)

        self.calls += call_add
        self.puts += put_add
        self.call_premium += call_add * 1400
        self.put_premium += put_add * 1350
        self.call_ask += call_add * (1100 if spike else 600)
        self.call_bid += call_add * 500
        self.put_ask += put_add * 600
        self.put_bid += put_add * 620
        self.call_trades += call_add / 6
        self.put_trades += put_add / 6

        today = datetime.now(NY_TZ).date().isoformat()
        return [
            {
                "date": today,
                "ticker": ticker,
                "expiry": today,
                "call_volume": round(self.calls),
                "put_volume": round(self.puts),
                "call_premium": f"{self.call_premium:.4f}",
                "put_premium": f"{self.put_premium:.4f}",
                "call_premium_ask_side": f"{self.call_ask:.4f}",
                "call_premium_bid_side": f"{self.call_bid:.4f}",
                "put_premium_ask_side": f"{self.put_ask:.4f}",
                "put_premium_bid_side": f"{self.put_bid:.4f}",
                "call_trades": round(self.call_trades),
                "put_trades": round(self.put_trades),
            },
            {
                "date": today,
                "ticker": ticker,
                "expiry": (date.fromisoformat(today) + timedelta(days=30)).isoformat(),
                "call_volume": 40_000,
                "put_volume": 50_000,
                "call_premium": "1000000.0",
                "put_premium": "1000000.0",
            },
        ]


# --------------------------------------------------------------------------
# Marktzeiten
# --------------------------------------------------------------------------


def now_et() -> datetime:
    return datetime.now(NY_TZ)


def is_market_open(moment: datetime) -> bool:
    """Grobe RTH-Pruefung. Feiertage kennt sie nicht - an denen liefert die
    API schlicht keine heutige Expiry und der Monitor bleibt still."""
    if moment.weekday() >= 5:
        return False
    return MARKET_OPEN <= moment.timetz().replace(tzinfo=None) <= MARKET_CLOSE


def seconds_until_open(moment: datetime) -> float:
    candidate = moment.replace(
        hour=MARKET_OPEN.hour, minute=MARKET_OPEN.minute, second=0, microsecond=0
    )
    if candidate <= moment:
        candidate += timedelta(days=1)
    while candidate.weekday() >= 5:
        candidate += timedelta(days=1)
    return max((candidate - moment).total_seconds(), 60.0)


def pick_zero_dte(rows: Iterable[dict], today: str) -> Optional[dict]:
    """Sucht die Zeile der heute auslaufenden Expiry."""
    for row in rows:
        if str(row.get("expiry", "")) == today:
            return row
    return None


# --------------------------------------------------------------------------
# Hauptschleife
# --------------------------------------------------------------------------


async def monitor(config: Config, source: FlowSource, notifier: TelegramNotifier,
                  stop: asyncio.Event, max_cycles: Optional[int] = None) -> int:
    detector = SurgeDetector(config)
    cycles = 0
    consecutive_errors = 0
    current_session: Optional[str] = None

    async with source:
        while not stop.is_set():
            if max_cycles is not None and cycles >= max_cycles:
                break
            cycles += 1

            moment = now_et()
            if not config.ignore_market_hours and not is_market_open(moment):
                detector.reset("ausserhalb der Handelszeiten")
                wait = min(seconds_until_open(moment), 900.0)
                LOG.info("Markt geschlossen (%s ET) - warte %.0f Min.", moment.strftime("%H:%M"), wait / 60)
                await _sleep_or_stop(stop, wait)
                continue

            try:
                today = moment.date().isoformat()
                snapshots = []
                for ticker in config.tickers:
                    row = pick_zero_dte(await source.fetch_rows(ticker), today)
                    if row is not None:
                        row.setdefault("ticker", ticker)
                        snapshots.append(Snapshot.from_row(row, moment))
                consecutive_errors = 0
            except OAuthError as exc:
                # Fehlende oder falsche Zugangsdaten heilen sich nicht durch
                # Warten - hier hat Weiterlaufen keinen Sinn.
                LOG.error("OAuth-Fehler: %s", exc)
                await notifier.send(
                    "⚠️ <b>SPX 0DTE Monitor</b>\nAnmeldung am Unusual Whales MCP "
                    f"fehlgeschlagen:\n<code>{html.escape(str(exc)[:300])}</code>"
                )
                break
            except Exception as exc:
                consecutive_errors += 1
                backoff = min(config.poll_seconds, 15 * 2 ** min(consecutive_errors - 1, 4))
                LOG.error("Abruf fehlgeschlagen (%s. Fehler): %s", consecutive_errors, exc)
                if consecutive_errors == 5:
                    await notifier.send(
                        "⚠️ <b>SPX 0DTE Monitor</b>\nDatenabruf schlaegt seit 5 Versuchen "
                        f"fehl:\n<code>{html.escape(str(exc)[:300])}</code>"
                    )
                await _sleep_or_stop(stop, backoff)
                continue

            if not snapshots:
                detector.reset("keine 0DTE-Expiry in den Daten")
                LOG.info(
                    "Keine Expiry %s bei %s - kein Handelstag oder Daten noch nicht da",
                    today,
                    config.ticker_label,
                )
                await _sleep_or_stop(stop, config.poll_seconds)
                continue

            snapshot = aggregate_snapshots(snapshots)
            if current_session != snapshot.trading_date:
                if current_session is not None:
                    detector.reset("neuer Handelstag")
                current_session = snapshot.trading_date

            delta, alert = detector.update(snapshot)

            if delta is not None:
                LOG.info(
                    "%s | Fenster %.0fs: %s Kontrakte (C %.0f%% / P %.0f%%), Baseline %s/%s",
                    snapshot.expiry,
                    delta.elapsed_seconds,
                    f"{delta.total_volume:,.0f}",
                    delta.call_share * 100,
                    delta.put_share * 100,
                    detector.baseline_samples,
                    config.baseline_window,
                )

            if alert is not None:
                message = format_alert(alert, config)
                LOG.warning(
                    "ALARM %s: %.1fx Baseline, %.0f%% Anteil",
                    alert.direction,
                    alert.surge_multiple,
                    alert.share * 100,
                )
                await notifier.send(message)

            await _sleep_or_stop(stop, config.poll_seconds)

    LOG.info("Monitor beendet nach %s Zyklen", cycles)
    return cycles


async def _sleep_or_stop(stop: asyncio.Event, seconds: float) -> None:
    with contextlib.suppress(asyncio.TimeoutError):
        await asyncio.wait_for(stop.wait(), timeout=seconds)


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Ueberwacht SPX 0DTE Optionsflow ueber den Unusual Whales MCP "
                    "und alarmiert per Telegram.",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    parser.add_argument("--ticker", help="Serie(n), kommagetrennt (Standard: SPXW,SPX)")
    parser.add_argument("--interval", type=int, help="Abfrageintervall in Sekunden")
    parser.add_argument("--surge-factor", type=float, help="Vielfaches der Baseline fuer einen Alarm")
    parser.add_argument("--dominance", type=float, help="Mindestanteil einer Seite (0.5-1.0)")
    parser.add_argument("--min-volume", type=int, help="Mindestvolumen je Intervall (Kontrakte)")
    parser.add_argument("--min-premium", type=float, help="Mindestpraemie der dominanten Seite ($)")
    parser.add_argument("--cooldown", type=int, help="Sperre je Richtung in Sekunden")
    parser.add_argument("--ignore-market-hours", action="store_true",
                        help="Auch ausserhalb 09:30-16:15 ET abfragen")
    parser.add_argument("--dry-run", action="store_true",
                        help="Alarme nur loggen, nicht per Telegram senden")
    parser.add_argument("--simulate", action="store_true",
                        help="Synthetische Daten statt MCP (Test der Logik/Alarme)")
    parser.add_argument("--test-telegram", action="store_true",
                        help="Nur eine Testnachricht senden und beenden")
    parser.add_argument("--login", action="store_true",
                        help="Nur die OAuth-Anmeldung durchfuehren und beenden")
    parser.add_argument("--max-cycles", type=int, help="Nach N Zyklen beenden (Tests)")
    parser.add_argument("--verbose", "-v", action="store_true", help="Debug-Logging")
    return parser


def apply_args(config: Config, args: argparse.Namespace) -> Config:
    if args.ticker:
        config.tickers = parse_tickers(args.ticker)
    if args.interval:
        config.poll_seconds = args.interval
    if args.surge_factor:
        config.surge_factor = args.surge_factor
    if args.dominance:
        config.dominance_ratio = args.dominance
    if args.min_volume is not None:
        config.min_interval_volume = args.min_volume
    if args.min_premium is not None:
        config.min_side_premium = args.min_premium
    if args.cooldown is not None:
        config.alert_cooldown_seconds = args.cooldown
    if args.ignore_market_hours:
        config.ignore_market_hours = True
    if args.dry_run:
        config.dry_run = True
    return config


async def async_main(argv: Optional[Sequence[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)-7s %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    config = apply_args(Config.from_env(), args)
    try:
        config.validate(live=not args.simulate)
    except ValueError as exc:
        LOG.error("Konfigurationsfehler: %s", exc)
        return 2

    notifier = TelegramNotifier(config.telegram_token, config.telegram_chat_id, config.dry_run)

    if args.test_telegram:
        ok = await notifier.send(
            "✅ <b>SPX 0DTE Monitor</b>\nTestnachricht - Telegram-Anbindung funktioniert."
        )
        if not ok:
            LOG.error("Testnachricht nicht zugestellt (TELEGRAM_BOT_TOKEN/TELEGRAM_CHAT_ID pruefen)")
        return 0 if ok else 1

    if args.login:
        try:
            await UWOAuth(config).access_token()
        except OAuthError as exc:
            LOG.error("Anmeldung fehlgeschlagen: %s", exc)
            return 1
        LOG.info("Angemeldet. Token liegt in %s", config.oauth_store)
        return 0

    if not notifier.configured and not config.dry_run:
        LOG.warning(
            "TELEGRAM_BOT_TOKEN/TELEGRAM_CHAT_ID fehlen - Alarme werden nur geloggt."
        )

    if args.simulate:
        LOG.info("Simulationsmodus: synthetische Daten, kein MCP-Zugriff")
        source: FlowSource = SimulatedFlowSource()
        config.ignore_market_hours = True
        config.tickers = config.tickers[:1]  # Simulation liefert nur eine Serie
    else:
        if not config.use_stdio and not config.mcp_token:
            LOG.info(
                "Kein UW_MCP_TOKEN gesetzt - nutze OAuth (Token-Speicher: %s)",
                config.oauth_store,
            )
        source = UnusualWhalesMCPSource(config)

    LOG.info(
        "Start: %s 0DTE | Intervall %ss | Surge %.1fx | Dominanz %.0f%% | "
        "Min-Volumen %s | Cooldown %ss",
        config.ticker_label,
        config.poll_seconds,
        config.surge_factor,
        config.dominance_ratio * 100,
        config.min_interval_volume,
        config.alert_cooldown_seconds,
    )

    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        with contextlib.suppress(NotImplementedError):
            loop.add_signal_handler(sig, stop.set)

    await monitor(config, source, notifier, stop, max_cycles=args.max_cycles)
    return 0


def main() -> int:
    try:
        return asyncio.run(async_main())
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    sys.exit(main())

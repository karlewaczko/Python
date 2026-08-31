"""Fahrzeit-/Distanzmatrix.

Primaerquelle ist ein echter Routing-Dienst (OSRM oder OpenRouteService, siehe
``providers.py``). Ohne Dienst wird auf ein kalibriertes Luftlinienmodell mit
Umwegfaktor und geschwindigkeitsabhaengigen Klassen zurueckgefallen, damit die
Planung auch ohne Netz funktioniert - dann sind Zeiten und Kilometer aber
Schaetzwerte.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Iterable, Sequence

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..config import settings
from ..models import TravelCache
from .providers import build_provider

Point = tuple[float, float]  # (lat, lon)

EARTH_RADIUS_KM = 6371.0088


def haversine_km(a: Point, b: Point) -> float:
    lat1, lon1 = math.radians(a[0]), math.radians(a[1])
    lat2, lon2 = math.radians(b[0]), math.radians(b[1])
    dlat, dlon = lat2 - lat1, lon2 - lon1
    h = math.sin(dlat / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin(dlon / 2) ** 2
    return 2 * EARTH_RADIUS_KM * math.asin(min(1.0, math.sqrt(h)))


def estimate_travel(a: Point, b: Point) -> tuple[float, float]:
    """Fallback-Schaetzung (Minuten, km) ohne Routing-Service."""
    air_km = haversine_km(a, b)
    if air_km < 0.05:
        return 0.0, 0.0
    road_km = air_km * settings.detour_factor
    if road_km < 8:
        speed = settings.speed_city_kmh
    elif road_km < 40:
        speed = settings.speed_regional_kmh
    else:
        # Mischgeschwindigkeit: Zubringer + Schnellstrasse
        speed = (settings.speed_regional_kmh * 15 + settings.speed_highway_kmh * (road_km - 15)) / road_km
    minutes = road_km / speed * 60.0 + 2.0  # +2 min Zufahrt/Parken
    return minutes, road_km


def _key(a: Point, b: Point) -> str:
    return f"{a[0]:.4f},{a[1]:.4f}|{b[0]:.4f},{b[1]:.4f}"


@dataclass
class TravelProvider:
    """Liefert Fahrzeiten zwischen Punkten, mit In-Memory- und DB-Cache.

    ``service`` ist ein Routing-Dienst aus ``providers.py``; fehlt er oder faellt
    er aus, wird geschaetzt. ``last_error`` haelt die letzte Dienstmeldung fest,
    damit die Oberflaeche sagen kann, *warum* geschaetzt wurde.
    """

    session: Session | None = None
    service: object | None = None
    _mem: dict[str, tuple[float, float]] = field(default_factory=dict)
    _dirty: dict[str, tuple[float, float, str]] = field(default_factory=dict)
    service_failed: bool = False
    last_error: str = ""
    estimated_pairs: int = 0
    routed_pairs: int = 0

    @classmethod
    def from_settings(cls, session: Session | None = None, rep=None) -> "TravelProvider":
        """Dienst aus den Einstellungen des Mitarbeiters bzw. der Umgebung bauen."""
        kind = url = key = ""
        if rep is not None:
            kind = (rep.routing_provider or "").strip()
            url = (rep.routing_url or "").strip()
            key = (rep.routing_api_key or "").strip()
        if not kind:
            kind, url, key = settings.routing_provider, settings.osrm_url, settings.routing_api_key
        service = build_provider(kind, url, key) if settings.online else None
        return cls(session=session, service=service)

    @property
    def uses_service(self) -> bool:
        return self.service is not None and not self.service_failed

    @property
    def mode(self) -> str:
        if self.service is None:
            return "estimate"
        return "estimate_fallback" if self.service_failed else getattr(self.service, "name", "osrm")

    # ------------------------------------------------------------------ API
    def minutes(self, a: Point, b: Point) -> float:
        return self.pair(a, b)[0]

    def pair(self, a: Point, b: Point) -> tuple[float, float]:
        key = _key(a, b)
        if key in self._mem:
            return self._mem[key]
        cached = self._db_get(key)
        if cached is not None:
            self._mem[key] = cached
            return cached
        if self.uses_service:
            table = self._fetch_table([a, b])
            if table is not None:
                minutes, km = table[0][1]
                self._store(key, minutes, km, self.mode)
                return minutes, km
        minutes, km = estimate_travel(a, b)
        self._store(key, minutes, km, "estimate")
        return minutes, km

    def warm(self, points: Sequence[Point]) -> None:
        """Alle Paare vorab laden (ein Dienst-Request statt n^2 Einzelabfragen)."""
        points = list(points)
        if len(points) < 2:
            return
        missing = [
            (i, j)
            for i in range(len(points))
            for j in range(len(points))
            if i != j and _key(points[i], points[j]) not in self._mem
        ]
        if not missing:
            return
        if self.session is not None:
            for i, j in list(missing):
                key = _key(points[i], points[j])
                cached = self._db_get(key)
                if cached is not None:
                    self._mem[key] = cached
            missing = [(i, j) for i, j in missing if _key(points[i], points[j]) not in self._mem]
        if not missing:
            return

        if self.uses_service and self._warm_via_service(points):
            return
        for i, j in missing:
            key = _key(points[i], points[j])
            minutes, km = estimate_travel(points[i], points[j])
            self._store(key, minutes, km, "estimate")

    def matrix(self, points: Sequence[Point]) -> tuple[list[list[float]], list[list[float]]]:
        """Vollstaendige (Minuten-, km-)Matrix."""
        self.warm(points)
        n = len(points)
        mins = [[0.0] * n for _ in range(n)]
        kms = [[0.0] * n for _ in range(n)]
        for i in range(n):
            for j in range(n):
                if i == j:
                    continue
                mins[i][j], kms[i][j] = self.pair(points[i], points[j])
        return mins, kms

    def flush(self) -> None:
        """Neu berechnete Werte in den DB-Cache schreiben."""
        if not (self.session is not None and settings.cache_travel and self._dirty):
            self._dirty.clear()
            return
        existing = set(
            self.session.scalars(
                select(TravelCache.key).where(TravelCache.key.in_(list(self._dirty)))
            ).all()
        )
        for key, (minutes, km, source) in self._dirty.items():
            if key in existing:
                continue
            self.session.add(TravelCache(key=key, minutes=minutes, km=km, source=source))
        self.session.flush()
        self._dirty.clear()

    # -------------------------------------------------------------- interna
    def _store(self, key: str, minutes: float, km: float, source: str) -> None:
        self._mem[key] = (minutes, km)
        if source == "estimate":
            self.estimated_pairs += 1
        else:
            self.routed_pairs += 1
            self._dirty[key] = (minutes, km, source)

    def _db_get(self, key: str) -> tuple[float, float] | None:
        if self.session is None or not settings.cache_travel:
            return None
        row = self.session.scalar(select(TravelCache).where(TravelCache.key == key))
        return (row.minutes, row.km) if row else None

    def _warm_via_service(self, points: Sequence[Point]) -> bool:
        chunk = getattr(self.service, "max_points", 90)
        n = len(points)
        for start in range(0, n, chunk):
            chunk_rows = list(range(start, min(start + chunk, n)))
            for cstart in range(0, n, chunk):
                chunk_cols = list(range(cstart, min(cstart + chunk, n)))
                idx = sorted(set(chunk_rows) | set(chunk_cols))
                table = self._fetch_table([points[i] for i in idx])
                if table is None:
                    return False
                pos = {orig: k for k, orig in enumerate(idx)}
                for i in chunk_rows:
                    for j in chunk_cols:
                        if i == j:
                            continue
                        minutes, km = table[pos[i]][pos[j]]
                        self._store(_key(points[i], points[j]), minutes, km, self.mode)
        return True

    def _fetch_table(self, points: Sequence[Point]) -> list[list[tuple[float, float]]] | None:
        try:
            durations, distances = self.service.table(points)  # type: ignore[union-attr]
        except Exception as exc:
            self.service_failed = True
            self.last_error = str(exc)[:300]
            return None

        table: list[list[tuple[float, float]]] = []
        for i, row in enumerate(durations):
            out_row: list[tuple[float, float]] = []
            for j, duration in enumerate(row):
                if duration is None:
                    minutes, km = estimate_travel(points[i], points[j])
                else:
                    minutes = duration / 60.0
                    distance = distances[i][j] if distances else None
                    km = (
                        distance / 1000.0
                        if distance is not None
                        else haversine_km(points[i], points[j]) * settings.detour_factor
                    )
                out_row.append((minutes, km))
            table.append(out_row)
        return table

    def geometry(self, points: Sequence[Point]) -> list[Point] | None:
        """Tatsaechlicher Streckenverlauf fuer die Karte (None = Luftlinie)."""
        points = [p for p in points if p is not None]
        if not self.uses_service or len(points) < 2:
            return None
        try:
            return self.service.geometry(points)  # type: ignore[union-attr]
        except Exception as exc:
            self.last_error = str(exc)[:300]
            return None


def total_route_minutes(provider: TravelProvider, route: Iterable[Point]) -> float:
    route = list(route)
    return sum(provider.minutes(route[i], route[i + 1]) for i in range(len(route) - 1))

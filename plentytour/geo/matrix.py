"""Fahrzeit-/Distanzmatrix.

Primaerquelle ist ein OSRM-kompatibler Routing-Service (``PT_OSRM_URL``,
benoetigt das optionale Paket ``requests``).
Ohne Service wird auf ein kalibriertes Luftlinienmodell mit Umwegfaktor und
geschwindigkeitsabhaengigen Klassen zurueckgefallen, damit die Planung auch
offline funktioniert.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Iterable, Sequence

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..config import settings
from ..models import TravelCache

Point = tuple[float, float]  # (lat, lon)

EARTH_RADIUS_KM = 6371.0088
MAX_TABLE_SIZE = 90  # Koordinaten pro OSRM-Request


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
    """Liefert Fahrzeiten zwischen Punkten, mit In-Memory- und DB-Cache."""

    session: Session | None = None
    use_service: bool | None = None
    _mem: dict[str, tuple[float, float]] = field(default_factory=dict)
    _dirty: dict[str, tuple[float, float, str]] = field(default_factory=dict)
    service_failed: bool = False

    def __post_init__(self) -> None:
        if self.use_service is None:
            self.use_service = bool(settings.osrm_url) and settings.online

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
        if self.use_service and not self.service_failed:
            table = self._fetch_service([a, b])
            if table is not None:
                minutes, km = table[0][1]
                self._store(key, minutes, km, "osrm")
                return minutes, km
        minutes, km = estimate_travel(a, b)
        self._store(key, minutes, km, "estimate")
        return minutes, km

    def warm(self, points: Sequence[Point]) -> None:
        """Alle Paare vorab laden (ein Service-Request statt n^2 Einzelabfragen)."""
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

        if self.use_service and not self.service_failed:
            if self._warm_via_service(points):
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
        if source != "estimate":
            self._dirty[key] = (minutes, km, source)

    def _db_get(self, key: str) -> tuple[float, float] | None:
        if self.session is None or not settings.cache_travel:
            return None
        row = self.session.scalar(select(TravelCache).where(TravelCache.key == key))
        return (row.minutes, row.km) if row else None

    def _warm_via_service(self, points: Sequence[Point]) -> bool:
        n = len(points)
        for start in range(0, n, MAX_TABLE_SIZE):
            chunk_rows = list(range(start, min(start + MAX_TABLE_SIZE, n)))
            for cstart in range(0, n, MAX_TABLE_SIZE):
                chunk_cols = list(range(cstart, min(cstart + MAX_TABLE_SIZE, n)))
                idx = sorted(set(chunk_rows) | set(chunk_cols))
                table = self._fetch_service([points[i] for i in idx])
                if table is None:
                    return False
                pos = {orig: k for k, orig in enumerate(idx)}
                for i in chunk_rows:
                    for j in chunk_cols:
                        if i == j:
                            continue
                        minutes, km = table[pos[i]][pos[j]]
                        self._store(_key(points[i], points[j]), minutes, km, "osrm")
        return True

    def _fetch_service(self, points: Sequence[Point]) -> list[list[tuple[float, float]]] | None:
        try:
            import requests  # optional: nur fuer den Routing-Service noetig
        except ImportError:
            self.service_failed = True
            return None

        coords = ";".join(f"{lon:.6f},{lat:.6f}" for lat, lon in points)
        url = f"{settings.osrm_url}/table/v1/{settings.osrm_profile}/{coords}"
        try:
            resp = requests.get(
                url,
                params={"annotations": "duration,distance"},
                timeout=settings.osrm_timeout,
                headers={"User-Agent": settings.user_agent},
            )
            resp.raise_for_status()
            data = resp.json()
            durations = data["durations"]
            distances = data.get("distances")
        except Exception:
            self.service_failed = True
            return None

        table: list[list[tuple[float, float]]] = []
        for i, row in enumerate(durations):
            out_row: list[tuple[float, float]] = []
            for j, dur in enumerate(row):
                if dur is None:
                    minutes, km = estimate_travel(points[i], points[j])
                else:
                    minutes = dur / 60.0
                    km = (distances[i][j] / 1000.0) if distances else haversine_km(points[i], points[j])
                out_row.append((minutes, km))
            table.append(out_row)
        return table


def total_route_minutes(provider: TravelProvider, route: Iterable[Point]) -> float:
    route = list(route)
    return sum(provider.minutes(route[i], route[i + 1]) for i in range(len(route) - 1))

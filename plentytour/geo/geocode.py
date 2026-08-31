"""Adress-Geocoding ueber einen Nominatim-kompatiblen Dienst (mit Cache).

Benoetigt das optionale Paket ``requests``; fehlt es, bleiben Adressen
ungeokodiert statt dass der Import fehlschlaegt.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..config import settings
from ..models import Customer, GeoCache

GeoResult = tuple[float | None, float | None, str]


@dataclass
class Geocoder:
    session: Session | None = None
    enabled: bool | None = None
    _last_call: float = field(default=0.0, repr=False)

    def __post_init__(self) -> None:
        if self.enabled is None:
            self.enabled = bool(settings.nominatim_url) and settings.online

    def geocode(self, query: str) -> GeoResult:
        query = (query or "").strip()
        if not query:
            return None, None, ""
        cached = self._cache_get(query)
        if cached is not None:
            return cached
        if not self.enabled:
            return None, None, ""
        result = self._request(query)
        self._cache_put(query, result)
        return result

    def geocode_customer(self, customer: Customer, force: bool = False) -> bool:
        """Setzt lat/lon am Kunden. Gibt True zurueck, wenn Koordinaten vorliegen."""
        if customer.has_geo and not force:
            return True
        lat, lon, display = self.geocode(customer.address)
        if lat is None:
            customer.geo_status = "failed"
            return False
        customer.lat, customer.lon = lat, lon
        customer.geo_status = "ok"
        if display and not customer.country:
            customer.country = display.rsplit(",", 1)[-1].strip()
        return True

    # -------------------------------------------------------------- interna
    def _request(self, query: str) -> GeoResult:
        try:
            import requests  # optional: nur fuer das Geocoding noetig
        except ImportError:
            return None, None, ""

        wait = settings.geocode_min_interval - (time.monotonic() - self._last_call)
        if wait > 0:
            time.sleep(wait)
        params = {"q": query, "format": "jsonv2", "limit": 1}
        if settings.nominatim_email:
            params["email"] = settings.nominatim_email
        try:
            resp = requests.get(
                f"{settings.nominatim_url}/search",
                params=params,
                timeout=20,
                headers={"User-Agent": settings.user_agent},
            )
            self._last_call = time.monotonic()
            resp.raise_for_status()
            hits = resp.json()
        except Exception:
            return None, None, ""
        if not hits:
            return None, None, ""
        hit = hits[0]
        return float(hit["lat"]), float(hit["lon"]), hit.get("display_name", "")

    def _cache_get(self, query: str) -> GeoResult | None:
        if self.session is None:
            return None
        row = self.session.scalar(select(GeoCache).where(GeoCache.query == query))
        if row is None:
            return None
        return row.lat, row.lon, row.display_name

    def _cache_put(self, query: str, result: GeoResult) -> None:
        if self.session is None:
            return
        lat, lon, display = result
        self.session.add(GeoCache(query=query, lat=lat, lon=lon, display_name=display))
        self.session.flush()

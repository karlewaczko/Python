"""Anbindung echter Routing-Dienste (Strassennetz statt Luftlinie).

Unterstuetzt werden zwei Varianten:

* **OSRM** - selbst gehostet (Docker) oder ein OSRM-kompatibler Server.
  Keine Anmeldung, keine Limits, empfohlen fuer den Dauerbetrieb.
* **OpenRouteService (ORS)** - gehosteter Dienst mit kostenlosem API-Key.
  Kein eigener Server noetig, dafuer Tageslimits.

Beide liefern Fahrzeitmatrizen (fuer die Planung) und Streckengeometrien
(fuer die Darstellung auf der Karte). Ohne Dienst faellt alles auf das
Luftlinienmodell in ``matrix.py`` zurueck.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Sequence

from ..config import settings

Point = tuple[float, float]  # (lat, lon)
Table = tuple[list[list[float | None]], list[list[float | None]]]  # Sekunden, Meter

PROVIDER_NONE = "none"
PROVIDER_OSRM = "osrm"
PROVIDER_ORS = "ors"
PROVIDERS = (PROVIDER_NONE, PROVIDER_OSRM, PROVIDER_ORS)

ORS_DEFAULT_URL = "https://api.openrouteservice.org"


class RoutingError(RuntimeError):
    pass


def _requests():
    try:
        import requests
    except ImportError as exc:  # pragma: no cover - abhaengig von der Installation
        raise RoutingError(
            "Das Paket 'requests' fehlt - fuer Routing bitte 'pip install requests' ausfuehren"
        ) from exc
    return requests


@dataclass
class OSRMProvider:
    """OSRM-HTTP-API (`/table`, `/route`)."""

    url: str
    profile: str = "driving"
    timeout: float = 20.0
    max_points: int = 90
    name: str = PROVIDER_OSRM

    def _coords(self, points: Sequence[Point]) -> str:
        return ";".join(f"{lon:.6f},{lat:.6f}" for lat, lon in points)

    def table(self, points: Sequence[Point]) -> Table:
        requests = _requests()
        url = f"{self.url.rstrip('/')}/table/v1/{self.profile}/{self._coords(points)}"
        response = requests.get(
            url,
            params={"annotations": "duration,distance"},
            timeout=self.timeout,
            headers={"User-Agent": settings.user_agent},
        )
        response.raise_for_status()
        data = response.json()
        if data.get("code") not in (None, "Ok"):
            raise RoutingError(data.get("message", data.get("code", "OSRM-Fehler")))
        return data["durations"], data.get("distances")

    def geometry(self, points: Sequence[Point]) -> list[Point]:
        requests = _requests()
        url = f"{self.url.rstrip('/')}/route/v1/{self.profile}/{self._coords(points)}"
        response = requests.get(
            url,
            params={"overview": "full", "geometries": "geojson", "steps": "false"},
            timeout=self.timeout,
            headers={"User-Agent": settings.user_agent},
        )
        response.raise_for_status()
        data = response.json()
        if data.get("code") not in (None, "Ok") or not data.get("routes"):
            raise RoutingError(data.get("message", "Keine Route gefunden"))
        line = data["routes"][0]["geometry"]["coordinates"]
        return [(lat, lon) for lon, lat in line]


@dataclass
class ORSProvider:
    """OpenRouteService (`/v2/matrix`, `/v2/directions`)."""

    api_key: str
    url: str = ORS_DEFAULT_URL
    profile: str = "driving-car"
    timeout: float = 30.0
    max_points: int = 50  # freie Stufe: 2500 Matrixfelder pro Anfrage
    name: str = PROVIDER_ORS

    def _headers(self) -> dict:
        return {
            "Authorization": self.api_key,
            "Content-Type": "application/json",
            "User-Agent": settings.user_agent,
        }

    def table(self, points: Sequence[Point]) -> Table:
        requests = _requests()
        response = requests.post(
            f"{self.url.rstrip('/')}/v2/matrix/{self.profile}",
            json={
                "locations": [[lon, lat] for lat, lon in points],
                "metrics": ["duration", "distance"],
                "units": "m",
            },
            headers=self._headers(),
            timeout=self.timeout,
        )
        if response.status_code == 403:
            raise RoutingError("OpenRouteService: API-Key ungueltig oder Kontingent erschoepft")
        response.raise_for_status()
        data = response.json()
        return data["durations"], data.get("distances")

    def geometry(self, points: Sequence[Point]) -> list[Point]:
        requests = _requests()
        response = requests.post(
            f"{self.url.rstrip('/')}/v2/directions/{self.profile}/geojson",
            json={"coordinates": [[lon, lat] for lat, lon in points]},
            headers=self._headers(),
            timeout=self.timeout,
        )
        if response.status_code == 403:
            raise RoutingError("OpenRouteService: API-Key ungueltig oder Kontingent erschoepft")
        response.raise_for_status()
        data = response.json()
        features = data.get("features") or []
        if not features:
            raise RoutingError("Keine Route gefunden")
        line = features[0]["geometry"]["coordinates"]
        return [(lat, lon) for lon, lat in line]


def build_provider(
    kind: str | None = None, url: str = "", api_key: str = ""
) -> OSRMProvider | ORSProvider | None:
    """Provider aus Einstellungen bauen; ``None`` = Luftlinienmodell."""
    kind = (kind or "").strip().lower()
    if not kind or kind == PROVIDER_NONE:
        return None
    if kind == PROVIDER_OSRM:
        target = (url or settings.osrm_url).strip()
        if not target:
            return None
        return OSRMProvider(url=target, profile=settings.osrm_profile, timeout=settings.osrm_timeout)
    if kind == PROVIDER_ORS:
        key = (api_key or settings.routing_api_key).strip()
        if not key:
            return None
        return ORSProvider(api_key=key, url=(url or ORS_DEFAULT_URL).strip() or ORS_DEFAULT_URL)
    raise RoutingError(f"Unbekannter Routing-Dienst: {kind}")


def check_provider(provider) -> dict:
    """Kurzer Verbindungstest (Wien -> Wiener Neustadt)."""
    if provider is None:
        return {"ok": False, "provider": PROVIDER_NONE, "message": "Kein Routing-Dienst konfiguriert"}
    probe = [(48.2082, 16.3738), (47.8150, 16.2500)]
    try:
        durations, distances = provider.table(probe)
        minutes = durations[0][1] / 60.0
        km = (distances[0][1] / 1000.0) if distances else 0.0
    except Exception as exc:
        return {"ok": False, "provider": provider.name, "message": str(exc)[:300]}
    return {
        "ok": True,
        "provider": provider.name,
        "message": f"Testfahrt Wien - Wiener Neustadt: {minutes:.0f} min / {km:.0f} km",
    }

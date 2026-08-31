"""Zentrale Konfiguration (per Umgebungsvariablen ueberschreibbar)."""

from __future__ import annotations

import os
from dataclasses import dataclass


def _env_float(key: str, default: float) -> float:
    try:
        return float(os.environ[key])
    except (KeyError, ValueError):
        return default


def _env_bool(key: str, default: bool) -> bool:
    raw = os.environ.get(key)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on", "ja"}


@dataclass
class Settings:
    # Datenbank
    db_url: str = os.environ.get("PT_DB_URL", "sqlite:///plentytour.db")

    # Routing: "osrm" (selbst gehostet) oder "ors" (OpenRouteService).
    # Leer => Luftlinien-Schaetzung. Die Einstellungen in der Datenbank haben Vorrang.
    routing_provider: str = os.environ.get(
        "PT_ROUTING_PROVIDER", "osrm" if os.environ.get("PT_OSRM_URL") else ""
    )
    routing_api_key: str = os.environ.get("PT_ROUTING_API_KEY", "")
    osrm_url: str = os.environ.get("PT_OSRM_URL", "").rstrip("/")
    osrm_profile: str = os.environ.get("PT_OSRM_PROFILE", "driving")
    osrm_timeout: float = _env_float("PT_OSRM_TIMEOUT", 20.0)

    # Geocoding (Nominatim-kompatibel). Leer => Geocoding deaktiviert.
    nominatim_url: str = os.environ.get(
        "PT_NOMINATIM_URL", "https://nominatim.openstreetmap.org"
    ).rstrip("/")
    nominatim_email: str = os.environ.get("PT_NOMINATIM_EMAIL", "")
    user_agent: str = os.environ.get("PT_USER_AGENT", "PlentyTour/0.1 (route planner)")
    geocode_min_interval: float = _env_float("PT_GEOCODE_MIN_INTERVAL", 1.1)

    # Fallback-Fahrzeitmodell (wenn kein Routing-Service erreichbar ist)
    detour_factor: float = _env_float("PT_DETOUR_FACTOR", 1.32)
    speed_city_kmh: float = _env_float("PT_SPEED_CITY_KMH", 32.0)
    speed_regional_kmh: float = _env_float("PT_SPEED_REGIONAL_KMH", 62.0)
    speed_highway_kmh: float = _env_float("PT_SPEED_HIGHWAY_KMH", 88.0)

    # Betrieb
    online: bool = _env_bool("PT_ONLINE", True)
    cache_travel: bool = _env_bool("PT_CACHE_TRAVEL", True)


settings = Settings()

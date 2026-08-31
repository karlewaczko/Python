"""Echtes Strassen-Routing: Fahrzeitmatrix und Streckenverlauf."""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from plentytour.config import settings
from plentytour.geo.matrix import TravelProvider
from plentytour.geo.providers import ORSProvider, OSRMProvider, build_provider, check_provider

# Antworten eines Mini-OSRM: 2400 s / 60 km je Relation, Route ueber einen Umweg
FAKE_DURATION = 2400.0
FAKE_DISTANCE = 60000.0


class _FakeOSRM(BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802 - von BaseHTTPRequestHandler vorgegeben
        if "/table/" in self.path:
            count = self.path.split("/table/v1/driving/")[1].split("?")[0].count(";") + 1
            body = {
                "code": "Ok",
                "durations": [
                    [0.0 if i == j else FAKE_DURATION for j in range(count)] for i in range(count)
                ],
                "distances": [
                    [0.0 if i == j else FAKE_DISTANCE for j in range(count)] for i in range(count)
                ],
            }
        elif "/route/" in self.path:
            body = {
                "code": "Ok",
                "routes": [
                    {"geometry": {"coordinates": [[16.37, 48.20], [16.30, 48.05], [16.25, 47.81]]}}
                ],
            }
        else:
            self.send_response(404)
            self.end_headers()
            return
        payload = json.dumps(body).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, *args):  # Testausgabe ruhig halten
        pass


@pytest.fixture
def fake_osrm():
    server = ThreadingHTTPServer(("127.0.0.1", 0), _FakeOSRM)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    settings.online = True
    yield f"http://127.0.0.1:{server.server_port}"
    settings.online = False
    server.shutdown()
    server.server_close()


WIEN = (48.2082, 16.3738)
WR_NEUSTADT = (47.8150, 16.2500)


def test_estimate_is_used_without_a_service():
    provider = TravelProvider(session=None)
    assert provider.service is None
    assert provider.mode == "estimate"
    minutes, km = provider.pair(WIEN, WR_NEUSTADT)
    assert minutes > 0 and km > 0
    assert provider.geometry([WIEN, WR_NEUSTADT]) is None  # Luftlinie in der Karte


def test_osrm_values_beat_the_estimate(fake_osrm):
    provider = TravelProvider(session=None, service=OSRMProvider(url=fake_osrm))
    minutes, km = provider.pair(WIEN, WR_NEUSTADT)
    assert minutes == pytest.approx(FAKE_DURATION / 60)
    assert km == pytest.approx(FAKE_DISTANCE / 1000)
    assert provider.mode == "osrm"
    assert provider.routed_pairs > 0 and provider.estimated_pairs == 0


def test_osrm_geometry_follows_the_road(fake_osrm):
    provider = TravelProvider(session=None, service=OSRMProvider(url=fake_osrm))
    line = provider.geometry([WIEN, WR_NEUSTADT])
    assert line and len(line) == 3  # Zwischenpunkt => kein direkter Strich
    assert line[0] == (48.20, 16.37)


def test_service_outage_falls_back_to_estimate():
    provider = TravelProvider(session=None, service=OSRMProvider(url="http://127.0.0.1:1"))
    minutes, _ = provider.pair(WIEN, WR_NEUSTADT)
    assert minutes > 0
    assert provider.service_failed and provider.mode == "estimate_fallback"
    assert provider.last_error


def test_build_provider_variants():
    assert build_provider("", "", "") is None
    assert build_provider("none", "", "") is None
    assert isinstance(build_provider("osrm", "http://localhost:5000", ""), OSRMProvider)
    assert build_provider("osrm", "", "") is None  # ohne URL kein Dienst
    ors = build_provider("ors", "", "key123")
    assert isinstance(ors, ORSProvider) and ors.api_key == "key123"
    assert build_provider("ors", "", "") is None
    with pytest.raises(Exception):
        build_provider("googlemaps", "", "")


def test_check_provider_reports_failure():
    assert check_provider(None)["ok"] is False
    result = check_provider(OSRMProvider(url="http://127.0.0.1:1"))
    assert result["ok"] is False and result["message"]


def test_routing_status_and_test_endpoints(client):
    status = client.get("/api/routing/status").json()
    assert status["configured"] is False
    assert "Schaetzung" in status["label"]

    result = client.post("/api/routing/test").json()
    assert result["ok"] is False

    assert client.post("/api/routing/test?provider=quatsch").status_code == 400


def test_plan_geometry_endpoint_falls_back_to_direct_line(client):
    client.post("/api/demo?count=25")
    plan = client.post("/api/plan", json={"start_date": "2026-09-07", "days": 3}).json()["plan"]
    day = plan["days"][0]
    geo = client.get(f"/api/plan/{plan['id']}/days/{day['id']}/geometry").json()
    assert geo["source"] == "direct"
    assert len(geo["coordinates"]) == len([s for s in day["stops"] if s["lat"] is not None])
    assert client.get(f"/api/plan/{plan['id']}/days/999999/geometry").status_code == 404


def test_plan_uses_configured_service_and_caches_geometry(client, fake_osrm):
    client.post("/api/demo?count=25")
    client.put("/api/settings", json={"routing_provider": "osrm", "routing_url": fake_osrm})
    assert client.get("/api/routing/status").json()["provider"] == "osrm"

    body = client.post("/api/plan", json={"start_date": "2026-09-07", "days": 2}).json()
    assert body["stats"]["routing"] == "osrm"

    day = body["plan"]["days"][0]
    geo = client.get(f"/api/plan/{body['plan']['id']}/days/{day['id']}/geometry").json()
    assert geo["source"] == "route"
    assert geo["coordinates"][0] == [48.2, 16.37]
    # zweiter Aufruf kommt aus dem gespeicherten Tag
    again = client.get(f"/api/plan/{body['plan']['id']}/days/{day['id']}/geometry").json()
    assert again["coordinates"] == geo["coordinates"]

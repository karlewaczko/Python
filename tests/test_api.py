import datetime as dt


def test_health_and_empty_state(client):
    assert client.get("/api/health").json()["status"] == "ok"
    assert client.get("/api/customers").json() == []
    assert client.get("/api/plan").json()["plan"] is None


def test_index_page_is_served(client):
    response = client.get("/")
    assert response.status_code == 200
    assert "PlentyTour" in response.text


def test_customer_crud_and_visit_flow(client):
    created = client.post(
        "/api/customers",
        json={"name": "Test GmbH", "street": "Hauptstr. 1", "zip": "1010", "city": "Wien",
              "lat": 48.2082, "lon": 16.3738, "rating": "A", "visit_interval_days": 30},
    )
    assert created.status_code == 201
    customer_id = created.json()["id"]
    assert created.json()["geo_status"] == "manual"

    updated = client.put(f"/api/customers/{customer_id}", json={"rating": "B", "visit_minutes": 30})
    assert updated.json()["rating"] == "B"
    assert updated.json()["visit_minutes"] == 30

    visit = client.post("/api/visits", json={"customer_id": customer_id, "date": "2026-09-01"})
    assert visit.status_code == 201
    assert client.get(f"/api/customers/{customer_id}").json()["last_visit"] == "2026-09-01"
    assert len(client.get(f"/api/customers/{customer_id}/visits").json()) == 1

    assert client.delete(f"/api/customers/{customer_id}").status_code == 204
    assert client.get(f"/api/customers/{customer_id}").status_code == 404


def test_plan_requires_start_location(client):
    client.post("/api/customers", json={"name": "X", "lat": 48.2, "lon": 16.3})
    response = client.post("/api/plan", json={"days": 3})
    assert response.status_code == 400
    assert "Startort" in response.json()["detail"]


def test_demo_plan_and_exports(client):
    info = client.post("/api/demo?count=60").json()
    assert info["customers_created"] == 60

    start = dt.date(2026, 9, 7).isoformat()  # Montag
    response = client.post("/api/plan", json={"start_date": start, "days": 5})
    assert response.status_code == 200
    body = response.json()
    plan = body["plan"]
    assert plan and plan["days"]
    assert body["stats"]["visits"] > 0
    for day in plan["days"]:
        assert day["stops"][0]["kind"] == "start"
        assert day["stops"][-1]["kind"] == "end"

    assert client.get("/api/plan").json()["plan"]["id"] == plan["id"]

    csv_response = client.get(f"/api/plan/{plan['id']}/export.csv")
    assert csv_response.status_code == 200
    assert "datum;nr;art" in csv_response.text

    ics_response = client.get(f"/api/plan/{plan['id']}/export.ics")
    assert "BEGIN:VCALENDAR" in ics_response.text

    assert client.get("/api/plan/999999").status_code == 404


def test_due_and_near_endpoints(client):
    client.post("/api/demo?count=40")
    due = client.get("/api/customers/due?limit=5").json()
    assert len(due) == 5
    assert due[0]["score"] >= due[-1]["score"]

    near = client.get("/api/customers/near?lat=48.2082&lon=16.3738&radius_km=20").json()
    assert all(row["distance_km"] <= 20 for row in near)


def test_settings_roundtrip(client):
    payload = {
        "name": "Martin",
        "start_lat": 48.2082,
        "start_lon": 16.3738,
        "work_hours": {"0": [["07:00", "16:00"]], "1": [], "2": [], "3": [], "4": [], "5": [], "6": []},
        "max_drive_minutes_per_day": 240,
        "holidays": ["2026-12-24"],
    }
    response = client.put("/api/settings", json=payload)
    assert response.status_code == 200
    stored = client.get("/api/settings").json()
    assert stored["name"] == "Martin"
    assert stored["work_hours"]["0"] == [["07:00", "16:00"]]
    assert stored["max_drive_minutes_per_day"] == 240
    assert stored["holidays"] == ["2026-12-24"]


def test_appointment_anchors_plan(client):
    client.post("/api/demo?count=30")
    appointment = client.post(
        "/api/appointments",
        json={"title": "Jahresgespraech", "date": "2026-09-07", "start_time": "11:00",
              "end_time": "12:30", "address": "Graz", "lat": 47.0707, "lon": 15.4395},
    )
    assert appointment.status_code == 201
    plan = client.post("/api/plan", json={"start_date": "2026-09-07", "days": 1}).json()["plan"]
    monday = plan["days"][0]
    anchors = [s for s in monday["stops"] if s["kind"] == "appointment"]
    assert len(anchors) == 1
    assert anchors[0]["arrival"] == "11:00" and anchors[0]["departure"] == "12:30"

    appointment_id = appointment.json()["id"]
    assert client.delete(f"/api/appointments/{appointment_id}").status_code == 204
    remaining = [a["id"] for a in client.get("/api/appointments").json()]
    assert appointment_id not in remaining
    assert client.delete(f"/api/appointments/{appointment_id}").status_code == 404


def test_unreachable_appointment_is_reported_as_conflict(client):
    client.post("/api/demo?count=20")
    client.post(
        "/api/appointments",
        json={"title": "Zu frueh in Villach", "date": "2026-09-07", "start_time": "08:15",
              "end_time": "09:00", "address": "Villach", "lat": 46.61, "lon": 13.855},
    )
    body = client.post("/api/plan", json={"start_date": "2026-09-07", "days": 1}).json()
    assert body["conflicts"], "unerreichbarer Fixtermin muss gemeldet werden"
    assert body["conflicts"][0]["start_time"] == "08:15"
    assert body["stats"]["conflicts"] == 1


def test_import_endpoint(client):
    content = b"name;plz;ort;lat;lon;einstufung\nImport GmbH;1010;Wien;48.2;16.37;A\n"
    response = client.post(
        "/api/import", files={"file": ("kunden.csv", content, "text/csv")}
    )
    assert response.json()["created"] == 1
    names = [c["name"] for c in client.get("/api/customers").json()]
    assert "Import GmbH" in names

    export = client.get("/api/export/customers.csv")
    assert "Import GmbH" in export.text


def test_territory_optimization_can_be_applied(client):
    client.post("/api/demo?count=60")
    result = client.post("/api/territories/optimize?count=3&apply=true").json()
    assert len(result["territories"]) == 3
    assert sum(t["customers"] for t in result["territories"]) > 0
    territories = {c["territory"] for c in client.get("/api/customers").json()}
    assert "Gebiet 1" in territories


def test_stats_endpoint(client):
    client.post("/api/demo?count=30")
    stats = client.get("/api/stats").json()
    assert stats["customers"]["total"] == 30
    assert isinstance(stats["top_due"], list)

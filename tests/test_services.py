import datetime as dt

from plentytour.geo.matrix import TravelProvider, estimate_travel, haversine_km
from plentytour.models import Plan, PlanDay, PlanStop
from plentytour.services import exporter
from plentytour.services.demo import seed_demo
from plentytour.services.plan_service import report_visit
from plentytour.services.territory import optimize_territories, workload_minutes_per_year
from tests.conftest import make_customer

WIEN = (48.2082, 16.3738)
GRAZ = (47.0707, 15.4395)


def test_haversine_and_estimate_are_plausible():
    air = haversine_km(WIEN, GRAZ)
    assert 140 < air < 150
    minutes, km = estimate_travel(WIEN, GRAZ)
    assert km > air  # Umwegfaktor
    assert 100 < minutes < 190


def test_travel_provider_is_symmetric_and_cached():
    provider = TravelProvider(session=None, use_service=False)
    first = provider.pair(WIEN, GRAZ)
    assert provider.pair(WIEN, GRAZ) == first
    assert provider.pair(GRAZ, WIEN)[1] == first[1]
    assert provider.pair(WIEN, WIEN) == (0.0, 0.0)


def test_matrix_has_zero_diagonal():
    provider = TravelProvider(session=None, use_service=False)
    minutes, km = provider.matrix([WIEN, GRAZ, (47.8, 13.05)])
    assert all(minutes[i][i] == 0 for i in range(3))
    assert all(km[i][i] == 0 for i in range(3))
    assert minutes[0][1] > 0


def test_report_visit_advances_the_cycle(session):
    customer = make_customer(None, 48.2, 16.37, last_visit=dt.date(2026, 1, 1), must_visit=True)
    customer.id = None
    session.add(customer)
    session.flush()
    report_visit(session, customer.id, dt.date(2026, 9, 1), report="Alles gut")
    session.refresh(customer)
    assert customer.last_visit == dt.date(2026, 9, 1)
    assert customer.must_visit is False
    assert customer.due_date(dt.date(2026, 9, 1)) == dt.date(2026, 10, 1)


def test_one_time_customer_is_deactivated_after_visit(session):
    customer = make_customer(None, 48.2, 16.37, one_time=True, last_visit=None)
    customer.id = None
    session.add(customer)
    session.flush()
    report_visit(session, customer.id, dt.date(2026, 9, 1))
    session.refresh(customer)
    assert customer.plannable is False


def test_territories_are_balanced(session):
    customers = []
    for i in range(60):
        lat = 48.2 if i % 2 == 0 else 47.07
        lon = 16.37 if i % 2 == 0 else 15.44
        customers.append(make_customer(i + 1, lat + i * 0.001, lon + i * 0.001))
    result = optimize_territories(customers, 2)
    assert sorted(result.counts) == [30, 30]
    assert len(result.assignment) == 60
    assert workload_minutes_per_year(customers[0]) > 0


def test_exporters_produce_expected_content(session):
    seed_demo(session, customers=5)
    plan = Plan(rep_id=1, start_date=dt.date(2026, 9, 1), end_date=dt.date(2026, 9, 1), stats={})
    day = PlanDay(date=dt.date(2026, 9, 1))
    day.stops = [
        PlanStop(seq=0, kind="start", label="Start", arrival="08:00", departure="08:00"),
        PlanStop(seq=1, kind="visit", label="Kunde; mit Semikolon", address="Wien",
                 arrival="09:00", departure="09:45", drive_minutes=20, drive_km=15.5),
    ]
    plan.days = [day]
    session.add(plan)
    session.flush()

    csv_text = exporter.plan_csv(plan)
    assert "Kunde; mit Semikolon" in csv_text or "Kunde" in csv_text
    assert "2026-09-01" in csv_text

    ics = exporter.plan_ics(plan)
    assert ics.startswith("BEGIN:VCALENDAR")
    assert ics.count("BEGIN:VEVENT") == 1  # Start-/Endpunkt erzeugen keinen Termin
    assert "DTSTART:20260901T090000" in ics
    assert "DTEND:20260901T094500" in ics

    customers_csv = exporter.customers_csv([])
    assert customers_csv.startswith("external_id;name")

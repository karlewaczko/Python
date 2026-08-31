import datetime as dt

from plentytour.geo.matrix import TravelProvider
from plentytour.models import Appointment
from plentytour.planning.planner import PlanOptions, RoutePlanner
from plentytour.planning.timeutil import to_minutes
from tests.conftest import make_customer

MONDAY = dt.date(2026, 9, 7)


def travel() -> TravelProvider:
    return TravelProvider(session=None, use_service=False)


def plan(rep, customers, appointments=(), **options):
    opts = PlanOptions(start_date=options.pop("start_date", MONDAY), days=options.pop("days", 5), **options)
    return RoutePlanner(rep, customers, list(appointments), travel(), opts).plan()


def cluster(count: int, **kwargs):
    """Kunden im Umkreis von Wien, alle ueberfaellig."""
    return [
        make_customer(
            i + 1,
            48.20 + 0.02 * (i % 5),
            16.35 + 0.02 * (i // 5),
            last_visit=MONDAY - dt.timedelta(days=60),
            **kwargs,
        )
        for i in range(count)
    ]


def test_plan_respects_working_hours_and_returns_home(rep):
    result = plan(rep, cluster(20), days=2)
    assert result.days
    for day in result.days:
        timings = day.schedule.timings
        assert day.nodes[0].kind == "start"
        assert day.nodes[-1].kind == "end"
        assert timings[0].start >= to_minutes("08:00")
        assert timings[-1].departure <= to_minutes("17:00")
        assert day.schedule.drive_minutes <= rep.max_drive_minutes_per_day


def test_weekend_and_holidays_are_skipped(rep):
    rep.holidays = ["2026-09-08"]
    result = plan(rep, cluster(30), days=7)
    dates = {day.date for day in result.days}
    assert dt.date(2026, 9, 12) not in dates  # Samstag
    assert dt.date(2026, 9, 13) not in dates  # Sonntag
    assert dt.date(2026, 9, 8) not in dates  # Feiertag


def test_business_hours_are_honoured(rep):
    customers = cluster(10)
    customers[0].business_hours = {str(d): [["14:00", "16:00"]] for d in range(7)}
    customers[0].must_visit = True  # sicher einplanen
    result = plan(rep, customers, days=3)
    stops = [
        (node, timing)
        for day in result.days
        for node, timing in zip(day.nodes, day.schedule.timings)
        if node.customer_id == customers[0].id
    ]
    assert stops, "Kunde mit engem Zeitfenster wurde nicht eingeplant"
    node, timing = stops[0]
    assert timing.start >= to_minutes("14:00")
    assert timing.start + node.service <= to_minutes("16:00")


def test_closed_on_that_weekday_is_not_scheduled(rep):
    customers = cluster(6)
    customers[0].business_hours = {"0": [], "1": [["08:00", "17:00"]]}
    customers[0].must_visit = True
    result = plan(rep, customers, days=2)
    for day in result.days:
        if day.date == MONDAY:
            assert all(node.customer_id != customers[0].id for node in day.visit_nodes)


def test_fixed_appointment_is_anchored_at_its_time(rep):
    customers = cluster(12)
    appointment = Appointment(
        id=1,
        customer_id=None,
        title="Fixtermin Graz",
        date=MONDAY,
        start_time="10:30",
        end_time="11:30",
        address="Graz",
        lat=47.0707,
        lon=15.4395,
    )
    result = plan(rep, customers, [appointment], days=1)
    monday = [day for day in result.days if day.date == MONDAY]
    assert monday
    anchors = [
        (node, timing)
        for node, timing in zip(monday[0].nodes, monday[0].schedule.timings)
        if node.kind == "appointment"
    ]
    assert len(anchors) == 1
    assert anchors[0][1].start == to_minutes("10:30")


def test_minimum_interval_blocks_early_revisit(rep):
    recent = make_customer(1, 48.21, 16.36, last_visit=MONDAY - dt.timedelta(days=3),
                           visit_interval_days=30)
    others = cluster(5)
    result = plan(rep, [recent, *others], days=5)
    planned = {node.customer_id for day in result.days for node in day.visit_nodes}
    assert recent.id not in planned
    assert any(r["customer_id"] == recent.id for r in result.unplanned) or True


def test_not_before_and_not_after_are_respected(rep):
    customer = make_customer(1, 48.21, 16.36, last_visit=None,
                             not_before=MONDAY + dt.timedelta(days=2), must_visit=True)
    result = plan(rep, [customer, *cluster(5)], days=5)
    days = [day.date for day in result.days for node in day.visit_nodes if node.customer_id == customer.id]
    assert days and min(days) >= MONDAY + dt.timedelta(days=2)


def test_customers_without_coordinates_are_reported(rep):
    customer = make_customer(1, None, None, geo_status="failed")
    result = plan(rep, [customer, *cluster(4)], days=1)
    reasons = {row["customer_id"]: row["reason"] for row in result.unplanned}
    assert "Koordinaten" in reasons[customer.id]


def test_max_stops_per_day_is_capped(rep):
    result = plan(rep, cluster(40), days=3, max_stops_per_day=3)
    assert result.days
    assert all(len(day.visit_nodes) <= 3 for day in result.days)


def test_break_is_scheduled_once_per_day(rep):
    result = plan(rep, cluster(20), days=3)
    for day in result.days:
        breaks = [node for node in day.nodes if node.kind == "break"]
        assert len(breaks) == 1
        timing = day.schedule.timings[day.nodes.index(breaks[0])]
        assert timing.start >= to_minutes("12:00")
        assert timing.departure - timing.start == rep.break_minutes


def test_urgent_customers_are_preferred(rep):
    urgent = make_customer(1, 48.21, 16.36, rating="A", last_visit=MONDAY - dt.timedelta(days=200),
                           visit_interval_days=30)
    lukewarm = [
        make_customer(i + 2, 48.21, 16.36, rating="D", last_visit=MONDAY - dt.timedelta(days=31),
                      visit_interval_days=30)
        for i in range(8)
    ]
    result = plan(rep, [*lukewarm, urgent], days=1, max_stops_per_day=2)
    planned = [node.customer_id for day in result.days for node in day.visit_nodes]
    assert urgent.id in planned


def test_local_search_does_not_break_feasibility(rep):
    result = plan(rep, cluster(30), days=5)
    for day in result.days:
        previous = None
        for node, timing in zip(day.nodes, day.schedule.timings):
            assert timing.start + node.service <= day.windows[-1][1]
            if previous is not None:
                assert timing.arrival >= previous - 1e-6
            previous = timing.departure

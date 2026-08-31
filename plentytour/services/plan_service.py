"""Planungslauf ausfuehren und Ergebnis persistieren."""

from __future__ import annotations

import datetime as dt

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..geo.matrix import TravelProvider
from ..models import (
    DEFAULT_WORK_HOURS,
    Appointment,
    Customer,
    Plan,
    PlanDay,
    PlanStop,
    Rep,
    Visit,
)
from ..planning.planner import DayPlan, PlanOptions, PlanResult, RoutePlanner
from ..planning.scoring import ScoreContext, customer_score
from ..planning.timeutil import to_hhmm


def ensure_rep(session: Session, rep_id: int | None = None) -> Rep:
    """Standard-Aussendienstprofil holen bzw. anlegen."""
    rep = None
    if rep_id is not None:
        rep = session.get(Rep, rep_id)
    if rep is None:
        rep = session.scalars(select(Rep).order_by(Rep.id)).first()
    if rep is None:
        rep = Rep(
            name="Aussendienst",
            work_hours=dict(DEFAULT_WORK_HOURS),
            holidays=[],
        )
        session.add(rep)
        session.flush()
    return rep


def generate_plan(
    session: Session,
    options: PlanOptions,
    rep_id: int | None = None,
    keep_history: int = 10,
) -> tuple[Plan | None, PlanResult]:
    rep = ensure_rep(session, rep_id)
    customers = list(session.scalars(select(Customer).where(Customer.active.is_(True))))
    end_date = options.start_date + dt.timedelta(days=options.days - 1)
    appointments = list(
        session.scalars(
            select(Appointment)
            .where(Appointment.date >= options.start_date, Appointment.date <= end_date)
            .order_by(Appointment.date, Appointment.start_time)
        )
    )
    travel = TravelProvider.from_settings(session, rep)
    planner = RoutePlanner(rep, customers, appointments, travel, options)
    result = planner.plan()
    travel.flush()
    result.stats["routing"] = travel.mode
    if travel.last_error:
        result.stats["routing_error"] = travel.last_error
    if not result.days:
        return None, result

    plan = Plan(
        rep_id=rep.id,
        start_date=options.start_date,
        end_date=end_date,
        stats=result.stats,
    )
    session.add(plan)
    session.flush()
    for day in result.days:
        session.add(_day_row(plan, day))
    session.flush()
    _trim_history(session, rep.id, keep_history)
    return plan, result


def _day_row(plan: Plan, day: DayPlan) -> PlanDay:
    row = PlanDay(
        plan_id=plan.id,
        date=day.date,
        drive_minutes=round(day.schedule.drive_minutes),
        drive_km=round(day.schedule.drive_km, 1),
        work_minutes=round(day.schedule.work_minutes),
        visit_count=len(day.visit_nodes),
        score=round(sum(n.score for n in day.visit_nodes), 2),
    )
    for seq, (node, timing) in enumerate(zip(day.nodes, day.schedule.timings)):
        row.stops.append(
            PlanStop(
                seq=seq,
                kind=node.kind,
                customer_id=node.customer_id,
                appointment_id=node.appointment_id,
                label=node.label,
                address=node.address,
                lat=node.point[0] if node.point else None,
                lon=node.point[1] if node.point else None,
                arrival=to_hhmm(timing.start),
                departure=to_hhmm(timing.departure),
                drive_minutes=round(timing.drive_minutes),
                drive_km=round(timing.drive_km, 1),
                score=round(node.score, 2),
                urgency_days=node.urgency_days,
            )
        )
    return row


def _trim_history(session: Session, rep_id: int, keep: int) -> None:
    plans = list(
        session.scalars(
            select(Plan).where(Plan.rep_id == rep_id).order_by(Plan.created_at.desc())
        )
    )
    for old in plans[keep:]:
        session.delete(old)


def day_geometry(session: Session, day: PlanDay) -> dict:
    """Strassenverlauf eines Tages - gecacht, sonst beim Routing-Dienst holen."""
    if day.geometry:
        return {"coordinates": day.geometry, "source": "route"}
    points = [(stop.lat, stop.lon) for stop in day.stops if stop.lat is not None]
    if len(points) < 2:
        return {"coordinates": [], "source": "none"}
    rep = ensure_rep(session, day.plan.rep_id)
    travel = TravelProvider.from_settings(session, rep)
    line = travel.geometry(points)
    if not line:
        # Ohne Routing-Dienst bleibt nur die direkte Verbindung der Stopps
        return {
            "coordinates": [[lat, lon] for lat, lon in points],
            "source": "direct",
            "message": travel.last_error or "Kein Routing-Dienst konfiguriert",
        }
    day.geometry = [[round(lat, 5), round(lon, 5)] for lat, lon in line]
    session.flush()
    return {"coordinates": day.geometry, "source": "route"}


def routing_status(session: Session, rep=None) -> dict:
    """Womit gerechnet wird: echter Dienst oder Luftlinien-Schaetzung."""
    rep = rep or ensure_rep(session)
    travel = TravelProvider.from_settings(session, rep)
    configured = travel.service is not None
    return {
        "configured": configured,
        "provider": getattr(travel.service, "name", "none") if configured else "none",
        "url": getattr(travel.service, "url", "") if configured else "",
        "mode": travel.mode,
        "label": "Strassennetz" if configured else "Schaetzung (Luftlinie x Umwegfaktor)",
    }


def latest_plan(session: Session, rep_id: int | None = None) -> Plan | None:
    stmt = select(Plan).order_by(Plan.created_at.desc())
    if rep_id is not None:
        stmt = stmt.where(Plan.rep_id == rep_id)
    return session.scalars(stmt).first()


def plan_to_dict(session: Session, plan: Plan) -> dict:
    return {
        "id": plan.id,
        "created_at": plan.created_at.isoformat(),
        "start_date": plan.start_date.isoformat(),
        "end_date": plan.end_date.isoformat(),
        "stats": plan.stats or {},
        "days": [
            {
                "id": day.id,
                "date": day.date.isoformat(),
                "weekday": day.date.strftime("%a"),
                "drive_minutes": day.drive_minutes,
                "drive_km": day.drive_km,
                "work_minutes": day.work_minutes,
                "visit_count": day.visit_count,
                "score": day.score,
                "stops": [
                    {
                        "id": stop.id,
                        "seq": stop.seq,
                        "kind": stop.kind,
                        "customer_id": stop.customer_id,
                        "label": stop.label,
                        "address": stop.address,
                        "lat": stop.lat,
                        "lon": stop.lon,
                        "arrival": stop.arrival,
                        "departure": stop.departure,
                        "drive_minutes": stop.drive_minutes,
                        "drive_km": stop.drive_km,
                        "score": stop.score,
                        "urgency_days": stop.urgency_days,
                    }
                    for stop in day.stops
                ],
            }
            for day in plan.days
        ],
    }


def report_visit(
    session: Session,
    customer_id: int,
    date: dt.date,
    duration_minutes: int = 0,
    status: str = "done",
    result: str = "",
    report: str = "",
    start_time: str = "",
) -> Visit:
    """Besuch dokumentieren und den Besuchsrhythmus fortschreiben."""
    customer = session.get(Customer, customer_id)
    if customer is None:
        raise ValueError(f"Kunde {customer_id} nicht gefunden")
    visit = Visit(
        customer_id=customer_id,
        date=date,
        start_time=start_time,
        duration_minutes=duration_minutes or customer.visit_minutes,
        status=status,
        result=result,
        report=report,
    )
    session.add(visit)
    if status == "done":
        if customer.last_visit is None or date > customer.last_visit:
            customer.last_visit = date
        customer.must_visit = False
        if customer.one_time:
            customer.plannable = False
    session.flush()
    return visit


def due_overview(session: Session, today: dt.date | None = None) -> dict:
    """Kennzahlen fuer das Dashboard: faellig, ueberfaellig, Abdeckung."""
    today = today or dt.date.today()
    customers = list(session.scalars(select(Customer).where(Customer.active.is_(True))))
    ctx = ScoreContext.from_rep(ensure_rep(session), today, customers)
    rows = []
    for c in customers:
        score, overdue = customer_score(c, today, ctx)
        rows.append({"customer": c, "score": score, "overdue": overdue})
    rows.sort(key=lambda r: r["score"], reverse=True)
    return {
        "total": len(customers),
        "due": sum(1 for r in rows if r["overdue"] >= 0),
        "overdue_30": sum(1 for r in rows if r["overdue"] >= 30),
        "never_visited": sum(1 for c in customers if c.last_visit is None),
        "missing_geo": sum(1 for c in customers if not c.has_geo),
        "top": [
            {
                "id": r["customer"].id,
                "name": r["customer"].name,
                "rating": r["customer"].rating,
                "city": r["customer"].city,
                "overdue_days": r["overdue"],
                "score": round(r["score"], 2),
                "due_date": r["customer"].due_date(today).isoformat(),
            }
            for r in rows[:25]
        ],
    }

"""REST-API des Routenplaners."""

from __future__ import annotations

import datetime as dt

from fastapi import APIRouter, Depends, File, HTTPException, Query, UploadFile
from fastapi.responses import PlainTextResponse, Response
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from ..db import db_dependency
from ..geo.geocode import Geocoder
from ..geo.matrix import haversine_km
from ..geo.providers import PROVIDERS, build_provider, check_provider
from ..models import Appointment, Customer, Plan, PlanDay, Visit
from ..planning.planner import PlanOptions
from ..planning.scoring import ScoreContext, customer_score
from ..services import exporter, importer, plan_service
from ..services.demo import seed_demo
from ..services.territory import optimize_territories
from .schemas import (
    AppointmentIn,
    AppointmentOut,
    CustomerIn,
    CustomerOut,
    CustomerPatch,
    PlanRequest,
    RepIn,
    RepOut,
    VisitIn,
    VisitOut,
)

router = APIRouter(prefix="/api")


# ------------------------------------------------------------------ Stammdaten
@router.get("/health")
def health() -> dict:
    return {"status": "ok", "date": dt.date.today().isoformat()}


@router.get("/settings", response_model=RepOut)
def get_settings(session: Session = Depends(db_dependency)):
    rep = plan_service.ensure_rep(session)
    session.commit()
    return rep


@router.put("/settings", response_model=RepOut)
def update_settings(payload: RepIn, session: Session = Depends(db_dependency)):
    rep = plan_service.ensure_rep(session)
    for key, value in payload.model_dump(exclude_unset=True).items():
        if value is not None:
            setattr(rep, key, value)
    if payload.start_address and (payload.start_lat is None or payload.start_lon is None):
        lat, lon, _ = Geocoder(session=session).geocode(payload.start_address)
        if lat is not None:
            rep.start_lat, rep.start_lon = lat, lon
            if not rep.end_address:
                rep.end_lat, rep.end_lon = lat, lon
    session.commit()
    return rep


# --------------------------------------------------------------------- Kunden
@router.get("/customers", response_model=list[CustomerOut])
def list_customers(
    session: Session = Depends(db_dependency),
    q: str | None = None,
    rating: str | None = None,
    territory: str | None = None,
    active: bool | None = None,
    missing_geo: bool = False,
    limit: int = Query(500, le=5000),
    offset: int = 0,
):
    stmt = select(Customer)
    if q:
        pattern = f"%{q.lower()}%"
        stmt = stmt.where(
            or_(
                func.lower(Customer.name).like(pattern),
                func.lower(Customer.city).like(pattern),
                func.lower(Customer.zip).like(pattern),
                func.lower(Customer.external_id).like(pattern),
            )
        )
    if rating:
        stmt = stmt.where(Customer.rating == rating.upper())
    if territory:
        stmt = stmt.where(Customer.territory == territory)
    if active is not None:
        stmt = stmt.where(Customer.active.is_(active))
    if missing_geo:
        stmt = stmt.where(Customer.lat.is_(None))
    stmt = stmt.order_by(Customer.name).limit(limit).offset(offset)
    return list(session.scalars(stmt))


@router.post("/customers", response_model=CustomerOut, status_code=201)
def create_customer(payload: CustomerIn, session: Session = Depends(db_dependency)):
    customer = Customer(**payload.model_dump())
    if customer.lat is not None:
        customer.geo_status = "manual"
    session.add(customer)
    session.commit()
    return customer


@router.get("/customers/due")
def customers_due(session: Session = Depends(db_dependency), limit: int = 50):
    """Faellige Kunden nach Dringlichkeit (Basis fuer 'wer ist dran?')."""
    today = dt.date.today()
    customers = list(session.scalars(select(Customer).where(Customer.active.is_(True))))
    ctx = ScoreContext.from_rep(plan_service.ensure_rep(session), today, customers)
    rows = []
    for customer in customers:
        score, overdue = customer_score(customer, today, ctx)
        rows.append(
            {
                "id": customer.id,
                "name": customer.name,
                "city": customer.city,
                "rating": customer.rating,
                "last_visit": customer.last_visit.isoformat() if customer.last_visit else None,
                "due_date": customer.due_date(today).isoformat(),
                "overdue_days": overdue,
                "score": round(score, 2),
            }
        )
    rows.sort(key=lambda r: r["score"], reverse=True)
    session.commit()
    return rows[:limit]


@router.get("/customers/near")
def customers_near(
    lat: float,
    lon: float,
    radius_km: float = 25.0,
    limit: int = 30,
    session: Session = Depends(db_dependency),
):
    """Kunden in der Naehe - fuer spontane Luecken im Tagesablauf."""
    today = dt.date.today()
    customers = [
        c for c in session.scalars(select(Customer).where(Customer.active.is_(True))) if c.has_geo
    ]
    ctx = ScoreContext.from_rep(plan_service.ensure_rep(session), today, customers)
    rows = []
    for customer in customers:
        distance = haversine_km((lat, lon), (customer.lat, customer.lon))  # type: ignore[arg-type]
        if distance > radius_km:
            continue
        score, overdue = customer_score(customer, today, ctx)
        rows.append(
            {
                "id": customer.id,
                "name": customer.name,
                "address": customer.address,
                "lat": customer.lat,
                "lon": customer.lon,
                "distance_km": round(distance, 1),
                "rating": customer.rating,
                "overdue_days": overdue,
                "score": round(score, 2),
            }
        )
    rows.sort(key=lambda r: (-r["score"], r["distance_km"]))
    session.commit()
    return rows[:limit]


@router.get("/customers/{customer_id}", response_model=CustomerOut)
def get_customer(customer_id: int, session: Session = Depends(db_dependency)):
    customer = session.get(Customer, customer_id)
    if customer is None:
        raise HTTPException(404, "Kunde nicht gefunden")
    return customer


@router.put("/customers/{customer_id}", response_model=CustomerOut)
def update_customer(
    customer_id: int, payload: CustomerPatch, session: Session = Depends(db_dependency)
):
    customer = session.get(Customer, customer_id)
    if customer is None:
        raise HTTPException(404, "Kunde nicht gefunden")
    data = payload.model_dump(exclude_unset=True)
    for key, value in data.items():
        setattr(customer, key, value)
    if "lat" in data or "lon" in data:
        customer.geo_status = "manual" if customer.has_geo else "pending"
    elif any(k in data for k in ("street", "zip", "city", "country")):
        customer.geo_status = "pending"
        customer.lat = customer.lon = None
    session.commit()
    return customer


@router.delete("/customers/{customer_id}", status_code=204)
def delete_customer(customer_id: int, session: Session = Depends(db_dependency)):
    customer = session.get(Customer, customer_id)
    if customer is None:
        raise HTTPException(404, "Kunde nicht gefunden")
    session.delete(customer)
    session.commit()
    return Response(status_code=204)


@router.get("/customers/{customer_id}/visits", response_model=list[VisitOut])
def customer_visits(customer_id: int, session: Session = Depends(db_dependency)):
    return list(
        session.scalars(
            select(Visit).where(Visit.customer_id == customer_id).order_by(Visit.date.desc())
        )
    )


@router.post("/customers/geocode")
def geocode_customers(
    limit: int = 50, force: bool = False, session: Session = Depends(db_dependency)
):
    """Offene Adressen geokodieren (rate-limitiert, daher in Portionen)."""
    stmt = select(Customer).where(Customer.active.is_(True))
    if not force:
        stmt = stmt.where(Customer.lat.is_(None), Customer.geo_status != "failed")
    customers = list(session.scalars(stmt.limit(limit)))
    geocoder = Geocoder(session=session)
    ok = sum(1 for c in customers if geocoder.geocode_customer(c, force=force))
    session.commit()
    return {"processed": len(customers), "geocoded": ok, "enabled": geocoder.enabled}


# ------------------------------------------------------------------- Termine
@router.get("/appointments", response_model=list[AppointmentOut])
def list_appointments(
    session: Session = Depends(db_dependency),
    date_from: dt.date | None = None,
    date_to: dt.date | None = None,
):
    stmt = select(Appointment)
    if date_from:
        stmt = stmt.where(Appointment.date >= date_from)
    if date_to:
        stmt = stmt.where(Appointment.date <= date_to)
    return list(session.scalars(stmt.order_by(Appointment.date, Appointment.start_time)))


@router.post("/appointments", response_model=AppointmentOut, status_code=201)
def create_appointment(payload: AppointmentIn, session: Session = Depends(db_dependency)):
    appointment = Appointment(**payload.model_dump())
    if appointment.lat is None and appointment.customer_id:
        customer = session.get(Customer, appointment.customer_id)
        if customer and customer.has_geo:
            appointment.lat, appointment.lon = customer.lat, customer.lon
            appointment.address = appointment.address or customer.address
    if appointment.lat is None and appointment.address:
        lat, lon, _ = Geocoder(session=session).geocode(appointment.address)
        appointment.lat, appointment.lon = lat, lon
    session.add(appointment)
    session.commit()
    return appointment


@router.delete("/appointments/{appointment_id}", status_code=204)
def delete_appointment(appointment_id: int, session: Session = Depends(db_dependency)):
    appointment = session.get(Appointment, appointment_id)
    if appointment is None:
        raise HTTPException(404, "Termin nicht gefunden")
    session.delete(appointment)
    session.commit()
    return Response(status_code=204)


# ------------------------------------------------------------------- Planung
@router.post("/plan")
def create_plan(payload: PlanRequest, session: Session = Depends(db_dependency)):
    rep = plan_service.ensure_rep(session)
    if rep.start_lat is None:
        raise HTTPException(400, "Bitte zuerst den Startort in den Einstellungen hinterlegen")
    options = PlanOptions(
        start_date=payload.start_date or dt.date.today(),
        days=max(1, min(60, payload.days)),
        max_stops_per_day=max(1, payload.max_stops_per_day),
        territory=payload.territory or None,
        include_appointments=payload.include_appointments,
        max_detour_km=payload.max_detour_km,
    )
    plan, result = plan_service.generate_plan(session, options, rep_id=rep.id)
    if plan is None:
        session.commit()
        return {
            "plan": None,
            "stats": result.stats,
            "unplanned": result.unplanned,
            "conflicts": result.conflicts,
        }
    data = plan_service.plan_to_dict(session, plan)
    session.commit()
    return {
        "plan": data,
        "stats": result.stats,
        "unplanned": result.unplanned[:100],
        "conflicts": result.conflicts,
    }


@router.get("/plan")
def current_plan(session: Session = Depends(db_dependency)):
    plan = plan_service.latest_plan(session)
    if plan is None:
        return {"plan": None}
    return {"plan": plan_service.plan_to_dict(session, plan)}


@router.get("/plan/{plan_id}")
def get_plan(plan_id: int, session: Session = Depends(db_dependency)):
    plan = session.get(Plan, plan_id)
    if plan is None:
        raise HTTPException(404, "Plan nicht gefunden")
    return {"plan": plan_service.plan_to_dict(session, plan)}


@router.get("/plan/{plan_id}/days/{day_id}/geometry")
def plan_day_geometry(plan_id: int, day_id: int, session: Session = Depends(db_dependency)):
    """Strassenverlauf eines Tages fuer die Karte (Fallback: direkte Verbindung)."""
    day = session.get(PlanDay, day_id)
    if day is None or day.plan_id != plan_id:
        raise HTTPException(404, "Tag nicht gefunden")
    data = plan_service.day_geometry(session, day)
    session.commit()
    return data


@router.get("/routing/status")
def routing_status(session: Session = Depends(db_dependency)):
    data = plan_service.routing_status(session)
    session.commit()
    return data


@router.post("/routing/test")
def routing_test(
    provider: str = Query("", description="osrm, ors oder leer fuer die gespeicherte Einstellung"),
    url: str = "",
    api_key: str = "",
    session: Session = Depends(db_dependency),
):
    """Verbindungstest gegen den Routing-Dienst, ohne etwas zu speichern."""
    rep = plan_service.ensure_rep(session)
    kind = provider or rep.routing_provider
    if kind and kind not in PROVIDERS:
        raise HTTPException(400, f"Unbekannter Dienst: {kind}")
    try:
        service = build_provider(kind, url or rep.routing_url, api_key or rep.routing_api_key)
    except Exception as exc:
        raise HTTPException(400, str(exc)) from exc
    session.commit()
    return check_provider(service)


@router.get("/plan/{plan_id}/export.csv", response_class=PlainTextResponse)
def export_plan_csv(plan_id: int, session: Session = Depends(db_dependency)):
    plan = session.get(Plan, plan_id)
    if plan is None:
        raise HTTPException(404, "Plan nicht gefunden")
    return PlainTextResponse(
        exporter.plan_csv(plan),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="tourenplan-{plan_id}.csv"'},
    )


@router.get("/plan/{plan_id}/export.ics", response_class=PlainTextResponse)
def export_plan_ics(plan_id: int, session: Session = Depends(db_dependency)):
    plan = session.get(Plan, plan_id)
    if plan is None:
        raise HTTPException(404, "Plan nicht gefunden")
    return PlainTextResponse(
        exporter.plan_ics(plan),
        media_type="text/calendar; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="tourenplan-{plan_id}.ics"'},
    )


# -------------------------------------------------------------------- Besuche
@router.post("/visits", response_model=VisitOut, status_code=201)
def create_visit(payload: VisitIn, session: Session = Depends(db_dependency)):
    try:
        visit = plan_service.report_visit(
            session,
            customer_id=payload.customer_id,
            date=payload.date or dt.date.today(),
            duration_minutes=payload.duration_minutes,
            status=payload.status,
            result=payload.result,
            report=payload.report,
            start_time=payload.start_time,
        )
    except ValueError as exc:
        raise HTTPException(404, str(exc)) from exc
    session.commit()
    return visit


# ------------------------------------------------------------- Import/Export
@router.post("/import")
async def import_file(
    file: UploadFile = File(...),
    geocode: bool = False,
    session: Session = Depends(db_dependency),
):
    content = await file.read()
    name = (file.filename or "").lower()
    if name.endswith((".xlsx", ".xlsm")):
        report = importer.import_xlsx(session, content)
    else:
        report = importer.import_csv(session, content)
    result = report.as_dict()
    if geocode:
        geocoder = Geocoder(session=session)
        pending = list(session.scalars(select(Customer).where(Customer.lat.is_(None)).limit(100)))
        result["geocoded"] = sum(1 for c in pending if geocoder.geocode_customer(c))
    session.commit()
    return result


@router.get("/export/customers.csv", response_class=PlainTextResponse)
def export_customers(session: Session = Depends(db_dependency)):
    customers = list(session.scalars(select(Customer).order_by(Customer.name)))
    return PlainTextResponse(
        exporter.customers_csv(customers),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="kunden.csv"'},
    )


# ------------------------------------------------------------------- Analysen
@router.get("/stats")
def stats(session: Session = Depends(db_dependency)):
    overview = plan_service.due_overview(session)
    plan = plan_service.latest_plan(session)
    session.commit()
    return {
        "customers": {
            "total": overview["total"],
            "due": overview["due"],
            "overdue_30": overview["overdue_30"],
            "never_visited": overview["never_visited"],
            "missing_geo": overview["missing_geo"],
        },
        "top_due": overview["top"],
        "last_plan": (plan.stats or {}) if plan else {},
    }


@router.post("/territories/optimize")
def territories(
    count: int = Query(3, ge=1, le=20),
    apply: bool = False,
    prefix: str = "Gebiet",
    session: Session = Depends(db_dependency),
):
    customers = list(session.scalars(select(Customer).where(Customer.active.is_(True))))
    result = optimize_territories(customers, count)
    names = [f"{prefix} {i + 1}" for i in range(len(result.centers))]
    if apply:
        by_id = {c.id: c for c in customers}
        for customer_id, index in result.assignment.items():
            by_id[customer_id].territory = names[index]
    session.commit()
    return result.as_dict(names)


@router.post("/demo")
def demo(count: int = 90, session: Session = Depends(db_dependency)):
    info = seed_demo(session, customers=count)
    session.commit()
    return info

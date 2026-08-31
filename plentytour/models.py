"""Datenmodell: Kunden, Besuche, Termine, Tourenplaene, Caches."""

from __future__ import annotations

import datetime as dt
from typing import Any

from sqlalchemy import (
    Boolean,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    JSON,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


class Base(DeclarativeBase):
    pass


DEFAULT_WORK_HOURS: dict[str, list[list[str]]] = {
    "0": [["08:00", "17:00"]],
    "1": [["08:00", "17:00"]],
    "2": [["08:00", "17:00"]],
    "3": [["08:00", "17:00"]],
    "4": [["08:00", "15:00"]],
    "5": [],
    "6": [],
}

RATING_WEIGHTS: dict[str, float] = {"A": 3.0, "B": 2.0, "C": 1.0, "D": 0.5}


class Rep(Base):
    """Aussendienstmitarbeiter inklusive Arbeitszeit- und Planungsparameter."""

    __tablename__ = "reps"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(120), default="Aussendienst")
    email: Mapped[str] = mapped_column(String(200), default="")

    # Start-/Endpunkt der Tagesroute (i.d.R. Wohnort oder Buero)
    start_address: Mapped[str] = mapped_column(String(300), default="")
    start_lat: Mapped[float | None] = mapped_column(Float, nullable=True)
    start_lon: Mapped[float | None] = mapped_column(Float, nullable=True)
    end_address: Mapped[str] = mapped_column(String(300), default="")
    end_lat: Mapped[float | None] = mapped_column(Float, nullable=True)
    end_lon: Mapped[float | None] = mapped_column(Float, nullable=True)

    work_hours: Mapped[dict[str, Any]] = mapped_column(JSON, default=lambda: dict(DEFAULT_WORK_HOURS))
    break_start: Mapped[str] = mapped_column(String(5), default="12:00")
    break_minutes: Mapped[int] = mapped_column(Integer, default=30)

    max_drive_minutes_per_day: Mapped[int] = mapped_column(Integer, default=300)
    max_work_minutes_per_day: Mapped[int] = mapped_column(Integer, default=600)
    default_visit_minutes: Mapped[int] = mapped_column(Integer, default=45)
    planning_horizon_days: Mapped[int] = mapped_column(Integer, default=10)

    # Steuerung der Zielfunktion
    # Routing-Dienst: "" = Schaetzung, "osrm" oder "ors"
    routing_provider: Mapped[str] = mapped_column(String(20), default="")
    routing_url: Mapped[str] = mapped_column(String(300), default="")
    routing_api_key: Mapped[str] = mapped_column(String(200), default="")

    urgency_weight: Mapped[float] = mapped_column(Float, default=1.0)
    potential_weight: Mapped[float] = mapped_column(Float, default=1.0)
    earliness_penalty: Mapped[float] = mapped_column(Float, default=0.6)
    holidays: Mapped[list[str]] = mapped_column(JSON, default=list)

    customers: Mapped[list["Customer"]] = relationship(back_populates="rep")


class Customer(Base):
    """Kunde/Interessent mit Besuchsrhythmus und Oeffnungszeiten."""

    __tablename__ = "customers"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    external_id: Mapped[str] = mapped_column(String(64), default="", index=True)
    name: Mapped[str] = mapped_column(String(200), index=True)
    contact: Mapped[str] = mapped_column(String(200), default="")
    phone: Mapped[str] = mapped_column(String(60), default="")
    email: Mapped[str] = mapped_column(String(200), default="")

    street: Mapped[str] = mapped_column(String(200), default="")
    zip: Mapped[str] = mapped_column(String(20), default="")
    city: Mapped[str] = mapped_column(String(120), default="")
    country: Mapped[str] = mapped_column(String(80), default="")
    lat: Mapped[float | None] = mapped_column(Float, nullable=True)
    lon: Mapped[float | None] = mapped_column(Float, nullable=True)
    geo_status: Mapped[str] = mapped_column(String(20), default="pending")  # pending|ok|failed|manual

    rating: Mapped[str] = mapped_column(String(2), default="B")  # A/B/C/D
    potential: Mapped[float] = mapped_column(Float, default=0.0)  # z.B. Jahresumsatz
    priority_bonus: Mapped[float] = mapped_column(Float, default=0.0)

    visit_interval_days: Mapped[int] = mapped_column(Integer, default=42)
    min_interval_days: Mapped[int] = mapped_column(Integer, default=0)  # 0 => 60 % des Intervalls
    visit_minutes: Mapped[int] = mapped_column(Integer, default=45)
    business_hours: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)

    last_visit: Mapped[dt.date | None] = mapped_column(Date, nullable=True)
    not_before: Mapped[dt.date | None] = mapped_column(Date, nullable=True)
    not_after: Mapped[dt.date | None] = mapped_column(Date, nullable=True)

    active: Mapped[bool] = mapped_column(Boolean, default=True)
    plannable: Mapped[bool] = mapped_column(Boolean, default=True)
    must_visit: Mapped[bool] = mapped_column(Boolean, default=False)  # Einmalbesuch/Pflichtbesuch
    one_time: Mapped[bool] = mapped_column(Boolean, default=False)

    territory: Mapped[str] = mapped_column(String(80), default="", index=True)
    tags: Mapped[str] = mapped_column(String(300), default="")
    notes: Mapped[str] = mapped_column(Text, default="")

    rep_id: Mapped[int | None] = mapped_column(ForeignKey("reps.id"), nullable=True, index=True)
    rep: Mapped[Rep | None] = relationship(back_populates="customers")
    visits: Mapped[list["Visit"]] = relationship(
        back_populates="customer", cascade="all, delete-orphan"
    )

    __table_args__ = (UniqueConstraint("external_id", name="uq_customer_external_id"),)

    @property
    def address(self) -> str:
        parts = [self.street, f"{self.zip} {self.city}".strip(), self.country]
        return ", ".join(p for p in parts if p and p.strip())

    @property
    def has_geo(self) -> bool:
        return self.lat is not None and self.lon is not None

    def effective_min_interval(self) -> int:
        if self.min_interval_days > 0:
            return self.min_interval_days
        return max(1, int(round(self.visit_interval_days * 0.6)))

    def due_date(self, today: dt.date) -> dt.date:
        """Datum, an dem der naechste Besuch faellig ist."""
        if self.last_visit is None:
            return self.not_before or today
        return self.last_visit + dt.timedelta(days=self.visit_interval_days)

    def earliest_date(self, today: dt.date) -> dt.date:
        """Fruehestes zulaessiges Besuchsdatum (Mindestabstand + Sperrdatum)."""
        candidates = [today]
        if self.last_visit is not None:
            candidates.append(self.last_visit + dt.timedelta(days=self.effective_min_interval()))
        if self.not_before is not None:
            candidates.append(self.not_before)
        return max(candidates)


class Visit(Base):
    """Durchgefuehrter (oder abgesagter) Besuch - Historie und Besuchsbericht."""

    __tablename__ = "visits"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    customer_id: Mapped[int] = mapped_column(
        ForeignKey("customers.id", ondelete="CASCADE"), index=True
    )
    date: Mapped[dt.date] = mapped_column(Date, index=True)
    start_time: Mapped[str] = mapped_column(String(5), default="")
    duration_minutes: Mapped[int] = mapped_column(Integer, default=0)
    status: Mapped[str] = mapped_column(String(20), default="done")  # done|cancelled|no_show
    result: Mapped[str] = mapped_column(String(40), default="")
    report: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[dt.datetime] = mapped_column(DateTime, default=dt.datetime.utcnow)

    customer: Mapped[Customer] = relationship(back_populates="visits")


class Appointment(Base):
    """Fixtermin - wird als Anker in die Tagesroute eingeplant."""

    __tablename__ = "appointments"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    customer_id: Mapped[int | None] = mapped_column(
        ForeignKey("customers.id", ondelete="SET NULL"), nullable=True, index=True
    )
    title: Mapped[str] = mapped_column(String(200), default="")
    date: Mapped[dt.date] = mapped_column(Date, index=True)
    start_time: Mapped[str] = mapped_column(String(5), default="09:00")
    end_time: Mapped[str] = mapped_column(String(5), default="10:00")
    address: Mapped[str] = mapped_column(String(300), default="")
    lat: Mapped[float | None] = mapped_column(Float, nullable=True)
    lon: Mapped[float | None] = mapped_column(Float, nullable=True)
    notes: Mapped[str] = mapped_column(Text, default="")

    customer: Mapped[Customer | None] = relationship()


class Plan(Base):
    """Ergebnis eines Planungslaufs."""

    __tablename__ = "plans"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    rep_id: Mapped[int] = mapped_column(ForeignKey("reps.id"), index=True)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime, default=dt.datetime.utcnow)
    start_date: Mapped[dt.date] = mapped_column(Date)
    end_date: Mapped[dt.date] = mapped_column(Date)
    stats: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)

    days: Mapped[list["PlanDay"]] = relationship(
        back_populates="plan", cascade="all, delete-orphan", order_by="PlanDay.date"
    )


class PlanDay(Base):
    __tablename__ = "plan_days"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    plan_id: Mapped[int] = mapped_column(ForeignKey("plans.id", ondelete="CASCADE"), index=True)
    date: Mapped[dt.date] = mapped_column(Date, index=True)
    drive_minutes: Mapped[int] = mapped_column(Integer, default=0)
    drive_km: Mapped[float] = mapped_column(Float, default=0.0)
    work_minutes: Mapped[int] = mapped_column(Integer, default=0)
    visit_count: Mapped[int] = mapped_column(Integer, default=0)
    score: Mapped[float] = mapped_column(Float, default=0.0)
    # Streckenverlauf [[lat, lon], ...] vom Routing-Dienst, leer = Luftlinie
    geometry: Mapped[list] = mapped_column(JSON, default=list)

    plan: Mapped[Plan] = relationship(back_populates="days")
    stops: Mapped[list["PlanStop"]] = relationship(
        back_populates="day", cascade="all, delete-orphan", order_by="PlanStop.seq"
    )


class PlanStop(Base):
    __tablename__ = "plan_stops"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    day_id: Mapped[int] = mapped_column(ForeignKey("plan_days.id", ondelete="CASCADE"), index=True)
    seq: Mapped[int] = mapped_column(Integer, default=0)
    kind: Mapped[str] = mapped_column(String(20), default="visit")  # start|visit|appointment|break|end
    customer_id: Mapped[int | None] = mapped_column(
        ForeignKey("customers.id", ondelete="CASCADE"), nullable=True
    )
    appointment_id: Mapped[int | None] = mapped_column(
        ForeignKey("appointments.id", ondelete="SET NULL"), nullable=True
    )
    label: Mapped[str] = mapped_column(String(200), default="")
    address: Mapped[str] = mapped_column(String(300), default="")
    lat: Mapped[float | None] = mapped_column(Float, nullable=True)
    lon: Mapped[float | None] = mapped_column(Float, nullable=True)
    arrival: Mapped[str] = mapped_column(String(5), default="")
    departure: Mapped[str] = mapped_column(String(5), default="")
    drive_minutes: Mapped[int] = mapped_column(Integer, default=0)
    drive_km: Mapped[float] = mapped_column(Float, default=0.0)
    score: Mapped[float] = mapped_column(Float, default=0.0)
    urgency_days: Mapped[int] = mapped_column(Integer, default=0)

    day: Mapped[PlanDay] = relationship(back_populates="stops")
    customer: Mapped[Customer | None] = relationship()


class TravelCache(Base):
    """Gecachte Fahrzeiten/-strecken zwischen zwei (gerundeten) Koordinaten."""

    __tablename__ = "travel_cache"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    key: Mapped[str] = mapped_column(String(80), unique=True, index=True)
    minutes: Mapped[float] = mapped_column(Float)
    km: Mapped[float] = mapped_column(Float)
    source: Mapped[str] = mapped_column(String(20), default="osrm")


class GeoCache(Base):
    __tablename__ = "geo_cache"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    query: Mapped[str] = mapped_column(String(400), unique=True, index=True)
    lat: Mapped[float | None] = mapped_column(Float, nullable=True)
    lon: Mapped[float | None] = mapped_column(Float, nullable=True)
    display_name: Mapped[str] = mapped_column(String(400), default="")

"""Pydantic-Schemas fuer die REST-API."""

from __future__ import annotations

import datetime as dt
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class CustomerIn(BaseModel):
    external_id: str = ""
    name: str
    contact: str = ""
    phone: str = ""
    email: str = ""
    street: str = ""
    zip: str = ""
    city: str = ""
    country: str = ""
    lat: float | None = None
    lon: float | None = None
    rating: str = "B"
    potential: float = 0.0
    priority_bonus: float = 0.0
    visit_interval_days: int = 42
    min_interval_days: int = 0
    visit_minutes: int = 45
    business_hours: dict[str, Any] = Field(default_factory=dict)
    last_visit: dt.date | None = None
    not_before: dt.date | None = None
    not_after: dt.date | None = None
    active: bool = True
    plannable: bool = True
    must_visit: bool = False
    one_time: bool = False
    territory: str = ""
    tags: str = ""
    notes: str = ""


class CustomerPatch(BaseModel):
    model_config = ConfigDict(extra="ignore")

    external_id: str | None = None
    name: str | None = None
    contact: str | None = None
    phone: str | None = None
    email: str | None = None
    street: str | None = None
    zip: str | None = None
    city: str | None = None
    country: str | None = None
    lat: float | None = None
    lon: float | None = None
    rating: str | None = None
    potential: float | None = None
    priority_bonus: float | None = None
    visit_interval_days: int | None = None
    min_interval_days: int | None = None
    visit_minutes: int | None = None
    business_hours: dict[str, Any] | None = None
    last_visit: dt.date | None = None
    not_before: dt.date | None = None
    not_after: dt.date | None = None
    active: bool | None = None
    plannable: bool | None = None
    must_visit: bool | None = None
    one_time: bool | None = None
    territory: str | None = None
    tags: str | None = None
    notes: str | None = None


class CustomerOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    external_id: str
    name: str
    contact: str
    phone: str
    email: str
    street: str
    zip: str
    city: str
    country: str
    lat: float | None
    lon: float | None
    geo_status: str
    rating: str
    potential: float
    priority_bonus: float
    visit_interval_days: int
    min_interval_days: int
    visit_minutes: int
    business_hours: dict[str, Any]
    last_visit: dt.date | None
    not_before: dt.date | None
    not_after: dt.date | None
    active: bool
    plannable: bool
    must_visit: bool
    one_time: bool
    territory: str
    tags: str
    notes: str


class RepIn(BaseModel):
    model_config = ConfigDict(extra="ignore")

    name: str | None = None
    email: str | None = None
    start_address: str | None = None
    start_lat: float | None = None
    start_lon: float | None = None
    end_address: str | None = None
    end_lat: float | None = None
    end_lon: float | None = None
    work_hours: dict[str, Any] | None = None
    routing_provider: str | None = None
    routing_url: str | None = None
    routing_api_key: str | None = None
    break_start: str | None = None
    break_minutes: int | None = None
    max_drive_minutes_per_day: int | None = None
    max_work_minutes_per_day: int | None = None
    default_visit_minutes: int | None = None
    planning_horizon_days: int | None = None
    urgency_weight: float | None = None
    potential_weight: float | None = None
    earliness_penalty: float | None = None
    holidays: list[str] | None = None


class RepOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    email: str
    start_address: str
    start_lat: float | None
    start_lon: float | None
    end_address: str
    end_lat: float | None
    end_lon: float | None
    work_hours: dict[str, Any]
    routing_provider: str
    routing_url: str
    routing_api_key: str
    break_start: str
    break_minutes: int
    max_drive_minutes_per_day: int
    max_work_minutes_per_day: int
    default_visit_minutes: int
    planning_horizon_days: int
    urgency_weight: float
    potential_weight: float
    earliness_penalty: float
    holidays: list[str]


class AppointmentIn(BaseModel):
    customer_id: int | None = None
    title: str = ""
    date: dt.date
    start_time: str = "09:00"
    end_time: str = "10:00"
    address: str = ""
    lat: float | None = None
    lon: float | None = None
    notes: str = ""


class AppointmentOut(AppointmentIn):
    model_config = ConfigDict(from_attributes=True)

    id: int


class PlanRequest(BaseModel):
    start_date: dt.date | None = None
    days: int = 10
    max_stops_per_day: int = 12
    territory: str | None = None
    include_appointments: bool = True
    max_detour_km: float = 120.0


class VisitIn(BaseModel):
    customer_id: int
    date: dt.date | None = None
    start_time: str = ""
    duration_minutes: int = 0
    status: str = "done"
    result: str = ""
    report: str = ""


class VisitOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    customer_id: int
    date: dt.date
    start_time: str
    duration_minutes: int
    status: str
    result: str
    report: str

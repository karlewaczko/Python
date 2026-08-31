"""Import von Kundendaten aus CSV/Excel (flexible Spaltenzuordnung)."""

from __future__ import annotations

import csv
import datetime as dt
import io
from dataclasses import dataclass, field
from typing import Iterable

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import Customer

# Aliase -> Feldname im Datenmodell
COLUMN_ALIASES: dict[str, str] = {
    "id": "external_id",
    "kundennummer": "external_id",
    "kundennr": "external_id",
    "externalid": "external_id",
    "nummer": "external_id",
    "name": "name",
    "kunde": "name",
    "firma": "name",
    "company": "name",
    "ansprechpartner": "contact",
    "kontakt": "contact",
    "contact": "contact",
    "telefon": "phone",
    "tel": "phone",
    "phone": "phone",
    "email": "email",
    "mail": "email",
    "strasse": "street",
    "straße": "street",
    "adresse": "street",
    "street": "street",
    "plz": "zip",
    "postleitzahl": "zip",
    "zip": "zip",
    "postcode": "zip",
    "ort": "city",
    "stadt": "city",
    "city": "city",
    "land": "country",
    "country": "country",
    "lat": "lat",
    "breitengrad": "lat",
    "latitude": "lat",
    "lon": "lon",
    "lng": "lon",
    "laengengrad": "lon",
    "längengrad": "lon",
    "longitude": "lon",
    "einstufung": "rating",
    "klasse": "rating",
    "abc": "rating",
    "rating": "rating",
    "potenzial": "potential",
    "potential": "potential",
    "umsatz": "potential",
    "jahresumsatz": "potential",
    "besuchsintervall": "visit_interval_days",
    "intervall": "visit_interval_days",
    "besuchsrhythmus": "visit_interval_days",
    "interval": "visit_interval_days",
    "mindestabstand": "min_interval_days",
    "besuchsdauer": "visit_minutes",
    "dauer": "visit_minutes",
    "duration": "visit_minutes",
    "letzterbesuch": "last_visit",
    "letzter_besuch": "last_visit",
    "lastvisit": "last_visit",
    "nichtvor": "not_before",
    "nichtnach": "not_after",
    "gebiet": "territory",
    "territory": "territory",
    "region": "territory",
    "tags": "tags",
    "notizen": "notes",
    "notes": "notes",
    "pflichtbesuch": "must_visit",
    "aktiv": "active",
    "oeffnungszeiten": "business_hours",
    "öffnungszeiten": "business_hours",
}

DATE_FORMATS = ("%Y-%m-%d", "%d.%m.%Y", "%d.%m.%y", "%m/%d/%Y", "%Y/%m/%d")
TRUE_VALUES = {"1", "ja", "j", "true", "wahr", "yes", "x", "y"}


@dataclass
class ImportReport:
    created: int = 0
    updated: int = 0
    skipped: int = 0
    errors: list[str] = field(default_factory=list)

    def as_dict(self) -> dict:
        return {
            "created": self.created,
            "updated": self.updated,
            "skipped": self.skipped,
            "errors": self.errors[:50],
        }


def normalize_key(key: str) -> str:
    return "".join(ch for ch in (key or "").strip().lower() if ch.isalnum() or ch == "_")


def map_row(row: dict) -> dict:
    out: dict = {}
    for raw_key, value in row.items():
        field_name = COLUMN_ALIASES.get(normalize_key(str(raw_key)))
        if field_name and value not in (None, ""):
            out[field_name] = value
    return out


def parse_date(value) -> dt.date | None:
    if value in (None, ""):
        return None
    if isinstance(value, dt.datetime):
        return value.date()
    if isinstance(value, dt.date):
        return value
    text = str(value).strip()
    for fmt in DATE_FORMATS:
        try:
            return dt.datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    return None


def parse_float(value, default: float = 0.0) -> float:
    if value in (None, ""):
        return default
    text = str(value).replace(".", "").replace(",", ".") if isinstance(value, str) else value
    try:
        return float(text)
    except (TypeError, ValueError):
        return default


def parse_int(value, default: int = 0) -> int:
    return int(round(parse_float(value, default)))


def parse_bool(value, default: bool = True) -> bool:
    if value in (None, ""):
        return default
    return str(value).strip().lower() in TRUE_VALUES


def parse_business_hours(value) -> dict:
    """"Mo-Fr 08:00-12:00,13:00-17:00" oder "Mo 08:00-17:00; Di 09:00-16:00"."""
    if not value:
        return {}
    days = {"mo": 0, "di": 1, "mi": 2, "do": 3, "fr": 4, "sa": 5, "so": 6}
    hours: dict[str, list[list[str]]] = {}
    for part in str(value).replace("|", ";").split(";"):
        part = part.strip()
        if not part:
            continue
        tokens = part.split()
        if len(tokens) < 2:
            continue
        day_spec, ranges = tokens[0].lower(), " ".join(tokens[1:])
        target: list[int] = []
        if "-" in day_spec:
            a, b = day_spec.split("-", 1)
            if a[:2] in days and b[:2] in days:
                target = list(range(days[a[:2]], days[b[:2]] + 1))
        elif day_spec[:2] in days:
            target = [days[day_spec[:2]]]
        windows = []
        for rng in ranges.replace(" ", "").split(","):
            if "-" in rng:
                start, end = rng.split("-", 1)
                windows.append([start, end])
        for day in target:
            hours.setdefault(str(day), []).extend(windows)
    return hours


def apply_fields(customer: Customer, data: dict) -> None:
    simple = ("external_id", "name", "contact", "phone", "email", "street", "zip", "city",
              "country", "territory", "tags", "notes")
    for key in simple:
        if key in data:
            setattr(customer, key, str(data[key]).strip())
    if "rating" in data:
        customer.rating = str(data["rating"]).strip().upper()[:2] or "B"
    if "potential" in data:
        customer.potential = parse_float(data["potential"])
    if "visit_interval_days" in data:
        customer.visit_interval_days = max(1, parse_int(data["visit_interval_days"], 42))
    if "min_interval_days" in data:
        customer.min_interval_days = max(0, parse_int(data["min_interval_days"], 0))
    if "visit_minutes" in data:
        customer.visit_minutes = max(5, parse_int(data["visit_minutes"], 45))
    for key in ("last_visit", "not_before", "not_after"):
        if key in data:
            setattr(customer, key, parse_date(data[key]))
    if "lat" in data and "lon" in data:
        lat, lon = parse_float(data["lat"], 0.0), parse_float(data["lon"], 0.0)
        if lat or lon:
            customer.lat, customer.lon, customer.geo_status = lat, lon, "manual"
    if "must_visit" in data:
        customer.must_visit = parse_bool(data["must_visit"], False)
    if "active" in data:
        customer.active = parse_bool(data["active"], True)
    if "business_hours" in data:
        customer.business_hours = parse_business_hours(data["business_hours"])


def _defaults(customer: Customer) -> None:
    customer.business_hours = customer.business_hours or {}
    customer.geo_status = customer.geo_status or "pending"


def import_rows(session: Session, rows: Iterable[dict]) -> ImportReport:
    report = ImportReport()
    for index, raw in enumerate(rows, start=2):
        data = map_row(raw)
        name = str(data.get("name", "")).strip()
        if not name:
            report.skipped += 1
            continue
        external_id = str(data.get("external_id", "")).strip()
        customer = None
        if external_id:
            customer = session.scalar(
                select(Customer).where(Customer.external_id == external_id)
            )
        if customer is None:
            customer = session.scalar(
                select(Customer).where(
                    Customer.name == name, Customer.zip == str(data.get("zip", "")).strip()
                )
            )
        try:
            if customer is None:
                customer = Customer(name=name)
                apply_fields(customer, data)
                _defaults(customer)
                session.add(customer)
                report.created += 1
            else:
                apply_fields(customer, data)
                _defaults(customer)
                report.updated += 1
        except Exception as exc:  # pragma: no cover - defensiv
            report.errors.append(f"Zeile {index}: {exc}")
    session.flush()
    return report


def import_csv(session: Session, content: str | bytes) -> ImportReport:
    if isinstance(content, bytes):
        content = content.decode("utf-8-sig", errors="replace")
    sample = content[:4096]
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=";,\t|")
    except csv.Error:
        dialect = csv.excel
        dialect.delimiter = ";" if sample.count(";") > sample.count(",") else ","
    reader = csv.DictReader(io.StringIO(content), dialect=dialect)
    return import_rows(session, reader)


def import_xlsx(session: Session, data: bytes) -> ImportReport:
    from openpyxl import load_workbook

    workbook = load_workbook(io.BytesIO(data), data_only=True, read_only=True)
    sheet = workbook.active
    rows = sheet.iter_rows(values_only=True)
    try:
        header = [str(h or "") for h in next(rows)]
    except StopIteration:
        return ImportReport()
    return import_rows(session, (dict(zip(header, row)) for row in rows))

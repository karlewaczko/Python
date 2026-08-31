"""Export: Kundenliste (CSV), Tourenplan (CSV) und Kalender (ICS)."""

from __future__ import annotations

import csv
import datetime as dt
import io
from typing import Sequence

from ..models import Customer, Plan
from ..planning.timeutil import to_minutes

CUSTOMER_COLUMNS = [
    "external_id", "name", "contact", "phone", "email", "street", "zip", "city", "country",
    "lat", "lon", "rating", "potential", "visit_interval_days", "min_interval_days",
    "visit_minutes", "last_visit", "territory", "tags", "active", "must_visit", "notes",
]


def customers_csv(customers: Sequence[Customer]) -> str:
    buffer = io.StringIO()
    writer = csv.writer(buffer, delimiter=";", lineterminator="\n")
    writer.writerow(CUSTOMER_COLUMNS)
    for c in customers:
        writer.writerow(
            [
                c.external_id, c.name, c.contact, c.phone, c.email, c.street, c.zip, c.city,
                c.country, c.lat if c.lat is not None else "", c.lon if c.lon is not None else "",
                c.rating, c.potential, c.visit_interval_days, c.min_interval_days, c.visit_minutes,
                c.last_visit.isoformat() if c.last_visit else "", c.territory, c.tags,
                "ja" if c.active else "nein", "ja" if c.must_visit else "nein",
                (c.notes or "").replace("\n", " "),
            ]
        )
    return buffer.getvalue()


def plan_csv(plan: Plan) -> str:
    buffer = io.StringIO()
    writer = csv.writer(buffer, delimiter=";", lineterminator="\n")
    writer.writerow(
        ["datum", "nr", "art", "von", "bis", "name", "adresse", "fahrzeit_min", "fahrstrecke_km",
         "ueberfaellig_tage"]
    )
    for day in plan.days:
        for stop in day.stops:
            writer.writerow(
                [day.date.isoformat(), stop.seq, stop.kind, stop.arrival, stop.departure,
                 stop.label, stop.address, stop.drive_minutes, stop.drive_km, stop.urgency_days]
            )
    return buffer.getvalue()


def _ics_escape(text: str) -> str:
    return (
        (text or "")
        .replace("\\", "\\\\")
        .replace(";", "\\;")
        .replace(",", "\\,")
        .replace("\n", "\\n")
    )


def _stamp(date: dt.date, hhmm: str) -> str:
    minutes = to_minutes(hhmm)
    moment = dt.datetime.combine(date, dt.time()) + dt.timedelta(minutes=minutes)
    return moment.strftime("%Y%m%dT%H%M%S")


def plan_ics(plan: Plan, calendar_name: str = "PlentyTour") -> str:
    """Tourenplan als Kalenderdatei (lokale Zeit, ohne Zeitzonenumrechnung)."""
    now = dt.datetime.utcnow().strftime("%Y%m%dT%H%M%SZ")
    lines = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//PlentyTour//Routenplaner//DE",
        "CALSCALE:GREGORIAN",
        f"X-WR-CALNAME:{_ics_escape(calendar_name)}",
    ]
    for day in plan.days:
        for stop in day.stops:
            if stop.kind in {"start", "end"}:
                continue
            summary = stop.label if stop.kind != "break" else "Pause"
            lines += [
                "BEGIN:VEVENT",
                f"UID:plentytour-{plan.id}-{day.id}-{stop.seq}@plentytour",
                f"DTSTAMP:{now}",
                f"DTSTART:{_stamp(day.date, stop.arrival)}",
                f"DTEND:{_stamp(day.date, stop.departure)}",
                f"SUMMARY:{_ics_escape(summary)}",
                f"LOCATION:{_ics_escape(stop.address)}",
                f"DESCRIPTION:{_ics_escape(f'Anfahrt {stop.drive_minutes} min / {stop.drive_km} km')}",
                "END:VEVENT",
            ]
    lines.append("END:VCALENDAR")
    return "\r\n".join(lines) + "\r\n"

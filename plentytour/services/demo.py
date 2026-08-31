"""Demodaten: Kundenstamm rund um Ostoesterreich, damit das Tool sofort laeuft."""

from __future__ import annotations

import datetime as dt
import random

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..geo.matrix import haversine_km
from ..models import DEFAULT_WORK_HOURS, Appointment, Customer, Rep

# (Ort, PLZ, lat, lon)
PLACES: list[tuple[str, str, float, float]] = [
    ("Wien", "1010", 48.2082, 16.3738),
    ("Wien-Floridsdorf", "1210", 48.2570, 16.3990),
    ("Wien-Liesing", "1230", 48.1400, 16.2900),
    ("Schwechat", "2320", 48.1400, 16.4800),
    ("Moedling", "2340", 48.0860, 16.2830),
    ("Baden", "2500", 47.9950, 16.2320),
    ("Wiener Neustadt", "2700", 47.8150, 16.2500),
    ("Sankt Poelten", "3100", 48.2000, 15.6300),
    ("Krems", "3500", 48.4100, 15.6000),
    ("Tulln", "3430", 48.3300, 16.0600),
    ("Amstetten", "3300", 48.1230, 14.8720),
    ("Eisenstadt", "7000", 47.8460, 16.5230),
    ("Neusiedl am See", "7100", 47.9500, 16.8400),
    ("Oberwart", "7400", 47.2900, 16.2100),
    ("Graz", "8010", 47.0707, 15.4395),
    ("Leoben", "8700", 47.3800, 15.0900),
    ("Kapfenberg", "8605", 47.4450, 15.2930),
    ("Linz", "4020", 48.3069, 14.2858),
    ("Wels", "4600", 48.1600, 14.0300),
    ("Steyr", "4400", 48.0400, 14.4200),
    ("Salzburg", "5020", 47.8095, 13.0550),
    ("Klagenfurt", "9020", 46.6250, 14.3050),
    ("Villach", "9500", 46.6100, 13.8550),
    ("Bruck an der Leitha", "2460", 48.0170, 16.7780),
    ("Stockerau", "2000", 48.3840, 16.2140),
    ("Korneuburg", "2100", 48.3450, 16.3320),
    ("Gaenserndorf", "2230", 48.3400, 16.7200),
    ("Hollabrunn", "2020", 48.5620, 16.0800),
    ("Zwettl", "3910", 48.6060, 15.1680),
    ("Melk", "3390", 48.2270, 15.3330),
]

BRANCHES = ["Elektro", "Bau", "Handel", "Gastro", "Logistik", "Industrie", "Apotheke", "KFZ"]
SUFFIX = ["GmbH", "AG", "e.U.", "KG", "OG"]


def seed_demo(session: Session, customers: int = 90, seed: int = 42, today: dt.date | None = None) -> dict:
    """Legt Aussendienstprofil, Kunden und ein paar Fixtermine an."""
    rng = random.Random(seed)
    today = today or dt.date.today()

    rep = session.scalars(select(Rep).order_by(Rep.id)).first()
    if rep is None:
        rep = Rep()
        session.add(rep)
    rep.name = "Demo Aussendienst"
    rep.email = "demo@plentyco.example"
    rep.start_address = "Stephansplatz 1, 1010 Wien"
    rep.start_lat, rep.start_lon = 48.2082, 16.3738
    rep.end_address = rep.start_address
    rep.end_lat, rep.end_lon = rep.start_lat, rep.start_lon
    rep.work_hours = dict(DEFAULT_WORK_HOURS)
    rep.break_start, rep.break_minutes = "12:00", 30
    rep.max_drive_minutes_per_day = 300
    rep.max_work_minutes_per_day = 600
    rep.default_visit_minutes = 45
    rep.planning_horizon_days = 10
    rep.urgency_weight, rep.potential_weight, rep.earliness_penalty = 1.0, 1.0, 0.6
    rep.holidays = []
    session.flush()

    created = 0
    for i in range(customers):
        place, plz, lat, lon = rng.choice(PLACES)
        external_id = f"D{i + 1:04d}"
        if session.scalar(select(Customer).where(Customer.external_id == external_id)):
            continue
        rating = rng.choices(["A", "B", "C", "D"], weights=[15, 35, 35, 15])[0]
        interval = {"A": 28, "B": 42, "C": 70, "D": 120}[rating]
        never = rng.random() < 0.12
        customer = Customer(
            external_id=external_id,
            name=f"{rng.choice(BRANCHES)} {place.split('-')[0]} {rng.choice(SUFFIX)} {i + 1}",
            contact=rng.choice(["Hr. Berger", "Fr. Wagner", "Hr. Gruber", "Fr. Hofer", "Hr. Kern"]),
            phone=f"+43 {rng.randint(600, 699)} {rng.randint(1000000, 9999999)}",
            email=f"office{i + 1}@example.at",
            street=f"{rng.choice(['Haupt', 'Bahnhof', 'Industrie', 'Feld', 'Garten'])}strasse {rng.randint(1, 90)}",
            zip=plz,
            city=place,
            country="Oesterreich",
            lat=lat + rng.uniform(-0.035, 0.035),
            lon=lon + rng.uniform(-0.045, 0.045),
            geo_status="manual",
            rating=rating,
            potential=rng.choice([0, 8000, 15000, 40000, 90000, 180000]),
            visit_interval_days=interval,
            visit_minutes=rng.choice([30, 45, 60, 90]),
            business_hours=rng.choice(
                [
                    {},
                    {str(d): [["08:00", "12:00"], ["13:00", "17:00"]] for d in range(5)},
                    {str(d): [["07:00", "15:00"]] for d in range(5)},
                ]
            ),
            last_visit=None if never else today - dt.timedelta(days=rng.randint(3, int(interval * 2.2))),
            active=True,
            plannable=True,
            must_visit=rng.random() < 0.05,
            territory="",
            tags=rng.choice(["Bestandskunde", "Neukunde", "Schluesselkunde", ""]),
            rep_id=rep.id,
        )
        session.add(customer)
        created += 1
    session.flush()

    appointments = 0
    if not session.scalars(select(Appointment)).first():
        pool = list(session.scalars(select(Customer).where(Customer.rep_id == rep.id)))
        # Fixtermine nur bei Kunden in Startnaehe, damit sie um 10:00 erreichbar sind
        near = [
            c
            for c in pool
            if c.has_geo and haversine_km((rep.start_lat, rep.start_lon), (c.lat, c.lon)) < 60
        ]
        pool = near or pool
        for offset in (1, 3):
            date = today + dt.timedelta(days=offset)
            while date.weekday() > 4:
                date += dt.timedelta(days=1)
            customer = rng.choice(pool)
            session.add(
                Appointment(
                    customer_id=customer.id,
                    title=f"Fixtermin {customer.name}",
                    date=date,
                    start_time="10:00",
                    end_time="11:00",
                    address=customer.address,
                    lat=customer.lat,
                    lon=customer.lon,
                    notes="Aus Demodaten",
                )
            )
            appointments += 1
    session.flush()
    return {"rep_id": rep.id, "customers_created": created, "appointments_created": appointments}

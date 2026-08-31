"""Gemeinsame Test-Fixtures: eigene SQLite-Datei, kein Netzzugriff."""

from __future__ import annotations

import datetime as dt

import pytest

from plentytour import db as db_module
from plentytour.config import settings
from plentytour.models import DEFAULT_WORK_HOURS, Customer, Rep


@pytest.fixture(autouse=True)
def offline():
    settings.online = False
    settings.osrm_url = ""
    settings.nominatim_url = ""
    yield


@pytest.fixture
def session(tmp_path):
    db_module.reset_engine(f"sqlite:///{tmp_path/'test.db'}")
    db_module.init_db()
    with db_module.session_scope() as session:
        yield session
    db_module.reset_engine("sqlite:///plentytour.db")


@pytest.fixture
def client(tmp_path):
    from fastapi.testclient import TestClient

    db_module.reset_engine(f"sqlite:///{tmp_path/'api.db'}")
    db_module.init_db()
    from plentytour.main import create_app

    with TestClient(create_app()) as client:
        yield client
    db_module.reset_engine("sqlite:///plentytour.db")


@pytest.fixture
def rep() -> Rep:
    return Rep(
        id=1,
        name="Test",
        start_lat=48.2082,
        start_lon=16.3738,
        end_lat=48.2082,
        end_lon=16.3738,
        work_hours=dict(DEFAULT_WORK_HOURS),
        break_start="12:00",
        break_minutes=30,
        max_drive_minutes_per_day=300,
        max_work_minutes_per_day=600,
        default_visit_minutes=45,
        planning_horizon_days=10,
        urgency_weight=1.0,
        potential_weight=1.0,
        earliness_penalty=0.6,
        holidays=[],
    )


def make_customer(index: int, lat: float, lon: float, **kwargs) -> Customer:
    data = dict(
        id=index,
        external_id=f"K{index}",
        name=f"Kunde {index}",
        lat=lat,
        lon=lon,
        geo_status="manual",
        rating="B",
        potential=0.0,
        priority_bonus=0.0,
        visit_interval_days=30,
        min_interval_days=0,
        visit_minutes=45,
        business_hours={},
        active=True,
        plannable=True,
        must_visit=False,
        one_time=False,
        territory="",
        tags="",
        notes="",
        street="Teststrasse 1",
        zip="1010",
        city="Wien",
        country="AT",
        last_visit=dt.date(2026, 1, 1),
    )
    data.update(kwargs)
    return Customer(**data)


@pytest.fixture
def make_customer_factory():
    return make_customer

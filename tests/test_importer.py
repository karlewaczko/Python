import datetime as dt

from sqlalchemy import select

from plentytour.models import Customer
from plentytour.services import importer

CSV = (
    "Kundennummer;Name;Strasse;PLZ;Ort;Einstufung;Jahresumsatz;Besuchsintervall;"
    "Besuchsdauer;Letzter Besuch;Oeffnungszeiten;lat;lon\n"
    "K-1;Muster GmbH;Hauptstr. 1;1010;Wien;A;120000;28;60;01.08.2026;"
    "Mo-Fr 08:00-12:00,13:00-17:00;48.2082;16.3738\n"
    "K-2;Zweite KG;Feldweg 3;8010;Graz;C;5000;70;30;;;47.07;15.44\n"
)


def test_import_csv_maps_german_headers(session):
    report = importer.import_csv(session, CSV)
    assert (report.created, report.updated, report.skipped) == (2, 0, 0)

    customer = session.scalar(select(Customer).where(Customer.external_id == "K-1"))
    assert customer.name == "Muster GmbH"
    assert customer.rating == "A"
    assert customer.potential == 120000
    assert customer.visit_interval_days == 28
    assert customer.visit_minutes == 60
    assert customer.last_visit == dt.date(2026, 8, 1)
    assert customer.business_hours["0"] == [["08:00", "12:00"], ["13:00", "17:00"]]
    assert customer.business_hours["4"] == [["08:00", "12:00"], ["13:00", "17:00"]]
    assert "5" not in customer.business_hours
    assert customer.geo_status == "manual"


def test_import_is_idempotent_and_updates(session):
    importer.import_csv(session, CSV)
    changed = CSV.replace("Muster GmbH", "Muster GmbH & Co")
    report = importer.import_csv(session, changed)
    assert report.updated == 2 and report.created == 0
    assert session.scalar(select(Customer).where(Customer.external_id == "K-1")).name == (
        "Muster GmbH & Co"
    )


def test_import_accepts_comma_separated_files(session):
    content = "name,city,rating\nKomma AG,Wien,B\n"
    report = importer.import_csv(session, content)
    assert report.created == 1
    assert session.scalar(select(Customer).where(Customer.name == "Komma AG")).city == "Wien"


def test_rows_without_name_are_skipped(session):
    report = importer.import_csv(session, "name;city\n;Wien\nEcht GmbH;Graz\n")
    assert report.created == 1 and report.skipped == 1


def test_business_hours_parser_variants():
    assert importer.parse_business_hours("Mo 08:00-12:00") == {"0": [["08:00", "12:00"]]}
    parsed = importer.parse_business_hours("Mo-Mi 09:00-17:00; Do 09:00-13:00")
    assert parsed["1"] == [["09:00", "17:00"]]
    assert parsed["3"] == [["09:00", "13:00"]]
    assert importer.parse_business_hours("") == {}

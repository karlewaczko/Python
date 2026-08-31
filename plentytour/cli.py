"""Kommandozeile: Server starten, Daten importieren, Touren planen."""

from __future__ import annotations

import argparse
import datetime as dt
import sys
from pathlib import Path

from sqlalchemy import select

from .config import settings
from .db import init_db, session_scope
from .geo.geocode import Geocoder
from .models import Customer, Plan
from .planning.planner import PlanOptions, format_day
from .services import exporter, importer, plan_service
from .services.demo import seed_demo


def _parse_date(value: str | None) -> dt.date:
    if not value:
        return dt.date.today()
    return dt.date.fromisoformat(value)


def cmd_serve(args: argparse.Namespace) -> int:
    import uvicorn

    uvicorn.run(
        "plentytour.main:app", host=args.host, port=args.port, reload=args.reload, log_level="info"
    )
    return 0


def cmd_demo(args: argparse.Namespace) -> int:
    init_db()
    with session_scope() as session:
        info = seed_demo(session, customers=args.customers)
    print(f"Demodaten angelegt: {info['customers_created']} Kunden, "
          f"{info['appointments_created']} Fixtermine")
    return 0


def cmd_import(args: argparse.Namespace) -> int:
    init_db()
    path = Path(args.file)
    if not path.exists():
        print(f"Datei nicht gefunden: {path}", file=sys.stderr)
        return 1
    with session_scope() as session:
        if path.suffix.lower() in {".xlsx", ".xlsm"}:
            report = importer.import_xlsx(session, path.read_bytes())
        else:
            report = importer.import_csv(session, path.read_bytes())
        print(f"{report.created} neu, {report.updated} aktualisiert, {report.skipped} uebersprungen")
        for error in report.errors:
            print("  ! " + error, file=sys.stderr)
        if args.geocode:
            geocoder = Geocoder(session=session)
            pending = list(session.scalars(select(Customer).where(Customer.lat.is_(None))))
            done = sum(1 for c in pending[: args.limit] for _ in [None] if geocoder.geocode_customer(c))
            print(f"{done} Adressen geokodiert")
    return 0


def cmd_geocode(args: argparse.Namespace) -> int:
    init_db()
    with session_scope() as session:
        geocoder = Geocoder(session=session)
        if not geocoder.enabled:
            print("Geocoding ist deaktiviert (PT_NOMINATIM_URL/PT_ONLINE pruefen)", file=sys.stderr)
            return 1
        pending = list(
            session.scalars(select(Customer).where(Customer.lat.is_(None)).limit(args.limit))
        )
        done = sum(1 for c in pending if geocoder.geocode_customer(c))
        print(f"{done}/{len(pending)} Adressen geokodiert")
    return 0


def cmd_plan(args: argparse.Namespace) -> int:
    init_db()
    with session_scope() as session:
        options = PlanOptions(
            start_date=_parse_date(args.start),
            days=args.days,
            max_stops_per_day=args.max_stops,
            territory=args.territory,
        )
        plan, result = plan_service.generate_plan(session, options)
        if plan is None:
            print("Kein Plan moeglich: " + str(result.stats.get("error", "keine Kandidaten")))
            return 1
        for day in result.days:
            print(format_day(day))
        print()
        for key, value in result.stats.items():
            print(f"{key:20s} {value}")
        if args.out:
            path = Path(args.out)
            content = exporter.plan_ics(plan) if path.suffix == ".ics" else exporter.plan_csv(plan)
            path.write_text(content, encoding="utf-8")
            print(f"\nExport geschrieben: {path}")
    return 0


def cmd_stats(_: argparse.Namespace) -> int:
    init_db()
    with session_scope() as session:
        overview = plan_service.due_overview(session)
        print(f"Kunden gesamt      {overview['total']}")
        print(f"faellig            {overview['due']}")
        print(f">30 Tage ueberf.   {overview['overdue_30']}")
        print(f"nie besucht        {overview['never_visited']}")
        print(f"ohne Koordinaten   {overview['missing_geo']}")
        print("\nDringlichste Kunden:")
        for row in overview["top"][:15]:
            print(f"  {row['name'][:38]:38s} {row['rating']} faellig {row['due_date']} "
                  f"({row['overdue_days']:+d} T)")
    return 0


def cmd_export(args: argparse.Namespace) -> int:
    init_db()
    with session_scope() as session:
        if args.what == "customers":
            content = exporter.customers_csv(list(session.scalars(select(Customer))))
        else:
            plan = session.get(Plan, args.plan_id) if args.plan_id else plan_service.latest_plan(session)
            if plan is None:
                print("Kein Plan vorhanden", file=sys.stderr)
                return 1
            content = exporter.plan_ics(plan) if args.what == "ics" else exporter.plan_csv(plan)
        Path(args.out).write_text(content, encoding="utf-8")
    print(f"Export geschrieben: {args.out}")
    return 0


def build_parser(prog: str = "plentytour") -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog=prog, description="Vertriebs-Routenplaner")
    parser.add_argument("--db", help="Datenbank-URL (Default: sqlite:///plentytour.db)")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("serve", help="Weboberflaeche und API starten")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=8000)
    p.add_argument("--reload", action="store_true")
    p.set_defaults(func=cmd_serve)

    p = sub.add_parser("demo", help="Demodaten anlegen")
    p.add_argument("--customers", type=int, default=90)
    p.set_defaults(func=cmd_demo)

    p = sub.add_parser("import", help="Kunden aus CSV/XLSX importieren")
    p.add_argument("file")
    p.add_argument("--geocode", action="store_true")
    p.add_argument("--limit", type=int, default=100)
    p.set_defaults(func=cmd_import)

    p = sub.add_parser("geocode", help="Offene Adressen geokodieren")
    p.add_argument("--limit", type=int, default=50)
    p.set_defaults(func=cmd_geocode)

    p = sub.add_parser("plan", help="Tourenplan berechnen")
    p.add_argument("--start")
    p.add_argument("--days", type=int, default=10)
    p.add_argument("--max-stops", type=int, default=12, dest="max_stops")
    p.add_argument("--territory")
    p.add_argument("--out", help="Export als .csv oder .ics")
    p.set_defaults(func=cmd_plan)

    p = sub.add_parser("stats", help="Kennzahlen anzeigen")
    p.set_defaults(func=cmd_stats)

    p = sub.add_parser("export", help="Daten exportieren")
    p.add_argument("what", choices=["customers", "plan", "ics"])
    p.add_argument("out")
    p.add_argument("--plan-id", type=int)
    p.set_defaults(func=cmd_export)
    return parser


def main(argv: list[str] | None = None, prog: str = "plentytour") -> int:
    args = build_parser(prog).parse_args(argv)
    if args.db:
        settings.db_url = args.db
    return args.func(args)


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())

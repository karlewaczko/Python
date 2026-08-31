"""Automatische Mehrtages-Tourenplanung.

Kernidee (wie bei besuchsfrequenz-getriebenen Routenplanern ueblich):

1. Jeder Kunde bekommt fuer jeden moeglichen Tag einen *Nutzen* (Score) aus
   Einstufung, Potenzial und Besuchsdringlichkeit -> ``scoring.py``.
2. Fixtermine sind Anker mit hartem Zeitfenster.
3. Danach werden Kunden iterativ dort eingefuegt, wo das Verhaeltnis
   ``Nutzen / zusaetzlich benoetigte Zeit`` am groessten ist (Greedy-Insertion
   nach Solomon), bis Arbeitszeit, Fahrzeitbudget oder Kandidaten erschoepft sind.
4. Abschliessend verbessert eine lokale Suche (Or-opt / 2-opt) die Tagesrouten.

Harte Restriktionen: Arbeitszeiten je Wochentag, Mittagspause, Oeffnungszeiten
je Kunde, Fixtermine, Mindestabstand zum letzten Besuch, Sperrdaten,
max. Fahrzeit und max. Arbeitszeit pro Tag.
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass, field
from typing import Iterable, Sequence

from ..geo.matrix import TravelProvider, haversine_km
from ..models import Appointment, Customer, Rep
from .scoring import ScoreContext, customer_score
from .timeutil import (
    Window,
    earliest_start,
    intersect_windows,
    parse_windows,
    to_hhmm,
    to_minutes,
)

Point = tuple[float, float]


def _or(value, default):
    """Spaltendefaults greifen erst beim INSERT - hier robust gegen ``None``."""
    return default if value is None else value


# --------------------------------------------------------------------------- Knoten
@dataclass
class Node:
    kind: str  # start | visit | appointment | break | end
    label: str
    point: Point | None
    service: int
    windows: list[Window]
    customer_id: int | None = None
    appointment_id: int | None = None
    address: str = ""
    score: float = 0.0
    urgency_days: int = 0
    locked: bool = False  # Fixtermine/Start/Ende duerfen nicht verschoben werden


@dataclass
class StopTiming:
    arrival: float
    start: float
    departure: float
    drive_minutes: float
    drive_km: float


@dataclass
class Schedule:
    timings: list[StopTiming]
    drive_minutes: float
    drive_km: float
    work_minutes: float
    score: float


@dataclass
class DayPlan:
    date: dt.date
    windows: list[Window]
    nodes: list[Node]
    schedule: Schedule

    @property
    def visit_nodes(self) -> list[Node]:
        return [n for n in self.nodes if n.kind == "visit"]


@dataclass
class PlanOptions:
    start_date: dt.date
    days: int = 10
    max_stops_per_day: int = 12
    max_candidates: int = 400
    improve_rounds: int = 3
    include_appointments: bool = True
    territory: str | None = None
    max_detour_km: float = 120.0


@dataclass
class PlanResult:
    days: list[DayPlan]
    unplanned: list[dict]
    stats: dict = field(default_factory=dict)
    conflicts: list[dict] = field(default_factory=list)


# --------------------------------------------------------------------------- Planer
class RoutePlanner:
    def __init__(
        self,
        rep: Rep,
        customers: Sequence[Customer],
        appointments: Sequence[Appointment],
        travel: TravelProvider,
        options: PlanOptions,
        score_ctx: ScoreContext | None = None,
    ) -> None:
        self.rep = rep
        self.customers = list(customers)
        self.appointments = list(appointments)
        self.travel = travel
        self.opt = options
        self.ctx = score_ctx or ScoreContext.from_rep(rep, options.start_date, self.customers)
        self.max_drive = _or(rep.max_drive_minutes_per_day, 0)
        self.max_work = _or(rep.max_work_minutes_per_day, 0)
        self.default_visit_minutes = _or(rep.default_visit_minutes, 45)
        self.rep_hours = {
            str(i): parse_windows((rep.work_hours or {}).get(str(i), [])) for i in range(7)
        }
        self.holidays = {str(h) for h in (rep.holidays or [])}
        self._unplanned: dict[int, str] = {}
        self.conflicts: list[dict] = []
        # Kunden mit Fixtermin im Zeitraum werden nicht zusaetzlich eingeplant
        self._appointment_customers = {
            a.customer_id for a in self.appointments if a.customer_id is not None
        }

    # ---------------------------------------------------------------- public
    def plan(self) -> PlanResult:
        home = self._home_point()
        if home is None:
            return PlanResult(days=[], unplanned=[], stats={"error": "Kein Startort hinterlegt"})

        candidates = self._candidates()
        self.travel.warm([home] + [(c.lat, c.lon) for c in candidates])  # type: ignore[arg-type]

        days = self._build_days()
        if not days:
            return PlanResult(days=[], unplanned=[], stats={"error": "Keine Arbeitstage im Zeitraum"})

        pool = {c.id: c for c in candidates}
        cache: dict[tuple[int, int], tuple | None] = {}

        # Einfuegen und Verbessern wechseln sich ab: eine kuerzere Route schafft
        # Platz fuer weitere Besuche, die vorher zeitlich nicht gepasst haben.
        for _ in range(max(1, self.opt.improve_rounds)):
            self._greedy_fill(days, pool, cache)
            changed = [i for i, day in enumerate(days) if self._improve_day(day)]
            if not changed:
                break
            for key in [k for k in cache if k[1] in changed]:
                cache.pop(key, None)

        for cust_id in pool:
            self._unplanned.setdefault(cust_id, "kein Zeitfenster / keine Kapazitaet im Zeitraum")

        days = [d for d in days if d.visit_nodes or self._has_appointment(d)]
        return PlanResult(
            days=days,
            unplanned=self._unplanned_report(),
            stats=self._stats(days),
            conflicts=self.conflicts,
        )

    def _greedy_fill(
        self,
        days: list[DayPlan],
        pool: dict[int, Customer],
        cache: dict[tuple[int, int], tuple | None],
    ) -> int:
        """Solange Kunden einfuegen, wie es eine zulaessige Position gibt.

        Ausgewaehlt wird immer die global beste Einfuegung nach dem Verhaeltnis
        ``Nutzen / zusaetzlich benoetigte Zeit``.
        """
        inserted = 0
        while pool:
            best: tuple | None = None
            for cust_id, customer in pool.items():
                for day_idx, day in enumerate(days):
                    key = (cust_id, day_idx)
                    if key not in cache:
                        cache[key] = self._best_insertion(customer, day)
                    entry = cache[key]
                    if entry is None:
                        continue
                    if best is None or entry[0] > best[0]:
                        best = (entry[0], cust_id, day_idx, entry)
            if best is None:
                break
            _, cust_id, day_idx, entry = best
            _ratio, position, node, schedule = entry
            day = days[day_idx]
            day.nodes.insert(position, node)
            day.schedule = schedule
            pool.pop(cust_id)
            inserted += 1
            for key in [k for k in cache if k[1] == day_idx or k[0] == cust_id]:
                cache.pop(key, None)
        return inserted

    # ------------------------------------------------------------- Vorbereitung
    def _home_point(self) -> Point | None:
        if self.rep.start_lat is not None and self.rep.start_lon is not None:
            return (self.rep.start_lat, self.rep.start_lon)
        return None

    def _end_point(self) -> Point:
        if self.rep.end_lat is not None and self.rep.end_lon is not None:
            return (self.rep.end_lat, self.rep.end_lon)
        home = self._home_point()
        assert home is not None
        return home

    def _candidates(self) -> list[Customer]:
        out: list[Customer] = []
        for c in self.customers:
            if not c.active or not c.plannable:
                continue
            if not c.has_geo:
                self._unplanned[c.id] = "keine Koordinaten (Adresse nicht geokodiert)"
                continue
            if self.opt.territory and c.territory != self.opt.territory:
                continue
            if c.one_time and c.last_visit is not None:
                continue
            if c.id in self._appointment_customers:
                self._unplanned[c.id] = "Fixtermin im Planungszeitraum vorhanden"
                continue
            out.append(c)
        out.sort(key=lambda c: customer_score(c, self.opt.start_date, self.ctx)[0], reverse=True)
        if len(out) > self.opt.max_candidates:
            for c in out[self.opt.max_candidates :]:
                self._unplanned[c.id] = "nicht in der Kandidatenauswahl (zu geringe Dringlichkeit)"
            out = out[: self.opt.max_candidates]
        return out

    def _work_windows(self, date: dt.date) -> list[Window]:
        if date.isoformat() in self.holidays:
            return []
        return list(self.rep_hours.get(str(date.weekday()), []))

    def _build_days(self) -> list[DayPlan]:
        home, end = self._home_point(), self._end_point()
        assert home is not None
        appts_by_date: dict[dt.date, list[Appointment]] = {}
        if self.opt.include_appointments:
            for appt in self.appointments:
                appts_by_date.setdefault(appt.date, []).append(appt)

        days: list[DayPlan] = []
        for offset in range(self.opt.days):
            date = self.opt.start_date + dt.timedelta(days=offset)
            windows = self._work_windows(date)
            day_appts = sorted(appts_by_date.get(date, []), key=lambda a: to_minutes(a.start_time))
            if not windows and not day_appts:
                continue
            if not windows and day_appts:
                windows = [(to_minutes(day_appts[0].start_time) - 60, to_minutes(day_appts[-1].end_time) + 60)]

            day_open = windows[0][0]
            day_close = windows[-1][1]
            nodes: list[Node] = [
                Node("start", "Start", home, 0, [(day_open, day_close)], locked=True),
            ]
            nodes.extend(self._break_node(windows))
            for appt in day_appts:
                point = (appt.lat, appt.lon) if appt.lat is not None and appt.lon is not None else None
                if point is None and appt.customer is not None and appt.customer.has_geo:
                    point = (appt.customer.lat, appt.customer.lon)  # type: ignore[assignment]
                if point is None:
                    continue
                start_m, end_m = to_minutes(appt.start_time), to_minutes(appt.end_time)
                nodes.append(
                    Node(
                        kind="appointment",
                        label=appt.title or (appt.customer.name if appt.customer else "Fixtermin"),
                        point=point,
                        service=max(15, end_m - start_m),
                        windows=[(start_m, end_m)],
                        customer_id=appt.customer_id,
                        appointment_id=appt.id,
                        address=appt.address or (appt.customer.address if appt.customer else ""),
                        locked=True,
                    )
                )
            nodes.append(Node("end", "Ende", end, 0, [(day_open, day_close)], locked=True))
            nodes, schedule = self._resolve_anchors(nodes, windows, date)
            if schedule is None:
                continue
            days.append(DayPlan(date=date, windows=windows, nodes=nodes, schedule=schedule))
        return days

    def _resolve_anchors(
        self, nodes: list[Node], windows: list[Window], date: dt.date
    ) -> tuple[list[Node], Schedule | None]:
        """Fixtermine der Reihe nach einplanen; unerreichbare Termine melden.

        Ein Termin gilt als Konflikt, wenn er zusammen mit den bereits
        gesetzten Terminen zeitlich nicht erreichbar ist (z. B. zu weite
        Anfahrt fuer die verbleibende Arbeitszeit).
        """
        anchors = [n for n in nodes if n.kind == "appointment"]
        base = self._order_fixed([n for n in nodes if n.kind != "appointment"])
        schedule = self._simulate(base, windows)
        accepted = base
        for anchor in sorted(anchors, key=lambda n: n.windows[0][0]):
            trial = self._order_fixed(accepted + [anchor])
            trial_schedule = self._simulate(trial, windows)
            if trial_schedule is None:
                self.conflicts.append(
                    {
                        "date": date.isoformat(),
                        "appointment_id": anchor.appointment_id,
                        "title": anchor.label,
                        "start_time": to_hhmm(anchor.windows[0][0]),
                        "reason": "Termin ist innerhalb der Arbeitszeit nicht erreichbar",
                    }
                )
                continue
            accepted, schedule = trial, trial_schedule
        return accepted, schedule

    def _break_node(self, windows: list[Window]) -> list[Node]:
        minutes = int(_or(self.rep.break_minutes, 0))
        if minutes <= 0:
            return []
        start = to_minutes(_or(self.rep.break_start, "12:00"), 12 * 60)
        if not any(o <= start < c for o, c in windows):
            return []
        return [
            Node(
                kind="break",
                label="Pause",
                point=None,
                service=minutes,
                windows=[(start, start + 120 + minutes)],
                # Die Pause darf innerhalb ihres Zeitfensters verschoben werden.
                locked=False,
            )
        ]

    @staticmethod
    def _order_fixed(nodes: list[Node]) -> list[Node]:
        start = [n for n in nodes if n.kind == "start"]
        end = [n for n in nodes if n.kind == "end"]
        middle = [n for n in nodes if n.kind not in {"start", "end"}]
        middle.sort(key=lambda n: n.windows[0][0] if n.windows else 0)
        return start + middle + end

    def _has_appointment(self, day: DayPlan) -> bool:
        return any(n.kind == "appointment" for n in day.nodes)

    # --------------------------------------------------------------- Simulation
    def _simulate(self, nodes: Sequence[Node], windows: list[Window]) -> Schedule | None:
        """Fahrplan vorwaerts rechnen; None wenn eine Restriktion verletzt wird."""
        if not nodes:
            return None
        day_open, day_close = windows[0][0], windows[-1][1]
        timings: list[StopTiming] = []
        drive_minutes = 0.0
        drive_km = 0.0
        score = 0.0
        last_geo: Point | None = None
        t = float(day_open)

        for node in nodes:
            if node.point is None or last_geo is None:
                leg_min, leg_km = 0.0, 0.0
            else:
                leg_min, leg_km = self.travel.pair(last_geo, node.point)
            arrival = t + leg_min
            node_windows = node.windows if node.kind != "visit" else node.windows
            start = earliest_start(arrival, node_windows, node.service)
            if start is None:
                return None
            departure = start + node.service
            if departure > day_close and node.kind != "end":
                return None
            timings.append(StopTiming(arrival, start, departure, leg_min, leg_km))
            drive_minutes += leg_min
            drive_km += leg_km
            score += node.score
            t = departure
            if node.point is not None:
                last_geo = node.point

        if timings[-1].departure > day_close:
            return None

        self._compress_start(timings)
        work_minutes = timings[-1].departure - timings[0].start
        if self.max_drive and drive_minutes > self.max_drive:
            return None
        if self.max_work and work_minutes > self.max_work:
            return None
        return Schedule(timings, drive_minutes, drive_km, work_minutes, score)

    @staticmethod
    def _compress_start(timings: list[StopTiming]) -> None:
        """Wartezeit vor dem ersten Stopp abbauen: spaeter von zuhause losfahren.

        Nur die Abfahrt und die Ankunft am ersten Stopp verschieben sich - alle
        weiteren Zeiten bleiben unveraendert, weil die Wartezeit dort absorbiert
        wird.
        """
        if len(timings) < 2:
            return
        slack = timings[1].start - timings[1].arrival
        if slack <= 0:
            return
        timings[0].arrival += slack
        timings[0].start += slack
        timings[0].departure += slack
        timings[1].arrival += slack

    # ---------------------------------------------------------------- Insertion
    def _visit_windows(self, customer: Customer, day: DayPlan) -> list[Window]:
        raw = (customer.business_hours or {}).get(str(day.date.weekday()))
        cust_windows = parse_windows(raw) if raw is not None else []
        if raw is not None and not cust_windows:
            return []  # ausdruecklich geschlossen
        return intersect_windows(day.windows, cust_windows) if cust_windows else list(day.windows)

    def _date_allowed(self, customer: Customer, date: dt.date) -> bool:
        if date < customer.earliest_date(self.ctx.today):
            return False
        if customer.not_after is not None and date > customer.not_after:
            return False
        return True

    def _best_insertion(self, customer: Customer, day: DayPlan) -> tuple | None:
        """Beste Einfuegeposition: (Ratio, Position, Node, neuer Fahrplan)."""
        if not self._date_allowed(customer, day.date):
            return None
        if len(day.visit_nodes) >= self.opt.max_stops_per_day:
            return None
        windows = self._visit_windows(customer, day)
        if not windows:
            return None
        point: Point = (customer.lat, customer.lon)  # type: ignore[assignment]
        if not self._near_enough(point, day):
            return None

        score, overdue = customer_score(customer, day.date, self.ctx)
        if score <= 0:
            return None
        node = Node(
            kind="visit",
            label=customer.name,
            point=point,
            service=customer.visit_minutes or self.default_visit_minutes,
            windows=windows,
            customer_id=customer.id,
            address=customer.address,
            score=score,
            urgency_days=overdue,
        )
        base_work = day.schedule.work_minutes
        best: tuple | None = None
        for pos in range(1, len(day.nodes)):
            trial = day.nodes[:pos] + [node] + day.nodes[pos:]
            schedule = self._simulate(trial, day.windows)
            if schedule is None:
                continue
            extra = max(1.0, schedule.work_minutes - base_work)
            ratio = score / extra
            if best is None or ratio > best[0]:
                best = (ratio, pos, node, schedule)
        return best

    def _near_enough(self, point: Point, day: DayPlan) -> bool:
        """Grobe Vorfilterung, damit weit entfernte Kunden nicht simuliert werden."""
        if self.opt.max_detour_km <= 0:
            return True
        geo_nodes = [n for n in day.nodes if n.point is not None]
        if len(geo_nodes) <= 2:  # nur Start/Ende -> Tag ist noch leer
            return True
        return min(haversine_km(point, n.point) for n in geo_nodes) <= self.opt.max_detour_km  # type: ignore[arg-type]

    # ------------------------------------------------------------- Verbesserung
    def _improve_day(self, day: DayPlan, max_passes: int = 30) -> bool:
        """Lokale Suche, bis keine Fahrzeitersparnis mehr gefunden wird."""
        improved = False
        for _ in range(max_passes):
            if not (self._or_opt(day) or self._two_opt(day)):
                break
            improved = True
        return improved

    def _or_opt(self, day: DayPlan) -> bool:
        """Einen Stopp an eine guenstigere Position im Tag verschieben."""
        for i, node in enumerate(day.nodes):
            if node.locked:
                continue
            rest = day.nodes[:i] + day.nodes[i + 1 :]
            for pos in range(1, len(rest)):
                if pos == i:
                    continue
                trial = rest[:pos] + [node] + rest[pos:]
                schedule = self._simulate(trial, day.windows)
                if schedule and schedule.drive_minutes < day.schedule.drive_minutes - 0.5:
                    day.nodes, day.schedule = trial, schedule
                    return True
        return False

    def _two_opt(self, day: DayPlan) -> bool:
        """Teilstueck der Route umdrehen (klassisches 2-opt)."""
        for i in range(1, len(day.nodes) - 2):
            for j in range(i + 1, len(day.nodes) - 1):
                segment = day.nodes[i : j + 1]
                if any(n.locked for n in segment):
                    continue
                trial = day.nodes[:i] + segment[::-1] + day.nodes[j + 1 :]
                schedule = self._simulate(trial, day.windows)
                if schedule and schedule.drive_minutes < day.schedule.drive_minutes - 0.5:
                    day.nodes, day.schedule = trial, schedule
                    return True
        return False

    # ------------------------------------------------------------------ Report
    def _unplanned_report(self) -> list[dict]:
        by_id = {c.id: c for c in self.customers}
        out = []
        for cust_id, reason in self._unplanned.items():
            customer = by_id.get(cust_id)
            if customer is None:
                continue
            out.append(
                {
                    "customer_id": cust_id,
                    "name": customer.name,
                    "rating": customer.rating,
                    "due_date": customer.due_date(self.ctx.today).isoformat(),
                    "reason": reason,
                }
            )
        out.sort(key=lambda r: r["due_date"])
        return out

    def _stats(self, days: Iterable[DayPlan]) -> dict:
        days = list(days)
        visits = sum(len(d.visit_nodes) for d in days)
        drive = sum(d.schedule.drive_minutes for d in days)
        km = sum(d.schedule.drive_km for d in days)
        work = sum(d.schedule.work_minutes for d in days)
        service = sum(n.service for d in days for n in d.visit_nodes)
        return {
            "days": len(days),
            "visits": visits,
            "drive_minutes": round(drive),
            "drive_km": round(km, 1),
            "work_minutes": round(work),
            "visit_minutes": service,
            "drive_share": round(drive / work, 3) if work else 0.0,
            "score": round(sum(n.score for d in days for n in d.visit_nodes), 2),
            "avg_visits_per_day": round(visits / len(days), 2) if days else 0.0,
            "unplanned": len(self._unplanned),
            "conflicts": len(self.conflicts),
        }


def format_day(day: DayPlan) -> str:  # pragma: no cover - Komfort fuer CLI/Debug
    lines = [f"{day.date.isoformat()} ({day.date.strftime('%a')})"]
    for node, timing in zip(day.nodes, day.schedule.timings):
        lines.append(
            f"  {to_hhmm(timing.start)}-{to_hhmm(timing.departure)} "
            f"{node.kind:11s} {node.label[:38]:38s} "
            f"({timing.drive_minutes:4.0f} min / {timing.drive_km:5.1f} km)"
        )
    return "\n".join(lines)

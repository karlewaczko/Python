"""Bewertung der Besuchsdringlichkeit ("wer ist wann dran?")."""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass

from ..models import RATING_WEIGHTS, Customer, Rep

MUST_VISIT_BONUS = 10.0
MAX_URGENCY_INTERVALS = 3.0


def _or(value: float | None, default: float) -> float:
    """Spaltendefaults greifen erst beim INSERT - hier robust gegen ``None``."""
    return default if value is None else float(value)


@dataclass
class ScoreContext:
    """Kalibrierung der Zielfunktion fuer einen Planungslauf."""

    today: dt.date
    reference_potential: float = 0.0
    urgency_weight: float = 1.0
    potential_weight: float = 1.0
    earliness_penalty: float = 0.6

    @classmethod
    def from_rep(cls, rep: Rep, today: dt.date, customers: list[Customer]) -> "ScoreContext":
        values = sorted(c.potential or 0.0 for c in customers if (c.potential or 0) > 0)
        reference = values[min(len(values) - 1, int(len(values) * 0.8))] if values else 0.0
        return cls(
            today=today,
            reference_potential=reference,
            urgency_weight=_or(rep.urgency_weight, 1.0),
            potential_weight=_or(rep.potential_weight, 1.0),
            earliness_penalty=_or(rep.earliness_penalty, 0.6),
        )


def potential_factor(potential: float, ctx: ScoreContext) -> float:
    """Kunden mit hohem Potenzial bekommen mehr Gewicht (gedeckelt bei Faktor 3)."""
    if ctx.reference_potential <= 0 or potential <= 0:
        return 1.0
    return 1.0 + ctx.potential_weight * min(2.0, potential / ctx.reference_potential)


def base_score(customer: Customer, ctx: ScoreContext) -> float:
    rating = RATING_WEIGHTS.get((customer.rating or "B").upper(), 1.0)
    return rating * potential_factor(customer.potential or 0.0, ctx) + (customer.priority_bonus or 0.0)


def urgency(customer: Customer, date: dt.date, ctx: ScoreContext) -> tuple[float, int]:
    """(Dringlichkeitsfaktor, Tage ueber-/unterfaellig) fuer ein Besuchsdatum."""
    due = customer.due_date(ctx.today)
    overdue = (date - due).days
    interval = max(1, customer.visit_interval_days or 42)
    if overdue >= 0:
        factor = 1.0 + ctx.urgency_weight * min(MAX_URGENCY_INTERVALS, overdue / interval)
    else:
        early = min(1.5, (-overdue / interval) * 1.5)
        factor = max(0.02, 1.0 - ctx.earliness_penalty * early)
    return factor, overdue


def customer_score(customer: Customer, date: dt.date, ctx: ScoreContext) -> tuple[float, int]:
    """Nutzen eines Besuchs bei ``customer`` am ``date`` (Punkte, Ueberfaelligkeit)."""
    factor, overdue = urgency(customer, date, ctx)
    base = base_score(customer, ctx)
    score = base * factor
    if customer.must_visit:
        # Pflichtbesuch: unabhaengig vom Rhythmus ganz oben, ohne Zu-frueh-Abschlag
        score = max(score, base) + MUST_VISIT_BONUS
    return score, overdue

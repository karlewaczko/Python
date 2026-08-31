"""Gebietsoptimierung: Kunden arbeitslastbalanciert auf Mitarbeiter aufteilen."""

from __future__ import annotations

import math
import random
from dataclasses import dataclass
from typing import Sequence

from ..geo.matrix import haversine_km
from ..models import Customer

Point = tuple[float, float]


def workload_minutes_per_year(customer: Customer) -> float:
    """Jaehrlicher Zeitbedarf eines Kunden (Besuche x Dauer)."""
    interval = max(1, customer.visit_interval_days or 42)
    visits = 365.0 / interval
    return visits * (customer.visit_minutes or 45)


@dataclass
class TerritoryResult:
    assignment: dict[int, int]  # customer_id -> Gebietsindex
    centers: list[Point]
    loads: list[float]
    counts: list[int]

    def as_dict(self, names: Sequence[str] | None = None) -> dict:
        labels = list(names or [f"Gebiet {i + 1}" for i in range(len(self.centers))])
        return {
            "territories": [
                {
                    "index": i,
                    "name": labels[i],
                    "center": {"lat": c[0], "lon": c[1]},
                    "customers": self.counts[i],
                    "workload_hours_per_year": round(self.loads[i] / 60, 1),
                }
                for i, c in enumerate(self.centers)
            ],
            "assignment": self.assignment,
        }


def _kmeans_plus_plus(points: list[Point], k: int, rng: random.Random) -> list[Point]:
    centers = [rng.choice(points)]
    while len(centers) < k:
        weights = [min(haversine_km(p, c) ** 2 for c in centers) for p in points]
        total = sum(weights) or 1.0
        pick = rng.random() * total
        acc = 0.0
        for point, weight in zip(points, weights):
            acc += weight
            if acc >= pick:
                centers.append(point)
                break
        else:  # pragma: no cover - numerisch
            centers.append(rng.choice(points))
    return centers


def optimize_territories(
    customers: Sequence[Customer],
    count: int,
    iterations: int = 25,
    balance: float = 1.1,
    seed: int = 42,
) -> TerritoryResult:
    """Balanciertes k-Means: naechstes Gebiet, solange dessen Kapazitaet reicht."""
    geo = [c for c in customers if c.has_geo and c.active]
    if not geo or count < 1:
        return TerritoryResult({}, [], [], [])
    count = min(count, len(geo))
    rng = random.Random(seed)
    points: list[Point] = [(c.lat, c.lon) for c in geo]  # type: ignore[misc]
    centers = _kmeans_plus_plus(points, count, rng)
    total_load = sum(workload_minutes_per_year(c) for c in geo)
    capacity = total_load / count * balance

    assignment: dict[int, int] = {}
    loads = [0.0] * count
    counts = [0] * count
    for _ in range(iterations):
        loads = [0.0] * count
        counts = [0] * count
        assignment = {}
        order = sorted(
            geo,
            key=lambda c: -_regret((c.lat, c.lon), centers),  # type: ignore[arg-type]
        )
        for customer in order:
            point: Point = (customer.lat, customer.lon)  # type: ignore[assignment]
            load = workload_minutes_per_year(customer)
            ranked = sorted(range(count), key=lambda i: haversine_km(point, centers[i]))
            target = next((i for i in ranked if loads[i] + load <= capacity), ranked[0])
            assignment[customer.id] = target
            loads[target] += load
            counts[target] += 1
        new_centers = []
        for i in range(count):
            members = [
                (c.lat, c.lon) for c in geo if assignment.get(c.id) == i
            ]
            if members:
                new_centers.append(
                    (
                        sum(m[0] for m in members) / len(members),  # type: ignore[misc]
                        sum(m[1] for m in members) / len(members),  # type: ignore[misc]
                    )
                )
            else:
                new_centers.append(centers[i])
        shift = max(haversine_km(a, b) for a, b in zip(centers, new_centers))
        centers = new_centers  # type: ignore[assignment]
        if shift < 0.5:
            break
    return TerritoryResult(assignment, centers, loads, counts)


def _regret(point: Point, centers: Sequence[Point]) -> float:
    """Differenz zwischen bestem und zweitbestem Gebiet - grosse Werte zuerst."""
    distances = sorted(haversine_km(point, c) for c in centers)
    if len(distances) < 2:
        return math.inf
    return distances[1] - distances[0]

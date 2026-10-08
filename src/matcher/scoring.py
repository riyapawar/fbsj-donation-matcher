"""Weighted soft score. Every component is in [0, 1]; the total is the
weight-normalized sum, so changing one weight in the UI never needs the
others to be rebalanced by hand."""

from __future__ import annotations

from pydantic import BaseModel

from .geo import miles_between
from .schemas import Agency, Donation

DEFAULT_WEIGHTS: dict[str, float] = {
    "distance": 0.30,
    "strategic_priority": 0.20,
    "equity": 0.20,
    "delivery_burden": 0.15,
    "capacity_fit": 0.15,
}

# Tuning constants. Plain numbers so the sourcing team can argue with them.
MAX_MILES = 60.0          # at or beyond this, the distance component is 0
EQUITY_FULL_DAYS = 30     # this many days (or never) since last delivery scores 1
FIT_LBS_PER_PERSON = (1.0, 10.0)   # comfortable lbs-per-person band for one distribution
FIT_OVERSHOOT_LBS = 20.0  # beyond the band, score falls to 0 over this many extra lbs/person


class ScoreBreakdown(BaseModel):
    components: dict[str, float]    # raw 0..1 per factor
    contributions: dict[str, float]  # weight-normalized share of the total
    total: float
    miles: float
    days_since_delivery: int | None
    fbsj_must_deliver: bool
    lbs_per_person: float | None


def distance_score(miles: float) -> float:
    return max(0.0, 1.0 - miles / MAX_MILES)


def strategic_score(a: Agency) -> float:
    return 1.0 if a.strategic_priority_area else 0.0


def equity_score(days_since: int | None) -> float:
    if days_since is None:
        return 1.0
    return min(max(days_since, 0), EQUITY_FULL_DAYS) / EQUITY_FULL_DAYS


def fbsj_must_deliver(d: Donation, a: Agency) -> bool:
    return not d.donor_can_deliver and not a.has_truck


def delivery_burden_score(d: Donation, a: Agency) -> float:
    return 0.0 if fbsj_must_deliver(d, a) else 1.0


def capacity_fit_score(lbs_per_person: float | None) -> float:
    if lbs_per_person is None:
        return 0.0
    lo, hi = FIT_LBS_PER_PERSON
    if lbs_per_person < lo:
        return lbs_per_person / lo
    if lbs_per_person <= hi:
        return 1.0
    return max(0.0, 1.0 - (lbs_per_person - hi) / FIT_OVERSHOOT_LBS)


def score(d: Donation, a: Agency, weights: dict[str, float] | None = None) -> ScoreBreakdown:
    w = {**DEFAULT_WEIGHTS, **(weights or {})}
    unknown = set(w) - set(DEFAULT_WEIGHTS)
    if unknown:
        raise ValueError(f"Unknown weight(s): {sorted(unknown)}")
    if any(v < 0 for v in w.values()):
        raise ValueError("Weights must be non-negative")

    miles = miles_between(d.location_zip, a.zip)
    days_since = (
        (d.available_date - a.last_fbsj_delivery_date).days
        if a.last_fbsj_delivery_date else None
    )
    lpp = d.quantity_lbs / a.people_served_per_distribution if a.people_served_per_distribution else None

    components = {
        "distance": distance_score(miles),
        "strategic_priority": strategic_score(a),
        "equity": equity_score(days_since),
        "delivery_burden": delivery_burden_score(d, a),
        "capacity_fit": capacity_fit_score(lpp),
    }
    wsum = sum(w.values()) or 1.0
    contributions = {k: w[k] * components[k] / wsum for k in components}
    return ScoreBreakdown(
        components=components,
        contributions=contributions,
        total=sum(contributions.values()),
        miles=miles,
        days_since_delivery=days_since,
        fbsj_must_deliver=fbsj_must_deliver(d, a),
        lbs_per_person=lpp,
    )

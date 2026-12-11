"""Weighted soft score. Every component is in [0, 1]; the total is the
weight-normalized sum, so changing one weight in the UI never needs the
others to be rebalanced by hand."""

from __future__ import annotations

from pydantic import BaseModel

from .filters import days_since_delivery
from .geo import WAREHOUSE, Point, miles, zip_point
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
# FBSJ: agencies that pick up in personal vehicles take "half or less than half
# pallet quantities", not full pallets. A full pallet is roughly 2,000 lbs.
PERSONAL_VEHICLE_MAX_LBS = 1000.0


class ScoreBreakdown(BaseModel):
    components: dict[str, float]    # raw 0..1 per factor
    contributions: dict[str, float]  # weight-normalized share of the total
    total: float
    miles: float
    days_since_delivery: int | None
    fbsj_must_deliver: bool
    transport: str                   # who moves it: donor / agency truck / agency car / FBSJ
    warehouse_miles: float           # FBSJ warehouse to the agency
    lbs_per_person: float | None


def distance_score(miles: float) -> float:
    return max(0.0, 1.0 - miles / MAX_MILES)


def strategic_score(a: Agency) -> float:
    return 1.0 if a.strategic_priority_area else 0.0


def equity_score(days_since: int | None) -> float:
    if days_since is None:
        return 1.0
    return min(max(days_since, 0), EQUITY_FULL_DAYS) / EQUITY_FULL_DAYS


def agency_point(a: Agency) -> Point:
    """The agency's own map location when known (Partner Master), else its ZIP centroid."""
    if a.lat is not None and a.lon is not None:
        return (a.lat, a.lon)
    return zip_point(a.zip)


def fits_in_a_car(d: Donation) -> bool:
    return d.pallets <= 1 and d.quantity_lbs <= PERSONAL_VEHICLE_MAX_LBS


def transport(d: Donation, a: Agency) -> str:
    if d.donor_can_deliver:
        return "donor"
    if a.has_truck:
        return "agency truck"
    if a.has_personal_vehicle and fits_in_a_car(d):
        return "agency car"
    return "FBSJ"


def fbsj_must_deliver(d: Donation, a: Agency) -> bool:
    return transport(d, a) == "FBSJ"


def delivery_burden_score(d: Donation, a: Agency) -> float:
    """1 when the donor or the agency moves the food. When FBSJ has to deliver, at
    most 0.5, falling to 0 as the agency gets farther from the warehouse (a longer
    trip takes more of a truck's day)."""
    if not fbsj_must_deliver(d, a):
        return 1.0
    return 0.5 * max(0.0, 1.0 - miles(WAREHOUSE, agency_point(a)) / MAX_MILES)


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

    here = agency_point(a)
    dist = miles(zip_point(d.location_zip), here)
    days_since = days_since_delivery(d, a)
    lpp = d.quantity_lbs / a.people_served_per_distribution if a.people_served_per_distribution else None

    components = {
        "distance": distance_score(dist),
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
        miles=dist,
        days_since_delivery=days_since,
        fbsj_must_deliver=fbsj_must_deliver(d, a),
        transport=transport(d, a),
        warehouse_miles=miles(WAREHOUSE, here),
        lbs_per_person=lpp,
    )

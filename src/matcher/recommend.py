"""filter -> score -> top_k. Deterministic: same inputs, same ranking."""

from __future__ import annotations

from pathlib import Path

import pandas as pd
from pydantic import BaseModel

from .filters import Constraints, Rejection, apply_filters
from .schemas import Agency, Donation
from .scoring import DEFAULT_WEIGHTS, ScoreBreakdown, score


class RankedAgency(BaseModel):
    rank: int
    agency: Agency
    breakdown: ScoreBreakdown
    reason: str


class Recommendation(BaseModel):
    ranked: list[RankedAgency]
    excluded: list[Rejection]
    warnings: list[str]
    constraints: Constraints
    weights: dict[str, float]


def load_agencies(path: str | Path) -> list[Agency]:
    df = pd.read_csv(path, dtype={"zip": str, "agency_id": str})
    return [Agency.model_validate(row) for row in df.to_dict(orient="records")]


def reason_for(a: Agency, b: ScoreBreakdown) -> str:
    """One-line, template-built reason. The LLM may rephrase it, but this is
    the source of truth and the fallback when no API key is configured."""
    parts = [f"{b.miles:.0f} mi away"]
    if a.delivery_zone:
        parts.append(f"delivery zone {a.delivery_zone}")
    if a.strategic_priority_area:
        parts.append(f"{a.county} County strategic priority")
    if b.days_since_delivery is None:
        parts.append("no FBSJ delivery on record")
    elif b.days_since_delivery == 0:
        parts.append("FBSJ just delivered")
    else:
        parts.append(f"{b.days_since_delivery} days since last FBSJ delivery")
    if b.transport == "FBSJ":
        parts.append(f"FBSJ would have to deliver ({b.warehouse_miles:.0f} mi from the warehouse)")
    elif b.transport == "agency truck":
        parts.append("can pick up with its own truck")
    elif b.transport == "agency car":
        parts.append("can pick up by car (half a pallet or less)")
    if b.lbs_per_person is not None:
        parts.append(f"~{b.lbs_per_person:.1f} lbs per person served")
    return "; ".join(parts)


def donation_warnings(d: Donation) -> list[str]:
    w = []
    if d.condition == "damaged":
        w.append("Condition is 'damaged': warehouse ops should inspect before any agency match.")
    elif d.condition == "soft" and d.food_category == "produce":
        w.append("Produce is soft: confirm the agency can distribute within a day or two.")
    if d.perishable and not d.has_inspection_report:
        w.append("Perishable donation with no inspection report on file.")
    if d.perishable and d.shelf_life_days <= 1:
        w.append("Shelf life of 1 day or less: only same/next-day agencies remain.")
    return w


def recommend(
    donation: Donation,
    agencies: list[Agency],
    constraints: Constraints | None = None,
    weights: dict[str, float] | None = None,
    top_k: int = 5,
) -> Recommendation:
    c = constraints or Constraints()
    kept, rejected = apply_filters(donation, agencies, c)
    scored = [(a, score(donation, a, weights)) for a in kept]
    # Sort by score, then agency_id so ties never reorder between runs.
    scored.sort(key=lambda t: (-t[1].total, t[0].agency_id))
    ranked = [
        RankedAgency(rank=i + 1, agency=a, breakdown=b, reason=reason_for(a, b))
        for i, (a, b) in enumerate(scored[:top_k])
    ]
    warnings = donation_warnings(donation)
    if not ranked:
        warnings.append("No agency passed the hard filters. See the excluded list, or relax a constraint.")
    return Recommendation(
        ranked=ranked,
        excluded=rejected,
        warnings=warnings,
        constraints=c,
        weights={**DEFAULT_WEIGHTS, **(weights or {})},
    )

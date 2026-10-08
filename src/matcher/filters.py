"""Hard constraints. Each rule returns a rejection reason, or None if the agency
passes. apply_filters runs every rule and keeps all the reasons, so staff can
see everything that ruled an agency out, not just the first thing."""

from __future__ import annotations

from datetime import date, timedelta
from typing import Callable

from pydantic import BaseModel

from .schemas import WEEKDAYS, Agency, Donation


class Constraints(BaseModel):
    """Staff-adjustable filters layered on top of the built-in rules.
    The LLM edits these in response to requests like "skip anyone we
    delivered to this week"; it never touches the ranking itself."""

    skip_delivered_within_days: int | None = None
    require_refrigeration: bool = False
    require_loading_dock: bool = False
    require_truck: bool = False
    only_counties: list[str] = []
    exclude_agency_ids: list[str] = []


Rule = Callable[[Donation, Agency, Constraints], "str | None"]


def _window_weekdays(start: date, days: int) -> list[str]:
    """Weekday names from start through start+days, inclusive. Capped at a week."""
    n = min(days, 6) + 1
    return [WEEKDAYS[(start + timedelta(i)).weekday()] for i in range(n)]


def _fmt_days(days: list[str]) -> str:
    return ", ".join(days) if days else "no days listed"


# Built-in rules (from the FBSJ brief) ------------------------------------------


def open_before_shelf_life_ends(d: Donation, a: Agency, c: Constraints) -> str | None:
    window = _window_weekdays(d.available_date, d.shelf_life_days)
    if not set(window) & set(a.days_open):
        return (
            f"not open between {d.available_date:%a %b %d} and when the food expires "
            f"(open {_fmt_days(a.days_open)})"
        )
    return None


def distributes_before_spoilage(d: Donation, a: Agency, c: Constraints) -> str | None:
    # Perishables also have to reach neighbors before they spoil, not just reach
    # the pantry. The brief asks "when do they distribute?" for this reason.
    if not d.perishable:
        return None
    window = _window_weekdays(d.available_date, d.shelf_life_days)
    if not set(window) & set(a.distribution_days):
        return (
            f"no distribution day within the {d.shelf_life_days}-day shelf life "
            f"(distributes {_fmt_days(a.distribution_days)})"
        )
    return None


def refrigerated_capacity(d: Donation, a: Agency, c: Constraints) -> str | None:
    if not d.perishable:
        return None
    needed = max(d.pallets, 1)
    if a.refrigerated_storage_pallets < needed:
        have = a.refrigerated_storage_pallets
        return f"needs {needed} refrigerated pallet(s), has {have}" if have else "no refrigerated storage"
    return None


def dry_capacity(d: Donation, a: Agency, c: Constraints) -> str | None:
    if d.perishable or d.pallets == 0:
        return None
    if a.dry_storage_pallets < d.pallets:
        return f"needs {d.pallets} dry pallet(s), has {a.dry_storage_pallets}"
    return None


def can_unload_pallets(d: Donation, a: Agency, c: Constraints) -> str | None:
    if d.pallets == 0 or d.donor_has_liftgate:
        return None
    if not (a.has_loading_dock or a.has_liftgate):
        return "pallets need a loading dock or liftgate, and the donor truck has no liftgate"
    return None


def can_receive_54ft_trailer(d: Donation, a: Agency, c: Constraints) -> str | None:
    if d.requires_54ft_trailer and not a.has_loading_dock:
        return "a 54 ft trailer needs a loading dock"
    return None


def does_not_decline_category(d: Donation, a: Agency, c: Constraints) -> str | None:
    if d.food_category in a.declines_categories:
        return f"declines {d.food_category.replace('_', ' ')}"
    return None


# Staff-adjustable rules ----------------------------------------------------------


def not_recently_delivered(d: Donation, a: Agency, c: Constraints) -> str | None:
    n = c.skip_delivered_within_days
    if n is None or a.last_fbsj_delivery_date is None:
        return None
    since = (d.available_date - a.last_fbsj_delivery_date).days
    if 0 <= since <= n:
        return f"FBSJ delivered {since} day(s) ago (skipping anyone within {n})"
    return None


def staff_requirements(d: Donation, a: Agency, c: Constraints) -> str | None:
    if c.require_refrigeration and a.refrigerated_storage_pallets == 0:
        return "staff required refrigeration"
    if c.require_loading_dock and not a.has_loading_dock:
        return "staff required a loading dock"
    if c.require_truck and not a.has_truck:
        return "staff required the agency to have its own truck"
    return None


def county_and_exclusions(d: Donation, a: Agency, c: Constraints) -> str | None:
    if c.exclude_agency_ids and a.agency_id in c.exclude_agency_ids:
        return "excluded by staff"
    if c.only_counties and a.county.lower() not in {x.lower() for x in c.only_counties}:
        return f"in {a.county} County (staff limited to {', '.join(c.only_counties)})"
    return None


RULES: list[Rule] = [
    does_not_decline_category,
    open_before_shelf_life_ends,
    distributes_before_spoilage,
    refrigerated_capacity,
    dry_capacity,
    can_unload_pallets,
    can_receive_54ft_trailer,
    not_recently_delivered,
    staff_requirements,
    county_and_exclusions,
]


class Rejection(BaseModel):
    agency: Agency
    reasons: list[str]


def apply_filters(
    donation: Donation, agencies: list[Agency], constraints: Constraints | None = None
) -> tuple[list[Agency], list[Rejection]]:
    c = constraints or Constraints()
    kept: list[Agency] = []
    rejected: list[Rejection] = []
    for a in agencies:
        reasons = [r for rule in RULES if (r := rule(donation, a, c))]
        if reasons:
            rejected.append(Rejection(agency=a, reasons=reasons))
        else:
            kept.append(a)
    return kept, rejected

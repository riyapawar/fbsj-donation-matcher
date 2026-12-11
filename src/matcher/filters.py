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
    only_zones: list[str] = []  # FBSJ delivery zones, e.g. the zone a truck is already going to today
    exclude_agency_ids: list[str] = []


Rule = Callable[[Donation, Agency, Constraints], "str | None"]


# Schedules repeat at most monthly, so looking further ahead than this changes nothing.
WINDOW_CAP_DAYS = 35


def _window_dates(start: date, days: int) -> list[date]:
    """Dates from start through start+days, inclusive (capped at WINDOW_CAP_DAYS)."""
    return [start + timedelta(i) for i in range(min(days, WINDOW_CAP_DAYS) + 1)]


def day_tokens(x: date) -> set[str]:
    """Every schedule token that matches date x: "Sat", "Sat#3", and "Sat#L" if it's the last one."""
    wd = WEEKDAYS[x.weekday()]
    out = {wd, f"{wd}#{(x.day - 1) // 7 + 1}"}
    if (x + timedelta(7)).month != x.month:
        out.add(f"{wd}#L")
    return out


def _on(dates: list[date], days: list[str]) -> list[date]:
    wanted = set(days)
    return [x for x in dates if day_tokens(x) & wanted]


def days_since_delivery(d: Donation, a: Agency) -> int | None:
    """Days from the agency's last FBSJ delivery to the donation date. A delivery
    dated on or after the donation date counts as 0 (just delivered), never negative."""
    if a.last_fbsj_delivery_date is None:
        return None
    return max(0, (d.available_date - a.last_fbsj_delivery_date).days)


_ORDINAL = {"1": "1st", "2": "2nd", "3": "3rd", "4": "4th", "5": "5th", "L": "last"}


def fmt_day(token: str) -> str:
    wd, _, n = token.partition("#")
    return f"{_ORDINAL[n]} {wd}" if n else wd


def _fmt_days(days: list[str]) -> str:
    return ", ".join(fmt_day(d) for d in days) if days else "no days listed"


# Built-in rules (from the FBSJ brief) ------------------------------------------


def open_before_shelf_life_ends(d: Donation, a: Agency, c: Constraints) -> str | None:
    window = _window_dates(d.available_date, d.shelf_life_days)
    if not _on(window, a.days_open):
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
    window = _window_dates(d.available_date, d.shelf_life_days)
    distribution = _on(window, a.distribution_days)
    if not distribution:
        return (
            f"no distribution day within the {d.shelf_life_days}-day shelf life "
            f"(distributes {_fmt_days(a.distribution_days)})"
        )
    # The food has to arrive before it goes out: the pantry needs a distribution
    # day on or after the first day it can receive. (Never open in the window is
    # already its own reason, so don't repeat it here.)
    receive = _on(window, a.days_open)
    if receive and distribution[-1] < receive[0]:
        return (
            f"first day it can receive ({receive[0]:%a}) is after its last distribution "
            f"day ({distribution[-1]:%a}) within the {d.shelf_life_days}-day shelf life"
        )
    return None


def refrigerated_capacity(d: Donation, a: Agency, c: Constraints) -> str | None:
    if not d.perishable:
        return None
    have = a.refrigerated_storage_pallets
    if d.pallets == 0:  # cases: any fridge will do, household ones included
        return None if have or a.has_household_fridge else "no refrigerated storage"
    if have < d.pallets:
        if have:
            return f"needs {d.pallets} refrigerated pallet(s), has {have}"
        if a.has_household_fridge:
            return "only household fridges, no room for a pallet"
        return "no refrigerated storage"
    return None


def dry_capacity(d: Donation, a: Agency, c: Constraints) -> str | None:
    if d.perishable or d.pallets == 0:
        return None
    if a.dry_storage_pallets < d.pallets:
        return f"needs {d.pallets} dry pallet(s), has {a.dry_storage_pallets}"
    return None


def can_unload_pallets(d: Donation, a: Agency, c: Constraints) -> str | None:
    # Only when the donor's own truck brings the food: then a donor truck with no
    # liftgate needs a dock or liftgate at the agency. When FBSJ or the agency
    # moves it, the donor's truck never arrives, so this rule doesn't apply.
    if d.pallets == 0 or not d.donor_can_deliver or d.donor_has_liftgate:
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
    since = days_since_delivery(d, a)
    if n is None or since is None:
        return None
    if since <= n:
        return f"FBSJ delivered {since} day(s) ago (skipping anyone within {n})"
    return None


def staff_requirements(d: Donation, a: Agency, c: Constraints) -> str | None:
    if c.require_refrigeration and a.refrigerated_storage_pallets == 0 and not a.has_household_fridge:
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
    if c.only_zones and a.delivery_zone not in c.only_zones:
        where = f"in delivery zone {a.delivery_zone}" if a.delivery_zone else "no delivery zone listed"
        return f"{where} (staff limited to zone {', '.join(c.only_zones)})"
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

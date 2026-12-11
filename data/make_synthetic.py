"""Generate synthetic agencies.csv and past_donations.csv (fixed seed).

Sample data for demos and tests. FBSJ's real agency list is loaded by matcher/partner_master.py.
Agency names are made up; ZIPs and counties are real FBSJ service-area places.

past_donations.chosen_agency_id is picked by a *simulated staffer*, a deliberately
different heuristic from matcher.scoring (nearest feasible agency that can take
it without FBSJ delivering, with some Salem pushes and random noise). So hit@k on
this data checks the pipeline end to end; it does not measure real quality.

Run:  python data/make_synthetic.py
"""

from __future__ import annotations

import csv
import random
import sys
from datetime import date, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from matcher.filters import apply_filters  # noqa: E402
from matcher.geo import miles_between  # noqa: E402
from matcher.schemas import WEEKDAYS, Agency, Donation  # noqa: E402

rng = random.Random(221)

TOWNS = {
    "Camden": [("08102", "Camden"), ("08103", "Camden"), ("08104", "Camden"), ("08105", "East Camden"),
               ("08110", "Pennsauken"), ("08108", "Collingswood"), ("08030", "Gloucester City"),
               ("08021", "Lindenwold"), ("08009", "Berlin"), ("08081", "Sicklerville"), ("08012", "Blackwood")],
    "Gloucester": [("08096", "Woodbury"), ("08028", "Glassboro"), ("08066", "Paulsboro"),
                   ("08094", "Williamstown"), ("08312", "Clayton"), ("08085", "Swedesboro")],
    "Burlington": [("08046", "Willingboro"), ("08016", "Burlington"), ("08060", "Mount Holly"),
                   ("08015", "Browns Mills"), ("08054", "Mount Laurel"), ("08505", "Bordentown")],
    "Salem": [("08079", "Salem"), ("08069", "Penns Grove"), ("08070", "Pennsville"),
              ("08098", "Woodstown"), ("08318", "Elmer")],
}
KINDS = ["Community Pantry", "Soup Kitchen", "Church Food Ministry", "Family Resource Center", "Mobile Pantry"]
REF_DATE = date(2026, 11, 2)


def _days(k: int) -> list[str]:
    return sorted(rng.sample(WEEKDAYS, k), key=WEEKDAYS.index)


def make_agencies() -> list[dict]:
    rows = []
    i = 0
    for county, towns in TOWNS.items():
        for zip_, town in towns:
            i += 1
            open_days = _days(rng.choice([2, 3, 3, 4, 5]))
            big = rng.random() < 0.35
            fridge = rng.choice([0, 0, 1, 2]) + (rng.choice([2, 4]) if big else 0)
            declines = []
            if rng.random() < 0.25:
                declines.append("produce")  # the radishes-and-beets problem
            if fridge == 0 and rng.random() < 0.5:
                declines.append("dairy")
            last = REF_DATE - timedelta(days=rng.randint(1, 45)) if rng.random() < 0.9 else None
            rows.append(dict(
                agency_id=f"AG{i:03d}",
                name=f"{town} {rng.choice(KINDS)} (synthetic)",
                county=county,
                zip=zip_,
                days_open=";".join(open_days),
                distribution_days=";".join(rng.sample(open_days, max(1, len(open_days) // 2))),
                has_truck=big or rng.random() < 0.25,
                has_loading_dock=big or rng.random() < 0.15,
                has_liftgate=rng.random() < 0.3,
                refrigerated_storage_pallets=fridge,
                dry_storage_pallets=rng.choice([1, 2, 3, 4]) + (6 if big else 0),
                people_served_per_distribution=rng.choice([80, 150, 250, 400]) * (3 if big else 1),
                volunteers=rng.randint(4, 40),
                last_fbsj_delivery_date=last.isoformat() if last else "",
                deliveries_per_month=rng.randint(1, 8),
                accepts_categories="",
                declines_categories=";".join(declines),
                strategic_priority_area=county == "Salem",
            ))
    return rows


DONATION_TYPES = [
    # category, perishable, shelf_life range, lbs range, pallet range, reason
    ("produce", True, (2, 7), (800, 6000), (1, 4), "rejected load, did not meet retailer spec"),
    ("protein", True, (3, 10), (500, 3000), (1, 2), "overstock near sell-by"),
    ("dairy", True, (3, 12), (300, 2500), (0, 2), "short-dated"),
    ("shelf_stable", False, (90, 540), (500, 12000), (1, 8), "label misprint"),
    ("mixed", False, (30, 180), (200, 3000), (0, 3), "store reset"),
]
ALL_ZIPS = [z for towns in TOWNS.values() for z, _ in towns]


def make_donation() -> Donation:
    cat, per, sl, lbs, pal, reason = rng.choice(DONATION_TYPES)
    pallets = rng.randint(*pal)
    return Donation(
        location_zip=rng.choice(ALL_ZIPS),
        food_category=cat,
        perishable=per,
        shelf_life_days=rng.randint(*sl),
        quantity_lbs=round(rng.uniform(*lbs), -1),
        pallets=pallets,
        condition=rng.choices(["good", "soft", "damaged"], [0.8, 0.15, 0.05])[0] if cat == "produce" else "good",
        has_inspection_report=rng.random() < 0.6,
        requires_54ft_trailer=pallets >= 6 and rng.random() < 0.5,
        donor_has_liftgate=rng.random() < 0.5,
        donor_can_deliver=rng.random() < 0.4,
        available_date=REF_DATE + timedelta(days=rng.randint(0, 27)),
        reason_for_donation=reason,
    )


def simulated_staffer(d: Donation, agencies: list[Agency]) -> Agency | None:
    feasible, _ = apply_filters(d, agencies)
    if not feasible:
        return None
    if rng.random() < 0.15:
        return rng.choice(feasible)  # someone just called back first
    salem = [a for a in feasible if a.county == "Salem"]
    if salem and rng.random() < 0.3:
        return min(salem, key=lambda a: miles_between(d.location_zip, a.zip))

    def cost(a: Agency) -> float:
        miles = miles_between(d.location_zip, a.zip)
        must_deliver = not d.donor_can_deliver and not a.has_truck
        return miles + (15 if must_deliver else 0) + rng.uniform(0, 8)

    return min(feasible, key=cost)


def main() -> None:
    data = ROOT / "data"
    agency_rows = make_agencies()
    with open(data / "agencies.csv", "w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=list(agency_rows[0]))
        w.writeheader()
        w.writerows(agency_rows)
    agencies = [Agency.model_validate(r) for r in agency_rows]

    rows = []
    while len(rows) < 80:
        d = make_donation()
        chosen = simulated_staffer(d, agencies)
        if chosen is None:
            continue
        row = d.model_dump(mode="json")
        row["chosen_agency_id"] = chosen.agency_id
        rows.append(row)
    with open(data / "past_donations.csv", "w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)
    print(f"wrote {len(agency_rows)} agencies and {len(rows)} past donations")


if __name__ == "__main__":
    main()

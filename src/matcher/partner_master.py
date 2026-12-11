"""Load FBSJ's Partner Master spreadsheet (one row per member agency) as Agency records.

Only the columns in USE_COLUMNS are ever read. Contact names, phone numbers, emails
and street addresses are skipped at load time, so they never reach the matcher, the
AI, or the decision log.

The spreadsheet describes capacity in ranges ("1-2 Commercial", "3-5 pallets"), so a
few conversions are assumptions. They are the constants below, named so FBSJ staff
can check and change them:

- Refrigerated pallets: each commercial fridge holds about half a pallet and each
  walk-in about 3 pallets, using the middle of the listed range. Household fridges
  can take cases but not a pallet.
- Dry pallets: the largest lower bound among MixedPalletsHold, MixedPalletsJIT and
  Single-ItemBulkBins. Blank means none listed, which is treated as 0.
- Receiving days: ReceivingNotes when filled in, otherwise the distribution days
  (the days the pantry is known to be staffed).
- "People served" is the households served number (HHServe#), or the Size band.
- An agency has a truck if Transportation says it owns a van or box truck. Rented
  trucks don't count, since renting takes time.
"""

from __future__ import annotations

import math
import re
from collections import defaultdict
from typing import IO

import pandas as pd

from .geo import ZIP_CENTROIDS, add_zip_centroids
from .schemas import FOOD_CATEGORIES, WEEKDAYS, Agency

FRIDGE_PALLETS_PER_COMMERCIAL = 0.5
FRIDGE_PALLETS_PER_WALK_IN = 3
SIZE_HOUSEHOLDS = {"small": 75, "medium": 150, "large": 350, "extra large": 750, "2x large": 1000}
COUNTY_CODES = {"CA": "Camden", "BU": "Burlington", "GL": "Gloucester", "SA": "Salem"}
STRATEGIC_COUNTIES = {"Salem"}
# FBSJ's six transportation delivery zones (from the Operations zone schedule).
ZONES = {
    "1": "Camden City, Burlington City",
    "2": "Camden County (not Camden City)",
    "3": "Gloucester County, Williamstown, Paulsboro",
    "4": "Mt. Holly, Browns Mills, Pemberton",
    "5": "Rest of Burlington County",
    "6": "Salem County, Logan Township",
}

# Columns the loader reads. Everything else, including every contact column, is skipped.
USE_COLUMNS = {
    "AgencyRef#", "PartnerName", "PartnerType", "CurrentStatus", "Size", "City", "ZipCode",
    "County", "CountyFullName", "DeliveryZone", "ReceivingNotes", "DistroDays",
    "Refrigeration", "Transporation", "Transportation", "Vehicle Specs",
    "MixedPalletsHold", "MixedPalletsJIT", "Single-ItemBulkBins", "Latitude", "Longitude",
}


def _wanted(col: str) -> bool:
    col = str(col).strip()
    return col in USE_COLUMNS or col.endswith("HHServe#")


# --- schedules ----------------------------------------------------------------------

_DAY_WORDS = {
    "M": "Mon", "MON": "Mon", "MONDAY": "Mon",
    "TU": "Tue", "TUE": "Tue", "TUES": "Tue", "TUESDAY": "Tue",
    "W": "Wed", "WED": "Wed", "WEDNESDAY": "Wed",
    "TH": "Thu", "THU": "Thu", "THUR": "Thu", "THURS": "Thu", "THURSDAY": "Thu",
    "F": "Fri", "FRI": "Fri", "FRIDAY": "Fri",
    "SA": "Sat", "SAT": "Sat", "SATURDAY": "Sat",
    "SU": "Sun", "SUN": "Sun", "SUNDAY": "Sun",
}
_ORDINAL = re.compile(r"^([1-5])(ST|ND|RD|TH)$")
_TIME = re.compile(r"\d{1,2}(:\d{2})?\s*(AM|PM)")


def parse_days(text) -> list[str]:
    """FBSJ schedule text -> day tokens. "2nd TH;4th TH" -> ["Thu#2", "Thu#4"],
    "M-F 9AM-5PM" -> Mon..Fri, "1st and 3rd TU" -> ["Tue#1", "Tue#3"], "Last SA" -> ["Sat#L"].
    Words it doesn't know ("mornings", "ad hoc", "alternating") are ignored."""
    if not isinstance(text, str):
        return []
    # Times become separators, so the dash in "TU 11AM-2PM, F" isn't read as "TU-F".
    words = re.findall(r"[A-Z0-9]+|[-;,]", _TIME.sub(" ; ", text.upper()))
    out: list[str] = []
    pending: list[str] = []
    prev_day: str | None = None
    for i, w in enumerate(words):
        if m := _ORDINAL.match(w):
            pending.append(m.group(1))
        elif w == "LAST":
            pending.append("L")
        elif w in _DAY_WORDS:
            day = _DAY_WORDS[w]
            if prev_day and i >= 2 and words[i - 1] == "-" and words[i - 2] in _DAY_WORDS and not pending:
                a, b = WEEKDAYS.index(prev_day), WEEKDAYS.index(day)
                out += [WEEKDAYS[k] for k in range(a + 1, b + 1)]  # "M-F": Mon is already in
            elif pending:
                out += [f"{day}#{n}" for n in pending]
            else:
                out.append(day)
            pending, prev_day = [], day
    return list(dict.fromkeys(out))  # de-duplicate, keep order


# --- capacity -------------------------------------------------------------------------

_RANGE = re.compile(r"(>)?\s*(\d+)(?:\s*-\s*(\d+))?")


def _range(text: str, mid: bool) -> float | None:
    """'1-2 pallets' -> 1 (low) or 1.5 (mid); '>5' -> 6; '1 Walk-in' -> 1."""
    m = _RANGE.search(text)
    if not m:
        return None
    lo = int(m.group(2)) + (1 if m.group(1) else 0)
    hi = int(m.group(3)) if m.group(3) else lo
    return (lo + hi) / 2 if mid else lo


def fridge(text) -> tuple[int, bool]:
    """Refrigeration column -> (refrigerated pallets, has a household fridge)."""
    if not isinstance(text, str):
        return 0, False
    pallets, household = 0.0, False
    for part in text.split(";"):
        part = part.strip()
        n = _range(part, mid=True) or 0
        low = part.lower()
        if "walk" in low:
            pallets += n * FRIDGE_PALLETS_PER_WALK_IN
        elif "commercial" in low:
            pallets += n * FRIDGE_PALLETS_PER_COMMERCIAL
        elif "hh" in low or "household" in low:
            household = household or n > 0
    return math.floor(pallets + 0.5), household


def dry_pallets(*cells) -> int:
    lows = [_range(c, mid=False) for c in cells if isinstance(c, str)]
    return int(max([x for x in lows if x is not None], default=0))


# --- rows -------------------------------------------------------------------------------


def _s(v) -> str:
    return "" if v is None or (isinstance(v, float) and math.isnan(v)) else str(v).strip()


def _f(v) -> float | None:
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    return None if math.isnan(x) else x


def agency_from_row(r: dict) -> Agency:
    ref = _s(r.get("AgencyRef#"))
    ptype = _s(r.get("PartnerType")) or "Agency"
    city = _s(r.get("City"))
    county = _s(r.get("CountyFullName")) or COUNTY_CODES.get(_s(r.get("County")).upper(), "")
    transport = (_s(r.get("Transporation")) or _s(r.get("Transportation"))).lower()
    specs = _s(r.get("Vehicle Specs")).lower()
    hh_col = next((k for k in r if str(k).strip().endswith("HHServe#")), None)
    households = _f(r.get(hh_col)) if hh_col else None
    if households is None:
        households = SIZE_HOUSEHOLDS.get(_s(r.get("Size")).lower(), 0)
    distribution = parse_days(r.get("DistroDays"))
    receiving = parse_days(r.get("ReceivingNotes")) or distribution
    fridge_pallets, household_fridge = fridge(r.get("Refrigeration"))
    zone = _f(r.get("DeliveryZone"))
    zip_code = _s(r.get("ZipCode")).split("-")[0].split(".")[0].zfill(5)
    return Agency(
        agency_id=ref,
        name=_s(r.get("PartnerName")) or f"{ptype} {ref}, {city}".strip(", "),
        county=county,
        zip=zip_code,
        days_open=receiving,
        distribution_days=distribution,
        has_truck="own" in transport,
        has_personal_vehicle="personal" in transport,
        has_loading_dock="dock" in specs,
        has_liftgate="lift" in specs,
        refrigerated_storage_pallets=fridge_pallets,
        has_household_fridge=household_fridge,
        dry_storage_pallets=dry_pallets(r.get("MixedPalletsHold"), r.get("MixedPalletsJIT"),
                                        r.get("Single-ItemBulkBins")),
        people_served_per_distribution=int(households),
        volunteers=0,
        declines_categories=list(FOOD_CATEGORIES) if "pet" in ptype.lower() else [],
        strategic_priority_area=county in STRATEGIC_COUNTIES,
        lat=_f(r.get("Latitude")),
        lon=_f(r.get("Longitude")),
        delivery_zone=str(int(zone)) if zone is not None else None,
    )


def agencies_from_frame(df: pd.DataFrame) -> tuple[list[Agency], list[str]]:
    """Rows -> agencies. Skips closed agencies and rows that can't be read, and says why."""
    df = df[[c for c in df.columns if _wanted(c)]]
    df.columns = [str(c).strip() for c in df.columns]
    agencies: list[Agency] = []
    notes: list[str] = []
    for r in df.to_dict(orient="records"):
        ref = _s(r.get("AgencyRef#"))
        if not ref:
            continue
        status = _s(r.get("CurrentStatus"))
        if status and status.lower() != "open":
            notes.append(f"{ref}: skipped, status is {status}")
            continue
        try:
            a = agency_from_row(r)
        except ValueError as e:
            notes.append(f"{ref}: skipped, {str(e).splitlines()[0]}")
            continue
        if not a.distribution_days:
            notes.append(f"{ref}: no distribution days listed, so it can't pass the schedule rules")
        agencies.append(a)
    return agencies, notes


def zip_centroids_from(agencies: list[Agency]) -> dict[str, tuple[float, float]]:
    """Average agency location per ZIP, for donation ZIPs the built-in table lacks."""
    pts: dict[str, list[tuple[float, float]]] = defaultdict(list)
    for a in agencies:
        if a.lat is not None and a.lon is not None:
            pts[a.zip].append((a.lat, a.lon))
    return {z: (sum(p[0] for p in v) / len(v), sum(p[1] for p in v) / len(v)) for z, v in pts.items()}


def locate(agencies: list[Agency]) -> tuple[list[Agency], list[str]]:
    """Teach the distance code every agency ZIP (so donations from those ZIPs work too),
    then drop any agency that has neither a map location nor a known ZIP."""
    add_zip_centroids(zip_centroids_from(agencies))
    kept, notes = [], []
    for a in agencies:
        if (a.lat is None or a.lon is None) and a.zip not in ZIP_CENTROIDS:
            notes.append(f"{a.agency_id}: skipped, no map location and ZIP {a.zip} is not in the distance table")
        else:
            kept.append(a)
    return kept, notes


def load_partner_master(source: str | IO[bytes]) -> tuple[list[Agency], list[str]]:
    """Read the first sheet of a Partner Master .xlsx (a path or an uploaded file)."""
    df = pd.read_excel(source, sheet_name=0, usecols=_wanted, dtype=object)
    agencies, notes = agencies_from_frame(df)
    agencies, more = locate(agencies)
    return agencies, notes + more

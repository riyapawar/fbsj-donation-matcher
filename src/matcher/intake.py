"""Turning form state and parsed text into a Donation. Shared by the full
view and the phone quick-entry view, so both validate the same way."""

from __future__ import annotations

from datetime import date
from typing import Callable, Iterable, Mapping

from .geo import ZIP_CENTROIDS
from .schemas import Donation

FREE_TEXT_FIELDS = ("notes", "reason_for_donation")
_CASTS = {"quantity_lbs": float, "pallets": int, "shelf_life_days": int}


def form_values_from_parse(found: Mapping, prefix: str, fields: Iterable[str] | None = None) -> dict:
    """Map llm.parse_donation output onto widget keys (`prefix` + field name).
    The LLM returns dates as ISO strings; date widgets need date objects, and an
    unreadable date is dropped rather than crashing the widget. `fields` limits
    the result to the fields a view actually shows."""
    keep = set(fields) if fields is not None else None
    out = {}
    for k, v in found.items():
        if keep is not None and k not in keep:
            continue
        if k == "available_date":
            try:
                v = v if isinstance(v, date) else date.fromisoformat(str(v))
            except ValueError:
                continue
        out[f"{prefix}{k}"] = _CASTS.get(k, lambda x: x)(v)
    return out


def donation_from_form(state: Mapping, prefix: str, scrub: Callable[[str], str]) -> Donation:
    """Build and validate a Donation from widget state. Blank fields fall back to
    the schema defaults; free-text fields are scrubbed of contact details.
    Raises pydantic.ValidationError, or ValueError for a ZIP outside the service area."""
    fields = {k: state.get(f"{prefix}{k}") for k in Donation.model_fields}
    fields = {k: v for k, v in fields.items() if v not in (None, "")}
    for k in FREE_TEXT_FIELDS:
        if k in fields:
            fields[k] = scrub(fields[k])
    d = Donation.model_validate(fields)
    if d.location_zip not in ZIP_CENTROIDS:
        raise ValueError(f"ZIP {d.location_zip} isn't in the service-area table (matcher/geo.py).")
    return d


def is_phone(user_agent: str | None) -> bool:
    """Phones send "Mobi" in the User-Agent (iPhone, Android phones); tablets
    and desktops don't, so they keep the full view."""
    return bool(user_agent) and "Mobi" in user_agent

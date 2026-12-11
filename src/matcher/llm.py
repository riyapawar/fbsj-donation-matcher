"""The only three things the LLM does:

1. parse_donation: free-text description -> partial Donation fields
2. explain_picks: rephrase the already-ranked picks into plain English
3. interpret_adjustment: staff request -> changes to Constraints / weights

It never ranks. Responses use structured outputs (a JSON schema the API
enforces), every result goes back through validation here, and
explain_picks falls back to the template reasons if anything looks off.
Emails and phone numbers are scrubbed before any text leaves the machine.
"""

from __future__ import annotations

import json
import os
import re
from datetime import date
from typing import Any

from pydantic import ValidationError

from .filters import Constraints
from .recommend import Recommendation
from .schemas import FOOD_CATEGORIES, Agency, Donation
from .scoring import DEFAULT_WEIGHTS

DEFAULT_MODEL = "claude-sonnet-5-5"

_EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")
_PHONE = re.compile(r"(?:\+?1[\s.-]?)?\(?\d{3}\)?[\s.-]?\d{3}[\s.-]?\d{4}\b")


def scrub(text: str) -> str:
    """Remove emails and phone numbers. Names can't be reliably detected,
    so the UI also tells staff not to type them."""
    return _PHONE.sub("[phone removed]", _EMAIL.sub("[email removed]", text))


def get_client():
    from anthropic import Anthropic
    from dotenv import load_dotenv

    load_dotenv()
    if not os.environ.get("ANTHROPIC_API_KEY"):
        return None
    return Anthropic()


def _model() -> str:
    return os.environ.get("MATCHER_MODEL") or DEFAULT_MODEL


def _call_json(client, system: str, user: str, schema: dict, max_tokens: int = 4096) -> dict:
    """One request whose reply is JSON matching `schema` (structured outputs).
    Effort is low: these are small extraction tasks, not hard reasoning."""
    resp = client.messages.create(
        model=_model(),
        max_tokens=max_tokens,
        system=system,
        output_config={"effort": "low", "format": {"type": "json_schema", "schema": schema}},
        messages=[{"role": "user", "content": user}],
    )
    if resp.stop_reason == "refusal":
        raise RuntimeError("Model declined the request")
    if resp.stop_reason == "max_tokens":
        raise RuntimeError("Model response was cut off")
    text = "".join(b.text for b in resp.content if getattr(b, "type", None) == "text")
    return json.loads(text)


def _nullable(t: str, **extra) -> dict:
    return {"type": [t, "null"], **extra}


def _nullable_enum(values) -> dict:
    return {"anyOf": [{"type": "string", "enum": list(values)}, {"type": "null"}]}


def _object(properties: dict) -> dict:
    # Structured outputs: every property listed as required, nothing extra
    # allowed. "Not stated" / "no change" is expressed as null.
    return {
        "type": "object",
        "properties": properties,
        "required": list(properties),
        "additionalProperties": False,
    }


# 1. Parse ----------------------------------------------------------------------

PARSE_SCHEMA = _object({
    "location_zip": _nullable("string", description="5-digit ZIP where the food is"),
    "food_category": _nullable_enum(FOOD_CATEGORIES),
    "perishable": _nullable("boolean"),
    "shelf_life_days": _nullable("integer", description="Days until it must be distributed"),
    "quantity_lbs": _nullable("number", description="Total weight in pounds"),
    "pallets": _nullable("integer"),
    "condition": _nullable_enum(["good", "soft", "damaged"]),
    "has_inspection_report": _nullable("boolean"),
    "requires_54ft_trailer": _nullable("boolean"),
    "donor_has_liftgate": _nullable("boolean"),
    "donor_can_deliver": _nullable("boolean"),
    "available_date": _nullable("string", description="YYYY-MM-DD"),
    "reason_for_donation": _nullable("string"),
    "notes": _nullable("string", description="Other logistics details. Never names or contact info."),
})

PARSE_SYSTEM = (
    "You extract logistics fields from a food bank staffer's description of an incoming donation. "
    "Only record what is stated or directly implied (e.g. 'fresh chicken' is protein and perishable). "
    "Use null for anything not stated. Do not guess numbers. Convert relative dates using today's date. "
    "Never put people's names, phone numbers, or emails in any field."
)


def parse_donation(text: str, client, today: date | None = None) -> tuple[dict[str, Any], list[str]]:
    """Returns (fields that were found, names of required fields still missing).
    The UI shows the result in an editable form; staff confirm before matching."""
    today = today or date.today()
    raw = _call_json(
        client, PARSE_SYSTEM, f"Today is {today:%A %Y-%m-%d}.\n\nDonation:\n{scrub(text)}", PARSE_SCHEMA
    )
    found = {k: v for k, v in raw.items() if k in Donation.model_fields and v is not None}
    for k in ("notes", "reason_for_donation"):
        if k in found:
            found[k] = scrub(found[k])
    required = [k for k, f in Donation.model_fields.items() if f.is_required()]
    missing = [k for k in required if k not in found]
    return found, missing


# 2. Explain --------------------------------------------------------------------

EXPLAIN_SCHEMA = _object({
    "reasons": {
        "type": "array",
        "items": _object({"agency_id": {"type": "string"}, "reason": {"type": "string"}}),
    }
})

EXPLAIN_SYSTEM = (
    "You write short reasons for a food bank sourcing team. The ranking is already decided by a "
    "scoring formula; do not change or second-guess the order. For each agency write one sentence "
    "(under 30 words) using only the facts provided, leading with what most helped its score. "
    "No numbers that aren't in the facts."
)


def explain_picks(rec: Recommendation, donation: Donation, client) -> dict[str, str]:
    """agency_id -> sentence. Falls back to the template reasons on any problem."""
    fallback = {r.agency.agency_id: r.reason for r in rec.ranked}
    if not rec.ranked or client is None:
        return fallback
    facts = {
        "donation": donation.model_dump(mode="json", exclude={"notes", "reason_for_donation"}),
        "weights": rec.weights,
        "picks": [
            {
                "rank": r.rank,
                "agency_id": r.agency.agency_id,
                "name": r.agency.name,
                "county": r.agency.county,
                "score": round(r.breakdown.total, 3),
                "contributions": {k: round(v, 3) for k, v in r.breakdown.contributions.items()},
                "facts": r.reason,
            }
            for r in rec.ranked
        ],
    }
    try:
        out = _call_json(client, EXPLAIN_SYSTEM, json.dumps(facts), EXPLAIN_SCHEMA)
        reasons = {x["agency_id"]: x["reason"].strip() for x in out["reasons"]}
    except Exception:
        return fallback
    if set(reasons) != set(fallback) or not all(reasons.values()):
        return fallback
    return reasons


# 3. Adjust ---------------------------------------------------------------------

WEIGHT_MEANINGS = {
    "distance": "Favor agencies close to the donation",
    "strategic_priority": "Favor FBSJ's strategic priority area (currently Salem County)",
    "equity": "Favor agencies that haven't had an FBSJ delivery in a while",
    "delivery_burden": "Avoid FBSJ having to truck it (no donor delivery, no agency truck, too big for a car), more so far from the warehouse",
    "capacity_fit": "Favor agencies whose people-served matches the donation size",
}

ADJUST_SCHEMA = _object({
    "skip_delivered_within_days": _nullable(
        "integer", description="Exclude agencies FBSJ delivered to within N days ('this week' = 7). -1 clears it. null = no change."),
    "require_refrigeration": _nullable("boolean", description="null = no change"),
    "require_loading_dock": _nullable("boolean", description="null = no change"),
    "require_truck": _nullable("boolean", description="null = no change"),
    "only_counties": {"type": ["array", "null"], "items": {"type": "string"},
                      "description": "Full replacement list; [] clears it; null = no change."},
    "only_zones": {"type": ["array", "null"], "items": {"type": "string"},
                   "description": "FBSJ delivery zones '1'-'6' to limit to (e.g. where a truck already goes today); "
                                  "full replacement list; [] clears it; null = no change."},
    "exclude_agency_ids": {"type": ["array", "null"], "items": {"type": "string"},
                           "description": "Full replacement list of excluded agency ids; null = no change."},
    "weights": _object({k: _nullable("number", description=f"{WEIGHT_MEANINGS[k]}. New weight >= 0; null = no change")
                        for k in DEFAULT_WEIGHTS}),
    "top_k": _nullable("integer", description="How many agencies to show, 1-10; null = no change"),
    "summary": {"type": "string", "description": "One short sentence: what you changed."},
    "unsupported": _nullable("string", description="If part of the request can't be expressed with these controls, say what."),
})

ADJUST_SYSTEM = (
    "You translate a food bank staffer's request into changes to a matching tool's filters and weights. "
    "You cannot rank agencies yourself, only change the controls. Use null for anything that should "
    "not change. Weights are relative (they get normalized), so 'prioritize X more' means raise X, "
    "e.g. double it. If the request can't be expressed with the controls, change nothing and explain "
    "in 'unsupported'."
)


def interpret_adjustment(
    request: str,
    constraints: Constraints,
    weights: dict[str, float],
    top_k: int,
    agencies: list[Agency],
    client,
    share_agencies: bool = True,
) -> tuple[Constraints, dict[str, float], int, str]:
    """Returns new (constraints, weights, top_k, message). Raises ValueError if
    the model's changes don't validate, so the UI can say so and keep the old state.

    share_agencies=False (FBSJ's real agency list: its data may not go to an outside AI)
    sends only the county names and zone numbers, never agency ids or names, and
    ignores any agency exclusions in the reply."""
    if share_agencies:
        context = {
            "current_constraints": constraints.model_dump(),
            "agencies": [{"agency_id": a.agency_id, "name": a.name, "county": a.county, "zone": a.delivery_zone}
                         for a in agencies],
        }
    else:
        context = {
            "current_constraints": constraints.model_dump(exclude={"exclude_agency_ids"}),
            "counties": sorted({a.county for a in agencies}),
            "zones": sorted({a.delivery_zone for a in agencies if a.delivery_zone}),
            "note": "Agency names and ids are not shared. To exclude a specific agency, staff use its "
                    "Exclude button; leave exclude_agency_ids null.",
        }
    context |= {
        "current_weights": weights,
        "weight_meanings": WEIGHT_MEANINGS,
        "current_top_k": top_k,
        "request": scrub(request),
    }
    out = _call_json(client, ADJUST_SYSTEM, json.dumps(context), ADJUST_SCHEMA)

    patch = {k: out[k] for k in Constraints.model_fields if out.get(k) is not None}
    ignored_exclusion = False
    if not share_agencies and "exclude_agency_ids" in patch:
        ignored_exclusion = patch.pop("exclude_agency_ids") != constraints.exclude_agency_ids
    if "skip_delivered_within_days" in patch and patch["skip_delivered_within_days"] < 0:
        patch["skip_delivered_within_days"] = None
    known_ids = {a.agency_id for a in agencies}
    if "exclude_agency_ids" in patch:
        bad = set(patch["exclude_agency_ids"]) - known_ids
        if bad:
            raise ValueError(f"Unknown agency id(s): {sorted(bad)}")
    try:
        new_constraints = Constraints.model_validate({**constraints.model_dump(), **patch})
    except ValidationError as e:
        raise ValueError(str(e)) from None

    new_weights = dict(weights)
    for k, v in (out.get("weights") or {}).items():
        if v is None:
            continue
        if k not in DEFAULT_WEIGHTS or not isinstance(v, (int, float)) or v < 0:
            raise ValueError(f"Bad weight {k}={v!r}")
        new_weights[k] = float(v)
    if sum(new_weights.values()) <= 0:
        raise ValueError("All weights would be zero")

    new_top_k = out.get("top_k") or top_k
    if not 1 <= int(new_top_k) <= 10:
        raise ValueError(f"top_k {new_top_k} out of range")
    message = (out.get("summary") or "").strip()
    if out.get("unsupported"):
        message = f"{message} (Couldn't do: {out['unsupported']})".strip()
    if ignored_exclusion:
        message = f"{message} (To exclude a specific agency, use its Exclude button.)".strip()
    return new_constraints, new_weights, int(new_top_k), message

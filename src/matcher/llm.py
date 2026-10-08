"""The only three things the LLM does:

1. parse_donation: free-text description -> partial Donation fields
2. explain_picks: rephrase the already-ranked picks into plain English
3. interpret_adjustment: staff request -> changes to Constraints / weights

It never ranks. Every output goes back through pydantic validation, and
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


def _call_tool(client, system: str, user: str, tool: dict, max_tokens: int = 1024) -> dict:
    resp = client.messages.create(
        model=_model(),
        max_tokens=max_tokens,
        system=system,
        tools=[tool],
        tool_choice={"type": "tool", "name": tool["name"]},
        messages=[{"role": "user", "content": user}],
    )
    for block in resp.content:
        if getattr(block, "type", None) == "tool_use":
            return dict(block.input)
    raise RuntimeError("Model did not call the tool")


# 1. Parse ----------------------------------------------------------------------

def _nullable(t: str, **extra) -> dict:
    return {"type": [t, "null"], **extra}


PARSE_TOOL = {
    "name": "record_donation",
    "description": "Record the logistics fields of a food donation. Use null for anything not stated.",
    "input_schema": {
        "type": "object",
        "properties": {
            "location_zip": _nullable("string", description="5-digit ZIP where the food is"),
            "food_category": {"type": ["string", "null"], "enum": [*FOOD_CATEGORIES, None]},
            "perishable": _nullable("boolean"),
            "shelf_life_days": _nullable("integer", description="Days until it must be distributed"),
            "quantity_lbs": _nullable("number", description="Total weight in pounds"),
            "pallets": _nullable("integer"),
            "condition": {"type": ["string", "null"], "enum": ["good", "soft", "damaged", None]},
            "has_inspection_report": _nullable("boolean"),
            "requires_54ft_trailer": _nullable("boolean"),
            "donor_has_liftgate": _nullable("boolean"),
            "donor_can_deliver": _nullable("boolean"),
            "available_date": _nullable("string", description="YYYY-MM-DD"),
            "reason_for_donation": _nullable("string"),
            "notes": _nullable("string", description="Other logistics details. Never names or contact info."),
        },
        "required": list(Donation.model_fields),
    },
}

PARSE_SYSTEM = (
    "You extract logistics fields from a food bank staffer's description of an incoming donation. "
    "Only record what is stated or directly implied (e.g. 'fresh chicken' is protein and perishable). "
    "Do not guess numbers. Convert relative dates using today's date. "
    "Never put people's names, phone numbers, or emails in any field."
)


def parse_donation(text: str, client, today: date | None = None) -> tuple[dict[str, Any], list[str]]:
    """Returns (fields that were found, names of required fields still missing).
    The UI shows the result in an editable form; staff confirm before matching."""
    today = today or date.today()
    raw = _call_tool(
        client, PARSE_SYSTEM, f"Today is {today:%A %Y-%m-%d}.\n\nDonation:\n{scrub(text)}", PARSE_TOOL
    )
    found = {k: v for k, v in raw.items() if k in Donation.model_fields and v is not None}
    for k in ("notes", "reason_for_donation"):
        if k in found:
            found[k] = scrub(found[k])
    required = [k for k, f in Donation.model_fields.items() if f.is_required()]
    missing = [k for k in required if k not in found]
    return found, missing


# 2. Explain --------------------------------------------------------------------

EXPLAIN_TOOL = {
    "name": "write_reasons",
    "description": "One plain-English sentence per agency explaining why it was recommended.",
    "input_schema": {
        "type": "object",
        "properties": {
            "reasons": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {"agency_id": {"type": "string"}, "reason": {"type": "string"}},
                    "required": ["agency_id", "reason"],
                },
            }
        },
        "required": ["reasons"],
    },
}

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
        out = _call_tool(client, EXPLAIN_SYSTEM, json.dumps(facts), EXPLAIN_TOOL)
        reasons = {x["agency_id"]: x["reason"].strip() for x in out["reasons"]}
    except Exception:
        return fallback
    if set(reasons) != set(fallback) or not all(reasons.values()):
        return fallback
    return reasons


# 3. Adjust ---------------------------------------------------------------------

ADJUST_TOOL = {
    "name": "adjust_matching",
    "description": "Change filters and/or weights in response to the staffer's request. Omit anything that should not change.",
    "input_schema": {
        "type": "object",
        "properties": {
            "skip_delivered_within_days": _nullable("integer", description="Exclude agencies FBSJ delivered to within N days. 'this week' = 7. Use -1 to clear."),
            "require_refrigeration": {"type": "boolean"},
            "require_loading_dock": {"type": "boolean"},
            "require_truck": {"type": "boolean"},
            "only_counties": {"type": "array", "items": {"type": "string"}, "description": "Empty list clears it."},
            "exclude_agency_ids": {"type": "array", "items": {"type": "string"}, "description": "Full replacement list of excluded agency ids."},
            "weights": {
                "type": "object",
                "properties": {k: {"type": "number", "minimum": 0} for k in DEFAULT_WEIGHTS},
                "description": "Only the weights to change. Current values are given.",
            },
            "top_k": {"type": "integer", "minimum": 1, "maximum": 10},
            "summary": {"type": "string", "description": "One short sentence: what you changed."},
            "unsupported": _nullable("string", description="If part of the request can't be expressed with these controls, say what."),
        },
        "required": ["summary"],
    },
}

ADJUST_SYSTEM = (
    "You translate a food bank staffer's request into changes to a matching tool's filters and weights. "
    "You cannot rank agencies yourself, only change the controls. Weights are relative "
    "(they get normalized), so 'prioritize X more' means raise X, e.g. double it. "
    "If the request can't be expressed with the controls, change nothing and explain in 'unsupported'."
)


def interpret_adjustment(
    request: str,
    constraints: Constraints,
    weights: dict[str, float],
    top_k: int,
    agencies: list[Agency],
    client,
) -> tuple[Constraints, dict[str, float], int, str]:
    """Returns new (constraints, weights, top_k, message). Raises ValueError if
    the model's changes don't validate, so the UI can say so and keep the old state."""
    context = {
        "current_constraints": constraints.model_dump(),
        "current_weights": weights,
        "current_top_k": top_k,
        "agencies": [{"agency_id": a.agency_id, "name": a.name, "county": a.county} for a in agencies],
        "request": scrub(request),
    }
    out = _call_tool(client, ADJUST_SYSTEM, json.dumps(context), ADJUST_TOOL)

    patch = {k: out[k] for k in Constraints.model_fields if k in out}
    if patch.get("skip_delivered_within_days") is not None and patch["skip_delivered_within_days"] < 0:
        patch["skip_delivered_within_days"] = None
    known_ids = {a.agency_id for a in agencies}
    if "exclude_agency_ids" in patch:
        bad = set(patch["exclude_agency_ids"]) - known_ids
        if bad:
            raise ValueError(f"Unknown agency id(s): {sorted(bad)}")
    try:
        new_constraints = constraints.model_copy(update=patch)
        Constraints.model_validate(new_constraints.model_dump())
    except ValidationError as e:
        raise ValueError(str(e)) from None

    new_weights = dict(weights)
    for k, v in (out.get("weights") or {}).items():
        if k not in DEFAULT_WEIGHTS or not isinstance(v, (int, float)) or v < 0:
            raise ValueError(f"Bad weight {k}={v!r}")
        new_weights[k] = float(v)
    if sum(new_weights.values()) <= 0:
        raise ValueError("All weights would be zero")

    new_top_k = int(out.get("top_k") or top_k)
    message = out.get("summary", "").strip()
    if out.get("unsupported"):
        message = f"{message} (Couldn't do: {out['unsupported']})".strip()
    return new_constraints, new_weights, new_top_k, message

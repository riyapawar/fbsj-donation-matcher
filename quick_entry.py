"""Phone quick-entry view.

Operations staff are often away from their computers when an offer comes in
(site visit notes). This view is the minimum to log a donation from a phone and
see where it could go: a short stacked form, the top 3 with one-line reasons,
what got ruled out, and one tap to record where it went. It uses the default
matching settings; "Open in full view" carries the donation over to adjust.

Opened with ?view=quick, and by default on phones. ?view=full forces the full view.
"""

from __future__ import annotations

from collections import Counter
from datetime import date
from pathlib import Path

import streamlit as st
from pydantic import ValidationError

from matcher import llm
from matcher.decisions import NOT_PLACED, append_decision, decision_row
from matcher.intake import donation_from_form, form_values_from_parse
from matcher.recommend import Recommendation, recommend
from matcher.schemas import FOOD_CATEGORIES, Agency, Donation

TOP_K = 3
# The fields the phone form shows. No free-text notes: fewer fields to tap
# through, and nowhere for a donor's name to end up.
FIELDS = (
    "location_zip", "food_category", "quantity_lbs", "pallets", "shelf_life_days",
    "available_date", "condition", "perishable", "donor_can_deliver",
    "donor_has_liftgate", "requires_54ft_trailer", "has_inspection_report",
)
DEFAULTS = {
    "q_food_category": "produce", "q_condition": "good", "q_quantity_lbs": 0.0,
    "q_pallets": 0, "q_shelf_life_days": 0, "q_perishable": False,
    "q_donor_can_deliver": False, "q_donor_has_liftgate": False,
    "q_requires_54ft_trailer": False, "q_has_inspection_report": False,
}
CATEGORY_LABELS = {"produce": "Produce", "protein": "Protein", "dairy": "Dairy",
                   "shelf_stable": "Shelf stable", "mixed": "Mixed"}


def _record(decisions_path: Path, donation: Donation, rec: Recommendation, agency_id: str, label: str) -> None:
    append_decision(decisions_path, decision_row(donation, rec, agency_id))
    st.session_state.q_recorded = label
    st.toast(f"Recorded: {label}", icon="✅")  # the card may be scrolled away from the banner


def _new_donation() -> None:
    ss = st.session_state
    for k in [k for k in ss if str(k).startswith("q_")]:
        del ss[k]


def _to_full_view(donation: Donation) -> None:
    ss = st.session_state
    ss.donation = donation
    fields = {f"f_{k}": v for k, v in donation.model_dump().items() if v is not None}
    ss.pending = {**ss.get("pending", {}), **fields}
    _go_full()


def _go_full() -> None:
    st.query_params["view"] = "full"


def render(agencies: list[Agency], client, decisions_path: Path) -> None:
    ss = st.session_state
    for k, v in DEFAULTS.items():
        ss.setdefault(k, v)
    ss.setdefault("q_available_date", date.today())

    # Streamlit's default top padding wastes a big slice of a phone screen.
    st.markdown("<style>.block-container{padding-top:1.5rem}</style>", unsafe_allow_html=True)
    st.markdown(
        '<div style="background:#008457;border-radius:6px;overflow:hidden;margin-bottom:0.5rem">'
        '<div style="padding:0.7rem 1rem;font-family:Montserrat,sans-serif;font-weight:700;'
        'font-size:1.25rem;color:#fff">Donation quick entry</div>'
        '<div style="display:flex;height:5px"><div style="flex:3;background:#F5C85B"></div>'
        '<div style="flex:1;background:#9D0620"></div></div></div>',
        unsafe_allow_html=True,
    )
    st.caption("Advisory only. Uses the default matching settings. Agency data is **synthetic**.")

    if client:
        with st.expander("Say or type it (optional)", expanded=not ss.get("q_parsed_once")):
            st.caption("Tap the keyboard's mic to dictate. Logistics only: no donor names, phones, or emails.")
            text = st.text_area("Description", key="q_text", label_visibility="collapsed",
                                placeholder="e.g. 3 pallets romaine in Swedesboro, 2400 lbs, good 3 days, can't deliver")
            if st.button("Fill the form", disabled=not text.strip(), width="stretch"):
                with st.spinner("Reading…"):
                    try:
                        found, missing = llm.parse_donation(text, client)
                    except Exception as e:
                        st.error(f"Couldn't read that: {e}")
                    else:
                        ss.pending = form_values_from_parse(found, "q_", FIELDS)
                        ss.q_missing = [m for m in missing if m in FIELDS]
                        ss.q_parsed_once = True
                        st.rerun()
    if ss.get("q_missing"):
        st.warning("Still needed: " + ", ".join(m.replace("_", " ") for m in ss.q_missing))

    with st.form("quick_form", border=False):
        st.text_input("Donation ZIP", key="q_location_zip", max_chars=5)
        st.pills("Food", FOOD_CATEGORIES, key="q_food_category", required=True,
                 format_func=CATEGORY_LABELS.get)
        c1, c2 = st.columns(2)
        c1.number_input("Pounds", min_value=0.0, step=100.0, key="q_quantity_lbs")
        c2.number_input("Pallets", min_value=0, step=1, key="q_pallets")
        c1.number_input("Good for (days)", min_value=0, step=1, key="q_shelf_life_days")
        c2.date_input("Available", key="q_available_date")
        st.pills("Condition", ["good", "soft", "damaged"], key="q_condition", required=True,
                 format_func=str.capitalize)
        st.toggle("Perishable", key="q_perishable")
        st.toggle("Donor can deliver", key="q_donor_can_deliver")
        st.toggle("Donor truck has a liftgate", key="q_donor_has_liftgate")
        st.toggle("Needs a 54 ft trailer", key="q_requires_54ft_trailer")
        st.toggle("Has an inspection report", key="q_has_inspection_report")
        submitted = st.form_submit_button("Find agencies", type="primary", width="stretch")

    if submitted:
        ss.q_missing = []
        ss.pop("q_recorded", None)
        try:
            ss.q_donation = donation_from_form({k: ss.get(f"q_{k}") for k in FIELDS}, "", llm.scrub)
        except (ValidationError, ValueError) as e:
            ss.pop("q_donation", None)
            st.error(_short_error(e))

    donation: Donation | None = ss.get("q_donation")
    if donation is None:
        st.button("Open the full view", on_click=_go_full, width="stretch")
        return

    rec = recommend(donation, agencies, top_k=TOP_K)
    recorded = ss.get("q_recorded")
    if recorded:
        st.success(f"Recorded: {recorded}.")
        st.button("Enter another donation", on_click=_new_donation, width="stretch", type="primary")
    st.subheader("Best fits")
    for w in rec.warnings:
        st.warning(w)
    for r in rec.ranked:
        a = r.agency
        with st.container(border=True):
            st.markdown(f"**{r.rank}. {a.name}**  \n{a.county} County")
            st.caption(r.reason)
            st.button("Sent here", key=f"q_sent_{a.agency_id}", width="stretch",
                      disabled=bool(recorded),
                      on_click=_record, args=(decisions_path, donation, rec, a.agency_id, a.name))
    st.button("Not placed (warehouse, declined, other)", key="q_sent_none", width="stretch",
              disabled=bool(recorded), on_click=_record, args=(decisions_path, donation, rec, NOT_PLACED, "not placed with an agency"))

    with st.expander(f"Ruled out: {len(rec.excluded)}"):
        counts = Counter(reason_kind(reason) for x in rec.excluded for reason in x.reasons)
        st.markdown("\n".join(f"- {kind}: **{n}**" for kind, n in counts.most_common()) or "None")
        if len(rec.excluded) < sum(counts.values()):
            st.caption("Some agencies are ruled out for more than one reason.")
        st.caption("Per agency")
        st.markdown("\n".join(f"- {x.agency.name}: {'; '.join(x.reasons)}" for x in rec.excluded) or "None")

    st.button("Open in full view to adjust", on_click=_to_full_view, args=(donation,), width="stretch")


# Filter reasons carry specifics ("needs 3 refrigerated pallet(s), has 2"); the
# phone summary groups them under one short label each.
_REASON_KINDS = [
    ("not open between", "not open before it expires"),
    ("no distribution day", "no distribution day before it spoils"),
    ("first day it can receive", "can't receive it before its last distribution"),
]


def reason_kind(reason: str) -> str:
    if reason.startswith("needs "):
        return "not enough fridge space" if "refrigerated" in reason else "not enough dry space"
    if reason.startswith(("only household fridges", "no refrigerated storage")):
        return "not enough fridge space"
    for prefix, label in _REASON_KINDS:
        if reason.startswith(prefix):
            return label
    return reason


def _short_error(e: Exception) -> str:
    if isinstance(e, ValidationError):
        names = {"location_zip": "ZIP (5 digits)", "quantity_lbs": "pounds (more than 0)"}
        bad = [names.get(str(err["loc"][0]), str(err["loc"][0]).replace("_", " ")) for err in e.errors()]
        return "Check: " + ", ".join(bad)
    return str(e)

"""FBSJ Donation Matcher: Streamlit UI.

Run:  streamlit run app.py
Works without an API key (form entry + template reasons); with ANTHROPIC_API_KEY
in .env it also parses free text, writes plain-English reasons, and takes
adjustments in chat.
"""

from __future__ import annotations

import json
import os
import sys
from datetime import date
from pathlib import Path

import pandas as pd
import streamlit as st
from pydantic import ValidationError

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "eval"))

import run_eval  # noqa: E402
from matcher import llm  # noqa: E402
from matcher.decisions import NOT_PLACED, append_decision, count_decisions, decision_row  # noqa: E402
from matcher.filters import Constraints  # noqa: E402
from matcher.geo import ZIP_CENTROIDS  # noqa: E402
from matcher.recommend import load_agencies, recommend  # noqa: E402
from matcher.schemas import FOOD_CATEGORIES, Donation  # noqa: E402
from matcher.scoring import DEFAULT_WEIGHTS  # noqa: E402

st.set_page_config(page_title="FBSJ Donation Matcher", layout="wide")

WEIGHT_LABELS = {
    "distance": "Distance (closer is better)",
    "strategic_priority": "Strategic priority area (Salem)",
    "equity": "Equity (days since last FBSJ delivery)",
    "delivery_burden": "Avoid FBSJ having to deliver",
    "capacity_fit": "Capacity fit (lbs per person served)",
}

PAST_DONATIONS = ROOT / "data" / "past_donations.csv"
# Where "Record the decision" writes. Gitignored: real FBSJ decisions stay local.
DECISIONS_PATH = Path(os.environ.get("MATCHER_DECISIONS_PATH") or ROOT / "data" / "decisions.csv")


@st.cache_data
def _agencies():
    return load_agencies(ROOT / "data" / "agencies.csv")


@st.cache_resource
def _client():
    return llm.get_client()


@st.cache_data(show_spinner="Replaying past donations…")
def _replay(path: str, mtime: float, weights: tuple) -> dict:
    # mtime is only part of the cache key, so newly recorded decisions show up.
    return run_eval.run(ROOT / "data" / "agencies.csv", Path(path), dict(weights))


agencies = _agencies()
client = _client()
ss = st.session_state

# --- state ------------------------------------------------------------------------
# Widget values live in session_state under their keys. Changes coming from the
# LLM (parse / adjust) are queued in ss.pending and applied here, before any
# widget is created, because Streamlit forbids editing a widget's key after it renders.


def _set_controls(c: Constraints, w: dict[str, float], k: int) -> dict:
    out = {f"w_{name}": float(v) for name, v in w.items()}
    out |= {
        "c_skip_on": c.skip_delivered_within_days is not None,
        "c_skip_days": c.skip_delivered_within_days or 7,
        "c_fridge": c.require_refrigeration,
        "c_dock": c.require_loading_dock,
        "c_truck": c.require_truck,
        "c_counties": list(c.only_counties),
        "c_exclude": list(c.exclude_agency_ids),
        "top_k": k,
    }
    return out


if "initialized" not in ss:
    ss.update(_set_controls(Constraints(), DEFAULT_WEIGHTS, 5))
    ss.chat = []
    ss.explain_cache = {}
    ss.f_available_date = date.today()
    ss.initialized = True
if ss.get("pending"):
    ss.update(ss.pop("pending"))


def current_constraints() -> Constraints:
    return Constraints(
        skip_delivered_within_days=int(ss.c_skip_days) if ss.c_skip_on else None,
        require_refrigeration=ss.c_fridge,
        require_loading_dock=ss.c_dock,
        require_truck=ss.c_truck,
        only_counties=ss.c_counties,
        exclude_agency_ids=ss.c_exclude,
    )


def current_weights() -> dict[str, float]:
    return {k: float(ss[f"w_{k}"]) for k in DEFAULT_WEIGHTS}


def _exclude(agency_id: str) -> None:
    # Button callback: runs before the sidebar widgets render, so it may set their state.
    if agency_id not in ss.c_exclude:
        ss.c_exclude = [*ss.c_exclude, agency_id]


def _record(donation: Donation, rec) -> None:
    # Submit callback, so the write lands before this run renders the Equity
    # check tab and the "recorded so far" count.
    if ss.d_chosen is None:
        ss.decision_msg = ("error", "Choose where the donation went first.")
        return
    append_decision(DECISIONS_PATH, decision_row(donation, rec, ss.d_chosen, llm.scrub(ss.d_why)))
    ss.decision_msg = ("success", "Recorded. Thanks: this is what the team uses to tune the weights.")


# --- sidebar: the controls the LLM adjusts, also editable by hand -------------------

with st.sidebar:
    st.header("Matching controls")
    st.caption("Ranking is a fixed formula over these settings. Change them here or ask in the chat box.")
    st.subheader("Weights")
    for k in DEFAULT_WEIGHTS:
        st.slider(WEIGHT_LABELS[k], 0.0, 1.0, step=0.05, key=f"w_{k}")
    st.subheader("Filters")
    st.checkbox("Skip agencies FBSJ delivered to recently", key="c_skip_on")
    st.number_input("…within this many days", 1, 60, key="c_skip_days", disabled=not ss.c_skip_on)
    st.checkbox("Must have refrigeration", key="c_fridge")
    st.checkbox("Must have a loading dock", key="c_dock")
    st.checkbox("Must have its own truck", key="c_truck")
    st.multiselect("Only these counties", sorted({a.county for a in agencies}), key="c_counties")
    st.multiselect(
        "Exclude agencies", [a.agency_id for a in agencies], key="c_exclude",
        format_func=lambda i: next(a.name for a in agencies if a.agency_id == i),
    )
    st.slider("How many to show", 3, 5, key="top_k")
    if st.button("Reset controls"):
        ss.pending = _set_controls(Constraints(), DEFAULT_WEIGHTS, 5)
        ss.chat = []
        st.rerun()

# --- donation entry ----------------------------------------------------------------

# Header band in FBSJ's site colors (green bar, gold + red accent stripe).
st.markdown(
    """
    <div style="background:#008457;border-radius:6px;overflow:hidden;margin-bottom:0.75rem">
      <div style="padding:1.1rem 1.4rem 0.9rem">
        <div style="font-family:Montserrat,sans-serif;font-weight:700;font-size:1.9rem;color:#fff;line-height:1.2">
          FBSJ Donation Matcher</div>
        <div style="color:#E6F3EE;font-size:0.95rem;margin-top:0.2rem">
          Food Bank of South Jersey · Food Sourcing</div>
      </div>
      <div style="display:flex;height:6px"><div style="flex:3;background:#F5C85B"></div>
        <div style="flex:1;background:#9D0620"></div></div>
    </div>
    """,
    unsafe_allow_html=True,
)
st.caption(
    "Advisory only: suggests member agencies for an incoming donation. The sourcing team makes the call. "
    "Agency data is **synthetic** until FBSJ's spreadsheet is loaded."
)

tab_match, tab_equity = st.tabs(["Match a donation", "Equity check"])

# --- equity check ------------------------------------------------------------------
# Rendered before the matching tab because that tab calls st.stop() until a
# donation is entered. The proposal commits to reviewing recommendations by
# county against past donations, so food doesn't keep flowing to the agencies
# that are closest or always have capacity.


def _pct(n: int, total: int) -> float:
    return round(100 * n / total, 1) if total else 0.0


def render_equity() -> None:
    st.caption(
        "Replays past donations through the matcher with the **sidebar weights** and counts where the "
        "recommendations would have gone. Move a weight (e.g. Salem priority) and watch the shares change. "
        "Sidebar filters are per-donation, so they aren't applied here."
    )
    n_logged = count_decisions(DECISIONS_PATH)
    sources = {"Past donations (synthetic)": PAST_DONATIONS}
    if n_logged:
        sources["Decisions recorded in this tool"] = DECISIONS_PATH
    label = st.radio("Replay", list(sources), horizontal=True, key="eq_source")
    path = sources[label]

    weights = current_weights()
    if sum(weights.values()) == 0:
        st.error("All weights are zero; raise at least one.")
        return
    r = _replay(str(path), path.stat().st_mtime, tuple(sorted(weights.items())))
    if not r["n"]:
        st.info("No recorded decisions placed with an agency yet.")
        return

    total_agencies = sum(r["agency_county"].values())
    m1, m2, m3, m4 = st.columns(4)
    m1.metric("Donations replayed", r["n"])
    m2.metric("Staff pick in top 3", f"{r['hit3']:.0%}")
    m3.metric("Staff pick in top 5", f"{r['hit5']:.0%}")
    m4.metric("Agencies ever ranked #1", f"{len(r['top1_agency'])} of {total_agencies}")
    if path == PAST_DONATIONS:
        st.caption("The synthetic history's \"staff picks\" are simulated, so the hit rates only show "
                   "the pipeline runs. The county shares below are the part to read.")

    top1_total, chosen_total = sum(r["top1_county"].values()), sum(r["chosen_county"].values())
    rows = [
        {
            "county": c,
            "agencies": r["agency_county"][c],
            "% of agencies": _pct(r["agency_county"][c], total_agencies),
            "% of staff picks": _pct(r["chosen_county"][c], chosen_total),
            "% of #1 recommendations": _pct(r["top1_county"][c], top1_total),
            "times in top 5": r["topk_county"][c],
        }
        for c in sorted(r["agency_county"])
    ]
    pct = st.column_config.ProgressColumn(format="%.0f%%", min_value=0, max_value=100)
    st.subheader("Where the #1 recommendation goes, by county")
    st.dataframe(
        pd.DataFrame(rows), hide_index=True, use_container_width=True,
        column_config={k: pct for k in ("% of agencies", "% of staff picks", "% of #1 recommendations")},
    )
    most = max(rows, key=lambda x: x["% of #1 recommendations"] - x["% of agencies"])
    st.caption(
        f"{most['county']} County has {most['% of agencies']:.0f}% of agencies but gets "
        f"{most['% of #1 recommendations']:.0f}% of #1 recommendations under these weights. "
        "Whether that's the right push is a policy call for FBSJ."
    )

    by_id = {a.agency_id: a for a in agencies}
    st.subheader("Agencies ranked #1 most often")
    st.dataframe(
        pd.DataFrame([
            {"agency": by_id[aid].name, "county": by_id[aid].county, "id": aid,
             "times ranked #1": c, "% of donations": _pct(c, r["n"])}
            for aid, c in r["top1_agency"].most_common(5)
        ]),
        hide_index=True, use_container_width=True, column_config={"% of donations": pct},
    )
    if r["filtered_out"]:
        st.caption(
            f"In {len(r['filtered_out'])} past donation(s) the agency staff actually chose fails a hard "
            "filter, which can mean the agency data is out of date."
        )


with tab_equity:
    render_equity()

with tab_match:
    st.subheader("1. Donation")
    if client:
        with st.expander("Describe it in words (optional)", expanded=not ss.get("parsed_once")):
            st.info("Logistics only. Don't include donor names, phone numbers, or emails.", icon="🔒")
            text = st.text_area(
                "Description", key="free_text", label_visibility="collapsed",
                placeholder="e.g. Rejected load of romaine at a Swedesboro DC, 3 pallets ~2,400 lbs, a bit soft, "
                            "good for 3 days, no liftgate, can't deliver, available tomorrow",
            )
            if st.button("Fill the form from this", disabled=not text.strip()):
                with st.spinner("Reading the description…"):
                    try:
                        found, missing = llm.parse_donation(text, client)
                    except Exception as e:
                        st.error(f"Couldn't parse: {e}")
                    else:
                        casts = {"quantity_lbs": float, "pallets": int, "shelf_life_days": int}
                        pending = {f"f_{k}": casts.get(k, lambda x: x)(v) for k, v in found.items()}
                        if "available_date" in pending:
                            try:
                                pending["f_available_date"] = date.fromisoformat(pending["f_available_date"])
                            except ValueError:
                                pending.pop("f_available_date")
                        ss.pending = pending
                        ss.parse_missing = missing
                        ss.parsed_once = True
                        st.rerun()
    else:
        st.caption("Plain-English entry is off in this version: fill in the form directly. Matching works the same.")

    if ss.get("parse_missing"):
        st.warning("Not in the description, please fill in: " + ", ".join(ss.parse_missing))

    with st.form("donation_form"):
        c1, c2, c3, c4 = st.columns(4)
        c1.text_input("Donation ZIP", key="f_location_zip", max_chars=5)
        c2.selectbox("Food category", FOOD_CATEGORIES, key="f_food_category",
                     format_func=lambda x: x.replace("_", " "))
        c3.number_input("Quantity (lbs)", min_value=0.0, step=100.0, key="f_quantity_lbs")
        c4.number_input("Pallets", min_value=0, step=1, key="f_pallets")
        c1.number_input("Shelf life (days)", min_value=0, step=1, key="f_shelf_life_days")
        c2.selectbox("Condition", ["good", "soft", "damaged"], key="f_condition")
        c3.date_input("Available", key="f_available_date")
        c4.text_input("Reason for donation (optional)", key="f_reason_for_donation")
        b1, b2, b3, b4, b5 = st.columns(5)
        b1.checkbox("Perishable", key="f_perishable")
        b2.checkbox("Inspection report", key="f_has_inspection_report")
        b3.checkbox("Needs 54 ft trailer", key="f_requires_54ft_trailer")
        b4.checkbox("Donor has liftgate", key="f_donor_has_liftgate")
        b5.checkbox("Donor can deliver", key="f_donor_can_deliver")
        st.text_input("Notes (optional, logistics only)", key="f_notes")
        submitted = st.form_submit_button("Find agencies", type="primary")

    if submitted:
        ss.parse_missing = []
        fields = {k: ss.get(f"f_{k}") for k in Donation.model_fields}
        fields = {k: v for k, v in fields.items() if v not in (None, "")}
        for k in ("notes", "reason_for_donation"):
            if k in fields:
                fields[k] = llm.scrub(fields[k])
        try:
            d = Donation.model_validate(fields)
            if d.location_zip not in ZIP_CENTROIDS:
                raise ValueError(f"ZIP {d.location_zip} isn't in the service-area table (matcher/geo.py).")
            ss.donation = d
        except (ValidationError, ValueError) as e:
            ss.pop("donation", None)
            st.error(f"Check the form: {e}")

    donation: Donation | None = ss.get("donation")
    if donation is None:
        st.stop()

    # --- results -----------------------------------------------------------------------

    constraints, weights, top_k = current_constraints(), current_weights(), int(ss.top_k)
    if sum(weights.values()) == 0:
        st.error("All weights are zero; raise at least one.")
        st.stop()
    rec = recommend(donation, agencies, constraints, weights, top_k)

    st.subheader("2. Recommended agencies")
    for w in rec.warnings:
        st.warning(w)

    cache_key = json.dumps([donation.model_dump(mode="json"), [r.agency.agency_id for r in rec.ranked],
                            rec.weights], sort_keys=True)
    reasons = ss.explain_cache.get(cache_key)
    if reasons is None:
        if client and rec.ranked:
            with st.spinner("Writing reasons…"):
                reasons = llm.explain_picks(rec, donation, client)
        else:
            reasons = {r.agency.agency_id: r.reason for r in rec.ranked}
        ss.explain_cache[cache_key] = reasons

    for r in rec.ranked:
        a, b = r.agency, r.breakdown
        with st.container(border=True):
            h1, h2 = st.columns([4, 1])
            h1.markdown(f"**{r.rank}. {a.name}** · {a.county} County · `{a.agency_id}`")
            h2.metric("Score", f"{b.total:.2f}", label_visibility="collapsed")
            st.write(reasons.get(a.agency_id, r.reason))
            st.button("Exclude and re-run", key=f"exclude_{a.agency_id}", on_click=_exclude, args=(a.agency_id,))
            with st.expander("Why this score"):
                st.caption(r.reason)
                st.dataframe(
                    pd.DataFrame({
                        "factor": [WEIGHT_LABELS[k] for k in b.components],
                        "factor score (0–1)": [round(v, 2) for v in b.components.values()],
                        "weight": [rec.weights[k] for k in b.components],
                        "adds to total": [round(v, 3) for v in b.contributions.values()],
                    }),
                    hide_index=True, use_container_width=True,
                )

    with st.expander(f"Excluded agencies ({len(rec.excluded)}) and why"):
        if rec.excluded:
            st.dataframe(
                pd.DataFrame([
                    {"agency": x.agency.name, "county": x.agency.county, "id": x.agency.agency_id,
                     "why excluded": "; ".join(x.reasons)}
                    for x in rec.excluded
                ]),
                hide_index=True, use_container_width=True,
            )
        else:
            st.write("None: every agency passed the hard filters.")

    # --- adjust ------------------------------------------------------------------------

    st.subheader("3. Adjust and re-run")
    for m in ss.chat:
        with st.chat_message(m["role"]):
            st.write(m["text"])

    if not client:
        st.caption("Use the sidebar controls, or Exclude and re-run on a card, to adjust.")
    elif prompt := st.chat_input("e.g. skip anyone we delivered to this week, must have refrigeration"):
        ss.chat.append({"role": "user", "text": prompt})
        try:
            c2, w2, k2, msg = llm.interpret_adjustment(prompt, constraints, weights, top_k, agencies, client)
        except Exception as e:
            ss.chat.append({"role": "assistant", "text": f"I couldn't apply that ({e}). Nothing changed."})
        else:
            ss.pending = _set_controls(c2, w2, k2)
            ss.chat.append({"role": "assistant", "text": msg or "Updated the controls."})
        st.rerun()

    # --- record ------------------------------------------------------------------------
    # During testing, logging what staff actually chose is what lets the team
    # check hit rates on real donations and tune the weights.

    st.subheader("4. Record the decision")
    by_id = {a.agency_id: a for a in agencies}
    shown = [r.agency.agency_id for r in rec.ranked]
    options = shown + sorted(set(by_id) - set(shown)) + [NOT_PLACED]

    def _option_label(aid: str) -> str:
        if aid == NOT_PLACED:
            return "Not placed with an agency (warehouse, declined, or other)"
        a = by_id[aid]
        prefix = f"#{shown.index(aid) + 1} " if aid in shown else "Not in the list: "
        return f"{prefix}{a.name} ({a.county}, {aid})"

    with st.form("decision_form", clear_on_submit=True):
        st.caption(f"Saved to `{DECISIONS_PATH.name}` without notes or donor details, for the Equity check "
                   f"tab and `eval/run_eval.py`. {count_decisions(DECISIONS_PATH)} recorded so far.")
        st.selectbox("Where did it go?", options, index=None, format_func=_option_label,
                     placeholder="Choose…", key="d_chosen")
        st.text_input("Why, if not the #1 pick (optional, no names)", key="d_why")
        st.form_submit_button("Record decision", on_click=_record, args=(donation, rec))
    if msg := ss.pop("decision_msg", None):
        getattr(st, msg[0])(msg[1])

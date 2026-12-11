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
sys.path.insert(0, str(ROOT))

import quick_entry  # noqa: E402
import run_eval  # noqa: E402
from matcher import llm  # noqa: E402
from matcher.decisions import NOT_PLACED, append_decision, count_decisions, decision_row  # noqa: E402
from matcher.filters import Constraints  # noqa: E402
from matcher.intake import donation_from_form, form_values_from_parse, is_phone  # noqa: E402
from matcher.partner_master import ZONES, load_partner_master  # noqa: E402
from matcher.recommend import load_agencies, recommend  # noqa: E402
from matcher.schemas import FOOD_CATEGORIES, Donation  # noqa: E402
from matcher.scoring import DEFAULT_WEIGHTS  # noqa: E402

st.set_page_config(page_title="FBSJ Donation Matcher", layout="wide")

WEIGHT_LABELS = {
    "distance": "Distance (closer is better)",
    "strategic_priority": "Strategic priority area (Salem)",
    "equity": "Equity (days since last FBSJ delivery)",
    "delivery_burden": "Avoid FBSJ having to deliver (worse the farther from the warehouse)",
    "capacity_fit": "Capacity fit (lbs per person served)",
}

PAST_DONATIONS = ROOT / "data" / "past_donations.csv"
SAMPLE_AGENCIES = ROOT / "data" / "agencies.csv"
# FBSJ's Partner Master export. Gitignored and never pushed; when it's on this
# computer the app uses it instead of the sample agencies. Staff can also upload one.
PARTNER_MASTER = Path(os.environ.get("MATCHER_PARTNER_MASTER") or ROOT / "data" / "private" / "partner_master.xlsx")
# Where "Record the decision" writes. Gitignored: real FBSJ decisions stay local.
DECISIONS_PATH = Path(os.environ.get("MATCHER_DECISIONS_PATH") or ROOT / "data" / "decisions.csv")


@st.cache_data
def _sample_agencies():
    return load_agencies(SAMPLE_AGENCIES)


@st.cache_data(show_spinner="Loading the agency list…")
def _partner_master(path: str, mtime: float):
    return load_partner_master(path)


@st.cache_data(show_spinner="Loading the agency list…")
def _partner_master_upload(data: bytes):
    import io
    return load_partner_master(io.BytesIO(data))


def _keep_upload() -> None:
    # Keep the uploaded bytes in session state, so the list survives a trip to the quick view.
    f = st.session_state.get("agency_upload")
    st.session_state.agency_file = (f.name, f.getvalue()) if f is not None else None


def _agency_list() -> tuple[list, str, list[str]]:
    """(agencies, what to call this list, loader notes). Upload > file on this computer > sample."""
    up = st.session_state.get("agency_file")
    try:
        if up:
            ags, notes = _partner_master_upload(up[1])
            return ags, f"FBSJ Partner Master, uploaded ({len(ags)} agencies)", notes
        if PARTNER_MASTER.is_file():
            ags, notes = _partner_master(str(PARTNER_MASTER), PARTNER_MASTER.stat().st_mtime)
            return ags, f"FBSJ Partner Master ({len(ags)} agencies)", notes
    except Exception as e:  # a bad file shouldn't take the tool down
        st.session_state.agency_error = f"Couldn't read that spreadsheet ({e}). Using the sample agencies."
    return _sample_agencies(), "sample agencies (made up)", []


@st.cache_resource
def _client():
    return llm.get_client()


@st.cache_data(show_spinner="Replaying past donations…")
def _replay(source: str, path: str, mtime: float, weights: tuple, _agencies: list) -> dict:
    # source and mtime are only cache keys (_agencies isn't hashed), so a new list or newly
    # recorded decisions show up.
    return run_eval.run(_agencies, Path(path), dict(weights))


ss = st.session_state
agencies, agency_source, agency_notes = _agency_list()
using_sample = agency_source.startswith("sample")
# FBSJ's rule: its agency data may not be sent to an outside AI. With the real list, the
# AI still reads donation descriptions, but reasons come from the formula's templates and
# chat adjustments see only county names and zone numbers.
share_agencies_with_ai = using_sample
zones = sorted({a.delivery_zone for a in agencies if a.delivery_zone})
client = _client()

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
        "c_zones": list(c.only_zones),
        "c_exclude": list(c.exclude_agency_ids),
        "top_k": k,
    }
    return out


# Fill any missing control. Done every run, not once: Streamlit drops a widget's
# state on runs where it isn't drawn, which happens while the quick view is open.
for _k, _v in _set_controls(Constraints(), DEFAULT_WEIGHTS, 5).items():
    ss.setdefault(_k, _v)
if "initialized" not in ss:
    ss.chat = []
    ss.explain_cache = {}
    ss.f_available_date = date.today()
    ss.initialized = True
if ss.get("pending"):
    ss.update(ss.pop("pending"))
# Drop choices that aren't in the current agency list (e.g. after switching lists).
_ids = {a.agency_id for a in agencies}
ss.c_exclude = [i for i in ss.c_exclude if i in _ids]
ss.c_counties = [c for c in ss.c_counties if c in {a.county for a in agencies}]
ss.c_zones = [z for z in ss.c_zones if z in zones]


def _user_agent() -> str:
    try:
        return st.context.headers.get("User-Agent", "")
    except Exception:  # no request context (e.g. headless tests)
        return ""


# Phone quick entry: ?view=quick, or any phone unless it asked for ?view=full.
_view = st.query_params.get("view")
if _view == "quick" or (_view != "full" and is_phone(_user_agent())):
    quick_entry.render(agencies, client, DECISIONS_PATH)
    st.stop()


def current_constraints() -> Constraints:
    return Constraints(
        skip_delivered_within_days=int(ss.c_skip_days) if ss.c_skip_on else None,
        require_refrigeration=ss.c_fridge,
        require_loading_dock=ss.c_dock,
        require_truck=ss.c_truck,
        only_counties=ss.c_counties,
        only_zones=ss.c_zones,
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
    if zones:
        st.multiselect(
            "Only these delivery zones", zones, key="c_zones",
            format_func=lambda z: f"Zone {z}: {ZONES.get(z, '')}".rstrip(": "),
            help="E.g. the zone a truck is already going to today.",
        )
    st.multiselect(
        "Exclude agencies", [a.agency_id for a in agencies], key="c_exclude",
        format_func=lambda i: next(a.name for a in agencies if a.agency_id == i),
    )
    st.slider("How many to show", 3, 5, key="top_k")
    if st.button("Reset controls"):
        ss.pending = _set_controls(Constraints(), DEFAULT_WEIGHTS, 5)
        ss.chat = []
        st.rerun()
    st.subheader("Agency list")
    st.caption(f"Using: **{agency_source}**.")
    st.file_uploader(
        "Load FBSJ's Partner Master (.xlsx)", type=["xlsx"], key="agency_upload", on_change=_keep_upload,
        help="Read in memory for this session only, never saved. Contact and address columns are skipped.",
    )
    if err := ss.pop("agency_error", None):
        st.error(err)
    if agency_notes:
        with st.expander(f"{len(agency_notes)} note(s) on this list"):
            st.write("\n".join(f"- {n}" for n in agency_notes))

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
    f"Agency list: **{agency_source}**. "
    "On a phone? Use [quick entry](?view=quick)."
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
    sources = {"Past donations (synthetic)": PAST_DONATIONS} if using_sample else {}
    if n_logged:
        sources["Decisions recorded in this tool"] = DECISIONS_PATH
    if not sources:
        st.info("With FBSJ's agency list, this tab replays the decisions recorded in this tool "
                "(section 4 of Match a donation). None are recorded yet.")
        return
    label = st.radio("Replay", list(sources), horizontal=True, key="eq_source")
    path = sources[label]

    weights = current_weights()
    if sum(weights.values()) == 0:
        st.error("All weights are zero; raise at least one.")
        return
    r = _replay(agency_source, str(path), path.stat().st_mtime, tuple(sorted(weights.items())), agencies)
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
        pd.DataFrame(rows), hide_index=True, width="stretch",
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
        hide_index=True, width="stretch", column_config={"% of donations": pct},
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
                        ss.pending = form_values_from_parse(found, "f_")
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
        try:
            ss.donation = donation_from_form(ss, "f_", llm.scrub)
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
        if client and rec.ranked and share_agencies_with_ai:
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
                    hide_index=True, width="stretch",
                )

    with st.expander(f"Excluded agencies ({len(rec.excluded)}) and why"):
        if rec.excluded:
            st.dataframe(
                pd.DataFrame([
                    {"agency": x.agency.name, "county": x.agency.county, "id": x.agency.agency_id,
                     "why excluded": "; ".join(x.reasons)}
                    for x in rec.excluded
                ]),
                hide_index=True, width="stretch",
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
            c2, w2, k2, msg = llm.interpret_adjustment(prompt, constraints, weights, top_k, agencies, client,
                                                       share_agencies=share_agencies_with_ai)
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

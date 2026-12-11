# FBSJ Donation Matcher

## What this is
A prototype for the Food Bank of South Jersey (FBSJ) food sourcing team. A staffer
enters an incoming donation and gets a ranked top 3 to 5 member agencies that can
take it, each with a one-line reason. The staffer can adjust a constraint
("skip anyone we delivered to this week", "must have refrigeration") and re-run.
Humans make the final call. The tool is advisory only.

Read docs/fbsj_brief.md, docs/scoping_doc.md, and docs/meeting_notes_partner.md
before doing anything. The brief is the spec; the notes are what the partner
actually said.

## Non-negotiables
- The LLM never computes the ranking. Ranking is deterministic Python
  (filter, then weighted score) so every result is explainable and testable.
  The LLM only (a) parses a free-text donation description into the Donation
  schema and (b) turns the top picks into plain-English reasons and handles
  follow-up adjustments by changing filters/weights, then re-running.
- No donor personal data (names, phone numbers, emails) is sent to the API
  or stored. Donation records hold only logistics fields.
- Minimum prototype first. Do not start stretch features until eval passes.
- Every recommendation shows why it ranked and which agencies were excluded
  and why (the sourcing team wants to iterate, not accept a black box).
- Due Dec 3. Prefer boring, working code over clever code.

## Stack
Python 3.11+, pandas, pydantic for schemas, Streamlit for the chat UI,
anthropic SDK (model: claude-sonnet-4-5 or newer), pytest. Use uv for deps.
API key from .env via python-dotenv; never commit .env.

## Layout
src/matcher/schemas.py    Donation and Agency pydantic models
src/matcher/filters.py    hard constraints (returns kept + rejected with reason)
src/matcher/scoring.py    weighted soft score per agency, returns breakdown
src/matcher/recommend.py  filter -> score -> top_k with reasons
src/matcher/llm.py        parse donation text, explain picks, apply adjustments
app.py                    Streamlit chat UI
data/                     agencies.csv, past_donations.csv (synthetic until real)
eval/run_eval.py          hit@3 and hit@5 against past_donations.csv
tests/

## Donation schema (from FBSJ brief and Fred intake fields)
location_zip, food_category (produce / protein / dairy / shelf_stable / mixed),
perishable (bool), shelf_life_days, quantity_lbs, pallets, condition
(good / soft / damaged), has_inspection_report (bool), requires_54ft_trailer
(bool), donor_has_liftgate (bool), donor_can_deliver (bool), available_date,
reason_for_donation (free text, optional), notes (free text, optional)

## Agency schema (from FBSJ brief; mapped from FBSJ's Partner Master in src/matcher/partner_master.py)
agency_id, name, county, zip, days_open (list), distribution_days (list),
has_truck, has_loading_dock, has_liftgate, refrigerated_storage_pallets (0 if none),
dry_storage_pallets, people_served_per_distribution, volunteers,
last_fbsj_delivery_date, deliveries_per_month, accepts_categories (list),
declines_categories (list), strategic_priority_area (bool)

## Matching logic
Hard filters (reject with reason): open on or before shelf life runs out;
refrigerated capacity >= pallets if perishable; liftgate or loading dock if
pallets > 0 and donor cannot deliver to ground level; does not decline the
food category.
Soft score (weights in one config dict, adjustable from the UI):
distance from donation zip (closer is better), strategic_priority_area
(Salem County is the current one), days since last FBSJ delivery (longer is
better, for equity), delivery burden (penalize if FBSJ must deliver and
agency has no truck), capacity fit (people served vs quantity).
Return top_k (default 5) with score breakdown and reason string.

## Eval
eval/run_eval.py loads past_donations.csv (donation fields + agency actually
chosen), runs recommend(), reports hit@3 and hit@5, and a per-county breakdown
of recommendations to check we are not always favoring the same agencies.

## Conventions
Small commits. Write a pytest for every filter and scoring rule before wiring
the UI. Ask me before adding any dependency not listed above.

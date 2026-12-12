# FBSJ Donation Matcher

Phase two of the Food Bank of South Jersey project. Phase one, "Fred", collected
donation details from donors. This tool takes a donation and suggests the 3–5 member
agencies best able to take it, showing why each one ranked and why every other agency
was excluded. It's advisory only: the sourcing team makes the call.

For FBSJ staff: start with the transition document, shared with FBSJ as a PDF
(what it does, quick-start guide, setup, test results). Its LaTeX source is
[`docs/transition/transition_document.tex`](docs/transition/transition_document.tex)
(build with `pdflatex`). Developers: see `CLAUDE.md` for
the spec and `docs/` for the brief and partner notes.

## How it works

```
donation ──► hard filters ──► weighted score ──► top k + reasons
             (matcher/filters.py)  (matcher/scoring.py)  (matcher/recommend.py)
```

- **Hard filters** reject an agency and record every reason. Rules: declines the
  category; not open before the shelf life runs out; (perishables) no distribution
  day before it spoils; not enough refrigerated or dry pallet space; pallets with no
  dock/liftgate on either side; 54 ft trailer with no dock. Plus staff-set filters:
  skip recent deliveries, require fridge/dock/truck, limit counties, exclude agencies.
- **Soft score** is a weight-normalized sum of five 0–1 factors: distance, strategic
  priority area (Salem), equity (days since last FBSJ delivery), delivery burden
  (no burden if the donor delivers or the agency can pick up with its own truck, or by
  car for half a pallet or less; if FBSJ has to deliver, the farther the agency is from
  the warehouse the lower the score), and capacity fit (lbs per person served). Weights live in `DEFAULT_WEIGHTS` and are sliders in the UI.
- **The LLM** (`matcher/llm.py`) never ranks. It only (1) turns a free-text
  description into form fields that staff then confirm, (2) rewrites the template
  reasons in plain English, falling back to the template if its output doesn't match
  the picks, and (3) turns "skip anyone we delivered to this week" into changes to
  the filters and weights, which are validated before the matcher reruns.
  Emails and phone numbers are stripped before any text is sent. Names can't be
  detected reliably, so the UI tells staff not to type them.
  **With FBSJ's Partner Master loaded, no agency data goes to the AI** (FBSJ's data
  terms): reasons come from the templates, and chat adjustments see only county names
  and zone numbers.

## The app

- **Match a donation**: enter the donation (or describe it), get the top 3–5 with
  reasons, a score breakdown per agency, and every excluded agency with why. Adjust
  in the sidebar, in the chat box, or with **Exclude and re-run** on any card. Then
  **Record the decision**: where the donation actually went (one of the picks,
  another agency, or not placed) and an optional reason. Rows go to
  `data/decisions.csv` (gitignored) in the same format as `past_donations.csv`, without
  the free-text notes, so `python eval/run_eval.py --donations data/decisions.csv`
  scores the matcher against real staff choices.
- **Equity check**: replays past donations (synthetic, or the recorded decisions)
  under the current sidebar weights and shows each county's share of agencies, of
  staff picks, and of #1 recommendations, plus which agencies get #1 most often. This
  is the proposal's "review recommendations by county against past donations", and it
  lets staff see what a weight change does before using it.
- **Quick entry (phones)**: Operations staff are often away from their computers
  (site visit notes), so phones open a short stacked form by default
  (`quick_entry.py`; `?view=quick` opens it anywhere, `?view=full` forces the full view).
  It shows the top 3 with reasons and a summary of what got ruled out, records where
  the donation went in one tap, and **Open in full view to adjust** carries the donation
  over. It uses the default settings and has no free-text notes field. With an API key,
  staff can dictate the description with the phone keyboard's mic.

## Run

```bash
python -m venv .venv && .venv/Scripts/pip install -e . pytest   # or: uv sync
cp .env.example .env    # optional: add ANTHROPIC_API_KEY for the chat features
.venv/Scripts/python -m pytest
.venv/Scripts/python eval/run_eval.py
.venv/Scripts/streamlit run app.py
```

Without an API key the app still works: you fill in the form, the reasons come from
the templates, and you adjust with the sidebar controls.

## Deploy (Streamlit Community Cloud)

The shared demo runs from this repo with entrypoint `app.py`, installing from
`requirements.txt`. No `ANTHROPIC_API_KEY` secret is set, so the Claude features are off.
Adding one in the app's Secrets turns them on, but anyone who can open the app would
then spend that key. On the cloud, `data/decisions.csv` lives on a temporary disk shared
by every viewer, and it's wiped on each redeploy.

## Data: FBSJ's Partner Master, or sample agencies

**FBSJ's agency list.** The app reads FBSJ's Partner Master export (`.xlsx`, one row per
agency) with `matcher/partner_master.py`. It looks for `data/private/partner_master.xlsx`
(gitignored, never pushed; set `MATCHER_PARTNER_MASTER` to use another path), and staff can
also upload one from the sidebar, which is read in memory and not saved. Only the columns
the matcher needs are read: contact names, phones, emails and street addresses are
skipped. Capacity ranges ("1-2 Commercial", "3-5 pallets") become pallets through
named constants at the top of that file; FBSJ should check them. Each agency's delivery
zone, vehicle type and map location come from the sheet.

**Sample agencies.** Without that file, the app uses `data/agencies.csv`: 28 made-up
agencies at real ZIPs in FBSJ's four counties, from `data/make_synthetic.py`, plus 80 past
donations. In the past donations, the "chosen" agency comes from a simulated staffer, a
different heuristic from the scorer. **So hit@k here only shows the pipeline runs end to
end. It is not a measure of quality.** The shared online demo uses this sample list.

## Eval (synthetic, default weights)

```
hit@3: 55.0%   hit@5: 76.2%
#1 picks by county: Salem 48, Gloucester 21, Camden 7, Burlington 4 (of 80)
```

The eval replays donations in date order and updates each agency's last-delivery
date as it goes. Without that, the equity factor never sees that an agency was just
served, and one agency got 59% of #1 picks.

**Open question for FBSJ:** the default Salem weight (0.20) puts a Salem agency at #1
in 60% of cases, though only 5 of 28 agencies are in Salem. At 0.10 it's 24%. How hard
to push Salem is a policy decision. Move the Salem slider with the Equity check tab
open, or run `python eval/run_eval.py --weights strategic_priority=0.1`, to compare.

## Known gaps
- `docs/scoping_doc.md` is a placeholder. The team's scoping doc wasn't available.
- ZIP distances are straight-line between approximate centroids (`matcher/geo.py`),
  not drive time.
- The Partner Master has no last-delivery date, so with FBSJ's list the equity factor
  treats every agency the same until decisions are recorded in the tool.
- Freezer space isn't used yet: there's no frozen food category.
- `accepts_categories` and `deliveries_per_month` are stored but not scored yet. The
  proposal's "community preferences" factor needs real data first: every synthetic
  agency has a blank `accepts_categories`, so scoring it now would change nothing.
- LLM calls use structured outputs (the current Sonnet rejects forced tool use); smoke-tested live on 2026-10-13.

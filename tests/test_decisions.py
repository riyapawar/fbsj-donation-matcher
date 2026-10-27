import csv
import sys
from datetime import datetime
from pathlib import Path

from conftest import make_agency, make_donation

from matcher.decisions import NOT_PLACED, append_decision, count_decisions, decision_row
from matcher.recommend import load_agencies, recommend

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "eval"))
import run_eval  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]


def _rec():
    agencies = [make_agency(agency_id="A1"), make_agency(agency_id="A2", zip="08108")]
    d = make_donation(notes="call Jane at the dock", reason_for_donation="Jane's store reset")
    return d, recommend(d, agencies)


def test_row_drops_free_text_and_records_rank():
    d, rec = _rec()
    second = rec.ranked[1].agency.agency_id
    row = decision_row(d, rec, second, "closer to their truck", now=datetime(2026, 11, 20, 9, 0))
    assert row["notes"] == "" and row["reason_for_donation"] == ""
    assert "Jane" not in str(row)
    assert row["chosen_rank"] == 2
    assert row["recommended_ids"] == ";".join(r.agency.agency_id for r in rec.ranked)
    assert row["recorded_at"] == "2026-11-20T09:00:00"


def test_not_placed_and_unlisted_get_rank_zero():
    d, rec = _rec()
    assert decision_row(d, rec, NOT_PLACED)["chosen_rank"] == 0
    assert decision_row(d, rec, "A99")["chosen_rank"] == 0


def test_append_writes_header_once(tmp_path):
    d, rec = _rec()
    path = tmp_path / "decisions.csv"
    assert count_decisions(path) == 0
    append_decision(path, decision_row(d, rec, "A1"))
    append_decision(path, decision_row(d, rec, NOT_PLACED))
    with path.open() as f:
        rows = list(csv.DictReader(f))
    assert len(rows) == 2 and count_decisions(path) == 2
    assert rows[0]["chosen_agency_id"] == "A1"


def test_eval_replays_logged_decisions_and_skips_not_placed(tmp_path):
    agencies = load_agencies(ROOT / "data" / "agencies.csv")
    d = make_donation(location_zip="08102")
    rec = recommend(d, agencies)
    path = tmp_path / "decisions.csv"
    append_decision(path, decision_row(d, rec, rec.ranked[0].agency.agency_id))
    append_decision(path, decision_row(d, rec, NOT_PLACED))
    r = run_eval.run(ROOT / "data" / "agencies.csv", path)
    assert r["n"] == 1 and r["hit3"] == 1.0

"""Log what the sourcing team actually decided, for weight tuning and eval.

Rows use the same columns as past_donations.csv (donation fields +
chosen_agency_id), so `eval/run_eval.py --donations data/decisions.csv`
scores the matcher against real staff choices. Free-text donation fields
(notes, reason_for_donation) are never written: they could hold a donor's name.
"""

from __future__ import annotations

import csv
import json
from datetime import datetime
from pathlib import Path

from .recommend import Recommendation
from .schemas import Donation

NOT_PLACED = ""  # chosen_agency_id when it went to the warehouse or was declined

DROPPED_FIELDS = ("notes", "reason_for_donation")
EXTRA_FIELDS = ["chosen_agency_id", "chosen_rank", "recommended_ids", "staff_note", "weights", "recorded_at"]
COLUMNS = list(Donation.model_fields) + EXTRA_FIELDS


def decision_row(
    donation: Donation, rec: Recommendation, chosen_agency_id: str, staff_note: str = "",
    now: datetime | None = None,
) -> dict:
    ids = [r.agency.agency_id for r in rec.ranked]
    row = donation.model_dump(mode="json")
    for k in DROPPED_FIELDS:
        row[k] = ""
    row |= {
        "chosen_agency_id": chosen_agency_id,
        # 1-based rank in what the tool showed; 0 = picked someone not shown, or not placed.
        "chosen_rank": ids.index(chosen_agency_id) + 1 if chosen_agency_id in ids else 0,
        "recommended_ids": ";".join(ids),
        "staff_note": staff_note,
        "weights": json.dumps(rec.weights, sort_keys=True),
        "recorded_at": (now or datetime.now()).isoformat(timespec="seconds"),
    }
    return row


def append_decision(path: str | Path, row: dict) -> None:
    path = Path(path)
    new = not path.exists() or path.stat().st_size == 0
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=COLUMNS)
        if new:
            w.writeheader()
        w.writerow({k: row.get(k, "") for k in COLUMNS})


def count_decisions(path: str | Path) -> int:
    path = Path(path)
    if not path.exists():
        return 0
    with path.open(encoding="utf-8") as f:
        return max(sum(1 for _ in f) - 1, 0)

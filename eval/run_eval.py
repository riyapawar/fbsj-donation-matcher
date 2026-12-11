"""hit@3 / hit@5 against past_donations.csv, plus a fairness check on where
recommendations go.

Run:  python eval/run_eval.py [--weights distance=0.5,equity=0.1]
"""

from __future__ import annotations

import argparse
import sys
from collections import Counter
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from matcher.filters import apply_filters  # noqa: E402
from matcher.recommend import load_agencies, recommend  # noqa: E402
from matcher.schemas import Donation  # noqa: E402

DONATION_FIELDS = list(Donation.model_fields)


def parse_weights(s: str | None) -> dict[str, float] | None:
    if not s:
        return None
    return {k: float(v) for k, v in (p.split("=") for p in s.split(","))}


def run(agencies_or_path, donations_path: Path, weights=None) -> dict:
    """agencies_or_path: a list of Agency, or the path of an agencies CSV."""
    agencies = (agencies_or_path if isinstance(agencies_or_path, list)
                else load_agencies(agencies_or_path))
    by_id = {a.agency_id: a for a in agencies}
    df = pd.read_csv(donations_path, dtype={"location_zip": str})
    df = df.astype(object).where(df.notna(), None)
    # Decisions logged from the app may record "not placed with an agency"
    # (blank chosen_agency_id); there's nothing to hit, so leave them out.
    df = df[df["chosen_agency_id"].notna()]
    # Replay history in date order: each chosen agency's last_fbsj_delivery_date
    # moves forward as it receives donations, so the equity score sees the same
    # state staff would have seen that day (not a frozen end-of-period snapshot).
    df = df.sort_values("available_date", kind="stable")

    hits3 = hits5 = 0
    filtered_out: list[tuple[int, str, list[str]]] = []
    top1_county: Counter = Counter()
    topk_county: Counter = Counter()
    top1_agency: Counter = Counter()
    chosen_county: Counter = Counter()

    for i, row in df.iterrows():
        d = Donation.model_validate({k: row[k] for k in DONATION_FIELDS})
        chosen = row["chosen_agency_id"]
        agencies = list(by_id.values())
        rec = recommend(d, agencies, weights=weights, top_k=5)
        ids = [r.agency.agency_id for r in rec.ranked]
        hits3 += chosen in ids[:3]
        hits5 += chosen in ids[:5]
        if chosen in by_id:
            a = by_id[chosen]
            chosen_county[a.county] += 1
            _, rejected = apply_filters(d, [a])
            if rejected:
                filtered_out.append((i, chosen, rejected[0].reasons))
            if a.last_fbsj_delivery_date is None or a.last_fbsj_delivery_date < d.available_date:
                by_id[chosen] = a.model_copy(update={"last_fbsj_delivery_date": d.available_date})
        if rec.ranked:
            top1_county[rec.ranked[0].agency.county] += 1
            top1_agency[rec.ranked[0].agency.agency_id] += 1
        for r in rec.ranked:
            topk_county[r.agency.county] += 1

    n = len(df)
    return dict(
        n=n, hit3=hits3 / n if n else 0.0, hit5=hits5 / n if n else 0.0, filtered_out=filtered_out,
        top1_county=top1_county, topk_county=topk_county, chosen_county=chosen_county,
        top1_agency=top1_agency, agency_county=Counter(a.county for a in agencies),
    )


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--agencies", default=ROOT / "data" / "agencies.csv", type=Path)
    ap.add_argument("--donations", default=ROOT / "data" / "past_donations.csv", type=Path)
    ap.add_argument("--weights", help="e.g. distance=0.5,strategic_priority=0.1")
    args = ap.parse_args()

    r = run(args.agencies, args.donations, parse_weights(args.weights))
    print(f"donations: {r['n']}")
    print(f"hit@3: {r['hit3']:.1%}")
    print(f"hit@5: {r['hit5']:.1%}")

    if r["filtered_out"]:
        print(f"\nchosen agency rejected by a hard filter in {len(r['filtered_out'])} case(s):")
        for i, aid, reasons in r["filtered_out"]:
            print(f"  row {i}: {aid}: {'; '.join(reasons)}")

    print("\nper-county breakdown")
    print(f"  {'county':<12}{'agencies':>9}{'chosen':>8}{'top-1':>7}{'in top-5':>10}")
    for county in sorted(r["agency_county"]):
        print(f"  {county:<12}{r['agency_county'][county]:>9}{r['chosen_county'][county]:>8}"
              f"{r['top1_county'][county]:>7}{r['topk_county'][county]:>10}")

    total_top1 = sum(r["top1_agency"].values())
    print("\nmost frequent #1 picks (concentration check)")
    for aid, c in r["top1_agency"].most_common(5):
        print(f"  {aid}: {c} ({c / total_top1:.0%} of donations)")
    print(f"  distinct agencies ever ranked #1: {len(r['top1_agency'])} of {sum(r['agency_county'].values())}")


if __name__ == "__main__":
    main()

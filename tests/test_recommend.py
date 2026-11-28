from conftest import make_agency, make_donation

from matcher.filters import Constraints
from matcher.recommend import recommend


def _agencies():
    return [
        make_agency(agency_id="NEAR", zip="08110"),
        make_agency(agency_id="MID", zip="08096"),
        make_agency(agency_id="FAR", zip="08079", county="Salem"),
        make_agency(agency_id="NOFRIDGE", zip="08110", refrigerated_storage_pallets=0),
    ]


def test_top_k_and_excluded_are_reported():
    d = make_donation(food_category="dairy", perishable=True, shelf_life_days=7)
    rec = recommend(d, _agencies(), top_k=2)
    assert len(rec.ranked) == 2
    assert [r.rank for r in rec.ranked] == [1, 2]
    assert [x.agency.agency_id for x in rec.excluded] == ["NOFRIDGE"]


def test_ranking_is_deterministic_with_ties():
    d = make_donation()
    twins = [make_agency(agency_id=i) for i in ("B", "A", "C")]
    assert [r.agency.agency_id for r in recommend(d, twins).ranked] == ["A", "B", "C"]


def test_strategic_weight_moves_salem_up():
    d = make_donation()
    base = [r.agency.agency_id for r in recommend(d, _agencies()).ranked]
    assert base[0] == "NEAR"
    salem = make_agency(agency_id="FAR", zip="08079", county="Salem", strategic_priority_area=True)
    boosted = recommend(d, [*_agencies()[:2], salem], weights={"strategic_priority": 2.0})
    assert boosted.ranked[0].agency.agency_id == "FAR"


def test_constraint_rerun_excludes_agency():
    d = make_donation()
    rec = recommend(d, _agencies(), constraints=Constraints(exclude_agency_ids=["NEAR"]))
    assert "NEAR" not in [r.agency.agency_id for r in rec.ranked]
    assert any(x.agency.agency_id == "NEAR" for x in rec.excluded)


def test_every_pick_has_a_reason():
    rec = recommend(make_donation(), _agencies())
    assert all(r.reason and "mi away" in r.reason for r in rec.ranked)


def test_warnings_for_risky_donations():
    d = make_donation(food_category="produce", perishable=True, shelf_life_days=1,
                      condition="soft", has_inspection_report=False)
    w = recommend(d, _agencies()).warnings
    assert any("soft" in x for x in w)
    assert any("inspection" in x for x in w)


def test_empty_result_explains_itself():
    d = make_donation()
    rec = recommend(d, _agencies(), constraints=Constraints(only_counties=["Atlantic"]))
    assert rec.ranked == []
    assert any("No agency passed" in x for x in rec.warnings)


def test_reason_never_shows_negative_days():
    from datetime import date

    a = make_agency(agency_id="X", last_fbsj_delivery_date=date(2026, 11, 20))
    rec = recommend(make_donation(), [a])
    assert "FBSJ just delivered" in rec.ranked[0].reason
    assert "-" not in rec.ranked[0].reason.split("mi away")[1]

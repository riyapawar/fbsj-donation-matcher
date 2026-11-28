from datetime import date

import pytest
from conftest import make_agency, make_donation

from matcher import scoring as s
from matcher.geo import UnknownZip, miles_between


def test_distance_closer_is_better():
    assert s.distance_score(0) == 1.0
    assert s.distance_score(10) > s.distance_score(30)
    assert s.distance_score(500) == 0.0


def test_miles_between_known_zips():
    assert miles_between("08110", "08110") == 0
    # Pennsauken to Salem is roughly 35-40 miles as the crow flies.
    assert 30 < miles_between("08110", "08079") < 45


def test_unknown_zip_raises():
    with pytest.raises(UnknownZip):
        miles_between("08110", "99999")


def test_strategic_priority():
    assert s.strategic_score(make_agency(strategic_priority_area=True)) == 1.0
    assert s.strategic_score(make_agency(strategic_priority_area=False)) == 0.0


def test_equity_longer_since_delivery_is_better():
    assert s.equity_score(2) < s.equity_score(20) < s.equity_score(30) == 1.0
    assert s.equity_score(400) == 1.0
    assert s.equity_score(None) == 1.0


def test_delivery_burden_penalizes_fbsj_delivery_to_truckless_agency():
    d = make_donation(donor_can_deliver=False)
    assert s.delivery_burden_score(d, make_agency(has_truck=False)) == 0.0
    assert s.delivery_burden_score(d, make_agency(has_truck=True)) == 1.0


def test_delivery_burden_none_when_donor_delivers():
    d = make_donation(donor_can_deliver=True)
    assert s.delivery_burden_score(d, make_agency(has_truck=False)) == 1.0


def test_capacity_fit_band():
    assert s.capacity_fit_score(5) == 1.0
    assert s.capacity_fit_score(0.5) == pytest.approx(0.5)
    assert s.capacity_fit_score(20) == pytest.approx(0.5)
    assert s.capacity_fit_score(100) == 0.0
    assert s.capacity_fit_score(None) == 0.0


def test_score_total_is_weighted_mean_and_in_unit_range():
    b = s.score(make_donation(), make_agency())
    assert 0 <= b.total <= 1
    assert b.total == pytest.approx(sum(b.contributions.values()))


def test_weights_are_normalized():
    d, a = make_donation(), make_agency()
    doubled = {k: 2 * v for k, v in s.DEFAULT_WEIGHTS.items()}
    assert s.score(d, a, doubled).total == pytest.approx(s.score(d, a).total)


def test_zeroing_a_weight_removes_its_influence():
    d = make_donation()
    salem = make_agency(strategic_priority_area=True)
    plain = make_agency(strategic_priority_area=False)
    w = {"strategic_priority": 0.0}
    assert s.score(d, salem, w).total == pytest.approx(s.score(d, plain, w).total)


def test_bad_weights_rejected():
    with pytest.raises(ValueError):
        s.score(make_donation(), make_agency(), {"vibes": 1.0})
    with pytest.raises(ValueError):
        s.score(make_donation(), make_agency(), {"distance": -1})


def test_breakdown_facts():
    d = make_donation(quantity_lbs=1000, donor_can_deliver=False)
    a = make_agency(people_served_per_distribution=200, has_truck=False, last_fbsj_delivery_date=date(2026, 11, 6))
    b = s.score(d, a)
    assert b.lbs_per_person == 5
    assert b.days_since_delivery == 10
    assert b.fbsj_must_deliver is True


def test_delivery_after_donation_date_never_negative():
    d = make_donation()
    a = make_agency(last_fbsj_delivery_date=date(2026, 11, 20))  # after the donation date
    b = s.score(d, a)
    assert b.days_since_delivery == 0
    assert b.components["equity"] == 0.0

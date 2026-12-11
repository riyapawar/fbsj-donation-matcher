from datetime import date

from conftest import MONDAY, make_agency, make_donation

from matcher import filters as f
from matcher.filters import Constraints, apply_filters

C = Constraints()


# does_not_decline_category

def test_declined_category_rejected():
    d = make_donation(food_category="produce", perishable=True, shelf_life_days=5)
    a = make_agency(declines_categories=["produce"])
    assert "declines produce" in f.does_not_decline_category(d, a, C)


def test_other_declined_category_passes():
    d = make_donation(food_category="protein")
    assert f.does_not_decline_category(d, make_agency(declines_categories=["produce"]), C) is None


# open_before_shelf_life_ends

def test_closed_for_whole_shelf_life_rejected():
    # Monday donation, 2-day shelf life covers Mon-Wed; agency only open Thu/Fri.
    d = make_donation(shelf_life_days=2)
    assert f.open_before_shelf_life_ends(d, make_agency(days_open=["Thu", "Fri"]), C)


def test_open_on_last_day_of_shelf_life_passes():
    d = make_donation(shelf_life_days=2)
    assert f.open_before_shelf_life_ends(d, make_agency(days_open=["Wed"]), C) is None


def test_long_shelf_life_any_open_day_passes():
    d = make_donation(shelf_life_days=365)
    assert f.open_before_shelf_life_ends(d, make_agency(days_open=["Sun"]), C) is None


def test_zero_shelf_life_needs_same_day():
    d = make_donation(shelf_life_days=0)
    assert f.open_before_shelf_life_ends(d, make_agency(days_open=["Tue"]), C)
    assert f.open_before_shelf_life_ends(d, make_agency(days_open=["Mon"]), C) is None


# distributes_before_spoilage

def test_perishable_needs_distribution_in_window():
    d = make_donation(food_category="dairy", perishable=True, shelf_life_days=1)
    a = make_agency(days_open=["Mon", "Tue"], distribution_days=["Sat"])
    assert "no distribution day" in f.distributes_before_spoilage(d, a, C)


def test_distribution_before_first_receiving_day_rejected():
    # Mon donation, 3-day shelf life (Mon-Thu). Can only receive Thu, but the
    # last distribution in the window is Tue: food would sit until next Tue.
    d = make_donation(food_category="produce", perishable=True, shelf_life_days=3)
    a = make_agency(days_open=["Thu"], distribution_days=["Tue"])
    assert f.open_before_shelf_life_ends(d, a, C) is None
    assert "after its last distribution day" in f.distributes_before_spoilage(d, a, C)


def test_receive_and_distribute_same_day_passes():
    d = make_donation(food_category="produce", perishable=True, shelf_life_days=3)
    a = make_agency(days_open=["Wed"], distribution_days=["Wed"])
    assert f.distributes_before_spoilage(d, a, C) is None


def test_distribution_after_receiving_passes():
    d = make_donation(food_category="produce", perishable=True, shelf_life_days=3)
    a = make_agency(days_open=["Mon", "Thu"], distribution_days=["Tue"])
    assert f.distributes_before_spoilage(d, a, C) is None


def test_non_perishable_ignores_distribution_days():
    d = make_donation(shelf_life_days=1)
    assert f.distributes_before_spoilage(d, make_agency(distribution_days=["Sat"]), C) is None


# refrigerated_capacity

def test_perishable_without_fridge_rejected():
    d = make_donation(perishable=True, food_category="dairy", shelf_life_days=7, pallets=1)
    assert f.refrigerated_capacity(d, make_agency(refrigerated_storage_pallets=0), C) == "no refrigerated storage"


def test_perishable_needs_fridge_space_for_every_pallet():
    d = make_donation(perishable=True, food_category="dairy", shelf_life_days=7, pallets=3)
    assert "needs 3" in f.refrigerated_capacity(d, make_agency(refrigerated_storage_pallets=2), C)
    assert f.refrigerated_capacity(d, make_agency(refrigerated_storage_pallets=3), C) is None


def test_perishable_cases_still_need_some_fridge():
    d = make_donation(perishable=True, food_category="dairy", shelf_life_days=7, pallets=0)
    assert f.refrigerated_capacity(d, make_agency(refrigerated_storage_pallets=0), C)


def test_shelf_stable_ignores_fridge():
    assert f.refrigerated_capacity(make_donation(), make_agency(refrigerated_storage_pallets=0), C) is None


# dry_capacity

def test_dry_capacity():
    d = make_donation(pallets=5)
    assert f.dry_capacity(d, make_agency(dry_storage_pallets=4), C)
    assert f.dry_capacity(d, make_agency(dry_storage_pallets=5), C) is None


# can_unload_pallets

def test_pallets_without_dock_or_liftgate_rejected():
    d = make_donation(pallets=2, donor_has_liftgate=False)
    a = make_agency(has_loading_dock=False, has_liftgate=False)
    assert "loading dock or liftgate" in f.can_unload_pallets(d, a, C)


def test_donor_liftgate_means_ground_delivery_ok():
    d = make_donation(pallets=2, donor_has_liftgate=True)
    assert f.can_unload_pallets(d, make_agency(has_loading_dock=False, has_liftgate=False), C) is None


def test_agency_liftgate_is_enough():
    d = make_donation(pallets=2, donor_has_liftgate=False)
    assert f.can_unload_pallets(d, make_agency(has_loading_dock=False, has_liftgate=True), C) is None


def test_unloading_rule_only_when_donor_delivers():
    # Donor isn't bringing it, so the donor truck's missing liftgate doesn't matter.
    d = make_donation(pallets=2, donor_has_liftgate=False, donor_can_deliver=False)
    assert f.can_unload_pallets(d, make_agency(has_loading_dock=False, has_liftgate=False), C) is None


def test_no_pallets_no_unloading_rule():
    d = make_donation(pallets=0, donor_has_liftgate=False)
    assert f.can_unload_pallets(d, make_agency(has_loading_dock=False, has_liftgate=False), C) is None


# can_receive_54ft_trailer

def test_54ft_trailer_needs_dock():
    d = make_donation(requires_54ft_trailer=True)
    assert f.can_receive_54ft_trailer(d, make_agency(has_loading_dock=False, has_liftgate=True), C)
    assert f.can_receive_54ft_trailer(d, make_agency(has_loading_dock=True), C) is None


# not_recently_delivered (staff constraint)

def test_skip_recent_delivery():
    d = make_donation()
    a = make_agency(last_fbsj_delivery_date=date(2026, 11, 13))  # 3 days before MONDAY
    assert f.not_recently_delivered(d, a, Constraints(skip_delivered_within_days=7))
    assert f.not_recently_delivered(d, a, Constraints(skip_delivered_within_days=2)) is None
    assert f.not_recently_delivered(d, a, C) is None


def test_delivery_dated_after_donation_counts_as_just_delivered():
    d = make_donation()
    a = make_agency(last_fbsj_delivery_date=date(2026, 11, 20))  # after MONDAY
    assert f.days_since_delivery(d, a) == 0
    assert f.not_recently_delivered(d, a, Constraints(skip_delivered_within_days=7))


def test_skip_recent_ignores_agencies_never_delivered():
    a = make_agency(last_fbsj_delivery_date=None)
    assert f.not_recently_delivered(make_donation(), a, Constraints(skip_delivered_within_days=7)) is None


# staff_requirements

def test_staff_require_refrigeration_applies_to_shelf_stable_too():
    c = Constraints(require_refrigeration=True)
    assert f.staff_requirements(make_donation(), make_agency(refrigerated_storage_pallets=0), c)


def test_staff_require_dock_and_truck():
    assert f.staff_requirements(make_donation(), make_agency(has_loading_dock=False), Constraints(require_loading_dock=True))
    assert f.staff_requirements(make_donation(), make_agency(has_truck=False), Constraints(require_truck=True))


# county_and_exclusions

def test_only_counties_case_insensitive():
    c = Constraints(only_counties=["salem"])
    assert f.county_and_exclusions(make_donation(), make_agency(county="Camden"), c)
    assert f.county_and_exclusions(make_donation(), make_agency(county="Salem"), c) is None


def test_exclude_agency_ids():
    c = Constraints(exclude_agency_ids=["A1"])
    assert f.county_and_exclusions(make_donation(), make_agency(agency_id="A1"), c) == "excluded by staff"


# apply_filters

def test_apply_filters_collects_all_reasons():
    d = make_donation(food_category="dairy", perishable=True, shelf_life_days=3, pallets=2, donor_has_liftgate=False)
    bad = make_agency(
        agency_id="BAD", declines_categories=["dairy"], refrigerated_storage_pallets=0,
        has_loading_dock=False, has_liftgate=False,
    )
    good = make_agency(agency_id="GOOD")
    kept, rejected = apply_filters(d, [bad, good])
    assert [a.agency_id for a in kept] == ["GOOD"]
    assert len(rejected) == 1 and len(rejected[0].reasons) == 3


# monthly schedules ("3rd SA" in FBSJ's Partner Master)

def test_day_tokens_for_a_date():
    # Nov 21 2026 is the 3rd Saturday of the month; Nov 28 is the 4th and last.
    assert f.day_tokens(date(2026, 11, 21)) == {"Sat", "Sat#3"}
    assert f.day_tokens(date(2026, 11, 28)) == {"Sat", "Sat#4", "Sat#L"}


def test_third_saturday_distribution_inside_window_passes():
    d = make_donation(food_category="produce", perishable=True, shelf_life_days=5, pallets=1)
    a = make_agency(days_open=["Sat#3"], distribution_days=["Sat#3"])
    assert f.distributes_before_spoilage(d, a, C) is None  # Mon Nov 16 + 5 days reaches Sat Nov 21


def test_fourth_saturday_outside_window_rejected_with_readable_days():
    d = make_donation(food_category="produce", perishable=True, shelf_life_days=5, pallets=1)
    a = make_agency(days_open=["Sat#4"], distribution_days=["Sat#4"])
    reason = f.distributes_before_spoilage(d, a, C)
    assert reason and "4th Sat" in reason


def test_monthly_schedule_looks_beyond_one_week_for_shelf_stable():
    d = make_donation(shelf_life_days=60)
    a = make_agency(days_open=["Sat#L"], distribution_days=["Sat#L"])
    assert f.open_before_shelf_life_ends(d, a, C) is None


def test_unknown_day_token_rejected():
    import pytest
    from pydantic import ValidationError
    with pytest.raises(ValidationError):
        make_agency(days_open=["Saturday"])


# household fridges and delivery zones (Partner Master fields)

def test_household_fridge_takes_cases_not_pallets():
    cases = make_donation(food_category="dairy", perishable=True, shelf_life_days=7, pallets=0)
    pallet = make_donation(food_category="dairy", perishable=True, shelf_life_days=7, pallets=1)
    a = make_agency(refrigerated_storage_pallets=0, has_household_fridge=True)
    assert f.refrigerated_capacity(cases, a, C) is None
    assert "household" in f.refrigerated_capacity(pallet, a, C)


def test_only_zones():
    d = make_donation()
    c = Constraints(only_zones=["2"])
    assert f.county_and_exclusions(d, make_agency(delivery_zone="2"), c) is None
    assert "zone 6" in f.county_and_exclusions(d, make_agency(delivery_zone="6"), c)
    assert "no delivery zone" in f.county_and_exclusions(d, make_agency(), c)

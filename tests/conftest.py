from datetime import date

import pytest

from matcher.schemas import Agency, Donation

MONDAY = date(2026, 11, 16)


def make_donation(**kw) -> Donation:
    base = dict(
        location_zip="08110",
        food_category="shelf_stable",
        perishable=False,
        shelf_life_days=365,
        quantity_lbs=1000,
        pallets=1,
        condition="good",
        has_inspection_report=True,
        requires_54ft_trailer=False,
        donor_has_liftgate=True,
        donor_can_deliver=True,
        available_date=MONDAY,
    )
    base.update(kw)
    return Donation(**base)


def make_agency(**kw) -> Agency:
    base = dict(
        agency_id="A1",
        name="Test Pantry",
        county="Camden",
        zip="08102",
        days_open=["Mon", "Wed", "Fri"],
        distribution_days=["Wed"],
        has_truck=True,
        has_loading_dock=True,
        has_liftgate=False,
        refrigerated_storage_pallets=2,
        dry_storage_pallets=4,
        people_served_per_distribution=200,
        volunteers=10,
        last_fbsj_delivery_date=date(2026, 10, 1),
        deliveries_per_month=2,
        accepts_categories=[],
        declines_categories=[],
        strategic_priority_area=False,
    )
    base.update(kw)
    return Agency(**base)


@pytest.fixture
def donation():
    return make_donation()


@pytest.fixture
def agency():
    return make_agency()

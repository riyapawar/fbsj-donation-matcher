"""Partner Master loader, on a tiny made-up table shaped like FBSJ's sheet
(the real file is never committed)."""

import pandas as pd
import pytest

from matcher import partner_master as pm

ROW = {
    "AgencyRef#": "900-P", "PartnerName": None, "PartnerType": "Pantry", "CurrentStatus": "Open",
    "Size": "Medium", "FictionalHHServe#": "150", "City": "Salem", "ZipCode": "08079",
    "County": "SA", "CountyFullName": "Salem", "DeliveryZone": "6",
    "ReceivingNotes": None, "DistroDays": "2nd TH;4th TH", "Refrigeration": "1-2 Commercial;1 Walk-in",
    "Transporation": "Personal vehicle(s)", "Vehicle Specs": "Lift-gate",
    "MixedPalletsHold": "1-2 pallets", "MixedPalletsJIT": "3-5 pallets", "Single-ItemBulkBins": None,
    "Latitude": 39.57, "Longitude": -75.47,
    "MainContact": "Should Never Load", "MainContactEmail": "x@example.org", "SitePhoneNumber": "555-0100",
}


def _load(**over):
    agencies, notes = pm.agencies_from_frame(pd.DataFrame([{**ROW, **over}]))
    return agencies, notes


@pytest.mark.parametrize("text,days", [
    ("3rd SA", ["Sat#3"]),
    ("Monday;Tuesday", ["Mon", "Tue"]),
    ("M-F", ["Mon", "Tue", "Wed", "Thu", "Fri"]),
    ("TU 11AM-2PM, F 9AM-12PM", ["Tue", "Fri"]),       # time dashes aren't day ranges
    ("1st and 3rd TU 11AM-2PM", ["Tue#1", "Tue#3"]),
    ("Last SA", ["Sat#L"]),
    ("Alternating Sat 9AM-11AM", ["Sat"]),
    ("", []),
    (None, []),
])
def test_parse_days(text, days):
    assert pm.parse_days(text) == days


def test_fridge_ranges():
    assert pm.fridge("1-2 Commercial") == (1, False)     # 1.5 fridges x 0.5 pallet
    assert pm.fridge("1 Walk-in") == (3, False)
    assert pm.fridge("3-5 HH;") == (0, True)
    assert pm.fridge(None) == (0, False)


def test_row_maps_to_agency():
    (a,), _ = _load()
    assert a.agency_id == "900-P" and a.name == "Pantry 900-P, Salem"
    assert a.county == "Salem" and a.strategic_priority_area
    assert a.distribution_days == ["Thu#2", "Thu#4"]
    assert a.days_open == a.distribution_days        # no receiving notes -> distribution days
    assert a.refrigerated_storage_pallets == 4        # 1 commercial-range + 1 walk-in
    assert a.dry_storage_pallets == 3
    assert a.people_served_per_distribution == 150
    assert a.has_personal_vehicle and not a.has_truck and a.has_liftgate and not a.has_loading_dock
    assert a.delivery_zone == "6" and a.lat == pytest.approx(39.57)


def test_contact_columns_never_read():
    (a,), _ = _load()
    dumped = str(a.model_dump())
    assert "Should Never Load" not in dumped and "example.org" not in dumped and "555" not in dumped


def test_owned_truck_and_pet_pantry():
    (a,), _ = _load(**{"Transporation": "Own 1 van/box truck (unrefrigerated)", "PartnerType": "PetPantry"})
    assert a.has_truck
    assert set(a.declines_categories) == {"produce", "protein", "dairy", "shelf_stable", "mixed"}


def test_rented_truck_is_not_a_truck():
    (a,), _ = _load(**{"Transporation": "Rent van/box truck (unrefrigerated)"})
    assert not a.has_truck


def test_closed_agency_skipped_with_note():
    agencies, notes = _load(CurrentStatus="Closed")
    assert agencies == [] and "Closed" in notes[0]


def test_size_band_when_household_count_missing():
    (a,), _ = _load(**{"FictionalHHServe#": None, "Size": "Large"})
    assert a.people_served_per_distribution == 350


def test_locate_adds_new_zips_and_skips_unlocatable():
    (a,), _ = _load(ZipCode="08999", Latitude=39.6, Longitude=-75.2)
    (b,), _ = _load(**{"AgencyRef#": "901-P", "ZipCode": "08998", "Latitude": None, "Longitude": None})
    kept, notes = pm.locate([a, b])
    from matcher.geo import ZIP_CENTROIDS
    assert "08999" in ZIP_CENTROIDS
    assert [x.agency_id for x in kept] == ["900-P"] and "901-P" in notes[0]
    del ZIP_CENTROIDS["08999"]

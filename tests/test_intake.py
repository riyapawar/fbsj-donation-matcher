from datetime import date

import pytest
from pydantic import ValidationError

from matcher.intake import donation_from_form, form_values_from_parse, is_phone


def test_parse_values_get_prefix_casts_and_dates():
    found = {"pallets": "2", "quantity_lbs": 2400, "available_date": "2026-11-10", "location_zip": "08002"}
    out = form_values_from_parse(found, "q_")
    assert out == {"q_pallets": 2, "q_quantity_lbs": 2400.0,
                   "q_available_date": date(2026, 11, 10), "q_location_zip": "08002"}


def test_unreadable_parsed_date_is_dropped():
    assert form_values_from_parse({"available_date": "next Tuesday"}, "f_") == {}


def test_parse_values_limited_to_shown_fields():
    out = form_values_from_parse({"notes": "call Pat", "pallets": 1}, "q_", fields=["pallets"])
    assert out == {"q_pallets": 1}


def _state(**kw):
    base = {"x_location_zip": "08085", "x_food_category": "produce", "x_perishable": True,
            "x_shelf_life_days": 3, "x_quantity_lbs": 2400.0, "x_pallets": 3,
            "x_available_date": date(2026, 11, 16)}
    return base | kw


def test_donation_from_form_scrubs_free_text():
    d = donation_from_form(_state(x_notes="ring 609-555-0123"), "x_", lambda t: t.replace("609-555-0123", "[phone]"))
    assert d.notes == "ring [phone]" and d.pallets == 3


def test_donation_from_form_blank_fields_use_defaults():
    d = donation_from_form(_state(x_condition="", x_notes=None), "x_", str)
    assert d.condition == "good" and d.notes is None


def test_donation_from_form_rejects_zip_outside_service_area():
    with pytest.raises(ValueError, match="service-area"):
        donation_from_form(_state(x_location_zip="99999"), "x_", str)


def test_donation_from_form_validates():
    with pytest.raises(ValidationError):
        donation_from_form(_state(x_quantity_lbs=0.0), "x_", str)


@pytest.mark.parametrize("ua, phone", [
    ("Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) AppleWebKit/605.1.15 Mobile/15E148", True),
    ("Mozilla/5.0 (Linux; Android 15; Pixel 9) AppleWebKit/537.36 Chrome/131.0 Mobile Safari/537.36", True),
    ("Mozilla/5.0 (Linux; Android 15; SM-X710) AppleWebKit/537.36 Chrome/131.0 Safari/537.36", False),  # tablet
    ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/131.0 Safari/537.36", False),
    ("", False),
    (None, False),
])
def test_is_phone(ua, phone):
    assert is_phone(ua) is phone

"""Headless UI smoke test (no API key, no browser) via streamlit.testing."""

from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

APP = str(Path(__file__).resolve().parents[1] / "app.py")


@pytest.fixture
def at(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.setattr("dotenv.load_dotenv", lambda *a, **k: None)
    app = AppTest.from_file(APP, default_timeout=30)
    app.run()
    assert not app.exception
    return app


def _submit(at):
    next(b for b in at.button if b.label == "Find agencies").click()


def _fill_produce(at):
    at.text_input(key="f_location_zip").set_value("08085")
    at.selectbox(key="f_food_category").set_value("produce")
    at.number_input(key="f_quantity_lbs").set_value(2400.0)
    at.number_input(key="f_pallets").set_value(3)
    at.number_input(key="f_shelf_life_days").set_value(3)
    at.selectbox(key="f_condition").set_value("soft")
    at.checkbox(key="f_perishable").check()
    _submit(at)
    at.run()
    assert not at.exception, at.exception


def _text(at) -> str:
    parts = [m.value for m in at.markdown] + [w.value for w in at.warning] + [e.value for e in at.error]
    return "\n".join(str(p) for p in parts)


def test_form_to_recommendations(at):
    _fill_produce(at)
    text = _text(at)
    assert "1. " in text and "County" in text
    assert "soft" in text  # soft-produce warning shown
    assert len(at.dataframe) >= 1  # excluded table / breakdowns render


def test_sidebar_constraint_reruns(at):
    _fill_produce(at)
    first = [m.value for m in at.markdown if m.value.startswith("**1. ")]
    at.multiselect(key="c_counties").set_value(["Salem"])
    at.run()
    assert not at.exception
    picks = [m.value for m in at.markdown if m.value.startswith("**")]
    assert picks and all("Salem County" in p for p in picks), picks
    assert first


def test_bad_zip_is_reported(at):
    at.text_input(key="f_location_zip").set_value("99999")
    at.number_input(key="f_quantity_lbs").set_value(100.0)
    _submit(at)
    at.run()
    assert any("ZIP" in e.value for e in at.error)

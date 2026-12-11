"""Headless UI smoke test (no API key, no browser) via streamlit.testing."""

from datetime import date
from pathlib import Path

import pandas as pd
import pytest
from streamlit.testing.v1 import AppTest

APP = str(Path(__file__).resolve().parents[1] / "app.py")
# Fixed donation date: results depend on the weekday (which pantries are open
# within the shelf life), so tests must not use today.
MONDAY = date(2026, 11, 16)


@pytest.fixture
def decisions_path(tmp_path):
    return tmp_path / "decisions.csv"


@pytest.fixture(autouse=True)
def sample_agencies_only(monkeypatch):
    # Never pick up a real FBSJ spreadsheet that happens to be on this computer.
    monkeypatch.setenv("MATCHER_PARTNER_MASTER", "no-such-file.xlsx")


@pytest.fixture
def at(monkeypatch, decisions_path):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.setenv("MATCHER_DECISIONS_PATH", str(decisions_path))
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
    at.date_input(key="f_available_date").set_value(MONDAY)
    _submit(at)
    at.run()
    assert not at.exception, at.exception


def _text(at) -> str:
    parts = [m.value for m in at.markdown] + [w.value for w in at.warning] + [e.value for e in at.error]
    return "\n".join(str(p) for p in parts)


def test_parsed_date_fills_the_date_input(monkeypatch, decisions_path):
    # The LLM returns available_date as an ISO string; the form needs a date object.
    import streamlit as st

    monkeypatch.setenv("MATCHER_DECISIONS_PATH", str(decisions_path))
    monkeypatch.setattr("matcher.llm.get_client", lambda: object())
    monkeypatch.setattr("matcher.llm.parse_donation", lambda text, client: (
        {"location_zip": "08002", "food_category": "produce", "pallets": 2,
         "available_date": "2026-11-10"}, []))
    st.cache_resource.clear()
    try:
        app = AppTest.from_file(APP, default_timeout=30)
        app.run()
        app.text_area(key="free_text").set_value("2 pallets of produce in 08002, available Nov 10")
        app.run()
        next(b for b in app.button if b.label == "Fill the form from this").click()
        app.run()
        assert not app.exception, app.exception
        assert str(app.date_input(key="f_available_date").value) == "2026-11-10"
    finally:
        st.cache_resource.clear()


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


def _picks(at) -> list[str]:
    return [m.value for m in at.markdown if m.value.startswith("**")]


def test_exclude_button_drops_agency_and_reruns(at):
    _fill_produce(at)
    top = _picks(at)[0]
    top_id = top.rsplit("`", 2)[1]
    at.button(key=f"exclude_{top_id}").click()
    at.run()
    assert not at.exception
    assert top_id in at.multiselect(key="c_exclude").value
    assert all(top_id not in p for p in _picks(at))


def test_equity_tab_shows_county_shares(at):
    # Renders without a donation entered; one row per county.
    county_table = at.dataframe[0].value
    assert set(county_table["county"]) == {"Burlington", "Camden", "Gloucester", "Salem"}
    assert county_table["% of agencies"].sum() == pytest.approx(100, abs=0.5)
    before = county_table.set_index("county")["% of #1 recommendations"]["Salem"]
    at.slider(key="w_strategic_priority").set_value(0.0)
    at.run()
    after = at.dataframe[0].value.set_index("county")["% of #1 recommendations"]["Salem"]
    assert after < before


def test_record_decision_writes_log(at, decisions_path):
    _fill_produce(at)
    second_id = _picks(at)[1].rsplit("`", 2)[1]
    at.selectbox(key="d_chosen").set_value(second_id)
    at.text_input(key="d_why").set_value("they have a truck, call 609-555-0123")
    next(b for b in at.button if b.label == "Record decision").click()
    at.run()
    assert not at.exception
    assert any("Recorded" in s.value for s in at.success)
    log = pd.read_csv(decisions_path, dtype=str)
    assert log.loc[0, "chosen_agency_id"] == second_id
    assert log.loc[0, "chosen_rank"] == "2"
    assert "555" not in log.loc[0, "staff_note"]
    # The new log is offered as a replay source on the Equity check tab.
    assert "Decisions recorded in this tool" in at.radio(key="eq_source").options


def test_record_requires_a_choice(at, decisions_path):
    _fill_produce(at)
    next(b for b in at.button if b.label == "Record decision").click()
    at.run()
    assert any("Choose where" in e.value for e in at.error)
    assert not decisions_path.exists()


# --- phone quick entry -------------------------------------------------------------

@pytest.fixture
def quick(monkeypatch, decisions_path):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.setenv("MATCHER_DECISIONS_PATH", str(decisions_path))
    monkeypatch.setattr("dotenv.load_dotenv", lambda *a, **k: None)
    app = AppTest.from_file(APP, default_timeout=30)
    app.query_params["view"] = "quick"
    app.run()
    assert not app.exception, app.exception
    return app


def _quick_produce(app):
    app.text_input(key="q_location_zip").set_value("08085")
    app.number_input(key="q_quantity_lbs").set_value(2400.0)
    app.number_input(key="q_pallets").set_value(3)
    app.number_input(key="q_shelf_life_days").set_value(3)
    app.toggle(key="q_perishable").set_value(True)
    app.date_input(key="q_available_date").set_value(MONDAY)
    next(b for b in app.button if b.label == "Find agencies").click()
    app.run()
    assert not app.exception, app.exception


def test_quick_view_has_no_sidebar_or_tabs(quick):
    assert not quick.sidebar.children and not quick.tabs
    assert any("quick entry" in m.value for m in quick.markdown)


def test_quick_view_top_three_and_ruled_out(quick):
    _quick_produce(quick)
    picks = [m.value for m in quick.markdown if m.value.startswith("**")]
    assert len(picks) == 3 and picks[0].startswith("**1. ")
    assert any("not enough fridge space" in m.value or "declines produce" in m.value for m in quick.markdown)


def test_quick_view_bad_input_is_short(quick):
    quick.text_input(key="q_location_zip").set_value("123")
    next(b for b in quick.button if b.label == "Find agencies").click()
    quick.run()
    assert any("ZIP" in e.value and "pounds" in e.value for e in quick.error)


def test_quick_view_records_one_tap(quick, decisions_path):
    _quick_produce(quick)
    sent = [b for b in quick.button if b.label == "Sent here"]
    sent[0].click()
    quick.run()
    assert any("Recorded" in s.value for s in quick.success)
    assert all(b.disabled for b in quick.button if b.label == "Sent here")  # no double logging
    log = pd.read_csv(decisions_path, dtype=str)
    assert len(log) == 1 and log.loc[0, "chosen_rank"] == "1"
    next(b for b in quick.button if b.label == "Enter another donation").click()
    quick.run()
    assert quick.text_input(key="q_location_zip").value in ("", None)
    assert not [b for b in quick.button if b.label == "Sent here"]


def test_quick_to_full_view_carries_donation(quick):
    _quick_produce(quick)
    top = [m.value for m in quick.markdown if m.value.startswith("**1. ")][0]
    next(b for b in quick.button if b.label == "Open in full view to adjust").click()
    quick.run()
    assert not quick.exception, quick.exception
    assert quick.query_params["view"] == ["full"] or quick.query_params["view"] == "full"
    assert quick.text_input(key="f_location_zip").value == "08085"
    assert quick.number_input(key="f_pallets").value == 3
    name = top.split("**")[1].split(". ", 1)[1]
    assert any(name in m.value for m in quick.markdown if m.value.startswith("**1. "))
    assert quick.slider(key="w_distance").value == 0.30  # controls survive the quick view


# --- FBSJ Partner Master ----------------------------------------------------------------


@pytest.fixture
def master_app(monkeypatch, decisions_path, tmp_path):
    from test_partner_master import ROW
    rows = [
        {**ROW, "AgencyRef#": "900-P", "DeliveryZone": "6", "DistroDays": "M-F"},
        {**ROW, "AgencyRef#": "901-P", "City": "Camden", "ZipCode": "08103", "County": "CA",
         "CountyFullName": "Camden", "DeliveryZone": "1", "DistroDays": "Monday;Wednesday",
         "Latitude": 39.93, "Longitude": -75.11},
    ]
    path = tmp_path / "pm.xlsx"
    pd.DataFrame(rows).to_excel(path, index=False)
    monkeypatch.setenv("MATCHER_PARTNER_MASTER", str(path))
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.setenv("MATCHER_DECISIONS_PATH", str(decisions_path))
    monkeypatch.setattr("dotenv.load_dotenv", lambda *a, **k: None)
    app = AppTest.from_file(APP, default_timeout=30)
    app.run()
    assert not app.exception
    return app


def test_partner_master_is_used_and_zone_filter_works(master_app):
    at = master_app
    assert any("FBSJ Partner Master (2 agencies)" in c.value for c in at.caption)
    at.text_input(key="f_location_zip").set_value("08103")
    at.number_input(key="f_quantity_lbs").set_value(500.0)
    at.date_input(key="f_available_date").set_value(MONDAY)
    _submit(at)
    at.run()
    names = [m.value for m in at.markdown if m.value.startswith("**")]
    assert any("901-P" in n for n in names) and any("900-P" in n for n in names)
    at.multiselect(key="c_zones").set_value(["1"])
    at.run()
    names = [m.value for m in at.markdown if m.value.startswith("**")]
    assert any("901-P" in n for n in names) and not any("900-P" in n for n in names)


def test_equity_tab_with_partner_master_needs_recorded_decisions(master_app):
    assert any("None are recorded yet" in i.value for i in master_app.info)

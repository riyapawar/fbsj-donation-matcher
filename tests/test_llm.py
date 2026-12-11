"""LLM wrapper tests with a fake client: no network, no API key."""

import json
from datetime import date
from types import SimpleNamespace

import pytest
from conftest import make_agency, make_donation

from matcher import llm
from matcher.filters import Constraints
from matcher.recommend import recommend
from matcher.scoring import DEFAULT_WEIGHTS


class FakeClient:
    def __init__(self, tool_input):
        self.tool_input = tool_input
        self.calls = []
        self.messages = self

    def create(self, **kw):
        self.calls.append(kw)
        text = json.dumps(self.tool_input)
        return SimpleNamespace(stop_reason="end_turn", content=[SimpleNamespace(type="text", text=text)])

    @property
    def sent_text(self):
        return " ".join(str(c["messages"]) + c["system"] for c in self.calls)


def test_scrub_removes_email_and_phone():
    out = llm.scrub("call Bob at 732-555-0199 or (609) 555 0123, bob@nj.com")
    assert "555" not in out and "@" not in out and "Bob" in out


def test_parse_never_sends_contact_info():
    fake = FakeClient({"food_category": "produce"})
    llm.parse_donation("Sam at sam@x.com, 856-555-0100 has 3 pallets of lettuce", fake)
    assert "sam@x.com" not in fake.sent_text and "856-555-0100" not in fake.sent_text


def test_parse_returns_found_and_missing():
    fake = FakeClient({
        "location_zip": "08110", "food_category": "produce", "perishable": True,
        "shelf_life_days": 3, "quantity_lbs": None, "pallets": 2, "condition": "soft",
        "available_date": "2026-11-16", "notes": "reach me at a@b.com",
    })
    found, missing = llm.parse_donation("...", fake, today=date(2026, 11, 16))
    assert found["food_category"] == "produce" and "quantity_lbs" not in found
    assert "quantity_lbs" in missing and "location_zip" not in missing
    assert "a@b.com" not in found["notes"]


def _rec():
    agencies = [make_agency(agency_id="A1"), make_agency(agency_id="A2", zip="08096")]
    return recommend(make_donation(), agencies), make_donation()


def test_explain_uses_model_reasons_when_valid():
    rec, d = _rec()
    fake = FakeClient({"reasons": [{"agency_id": "A1", "reason": "Closest."}, {"agency_id": "A2", "reason": "Next."}]})
    assert llm.explain_picks(rec, d, fake) == {"A1": "Closest.", "A2": "Next."}


def test_explain_falls_back_if_model_drops_or_invents_agencies():
    rec, d = _rec()
    fake = FakeClient({"reasons": [{"agency_id": "ZZZ", "reason": "Made up."}]})
    out = llm.explain_picks(rec, d, fake)
    assert out == {r.agency.agency_id: r.reason for r in rec.ranked}


def test_explain_without_client_uses_templates():
    rec, d = _rec()
    assert llm.explain_picks(rec, d, None)["A1"] == rec.ranked[0].reason


def test_explain_does_not_send_free_text_fields():
    rec, _ = _rec()
    d = make_donation(notes="driver Joe Smith", reason_for_donation="Joe's store closing")
    fake = FakeClient({"reasons": []})
    llm.explain_picks(rec, d, fake)
    assert "Joe" not in fake.sent_text


AGENCIES = [make_agency(agency_id="A1"), make_agency(agency_id="A2")]


def test_adjust_applies_constraints_and_weights():
    fake = FakeClient({
        "skip_delivered_within_days": 7, "require_refrigeration": True,
        "weights": {"strategic_priority": 0.4}, "summary": "Skipping this week's deliveries.",
    })
    c, w, k, msg = llm.interpret_adjustment("skip anyone we delivered to this week", Constraints(),
                                            dict(DEFAULT_WEIGHTS), 5, AGENCIES, fake)
    assert c.skip_delivered_within_days == 7 and c.require_refrigeration
    assert w["strategic_priority"] == 0.4 and w["distance"] == DEFAULT_WEIGHTS["distance"]
    assert k == 5 and "Skipping" in msg


def test_adjust_clear_skip_with_negative():
    fake = FakeClient({"skip_delivered_within_days": -1, "summary": "cleared"})
    c, *_ = llm.interpret_adjustment("x", Constraints(skip_delivered_within_days=7),
                                     dict(DEFAULT_WEIGHTS), 5, AGENCIES, fake)
    assert c.skip_delivered_within_days is None


@pytest.mark.parametrize("bad", [
    {"exclude_agency_ids": ["NOPE"], "summary": "x"},
    {"weights": {"vibes": 1}, "summary": "x"},
    {"weights": {"distance": -2}, "summary": "x"},
    {"weights": {k: 0 for k in DEFAULT_WEIGHTS}, "summary": "x"},
])
def test_adjust_rejects_invalid_changes(bad):
    with pytest.raises(ValueError):
        llm.interpret_adjustment("x", Constraints(), dict(DEFAULT_WEIGHTS), 5, AGENCIES, FakeClient(bad))


def test_adjust_nulls_mean_no_change():
    fake = FakeClient({"require_truck": None, "only_counties": None,
                       "weights": {k: None for k in DEFAULT_WEIGHTS}, "top_k": None, "summary": "nothing"})
    start = Constraints(require_truck=True, only_counties=["Salem"])
    c, w, k, _ = llm.interpret_adjustment("x", start, dict(DEFAULT_WEIGHTS), 4, AGENCIES, fake)
    assert c == start and w == DEFAULT_WEIGHTS and k == 4


def test_requests_use_structured_outputs_not_forced_tools():
    fake = FakeClient({"summary": "x"})
    llm.interpret_adjustment("x", Constraints(), dict(DEFAULT_WEIGHTS), 5, AGENCIES, fake)
    call = fake.calls[0]
    assert "tool_choice" not in call
    assert call["output_config"]["format"]["type"] == "json_schema"


def test_schemas_are_strict():
    def check(s):
        if s.get("type") == "object" or "object" in (s.get("type") or []):
            assert s["additionalProperties"] is False
            assert set(s["required"]) == set(s["properties"])
            for v in s["properties"].values():
                check(v)
        if "items" in s:
            check(s["items"])
    for schema in (llm.PARSE_SCHEMA, llm.EXPLAIN_SCHEMA, llm.ADJUST_SCHEMA):
        check(schema)


def test_adjust_reports_unsupported():
    fake = FakeClient({"summary": "No change.", "unsupported": "can't check weather"})
    *_, msg = llm.interpret_adjustment("only if it won't rain", Constraints(), dict(DEFAULT_WEIGHTS),
                                       5, AGENCIES, fake)
    assert "weather" in msg


def test_adjust_without_sharing_agencies_sends_no_agency_data():
    fake = FakeClient({**{k: None for k in llm.ADJUST_SCHEMA["properties"]},
                       "weights": {k: None for k in DEFAULT_WEIGHTS},
                       "exclude_agency_ids": ["SECRET-ID"], "only_zones": ["2"], "summary": "Zone 2 only."})
    agencies = [make_agency(agency_id="SECRET-ID", name="Hidden Pantry", delivery_zone="2")]
    c, _, _, msg = llm.interpret_adjustment("only zone 2, and skip Hidden Pantry", Constraints(), DEFAULT_WEIGHTS,
                                            5, agencies, fake, share_agencies=False)
    sent = str(fake.calls[0]["messages"])
    assert "SECRET-ID" not in sent and "Hidden Pantry" not in sent.replace("skip Hidden Pantry", "")
    assert c.only_zones == ["2"] and c.exclude_agency_ids == []
    assert "Exclude button" in msg

# agent/tests/test_plan.py
import json, pathlib, pytest
from trip_agent.models import TripRequest
from trip_agent.distill import DigestCard
from trip_agent.plan import build_itinerary, ORCHESTRATION_SYSTEM
from trip_agent.llm import LLM, FakeLLM
from trip_agent.validate import validate_trip


def LLM_with(fake: FakeLLM) -> LLM:
    llm = LLM(api_key="test")
    llm._chat = lambda system, user, mt: fake.next()  # 实例属性覆盖，免 monkeypatch
    return llm


FIXTURE = pathlib.Path(__file__).parent / "fixtures" / "beijing_trip.json"
REQ = TripRequest("成都", "北京", "2026-12-19", 7, 2, 0, 0, None, [])
DIGEST = DigestCard(weather_summary="晴冷", flight_options=[], hotel_cards=[],
                    poi_cards=[], meal_candidates=[], xhs_takeaways=[])

def test_success_first_try(monkeypatch):
    good = FIXTURE.read_text(encoding="utf-8")
    llm = LLM_with(FakeLLM([good]))
    data = build_itinerary(REQ, DIGEST, llm)
    assert validate_trip(data) == []

def test_retry_on_invalid_json(monkeypatch):  # Review Focus #1
    good = FIXTURE.read_text(encoding="utf-8")
    llm = LLM_with(FakeLLM(["```json\n{\"broken\": 1", good]))
    data = build_itinerary(REQ, DIGEST, llm)
    assert validate_trip(data) == []

def test_validation_issues_feed_retry(monkeypatch):
    bad = json.loads(FIXTURE.read_text(encoding="utf-8"))
    bad["budget"]["food"]["subtotal"] += 999          # 制造 BUDGET_SUM_MISMATCH
    good = FIXTURE.read_text(encoding="utf-8")
    llm = LLM_with(FakeLLM([json.dumps(bad, ensure_ascii=False), good]))
    data = build_itinerary(REQ, DIGEST, llm)
    assert validate_trip(data) == []

def test_gives_up_after_max_retries(monkeypatch):
    bad = json.dumps({"garbage": True})
    llm = LLM_with(FakeLLM([bad, bad, bad]))
    from trip_agent.plan import ItineraryError
    with pytest.raises(ItineraryError):
        build_itinerary(REQ, DIGEST, llm)

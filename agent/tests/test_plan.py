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
    acts = bad["days"][0]["activities"]
    acts[0], acts[1] = acts[1], acts[0]           # 调换活动顺序 → TIME_ORDER（normalize 修不了，必须重试）
    good = FIXTURE.read_text(encoding="utf-8")
    seen: list[str] = []
    fake = FakeLLM([json.dumps(bad, ensure_ascii=False), good])
    llm = LLM(api_key="test")
    llm._chat = lambda system, user, mt: (seen.append(user), fake.next())[1]
    data = build_itinerary(REQ, DIGEST, llm)
    assert validate_trip(data) == []
    assert len(seen) == 2                          # 首轮编排 + 一次 issues 回灌重试
    assert "[TIME_ORDER]" in seen[1]               # 重试 prompt 含 issue_type
    assert "按 time（HH:MM 字符串升序）重排" in seen[1]  # 重试 prompt 含 fix_hint

def test_normalize_fixes_budget_and_day_label_without_retry(monkeypatch):
    # run6 失败场景的离线复现：budget subtotal 脱节 + dayLabel 非 D<序号> 格式
    # 属机械计算，normalize 在 validate 前原地修复，不消耗 LLM 重试。
    raw = json.loads(FIXTURE.read_text(encoding="utf-8"))
    raw["budget"]["food"]["subtotal"] += 999       # subtotal 与 items 脱节 → normalize 重算
    raw["days"][3]["dayLabel"] = "Day 3"           # 格式错 → normalize 归一为 D3
    llm = LLM_with(FakeLLM([json.dumps(raw, ensure_ascii=False)]))  # 仅 1 条响应：走重试即 AssertionError
    data = build_itinerary(REQ, DIGEST, llm)
    assert validate_trip(data) == []
    assert data["budget"]["food"]["subtotal"] == raw["budget"]["food"]["items"][0]["cost"]
    assert data["days"][3]["dayLabel"] == "D3"

def test_gives_up_after_max_retries(monkeypatch):
    bad = json.dumps({"garbage": True})
    llm = LLM_with(FakeLLM([bad, bad, bad]))
    from trip_agent.plan import ItineraryError
    with pytest.raises(ItineraryError):
        build_itinerary(REQ, DIGEST, llm)

# ---- 终审修复波 I-1/I-2：可靠度规则入 prompt + 顶层字段结构门 ----

def test_base_prompt_declares_reliability_price_rules():
    from trip_agent.plan import _base_user_prompt
    prompt = _base_user_prompt(REQ, DIGEST)
    assert "可靠度" in prompt
    assert "参考价后加~" in prompt and "估算加≈" in prompt

def test_structure_issues_cover_required_top_level_fields():
    from trip_agent.plan import _structure_issues
    issues = _structure_issues({})
    assert {i.path for i in issues} >= {"days", "budget", "hotels", "tips", "weather"}
    assert all(i.issue_type == "STRUCTURE" for i in issues)

def test_structure_issues_pass_with_complete_fixture():
    from trip_agent.plan import _structure_issues
    raw = json.loads(FIXTURE.read_text(encoding="utf-8"))
    assert _structure_issues(raw) == []
    raw["hotels"], raw["tips"] = [], []  # hotels/tips 允许空列表，只禁缺失
    assert _structure_issues(raw) == []

def test_missing_budget_triggers_retry(monkeypatch):
    raw = json.loads(FIXTURE.read_text(encoding="utf-8"))
    del raw["budget"]                              # 顶层缺 budget → 结构门重试
    good = FIXTURE.read_text(encoding="utf-8")
    seen: list[str] = []
    fake = FakeLLM([json.dumps(raw, ensure_ascii=False), good])
    llm = LLM(api_key="test")
    llm._chat = lambda system, user, mt: (seen.append(user), fake.next())[1]
    data = build_itinerary(REQ, DIGEST, llm)
    assert validate_trip(data) == []
    assert len(seen) == 2                          # 首轮编排 + 一次结构门重试
    assert "[STRUCTURE]" in seen[1] and "budget" in seen[1]

# ---- 终审修复波 2 F1/F2：hotels 字符串字段机械兜底 + 语义结构缺失拦截 ----

def test_hotel_string_fields_get_defaults_without_retry(monkeypatch):
    # run10/11 崩溃场景：hotels 缺 highlights → 页面 JS h.highlights.split() 崩。
    # highlights/area/rating 为纯展示字符串，validate 前机械补 ""（空串对页面 JS
    # 安全），不消耗 LLM 重试（仅 1 条响应：走重试 FakeLLM 队列空即 AssertionError）；
    # name 是身份字段不兜底，缺失由结构门报 STRUCTURE 走重试。
    raw = json.loads(FIXTURE.read_text(encoding="utf-8"))
    raw["hotels"] = [{"name": "A"}]
    llm = LLM_with(FakeLLM([json.dumps(raw, ensure_ascii=False)]))
    data = build_itinerary(REQ, DIGEST, llm)
    assert validate_trip(data) == []
    assert data["hotels"][0]["highlights"] == ""
    assert data["hotels"][0]["area"] == ""
    assert data["hotels"][0]["rating"] == ""

def test_weather_list_triggers_retry(monkeypatch):
    # run8 崩溃形态：顶层 weather 为 list → 结构门报 STRUCTURE 拦进重试，
    # FakeLLM 第二轮给正确 dict 后成功
    raw = json.loads(FIXTURE.read_text(encoding="utf-8"))
    raw["weather"] = []
    good = FIXTURE.read_text(encoding="utf-8")
    seen: list[str] = []
    fake = FakeLLM([json.dumps(raw, ensure_ascii=False), good])
    llm = LLM(api_key="test")
    llm._chat = lambda system, user, mt: (seen.append(user), fake.next())[1]
    data = build_itinerary(REQ, DIGEST, llm)
    assert validate_trip(data) == []
    assert len(seen) == 2                          # 首轮编排 + 一次结构门重试
    assert "[STRUCTURE]" in seen[1] and "weather" in seen[1]

def test_budget_without_categories_triggers_retry(monkeypatch):
    # run8/10/11 形态：budget 无五分类键（categories[] 近亲）→ 分类 lint 空转，
    # 结构门拦进重试；normalize 对无分类键 budget 空转不崩，门先行即安全
    raw = json.loads(FIXTURE.read_text(encoding="utf-8"))
    raw["budget"] = {"total": 1}
    good = FIXTURE.read_text(encoding="utf-8")
    seen: list[str] = []
    fake = FakeLLM([json.dumps(raw, ensure_ascii=False), good])
    llm = LLM(api_key="test")
    llm._chat = lambda system, user, mt: (seen.append(user), fake.next())[1]
    data = build_itinerary(REQ, DIGEST, llm)
    assert validate_trip(data) == []
    assert len(seen) == 2
    assert "[STRUCTURE]" in seen[1] and "budget" in seen[1]

def test_hotel_missing_name_triggers_retry(monkeypatch):
    # 身份字段缺失：F1 不兜底 name，结构门报 STRUCTURE 由 LLM 重修
    raw = json.loads(FIXTURE.read_text(encoding="utf-8"))
    raw["hotels"] = [{"highlights": ""}]
    good = FIXTURE.read_text(encoding="utf-8")
    seen: list[str] = []
    fake = FakeLLM([json.dumps(raw, ensure_ascii=False), good])
    llm = LLM(api_key="test")
    llm._chat = lambda system, user, mt: (seen.append(user), fake.next())[1]
    data = build_itinerary(REQ, DIGEST, llm)
    assert validate_trip(data) == []
    assert len(seen) == 2
    assert "[STRUCTURE]" in seen[1] and "hotels" in seen[1]

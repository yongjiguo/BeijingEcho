# agent/tests/test_recommend.py
from trip_agent.recommend import recommend_destinations, CandidateCard, _rain_days_of
from trip_agent.requirement import RequirementState
from trip_agent.llm import LLM

class FakeTools:
    def __init__(self, weather_ok=True):
        self.weather_ok = weather_ok
    def get_forecast(self, city, days):
        if not self.weather_ok:  # Review Focus #5
            return []
        return [{"condition": "rainy" if city == "大理" else "sunny", "high": 20, "low": 10}] * days

def LLM_with(responses):
    llm = LLM(api_key="test")
    seq = iter(responses)
    llm._chat = lambda s, u, mt: next(seq)
    return llm

def test_rain_days_of_chinese_conditions():
    # Open-Meteo 主路径中文 condition（小雨/雷阵雨/大雨/毛毛雨计雨；晴/多云/雪不计）
    days = [{"condition": c} for c in ("小雨", "晴", "雷阵雨", "多云", "大雨", "毛毛雨", "雪", "阴")]
    assert _rain_days_of(days) == 4
    assert _rain_days_of([{"condition": "Sunny"}]) == 0

def test_candidate_card_full_flow():
    llm = LLM_with([
        '{"candidates": [{"name": "三亚", "reason": "12月温暖"}, {"name": "大理", "reason": "风花雪月"}]}',
        '{"estimates": [{"name": "三亚", "transport_est": "直飞约2.5h ≈¥900/人"}, {"name": "大理", "transport_est": "中转约6h ≈¥700/人"}]}',
        '{"reply": "结合12月天气与飞行时长，推荐三亚；大理有雨且耗时长。", "candidates": [{"name": "三亚", "fit_reason": "晴暖直飞"}, {"name": "大理", "fit_reason": "有雨中转"}]}',
    ])
    state = RequirementState(origin="成都", start_date="2026-12-26", days=5, adults=2)
    card = recommend_destinations(state, llm, FakeTools())
    assert isinstance(card, CandidateCard) and len(card.candidates) == 2
    sanya = next(c for c in card.candidates if c["name"] == "三亚")
    assert sanya["rain_days"] == 0 and "直飞" in sanya["transport_est"] and sanya["fit_reason"]
    dali = next(c for c in card.candidates if c["name"] == "大理")
    assert dali["rain_days"] == 5

def test_weather_failure_degrades():  # Review Focus #5
    llm = LLM_with([
        '{"candidates": [{"name": "厦门", "reason": "海滨"}]}',
        '{"estimates": [{"name": "厦门", "transport_est": "直飞约2.5h"}]}',
        '{"reply": "厦门可行", "candidates": [{"name": "厦门", "fit_reason": "海滨城市"}]}',
    ])
    state = RequirementState(origin="成都", start_date="2026-12-26", days=5, adults=2)
    card = recommend_destinations(state, llm, FakeTools(weather_ok=False))
    c = card.candidates[0]
    assert c["rain_days"] is None and "暂不可用" in c["weather_note"]

def test_candidate_fields_default_filled():
    """五键兜底契约：name 缺失的候选项丢弃；transport_est/fit_reason 缺补 ""。"""
    llm = LLM_with([
        '{"candidates": [{"reason": "无名应被丢弃"}, {"name": "西双版纳", "reason": "暖冬过冬"}, {"name": "桂林"}]}',
        '{"estimates": []}',
        '{"reply": "推荐西双版纳。", "candidates": [{"name": "西双版纳"}]}',
    ])
    state = RequirementState(origin="成都", start_date="2026-12-26", days=4, adults=2)
    card = recommend_destinations(state, llm, FakeTools())
    names = [c["name"] for c in card.candidates]
    assert names == ["西双版纳", "桂林"]  # 无 name 候选已丢弃，顺序保留
    banna = card.candidates[0]
    assert set(banna.keys()) == {"name", "transport_est", "rain_days", "weather_note", "fit_reason"}
    assert banna["transport_est"] == "" and banna["fit_reason"] == ""
    assert banna["rain_days"] == 0  # FakeTools 对非大理返回 sunny
    guilin = card.candidates[1]
    assert guilin["rain_days"] == 0 and guilin["fit_reason"] == ""

def test_weather_note_reports_covered_days():
    """wttr.in 实际仅返回 ~3 天预报：覆盖天数 != days 时 weather_note 必须注明实际覆盖天数。"""
    class ShortTools:
        def get_forecast(self, city, days):
            return [{"condition": "light rain", "high": 18, "low": 8}] * min(days, 3)
    llm = LLM_with([
        '{"candidates": [{"name": "昆明", "reason": "四季如春"}]}',
        '{"estimates": [{"name": "昆明", "transport_est": "直飞约1.5h"}]}',
        '{"reply": "昆明可行。", "candidates": [{"name": "昆明", "fit_reason": "春城"}]}',
    ])
    state = RequirementState(origin="成都", start_date="2026-12-26", days=5, adults=2)
    card = recommend_destinations(state, llm, ShortTools())
    c = card.candidates[0]
    assert c["rain_days"] == 3  # 3 天覆盖的 condition 均为 light rain（含 rain 关键词）
    assert "3 天" in c["weather_note"]  # 覆盖 3 天 != 行程 5 天，必须注明

def test_real_tools_nested_weather_client():  # Task 3 裁决 P2 缺口：真实 Tools 嵌套形态
    """生产路径 Tools(weather=...) 聚合形态必须走通（_fetch_forecast 的 getattr
    嵌套分支），防 FakeTools 顶层形态全绿而嵌套分支静默回退致天气全降级。"""
    from types import SimpleNamespace
    from trip_agent.tools import Tools
    stub = SimpleNamespace(get_forecast=lambda city, days: [
        {"condition": "light rain", "high": 18, "low": 8}
    ] * min(days, 3))
    llm = LLM_with([
        '{"candidates": [{"name": "昆明", "reason": "四季如春"}]}',
        '{"estimates": [{"name": "昆明", "transport_est": "直飞约1.5h"}]}',
        '{"reply": "昆明可行。", "candidates": [{"name": "昆明", "fit_reason": "春城"}]}',
    ])
    state = RequirementState(origin="成都", start_date="2026-12-26", days=5, adults=2)
    card = recommend_destinations(state, llm, Tools(weather=stub))
    c = card.candidates[0]
    assert c["rain_days"] == 3  # 嵌套分支走通：rain_days 非 None 且统计正确
    assert "3 天" in c["weather_note"] and "暂不可用" not in c["weather_note"]

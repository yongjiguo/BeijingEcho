# agent/tests/test_recommend.py
from trip_agent.recommend import (recommend_destinations, CandidateCard, _rain_days_of,
                                  _month_label, PHASE_C_INSTRUCTION)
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
    assert set(banna.keys()) == {"name", "transport_est", "rain_days", "weather_note",
                                 "fit_reason", "xhs_note"}  # B4 起候选卡为六键
    assert banna["transport_est"] == "" and banna["fit_reason"] == ""
    assert banna["rain_days"] == 0  # FakeTools 对非大理返回 sunny
    guilin = card.candidates[1]
    assert guilin["rain_days"] == 0 and guilin["fit_reason"] == ""
    assert banna["xhs_note"] == "" and guilin["xhs_note"] == ""  # B4：xhs_note 缺省 ""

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

# ---------- B4 推荐反推：飞猪在售线路标题反推候选 + 小红书讨论验证 ----------

class FakeXhs:
    """tools.xhs 嵌套客户端形态（对齐真实 Tools 聚合），search_notes 记录查询词。"""

    def __init__(self, recorder: list):
        self._recorder = recorder

    def search_notes(self, keyword, limit=5):
        self._recorder.append(keyword)
        return [{"title": "12月大理旅拍避坑"}, {"title": "三亚带娃五日攻略"}]

class FakeTools2(FakeTools):
    """B4 测试工具：追加 flyai keyword_search（顶层直挂）与 xhs 客户端（嵌套），
    均记录 query 列表供外部调用限额断言；with_xhs=False 模拟无小红书工具。"""

    def __init__(self, weather_ok=True, with_xhs=True):
        super().__init__(weather_ok)
        self.flyai_queries: list[str] = []
        self.xhs_queries: list[str] = []
        self.xhs = FakeXhs(self.xhs_queries) if with_xhs else None

    def keyword_search(self, query):
        self.flyai_queries.append(query)
        return [{"info": {"title": "九寨沟·3天纯玩"}}, {"info": {"title": "丽江5日自由行"}}]

def _recording_llm(responses, prompts: list):
    """LLM_with 变体：额外把每次 _chat 收到的 user prompt 记入 prompts。"""
    llm = LLM_with(responses)
    base_chat = llm._chat
    llm._chat = lambda s, u, mt: (prompts.append(u), base_chat(s, u, mt))[1]
    return llm

B4_RESPONSES = [
    '{"candidates": [{"name": "三亚", "reason": "12月温暖"}, {"name": "大理", "reason": "风花雪月"}]}',
    '{"estimates": [{"name": "三亚", "transport_est": "直飞约2.5h ≈¥900/人"}, {"name": "大理", "transport_est": "中转约6h ≈¥700/人"}]}',
    '{"reply": "推荐三亚。", "candidates": [{"name": "三亚", "fit_reason": "晴暖直飞", "xhs_note": "网友普遍认可"}, {"name": "大理", "fit_reason": "有雨中转", "xhs_note": ""}]}',
]

def test_b4_evidence_blocks_in_prompts():
    """B4 主路径：Phase A 前取飞猪在售标题注入市场块；候选 ≥2 时 Phase C 前取
    小红书标题注入舆情块；候选卡回填 xhs_note。外部调用恰 1 次飞猪 + 1 次小红书。"""
    prompts: list[str] = []
    llm = _recording_llm(B4_RESPONSES, prompts)
    tools = FakeTools2()
    state = RequirementState(origin="成都", start_date="2026-12-26", days=5, adults=2)
    card = recommend_destinations(state, llm, tools)
    # 外部调用限额 ≤2：查询词各 1 次，xhs query 含 top-2 名与中文月份
    assert tools.flyai_queries == ["成都出发 5日游"]
    assert tools.xhs_queries == ["三亚 大理 12月 旅游 推荐"]
    # Phase A 市场块：标题 + 边界句逐字
    assert "【市场在售线路（参考）】" in prompts[0]
    assert "以下为平台在售商品标题，仅作候选参考，不代表本服务推荐：" in prompts[0]
    assert "- 九寨沟·3天纯玩" in prompts[0] and "- 丽江5日自由行" in prompts[0]
    # Phase C 舆情块：边界句逐字
    assert "【小红书近期讨论（参考）】" in prompts[2]
    assert "以下为小红书近期笔记标题，仅作舆情参考：" in prompts[2]
    assert "- 12月大理旅拍避坑" in prompts[2] and "- 三亚带娃五日攻略" in prompts[2]
    # 候选卡 xhs_note 回填（缺省 ""）
    sanya = next(c for c in card.candidates if c["name"] == "三亚")
    dali = next(c for c in card.candidates if c["name"] == "大理")
    assert sanya["xhs_note"] == "网友普遍认可" and dali["xhs_note"] == ""

def test_b4_no_tools_prompt_unchanged():
    """零行为护栏：原 FakeTools（无 keyword_search/xhs）→ 三个 prompt 与无证据块
    基线逐字相等（不含「【市场在售线路」「【小红书近期讨论」任何证据块字样）。"""
    prompts: list[str] = []
    llm = _recording_llm([
        B4_RESPONSES[0], B4_RESPONSES[1],
        '{"reply": "结合天气与交通，推荐三亚。", "candidates": [{"name": "三亚", "fit_reason": "晴暖直飞"}, {"name": "大理", "fit_reason": "有雨中转"}]}',
    ], prompts)
    state = RequirementState(origin="成都", start_date="2026-12-26", days=5, adults=2)
    recommend_destinations(state, llm, FakeTools())
    assert len(prompts) == 3
    for p in prompts:
        assert "【市场在售线路" not in p and "【小红书近期讨论" not in p
    assert prompts[0] == (
        "【用户需求】\n"
        "- 出发地：成都\n"
        "- 出行月份：2026-12\n"
        "- 出行人群：成人 2 人\n"
        "- 偏好：无特别偏好\n"
        "- 行程天数：5 天\n"
        "- 目的地：由你推荐\n\n"
        "请推荐 3-5 个适合的目的地。只输出 JSON："
        '{"candidates": [{"name": "目的地名", "reason": "推荐理由"}]}'
    )
    assert prompts[1] == (
        "出发地：成都\n预算：未提供\n候选目的地：三亚、大理\n\n"
        "请基于常识估算从出发地到各候选地的交通方式、耗时与人均费用。只输出 JSON："
        '{"estimates": [{"name": "目的地名", "transport_est": "如：直飞约2.5h ≈¥900/人"}]}'
    )
    expected_rows = repr([
        {"name": "三亚", "reason": "12月温暖", "rain_days": 0,
         "weather_note": "天气覆盖未来 5 天，均温 15℃", "transport_est": "直飞约2.5h ≈¥900/人"},
        {"name": "大理", "reason": "风花雪月", "rain_days": 5,
         "weather_note": "天气覆盖未来 5 天，均温 15℃", "transport_est": "中转约6h ≈¥700/人"},
    ])
    assert prompts[2] == f"【候选对比数据】\n{expected_rows}\n\n{PHASE_C_INSTRUCTION}"

def test_b4_xhs_missing_keeps_market_only():
    """降级组合：有 keyword_search 无 search_notes → Phase A 带市场块、
    Phase C 无小红书块（小红书零调用）、候选卡 xhs_note 缺省 ""。"""
    prompts: list[str] = []
    # Phase C 响应不含 xhs_note 键 → 验证缺省回填 ""
    llm = _recording_llm([
        B4_RESPONSES[0], B4_RESPONSES[1],
        '{"reply": "推荐三亚。", "candidates": [{"name": "三亚", "fit_reason": "晴暖直飞"}, {"name": "大理", "fit_reason": "有雨中转"}]}',
    ], prompts)
    tools = FakeTools2(with_xhs=False)
    state = RequirementState(origin="成都", start_date="2026-12-26", days=5, adults=2)
    card = recommend_destinations(state, llm, tools)
    assert tools.flyai_queries == ["成都出发 5日游"]  # 飞猪恰 1 次
    assert tools.xhs_queries == []  # 小红书零调用
    assert "【市场在售线路（参考）】" in prompts[0]
    assert "【小红书近期讨论" not in prompts[2]
    assert all(c["xhs_note"] == "" for c in card.candidates)

def test_month_label():
    """_month_label：日期 → 中文月份（去 0 前缀）；缺省/无法解析 → 近期。"""
    assert _month_label("2026-12-26") == "12月"
    assert _month_label("2026-02-05") == "2月"
    assert _month_label(None) == "近期"
    assert _month_label("abc") == "近期"

def test_b4_days_missing_skips_flyai():
    """days 未定 → 「None日游」查询无意义，跳过飞猪外呼（静默降级为无市场块）。"""
    tools = FakeTools2()
    prompts: list = []
    llm = _recording_llm([
        '{"candidates": [{"name": "三亚", "reason": "暖和"}]}',
        '{"estimates": [{"name": "三亚", "transport_est": "直飞约2.5h ≈¥900/人"}]}',
        '{"reply": "推荐三亚。", "candidates": [{"name": "三亚", "fit_reason": "晴暖", "xhs_note": ""}]}',
    ], prompts)
    state = RequirementState(origin=None, start_date=None, days=None, adults=2)
    card = recommend_destinations(state, llm, tools)
    assert tools.flyai_queries == []
    assert "【市场在售线路" not in prompts[0]

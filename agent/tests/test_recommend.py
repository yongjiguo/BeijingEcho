# agent/tests/test_recommend.py
from trip_agent.recommend import (recommend_destinations, CandidateCard, _rain_days_of,
                                  _month_label, PHASE_C_INSTRUCTION, _pick_candidates)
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
    """七键兜底契约（原五键 + xhs_note/season_note 缺省 ""）：name 缺失的候选项丢弃；transport_est/fit_reason 缺补 ""。"""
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
                                 "fit_reason", "xhs_note", "season_note"}  # B5 起候选卡为七键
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
        "请推荐 3-5 个适合的目的地，并结合出行月份评估各候选的季节适配度"
        "（不适合的放入 dropped）。只输出 JSON："
        '{"candidates": [{"name": "目的地名", "reason": "推荐理由", '
        '"season_note": "一句话季节提示", "season_risk": "none|minor|severe"}], '
        '"dropped": [{"name": "不适合的目的地", "reason": "排除理由"}]}'
    )
    assert prompts[1] == (
        "出发地：成都\n预算：未提供\n候选目的地：三亚、大理\n\n"
        "请基于常识估算从出发地到各候选地的交通方式、耗时与人均费用。只输出 JSON："
        '{"estimates": [{"name": "目的地名", "transport_est": "如：直飞约2.5h ≈¥900/人"}]}'
    )
    expected_rows = repr([
        {"name": "三亚", "reason": "12月温暖", "season_note": "", "rain_days": 0,
         "weather_note": "天气覆盖未来 5 天，均温 15℃", "transport_est": "直飞约2.5h ≈¥900/人"},
        {"name": "大理", "reason": "风花雪月", "season_note": "", "rain_days": 5,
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

# ---------- B5 季节陷阱：season_note 标注 + severe 剔除 + dropped 透出 ----------

def test_b5_severe_dropped_with_reason():
    """severe(三亚) 被机械剔除进 dropped（reason 组合季节提示），picked 只含 minor(大理)
    且候选卡带 season_note；Phase C 入参 rows 携带 season_note、不含被剔除候选。"""
    prompts: list[str] = []
    llm = _recording_llm([
        '{"candidates": [{"name": "三亚", "reason": "海岛度假", "season_note": "1月海况不稳", "season_risk": "severe"}, '
        '{"name": "大理", "reason": "风花雪月", "season_note": "冬季观鸟佳", "season_risk": "minor"}]}',
        '{"estimates": [{"name": "大理", "transport_est": "中转约6h ≈¥700/人"}]}',
        '{"reply": "推荐大理。", "candidates": [{"name": "大理", "fit_reason": "四季宜人"}]}',
    ], prompts)
    state = RequirementState(origin="成都", start_date="2026-01-10", days=4, adults=2)
    card = recommend_destinations(state, llm, FakeTools())
    assert [c["name"] for c in card.candidates] == ["大理"]  # severe 三亚已被剔除
    assert card.candidates[0]["season_note"] == "冬季观鸟佳"
    assert card.dropped == [{"name": "三亚", "reason": "海岛度假（季节提示：1月海况不稳）"}]
    assert "season_note" in prompts[2] and "冬季观鸟佳" in prompts[2]  # Phase C rows 带季节提示
    assert "1月海况不稳" not in prompts[2]  # 被剔除候选不进 Phase C

def test_b5_all_severe_keeps_least_risky():
    """全 severe → 剔除后 picked 为空 → 从 dropped 取回 season_risk 最轻的一个
    （并列取序首，稳定可测），保证至少 1 个候选；dropped == 其余全部。"""
    llm = LLM_with([
        '{"candidates": [{"name": "呼伦贝尔", "reason": "草原骑马", "season_note": "1月草枯封草", "season_risk": "severe"}, '
        '{"name": "西双版纳雨林", "reason": "徒步雨林", "season_note": "雨季蚂蟥多", "season_risk": "severe"}]}',
        '{"estimates": [{"name": "呼伦贝尔", "transport_est": "直飞约3h"}]}',
        '{"reply": "推荐呼伦贝尔。", "candidates": [{"name": "呼伦贝尔", "fit_reason": "唯一可行"}]}',
    ])
    state = RequirementState(origin="成都", start_date="2026-01-10", days=4, adults=2)
    card = recommend_destinations(state, llm, FakeTools())
    assert len(card.candidates) == 1  # 保底：至少 1 个候选
    assert card.candidates[0]["name"] == "呼伦贝尔"  # 取 dropped 序首（最轻并列者）
    assert card.candidates[0]["season_note"] == "1月草枯封草"
    assert card.dropped == [{"name": "西双版纳雨林", "reason": "徒步雨林（季节提示：雨季蚂蟥多）"}]

def test_b5_invalid_risk_treated_none():
    """season_risk 非白名单值（"unknown"）→ 视为 none：候选保留、不进 dropped。"""
    llm = LLM_with([
        '{"candidates": [{"name": "厦门", "reason": "海滨", "season_note": "夏季台风", "season_risk": "unknown"}]}',
        '{"estimates": [{"name": "厦门", "transport_est": "直飞约2.5h"}]}',
        '{"reply": "推荐厦门。", "candidates": [{"name": "厦门", "fit_reason": "海滨"}]}',
    ])
    state = RequirementState(origin="成都", start_date="2026-12-26", days=4, adults=2)
    card = recommend_destinations(state, llm, FakeTools())
    assert [c["name"] for c in card.candidates] == ["厦门"]  # 无效 risk 不剔除
    assert card.candidates[0]["season_note"] == "夏季台风"  # note 保留
    assert card.dropped == []

def test_b5_missing_fields_backward_compatible():
    """旧形状 Phase A（无 season_* 无 dropped）→ 候选卡仍锁定六键（缺省回填不变），
    season_note 缺省 ""、card.dropped == []（向后兼容，输出与现状一致）。"""
    llm = LLM_with([
        '{"candidates": [{"name": "三亚", "reason": "12月温暖"}, {"name": "大理", "reason": "风花雪月"}]}',
        '{"estimates": [{"name": "三亚", "transport_est": "直飞约2.5h"}]}',
        '{"reply": "推荐三亚。", "candidates": [{"name": "三亚", "fit_reason": "晴暖直飞"}]}',
    ])
    state = RequirementState(origin="成都", start_date="2026-12-26", days=5, adults=2)
    card = recommend_destinations(state, llm, FakeTools())
    assert [c["name"] for c in card.candidates] == ["三亚", "大理"]
    sanya = card.candidates[0]
    assert set(sanya.keys()) == {"name", "transport_est", "rain_days", "weather_note",
                                 "fit_reason", "xhs_note", "season_note"}  # 六键 + season_note
    assert sanya["season_note"] == "" and sanya["fit_reason"] == "晴暖直飞"
    assert card.dropped == []

def test_pick_candidates_unit():
    """_pick_candidates 直调：混合 none/minor/severe → picked 顺序与四字段、dropped
    内容（note 非空组合「（季节提示：…）」，note 空用原 reason）；无效 risk → none；
    空/非 dict 输入 → ([], [])。"""
    phase_a = {
        "candidates": [
            {"name": "甲", "reason": "r1", "season_note": "n1", "season_risk": "none"},
            {"name": "乙", "reason": "r2", "season_note": "n2", "season_risk": "minor"},
            {"name": "丙", "reason": "r3", "season_note": "n3", "season_risk": "severe"},
            {"name": "丁", "reason": "r4"},                                # 缺省 → note ""/risk none
            {"name": "丙", "reason": "dup"},                              # 重复名去重
            {"reason": "noname"},                                         # 无 name 丢弃
            {"name": "戊", "reason": "r5", "season_risk": "unknown"},     # 无效 risk → none
            {"name": "己", "reason": "r6", "season_risk": "severe"},      # note 空 → 原 reason
        ]
    }
    picked, dropped = _pick_candidates(phase_a)
    assert picked == [
        {"name": "甲", "reason": "r1", "season_note": "n1", "season_risk": "none"},
        {"name": "乙", "reason": "r2", "season_note": "n2", "season_risk": "minor"},
        {"name": "丁", "reason": "r4", "season_note": "", "season_risk": "none"},
        {"name": "戊", "reason": "r5", "season_note": "", "season_risk": "none"},
    ]
    assert dropped == [
        {"name": "丙", "reason": "r3（季节提示：n3）"},
        {"name": "己", "reason": "r6"},  # season_note 为空 → 原样 reason
    ]
    assert _pick_candidates({}) == ([], [])
    assert _pick_candidates({"candidates": []}) == ([], [])
    assert _pick_candidates(None) == ([], [])

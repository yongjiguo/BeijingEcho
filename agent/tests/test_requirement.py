# agent/tests/test_requirement.py
from trip_agent.requirement import RequirementState

def test_empty_state_missing_all():
    # M2b Task 5：origin 移出核心必填（本地游可不填），缺失集合只剩四项
    s = RequirementState()
    assert set(s.missing_core()) == {"start_date", "days", "party", "destination"}
    assert not s.is_ready()

def test_local_trip_ready_without_origin():
    # 本地游：目的地即出发地，不填 origin 也应核心齐备并可转 TripRequest（origin=None）
    s = RequirementState(destination="成都", start_date="2026-12-26", days=2, adults=2)
    assert s.missing_core() == []
    assert s.is_ready()
    req = s.to_request()
    assert req.origin is None          # 绝不用 destination 顶替（否则会造"成都→成都"假机票）
    assert req.destination == "成都"

def test_patch_extraction_and_merge():
    s = RequirementState()
    s.apply_patch({"origin": "成都", "destination": "三亚", "days": "5", "adults": "2",
                   "elders": 2, "start_date": "2026-12-26", "preferences": ["历史古迹", "历史古迹"], "junk": "x"})
    assert s.is_ready()
    assert s.days == 5 and s.adults == 2 and s.preferences == ["历史古迹"]
    assert "junk" not in str(s.summary()).lower()  # junk 被忽略

def test_non_positive_days_is_missing():
    # 审查裁决：days<=0 视为未填，否则 collect 0 天天气/plan prompt 自相矛盾
    for bad in (0, -2):
        s = RequirementState(origin="成都", destination="三亚",
                             start_date="2026-12-26", days=bad, adults=2)
        assert "days" in s.missing_core()
        assert not s.is_ready()

def test_partial_ready_needs_destination():
    s = RequirementState(origin="成都", start_date="2026-12-26", days=3, adults=2)
    assert s.missing_core() == ["destination"]

def test_to_request_roundtrip():
    s = RequirementState(origin="成都", destination="北京", start_date="2026-12-26",
                         days=2, adults=2, budget=6000, preferences=["烤鸭"])
    req = s.to_request()
    assert req.origin == "成都" and req.days == 2 and req.budget == 6000

def test_summary_mentions_missing():
    s = RequirementState(origin="成都")
    text = s.summary()
    assert "成都" in text and ("目的地" in text or "destination" in text)


# ---- 酒店要素（可选）：问一次但绝不阻塞规划 ----

def test_hotel_is_optional_not_in_missing_core():
    """未填酒店不影响核心要素齐备：missing_core 不含 hotel，is_ready 仍为真。"""
    s = RequirementState(destination="北京", start_date="2026-12-26", days=2, adults=2)
    assert s.hotel is None
    assert s.missing_core() == []
    assert s.is_ready()
    assert "酒店" not in s.summary()  # 未填则摘要不提酒店，避免暗示必填


def test_apply_patch_accepts_hotel():
    """patch 接受 hotel 键（非空字符串）；空串/非字符串静默忽略，与 origin 同口径。"""
    s = RequirementState()
    s.apply_patch({"hotel": "北京王府井希尔顿", "junk": "x"})
    assert s.hotel == "北京王府井希尔顿"
    s.apply_patch({"hotel": ""})            # 空串忽略，不清空已填
    assert s.hotel == "北京王府井希尔顿"
    s.apply_patch({"hotel": 123})           # 非字符串忽略
    assert s.hotel == "北京王府井希尔顿"
    s.apply_patch({"hotel": "上海外滩华尔道夫"})  # 用户更正以最新为准
    assert s.hotel == "上海外滩华尔道夫"


def test_summary_shows_hotel_when_filled():
    s = RequirementState(origin="成都", hotel="北京王府井希尔顿")
    assert "北京王府井希尔顿" in s.summary()


def test_to_request_passes_hotel():
    s = RequirementState(destination="北京", start_date="2026-12-26", days=2, adults=2,
                         hotel="北京王府井希尔顿")
    assert s.to_request().hotel == "北京王府井希尔顿"
    s2 = RequirementState(destination="北京", start_date="2026-12-26", days=2, adults=2)
    assert s2.to_request().hotel is None

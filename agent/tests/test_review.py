# agent/tests/test_review.py
"""review.py 单测：反馈改写（LLM 假体）与 budget 骨架机械兜底。

兜底背景（2026-12-19 实测复现）：用户对五类预算全填「去掉这段」时，模型两种
坏形态都会出现——① 内容正确但 JSON 有手误（整体解析失败，客户端原参数重发）；
② JSON 合法但 budget 退化成空对象 `{}`。②会撞 validate 结构门
（budget 为 dict 但无任何五分类键含 items）→ 修订必然失败。
故在 validate 前做机械兜底：用旧数据的分类骨架补回空分类（明细清空、金额 0），
既保住「清空预算明细」语义，也免掉一轮注定失败的 LLM 重试。
"""
import json
import pathlib

import pytest

from trip_agent import review
from trip_agent.llm import LLM, FakeLLM
from trip_agent.review import diff_new_entities, normalize_entity_name
from trip_agent.validate import validate_trip

FIXTURE = pathlib.Path(__file__).parent / "fixtures" / "beijing_trip.json"
CATS = tuple(review.CATEGORY_LABELS)  # transport/accommodation/food/tickets/other


def load() -> dict:
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


def LLM_with(fake: FakeLLM) -> LLM:
    llm = LLM(api_key="test")
    llm._chat = lambda system, user, mt: fake.next()  # 实例属性覆盖，免 monkeypatch
    return llm


def budget_feedback() -> dict:
    """用户对五类预算全填「去掉这段」的反馈包（线上 feedback-v2 的最小复刻）。"""
    return {
        "dir": "plan-x",
        "version": 1,
        "overall": "",
        "edits": [{"target": "budget.%s" % c, "instruction": "去掉这段"} for c in CATS],
    }


def test_restore_budget_skeleton_is_noop_when_categories_present():
    """模型给了带 items 的分类键 → 不兜底，原样返回 False。"""
    old = load()
    data = json.loads(json.dumps(old))
    assert review._restore_budget_skeleton(data, old) is False
    assert data["budget"] == old["budget"]


def test_restore_budget_skeleton_restores_tickets_on_mismatch():
    """分类骨架都在、只有门票被清空 → 门票与景点活动失配，保回旧门票（P1' 扩守卫）。

    validate._check_tickets 要求「budget.tickets.items 合计 = activities 非餐活动
    cost 合计」。模型按「删门票」把 tickets 清空但没动景点时，旧守卫（只看"有没有带
    items 的分类键"）判定为"无需兜底"，于是必然撞 TICKETS_ACTIVITY_MISMATCH →
    重试 → 仍失败 → ReviewError。扩守卫后按旧门票值补回，指令其余部分照常生效。
    """
    old = load()
    data = json.loads(json.dumps(old))
    data["budget"]["tickets"] = {"items": [], "subtotal": 0}
    assert review._restore_budget_skeleton(data, old) is True
    assert data["budget"]["tickets"] == old["budget"]["tickets"]
    assert validate_trip(data) == []


def test_restore_budget_skeleton_is_noop_when_tickets_already_match():
    """门票与景点本就一致（原状）→ 不再介入，False，数据原样。"""
    old = load()
    data = json.loads(json.dumps(old))
    assert review._restore_budget_skeleton(data, old) is False
    assert data["budget"]["tickets"] == old["budget"]["tickets"]


def test_infeasible_ticket_removal_flags_budget_wipe():
    """五类预算全填「去掉这段」（含门票）且未动景点 → 预检拦下并给人话提示。

    门票预算与行程景点是硬绑定的（validate._check_tickets）：只删门票而不动景点，
    指令本身自相矛盾。故在调模型前静态识别，省一次 ~16K token 的注定无解调用。
    """
    note = review.infeasible_ticket_removal(load(), budget_feedback())
    assert note and "硬绑定" in note


def test_infeasible_ticket_removal_ignores_non_delete_instruction():
    """只改门票金额（非删除类动词）不拦——金额调整本身是可满足的诉求。"""
    fb = {"edits": [{"target": "budget.tickets", "instruction": "门票按半价重算"}]}
    assert review.infeasible_ticket_removal(load(), fb) is None


def test_infeasible_ticket_removal_skips_when_activities_also_edited():
    """删门票同时给了景点调整 → 视为已一并处理，不拦。"""
    fb = budget_feedback()
    fb["edits"].append({"target": "days[0].activities[1]", "instruction": "去掉这个景点"})
    assert review.infeasible_ticket_removal(load(), fb) is None


def test_restore_budget_skeleton_fills_empty_budget():
    """模型把 budget 清成空对象 → 补回骨架：四类清空、tickets 原样保留。

    tickets 例外原因：validate._check_tickets 要求其合计等于 activities 非餐
    活动 cost 合计，清空必然失配（详见 review._restore_budget_skeleton docstring）。
    """
    old = load()
    data = json.loads(json.dumps(old))
    data["budget"] = {}
    assert review._restore_budget_skeleton(data, old) is True
    for cat in ("transport", "accommodation", "food", "other"):
        assert data["budget"][cat] == {"items": [], "subtotal": 0}
    assert data["budget"]["tickets"] == old["budget"]["tickets"]
    assert data["budget"]["total"] == old["budget"]["tickets"]["subtotal"]


def test_apply_feedback_recovers_from_emptied_budget_without_retry():
    """空 budget 走兜底后通过校验，且只消耗 1 条 LLM 响应（证明未走重试）。"""
    old = load()
    emptied = json.loads(json.dumps(old))
    emptied["budget"] = {}
    fake = FakeLLM([json.dumps(emptied, ensure_ascii=False)])  # 仅 1 条：走重试即队列空报错
    new = review.apply_feedback(old, budget_feedback(), LLM_with(fake))
    assert fake.used == 1
    assert validate_trip(new) == []
    for cat in ("transport", "accommodation", "food", "other"):
        assert new["budget"][cat] == {"items": [], "subtotal": 0}
    assert new["budget"]["tickets"] == old["budget"]["tickets"]


def test_apply_feedback_repairs_display_field_types():
    """run9 崩溃形态：dateRange/travelers 被写成 dict → 页面 JS .split() 崩。

    validate 不校验这两个字段的类型，故修订路径必须机械转成字符串，
    否则会漏到页面（renderTips 中断 → 贴士 0 条 + html < 50KB）。
    """
    old = load()
    broken = json.loads(json.dumps(old))
    broken["dateRange"] = {"startDate": "2026-12-20", "endDate": "2026-12-23"}
    broken["travelers"] = {"total": 2, "description": "2 成人"}
    fake = FakeLLM([json.dumps(broken, ensure_ascii=False)])
    new = review.apply_feedback(old, budget_feedback(), LLM_with(fake))
    assert isinstance(new["dateRange"], str) and "2026-12-20" in new["dateRange"]
    assert isinstance(new["travelers"], str) and "2 成人" in new["travelers"]
    assert validate_trip(new) == []


def test_apply_feedback_fills_hotel_string_defaults():
    """F1 兜底此前只在规划路径：模型漏 highlights → 页面 JS 对 undefined 调 .split() 崩。"""
    old = load()
    broken = json.loads(json.dumps(old))
    for hotel in broken["hotels"]:
        hotel.pop("highlights", None)
        hotel["area"] = None
    fake = FakeLLM([json.dumps(broken, ensure_ascii=False)])
    new = review.apply_feedback(old, budget_feedback(), LLM_with(fake))
    for hotel in new["hotels"]:
        assert hotel["highlights"] == ""
        assert hotel["area"] == ""
    assert validate_trip(new) == []


def test_apply_feedback_canonicalizes_budget_noise_keys():
    """plan 路径的 _canonicalize_budget 此前没接到修订路径：杂音键会让页面预算区崩。"""
    old = load()
    dirty = json.loads(json.dumps(old))
    dirty["budget"]["currency"] = "CNY"                                    # 杂音键 → 剥离
    dirty["budget"]["shopping"] = {"items": [{"name": "纪念品", "cost": 100}],
                                   "subtotal": 100}                        # 溢出分类 → 并入 other
    fake = FakeLLM([json.dumps(dirty, ensure_ascii=False)])
    new = review.apply_feedback(old, budget_feedback(), LLM_with(fake))
    assert "currency" not in new["budget"]
    assert "shopping" not in new["budget"]
    assert any(item["name"] == "纪念品" for item in new["budget"]["other"]["items"])
    assert validate_trip(new) == []


def test_apply_feedback_still_raises_when_old_budget_has_no_categories():
    """旧数据本身就没有分类骨架 → 无从兜底，仍按原逻辑抛 ReviewError。"""
    old = load()
    old["budget"] = {}
    bad = json.loads(json.dumps(old))
    bad["budget"] = {}
    payload = json.dumps(bad, ensure_ascii=False)
    fake = FakeLLM([payload, payload])  # 两次尝试各 1 条响应
    with pytest.raises(review.ReviewError) as exc:
        review.apply_feedback(old, budget_feedback(), LLM_with(fake))
    assert "budget 缺少任何带 items 的分类键" in str(exc.value)
    assert fake.used == 2


# ---------- 实体 diff（深度模式批 3：对新增景点/酒店即时采集再回灌） ----------

def test_normalize_entity_name():
    """LLM 改写会给同一景点加括号修饰（全角/半角皆有），规范化后才能精确比对。"""
    assert normalize_entity_name("慕田峪长城（缆车上下）") == "慕田峪长城"
    assert normalize_entity_name(" 故宫博物院 (上午) ") == "故宫博物院"


def test_diff_ignores_meal_and_bracket_suffix_changes():
    """餐名变化不触发（LLM 每轮可能换餐厅说法，必误判）；括号后缀变化不触发。"""
    old = load(); new = json.loads(json.dumps(old))
    new["days"][1]["activities"][2]["meal"]["name"] = "换一家涮肉店"           # 餐名变化不触发
    new["days"][3]["activities"][1]["name"] = "长陵（拾遗补缺）"               # 括号后缀不触发
    assert diff_new_entities(old, new) == []


def test_diff_reports_new_poi_and_hotel():
    """真新增的景点/酒店要报出来，且返回 new_data 里的原名（采集用它），poi 先 hotel 后。

    景点名不能撞 fixture：原有「慕田峪长城」时，加「慕田峪长城（夜游）」规范化后同名、
    按口径不算新增（这正是去括号的目的），故用 fixture 里没有的「司马台长城（夜游）」。
    """
    old = load(); new = json.loads(json.dumps(old))
    new["days"][0]["activities"].append({"time": "20:00", "name": "司马台长城（夜游）", "duration": "1h", "cost": 0, "transport": "", "note": ""})
    new["hotels"].append({"name": "北京饭店", "area": "", "pricePerNight": 800, "highlights": "", "rating": "4.6"})
    assert diff_new_entities(old, new) == [{"kind": "poi", "name": "司马台长城（夜游）"}, {"kind": "hotel", "name": "北京饭店"}]

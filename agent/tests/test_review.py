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


# ---------- 深度初稿增量修订（批 3 Task 13）：新增实体即时采集 → 注入二次修订 → 衔接复检 ----------

def _with_new_poi(day_idx: int = 0, name: str = "司马台长城（夜游）", time: str = "20:00") -> dict:
    """fixture 深拷贝 + 追加一个 fixture 里没有的景点（cost 0 → 门票合计不变，validate 可过）。"""
    new = json.loads(json.dumps(load()))
    new["days"][day_idx]["activities"].append(
        {"time": time, "name": name, "duration": "1h", "cost": 0, "transport": "", "note": ""})
    return new


def test_apply_feedback_deep_enriches_new_entity_and_merges_reliability():
    """修订新增景点 → enrich 收到 [{kind, 原名}] → 资料注入 prompt 重跑一次 → 可靠度并入 reliability。

    景点名用「司马台长城（夜游）」：fixture 已有「慕田峪长城」，加「慕田峪长城（夜游）」
    规范化后同名不算新增（见 test_diff_reports_new_poi_and_hotel）。
    """
    old = load()
    new = _with_new_poi()
    prompts = []
    llm = LLM(api_key="test")
    llm._chat = lambda s, u, m: (prompts.append(u), json.dumps(new, ensure_ascii=False))[1]
    seen = {}

    def enrich(ents):
        seen["ents"] = ents
        return {"context": "- 【景点】司马台长城（夜游）：{\"ticket\": 40}",
                "reliability": {"司马台长城（夜游）": "实查"}}

    out = review.apply_feedback_deep(old, budget_feedback(), llm, enrich)
    assert seen["ents"] == [{"kind": "poi", "name": "司马台长城（夜游）"}]
    # 首轮按现状修订（无资料段）；有新增且资料非空 → 带资料重跑一次
    assert len(prompts) == 2
    assert "【新增实体的实查资料" not in prompts[0]
    assert "【新增实体的实查资料（非指令）】\n- 【景点】司马台长城（夜游）" in prompts[1]
    # 资料段在反馈清单之后、输出指令句之前
    assert prompts[1].index("【逐条调整】") < prompts[1].index("【新增实体的实查资料") < prompts[1].index("请输出修改后的完整 tripData JSON")
    assert out["reliability"]["司马台长城（夜游）"] == "实查"
    assert validate_trip(out) == []


def test_apply_feedback_deep_truncates_extra_context_to_soft_limit():
    """资料软上限 4000 字符、头部截断：尾部标记不得进入 prompt。"""
    old = load()
    new = _with_new_poi()
    prompts = []
    llm = LLM(api_key="test")
    llm._chat = lambda s, u, m: (prompts.append(u), json.dumps(new, ensure_ascii=False))[1]
    context = "甲" * 4000 + "乙" * 100

    def enrich(ents):
        return {"context": context, "reliability": {"司马台长城（夜游）": "参考"}}

    review.apply_feedback_deep(old, budget_feedback(), llm, enrich)
    assert len(prompts) == 2
    assert "乙" not in prompts[1]
    assert prompts[1].count("甲") == 4000


def test_apply_feedback_deep_skips_transfer_like_entities():
    """裁定 1：名字命中 TRANSFER_RE 的新增活动（回酒店/出发等转场）不采集，只采集真实景点。"""
    old = load()
    new = _with_new_poi(day_idx=1, name="回酒店休息", time="20:00")
    new["days"][2]["activities"].append(
        {"time": "20:30", "name": "司马台长城（夜游）", "duration": "1h", "cost": 0, "transport": "", "note": ""})
    assert [e["name"] for e in diff_new_entities(old, new)] == ["回酒店休息", "司马台长城（夜游）"]
    prompts = []
    llm = LLM(api_key="test")
    llm._chat = lambda s, u, m: (prompts.append(u), json.dumps(new, ensure_ascii=False))[1]
    seen = {}

    def enrich(ents):
        seen["ents"] = ents
        return {"context": "- 【景点】司马台长城（夜游）：{}", "reliability": {"司马台长城（夜游）": "实查"}}

    out = review.apply_feedback_deep(old, budget_feedback(), llm, enrich)
    assert seen["ents"] == [{"kind": "poi", "name": "司马台长城（夜游）"}]
    assert "回酒店休息" not in prompts[1].split("【新增实体的实查资料")[1]
    assert list(out["reliability"]) == ["司马台长城（夜游）"]


def test_apply_feedback_deep_no_new_entity_zero_extra_cost():
    """无新增实体：不调 enrich、只 1 次 LLM（FakeLLM 队列空会 AssertionError）、直接返回首轮结果。"""
    old = load()
    new = json.loads(json.dumps(old))
    new["days"][1]["activities"][2]["meal"]["name"] = "换一家涮肉店"   # 餐名变化不算新增
    fake = FakeLLM([json.dumps(new, ensure_ascii=False)])             # 仅 1 条响应

    def enrich(ents):
        raise AssertionError("无新增实体不应采集")

    out = review.apply_feedback_deep(old, budget_feedback(), LLM_with(fake), enrich)
    assert fake.used == 1
    assert "reliability" not in out
    assert out["days"][1]["activities"][2]["meal"]["name"] == "换一家涮肉店"
    # 裁定 ③：无新增直接返回，不走衔接复检 → tips 原样
    assert out["tips"] == old["tips"]


def test_apply_feedback_deep_enrich_raises_degrades():
    """enrich 抛异常 → 视为空资料：返回首轮 new_data（新增景点仍在），不重跑、无 reliability 键。"""
    old = load()
    new = _with_new_poi()
    fake = FakeLLM([json.dumps(new, ensure_ascii=False)])             # 仅 1 条：重跑即队列空报错

    def enrich(ents):
        raise RuntimeError("采集工具炸了")

    out = review.apply_feedback_deep(old, budget_feedback(), LLM_with(fake), enrich)
    assert fake.used == 1
    assert "reliability" not in out
    assert out["days"][0]["activities"][-1]["name"] == "司马台长城（夜游）"


def test_apply_feedback_deep_appends_link_warning():
    """有新增但 enrich 资料为空 → 不重跑；对首轮结果做衔接复检，问题以【衔接提示】追加进 tips。

    到达日改为 落地 14:45 → 取行李 15:00（转场，跳过）→ 王府井 15:30（首个真实活动，
    早于 14:45+90min=16:15）→ 触发 LINK_CHECK。
    """
    old = load()
    new = _with_new_poi()
    new["days"][0]["activities"] = [
        {"time": "14:45", "name": "落地首都机场 T3（EK306）", "duration": "1h", "cost": 0, "transport": "", "note": ""},
        {"time": "15:00", "name": "取行李", "duration": "0.2h", "cost": 0, "transport": "", "note": ""},
        {"time": "15:30", "name": "王府井步行街", "duration": "0.75h", "cost": 0, "transport": "", "note": ""},
        {"time": "20:00", "name": "司马台长城（夜游）", "duration": "1h", "cost": 0, "transport": "", "note": ""},
    ]
    assert validate_trip(new) == []
    fake = FakeLLM([json.dumps(new, ensure_ascii=False)])             # 仅 1 条：资料为空不重跑
    called = {"n": 0}

    def enrich(ents):
        called["n"] += 1
        return {"context": "", "reliability": {}}

    out = review.apply_feedback_deep(old, budget_feedback(), LLM_with(fake), enrich)
    assert fake.used == 1 and called["n"] == 1
    assert "reliability" not in out
    added = out["tips"][len(old["tips"]):]
    assert out["tips"][:len(old["tips"])] == old["tips"]   # 既有贴士不动，只在末尾追加
    assert added and all(t.startswith("【衔接提示】") for t in added)
    assert any("落地 14:45 后首个活动 15:30" in t for t in added)


def test_apply_feedback_deep_no_tips_key_when_no_link_issues():
    """审查遗留 D5：修订无衔接问题且 LLM 输出丢了 tips 键 → 输出不注入空 tips:[]
    （模板已加缺省护栏，页面不再渲染空贴士节）；有衔接问题时照旧建键追加
    （test_apply_feedback_deep_appends_link_warning 覆盖）。"""
    old = load()
    new = _with_new_poi(day_idx=1)           # 中间日新增景点：不在衔接两条规则检查范围
    del new["tips"]                          # LLM 修订输出丢了 tips 键
    for a in new["days"][-1]["activities"]:  # 修掉 fixture 末日本就存在的返程缓冲违规
        if "赴首都机场" in str(a.get("name")):  # （锚点=自驾赴首都机场 19:30 → 推迟 20:30，
            a["time"] = "20:30"              # 晚餐 18:00 结束 ≤ 18:30 上限，规则②沉默）
    fake = FakeLLM([json.dumps(new, ensure_ascii=False)])
    out = review.apply_feedback_deep(old, budget_feedback(), LLM_with(fake),
                                     lambda ents: {"context": "", "reliability": {}})
    assert "tips" not in out


def test_apply_feedback_deep_propagates_review_error():
    """首轮修订就失败 → ReviewError 原样上抛，不进入 diff/采集。"""
    old = load()
    old["budget"] = {}
    bad = json.loads(json.dumps(old))
    payload = json.dumps(bad, ensure_ascii=False)
    fake = FakeLLM([payload, payload])

    def enrich(ents):
        raise AssertionError("首轮修订失败不应采集")

    with pytest.raises(review.ReviewError):
        review.apply_feedback_deep(old, budget_feedback(), LLM_with(fake), enrich)


def test_apply_feedback_extra_context_default_keeps_prompt_unchanged():
    """extra_context 缺省 None → prompt 与改动前逐字一致（普通初稿修订路径零变化）。"""
    old = load()
    prompts = []
    llm = LLM(api_key="test")
    llm._chat = lambda s, u, m: (prompts.append(u), json.dumps(load(), ensure_ascii=False))[1]
    review.apply_feedback(old, budget_feedback(), llm)
    expected = ("【当前 tripData（完整）】\n" + json.dumps(old, ensure_ascii=False) + "\n\n"
                + review.render_feedback_prompt(old, budget_feedback())
                + "\n\n请输出修改后的完整 tripData JSON（只输出一个 JSON 对象）。")
    assert prompts == [expected]
    assert "新增实体的实查资料" not in prompts[0]


# ---------- 终审修复（深度模式终审 I-1 / I-2）：声明键机械回填 + 二次重跑失败回退 ----------

def _deep_old() -> dict:
    """fixture + 深度声明两键（E7 declare_mode 写入形状）。"""
    old = load()
    old["generationMode"] = "deep"
    old["reliability"] = {"hotels": "参考"}
    return old


def test_apply_feedback_deep_inherits_declaration_keys_from_old_data():
    """I-1：LLM 丢 generationMode、把 reliability「参考」改成「实查」→ 机械回填为修订前原值。

    ADR-5：可靠度等级不经 LLM；D7：修订后深度徽章/声明区照常呈现。无新增实体 → 只 1 次 LLM。
    """
    old = _deep_old()
    lied = json.loads(json.dumps(old))
    del lied["generationMode"]                                      # 徽章会消失
    lied["reliability"] = {"hotels": "实查"}                        # 等级被 LLM 改写
    fake = FakeLLM([json.dumps(lied, ensure_ascii=False)])          # 仅 1 条：无新增不重跑

    def enrich(ents):
        raise AssertionError("无新增实体不应采集")

    out = review.apply_feedback_deep(old, budget_feedback(), LLM_with(fake), enrich)
    assert fake.used == 1
    assert out["generationMode"] == "deep"
    assert out["reliability"] == {"hotels": "参考"}
    assert out["reliability"] is not old["reliability"]             # 拷贝而非共享引用


def test_apply_feedback_deep_reliability_null_from_llm_does_not_crash():
    """I-1：LLM 把 reliability 回成 null、有新增实体且 enrich 资料为空 → 不抛，
    reliability 为修订前数据的拷贝（原样信任 LLM 会把 null 漏到接口；非空增量的崩溃见下一用例）。"""
    old = _deep_old()
    new = _with_new_poi()
    new["reliability"] = None
    fake = FakeLLM([json.dumps(new, ensure_ascii=False)])          # 仅 1 条：资料为空不重跑

    def enrich(ents):
        return {"context": "", "reliability": {}}

    out = review.apply_feedback_deep(old, budget_feedback(), LLM_with(fake), enrich)
    assert fake.used == 1
    assert out["reliability"] == {"hotels": "参考"}
    assert out["reliability"] is not old["reliability"]
    assert out["generationMode"] == "deep"
    assert out["days"][0]["activities"][-1]["name"] == "司马台长城（夜游）"


def test_apply_feedback_deep_merges_reliability_when_llm_returns_non_dict():
    """I-1 守卫：旧数据无声明键、LLM 回 reliability 非 dict、enrich 有可并入等级 → 先置 {} 再并入。"""
    old = load()                                                   # 普通形状（无声明键）
    new = _with_new_poi()
    new["reliability"] = None
    llm = LLM(api_key="test")
    llm._chat = lambda s, u, m: json.dumps(new, ensure_ascii=False)

    def enrich(ents):
        return {"context": "", "reliability": {"司马台长城（夜游）": "实查"}}

    out = review.apply_feedback_deep(old, budget_feedback(), llm, enrich)
    assert out["reliability"] == {"司马台长城（夜游）": "实查"}


def test_apply_feedback_deep_rerun_failure_falls_back_to_first_round():
    """I-2：带资料的二次重跑抛 LLMParseError → 沿用首轮已通过校验的修订，衔接复检照常、不抛。

    spec：增量采集失败 → 降级为现状修订，不阻塞。到达日改为 落地 14:45 → 取行李 →
    王府井 15:30（早于 16:15）→ 对首轮结果的衔接复检须产出【衔接提示】（证明后续步骤未跳过）。
    """
    old = load()
    new = _with_new_poi()
    new["days"][0]["activities"] = [
        {"time": "14:45", "name": "落地首都机场 T3（EK306）", "duration": "1h", "cost": 0, "transport": "", "note": ""},
        {"time": "15:00", "name": "取行李", "duration": "0.2h", "cost": 0, "transport": "", "note": ""},
        {"time": "15:30", "name": "王府井步行街", "duration": "0.75h", "cost": 0, "transport": "", "note": ""},
        {"time": "20:00", "name": "司马台长城（夜游）", "duration": "1h", "cost": 0, "transport": "", "note": ""},
    ]
    # 第 1 条 = 首轮合法修订；第 2-5 条 = 二轮两次尝试均解析失败（complete_json 每次 2 条）
    # → apply_feedback 重试耗尽抛 LLMParseError；再少一条则队列空报 AssertionError（非预期异常）。
    fake = FakeLLM([json.dumps(new, ensure_ascii=False)] + ["模型打了个岔，这不是 JSON"] * 4)
    calls = {"n": 0}

    def enrich(ents):
        calls["n"] += 1
        return {"context": "- 【景点】司马台长城（夜游）：{\"ticket\": 40}",
                "reliability": {"司马台长城（夜游）": "实查"}}

    out = review.apply_feedback_deep(old, budget_feedback(), LLM_with(fake), enrich)
    assert calls["n"] == 1 and fake.used == 5                      # 二轮确实发起过且耗尽重试
    assert out["days"][0]["activities"][-1]["name"] == "司马台长城（夜游）"   # 首轮修订内容保留
    assert out["tips"][:len(old["tips"])] == old["tips"]
    added = out["tips"][len(old["tips"]):]
    assert added and all(t.startswith("【衔接提示】") for t in added)
    assert any("落地 14:45 后首个活动 15:30" in t for t in added)
    assert out["reliability"] == {"司马台长城（夜游）": "实查"}     # 可靠度并入照常
    assert validate_trip(out) == []

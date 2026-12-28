# agent/tests/test_validate.py
import json, pathlib
from trip_agent.validate import validate_trip

FIXTURE = pathlib.Path(__file__).parent / "fixtures" / "beijing_trip.json"

def load():
    return json.loads(FIXTURE.read_text(encoding="utf-8"))

def test_real_beijing_sample_passes():
    assert validate_trip(load()) == []

def test_budget_sum_mismatch():
    d = load(); d["budget"]["food"]["subtotal"] += 100
    issues = validate_trip(d)
    assert any(i.issue_type == "BUDGET_SUM_MISMATCH" for i in issues)

def test_tickets_activity_mismatch():
    d = load()
    d["budget"]["tickets"]["items"][0]["cost"] += 50  # 与 activity cost 不再同数
    assert any(i.issue_type == "TICKETS_ACTIVITY_MISMATCH" for i in validate_trip(d))

def test_time_order_and_meal_fields():
    d = load(); a = d["days"][1]["activities"]; a[0], a[1] = a[1], a[0]
    issues = validate_trip(d)
    assert any(i.issue_type == "TIME_ORDER" for i in issues)

def test_day_label_and_day_ref_in_text():
    d = load(); d["days"][2]["theme"] = "D3 深夜返程"
    issues = validate_trip(d)
    assert any(i.issue_type == "DAY_REF_IN_TEXT" for i in issues)

def test_real_beijing_sample_passes_both():
    # Review Focus #5：校验器与 generate.py --check 双向对齐（--check 部分在 Task 8 接入后完整生效，此处先锁 validate 侧）
    assert validate_trip(load()) == []

# ---- 以下为接口契约七类 issue_type 中、上述 brief 用例未覆盖规则的补充锁定 ----

def test_day_label_format():
    d = load(); d["days"][0]["dayLabel"] = "Day 0"
    issues = validate_trip(d)
    assert any(i.issue_type == "DAY_LABEL_FORMAT" and "D0" in i.fix_hint for i in issues)

def test_weather_icon():
    d = load(); d["days"][0]["weather"]["icon"] = "foggy"
    assert any(i.issue_type == "WEATHER_ICON" for i in validate_trip(d))

def test_meal_fields():
    d = load(); del d["days"][0]["activities"][4]["meal"]["perPerson"]
    assert any(i.issue_type == "MEAL_FIELDS" for i in validate_trip(d))

# ---- Task 7 裁决加固：days 非空数组 + budget 为 dict 两道形状门（STRUCTURE） ----

def test_structure_guards():
    assert validate_trip({})                                                # days 缺失
    assert validate_trip({"days": []})                                      # days 空数组
    d = load(); d["budget"] = "x"                                           # budget 非 dict
    issues = validate_trip(d)
    assert any(i.issue_type == "STRUCTURE" and i.path == "budget" for i in issues)

# ---- 终审修复波 I-3：非数值 cost 防御 / M-1：meal 空字典 ----

def test_non_numeric_budget_cost_reports_structure():
    d = load(); d["budget"]["food"]["items"][0]["cost"] = "免费"
    issues = validate_trip(d)                   # 不抛 TypeError，报 STRUCTURE
    assert any(i.issue_type == "STRUCTURE" and "budget.food.items" in i.path
               for i in issues)

def test_non_numeric_activity_cost_reports_structure():
    d = load()
    for day in d["days"]:                       # 找首个 cost>0 的非餐活动（D1 故宫）
        for a in day["activities"]:
            if not a.get("meal") and a.get("cost"):
                a["cost"] = "免费"
                break
        else:
            continue
        break
    issues = validate_trip(d)
    assert any(i.issue_type == "STRUCTURE" and i.path.endswith(".cost") for i in issues)

def test_numeric_costs_still_clean():
    d = load(); d["budget"]["food"]["items"][0]["cost"] = 141   # 数值改动不触发 STRUCTURE
    assert not any(i.issue_type == "STRUCTURE" for i in validate_trip(d))

def test_empty_meal_dict_reports_meal_fields():
    d = load(); d["days"][0]["activities"][4]["meal"] = {}      # 空 dict 必须报，不再漏
    assert any(i.issue_type == "MEAL_FIELDS" for i in validate_trip(d))

def test_missing_meal_key_not_reported():
    d = load(); del d["days"][0]["activities"][4]["meal"]       # meal 键不存在 → 非餐活动语义
    assert validate_trip(d) == []

# ---- 终审修复波 2 F2：weather 形态 / budget 五分类形态 / hotels 必有 name ----

def test_weather_non_dict_reports_structure():
    d = load(); d["weather"] = []                    # run8 崩 markdown 渲染的形态
    issues = validate_trip(d)
    assert any(i.issue_type == "STRUCTURE" and i.path == "weather" for i in issues)

def test_budget_without_category_blocks_reports_structure():
    d = load(); d["budget"] = {"total": 1}           # 五分类全部缺失（run8/10/11 近亲形态）
    issues = validate_trip(d)
    hit = [i for i in issues if i.issue_type == "STRUCTURE" and i.path == "budget"]
    assert hit
    hint = hit[0].fix_hint                            # fix_hint 列出五分类与 items 结构
    assert all(cat in hint for cat in ("transport", "accommodation", "food", "tickets", "other"))
    assert "items" in hint

def test_budget_with_any_items_category_not_flagged():
    d = load(); d["budget"].pop("other")             # 至少一个分类含 items → 不属本形态门
    assert not any(i.issue_type == "STRUCTURE" and i.path == "budget" for i in validate_trip(d))

def test_hotel_missing_name_reports_structure():
    d = load(); d["hotels"] = [{"highlights": ""}]   # 缺 name（身份字段，机械兜底不补）
    issues = validate_trip(d)
    assert any(i.issue_type == "STRUCTURE" and i.path.startswith("hotels") for i in issues)

def test_hotels_empty_list_not_flagged():
    d = load(); d["hotels"] = []                     # 空列表允许（既有口径），各项才须 name
    assert not any(i.issue_type == "STRUCTURE" and i.path.startswith("hotels")
                   for i in validate_trip(d))

# ---- M2b Task 6：人数一致性校验 PARTY_MISMATCH（期望值经参数传入，不污染 tripData） ----

def test_validate_party_mismatch():
    """顶层人数与期望值不一致 → PARTY_MISMATCH；缺省不传期望值时不报（旧调用方零改动）。"""
    d = load()                                        # fixture adults=1，budget 自洽
    issues = validate_trip(d, expected_party=(2, 1, 0))
    assert any(i.issue_type == "PARTY_MISMATCH" for i in issues)
    # 不传期望值 → 不报人数问题（既有 validate_trip(data) 调用零改动）
    assert not any(i.issue_type == "PARTY_MISMATCH" for i in validate_trip(d))
    # 顶层人数与期望值一致 → 不报
    d2 = load()
    d2["adults"], d2["children"], d2["elders"] = 2, 1, 0
    d2["budget"]["perPerson"] = d2["budget"]["total"] / (2 + 1)
    assert not any(i.issue_type == "PARTY_MISMATCH"
                   for i in validate_trip(d2, expected_party=(2, 1, 0)))

# ---- 深度模式 Task 8：E4 衔接验证 LINK_CHECK（落地/返程缓冲；仅 link_check=True 时启用） ----

from trip_agent.validate import (  # noqa: E402
    LINK_CHECK, _check_links, _duration_hours, _fmt_hm, _parse_hm)


def _day(acts, label="D0"):
    return {"dayLabel": label, "date": "12/19", "weekday": "五", "theme": "t",
            "weather": {"icon": "sunny", "high": 1, "low": 0}, "activities": acts}


def _act(time, name, duration="1h", **kw):
    return {"time": time, "name": name, "duration": duration,
            "cost": 0, "transport": "", "note": "", **kw}


def _two_days(first, last):
    return {"days": [_day(first), _day(last, "D1")]}


_SIGHTSEEING = [_act("09:00", "故宫博物院", "3h")]
# 到达日形状同 beijing fixture D0：落地 → 取车（转场）→ 入住（转场）→ 首个真实活动
_ARRIVAL_OK = [_act("14:45", "落地首都机场 T3（EK306）"), _act("15:45", "自驾出发（机场取车后）"),
               _act("17:00", "建国门索菲特大酒店入住"), _act("17:15", "王府井步行街", "0.75h")]
_ARRIVAL_BAD = [_act("14:45", "落地首都机场 T3（EK306）"), _act("15:30", "王府井步行街")]


def test_check_links_arrival_ok():
    # 落地 14:45；取车/入住均为转场活动跳过；首个真实活动 17:15 ≥ 16:15 → 通过；末日无航班 → 规则②沉默
    issues: list = []
    _check_links(_two_days(_ARRIVAL_OK, _SIGHTSEEING), issues)
    assert issues == []


def test_check_links_arrival_violated():
    # 落地 14:45 后 15:30 直接排首个活动（< 落地 + 90 分钟 = 16:15）→ 1 条 LINK_CHECK
    issues: list = []
    _check_links(_two_days(_ARRIVAL_BAD, _SIGHTSEEING), issues)
    assert [i.issue_type for i in issues] == [LINK_CHECK]
    assert issues[0].path == "days[0].activities"
    assert issues[0].message.startswith("落地 14:45 后首个活动 15:30 开始，缓冲不足 1.5 小时")
    assert "16:15" in issues[0].message                  # 降级 tips 只带 message，须含可执行的最早时间
    assert issues[0].fix_hint == "将 days[0] 首个活动推迟到 16:15 之后，或移到次日"


def test_check_links_arrival_ignores_lodging_checkin():
    """终审 I-3：「到达酒店，办理入住」是住宿到达不是航班落地 → 不作锚点，不报 LINK_CHECK。

    旧口径 ARRIVAL_RE 含「到达」会把 14:00 到达酒店当落地、把 15:00 故宫当首个真实活动
    （< 14:00+90min=15:30）→ 误报 + 无谓重排。spec 只认「落地」；排除住宿特征词后沉默。
    """
    issues: list = []
    _check_links(_two_days([_act("14:00", "到达酒店，办理入住"), _act("15:00", "出发前往故宫"),
                            _act("15:00", "故宫博物院")], _SIGHTSEEING), issues)
    assert issues == []


def test_check_links_departure_violated():
    # 末个活动 10:00 + 1.5h = 11:30 结束，距 11:30 前往机场不足 2 小时 → 1 条 LINK_CHECK
    issues: list = []
    _check_links(_two_days(_SIGHTSEEING, [_act("10:00", "北海公园", "1.5h"), _act("11:30", "前往机场 T3")]), issues)
    assert [i.issue_type for i in issues] == [LINK_CHECK]
    assert issues[0].path == "days[-1].activities"
    assert issues[0].message.startswith("末个活动 11:30 结束，距前往机场 11:30 不足 2 小时")
    assert "13:30" in issues[0].message                  # 前往机场不早于 末活动结束 + 120 分钟
    assert "09:30" in issues[0].fix_hint and "13:30" in issues[0].fix_hint


def test_check_links_departure_ok():
    # 同上但 14:00 才前往机场：11:30 ≤ 14:00 − 120 分钟 → 通过
    issues: list = []
    _check_links(_two_days(_SIGHTSEEING, [_act("10:00", "北海公园", "1.5h"), _act("14:00", "前往机场 T3")]), issues)
    assert issues == []


def test_check_links_boundaries_pass():
    # 边界：首个活动恰在落地 + 90 分钟、末活动结束恰在前往机场 − 120 分钟 → 均通过（≥ / ≤）
    issues: list = []
    _check_links(_two_days([_act("14:45", "落地首都机场 T3"), _act("16:15", "王府井步行街")],
                           [_act("10:00", "北海公园", "1.5h"), _act("13:30", "前往机场 T3")]), issues)
    assert issues == []


def test_check_links_silent_without_arrival_or_departure():
    # 两日都无落地/起飞活动 → 两条规则都沉默
    issues: list = []
    _check_links(_two_days(_SIGHTSEEING, [_act("10:00", "天坛公园")]), issues)
    assert issues == []


def test_check_links_silent_on_missing_or_invalid_times():
    # 锚点 time 非 HH:MM → 对应规则沉默（不抛异常）：落地 time 非法 → 规则①沉默；前往机场 time 非法 → 规则②沉默
    issues: list = []
    _check_links(_two_days([_act("落地后", "落地首都机场 T3"), _act("15:30", "王府井步行街")], _SIGHTSEEING), issues)
    assert issues == []
    issues = []
    _check_links(_two_days(_SIGHTSEEING, [_act("10:00", "北海公园", "1.5h"), _act("起飞前", "前往机场 T3")]), issues)
    assert issues == []


def test_check_links_single_day_applies_both_rules():
    """F2 裁定：单日行程不豁免规则②——days[0] 即 days[-1]，到达/返程两条规则各自独立判断。"""
    # 同一天既到达又返程：14:45 落地 → 15:30 首个真实活动（< 16:15，规则①违规）；
    # 末个真实活动 10:00 北海公园 1.5h → 11:30 前往机场（11:30 结束 > 09:30，规则②违规）→ 恰 2 条
    issues: list = []
    _check_links({"days": [_day([_act("14:45", "落地首都机场 T3"), _act("15:30", "王府井步行街"),
                                _act("10:00", "北海公园", "1.5h"), _act("11:30", "前往机场 T3")])]}, issues)
    assert [i.issue_type for i in issues] == [LINK_CHECK, LINK_CHECK]
    assert [i.path for i in issues] == ["days[0].activities", "days[-1].activities"]
    assert issues[0].message.startswith("落地 14:45 后首个活动 15:30 开始")
    assert issues[1].message.startswith("末个活动 11:30 结束，距前往机场 11:30 不足 2 小时")


def test_check_links_departure_treats_meal_as_real_activity():
    # 餐点活动视为真实活动（brief 裁定）：末个真实活动是 18:00 晚餐（无 duration → 18:00 结束），
    # 19:30 前往机场 → 18:00 > 17:30 → 报 LINK_CHECK
    issues: list = []
    _check_links(_two_days(_SIGHTSEEING, [
        _act("15:00", "后海", "2h"), _act("17:15", "回酒店取行李"),
        {"time": "18:00", "name": "晚餐", "meal": {"name": "简餐", "perPerson": 60}},
        _act("19:30", "自驾赴首都机场 T3", "1.2h")]), issues)
    assert [i.issue_type for i in issues] == [LINK_CHECK]
    assert issues[0].message.startswith("末个活动 18:00 结束，距前往机场 19:30 不足 2 小时")


def test_parse_hm_and_duration_hours():
    assert _parse_hm("14:45") == 885 and _parse_hm("9:05") == 545
    assert _parse_hm("") is None and _parse_hm("落地后") is None
    assert _parse_hm("25:00") is None and _parse_hm("12:60") is None and _parse_hm(None) is None
    assert _duration_hours("1.5h") == 1.5 and _duration_hours("45m") == 0.75
    assert _duration_hours("1h30m") == 1.5 and _duration_hours("1h") == 1.0
    assert _duration_hours("") == 0 and _duration_hours("半天") == 0 and _duration_hours(None) == 0


def test_duration_hours_numeric_values():
    """审查遗留 D7：LLM 偶发输出数字型 duration → 按小时解释；bool 排除、负数按 0。"""
    assert _duration_hours(2) == 2.0 and _duration_hours(1.5) == 1.5
    assert _duration_hours(True) == 0 and _duration_hours(-1) == 0


def test_check_links_departure_ignores_duty_free():
    """审查遗留 D3：「机场免税店购物」含「机场」但不作返程锚点 → 规则②沉默
    （现行把免税店当走向机场锚点、对北海公园误报 LINK_CHECK）。"""
    issues: list = []
    _check_links(_two_days(_SIGHTSEEING,
                           [_act("10:00", "北海公园", "1.5h"), _act("11:30", "机场免税店购物")]), issues)
    assert issues == []


def test_check_links_departure_numeric_duration_counts():
    """审查遗留 D7 集成：数值 duration=2（小时）参与缓冲计算 → 12:00 结束 > 11:00 上限 → 报违规
    （现行按 0 小时算 → 10:00 结束 ≤ 11:00 沉默，缓冲校验失真）。"""
    issues: list = []
    _check_links(_two_days(_SIGHTSEEING,
                           [_act("10:00", "北海公园", 2), _act("13:00", "前往机场 T3")]), issues)
    assert [i.issue_type for i in issues] == [LINK_CHECK]


def test_fmt_hm_next_day():
    """审查遗留 D6：越过 0 点的提示时间显示「次日 HH:MM」，不再是 25:00 式伪时间。"""
    assert _fmt_hm(1500) == "次日 01:00"
    assert _fmt_hm(1440) == "次日 00:00"
    issues: list = []
    _check_links(_two_days([_act("23:30", "落地首都机场 T3（EK306）"), _act("23:50", "王府井步行街", "0.25h")],
                           _SIGHTSEEING), issues)
    assert any("次日 01:00" in i.message for i in issues)     # 23:30+90min=25:00 → 次日 01:00


def test_day_theme_enum_rejected():
    """B1 日标题污染：days[i].theme 误取页面主题枚举值 → 逐日一条 DAY_THEME_ENUM，
    描述性主题不报；PAGE_THEMES 与 generate.THEMES 单一来源一致（防漂移）。"""
    from trip_agent.assets.generate import THEMES
    from trip_agent.validate import DAY_THEME_ENUM, PAGE_THEMES
    assert PAGE_THEMES == tuple(THEMES)
    data = _two_days([_act("09:00", "故宫博物院", "3h")], [_act("09:00", "北海公园", "1.5h")])
    data["days"][0]["theme"] = "imperial"
    data["days"][1]["theme"] = "紫禁城一整天（明史核心）"
    themed = [i for i in validate_trip(data) if i.issue_type == DAY_THEME_ENUM]
    assert [i.path for i in themed] == ["days[0].theme"]
    assert "imperial" in themed[0].message and "枚举" in themed[0].fix_hint
    for enum in PAGE_THEMES:                                  # 五个枚举值全部拦截
        data["days"][0]["theme"] = enum
        assert any(i.issue_type == DAY_THEME_ENUM and i.path == "days[0].theme"
                   for i in validate_trip(data)), enum


def test_validate_trip_link_check_off_by_default():
    """缺省不校验衔接（普通模式零变化）；link_check=True 时报 LINK_CHECK。"""
    data = _two_days(_ARRIVAL_BAD, _SIGHTSEEING)
    assert validate_trip(data) == []
    issues = validate_trip(data, link_check=True)
    assert [i.issue_type for i in issues] == [LINK_CHECK]


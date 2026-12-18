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


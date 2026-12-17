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

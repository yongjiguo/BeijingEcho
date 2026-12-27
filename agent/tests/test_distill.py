# agent/tests/test_distill.py
from datetime import date
from trip_agent.models import TripRequest
from trip_agent.collect import ResearchBundle
from trip_agent.distill import DigestCard, distill, render_digest_text

def bundle_with(hotels, xhs):
    return ResearchBundle(flights=[], hotels=hotels, pois=[], poi_facts={},
                          xhs_notes=xhs, weather=[], reliability={})

def test_hotel_top8_sorted():
    hotels = [{"name": f"酒店{i}", "price": 100 * (i + 1), "score": 4.0} for i in range(30)]
    req = TripRequest("成都", "北京", "2026-12-20", 2, 2, 0, 0, None, [])
    card = distill(bundle_with(hotels, []), req)
    assert len(card.hotel_cards) == 8
    assert card.hotel_cards[0]["score"] >= card.hotel_cards[-1]["score"]  # 评分降序

def test_distill_truncates_on_token_budget():  # Review Focus #4
    hotels = [{"name": f"酒店{i}", "price": 500, "score": 4.5} for i in range(30)]
    xhs = [{"title": f"笔记{i}", "content": "避雷" * 400} for i in range(10)]
    req = TripRequest("成都", "北京", "2026-12-20", 10, 2, 0, 0, None, [])
    card = distill(bundle_with(hotels, xhs), req, token_budget=2000)
    assert len(card.hotel_cards) <= 5 and len(card.xhs_takeaways) <= 5

def test_render_digest_text_is_compact():
    card = distill(bundle_with([{"name": "酒店A", "price": 500, "score": 4.7}], []), 
                   TripRequest("成都", "北京", "2026-12-20", 2, 2, 0, 0, None, []))
    text = render_digest_text(card)
    assert "酒店A" in text and "\n" in text

# ---- 以下锁定派单实现要点的字段内容格式 ----

def bundle_full(**kw):
    base = dict(flights=[], hotels=[], pois=[], poi_facts={},
                xhs_notes=[], weather=[], reliability={})
    base.update(kw)
    return ResearchBundle(**base)

REQ = TripRequest("成都", "北京", "2026-12-20", 2, 2, 0, 0, None, [])

def test_weather_summary_one_line():
    weather = [{"condition": "晴", "high": 3, "low": -5},
               {"condition": "多云", "high": 5, "low": -2}]
    card = distill(bundle_full(weather=weather), REQ)
    # 编号与页面 dayLabel 同基准（D0 起，到达日为 D0）
    assert card.weather_summary == "D0 晴 -5~3℃；D1 多云 -2~5℃"

def test_weather_summary_empty_fallback():
    card = distill(bundle_full(), REQ)
    assert card.weather_summary == "暂无天气数据"

def test_hotel_tie_break_by_price():
    hotels = [{"name": "贵", "price": 900, "score": 4.5},
              {"name": "便宜", "price": 100, "score": 4.5}]
    card = distill(bundle_with(hotels, []), REQ)
    assert [h["name"] for h in card.hotel_cards] == ["便宜", "贵"]  # 同分按 price 升序

def test_flight_options_top3():
    flights = [{"flightNo": f"CA{i}", "depTime": "07:00", "adultPrice": 900 + i}
               for i in range(5)]
    card = distill(bundle_full(flights=flights), REQ)
    assert card.flight_options == [
        {"flightNo": "CA0", "depTime": "07:00", "adultPrice": 900},
        {"flightNo": "CA1", "depTime": "07:00", "adultPrice": 901},
        {"flightNo": "CA2", "depTime": "07:00", "adultPrice": 902},
    ]

def test_poi_cards_merge_pois_and_facts():
    pois = [{"name": "颐和园", "ticket": 30, "hours": "6:30-18:00"}]
    poi_facts = {"颐和园": {"ticket": 30, "hours": "6:30-18:00"},
                 "故宫": {"ticket": 60, "hours": "8:30-17:00"}}
    card = distill(bundle_full(pois=pois, poi_facts=poi_facts), REQ)
    assert card.poi_cards == [
        {"name": "颐和园", "ticket": 30, "hours": "6:30-18:00"},
        {"name": "故宫", "ticket": 60, "hours": "8:30-17:00"},
    ]

def test_meal_candidates_clue_and_cap5():
    xhs = [
        {"title": "行程安排", "content": "三天路线"},       # 无线索字 → 排除
        {"title": "烤鸭店探店", "content": "排队两小时"},   # "店" ✓1
        {"title": "吃遍北京", "content": ""},              # "吃" ✓2
        {"title": "小吃街", "content": "豆汁"},            # "吃" ✓3
        {"title": "早点店", "content": ""},               # "店" ✓4
        {"title": "快餐店", "content": ""},               # "餐""店" ✓5（达 cap → 截断）
        {"title": "餐厅指南", "content": ""},              # "餐" ✓6（应被截掉）
        {"title": "美食推荐", "content": "烤鸭"},          # 无"店/餐/吃"字面 → 排除
        {"title": "面馆", "content": ""},                 # "馆"≠"店" → 排除
    ]
    card = distill(bundle_with([], xhs), REQ)
    assert card.meal_candidates == [{"name": "烤鸭店探店"}, {"name": "吃遍北京"},
                                    {"name": "小吃街"}, {"name": "早点店"}, {"name": "快餐店"}]

def test_meal_candidates_merge_food_notes():
    """深度模式 Task 5：餐点候选 = xhs_notes ∪ food（E2 美食路，笔记形状 {title, content=json 串}）。
    xhs 为空时 food 独立入选；与 xhs 笔记同一线索字过滤口径、共用 cap 5（xhs 在前，food 补位）。"""
    food = [{"title": "南门涮肉（天坛总店）",
             "content": '{"name": "南门涮肉（天坛总店）", "perPerson": 110}'}]
    card = distill(bundle_full(food=food), REQ)
    assert card.meal_candidates == [{"name": "南门涮肉（天坛总店）"}]
    # 名称无线索字、content 含线索字 → 入选（过滤口径与 xhs 笔记一致）
    food2 = [{"title": "四季民福", "content": '{"name": "四季民福", "note": "烤鸭餐厅"}'}]
    assert distill(bundle_full(food=food2), REQ).meal_candidates == [{"name": "四季民福"}]
    # 并集顺序：xhs 在前、food 在后；xhs 已满 cap 5 → food 不补位
    xhs = [{"title": f"小吃街{i}", "content": ""} for i in range(3)]
    card = distill(bundle_full(xhs_notes=xhs, food=food), REQ)
    assert [m["name"] for m in card.meal_candidates] == [
        "小吃街0", "小吃街1", "小吃街2", "南门涮肉（天坛总店）"]
    xhs5 = [{"title": f"小吃街{i}", "content": ""} for i in range(5)]
    card = distill(bundle_full(xhs_notes=xhs5, food=food), REQ)
    assert [m["name"] for m in card.meal_candidates] == [f"小吃街{i}" for i in range(5)]
    # 普通模式 food 为空（缺省）→ 与引入前逐字一致
    assert distill(bundle_full(), REQ).meal_candidates == []

def test_takeaways_truncated_to_80():
    xhs = [{"title": "避坑指南", "content": "坑" * 200}]
    card = distill(bundle_with([], xhs), REQ)
    assert len(card.xhs_takeaways) == 1
    assert len(card.xhs_takeaways[0]) == 80

def test_render_skips_empty_sections():
    card = distill(bundle_with([{"name": "酒店A", "price": 500, "score": 4.7}], []), REQ)
    text = render_digest_text(card)
    assert "航班" not in text            # 无航班 → 该节输出空（跳过）
    assert "天气" in text                # weather_summary 兜底文案恒在

def test_local_trip_flight_section_has_no_empty_bullet():
    """本地游 bundle（交通项 {"mode":"本地游","note":...}）经 distill 后无有效航班，
    flight_options 为空，digest 文本不含空航班 bullet，也不渲染【航班】节。"""
    flights = [{"mode": "本地游", "note": "未提供出发地或同城出行，未查询交通"}]
    card = distill(bundle_full(flights=flights,
                               reliability={"flights": "本地游"}), REQ)
    assert card.flight_options == []
    text = render_digest_text(card)
    assert "【航班】" not in text
    assert "\n-" not in text and not text.endswith("-")  # 无空 bullet

# ---- 终审修复波 I-1：可靠度标注链（bundle.reliability → DigestCard → 渲染文本） ----

RELIABILITY_FULL = {"flights": "实查", "hotels": "参考", "poi_facts": "实查(缓存)",
                    "weather": "估算", "xhs_notes": "参考"}

def test_digest_card_reliability_passthrough():
    card = distill(bundle_full(reliability=RELIABILITY_FULL), REQ)
    assert card.reliability == RELIABILITY_FULL

def test_digest_card_reliability_defaults_empty():
    assert distill(bundle_full(), REQ).reliability == {}

def test_render_digest_text_reliability_annotations():
    card = DigestCard(
        weather_summary="D1 晴 -5~3℃",
        flight_options=[{"flightNo": "CA1", "depTime": "07:00", "adultPrice": 900}],
        hotel_cards=[{"name": "酒店A", "price": 500, "score": 4.7}],
        poi_cards=[{"name": "故宫", "ticket": 60, "hours": "8:30-17:00"}],
        meal_candidates=[], xhs_takeaways=["避坑"],
        reliability=RELIABILITY_FULL,
    )
    text = render_digest_text(card)
    assert "【天气】（可靠度：估算" in text and "以下价格为估算" in text
    assert "【航班】（可靠度：实查）" in text
    assert "【酒店】（可靠度：参考" in text and "以下价格为参考" in text
    assert "【景点】（可靠度：实查(缓存)）" in text
    assert "【小红书要点】（可靠度：参考" in text  # xhs_notes 标注同节透传

def test_render_digest_text_without_reliability_keeps_plain_titles():
    text = render_digest_text(distill(bundle_full(), REQ))
    assert "可靠度" not in text  # 无标注数据 → 标题保持原样（向后兼容）

# ---- M2b Task 4：逐日温度结构化透传（形态对齐，供 normalize 回填消费） ----

def test_digest_has_weather_daily():
    weather = [{"condition": "晴", "high": 3, "low": -5},
               {"condition": "多云", "high": 5, "low": -2}]
    card = distill(bundle_full(weather=weather), REQ)
    assert card.weather_daily == [
        {"day": 0, "condition": "晴", "high": 3, "low": -5},
        {"day": 1, "condition": "多云", "high": 5, "low": -2},
    ]
    # 数值沿用采集侧原始整数，禁止字符串化
    assert all(isinstance(d["high"], int) and isinstance(d["low"], int)
               for d in card.weather_daily)


# ---- 修复轮：采集侧缺 high/low 时，prompt 文本绝不得出现 None ----

def test_missing_daily_temps_omit_none():
    """缺 high/low（None 或键整体缺失）→ 逐日温度行与天气摘要均不出现 None。"""
    weather = [{"condition": "晴", "high": 3, "low": -5},       # 完整
               {"condition": "多云", "high": None, "low": None},  # 显式 None
               {"condition": "小雨"}]                              # 键整体缺失
    card = distill(bundle_full(weather=weather), REQ)
    text = render_digest_text(card)
    assert "None" not in text
    assert "None" not in card.weather_summary
    assert "D0 晴 3/-5℃" in text          # 完整日仍照常输出温度数值（D0 起编号）
    assert "D1 多云" in text               # 缺失日保留 condition，不输出温度
    assert "D2 小雨" in text

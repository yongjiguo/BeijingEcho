# agent/tests/test_collect.py
import json
import pathlib
from datetime import date
from types import SimpleNamespace
from trip_agent.models import TripRequest
from trip_agent.tools import Tools
from trip_agent.collect import collect
from trip_agent.enhancements import Enhancements
from trip_agent.kb import KB

class FakeTools:
    def __init__(self, fail_flyai=False):
        self.fail_flyai = fail_flyai; self.calls = []
    # 与 Tools 同字段的假实现：search_hotels/search_flights/search_poi/get_forecast
    def search_hotels(self, *a):
        self.calls.append("hotels")
        return None if self.fail_flyai else [{"name": "酒店A", "price": 500, "score": 4.7}]
    def search_flights(self, *a): return None
    def search_poi(self, city, category):
        self.calls.append("poi")
        return [{"name": "景山公园", "ticketInfo": {"price": 2}}]
    def get_forecast(self, city, days): return [{"condition": "sunny", "high": 3, "low": -5}] * days

def test_cache_hit_skips_tool(tmp_path):
    kb = KB(tmp_path / "kb.sqlite")
    kb.put_fact("北京", "poi", "jingshan-park", {"ticket": 2}, layer="fact",
                verified_at=date.today().isoformat(), ttl_days=30)
    tools = FakeTools()
    req = TripRequest("成都", "北京", "2026-12-20", 2, 2, 0, 0, None, [])
    bundle = collect(req, kb, tools, tmp_path, lambda n, m: None)
    assert "poi" not in tools.calls                      # 知识库命中，未调工具
    assert bundle.poi_facts["jingshan-park"]["ticket"] == 2
    assert bundle.reliability["poi_facts"] == "实查(缓存)"

def test_cache_miss_collects_and_writes_back(tmp_path):
    kb = KB(tmp_path / "kb.sqlite"); tools = FakeTools()
    req = TripRequest("成都", "北京", "2026-12-20", 2, 2, 0, 0, None, [])
    bundle = collect(req, kb, tools, tmp_path, lambda n, m: None)
    assert "poi" in tools.calls
    got = kb.get_facts("北京", "poi", ["景山公园"])       # 回写（key=采集返回名）
    assert got  # 回写成功
    assert (tmp_path / "sources").is_dir()               # 原始数据存档

def test_collect_degrades_and_marks_reference(tmp_path):
    kb = KB(tmp_path / "kb.sqlite")
    tools = FakeTools(fail_flyai=True)                    # Review Focus #2
    req = TripRequest("成都", "北京", "2026-12-20", 2, 2, 0, 0, None, [])
    bundle = collect(req, kb, tools, tmp_path, lambda n, m: None)
    assert bundle.reliability["hotels"] == "参考" or bundle.reliability["hotels"] == "估算"

def test_curated_merged_as_baseline_still_calls_tool(tmp_path):
    """I-1 裁决修订：curated 作**基线**并入 poi_facts（用其中文名作 key），
    但**不短路实时检索**——search_poi 仍被调用，实时结果同样并入。"""
    kb = KB(tmp_path / "kb.sqlite")
    kb.put_fact("北京", "poi", "forbidden-city",
                {"name": {"zh": "故宫博物院", "en": "Palace Museum"},
                 "ticket": {"items": [{"offSeason": 40}]}},
                layer="curated", verified_at=date.today().isoformat(), ttl_days=None)
    kb.put_fact("北京", "poi", "jingshan-park", {"ticket": 2}, layer="fact",
                verified_at="2000-01-01", ttl_days=30)                 # fact 已过期
    tools = FakeTools()
    req = TripRequest("成都", "北京", "2026-12-20", 2, 2, 0, 0, None, [])
    bundle = collect(req, kb, tools, tmp_path, lambda n, m: None)
    assert "poi" in tools.calls                                     # 不短路：实时检索仍被调用
    assert bundle.poi_facts["故宫博物院"]["ticket"]["items"][0]["offSeason"] == 40  # curated 基线并入
    assert bundle.poi_facts["景山公园"]["name"] == "景山公园"          # 实时结果同样并入

def test_live_poi_overrides_curated_baseline(tmp_path):
    """同名条目：实时检索结果覆盖 curated 基线（新鲜度优先）。"""
    kb = KB(tmp_path / "kb.sqlite")
    kb.put_fact("北京", "poi", "jingshan-park",
                {"name": {"zh": "景山公园"}, "ticket": {"items": [{"offSeason": 2}]}},
                layer="curated", verified_at=date.today().isoformat(), ttl_days=None)
    tools = FakeTools()
    req = TripRequest("成都", "北京", "2026-12-20", 2, 2, 0, 0, None, [])
    bundle = collect(req, kb, tools, tmp_path, lambda n, m: None)
    got = bundle.poi_facts["景山公园"]
    assert got.get("ticketInfo") == {"price": 2}                    # 实时结果胜出
    assert "ticket" not in got                                      # curated 的 ticket 被覆盖
    assert bundle.reliability["poi_facts"] == "实查"

def test_collect_walks_nested_tools_clients(tmp_path):
    """I-2 保护网：真实 Tools dataclass（嵌套四客户端，注入假实现）也能走通嵌套分支。"""
    tools = Tools(
        flyai=SimpleNamespace(
            search_hotels=lambda dest, ci, co: [{"name": "nested酒店", "price": 800, "score": 4.8}],
            search_flights=lambda origin, dest, dep: [
                {"flightNo": "CA1234", "depTime": "07:30", "adultPrice": 980}],
            search_poi=lambda city, category: [{"name": "颐和园", "ticketInfo": {"price": 30}}],
        ),
        xhs=SimpleNamespace(
            search_notes=lambda kw, limit=5: [{"title": "北京吃玩攻略", "content": "烤鸭店推荐"}]),
        weather=SimpleNamespace(
            get_forecast=lambda city, days: [{"condition": "Sunny", "high": 5, "low": -3}] * days),
        search=SimpleNamespace(web_search=lambda q: []),
    )
    kb = KB(tmp_path / "kb.sqlite")
    req = TripRequest("成都", "北京", "2026-12-20", 2, 2, 0, 0, None, [])
    bundle = collect(req, kb, tools, tmp_path, lambda n, m: None)
    assert bundle.reliability["hotels"] == "实查"          # hotels 标"实查"（嵌套分支）
    assert bundle.hotels[0]["name"] == "nested酒店"
    assert bundle.reliability["flights"] == "实查"
    assert bundle.flights[0]["flightNo"] == "CA1234"
    assert bundle.reliability["weather"] == "实查"
    assert bundle.reliability["xhs_notes"] == "参考"
    assert bundle.reliability["poi_facts"] == "实查"
    assert bundle.poi_facts["颐和园"]["name"] == "颐和园"


# ---- M2b Task 5：origin 可选化（本地游跳过机票查询） ----

class RecordingTools:
    """记录各维度调用名的假件；search_flights 有返回以便断言"未被调用"。"""

    def __init__(self):
        self.calls = []

    def search_hotels(self, *a):
        self.calls.append("hotels")
        return [{"name": "酒店A", "price": 500, "score": 4.7}]

    def search_flights(self, *a):
        self.calls.append("flights")
        return [{"flightNo": "CA1", "depTime": "07:30", "adultPrice": 980}]

    def search_poi(self, city, category):
        self.calls.append("poi")
        return [{"name": "景山公园", "ticketInfo": {"price": 2}}]

    def get_forecast(self, city, days):
        return [{"condition": "sunny", "high": 3, "low": -5}] * days


def test_collect_skips_flights_when_origin_none(tmp_path):
    """origin 为 None（本地游）→ 不调 search_flights，交通项标注本地游。"""
    kb = KB(tmp_path / "kb.sqlite")
    tools = RecordingTools()
    req = TripRequest(None, "成都", "2026-12-20", 2, 2, 0, 0, None, [])
    bundle = collect(req, kb, tools, tmp_path, lambda n, m: None)
    assert "flights" not in tools.calls                        # search_flights 未被调用（实测）
    assert bundle.flights == [{"mode": "本地游",
                               "note": "未提供出发地或同城出行，未查询交通"}]


def test_collect_skips_flights_when_same_city(tmp_path):
    """origin == destination（同城）→ 同样不调 search_flights，标注本地游。"""
    kb = KB(tmp_path / "kb.sqlite")
    tools = RecordingTools()
    req = TripRequest("成都", "成都", "2026-12-20", 2, 2, 0, 0, None, [])
    bundle = collect(req, kb, tools, tmp_path, lambda n, m: None)
    assert "flights" not in tools.calls                        # search_flights 未被调用（实测）
    assert bundle.flights and bundle.flights[0]["mode"] == "本地游"


def test_collect_queries_flights_when_cross_city(tmp_path):
    """回归护栏：跨城（origin != destination）仍正常调用 search_flights。"""
    kb = KB(tmp_path / "kb.sqlite")
    tools = RecordingTools()
    req = TripRequest("成都", "北京", "2026-12-20", 2, 2, 0, 0, None, [])
    bundle = collect(req, kb, tools, tmp_path, lambda n, m: None)
    assert "flights" in tools.calls                            # search_flights 被调用
    assert bundle.flights and bundle.flights[0]["flightNo"] == "CA1"


# ---- 深度模式 Task 5：E2 美食采集路（flyai 美食类目优先、小红书人均笔记兜底、B3 人群标签） ----

REQ = TripRequest(None, "北京", "2026-12-19", 3, 2, 0, 0, None, [])  # 本地游，无儿童/老人

class FoodTools:  # 顶层直挂假件
    def __init__(self):
        self.categories = []; self.keywords = []

    def search_hotels(self, *a): return [{"name": "酒店A", "price": 500}]
    def search_flights(self, *a): return None
    def search_poi(self, city, category):
        self.categories.append(category)
        return [{"name": "四季民福烤鸭店", "perPerson": 120}] if category == "美食" else None
    def search_notes(self, keyword, limit=5):
        self.keywords.append(keyword); return None
    def get_forecast(self, city, days): return [{"condition": "sunny", "high": 3, "low": -5}]


class _FoodFallbackTools(FoodTools):
    """search_poi 恒 None（含美食类目）→ 美食路走小红书兜底；notes 为 search_notes 的返回值。"""

    def __init__(self, notes):
        super().__init__()
        self.notes = notes
        self.limits = []

    def search_poi(self, city, category):
        self.categories.append(category)
        return None

    def search_notes(self, keyword, limit=5):
        self.keywords.append(keyword)
        self.limits.append(limit)
        return self.notes


def _timing_stages(events):
    return {json.loads(m)["stage"] for n, m in events if n == "timing"}


def test_collect_food_when_enabled(tmp_path):
    """food=True：flyai 美食类目命中 → 整形为笔记形状 {title, content=json 串}，标"实查"，
    落 sources/food.json；flyai 命中则不走小红书兜底；food 键置于 xhs_notes 之后。"""
    from trip_agent.collect import FOOD_CATEGORY
    t = FoodTools()
    events = []
    b = collect(REQ, KB(tmp_path / "kb.sqlite"), t, tmp_path,
                lambda n, m: events.append((n, m)), enhancements=Enhancements(food=True))
    assert b.food == [{"title": "四季民福烤鸭店", "content": b.food[0]["content"]}]
    assert "四季民福" in b.food[0]["content"] and "perPerson" in b.food[0]["content"]
    assert json.loads(b.food[0]["content"]) == {"name": "四季民福烤鸭店", "perPerson": 120}  # content 为 json 串
    assert b.reliability["food"] == "实查"
    assert list(b.reliability) == ["flights", "hotels", "poi_facts", "weather", "xhs_notes", "food"]
    assert json.loads((tmp_path / "sources" / "food.json").read_text(encoding="utf-8")) == b.food
    assert t.categories == ["人文古迹", FOOD_CATEGORY]              # POI 一路 + 美食一路（美食类目）
    assert t.keywords == ["北京 旅游 攻略"]                          # flyai 命中 → 不调小红书美食兜底
    assert "collect.food" in _timing_stages(events)                # 池任务内计时，stage=collect.food


def test_collect_food_disabled_unchanged(tmp_path):
    """普通模式（food 缺省 False）零变化：不调美食类目、不查美食关键词、不写 food.json、
    reliability 键集合与顺序不变、不发 collect.food 打点。"""
    t = FoodTools()
    events = []
    b = collect(REQ, KB(tmp_path / "kb.sqlite"), t, tmp_path,
                lambda n, m: events.append((n, m)))
    assert b.food == [] and "food" not in b.reliability and "美食" not in t.categories
    assert t.keywords == ["北京 旅游 攻略"]                          # 仅攻略一路
    assert list(b.reliability) == ["flights", "hotels", "poi_facts", "weather", "xhs_notes"]
    assert not (tmp_path / "sources" / "food.json").exists()
    assert "collect.food" not in _timing_stages(events)


def test_collect_food_falls_back_to_xhs_then_estimate(tmp_path):
    """flyai 美食类目无结果 → 小红书「目的地 美食 人均」兜底（只取 XHS_FOOD_LIMIT 条）：
    search_notes 有结果 → "参考"（笔记原样透传）；返回 None / 无小红书客户端 → "估算"。"""
    from trip_agent.collect import XHS_FOOD_LIMIT
    notes = [{"title": "北京烤鸭人均攻略", "content": "四季民福 人均 150"}]
    t = _FoodFallbackTools(notes)
    b = collect(REQ, KB(tmp_path / "kb.sqlite"), t, tmp_path, lambda n, m: None,
                enhancements=Enhancements(food=True))
    assert b.reliability["food"] == "参考" and b.food == notes
    assert t.keywords.count("北京 美食 人均") == 1                    # 美食路兜底关键词（无人群标签）
    assert t.limits[t.keywords.index("北京 美食 人均")] == XHS_FOOD_LIMIT
    assert t.limits[t.keywords.index("北京 旅游 攻略")] == 5           # 攻略一路仍取 5 条（不变）

    t2 = _FoodFallbackTools(None)
    b2 = collect(REQ, KB(tmp_path / "kb.sqlite"), t2, tmp_path, lambda n, m: None,
                 enhancements=Enhancements(food=True))
    assert b2.reliability["food"] == "估算" and b2.food == []

    class _NoXhsTools(_FoodFallbackTools):                           # 连 search_notes 都没有 → xhs_fn 为 None
        search_notes = None
    t3 = _NoXhsTools(None)
    b3 = collect(REQ, KB(tmp_path / "kb.sqlite"), t3, tmp_path, lambda n, m: None,
                 enhancements=Enhancements(food=True))
    assert b3.reliability["food"] == "估算" and b3.reliability["xhs_notes"] == "估算"


def test_collect_food_xhs_keyword_has_crowd_tag(tmp_path):
    """B3 人群标签：有儿童 → 关键词含"亲子"；有老人 → 含"老人"；两者都有 → 儿童优先；
    都无 → 两者都不含（关键词尾部为「美食 人均」）。"""
    def food_keyword(children, elders):
        req = TripRequest(None, "北京", "2026-12-19", 3, 2, children, elders, None, [])
        t = _FoodFallbackTools(None)
        collect(req, KB(tmp_path / "kb.sqlite"), t, tmp_path, lambda n, m: None,
                enhancements=Enhancements(food=True))
        hits = [k for k in t.keywords if "美食" in k]
        assert len(hits) == 1
        return hits[0]
    assert food_keyword(1, 0) == "北京 美食 人均 亲子"
    assert food_keyword(0, 1) == "北京 美食 人均 老人"
    assert food_keyword(2, 2) == "北京 美食 人均 亲子"
    assert food_keyword(0, 0) == "北京 美食 人均"


def test_collect_food_tool_raises_degrades(tmp_path):
    """search_poi(美食) 抛异常（如 CLI exit≠0）→ 该路视为无结果走兜底；小红书也 None →
    food == [] 且 reliability["food"] == "估算"；collect 不抛，其余各路照常。"""
    class _RaisesTools(_FoodFallbackTools):
        def search_poi(self, city, category):
            self.categories.append(category)
            if category == "美食":
                raise RuntimeError("flyai CLI exit=1")
            return None
    t = _RaisesTools(None)
    b = collect(REQ, KB(tmp_path / "kb.sqlite"), t, tmp_path, lambda n, m: None,
                enhancements=Enhancements(food=True))
    assert "美食" in t.categories                                   # 美食类目确被调用并抛出
    assert b.food == [] and b.reliability["food"] == "估算"
    assert b.reliability["hotels"] == "实查" and b.reliability["weather"] == "实查"
    assert json.loads((tmp_path / "sources" / "food.json").read_text(encoding="utf-8")) == []


# ---- 深度模式 Task 6：E3 小红书高赞详情（xhs_detail=True 时对 top 2 笔记抓全文，失败降级） ----

class DetailTools(FoodTools):  # 顶层直挂假件：search_notes 回 3 条，fetch_detail 记录引用并回全文
    def __init__(self):
        super().__init__()
        self.fetched = []

    def search_notes(self, keyword, limit=5):
        self.keywords.append(keyword)
        return [{"id": "n1", "xsec_token": "t1", "title": "a"},
                {"id": "n2", "title": "b"},
                {"id": "n3", "title": "c"}]

    def fetch_detail(self, feed_id, xsec_token=None):
        self.fetched.append((feed_id, xsec_token))
        return {"id": feed_id, "desc": "全文" + feed_id}


def test_collect_xhs_details_when_enabled(tmp_path):
    """xhs_detail=True：只对搜索到的 top 2 笔记抓全文（n3 不抓），引用 (feed_id, xsec_token)
    透传、无 token 传 None；reliability["xhs_detail"] == "参考"，键置于 xhs_notes 之后；
    落 sources/xhs_details.json；池内计时 stage=collect.xhs_detail。"""
    t = DetailTools()
    events = []
    b = collect(REQ, KB(tmp_path / "kb.sqlite"), t, tmp_path,
                lambda n, m: events.append((n, m)), enhancements=Enhancements(xhs_detail=True))
    assert [d["id"] for d in b.xhs_details] == ["n1", "n2"]      # 只取 top 2
    assert t.fetched == [("n1", "t1"), ("n2", None)]              # 引用透传
    assert b.reliability["xhs_detail"] == "参考"
    assert list(b.reliability) == ["flights", "hotels", "poi_facts", "weather", "xhs_notes", "xhs_detail"]
    assert json.loads((tmp_path / "sources" / "xhs_details.json").read_text(encoding="utf-8")) == b.xhs_details
    assert "collect.xhs_detail" in _timing_stages(events)
    assert t.keywords == ["北京 旅游 攻略"]                          # 攻略一路只查一次，详情复用其结果


def test_collect_xhs_details_disabled_unchanged(tmp_path):
    """普通模式（xhs_detail 缺省 False）零变化：fetch_detail 未被调用、xhs_details == []、
    reliability 无 "xhs_detail" 键且五键顺序不变、不写 xhs_details.json、无 collect.xhs_detail 打点。"""
    t = DetailTools()
    events = []
    b = collect(REQ, KB(tmp_path / "kb.sqlite"), t, tmp_path,
                lambda n, m: events.append((n, m)))
    assert b.xhs_details == [] and "xhs_detail" not in b.reliability and t.fetched == []
    assert list(b.reliability) == ["flights", "hotels", "poi_facts", "weather", "xhs_notes"]
    assert not (tmp_path / "sources" / "xhs_details.json").exists()
    assert "collect.xhs_detail" not in _timing_stages(events)


def test_collect_xhs_details_fetch_raises_skips(tmp_path):
    """fetch_detail 对 n1 抛 RuntimeError、n2 正常 → 只收 n2 且不抛；有详情仍标"参考"。"""
    class _RaisesDetail(DetailTools):
        def fetch_detail(self, feed_id, xsec_token=None):
            if feed_id == "n1":
                raise RuntimeError("mcporter exit=1")
            return super().fetch_detail(feed_id, xsec_token)
    t = _RaisesDetail()
    b = collect(REQ, KB(tmp_path / "kb.sqlite"), t, tmp_path, lambda n, m: None,
                enhancements=Enhancements(xhs_detail=True))
    assert b.xhs_details == [{"id": "n2", "desc": "全文n2"}]
    assert b.reliability["xhs_detail"] == "参考" and b.reliability["xhs_notes"] == "参考"
    assert b.reliability["hotels"] == "实查" and b.reliability["weather"] == "实查"


def test_collect_xhs_details_estimate_when_nothing(tmp_path):
    """全部抓取失败 / 搜索无结果 / 没有 fetch_detail → xhs_details == []、
    reliability["xhs_detail"] == "估算"（与 xhs_notes 口径一致），xhs_details.json 落 []。"""
    class _AllRaise(DetailTools):
        def fetch_detail(self, feed_id, xsec_token=None):
            raise RuntimeError("mcporter timeout")
    b = collect(REQ, KB(tmp_path / "kb.sqlite"), _AllRaise(), tmp_path, lambda n, m: None,
                enhancements=Enhancements(xhs_detail=True))
    assert b.xhs_details == [] and b.reliability["xhs_detail"] == "估算"

    class _NoNotes(DetailTools):
        def search_notes(self, keyword, limit=5): return None       # 搜索失败 → 无笔记可抓
    t = _NoNotes()
    b2 = collect(REQ, KB(tmp_path / "kb.sqlite"), t, tmp_path, lambda n, m: None,
                 enhancements=Enhancements(xhs_detail=True))
    assert b2.xhs_notes == [] and t.fetched == []                    # 搜索无结果 → 不调 fetch_detail
    assert b2.reliability["xhs_detail"] == "估算" and b2.reliability["xhs_notes"] == "估算"
    assert json.loads((tmp_path / "sources" / "xhs_details.json").read_text(encoding="utf-8")) == []

    class _NoFetchDetail(DetailTools):
        fetch_detail = None                                          # 连 fetch_detail 都没有 → fn 为 None
    t3 = _NoFetchDetail()
    b3 = collect(REQ, KB(tmp_path / "kb.sqlite"), t3, tmp_path, lambda n, m: None,
                 enhancements=Enhancements(xhs_detail=True))
    assert b3.xhs_notes and b3.xhs_details == [] and b3.reliability["xhs_detail"] == "估算"


def test_collect_xhs_details_cross_city_and_after_food(tmp_path):
    """跨城（非本地游）+ food/xhs_detail 同开：机票路照常，reliability 键顺序
    xhs_notes → food → xhs_detail，sources/food.json 与 xhs_details.json 均落盘。"""
    t = DetailTools()
    req = TripRequest("成都", "北京", "2026-12-19", 3, 2, 0, 0, None, [])
    b = collect(req, KB(tmp_path / "kb.sqlite"), t, tmp_path, lambda n, m: None,
                enhancements=Enhancements(food=True, xhs_detail=True))
    assert b.reliability["flights"] == "估算" and b.reliability["food"] == "实查"
    assert list(b.reliability) == ["flights", "hotels", "poi_facts", "weather", "xhs_notes", "food", "xhs_detail"]
    assert [d["id"] for d in b.xhs_details] == ["n1", "n2"]
    assert (tmp_path / "sources" / "food.json").exists()
    assert (tmp_path / "sources" / "xhs_details.json").exists()

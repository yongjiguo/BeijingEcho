# agent/tests/test_collect.py
import json
import pathlib
from datetime import date
from types import SimpleNamespace
from trip_agent.models import TripRequest
from trip_agent.tools import Tools
from trip_agent.collect import collect, collect_entities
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


# ---- 深度模式 T3：E2 美食采集修复（小红书主源 + web_search 兜底、B3 人群标签；flyai 死分支已删） ----

REQ = TripRequest(None, "北京", "2026-12-19", 3, 2, 0, 0, None, [])  # 本地游，无儿童/老人

class FoodTools:  # 顶层直挂假件
    def __init__(self):
        self.categories = []; self.keywords = []

    def search_hotels(self, *a): return [{"name": "酒店A", "price": 500}]
    def search_flights(self, *a): return None
    def search_poi(self, city, category):
        self.categories.append(category)
        return [{"name": "景山公园", "ticketInfo": {"price": 2}}]
    def search_notes(self, keyword, limit=5):
        self.keywords.append(keyword); return None
    def get_forecast(self, city, days): return [{"condition": "sunny", "high": 3, "low": -5}]


class _FoodFallbackTools(FoodTools):
    """search_poi 恒 None；search_notes 记录 keyword/limit 并返回 notes；
    web_search 记录查询词并返回 web（web_raises=True 时抛异常）——供美食 web 兜底断言。"""

    def __init__(self, notes, web=None, web_raises=False):
        super().__init__()
        self.notes = notes
        self.limits = []
        self.web = web
        self.web_raises = web_raises
        self.web_queries = []

    def search_poi(self, city, category):
        self.categories.append(category)
        return None

    def search_notes(self, keyword, limit=5):
        self.keywords.append(keyword)
        self.limits.append(limit)
        return self.notes

    def web_search(self, q):
        self.web_queries.append(q)
        if self.web_raises:
            raise RuntimeError("search timeout")
        return self.web


def _timing_stages(events):
    return {json.loads(m)["stage"] for n, m in events if n == "timing"}


def test_collect_lane_substep_events(tmp_path):
    """2026-12-28 深度进度细化：深度模式每条采集路发子步骤事件（node=stage，
    「进行中」→「完成（x.xs）」含耗时），含美食/笔记详情/人群适配三路；本地游无
    机票路。标准模式（2026-12-28 用户口径）不发任何子步骤事件——细节项只在
    深度模式显示，保持干净 5 步视图（timing 打点两种模式照常）。"""
    from trip_agent.enhancements import Enhancements
    events: list = []
    req_kids = TripRequest(None, "北京", "2026-12-19", 3, 2, 1, 0, None, [])
    collect(req_kids, KB(tmp_path / "kb1.sqlite"), DetailTools(), tmp_path,
            lambda n, m: events.append((n, m)),
            enhancements=Enhancements(True, True, True, True, True, True))
    nodes = [n for n, _ in events]
    for lane in ("collect.hotels", "collect.weather", "collect.xhs",
                 "collect.food", "collect.xhs_detail", "collect.crowd"):
        msgs = [m for n, m in events if n == lane]
        assert msgs and msgs[0] == "进行中", lane
        assert any(m.startswith("完成（") for m in msgs[1:]), lane
    assert not any(n == "collect.flights" for n in nodes)          # 本地游无机票路
    events2: list = []
    collect(REQ, KB(tmp_path / "kb2.sqlite"), FoodTools(), tmp_path,
            lambda n, m: events2.append((n, m)))
    assert not any(n.startswith("collect.") for n, _ in events2)   # 标准模式零细节项


def test_collect_food_xhs_primary(tmp_path):
    """food=True：小红书为主源——search_notes 有结果 → food 即笔记原样透传、标"参考"；
    flyai search_poi 不再有美食路（categories 仅 POI 一路，flyai 死分支已删）；food 键
    置于 xhs_notes 之后；落 sources/food.json；池任务内计时 stage=collect.food。"""
    from trip_agent.collect import XHS_FOOD_LIMIT
    notes = [{"title": "北京烤鸭人均攻略", "content": "四季民福 人均 150"}]
    t = _FoodFallbackTools(notes)
    events = []
    b = collect(REQ, KB(tmp_path / "kb.sqlite"), t, tmp_path,
                lambda n, m: events.append((n, m)), enhancements=Enhancements(food=True))
    assert b.food == notes and b.reliability["food"] == "参考"
    assert t.categories == ["人文古迹"]                              # 美食路不调 search_poi（仅 POI 一路）
    assert t.keywords.count("北京 美食 人均") == 1                    # 主源关键词（无人群标签）
    assert t.limits[t.keywords.index("北京 美食 人均")] == XHS_FOOD_LIMIT  # 只取 3 条
    assert t.limits[t.keywords.index("北京 旅游 攻略")] == 5           # 攻略一路仍取 5 条（不变）
    assert t.web_queries == []                                       # 主源命中 → 不走 web 兜底
    assert list(b.reliability) == ["flights", "hotels", "poi_facts", "weather", "xhs_notes", "food"]
    assert json.loads((tmp_path / "sources" / "food.json").read_text(encoding="utf-8")) == b.food
    assert "collect.food" in _timing_stages(events)                  # 池任务内计时，stage=collect.food


def test_collect_food_disabled_unchanged(tmp_path):
    """普通模式（food 缺省 False）零变化：不查美食关键词、不写 food.json、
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


def test_collect_food_web_fallback(tmp_path):
    """主源空（search_notes None / 空列表）→ web_search「dest 美食 推荐」兜底：
    结果经 _food_from_web 整形为笔记形状 [{"title", "content": snippet}]，标"参考"。"""
    t = _FoodFallbackTools(None, web=[{"title": "北京必吃榜", "snippet": "烤鸭 涮肉"}])
    b = collect(REQ, KB(tmp_path / "kb.sqlite"), t, tmp_path, lambda n, m: None,
                enhancements=Enhancements(food=True))
    assert b.food == [{"title": "北京必吃榜", "content": "烤鸭 涮肉"}]
    assert b.reliability["food"] == "参考"
    assert t.web_queries == ["北京 美食 推荐"]

    t2 = _FoodFallbackTools([], web=[{"title": "t", "snippet": "s"}])   # 主源空列表同样触发兜底
    b2 = collect(REQ, KB(tmp_path / "kb.sqlite"), t2, tmp_path, lambda n, m: None,
                 enhancements=Enhancements(food=True))
    assert b2.reliability["food"] == "参考"


def test_collect_food_all_empty_estimates(tmp_path):
    """主源空 + web 空 / 无 web_search 工具 → ([], "估算")，food.json 落 []。"""
    t = _FoodFallbackTools(None, web=[])
    b = collect(REQ, KB(tmp_path / "kb.sqlite"), t, tmp_path, lambda n, m: None,
                enhancements=Enhancements(food=True))
    assert b.food == [] and b.reliability["food"] == "估算"
    assert t.web_queries == ["北京 美食 推荐"]                       # web 被调过但无结果
    assert json.loads((tmp_path / "sources" / "food.json").read_text(encoding="utf-8")) == []

    t2 = _FoodFallbackTools(None)                                    # 连 web_search 都没有
    b2 = collect(REQ, KB(tmp_path / "kb.sqlite"), t2, tmp_path, lambda n, m: None,
                 enhancements=Enhancements(food=True))
    assert b2.food == [] and b2.reliability["food"] == "估算"


def test_collect_food_xhs_raises_degrades(tmp_path):
    """search_notes 抛 RuntimeError、web_search 也抛 → food == [] 且
    reliability["food"] == "估算"；collect 不抛，其余各路照常。"""
    class _RaisesNotes(_FoodFallbackTools):
        def search_notes(self, keyword, limit=5):
            self.keywords.append(keyword)
            self.limits.append(limit)
            raise RuntimeError("xhs CLI exit=1")
    t = _RaisesNotes(None, web_raises=True)
    b = collect(REQ, KB(tmp_path / "kb.sqlite"), t, tmp_path, lambda n, m: None,
                enhancements=Enhancements(food=True))
    assert b.food == [] and b.reliability["food"] == "估算"
    assert b.reliability["hotels"] == "实查" and b.reliability["weather"] == "实查"
    assert json.loads((tmp_path / "sources" / "food.json").read_text(encoding="utf-8")) == []


def test_food_from_web_shape():
    """_food_from_web：snippet 有 → content 取 snippet；snippet 缺失落整条 json 串。"""
    from trip_agent.collect import _food_from_web
    assert _food_from_web([{"title": "t", "snippet": "s"}]) == [{"title": "t", "content": "s"}]
    assert _food_from_web([{"title": "t2"}]) == [
        {"title": "t2", "content": json.dumps({"title": "t2"}, ensure_ascii=False)}]


def test_collect_food_without_xhs_uses_web(tmp_path):
    """连 search_notes 都没有（xhs_fn None）→ 主源直接空 → web 兜底照常生效（参考）；
    web 也无结果 → 估算。"""
    class _NoXhsTools(_FoodFallbackTools):                           # search_notes 缺失 → xhs_fn 为 None
        search_notes = None
    t = _NoXhsTools(None, web=[{"title": "w", "snippet": "ws"}])
    b = collect(REQ, KB(tmp_path / "kb.sqlite"), t, tmp_path, lambda n, m: None,
                enhancements=Enhancements(food=True))
    assert b.food == [{"title": "w", "content": "ws"}] and b.reliability["food"] == "参考"
    assert b.reliability["xhs_notes"] == "估算"

    t2 = _NoXhsTools(None)
    b2 = collect(REQ, KB(tmp_path / "kb.sqlite"), t2, tmp_path, lambda n, m: None,
                 enhancements=Enhancements(food=True))
    assert b2.food == [] and b2.reliability["food"] == "估算"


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
    assert b.reliability["flights"] == "估算" and b.reliability["food"] == "参考"  # 小红书主源命中
    assert list(b.reliability) == ["flights", "hotels", "poi_facts", "weather", "xhs_notes", "food", "xhs_detail"]
    assert [d["id"] for d in b.xhs_details] == ["n1", "n2"]
    assert (tmp_path / "sources" / "food.json").exists()
    assert (tmp_path / "sources" / "xhs_details.json").exists()


# ---- 深度模式 Task 12：实体增量采集器 collect_entities（景点事实优先、搜索兜底、失败降级） ----

class EnrichTools:  # 顶层直挂假件：记录调用；poi / web 为固定返回值
    def __init__(self, poi=None, web=None):
        self.calls = []
        self.poi, self.web = poi, web

    def search_poi(self, city, category):
        self.calls.append(("poi", city, category))
        return self.poi

    def web_search(self, q):
        self.calls.append(("web", q))
        return self.web


WEB = [{"title": "恭王府攻略", "snippet": "门票 40 元，8:30-17:00"}]
EMPTY = {"context": "", "reliability": {}}


def test_collect_entities_poi_fact_hit():
    """poi：search_poi(dest, 人文古迹) 结果按规范化名命中（括号后缀不参与比对，非取第一个）→
    行文本 `- 【景点】原名：{fact json}`、等级「实查」；命中则不走 web_search。"""
    from trip_agent.collect import POI_CATEGORY
    fact = {"name": "恭王府", "ticket": 40, "hours": "8:30-17:00"}
    t = EnrichTools(poi=[{"name": "景山公园", "ticket": 2}, fact])
    out = collect_entities("北京", [{"kind": "poi", "name": "恭王府（后花园）"}], t)
    assert "恭王府" in out["context"] and out["reliability"] == {"恭王府（后花园）": "实查"}
    assert out["context"] == '- 【景点】恭王府（后花园）：{"name": "恭王府", "ticket": 40, "hours": "8:30-17:00"}'
    assert t.calls == [("poi", "北京", POI_CATEGORY)]                 # 类目固定人文古迹；未走搜索兜底


def test_collect_entities_falls_back_to_web_then_empty():
    """poi 未命中 → web_search「dest name 门票 开放时间」有结果 → 前 3 条 json、等级「参考」；
    web 也 None / [] / 无工具 → 该实体跳过：{"context": "", "reliability": {}}。"""
    from trip_agent.collect import POI_CATEGORY
    t = EnrichTools(poi=[{"name": "景山公园"}], web=WEB)
    out = collect_entities("北京", [{"kind": "poi", "name": "恭王府"}], t)
    assert out == {"context": '- 【景点】恭王府：' + json.dumps(WEB, ensure_ascii=False),
                   "reliability": {"恭王府": "参考"}}
    assert t.calls == [("poi", "北京", POI_CATEGORY), ("web", "北京 恭王府 门票 开放时间")]

    t2 = EnrichTools(poi=None, web=None)                                # poi 工具无结果 + web 无结果
    assert collect_entities("北京", [{"kind": "poi", "name": "恭王府"}], t2) == EMPTY
    assert collect_entities("北京", [{"kind": "poi", "name": "恭王府"}], object()) == EMPTY  # 啥工具都没有
    assert collect_entities("北京", [], EnrichTools()) == EMPTY          # 无新增实体


def test_collect_entities_hotel_web_reference():
    """hotel：web_search「dest name 价格」有结果 → 只取前 3 条 json、等级「参考」；
    web 空 → 跳过；全程不调 search_poi。"""
    web = [{"title": f"北京饭店报价 {i}", "snippet": "…"} for i in range(5)]
    t = EnrichTools(web=web)
    out = collect_entities("北京", [{"kind": "hotel", "name": "北京饭店"}], t)
    assert out == {"context": '- 【酒店】北京饭店：' + json.dumps(web[:3], ensure_ascii=False),
                   "reliability": {"北京饭店": "参考"}}
    assert t.calls == [("web", "北京 北京饭店 价格")]

    t2 = EnrichTools(web=[])
    assert collect_entities("北京", [{"kind": "hotel", "name": "北京饭店"}], t2) == EMPTY
    assert t2.calls == [("web", "北京 北京饭店 价格")]                      # 空结果也算调用过


def test_collect_entities_tool_raises_returns_empty():
    """search_poi 与 web_search 都抛 RuntimeError → {"context": "", "reliability": {}}，不抛；
    非法实体（非 dict）同样被外层兜底吞掉。"""
    class _Raises(EnrichTools):
        def search_poi(self, city, category):
            self.calls.append(("poi", city, category))
            raise RuntimeError("flyai CLI exit=1")

        def web_search(self, q):
            self.calls.append(("web", q))
            raise RuntimeError("search timeout")

    t = _Raises()
    out = collect_entities("北京", [{"kind": "poi", "name": "恭王府"}, {"kind": "hotel", "name": "北京饭店"}], t)
    assert out == EMPTY
    assert [c[0] for c in t.calls] == ["poi", "web", "web"]             # 两路都确被调用并抛出
    assert collect_entities("北京", ["not-a-dict"], EnrichTools()) == EMPTY


def test_collect_entities_order_and_single_poi_fetch():
    """多实体按输入顺序逐行拼接；多个 poi 共用一次 search_poi（同 dest/类目，不重复外呼）；
    未知 kind 跳过；reliability 以原名为 key。"""
    t = EnrichTools(poi=[{"name": "恭王府", "ticket": 40}, {"name": "景山公园", "ticket": 2}], web=WEB)
    ents = [{"kind": "hotel", "name": "北京饭店"}, {"kind": "poi", "name": "景山公园"},
            {"kind": "restaurant", "name": "全聚德"}, {"kind": "poi", "name": "恭王府（后花园）"}]
    out = collect_entities("北京", ents, t)
    assert out["context"].splitlines() == [
        "- 【酒店】北京饭店：" + json.dumps(WEB, ensure_ascii=False),
        '- 【景点】景山公园：{"name": "景山公园", "ticket": 2}',
        '- 【景点】恭王府（后花园）：{"name": "恭王府", "ticket": 40}',
    ]
    assert out["reliability"] == {"北京饭店": "参考", "景山公园": "实查", "恭王府（后花园）": "实查"}
    assert [c[0] for c in t.calls] == ["web", "poi"]                   # hotel 先走 web；两 poi 只触发一次 search_poi
    assert "全聚德" not in out["context"]


def test_collect_entities_walks_nested_tools_clients():
    """真实 Tools 形状（嵌套 flyai / search 客户端）也能解析：poi 走 tools.flyai.search_poi，
    兜底 / hotel 走 tools.search.web_search。"""
    tools = Tools(
        flyai=SimpleNamespace(search_poi=lambda city, category: [
            {"name": "颐和园", "ticketInfo": {"price": 30}}, {"name": "景山公园"}]),
        search=SimpleNamespace(web_search=lambda q: WEB),
    )
    ents = [{"kind": "poi", "name": "颐和园（昆明湖）"}, {"kind": "poi", "name": "北海公园"},
            {"kind": "hotel", "name": "北京饭店"}]
    out = collect_entities("北京", ents, tools)
    assert out["reliability"] == {"颐和园（昆明湖）": "实查", "北海公园": "参考", "北京饭店": "参考"}
    assert out["context"].count("\n") == 2 and "- 【酒店】北京饭店" in out["context"]


# ---- Task 2（飞猪真实形状适配）：酒店掩码价（price 含 x）→ hotels 标「实查(区间)」 ----

class MaskedPriceTools(FakeTools):
    """search_hotels 返回掩码价（price 字符串含 x，如「¥1xx」）的假件。"""

    def search_hotels(self, *a):
        self.calls.append("hotels")
        return [{"name": "酒店A", "price": "¥1xx", "score": "4.7"}]


def test_hotels_masked_price_marks_range(tmp_path):
    """search_hotels 实查成功但价格是掩码串（含 x）→ reliability["hotels"] 覆写「实查(区间)」。"""
    kb = KB(tmp_path / "kb.sqlite")
    req = TripRequest("成都", "北京", "2026-12-20", 2, 2, 0, 0, None, [])
    bundle = collect(req, kb, MaskedPriceTools(), tmp_path, lambda n, m: None)
    assert bundle.reliability["hotels"] == "实查(区间)"


def test_hotels_exact_price_keeps_exact(tmp_path):
    """search_hotels 返回精确价（「¥318」，无 x）→ reliability["hotels"] 维持「实查」不变。"""
    class ExactPriceTools(FakeTools):
        def search_hotels(self, *a):
            self.calls.append("hotels")
            return [{"name": "酒店A", "price": "¥318", "score": "4.7"}]
    kb = KB(tmp_path / "kb.sqlite")
    req = TripRequest("成都", "北京", "2026-12-20", 2, 2, 0, 0, None, [])
    bundle = collect(req, kb, ExactPriceTools(), tmp_path, lambda n, m: None)
    assert bundle.reliability["hotels"] == "实查"


# ---- 批C Task 8：B3 人群适配采集（crowd=True 且有儿童/老人 → 小红书人群路 + 详情） ----

def test_collect_crowd_when_children(tmp_path):
    """crowd=True 且 children=1：查「北京 带娃 婴儿车 母婴室」（limit=2）→ 抓详情；
    crowd_notes==详情、reliability["crowd"]=="参考" 且置于末位、crowd.json 落盘、
    stage=collect.crowd 打点。"""
    t = DetailTools()
    events = []
    req = TripRequest(None, "北京", "2026-12-19", 3, 2, 1, 0, None, [])
    b = collect(req, KB(tmp_path / "kb.sqlite"), t, tmp_path,
                lambda n, m: events.append((n, m)),
                enhancements=Enhancements(crowd=True))
    assert [k for k in t.keywords if "带娃" in k] == ["北京 带娃 婴儿车 母婴室"]
    assert [d["id"] for d in b.crowd_notes] == ["n1", "n2"]
    assert t.fetched == [("n1", "t1"), ("n2", None)]
    assert b.reliability["crowd"] == "参考"
    assert list(b.reliability)[-1] == "crowd"
    assert json.loads((tmp_path / "sources" / "crowd.json").read_text(encoding="utf-8")) == b.crowd_notes
    assert "collect.crowd" in _timing_stages(events)


def test_collect_crowd_elders_keyword(tmp_path):
    """crowd=True 且仅 elders=1：查「北京 带老人 无障碍 轮椅」，有详情 → 参考。"""
    t = DetailTools()
    req = TripRequest(None, "北京", "2026-12-19", 3, 2, 0, 1, None, [])
    b = collect(req, KB(tmp_path / "kb.sqlite"), t, tmp_path, lambda n, m: None,
                enhancements=Enhancements(crowd=True))
    assert [k for k in t.keywords if "带老人" in k] == ["北京 带老人 无障碍 轮椅"]
    assert b.crowd_notes and b.reliability["crowd"] == "参考"


def test_collect_crowd_not_triggered(tmp_path):
    """gate：crowd=True 但无儿童老人 → 不查人群词、无 crowd 键、不落 crowd.json；
    crowd=False 但有儿童 → 同样零行为。"""
    req = TripRequest(None, "北京", "2026-12-19", 3, 2, 0, 0, None, [])
    t1 = DetailTools()
    b1 = collect(req, KB(tmp_path / "kb1.sqlite"), t1, tmp_path, lambda n, m: None,
                 enhancements=Enhancements(crowd=True))
    assert not any("带娃" in k or "带老人" in k for k in t1.keywords)
    assert "crowd" not in b1.reliability and b1.crowd_notes == []
    assert not (tmp_path / "sources" / "crowd.json").exists()
    req2 = TripRequest(None, "北京", "2026-12-19", 3, 2, 1, 0, None, [])
    t2 = DetailTools()
    b2 = collect(req2, KB(tmp_path / "kb2.sqlite"), t2, tmp_path, lambda n, m: None)
    assert not any("带娃" in k for k in t2.keywords)
    assert "crowd" not in b2.reliability


def test_collect_crowd_xhs_none_estimates(tmp_path):
    """xhs 不可用（search_notes 回 None）→ crowd_notes==[]、fetch_detail 不被调、
    reliability["crowd"]=="估算"、crowd.json 落 []。"""
    class _NoNotes(DetailTools):
        def search_notes(self, keyword, limit=5):
            self.keywords.append(keyword)
            return None
    t = _NoNotes()
    req = TripRequest(None, "北京", "2026-12-19", 3, 2, 1, 0, None, [])
    b = collect(req, KB(tmp_path / "kb.sqlite"), t, tmp_path, lambda n, m: None,
                enhancements=Enhancements(crowd=True))
    assert b.crowd_notes == [] and t.fetched == []
    assert b.reliability["crowd"] == "估算"
    assert json.loads((tmp_path / "sources" / "crowd.json").read_text(encoding="utf-8")) == []

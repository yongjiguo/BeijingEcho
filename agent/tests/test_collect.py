# agent/tests/test_collect.py
import pathlib
from datetime import date
from types import SimpleNamespace
from trip_agent.models import TripRequest
from trip_agent.tools import Tools
from trip_agent.collect import collect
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

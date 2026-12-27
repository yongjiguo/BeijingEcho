# agent/tests/test_tools.py
import json, pathlib
from trip_agent.tools import Tools
from trip_agent.tools.flyai import FlyaiClient
from trip_agent.tools.search import SearchClient
from trip_agent.tools.weather import WeatherClient
from trip_agent.tools.xhs import XhsClient

FIX = pathlib.Path(__file__).parent / "fixtures"

def test_flyai_parse(monkeypatch):
    client = FlyaiClient(cmd="echo")  # echo 返回非 JSON → 走失败路径? 不, 用 monkeypatch subprocess
    # monkeypatch trip_agent.tools.flyai._run_cli 返回 fixtures JSON 字符串
    from trip_agent.tools import flyai as m
    monkeypatch.setattr(m, "_run_cli",
        lambda *a, **k: (FIX / "flyai_hotels.json").read_text(encoding="utf-8"))
    hotels = client.search_hotels("北京", "2026-12-20", "2026-12-22")
    assert hotels and hotels[0]["price"] > 0

def test_flyai_fallback(monkeypatch):
    from trip_agent.tools import flyai as m
    monkeypatch.setattr(m, "_run_cli", lambda *a, **k: None)  # 模拟超时/失败
    assert FlyaiClient().search_hotels("北京", "2026-12-20", "2026-12-22") is None

def test_weather_parse(monkeypatch):
    from trip_agent.tools import weather as m
    monkeypatch.setattr(m, "_http_get",
        lambda url: (FIX / "wttr_beijing.json").read_text(encoding="utf-8"))
    days = WeatherClient().get_forecast("北京", days=7)
    assert len(days) == 7 and all("condition" in d for d in days)

# ---------- 以下为补充覆盖：flights/poi、unwrap、xhs、search、Tools 聚合 ----------

def test_flyai_flights_parse(monkeypatch):
    from trip_agent.tools import flyai as m
    monkeypatch.setattr(m, "_run_cli",
        lambda *a, **k: (FIX / "flyai_flights.json").read_text(encoding="utf-8"))
    flights = FlyaiClient().search_flights("成都", "北京", "2026-12-20")
    assert flights and flights[0]["adultPrice"] == 980

def test_flyai_poi_parse(monkeypatch):
    from trip_agent.tools import flyai as m
    monkeypatch.setattr(m, "_run_cli",
        lambda *a, **k: json.dumps([{"name": "故宫博物院", "rating": 4.8}]))
    pois = FlyaiClient().search_poi("北京", "景点")
    assert pois and pois[0]["name"] == "故宫博物院"

def test_flyai_unwrap_wrapped_dict(monkeypatch):
    # flyai 可能包一层 {"data": [...]} → 取 list 值字段
    from trip_agent.tools import flyai as m
    monkeypatch.setattr(m, "_run_cli",
        lambda *a, **k: json.dumps({"code": 0, "data": [{"name": "x", "price": 1}]}))
    assert FlyaiClient().search_hotels("北京", "2026-12-20", "2026-12-22") == [{"name": "x", "price": 1}]

def test_flyai_unwrap_multi_list_prefers_known_key(monkeypatch):
    # 多个 list 值字段 → 按已知键名优先取 data，不误取 errors 列表
    from trip_agent.tools import flyai as m
    monkeypatch.setattr(m, "_run_cli",
        lambda *a, **k: json.dumps({"errors": [{"msg": "boom"}], "data": [{"name": "ok"}]}))
    assert FlyaiClient().search_poi("北京", "景点") == [{"name": "ok"}]

def test_flyai_unwrap_unknown_keys_returns_none(monkeypatch):
    # 全未知键的 list 字段（含单个未知键）→ 保守降级返回 None
    from trip_agent.tools import flyai as m
    monkeypatch.setattr(m, "_run_cli",
        lambda *a, **k: json.dumps({"foo": [{"a": 1}], "bar": [{"b": 2}]}))
    assert FlyaiClient().search_hotels("北京", "2026-12-20", "2026-12-22") is None

def test_flyai_bad_json(monkeypatch):
    # 非 JSON 输出 → 解析不出 list → None
    from trip_agent.tools import flyai as m
    monkeypatch.setattr(m, "_run_cli", lambda *a, **k: "not-json")
    assert FlyaiClient().search_poi("北京", "景点") is None

def test_flyai_empty_list(monkeypatch):
    # 空 list = 无数据，flyai 维度统一降级为 None
    from trip_agent.tools import flyai as m
    monkeypatch.setattr(m, "_run_cli", lambda *a, **k: "[]")
    assert FlyaiClient().search_flights("成都", "北京", "2026-12-20") is None

def test_xhs_parse(monkeypatch):
    """fixture 为真实服务包裹形状 {"success", "keyword", "count", "feeds": [...]}。"""
    from trip_agent.tools import xhs as m
    monkeypatch.setattr(m, "_run_cli",
        lambda *a, **k: (FIX / "xhs_notes.json").read_text(encoding="utf-8"))
    notes = XhsClient().search_notes("北京 带爸妈", limit=5)
    assert notes and notes[0]["id"] == "note1"

def test_xhs_limit_truncates(monkeypatch):
    from trip_agent.tools import xhs as m
    payload = json.dumps([{"id": f"n{i}"} for i in range(3)])
    monkeypatch.setattr(m, "_run_cli", lambda *a, **k: payload)
    assert [n["id"] for n in XhsClient().search_notes("北京", limit=2)] == ["n0", "n1"]

def test_xhs_fallback(monkeypatch):
    from trip_agent.tools import xhs as m
    monkeypatch.setattr(m, "_run_cli", lambda *a, **k: None)
    assert XhsClient().search_notes("北京") is None

# ---------- 深度模式 Task 6：E3 笔记详情（feed_ref 取引用 / fetch_detail 抓全文） ----------

def test_feed_ref_extracts_id_and_token():
    from trip_agent.tools.xhs import feed_ref
    assert feed_ref({"id": "n1", "xsec_token": "t1"}) == ("n1", "t1")
    assert feed_ref({"noteId": "n2"}) == ("n2", None)
    assert feed_ref({"title": "无 id"}) is None

def test_feed_ref_alias_keys_and_order():
    """别名 note_id / feedId、xsecToken 同样识别；多个 id 键并存按 FEED_ID_KEYS 顺序取首个；
    空 token 视为无；非 dict 输入 → None。"""
    from trip_agent.tools.xhs import FEED_ID_KEYS, feed_ref
    assert feed_ref({"note_id": "n3", "xsecToken": "t3"}) == ("n3", "t3")
    assert feed_ref({"feedId": "n4", "xsec_token": ""}) == ("n4", None)
    assert feed_ref({"noteId": "n5", "id": "n6"}) == ("n6", None)      # id 在 FEED_ID_KEYS 中先于 noteId
    assert FEED_ID_KEYS[0] == "id"
    assert feed_ref("not-a-note") is None

def test_xhs_fetch_detail(monkeypatch):
    from trip_agent.tools import xhs as m
    seen = {}
    def fake_cli(args, *a, **k):
        seen["args"] = args; return '{"data": {"title": "全文", "desc": "正文"}}'
    monkeypatch.setattr(m, "_run_cli", fake_cli)
    assert XhsClient().fetch_detail("n1", "t1") == {"title": "全文", "desc": "正文"}
    assert "xiaohongshu.xhs_get_feed_detail" in seen["args"] and "feedId=n1" in seen["args"] and "xsecToken=t1" in seen["args"]

def test_xhs_fetch_detail_shapes(monkeypatch):
    """无 xsec_token → 不传该参数；顶层 dict 原样返回；data 容器嵌套取内层 dict；
    真实服务 detail 包裹（{"success", "detail": {...}}）取内层。"""
    from trip_agent.tools import xhs as m
    seen = {}
    def fake_cli(args, *a, **k):
        seen["args"] = args; return '{"title": "全文", "desc": "正文"}'
    monkeypatch.setattr(m, "_run_cli", fake_cli)
    assert XhsClient().fetch_detail("n1") == {"title": "全文", "desc": "正文"}
    assert "feedId=n1" in seen["args"] and not any(a.startswith("xsecToken=") for a in seen["args"])
    monkeypatch.setattr(m, "_run_cli", lambda *a, **k: '{"code": 0, "data": {"note": {"title": "嵌套"}}}')
    assert XhsClient().fetch_detail("n1", "t1") == {"note": {"title": "嵌套"}}
    monkeypatch.setattr(m, "_run_cli",
        lambda *a, **k: '{"success": true, "detail": {"title": "包裹", "desc": "正文"}}')
    assert XhsClient().fetch_detail("n1", "t1") == {"title": "包裹", "desc": "正文"}

def test_xhs_fetch_detail_failure_returns_none(monkeypatch):
    # _run_cli → None / "not-json" / "[]" / "{}" / {"data": {}} / 显式失败 → None
    from trip_agent.tools import xhs as m
    for raw in (None, "not-json", "[]", "{}", '{"data": {}}',
                '{"success": false, "message": "笔记不存在"}'):
        monkeypatch.setattr(m, "_run_cli", lambda *a, **k: raw)
        assert XhsClient().fetch_detail("n1", "t1") is None, raw

def test_weather_day_mapping(monkeypatch):
    # j1 每天 → {condition, high, low}；condition 取 hourly 中间条目
    from trip_agent.tools import weather as m
    monkeypatch.setattr(m, "_http_get",
        lambda url: (FIX / "wttr_beijing.json").read_text(encoding="utf-8"))
    days = WeatherClient().get_forecast("北京", days=3)
    assert days[0] == {"condition": "Sunny", "high": 3, "low": -5}
    assert all(isinstance(d["high"], int) and isinstance(d["low"], int) for d in days)
    assert days[1]["condition"] == "Cloudy"
    assert days[2]["condition"] == "Light snow"

def test_weather_fallback(monkeypatch):
    from trip_agent.tools import weather as m
    monkeypatch.setattr(m, "_http_get", lambda url: None)  # 模拟网络失败
    assert WeatherClient().get_forecast("北京", days=3) == []

def test_search_no_key_returns_empty(monkeypatch):
    monkeypatch.delenv("SEARCH_API_KEY", raising=False)  # 未设 key → 直接降级
    assert SearchClient().web_search("北京 自由行") == []

def test_search_parse_and_header(monkeypatch):
    monkeypatch.setenv("SEARCH_API_KEY", "k-123")
    from trip_agent.tools import search as m
    seen = {}
    def fake_get(url, headers=None, timeout=10):
        seen["url"], seen["headers"] = url, headers
        return json.dumps({"webPages": {"value": [{"name": "r1", "url": "https://x"}]}})
    monkeypatch.setattr(m, "_http_get", fake_get)
    results = SearchClient(api_key_env="SEARCH_API_KEY").web_search("北京 自由行")
    assert results and results[0]["name"] == "r1"
    assert seen["headers"]["Ocp-Apim-Subscription-Key"] == "k-123"
    assert "q=" in seen["url"] and "bing" in seen["url"]

def test_search_fallback(monkeypatch):
    monkeypatch.setenv("SEARCH_API_KEY", "k-123")
    from trip_agent.tools import search as m
    monkeypatch.setattr(m, "_http_get", lambda url, headers=None, timeout=10: None)
    assert SearchClient().web_search("q") == []

def test_tools_aggregates_clients():
    t = Tools()
    assert isinstance(t.flyai, FlyaiClient)
    assert isinstance(t.xhs, XhsClient)
    assert isinstance(t.weather, WeatherClient)
    assert isinstance(t.search, SearchClient)

"""trip_agent.collect — N3 采集编排：知识库前置 + 降级标注 + sources 存档。

流程：events("n3", "开始采集") → poi 事实逐 key 查 KB（命中未过期→直接用；
过期/miss→search_poi→put_fact 回写）→ 并行（ThreadPoolExecutor, 4 workers）
调 flights/hotels/weather/xhs → 各维度按可靠度策略标注 → 原始返回写
workdir/sources/{flights,hotels,pois,xhs,weather}.json → events("n3", "采集完成")。

可靠度（reliability 每维度取值限于 实查 / 实查(缓存) / 参考 / 估算 / 本地游）：
- poi_facts：KB 命中未过期 → 实查(缓存)；miss/过期后 search_poi 成功 → 实查；失败 → 参考
- hotels/flights：flyai 成功 → 实查；flyai None → web_search 兜底有结果 → 参考；search 也空/异常 → 估算
- flights 本地游（origin 为空或 origin == destination）：不查机票，标 本地游
- weather：get_forecast 非空 → 实查；空 → 估算
- xhs_notes：非 None → 参考；None → 估算

工具方法经 `_resolve` 解析：顶层直挂方法（测试 FakeTools 风格）优先，
其次子客户端属性（`Tools` dataclass 真实结构 tools.flyai.search_hotels 等）。
"""
from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path
from typing import Callable

from .enhancements import Enhancements, normal_preset
from .kb import KB, LAYER_CURATED, LAYER_FACT
from .models import TripRequest
from .timing import timed
from .tools import Tools

EVENT_NODE = "n3"
FACT_TTL_DAYS = 30
# flyai CLI 的 --category 只接受固定枚举（自然风光/人文古迹/历史古迹/博物馆/园林花园…），
# 旧值「景点」非法 → CLI exit=1 → 维度静默降级为空。取覆盖面最广的「人文古迹」。
POI_CATEGORY = "人文古迹"
XHS_LIMIT = 5
MAX_WORKERS = 4
# 本地游（origin 为空或同城）：无跨城交通，机票维度跳过并标注此值
LOCAL_TRAVEL = "本地游"
LOCAL_TRANSPORT_NOTE = "未提供出发地或同城出行，未查询交通"

EventFn = Callable[[str, str], None]


@dataclass
class ResearchBundle:
    """N3 采集产物（Task 5 消费）。reliability 取值见模块 docstring。"""

    flights: list[dict]
    hotels: list[dict]
    pois: list[dict]
    poi_facts: dict[str, dict]
    xhs_notes: list[dict]
    weather: list[dict]
    reliability: dict[str, str]


def _resolve(tools: object, name: str, *clients: str) -> Callable | None:
    """按名字解析工具方法：顶层直挂优先，其次 tools.<client>.<name>；都没有 → None。"""
    fn = getattr(tools, name, None)
    if callable(fn):
        return fn
    for client in clients:
        obj = getattr(tools, client, None)
        fn = getattr(obj, name, None) if obj is not None else None
        if callable(fn):
            return fn
    return None


def _dump(path: Path, payload: object) -> None:
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def _curated_poi_baseline(kb: KB, dest: str) -> dict[str, dict]:
    """精选层 POI 基线：curated 档案（人工核验，无 TTL）→ 以其**中文名**为 key。

    口径（I-1 裁决修订版）：curated 作为**基线事实**并入 poi_facts，但不短路实时
    检索——实时结果仍会按同名覆盖，兼顾「真实票价/预约规则进模型」与「数据新鲜度」。
    """
    out: dict[str, dict] = {}
    for row in kb.list_facts(dest=dest, category="poi", layer=LAYER_CURATED):
        payload = dict(row.get("payload") or {})
        name = payload.get("name")
        if isinstance(name, dict):
            label = name.get("zh") or name.get("en")
        else:
            label = name if isinstance(name, str) else None
        out[label or row.get("key")] = payload
    return out


def _collect_pois(req: TripRequest, kb: KB, tools: Tools) -> tuple[dict[str, dict], list[dict], str]:
    """POI 事实：curated 基线 + fact 缓存前置，miss/过期才调 search_poi 并回写。

    返回 (facts, 原始列表, 可靠度)。合并优先级：curated（基线）＜ fact 缓存 ＜ 实时检索。
    """
    dest = req.destination
    facts: dict[str, dict] = _curated_poi_baseline(kb, dest)
    keys = kb.list_keys(dest, "poi", layer=LAYER_FACT)
    if keys:
        cached = kb.get_facts(dest, "poi", keys)
        facts.update({k: dict(f.payload) for k, f in cached.items()})
        if not kb.expired_keys:  # fact 缓存全部命中未过期 → 不调工具
            return facts, [], "实查(缓存)"

    fn = _resolve(tools, "search_poi", "flyai")
    raw: list | None = None
    if fn is not None:
        try:
            raw = fn(dest, POI_CATEGORY)
        except Exception:
            raw = None
    if not raw:
        # 工具失败：curated 基线/命中缓存仍可用时标"实查(缓存)"，全空才降级"参考"
        return facts, [], ("实查(缓存)" if facts else "参考")

    today = date.today().isoformat()
    for poi in raw:
        if isinstance(poi, dict) and poi.get("name"):
            kb.put_fact(dest, "poi", poi["name"], poi, layer=LAYER_FACT,
                        verified_at=today, ttl_days=FACT_TTL_DAYS)
            facts[poi["name"]] = poi
    return facts, [p for p in raw if isinstance(p, dict)], "实查"


def _flyai_or_search(fn: Callable | None, fn_args: tuple,
                     query: str, web_fn: Callable | None) -> tuple[list[dict], str]:
    """flyai 维度：成功→实查；None/异常→web_search 兜底（有结果→参考，否则→估算）。"""
    data = None
    if fn is not None:
        try:
            data = fn(*fn_args)
        except Exception:
            data = None
    if data:
        return [d for d in data if isinstance(d, dict)], "实查"
    if web_fn is not None:
        try:
            web = web_fn(query)
        except Exception:
            web = []
        if web:
            return [d for d in web if isinstance(d, dict)], "参考"
    return [], "估算"


def _run_weather(fn: Callable | None, city: str, days: int) -> tuple[list[dict], str]:
    """weather 维度：非空→实查；空/异常→估算。"""
    data: list = []
    if fn is not None:
        try:
            data = fn(city, days) or []
        except Exception:
            data = []
    return [d for d in data if isinstance(d, dict)], ("实查" if data else "估算")


def _run_xhs(fn: Callable | None, keyword: str) -> tuple[list[dict], str]:
    """xhs 维度：非 None→参考；None/异常→估算。"""
    data: list | None
    if fn is None:
        data = None
    else:
        try:
            data = fn(keyword, XHS_LIMIT)
        except Exception:
            data = None
    if data is None:
        return [], "估算"
    return [d for d in data if isinstance(d, dict)], "参考"


def collect(req: TripRequest, kb: KB, tools: Tools, workdir: Path,
            events: EventFn,
            enhancements: Enhancements | None = None) -> ResearchBundle:
    """N3 采集编排：KB 前置 → 并行采集 → 降级标注 → sources 存档。

    enhancements（可选，深度模式 Task 2）：增强项开关，缺省 None → normal_preset()。
    本任务只接受并忽略（food / xhs_detail 两路采集由后续任务实现），行为与引入前一致。

    耗时打点（深度模式 Task 3）：hotels / weather / xhs / flights 各路在池任务内
    计时，退出时经 events 发 timing 事件（stage=collect.<路>，worker 线程调用 events）；
    本地游不发 collect.flights。既有 n3 事件零变化。
    """
    enhancements = enhancements or normal_preset()
    events(EVENT_NODE, "开始采集")
    sources_dir = Path(workdir) / "sources"
    sources_dir.mkdir(parents=True, exist_ok=True)

    poi_facts, pois, rel_poi = _collect_pois(req, kb, tools)
    events(EVENT_NODE, f"POI 事实就绪（{len(poi_facts)} 条）")

    check_out = (date.fromisoformat(req.start_date) + timedelta(days=req.days)).isoformat()
    fly_hotels = _resolve(tools, "search_hotels", "flyai")
    fly_flights = _resolve(tools, "search_flights", "flyai")
    weather_fn = _resolve(tools, "get_forecast", "weather")
    xhs_fn = _resolve(tools, "search_notes", "xhs")
    web_fn = _resolve(tools, "web_search", "search")

    # 本地游判定（M2b Task 5）：无出发地或出发地即目的地 → 无跨城交通，
    # 跳过 search_flights / 机票 web_search（查询词也不再拼"从X"），标本地游。
    is_local = req.origin is None or req.origin == req.destination

    def _timed_task(stage: str, fn: Callable, *args):
        """池任务包装：在 worker 线程内给可调用本体计时（而非主线程等 future 的时间）。"""
        with timed(events, stage):
            return fn(*args)

    with ThreadPoolExecutor(max_workers=MAX_WORKERS) as pool:
        fut_hotels = pool.submit(_timed_task, "collect.hotels", _flyai_or_search, fly_hotels,
                                 (req.destination, req.start_date, check_out),
                                 f"{req.destination} 酒店 推荐 价格", web_fn)
        fut_weather = pool.submit(_timed_task, "collect.weather", _run_weather, weather_fn,
                                  req.destination, req.days)
        fut_xhs = pool.submit(_timed_task, "collect.xhs", _run_xhs, xhs_fn,
                              f"{req.destination} 旅游 攻略")
        if not is_local:
            fut_flights = pool.submit(_timed_task, "collect.flights", _flyai_or_search, fly_flights,
                                      (req.origin, req.destination, req.start_date),
                                      f"{req.origin} 到 {req.destination} 机票 价格", web_fn)

        hotels, rel_hotels = fut_hotels.result()
        weather, rel_weather = fut_weather.result()
        xhs_notes, rel_xhs = fut_xhs.result()
        if is_local:
            flights = [{"mode": LOCAL_TRAVEL, "note": LOCAL_TRANSPORT_NOTE}]
            rel_flights = LOCAL_TRAVEL
        else:
            flights, rel_flights = fut_flights.result()

    for name, payload in (("flights", flights), ("hotels", hotels), ("pois", pois),
                          ("xhs", xhs_notes), ("weather", weather)):
        _dump(sources_dir / f"{name}.json", payload)

    events(EVENT_NODE, "采集完成")
    return ResearchBundle(
        flights=flights,
        hotels=hotels,
        pois=pois,
        poi_facts=poi_facts,
        xhs_notes=xhs_notes,
        weather=weather,
        reliability={
            "flights": rel_flights,
            "hotels": rel_hotels,
            "poi_facts": rel_poi,
            "weather": rel_weather,
            "xhs_notes": rel_xhs,
        },
    )

"""trip_agent.collect — N3 采集编排：知识库前置 + 降级标注 + sources 存档。

流程：events("n3", "开始采集") → poi 事实逐 key 查 KB（命中未过期→直接用；
过期/miss→search_poi→put_fact 回写）→ 并行（ThreadPoolExecutor, 4 workers）
调 flights/hotels/weather/xhs（深度模式 food=True 时加美食一路）→ 各维度按
可靠度策略标注 → 原始返回写 workdir/sources/{flights,hotels,pois,xhs,weather}.json
（food=True 时另写 food.json）→ events("n3", "采集完成")。

可靠度（reliability 每维度取值限于 实查 / 实查(缓存) / 参考 / 估算 / 本地游）：
- poi_facts：KB 命中未过期 → 实查(缓存)；miss/过期后 search_poi 成功 → 实查；失败 → 参考
- hotels/flights：flyai 成功 → 实查；flyai None → web_search 兜底有结果 → 参考；search 也空/异常 → 估算
- flights 本地游（origin 为空或 origin == destination）：不查机票，标 本地游
- weather：get_forecast 非空 → 实查；空 → 估算
- xhs_notes：非 None → 参考；None → 估算
- food（深度模式 E2，仅 enhancements.food=True 时存在）：flyai 美食类目有结果 → 实查；
  否则小红书「目的地 美食 人均[ 亲子| 老人]」兜底，沿用 xhs 口径（参考 / 估算）

工具方法经 `_resolve` 解析：顶层直挂方法（测试 FakeTools 风格）优先，
其次子客户端属性（`Tools` dataclass 真实结构 tools.flyai.search_hotels 等）。
"""
from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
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
# E2 美食路：flyai 美食类目（优先）；兜底走小红书人均笔记，只取 3 条（精选卡餐点 cap 5）
FOOD_CATEGORY = "美食"
XHS_LIMIT = 5
XHS_FOOD_LIMIT = 3
MAX_WORKERS = 4
# 本地游（origin 为空或同城）：无跨城交通，机票维度跳过并标注此值
LOCAL_TRAVEL = "本地游"
LOCAL_TRANSPORT_NOTE = "未提供出发地或同城出行，未查询交通"

EventFn = Callable[[str, str], None]


@dataclass
class ResearchBundle:
    """N3 采集产物（Task 5 消费）。reliability 取值见模块 docstring。

    food（深度模式 E2）：笔记形状 [{"title": 名称, "content": json 串}]，供 distill
    `_meal_candidates` 线索字过滤直接消费；普通模式恒为空，且 reliability 无 "food" 键。
    """

    flights: list[dict]
    hotels: list[dict]
    pois: list[dict]
    poi_facts: dict[str, dict]
    xhs_notes: list[dict]
    weather: list[dict]
    reliability: dict[str, str]
    food: list[dict] = field(default_factory=list)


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


def _run_xhs(fn: Callable | None, keyword: str, limit: int = XHS_LIMIT) -> tuple[list[dict], str]:
    """xhs 维度：非 None→参考；None/异常→估算。limit 为取笔记条数（美食兜底路取 3）。"""
    data: list | None
    if fn is None:
        data = None
    else:
        try:
            data = fn(keyword, limit)
        except Exception:
            data = None
    if data is None:
        return [], "估算"
    return [d for d in data if isinstance(d, dict)], "参考"


def _collect_food(req: TripRequest, tools: object, xhs_fn: Callable | None) -> tuple[list[dict], str]:
    """美食维度（深度模式 E2）：flyai 美食类目优先 → 实查；无结果/异常 → 小红书兜底（参考/估算）。

    flyai 结果整形为笔记形状 {"title": 名称, "content": json 串}，供 distill._meal_candidates
    的线索字过滤直接消费。人群标签（B3）：有儿童加"亲子"、否则有老人加"老人"。
    普通模式不调本函数（零行为变化）。
    """
    dest = req.destination
    fly = _resolve(tools, "search_poi", "flyai")
    raw: list | None = None
    if fly is not None:
        try:
            raw = fly(dest, FOOD_CATEGORY)
        except Exception:
            raw = None
    items = [d for d in (raw or []) if isinstance(d, dict) and d.get("name")]
    if items:
        return [{"title": d["name"], "content": json.dumps(d, ensure_ascii=False)}
                for d in items], "实查"
    tag = " 亲子" if req.children else (" 老人" if req.elders else "")
    return _run_xhs(xhs_fn, f"{dest} 美食 人均{tag}", XHS_FOOD_LIMIT)


def collect(req: TripRequest, kb: KB, tools: Tools, workdir: Path,
            events: EventFn,
            enhancements: Enhancements | None = None) -> ResearchBundle:
    """N3 采集编排：KB 前置 → 并行采集 → 降级标注 → sources 存档。

    enhancements（可选，深度模式 Task 2）：增强项开关，缺省 None → normal_preset()。
    food=True（E2，Task 5）：并行池加美食一路（collect.food 打点），结果落 sources/food.json、
    reliability 加 "food" 键（置于 xhs_notes 之后）；为假时 food=[]、不落盘、不加键。
    xhs_detail 仍由后续任务实现，接受并忽略。

    耗时打点（深度模式 Task 3）：hotels / weather / xhs / flights（及 food）各路在池任务内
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

    food: list[dict] = []  # E2：普通模式恒空；food=True 时由池任务回填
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
        if enhancements.food:  # E2：深度模式加美食一路（与 hotels 等同池并行）
            fut_food = pool.submit(_timed_task, "collect.food", _collect_food, req, tools, xhs_fn)

        hotels, rel_hotels = fut_hotels.result()
        weather, rel_weather = fut_weather.result()
        xhs_notes, rel_xhs = fut_xhs.result()
        if is_local:
            flights = [{"mode": LOCAL_TRAVEL, "note": LOCAL_TRANSPORT_NOTE}]
            rel_flights = LOCAL_TRAVEL
        else:
            flights, rel_flights = fut_flights.result()
        if enhancements.food:
            food, rel_food = fut_food.result()

    dumps = [("flights", flights), ("hotels", hotels), ("pois", pois),
             ("xhs", xhs_notes), ("weather", weather)]
    reliability = {
        "flights": rel_flights,
        "hotels": rel_hotels,
        "poi_facts": rel_poi,
        "weather": rel_weather,
        "xhs_notes": rel_xhs,
    }
    if enhancements.food:
        dumps.append(("food", food))
        reliability["food"] = rel_food
    for name, payload in dumps:
        _dump(sources_dir / f"{name}.json", payload)

    events(EVENT_NODE, "采集完成")
    return ResearchBundle(
        flights=flights,
        hotels=hotels,
        pois=pois,
        poi_facts=poi_facts,
        xhs_notes=xhs_notes,
        weather=weather,
        reliability=reliability,
        food=food,
    )

"""trip_agent.collect — N3 采集编排：知识库前置 + 降级标注 + sources 存档。

流程：events("n3", "开始采集") → poi 事实逐 key 查 KB（命中未过期→直接用；
过期/miss→search_poi→put_fact 回写）→ 并行（ThreadPoolExecutor, 4 workers）
调 flights/hotels/weather/xhs（深度模式 food=True 时加美食一路；xhs_detail=True 时
在 xhs 搜索结束后对 top 2 笔记抓全文）→ 各维度按可靠度策略标注 → 原始返回写
workdir/sources/{flights,hotels,pois,xhs,weather}.json（food=True 时另写 food.json，
xhs_detail=True 时另写 xhs_details.json）→ events("n3", "采集完成")。

可靠度（reliability 每维度取值限于 实查 / 实查(区间) / 实查(缓存) / 参考 / 估算 / 本地游）：
- poi_facts：KB 命中未过期 → 实查(缓存)；miss/过期后 search_poi 成功 → 实查；失败 → 参考
- hotels/flights：flyai 成功 → 实查（仅 hotels：任一价格为含 "x" 的掩码串时 → 实查(区间)）；
  flyai None → web_search 兜底有结果 → 参考；search 也空/异常 → 估算
- flights 本地游（origin 为空或 origin == destination）：不查机票，标 本地游
- weather：get_forecast 非空 → 实查；空 → 估算
- xhs_notes：非 None → 参考；None → 估算
- food（深度模式 E2，仅 enhancements.food=True 时存在）：小红书「目的地 美食 人均
  [ 亲子| 老人]」主源有结果 → 参考；空 → web_search「dest 美食 推荐」兜底有结果 →
  参考；皆空/异常 → 估算
- xhs_detail（深度模式 E3，仅 enhancements.xhs_detail=True 时存在）：对 xhs_notes 的
  top 2 笔记抓详情，有详情 → 参考；否则 → 估算（与 xhs_notes 口径一致）

增量实体采集（深度模式 Task 12，`collect_entities`，独立于 collect 主流程）：对评审修订
新增的景点/酒店即时采集——poi 走 search_poi 事实命中 → 实查，未命中 / hotel 走 web_search →
参考，再失败 → 跳过；任何异常都吞掉（降级不阻塞）。产出 {"context": 逐行资料,
"reliability": {原名: 等级}}（key 为实体原名而非维度名），供修订 prompt 回灌。

工具方法经 `_resolve` 解析：顶层直挂方法（测试 FakeTools 风格）优先，
其次子客户端属性（`Tools` dataclass 真实结构 tools.flyai.search_hotels 等）。
"""
from __future__ import annotations

import json
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path
from typing import Callable

from .enhancements import Enhancements, normal_preset
from .kb import KB, LAYER_CURATED, LAYER_FACT
from .models import TripRequest
from .timing import emit_timing
from .tools import Tools
from .tools.xhs import feed_ref

EVENT_NODE = "n3"
FACT_TTL_DAYS = 30
# flyai CLI 的 --category 只接受固定枚举（自然风光/人文古迹/历史古迹/博物馆/园林花园…），
# 旧值「景点」非法 → CLI exit=1 → 维度静默降级为空。取覆盖面最广的「人文古迹」。
POI_CATEGORY = "人文古迹"
XHS_LIMIT = 5
# E2 美食路：小红书人均笔记为主源，只取 3 条（精选卡餐点 cap 5）；主源空 → web_search 兜底
XHS_FOOD_LIMIT = 3
# E3 笔记详情：对搜索到的 top 2 高赞笔记抓全文（深度模式）
XHS_DETAIL_LIMIT = 2
# B3 人群适配：取 2 条笔记并抓详情（儿童优先带娃词，否则老人无障碍词）
XHS_CROWD_LIMIT = 2
# 深度模式首波并发 5 路（hotels/weather/xhs/flights/food）；4 会有一路排队等空闲
# worker（审查遗留）。XHS 三路已由 xhs._CLI_LOCK 串行化，flyai 双路并发是现状——
# 提到 5 不新增外部并发，只让 food 线程提前启动阻塞在锁上。普通模式仅 4 路，零影响。
MAX_WORKERS = 5
# 本地游（origin 为空或同城）：无跨城交通，机票维度跳过并标注此值
LOCAL_TRAVEL = "本地游"
LOCAL_TRANSPORT_NOTE = "未提供出发地或同城出行，未查询交通"

EventFn = Callable[[str, str], None]


@dataclass
class ResearchBundle:
    """N3 采集产物（Task 5 消费）。reliability 取值见模块 docstring。

    food（深度模式 E2）：笔记形状 [{"title", "content"}]（小红书笔记原样，或主源空时
    web 结果经 _food_from_web 整形），供 distill `_meal_candidates` 线索字过滤直接消费；
    普通模式恒为空，且 reliability 无 "food" 键。

    xhs_details（深度模式 E3）：xhs_notes 的 top 2 笔记全文（get_feed_detail 原样 dict，
    单篇失败跳过），供编排附录消费；普通模式恒为空，且 reliability 无 "xhs_detail" 键。

    crowd_notes（深度模式 B3）：人群适配材料——取 2 条带娃/无障碍笔记并抓详情
    （有详情用详情，否则用搜索笔记原样）；仅 crowd=True 且有儿童/老人时非空，
    普通/无人群恒为空，且 reliability 无 "crowd" 键。
    """

    flights: list[dict]
    hotels: list[dict]
    pois: list[dict]
    poi_facts: dict[str, dict]
    xhs_notes: list[dict]
    weather: list[dict]
    reliability: dict[str, str]
    food: list[dict] = field(default_factory=list)
    xhs_details: list[dict] = field(default_factory=list)
    crowd_notes: list[dict] = field(default_factory=list)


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
    """美食维度（深度模式 E2）：小红书人均笔记为主源 → 参考；主源空时 web_search 兜底
    （结果经 _food_from_web 整形）→ 参考；两路皆空 / 无工具 / 异常 → 估算。

    人群标签（B3）：有儿童加"亲子"、否则有老人加"老人"。web 兜底调用 try/except 包裹
    （异常等价 web 空）。产物为笔记形状 {"title", "content"}，供 distill._meal_candidates
    的线索字过滤直接消费。普通模式不调本函数（零行为变化）。
    """
    dest = req.destination
    tag = " 亲子" if req.children else (" 老人" if req.elders else "")
    food, rel = _run_xhs(xhs_fn, f"{dest} 美食 人均{tag}", XHS_FOOD_LIMIT)
    if food:
        return food, rel
    web_fn = _resolve(tools, "web_search", "search")
    if web_fn is not None:
        try:
            web = web_fn(f"{dest} 美食 推荐")
        except Exception:
            web = []
        web = [d for d in (web or []) if isinstance(d, dict)]
        if web:
            return _food_from_web(web), "参考"
    return [], "估算"


def _food_from_web(results: list[dict]) -> list[dict]:
    """web_search 结果整形为笔记形状：title 原样，content 取 snippet、缺 snippet 落整条 json。"""
    return [{"title": r.get("title"),
             "content": r.get("snippet") or json.dumps(r, ensure_ascii=False)}
            for r in results]


def _fetch_xhs_details(tools: object, notes: list[dict],
                       limit: int = XHS_DETAIL_LIMIT) -> list[dict]:
    """笔记详情（深度模式 E3）：对搜索到的 top-N 笔记逐条抓全文（get_feed_detail）。

    依赖 xhs 搜索结果（笔记 id / xsec_token 引用），调用方须等 collect.xhs 结束后再跑。
    没有可用工具 / notes 为空 → []；单篇取不到引用、工具抛异常或返回非 dict → 跳过该篇。
    普通模式不调本函数（零行为变化）。
    """
    fn = _resolve(tools, "fetch_detail", "xhs")
    if fn is None or not notes:
        return []
    out: list[dict] = []
    for note in notes[:limit]:
        ref = feed_ref(note)
        if ref is None:
            continue
        try:
            detail = fn(*ref)
        except Exception:
            continue
        if isinstance(detail, dict):
            out.append(detail)
    return out


def _collect_crowd(req: TripRequest, tools: object, xhs_fn: Callable | None) -> tuple[list[dict], str]:
    """人群适配维度（深度模式 B3）：儿童优先 → 「{dest} 带娃 婴儿车 母婴室」，否则老人 →
    「{dest} 带老人 无障碍 轮椅」（调用方已 gate 住无人群的情况，函数内兜底 → ([], "估算")）。
    取 XHS_CROWD_LIMIT 条笔记 → _fetch_xhs_details 抓详情，有详情用详情；
    有材料 → 「参考」/ 无 → 「估算」。
    """
    dest = req.destination
    keyword = f"{dest} 带娃 婴儿车 母婴室" if req.children else f"{dest} 带老人 无障碍 轮椅"
    notes, _ = _run_xhs(xhs_fn, keyword, XHS_CROWD_LIMIT)
    if not notes:
        return [], "估算"
    details = _fetch_xhs_details(tools, notes, XHS_CROWD_LIMIT)
    return details or notes, "参考"


def collect(req: TripRequest, kb: KB, tools: Tools, workdir: Path,
            events: EventFn,
            enhancements: Enhancements | None = None) -> ResearchBundle:
    """N3 采集编排：KB 前置 → 并行采集 → 降级标注 → sources 存档。

    enhancements（可选，深度模式 Task 2）：增强项开关，缺省 None → normal_preset()。
    food=True（E2，Task 5）：并行池加美食一路（collect.food 打点），结果落 sources/food.json、
    reliability 加 "food" 键（置于 xhs_notes 之后）；为假时 food=[]、不落盘、不加键。
    xhs_detail=True（E3，Task 6）：等 collect.xhs 等各路并行结束后，在同一池内对
    xhs_notes 的 top 2 笔记抓全文（collect.xhs_detail 打点，串行小步 +3-8s），结果落
    sources/xhs_details.json、reliability 加 "xhs_detail" 键（置于 food 之后）；为假时
    xhs_details=[]、不落盘、不加键、不调 fetch_detail。
    crowd=True（B3，Task 8）：且有儿童/老人（gate：children or elders，两者皆无则零
    行为）时，在 E3 之后同池串行小步——儿童优先查「{dest} 带娃 婴儿车 母婴室」、否则
    老人查「{dest} 带老人 无障碍 轮椅」，取 2 条笔记并抓详情（有详情用详情，否则用
    搜索笔记原样；collect.crowd 打点），结果落 sources/crowd.json、reliability 加
    "crowd" 键（恒置于 xhs_detail 之后）；有材料 → 参考、无（xhs 不可用/搜索空）→
    估算。为假或无儿童老人时 crowd_notes=[]、不落盘、不加键。

    耗时打点（深度模式 Task 3）：hotels / weather / xhs / flights（及 food、xhs_detail、
    crowd）各路在池任务内计时，退出时经 events 发 timing 事件（stage=collect.<路>，worker 线程调用
    events）；本地游不发 collect.flights。既有 n3 事件零变化。
    """
    enhancements = enhancements or normal_preset()
    sub_on = enhancements.is_deep  # 采集子步骤进度仅深度模式发（2026-12-28 用户口径：
    # 细节项是深度优势展示；标准模式保持干净 5 步视图，timing 打点两种模式照常）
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
        """池任务包装：worker 线程内给可调用本体计时发 timing，深度模式再发采集子步骤
        进度（node=stage，如 collect.hotels：「进行中」→「完成（x.xs）」；2026-12-28
        深度进度细化——深度专属三路（food/xhs_detail/crowd）从此对用户可见。
        node 带点号前端按 n3 子步骤聚合，旧版前端对未知节点天然忽略；标准模式
        （sub_on=False）不发子步骤事件，保持干净 5 步视图。"""
        start = time.perf_counter()
        ok = True
        try:
            result = fn(*args)
        except BaseException:
            ok = False
            raise
        finally:
            seconds = time.perf_counter() - start
            emit_timing(events, stage, seconds)
            if sub_on:
                events(stage, ("失败" if not ok else "完成") + f"（{seconds:.1f}s）")
        return result

    food: list[dict] = []  # E2：普通模式恒空；food=True 时由池任务回填
    xhs_details: list[dict] = []  # E3：普通模式恒空；xhs_detail=True 时由池任务回填
    crowd: list[dict] = []  # B3：普通/无人群恒空；crowd=True 且有儿童/老人时由池任务回填
    with ThreadPoolExecutor(max_workers=MAX_WORKERS) as pool:
        # 「进行中」先于 submit 发（主线程顺序确定）：若在 submit 后发，极快的路会
        # 抢先发「完成」造成乱序（测试实测抓到过该竞态）。仅深度模式发（sub_on）
        if sub_on:
            events("collect.hotels", "进行中")
        fut_hotels = pool.submit(_timed_task, "collect.hotels", _flyai_or_search, fly_hotels,
                                 (req.destination, req.start_date, check_out),
                                 f"{req.destination} 酒店 推荐 价格", web_fn)
        if sub_on:
            events("collect.weather", "进行中")
        fut_weather = pool.submit(_timed_task, "collect.weather", _run_weather, weather_fn,
                                  req.destination, req.days)
        if sub_on:
            events("collect.xhs", "进行中")
        fut_xhs = pool.submit(_timed_task, "collect.xhs", _run_xhs, xhs_fn,
                              f"{req.destination} 旅游 攻略")
        if not is_local:
            if sub_on:
                events("collect.flights", "进行中")
            fut_flights = pool.submit(_timed_task, "collect.flights", _flyai_or_search, fly_flights,
                                      (req.origin, req.destination, req.start_date),
                                      f"{req.origin} 到 {req.destination} 机票 价格", web_fn)
        if enhancements.food:  # E2：深度模式加美食一路（与 hotels 等同池并行）
            events("collect.food", "进行中")
            fut_food = pool.submit(_timed_task, "collect.food", _collect_food, req, tools, xhs_fn)

        hotels, rel_hotels = fut_hotels.result()
        # 飞猪真实返回的酒店价是掩码串（如「¥2xx」，平台隐藏真实价）→ 非精确报价，
        # 标「实查(区间)」供页面/模型区分（Task 2：仅覆写「实查」，含 "x" 判定）
        if rel_hotels == "实查" and any("x" in str(h.get("price")) for h in hotels):
            rel_hotels = "实查(区间)"
        weather, rel_weather = fut_weather.result()
        xhs_notes, rel_xhs = fut_xhs.result()
        if is_local:
            flights = [{"mode": LOCAL_TRAVEL, "note": LOCAL_TRANSPORT_NOTE}]
            rel_flights = LOCAL_TRAVEL
        else:
            flights, rel_flights = fut_flights.result()
        if enhancements.food:
            food, rel_food = fut_food.result()
        if enhancements.xhs_detail:  # E3：依赖 xhs_notes，须等 collect.xhs 结束后再提交（同池串行小步）
            events("collect.xhs_detail", "进行中")
            xhs_details = pool.submit(_timed_task, "collect.xhs_detail",
                                      _fetch_xhs_details, tools, xhs_notes).result()
        if enhancements.crowd and (req.children or req.elders):  # B3：人群适配（E3 后同池串行小步）
            events("collect.crowd", "进行中")
            crowd, rel_crowd = pool.submit(_timed_task, "collect.crowd",
                                           _collect_crowd, req, tools, xhs_fn).result()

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
    if enhancements.xhs_detail:
        dumps.append(("xhs_details", xhs_details))
        reliability["xhs_detail"] = "参考" if xhs_details else "估算"
    if enhancements.crowd and (req.children or req.elders):
        dumps.append(("crowd", crowd))
        reliability["crowd"] = rel_crowd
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
        xhs_details=xhs_details,
        crowd_notes=crowd,
    )


def _safe_call(fn: Callable | None, *args) -> list[dict]:
    """工具调用兜底：无工具 / 异常 / 空返回一律 → []；只保留 dict 项。"""
    if fn is None:
        return []
    try:
        data = fn(*args)
    except Exception:
        return []
    return [d for d in (data or []) if isinstance(d, dict)]


def collect_entities(dest: str, entities: list[dict], tools: object) -> dict:
    """增量实体采集（深度模式 Task 12）：对评审修订新增的 0-3 个景点/酒店即时采集，
    产出可直接塞进修订 prompt 的资料行；降级不阻塞——任何异常都吞掉，绝不抛。

    poi：flyai search_poi(dest, POI_CATEGORY)（同 dest/类目结果相同，多个 poi 只调一次）
    按规范化名（去括号后缀）取首个命中 → 整条 fact 作 json、等级「实查」；未命中 / 工具
    失败 → web_search「dest name 门票 开放时间」有结果 → 前 3 条作 json、等级「参考」。
    hotel：web_search「dest name 价格」有结果 → 前 3 条、等级「参考」。再失败 → 跳过该
    实体（不写 reliability）。kind 不在 poi/hotel 或名字规范化后为空 → 跳过。

    返回 {"context": str, "reliability": {原名: 等级}}：context 每实体一行
    `- 【景点】原名：{json}` / `- 【酒店】原名：{json}`，按输入顺序以换行符拼接；
    全部跳过 → {"context": "", "reliability": {}}。
    """
    # review → plan → distill → collect 已成依赖链，模块级导入 review 会循环，故调用时再导入
    from .review import normalize_entity_name

    try:
        poi_fn = _resolve(tools, "search_poi", "flyai")
        web_fn = _resolve(tools, "web_search", "search")
        poi_facts: list[dict] | None = None  # 惰性：首个 poi 才调 search_poi，结果供后续 poi 复用
        lines: list[str] = []
        reliability: dict[str, str] = {}
        for entity in entities:
            kind = entity.get("kind")
            name = entity.get("name")
            norm = normalize_entity_name(name)
            if kind not in ("poi", "hotel") or not norm:
                continue
            if kind == "poi":
                if poi_facts is None:
                    poi_facts = _safe_call(poi_fn, dest, POI_CATEGORY)
                fact = next((d for d in poi_facts
                             if normalize_entity_name(d.get("name")) == norm), None)
                if fact is not None:
                    lines.append(f"- 【景点】{name}：{json.dumps(fact, ensure_ascii=False)}")
                    reliability[name] = "实查"
                    continue
                label, query = "景点", f"{dest} {name} 门票 开放时间"
            else:
                label, query = "酒店", f"{dest} {name} 价格"
            results = _safe_call(web_fn, query)
            if results:
                lines.append(f"- 【{label}】{name}：{json.dumps(results[:3], ensure_ascii=False)}")
                reliability[name] = "参考"
        return {"context": "\n".join(lines), "reliability": reliability}
    except Exception:
        return {"context": "", "reliability": {}}

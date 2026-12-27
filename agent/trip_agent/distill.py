"""trip_agent.distill — 研究数据压缩：ResearchBundle → DigestCard 精选卡。

把 N3 采集产物压缩为结构化精选卡（Task 7 prompt 组装消费）：
- weather_summary：一行逐日摘要（"D0 晴 -5~3℃；D1 …"，日编号与页面 dayLabel 同基准 D0 起），
  空数据兜底"暂无天气数据"
- flight_options：前 3 条 {flightNo, depTime, adultPrice}
- hotel_cards：按 score 降序 top 8（同分按 price 升序），投影 {name, price, score}
- poi_cards：bundle.pois + bundle.poi_facts 合并投影 {name, ticket, hours}
- meal_candidates：xhs_notes ∪ food（深度模式 E2 美食路，笔记形状）中 title/content 含"店/餐/吃"的前 5 条 {name: title}
- xhs_takeaways：笔记要点 list[str]，每条截 80 字

token 预算降档（估算 len(text) // 2，中文近似）：超预算按
酒店 8→5、flight 3→2、xhs 10→5、酒店 5→3、xhs 5→3 逐级降，直到达标或到底；
到底仍超则接受到底状态。预算估算按纳入信息量计（takeaways 以未截断原文参与
估算），最终产出统一截 80 字/条。
"""
from __future__ import annotations

from dataclasses import dataclass, field

from .collect import ResearchBundle
from .enhancements import Enhancements, normal_preset
from .models import TripRequest

DEFAULT_TOKEN_BUDGET = 15000
HOTEL_TOP = 8
FLIGHT_TOP = 3
XHS_TOP = 10
TAKEAWAY_MAX_CHARS = 80
MEAL_CLUE_CHARS = ("店", "餐", "吃")
MEAL_MAX = 5
WEATHER_EMPTY = "暂无天气数据"

_DIGEST_STEPS = ("【天气】", "【航班】", "【酒店】", "【景点】", "【餐饮线索】", "【小红书要点】")

# 各节标题对应 ResearchBundle.reliability 的维度名（餐饮线索与小红书要点同源 xhs_notes）
_DIM_FOR_STEP = {
    "【天气】": "weather",
    "【航班】": "flights",
    "【酒店】": "hotels",
    "【景点】": "poi_facts",
    "【餐饮线索】": "xhs_notes",
    "【小红书要点】": "xhs_notes",
}


@dataclass
class DigestCard:
    """N4 精选卡（Task 7 prompt 组装消费）。reliability 逐维度可靠度标注随卡透传。

    weather_daily：逐日数值温度 [{"day", "condition", "high", "low"}]——数值随卡透传，
    供 prompt 逐日温度行与渲染侧 normalize 回填消费。day 从 0 起（到达日 day=0），
    与页面 days[].dayLabel 同基准。
    """

    weather_summary: str
    flight_options: list[dict]
    hotel_cards: list[dict]
    poi_cards: list[dict]
    meal_candidates: list[dict]
    xhs_takeaways: list[str]
    weather_daily: list[dict] = field(default_factory=list)
    reliability: dict[str, str] = field(default_factory=dict)


def _estimate_tokens(text: str) -> int:
    """token 估算：len(text) // 2（中文近似）。"""
    return len(text) // 2


def _num(v) -> bool:
    """数值判定：int/float 且非 bool（None/字符串/布尔均视为缺失）。"""
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _weather_summary(weather: list[dict]) -> str:
    # 日编号与页面 days[].dayLabel 同基准（D0 起，到达日为 D0），避免按编号映射温度错位一天
    parts = []
    for i, day in enumerate(weather):
        if not isinstance(day, dict):
            continue
        cond = str(day.get("condition") or "")
        # 仅当 high/low 均为数值才拼温度区间；任一缺失 → 不输出（绝不出 None）
        rng = (f"{day.get('low')}~{day.get('high')}℃"
               if _num(day.get("low")) and _num(day.get("high")) else "")
        parts.append(" ".join(x for x in (f"D{i}", cond, rng) if x))
    return "；".join(parts) if parts else WEATHER_EMPTY


def _weather_daily(weather: list[dict]) -> list[dict]:
    """逐日温度结构化：[{"day": i, "condition", "high", "low"}]（沿用采集侧原始数值，不字符串化）。

    day 从 0 起（到达日 day=0），与页面 days[].dayLabel（D0 起）同基准；数值与日期
    的对应关系不变（第 1 天仍为 weather[0] 的温度）。
    """
    out: list[dict] = []
    for i, day in enumerate(weather):
        if not isinstance(day, dict):
            continue
        out.append({"day": i, "condition": str(day.get("condition") or ""),
                    "high": day.get("high"), "low": day.get("low")})
    return out


def _daily_temp(d: dict) -> str:
    """单日温度片段：high/low 均为数值 → 'D0 晴 3/-5℃'；任一缺失 → 仅 'D0 晴'（绝不出 None）。

    编号取 d["day"]（D0 起，与页面 dayLabel 同基准）。"""
    cond = str(d.get("condition") or "")
    if _num(d.get("high")) and _num(d.get("low")):
        return " ".join(x for x in (f"D{d.get('day')}", cond,
                                    f"{d.get('high')}/{d.get('low')}℃") if x)
    return " ".join(x for x in (f"D{d.get('day')}", cond) if x)


def _hotel_cards(hotels: list[dict]) -> list[dict]:
    """score 降序、同分 price 升序，投影 {name, price, score}。"""
    items = [h for h in hotels if isinstance(h, dict)]
    items.sort(key=lambda h: (-(h.get("score") if h.get("score") is not None else 0),
                              h.get("price") if h.get("price") is not None else 0))
    return [{"name": h.get("name"), "price": h.get("price"), "score": h.get("score")}
            for h in items]


def _flight_options(flights: list[dict]) -> list[dict]:
    out = []
    for f in flights:
        if not isinstance(f, dict):
            continue
        if f.get("flightNo") is None:  # 无有效航班号（如本地游 {"mode","note"}）→ 跳过，不出空 bullet
            continue
        out.append({"flightNo": f.get("flightNo"), "depTime": f.get("depTime"),
                    "adultPrice": f.get("adultPrice")})
        if len(out) >= FLIGHT_TOP:
            break
    return out


def _poi_cards(bundle: ResearchBundle) -> list[dict]:
    """bundle.pois（每 dict 有 name）与 bundle.poi_facts（key→payload）合并投影。

    投影 ticket/hours；payload 带 booking（预约规则，curated 档案常见）时一并带上，
    供编排层写「需提前预约」类提示——无则不输出该键（保持既有卡片形状）。
    """
    cards: list[dict] = []

    def _card(name: str, primary: dict, fallback: dict) -> dict:
        card = {"name": name,
                "ticket": primary.get("ticket", fallback.get("ticket")),
                "hours": primary.get("hours", fallback.get("hours"))}
        booking = primary.get("booking", fallback.get("booking"))
        if booking:
            card["booking"] = booking
        return card

    seen: set[str] = set()
    for poi in bundle.pois:
        if not isinstance(poi, dict) or not poi.get("name"):
            continue
        name = poi["name"]
        fact = bundle.poi_facts.get(name)
        fact = fact if isinstance(fact, dict) else {}
        cards.append(_card(name, poi, fact))
        seen.add(name)
    for key, payload in bundle.poi_facts.items():
        if key in seen or not isinstance(payload, dict):
            continue
        cards.append(_card(key, payload, {}))
    return cards


def _meal_candidates(notes: list[dict]) -> list[dict]:
    """notes（xhs_notes ∪ food）中 title/content 含餐厅线索字的前 MEAL_MAX 条，{name: title}。"""
    out: list[dict] = []
    for note in notes:
        if not isinstance(note, dict):
            continue
        title = str(note.get("title") or "")
        content = str(note.get("content") or "")
        if any(ch in title or ch in content for ch in MEAL_CLUE_CHARS):
            out.append({"name": title})
            if len(out) >= MEAL_MAX:
                break
    return out


def _takeaways(notes: list[dict]) -> list[str]:
    out: list[str] = []
    for note in notes:
        if not isinstance(note, dict):
            continue
        title = str(note.get("title") or "")
        content = str(note.get("content") or "")
        out.append(f"{title}：{content}" if title else content)
    return out


def _demote(n_hotel: int, n_flight: int, n_xhs: int) -> tuple[int, int, int]:
    """超预算逐级降：酒店 8→5、flight 3→2、xhs 10→5、酒店 5→3、xhs 5→3；到底原样返回。"""
    if n_hotel > 5:
        return 5, n_flight, n_xhs
    if n_flight > 2:
        return n_hotel, 2, n_xhs
    if n_xhs > 5:
        return n_hotel, n_flight, 5
    if n_hotel > 3:
        return 3, n_flight, n_xhs
    if n_xhs > 3:
        return n_hotel, n_flight, 3
    return n_hotel, n_flight, n_xhs


def distill(bundle: ResearchBundle, req: TripRequest,
            token_budget: int = DEFAULT_TOKEN_BUDGET,
            enhancements: Enhancements | None = None) -> DigestCard:
    """ResearchBundle → DigestCard 精选卡（超 token 预算按序降档）。

    enhancements（可选，深度模式 Task 2）：增强项开关，缺省 None → normal_preset()。
    餐点候选 = xhs_notes ∪ bundle.food（E2，Task 5；普通模式 food 为空，逐字不变）。
    本任务对 enhancements 只接受并忽略（appendix 由后续任务实现）。
    """
    enhancements = enhancements or normal_preset()
    hotels = _hotel_cards(bundle.hotels)
    flights = _flight_options(bundle.flights)
    poi_cards = _poi_cards(bundle)
    meals = _meal_candidates(bundle.xhs_notes + bundle.food)  # E2：美食路（笔记形状）并入餐点候选
    takeaways = _takeaways(bundle.xhs_notes)
    reliability = dict(bundle.reliability)  # 逐维度可靠度随卡透传（Task 7 prompt 可引用）

    n_hotel, n_flight, n_xhs = HOTEL_TOP, FLIGHT_TOP, XHS_TOP
    while True:
        card = DigestCard(
            weather_summary=_weather_summary(bundle.weather),
            flight_options=flights[:n_flight],
            hotel_cards=hotels[:n_hotel],
            poi_cards=poi_cards,
            meal_candidates=meals,
            xhs_takeaways=takeaways[:n_xhs],  # 未截断原文参与预算估算
            weather_daily=_weather_daily(bundle.weather),
            reliability=reliability,
        )
        if _estimate_tokens(render_digest_text(card)) <= token_budget:
            break
        demoted = _demote(n_hotel, n_flight, n_xhs)
        if demoted == (n_hotel, n_flight, n_xhs):  # 已到底仍超预算 → 接受
            break
        n_hotel, n_flight, n_xhs = demoted

    card.xhs_takeaways = [t[:TAKEAWAY_MAX_CHARS] for t in card.xhs_takeaways]
    return card


def _section_title(step: str, reliability: dict[str, str]) -> str:
    """节标题拼可靠度标注（实查/实查(缓存) 直接标注；参考/估算附加价格提示）。"""
    rel = reliability.get(_DIM_FOR_STEP[step])
    if not rel:
        return step
    if rel in ("参考", "估算"):
        return f"{step}（可靠度：{rel}，以下价格为{rel}）"
    return f"{step}（可靠度：{rel}）"


def render_digest_text(digest: DigestCard) -> str:
    """DigestCard → 分节纯文本；字段缺失的节输出空（不渲染该节）。"""
    lines: list[str] = []
    if digest.weather_summary:
        lines.append(f"{_section_title(_DIGEST_STEPS[0], digest.reliability)} {digest.weather_summary}")
    if digest.weather_daily:
        lines.append("逐日温度：" + "；".join(_daily_temp(d) for d in digest.weather_daily))
    if digest.flight_options:
        lines.append(_section_title(_DIGEST_STEPS[1], digest.reliability))
        for f in digest.flight_options:
            head = " ".join(str(f[k]) for k in ("flightNo", "depTime") if f.get(k) is not None)
            price = f.get("adultPrice")
            body = f"{head} ¥{price}" if price is not None else head
            lines.append(f"- {body}".rstrip())
    if digest.hotel_cards:
        lines.append(_section_title(_DIGEST_STEPS[2], digest.reliability))
        for h in digest.hotel_cards:
            lines.append(f"- {h.get('name')} ¥{h.get('price')} {h.get('score')}分")
    if digest.poi_cards:
        lines.append(_section_title(_DIGEST_STEPS[3], digest.reliability))
        for p in digest.poi_cards:
            lines.append(f"- {p.get('name')} 门票:{p.get('ticket')} 开放:{p.get('hours')}")
    if digest.meal_candidates:
        lines.append(_section_title(_DIGEST_STEPS[4], digest.reliability))
        for m in digest.meal_candidates:
            lines.append(f"- {m.get('name')}")
    if digest.xhs_takeaways:
        lines.append(_section_title(_DIGEST_STEPS[5], digest.reliability))
        for t in digest.xhs_takeaways:
            lines.append(f"- {t}")
    return "\n".join(lines)

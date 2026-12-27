"""trip_agent.recommend — N2 目的地推荐（降级版：无搜索 key，LLM 常识 + wttr.in 天气）。

接口契约（Task 5 编排消费）：
- recommend_destinations(state, llm, tools) -> CandidateCard
- CandidateCard dataclass：candidates（list[dict]，每项逐字锁定七键
  name / transport_est / rain_days / weather_note / fit_reason / xhs_note /
  season_note）+ reply 文案 + dropped（B5 severe 季节风险剔除候选 [{"name", "reason"}]）

流程（spec §5 N2 降级版 + B4 推荐反推），三次 LLM 调用顺序固定：
- Phase A 候选生成：prompt 携带出发地/出行月份/人群（adults/elders/children）/
  偏好/天数，要求输出 {"candidates": [{name/reason/season_note/season_risk}],
  "dropped": [{"name", "reason"}]}（3-5 个；B5 起 season_risk=severe 机械剔除进
  dropped，全 severe 时取回最轻一个保底 ≥1 候选）；B4 起此前
  先调飞猪 keyword-search 取「{出发地}出发 {days}日游」在售商品标题（前 10 条）
  注入市场参考块（带边界句，防幻觉归因）——LLM 从真实在售目的地里选
- Phase B2 天气：ThreadPoolExecutor(max_workers=4) 并行查各候选未来 days 天
  天气；rain_days 统计 condition 含 rain/drizzle/thunder/showers（大小写不
  敏感）的天数；wttr.in 实际仅返回 ~3 天预报，weather_note 注明实际覆盖
  天数（如"天气覆盖未来 3 天"）+ 均温；天气空/失败 → rain_days=None、
  weather_note="天气数据暂不可用"
- Phase B 交通估算：走 LLM 常识，prompt 附候选清单 + budget，输出
  {"estimates": [{"name", "transport_est"}]}（transport_est 文本如
  "直飞约2.5h ≈¥900/人"）
- Phase C 对比文案：prompt 附候选 + 天气 + 交通数据，输出
  {"reply": "...", "candidates": [{"name", "fit_reason", "xhs_note"}]}；
  B4 起候选 ≥2 时先调小红书 search_notes 搜「名1 名2 {月份} 旅游 推荐」
  （limit 5）注入舆情参考块（带边界句），输出 xhs_note 一句讨论印证

外部调用限额（B4）：整个推荐流程 ≤2 次——Phase A 前 1 次飞猪、Phase C 前
1 次小红书（且仅候选 ≥2 时）。工具缺失/异常/None 一律静默降级为 []，
prompt 恢复无证据块基线形态（零行为变化护栏见 test_b4_no_tools_prompt_unchanged）。

candidate 七键缺一必须补默认（防 KeyError 穿透到下游）：name 缺失的候选
项直接丢弃；transport_est / fit_reason / xhs_note / season_note 缺失补 ""；
rain_days / weather_note 按天气规则取值。测试模式：LLM._chat 实例属性覆盖（LLM_with）
+ FakeTools 鸭子类型传入，全程不真实外呼。
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Callable

from .llm import LLM
from .requirement import RequirementState
from .tools import Tools

# 降雨判定关键词：condition 小写后包含任一即计为雨天。
# 中文词覆盖 Open-Meteo 主路径（小雨/中雨/大雨/毛毛雨/冻雨→「雨」，雷阵雨→「雷」）；
# 英文词兼容 wttr.in 兜底（rain/drizzle/thunder/showers）。
RAIN_KEYWORDS = ("rain", "drizzle", "thunder", "showers", "雨", "雷")
WEATHER_UNAVAILABLE = "天气数据暂不可用"
MAX_CANDIDATES = 5  # Phase A 上限（prompt 要求 3-5 个，超出的机械截断）
SEASON_RISKS = ("none", "minor", "severe")  # season_risk 白名单（其它值容错为 none）
WEATHER_WORKERS = 4

RECOMMEND_SYSTEM = (
    "你是资深旅行规划师，负责推荐目的地并对比给出建议。"
    "只输出一个 JSON 对象，不要输出任何其它内容。"
)

PHASE_A_INSTRUCTION = (
    '请推荐 3-5 个适合的目的地，并结合出行月份评估各候选的季节适配度'
    '（不适合的放入 dropped）。只输出 JSON：'
    '{"candidates": [{"name": "目的地名", "reason": "推荐理由", '
    '"season_note": "一句话季节提示", "season_risk": "none|minor|severe"}], '
    '"dropped": [{"name": "不适合的目的地", "reason": "排除理由"}]}'
)
PHASE_B_INSTRUCTION = (
    '请基于常识估算从出发地到各候选地的交通方式、耗时与人均费用。只输出 JSON：'
    '{"estimates": [{"name": "目的地名", "transport_est": "如：直飞约2.5h ≈¥900/人"}]}'
)
PHASE_C_INSTRUCTION = (
    '请结合天气与交通数据对比各候选，给出推荐排序与面向用户的文案（含排序理由）。'
    '只输出 JSON：{"reply": "推荐文案", '
    '"candidates": [{"name": "目的地名", "fit_reason": "适配/排序理由", '
    '"xhs_note": "一句话（有参考块时为其讨论印证，否则为一句口碑/适配评语）"}]}'
)


@dataclass
class CandidateCard:
    """N2 推荐卡：候选七键列表 + 对比 reply 文案 + severe 剔除候选（B5）。"""

    candidates: list[dict]
    reply: str
    dropped: list[dict] = field(default_factory=list)  # [{"name", "reason"}]，无 season_risk 键


def _month_text(start_date: str | None) -> str:
    """start_date → 出行月份（"2026-12-26" → "2026-12"）；无法解析原样返回。"""
    if start_date and len(start_date) >= 7:
        return start_date[:7]
    return start_date or "未提供"


def _month_label(start_date: str | None) -> str:
    """start_date → 中文月份标签（"2026-12-26" → "12月"，去 0 前缀）；
    缺省/无法解析 → "近期"。B4 小红书查询词用。"""
    if isinstance(start_date, str) and len(start_date) >= 7 and start_date[5:7].isdigit():
        return f"{int(start_date[5:7])}月"
    return "近期"


def _party_text(state: RequirementState) -> str:
    """出行人群描述（成人/儿童/老人），全空返回"未提供"。"""
    parts = []
    if state.adults:
        parts.append(f"成人 {state.adults} 人")
    if state.children:
        parts.append(f"儿童 {state.children} 人")
    if state.elders:
        parts.append(f"老人 {state.elders} 人")
    return "、".join(parts) or "未提供"


def _phase_a_user(state: RequirementState, market_titles: list[str] | None = None) -> str:
    prefs = "、".join(state.preferences) if state.preferences else "无特别偏好"
    prompt = (
        "【用户需求】\n"
        f"- 出发地：{state.origin or '未提供'}\n"
        f"- 出行月份：{_month_text(state.start_date)}\n"
        f"- 出行人群：{_party_text(state)}\n"
        f"- 偏好：{prefs}\n"
        f"- 行程天数：{state.days if state.days is not None else '未提供'} 天\n"
        f"- 目的地：由你推荐\n\n{PHASE_A_INSTRUCTION}"
    )
    if market_titles:  # B4：飞猪在售线路标题注入（边界句防幻觉归因）
        prompt += (
            "\n\n【市场在售线路（参考）】\n"
            "以下为平台在售商品标题，仅作候选参考，不代表本服务推荐：\n"
            + "\n".join(f"- {title}" for title in market_titles)
        )
    return prompt


def _phase_b_user(names: list[str], state: RequirementState) -> str:
    budget = f"{state.budget} 元" if state.budget is not None else "未提供"
    return (
        f"出发地：{state.origin or '未提供'}\n"
        f"预算：{budget}\n"
        f"候选目的地：{'、'.join(names)}\n\n{PHASE_B_INSTRUCTION}"
    )


def _phase_c_user(rows: list[dict], xhs_titles: list[str] | None = None) -> str:
    prompt = (
        "【候选对比数据】\n"
        f"{rows}\n\n{PHASE_C_INSTRUCTION}"
    )
    if xhs_titles:  # B4：小红书近期讨论标题注入（边界句防幻觉归因）
        prompt += (
            "\n\n【小红书近期讨论（参考）】\n"
            "以下为小红书近期笔记标题，仅作舆情参考：\n"
            + "\n".join(f"- {title}" for title in xhs_titles)
        )
    return prompt


def _fetch_forecast(tools: Tools, city: str, days: int) -> list[dict]:
    """单候选天气：优先 tools.weather.get_forecast（真实 Tools 聚合形态），
    兼容测试 FakeTools 顶层 get_forecast（无 weather 属性回退自身，鸭子类型）；
    失败/非 list 一律归一为 []（与 WeatherClient 失败语义一致）。"""
    try:
        client = getattr(tools, "weather", tools)
        forecast = client.get_forecast(city, days)
    except Exception:
        return []
    return forecast if isinstance(forecast, list) else []


def _fetch_all_forecasts(tools: Tools, names: list[str], days: int) -> dict[str, list[dict]]:
    """Phase B2：并行查询各候选天气（max_workers=4）。"""
    with ThreadPoolExecutor(max_workers=WEATHER_WORKERS) as pool:
        futures = [(name, pool.submit(_fetch_forecast, tools, name, days)) for name in names]
        return {name: future.result() for name, future in futures}


def _rain_days_of(forecast: list[dict]) -> int:
    """统计 condition 含 rain/drizzle/thunder/showers（大小写不敏感）的天数。"""
    count = 0
    for day in forecast:
        condition = day.get("condition") if isinstance(day, dict) else None
        if isinstance(condition, str) and any(kw in condition.lower() for kw in RAIN_KEYWORDS):
            count += 1
    return count


def _weather_of(forecast: list[dict]) -> tuple[int | None, str]:
    """天气 → (rain_days, weather_note)；空/失败 → (None, "天气数据暂不可用")。

    成功时 weather_note 注明实际覆盖天数（wttr.in 仅 ~3 天预报，覆盖天数
    可能少于行程天数，必须让用户可感知），并附均温（high/low 全量均值）。
    """
    if not forecast:
        return None, WEATHER_UNAVAILABLE
    note = f"天气覆盖未来 {len(forecast)} 天"
    temps: list[float] = []
    for day in forecast:
        if not isinstance(day, dict):
            continue
        for key in ("high", "low"):
            try:
                temps.append(float(day[key]))
            except (KeyError, TypeError, ValueError):
                pass
    if temps:
        note += f"，均温 {round(sum(temps) / len(temps))}℃"
    return _rain_days_of(forecast), note


def _name_map(data: dict, list_key: str, value_key: str) -> dict[str, str]:
    """LLM 输出的 [{"name", value_key}] → {name: value}；name 空/非 dict 项忽略。"""
    mapping: dict[str, str] = {}
    items = data.get(list_key) if isinstance(data, dict) else None
    for item in items or []:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name", "")).strip()
        if name:
            mapping[name] = str(item.get(value_key) or "")
    return mapping


def _pick_candidates(phase_a: dict) -> tuple[list[dict], list[dict]]:
    """B5 Phase A 解析：候选（name 缺失丢弃、重复名去重、超 MAX_CANDIDATES 截断）
    + season_risk=severe 机械剔除进 dropped；剔除后 picked 为空且 dropped 非空
    → 取回 dropped 里 season_risk 最轻的一个（并列取原序首，稳定可测）保底，
    保证至少 1 个候选。

    返回 (picked, dropped)：
    - picked 项 {"name", "reason", "season_note", "season_risk"}（note 缺省 ""，
      risk 缺省/不在白名单 → "none"）
    - dropped 项 {"name", "reason"}（note 非空时 reason 组合「（季节提示：note）」）
    """
    raw = phase_a.get("candidates") if isinstance(phase_a, dict) else None
    items: list[dict] = []
    seen: set[str] = set()
    for item in raw or []:
        name = str(item.get("name", "")).strip() if isinstance(item, dict) else ""
        if not name or name in seen:
            continue
        seen.add(name)
        reason = item.get("reason")
        note = item.get("season_note")
        risk = item.get("season_risk")
        items.append({
            "name": name,
            "reason": str(reason) if reason is not None else "",
            "season_note": str(note) if note is not None else "",
            "season_risk": risk if risk in SEASON_RISKS else "none",  # 无效值容错
        })
    kept: list[dict] = []   # 非 severe 候选（结构化 picked 项）
    severe: list[dict] = []  # severe 候选（待进 dropped；保底取回时从中移除）
    for item in items:
        (severe if item["season_risk"] == "severe" else kept).append(item)
    if not kept and severe:  # 保底：剔除后为空 → 取回最轻者（并列取原序首）
        idx = min(range(len(severe)),
                  key=lambda i: SEASON_RISKS.index(severe[i]["season_risk"]))
        kept = [severe.pop(idx)]
    dropped: list[dict] = []
    for item in severe:
        reason = item["reason"]
        if item["season_note"]:
            reason = f"{reason}（季节提示：{item['season_note']}）"
        dropped.append({"name": item["name"], "reason": reason})
    return kept[:MAX_CANDIDATES], dropped


def _resolve(tools: object, name: str, *clients: str) -> Callable | None:
    """按名字解析工具方法：顶层直挂优先，其次 tools.<client>.<name>；都没有 → None。
    （与 collect.py 同款风格：兼容测试 FakeTools 顶层形态与真实 Tools 聚合形态。）"""
    fn = getattr(tools, name, None)
    if callable(fn):
        return fn
    for client in clients:
        obj = getattr(tools, client, None)
        fn = getattr(obj, name, None) if obj is not None else None
        if callable(fn):
            return fn
    return None


def _flyai_titles(tools: object, state: RequirementState) -> list[str]:
    """B4 前置证据：飞猪 keyword-search「{出发地}出发 {days}日游」在售商品标题
    （前 10 条，取每条 info.title）；无出发地 → 「{days}日游 热门目的地」。
    工具缺失/异常/None → []（静默降级，prompt 恢复基线形态）。"""
    fn = _resolve(tools, "keyword_search", "flyai")
    if fn is None:
        return []
    if state.days is None:  # days 未定 →「None日游」查询无意义，跳过外呼（静默降级）
        return []
    query = (f"{state.origin}出发 {state.days}日游" if state.origin
             else f"{state.days}日游 热门目的地")
    try:
        items = fn(query)
    except Exception:
        return []
    titles: list[str] = []
    for item in items or []:
        info = item.get("info") if isinstance(item, dict) else None
        title = info.get("title") if isinstance(info, dict) else None
        if isinstance(title, str) and title:  # 非 dict / 缺失 / 空串跳过
            titles.append(title)
            if len(titles) >= 10:
                break
    return titles


def _xhs_titles(tools: object, names: list[str], state: RequirementState) -> list[str]:
    """B4 验证证据：小红书搜「名1 名2 {月份} 旅游 推荐」（limit 5）取每条 title
    （非空 str）。工具缺失/异常/None → []（静默降级）。调用方须保证 len(names)≥2。"""
    fn = _resolve(tools, "search_notes", "xhs")
    if fn is None:
        return []
    query = f"{names[0]} {names[1]} {_month_label(state.start_date)} 旅游 推荐"
    try:
        notes = fn(query)  # XhsClient.search_notes 默认 limit=5
    except Exception:
        return []
    return [note["title"] for note in notes or []
            if isinstance(note, dict) and isinstance(note.get("title"), str) and note["title"]]


def recommend_destinations(state: RequirementState, llm: LLM, tools: Tools) -> CandidateCard:
    """N2 目的地推荐：Phase A 候选 → Phase B2 并行天气 → Phase B 交通 → Phase C 文案。
    B4：Phase A 前飞猪反推在售线路（1 次外呼）；候选 ≥2 时 Phase C 前小红书验证
    （1 次外呼）；全程外部调用 ≤2 次。"""
    # ---- Phase A：候选生成（name 缺失丢弃/重复去重/超 5 截断；B5 severe 机械剔除）----
    # 先取飞猪在售标题作市场参考
    market_titles = _flyai_titles(tools, state)
    phase_a = llm.complete_json(RECOMMEND_SYSTEM, _phase_a_user(state, market_titles))
    picked, dropped = _pick_candidates(phase_a)  # 项为结构化 dict（name/reason/season_note/season_risk）
    names = [item["name"] for item in picked]

    # ---- Phase B2：并行天气 ----
    forecasts = _fetch_all_forecasts(tools, names, state.days or 0)

    # ---- Phase B：交通估算（LLM 常识） ----
    phase_b = llm.complete_json(RECOMMEND_SYSTEM, _phase_b_user(names, state))
    est_map = _name_map(phase_b, "estimates", "transport_est")

    # ---- Phase C：对比文案 ----
    rows = []
    for item in picked:
        rain_days, weather_note = _weather_of(forecasts.get(item["name"], []))
        rows.append({
            "name": item["name"],
            "reason": item["reason"],
            "season_note": item["season_note"],  # B5：季节提示随对比数据入 Phase C
            "rain_days": rain_days,
            "weather_note": weather_note,
            "transport_est": est_map.get(item["name"], ""),
        })
    # ---- Phase C：对比文案；候选 ≥2 时先取小红书近期讨论标题作舆情参考（第 2 次外呼） ----
    xhs_titles = _xhs_titles(tools, names[:2], state) if len(names) >= 2 else []
    phase_c = llm.complete_json(RECOMMEND_SYSTEM, _phase_c_user(rows, xhs_titles))
    reply = str(phase_c.get("reply") or "") if isinstance(phase_c, dict) else ""
    fit_map = _name_map(phase_c, "candidates", "fit_reason")
    note_map = _name_map(phase_c, "candidates", "xhs_note")  # B4：讨论印证复用同款 map

    # ---- 组装六键候选卡（缺一补默认，防 KeyError 穿透） ----
    candidates = [
        {
            "name": row["name"],
            "transport_est": row["transport_est"],
            "rain_days": row["rain_days"],
            "weather_note": row["weather_note"],
            "fit_reason": fit_map.get(row["name"], ""),
            "xhs_note": note_map.get(row["name"], ""),
            "season_note": row["season_note"],  # B5：候选卡携带季节提示（缺省 ""）
        }
        for row in rows
    ]
    return CandidateCard(candidates=candidates, reply=reply, dropped=dropped)

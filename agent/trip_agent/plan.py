"""trip_agent.plan — N4 行程编排：DigestCard + TripRequest → LLM 编排 → 校验重试循环。

接口契约（Task 10 管线消费）：
- build_itinerary(req, digest, llm, max_retries=2) -> dict：校验通过返回 tripData；
  重试耗尽抛 ItineraryError（携带最后一次 issues 与尝试次数）
- ORCHESTRATION_SYSTEM：编排 system prompt（内嵌 travel-planner skill 第四/五步规则 +
  【输出结构（严格遵守）】schema 段；schema 声明的键与 assets/generate.normalize 的
  容忍面一致——只列 normalize 会保留/消费的键，不含会被 _canonicalize_budget 剥离的 budget 键）

attempt 上限 = 1 + max_retries（默认共 3 次）。每轮：complete_json → 顶层
isinstance dict 检查（非 dict 视为解析失败，计入重试）→ 最小 tripData 形状门
（days 非空数组 + budget/hotels/tips/weather 顶层键不得缺失；validate_trip
对缺键 dict 不报错，故消费侧兜底；weather 非 dict / budget 无带 items 的
五分类键 / hotels 项缺 name 亦在此拦截——run8/10/11 冒烟崩溃形态）→
budget 溢出分类机械归一（五分类之外含 items 的键并入 other，金额无损；
run12 死锁形态：normalize 求和域=所有含 items 键 vs validate 仅五分类，
不归一则 total 两道防线互斥、重试注定全败）与杂音键剥离（budget 顶层
凡非五分类且非 total/perPerson 的键，除溢出分类外一律删除——run15 形态：
字符串杂音键 currency/note 直达渲染层崩 renderBudget、tips 中断）→
normalize 机械修正（budget
subtotal/total/perPerson 重算与 dayLabel 归一是确定性计算，warnings 忽略，
不消耗 LLM 重试；budget 非 dict 时跳过，留给 validate 报 STRUCTURE 走重试）→
人数机械修正（_reconcile_party：用 req 的 adults/children/elders 覆盖 LLM
自由生成的顶层人数，travelers 规范化为中文人数串——须先于 normalize，
使人均分母用修正后的总人数）→
hotels 字符串展示字段机械兜底（F1：
highlights/area/rating 缺失/None 补 ""，页面 JS 对空串安全，同样不消耗
重试；name 不兜底，缺了由形状门拦截）→ validate_trip 只把关机械修不了的
issue（TIME_ORDER/DAY_REF_IN_TEXT/WEATHER_ICON/MEAL_FIELDS/
TICKETS_ACTIVITY_MISMATCH/STRUCTURE；expected_party=req 三人数，期望值经
参数传入不写进 tripData）→ issues 为空返回，非空拼进下一轮
user prompt。
LLMParseError 捕获后同样作为一轮失败继续重试；LLMError 直接上抛（放弃）。
"""
from __future__ import annotations

import json
from dataclasses import asdict

from .assets.generate import normalize
from .distill import DigestCard, render_digest_text
from .llm import LLM, LLMParseError
from .models import TripRequest
from .validate import Issue, validate_trip

STRUCTURE_ISSUE_TYPE = "STRUCTURE"  # 结构类 issue_type（validate 侧同名常量语义一致）
# budget 五分类键（与 validate._BUDGET_CATS 口径一致，双实现不互相 import 私有名；
# 也是归一后的合法键集合——五分类之外的含 items 键由 _canonicalize_budget 并入 other）
BUDGET_CATS = ("transport", "accommodation", "food", "tickets", "other")
# hotels 字符串展示字段：页面 JS 对其调 .split() 等方法，undefined 会崩渲染（run10/11）
_HOTEL_STRING_FIELDS = ("highlights", "area", "rating")

ORCHESTRATION_SYSTEM = """你是资深旅行编排师（tour operator）。根据研究精选卡与用户行程请求，产出完整可校验的 tripData JSON。必须遵守：

【路线串联】
- 地理聚类：相近景点安排在同一天，减少折返通勤
- 节奏交替：暴走日之后安排休闲日，强度错开
- 就近用餐：每餐安排在当日活动片区附近
- 弹性时间：每天留缓冲，不排满
- 到达日轻松：第一天只安排入住与酒店周边，不排远途景点
- 机上/列车餐不作为活动或 meal 写入 tripData

【特殊人群适配】
- 婴幼儿同行：每日最多 2 个景点；保留午睡，13:00-15:00 不排活动或只安排车程
- 老人同行：每日步行 <1.5 万步；避免海拔 >3000m 的地点；安排午休

【tripData JSON 结构】
顶层字段：title、dateRange、travelers、adults、generationDate、weather、days、hotels、budget、tips
- travelers：人类可读人数串（如"2 成人 1 儿童"），须与用户请求人数一致
- adults/children/elders：题述人数（整数），须与用户请求一致（儿童=children、老人=elders）
- days[]：date、weekday、dayLabel（从 D0 开始按序编号，到达日为 D0）、theme、weather、activities[]
- days[].weather：{"icon": "<图标>", "high": <int>, "low": <int>}；high/low 必须为摄氏整数，取自精选卡「逐日温度」行，不得省略或写 null
- activities[]：time（HH:MM）、name、duration、cost、transport、note；餐点活动须含 meal{name, cuisine, perPerson, recommended, location}
- 同一天 activities 按 time 升序排列

【预算规则】（合计一律由分项重算，禁止手填）
- 各分类 subtotal = items 求和；budget.total = 各分类 subtotal 求和；budget.perPerson = total ÷ 总人数（adults+children+elders）
- tickets 一景点一条，与对应非餐 activity 的 cost 一致
- 可靠度标注：官方实查价格不加标注；参考价加 ~；估算价加 ≈（标在 note 或 price 相关文本）

【格式约定】
- weather.icon 只能取：sunny / cloudy / overcast / rainy / stormy / snowy / partlyCloudy
- 正文禁止出现日编号（D3、Day 3 之类），引用某天一律写具体日期（MM/DD）；日编号只出现在 dayLabel

【输出结构（严格遵守）】
顶层必填键（缺一即视为无效输出）：title(str)、dateRange(str)、travelers(str)、adults(int)、children(int)、elders(int)、generationDate(str)、weather(obj)、days(arr)、hotels(arr)、budget(obj)、tips(arr[str])
- weather：{summary(str), avgHigh(int℃), avgLow(int℃), rainfall(str), clothing(str), tips(str)}
- days[i]：{date("MM/DD"), weekday(str), dayLabel(str), theme(str), weather(obj), activities(arr)}
- days[i].weather：{icon(见【格式约定】枚举), high(int℃), low(int℃)}
- days[i].activities[j]：{time("HH:MM"), name(str), duration(str), cost(num), transport(str), note(str)}
- 餐点活动在 activities[j] 内追加 meal：{name(str), cuisine(str), perPerson(num), recommended(str), location(str)}
- hotels[i]：{name(str), area(str), pricePerNight(num), highlights(str), rating(str)}
- budget：{transport, accommodation, food, tickets, other} 五分类（每类 {items:[{name(str), cost(num)}], subtotal(num)}）＋ total(num) ＋ perPerson(num)；除五分类与 total/perPerson 外不得新增任何 budget 顶层键
- tips[i]：str"""


class ItineraryError(Exception):
    """重试耗尽仍未产出通过校验的 tripData。"""

    def __init__(self, issues: list[Issue], attempts: int, detail: str = ""):
        self.issues = list(issues or [])
        self.attempts = attempts
        self.detail = detail
        msg = f"行程编排失败：共尝试 {attempts} 次，tripData 仍未通过校验"
        if self.issues:
            head = "；".join(f"[{i.issue_type}] {i.path}：{i.fix_hint}"
                             for i in self.issues[:5])
            msg += f" — 最后校验问题：{head}"
        if detail:
            msg += f" — {detail}"
        super().__init__(msg)


class TranslateError(Exception):
    """英文版翻译重试耗尽仍未产出通过校验的 tripData（携带最后一次 issues）。"""

    def __init__(self, issues: list[Issue], detail: str = ""):
        self.issues = list(issues or [])
        self.detail = detail
        msg = "英文版行程翻译失败：tripData 未通过校验"
        if self.issues:
            head = "；".join(f"[{i.issue_type}] {i.path}：{i.fix_hint}"
                             for i in self.issues[:5])
            msg += f" — 最后校验问题：{head}"
        if detail:
            msg += f" — {detail}"
        super().__init__(msg)


TRANSLATE_SYSTEM = """你是专业旅游行程翻译器。把中文 tripData JSON 完整翻译为英文版。必须遵守：

【结构与数值严格不变】
- cost/price/pricePerNight/perPerson/subtotal/total/adults/days 数组长度/date/dayLabel/weather.icon 一律原样保留，禁止改动

【文案字段全译为英文】
- title、travelers（人数串译为英文，如 "2 adults, 1 child"）、weather.summary、weather.clothing、weather.tips、weather.rainfall
- days[].theme、activities[].name、duration、transport、note
- meal.name、meal.cuisine、meal.recommended、meal.location
- hotels[].name、area、highlights；budget 各分类 items[].name；tips[]
- weekday 译为英文星期（周五 → Fri）

【翻译规范】
- 地名用通行英文名（故宫 → Forbidden City、天坛 → Temple of Heaven），无通行名用拼音
- 餐厅/酒店名英译后保留中文括注，如 "Nanmen Shuanrou 南门涮肉"（方便外籍用户导航出示）
- 正文引用日期一律写 Dec 22 式英文日期，禁止 Day 3 / D3 编号（dayLabel 的 D0 格式保留）
- 只输出英文 tripData JSON，不要输出任何解释"""


def _render_insights(insights: list[dict] | None) -> str:
    """偏好规则段落：非空规则渲染「【旅行偏好规则】」块，空列表整段省略（不留空标题）。"""
    if not insights:
        return ""
    lines = ["【旅行偏好规则】"]
    for rule in insights:
        lines.append(f"- {rule.get('text', '')}（来源：{rule.get('dest', '')}）")
    return "\n".join(lines)


def _base_user_prompt(req: TripRequest, digest: DigestCard,
                      insights: list[dict] | None = None) -> str:
    rules = _render_insights(insights)
    rules_block = f"\n\n{rules}" if rules else ""
    return (
        f"{render_digest_text(digest)}\n\n"
        f"【用户行程请求】{json.dumps(asdict(req), ensure_ascii=False)}"
        f"{rules_block}\n\n"
        "请综合以上研究精选卡与用户请求编排行程：只输出一个 JSON 对象，即完整 tripData。"
        "精选卡各节已标注可靠度（实查/实查(缓存)/参考/估算）。"
        "预算中价格标注规则按此执行：实查不加标记、参考价后加~、估算加≈。"
    )


def _retry_suffix(issues: list[Issue]) -> str:
    lines = ["上一版存在以下问题，请逐条修复后输出完整 tripData："]
    for idx, iss in enumerate(issues, 1):
        lines.append(f"{idx}. [{iss.issue_type}] {iss.path}：{iss.message}"
                     f"（修复提示：{iss.fix_hint}）")
    return "\n" + "\n".join(lines)


def _structure_issues(data: dict) -> list[Issue]:
    """最小 tripData 形状门：validate_trip 对缺顶层键的 dict 不报错，消费侧兜底。

    days 须为非空数组；budget/hotels/tips/weather 四个 ORCHESTRATION_SYSTEM
    已承诺的顶层键不得缺失（hotels/tips 允许空列表，budget 允许 None）。
    终审修复波 2 补三条语义结构门（normalize 不动 hotels/weather/budget 结构，
    故此门先于 normalize 跑不影响判定）：
    - weather 存在则须为 dict（run8 list 形态崩 markdown 渲染）
    - budget 为 dict 时须至少一个五分类键含 items（run8/10/11 无分类键形态
      令分类 lint 与 normalize 预算重算空转）
    - hotels 各项须含 name（身份字段，机械兜底不补，必须由 LLM 重修）
    F3 注（超出本波裁决范围）：weather 为 dict 时内部键（summary/avgHigh/
    avgLow/clothing/tips 等）缺失不在此拦截，内部键残缺只影响页面天气节内容。
    """
    issues: list[Issue] = []
    days = data.get("days")
    if not isinstance(days, list) or not days:
        issues.append(Issue(
            STRUCTURE_ISSUE_TYPE, "days",
            "tripData 结构不符：缺少非空 days 逐日行程数组",
            "顶层补齐 days 数组；每天含 date/weekday/dayLabel(D0 起)/theme/weather.icon/activities",
        ))
    hints = {
        "budget": "budget 对象（含 transport/accommodation/food/tickets/other 分类与 total/perPerson）",
        "hotels": "hotels 数组（可为空列表，但不能缺失）",
        "tips": "tips 数组（可为空列表，但不能缺失）",
        "weather": "weather 对象（行程级天气概况）",
    }
    for key, hint in hints.items():
        if key not in data:
            issues.append(Issue(
                STRUCTURE_ISSUE_TYPE, key,
                f"tripData 结构不符：缺少顶层字段 {key}",
                f"顶层补齐 {key}：{hint}",
            ))
    weather = data.get("weather")
    if weather is not None and not isinstance(weather, dict):
        issues.append(Issue(
            STRUCTURE_ISSUE_TYPE, "weather",
            f"tripData 结构不符：weather 须为对象，当前为 {type(weather).__name__}",
            "顶层 weather 改为 JSON 对象，含 summary/avgHigh/avgLow/clothing/tips 字段",
        ))
    budget = data.get("budget")
    if isinstance(budget, dict) and not any(
            isinstance(budget.get(cat), dict) and "items" in budget[cat]
            for cat in BUDGET_CATS):
        issues.append(Issue(
            STRUCTURE_ISSUE_TYPE, "budget",
            "tripData 结构不符：budget 缺少任何带 items 的分类键"
            "（transport/accommodation/food/tickets/other 五分类全部缺失或形态不符）",
            "顶层 budget 改为 JSON 对象：含 transport/accommodation/food/tickets/other"
            " 五个分类键，每个分类为对象且含 items 数组（项含 name/cost），另含 total/perPerson",
        ))
    hotels = data.get("hotels")
    if isinstance(hotels, list):
        for idx, hotel in enumerate(hotels):
            if not isinstance(hotel, dict) or hotel.get("name") is None:
                issues.append(Issue(
                    STRUCTURE_ISSUE_TYPE, f"hotels[{idx}]",
                    f"tripData 结构不符：hotels[{idx}] 缺少 name（酒店身份字段）",
                    "每个酒店必须有 name 字段；补齐缺失的酒店名称后再输出",
                ))
    return issues


def _fill_hotel_string_defaults(data: dict) -> None:
    """F1 机械兜底（终审修复波 2）：hotels 各项字符串展示字段缺失/None 补 ""。

    run10/11 冒烟崩溃源：页面 JS renderHotels 对 h.highlights 调 .split()，
    字段 undefined 即崩渲染 → verify.passed=False。highlights/area/rating 为
    纯展示字符串，空串安全；name 是身份字段不兜底（由 _structure_issues 报
    STRUCTURE 走 LLM 重试）。与 normalize 同理属确定性修正，不消耗重试。
    """
    hotels = data.get("hotels")
    if not isinstance(hotels, list):
        return
    for hotel in hotels:
        if isinstance(hotel, dict):
            for key in _HOTEL_STRING_FIELDS:
                if hotel.get(key) is None:
                    hotel[key] = ""


def _canonicalize_budget(data: dict) -> None:
    """把 budget 机械归一：溢出分类并入 other（金额无损），杂音键直接剥离。

    run12 死锁形态：LLM 在五分类外多输出含 items 的第六分类键——normalize
    求和域为所有含 items 键（assets/generate.py）而 validate 求和域仅五分类
    （validate.py），total 被覆盖为六分类之和后 validate 期望五分类之和，
    fix_hint 又不告知第六分类存在 → LLM 照改也会被下一轮 normalize 覆盖回去，
    重试数学上注定全败。本函数在 normalize 前把溢出分类 items 并入 other、
    删除多余键，使两道防线同域；不手算 subtotal，由后续 normalize 统一重算。
    run15 崩溃形态：budget 顶层混入字符串杂音键（currency/note）——
    template.html renderBudget 对 Object.entries(budget) 动态遍历只排除
    total/perPerson，字符串键取 data.subtotal 得 undefined，调
    .toLocaleString() 即 TypeError → renderTips 不执行 → tips 0/5 →
    verify.passed=False。故凡非五分类且非 total/perPerson 的键一律处置：
    dict 且含 items 的并入 other（金额无损），其余任何形态（字符串、list、
    None 等）直接剥离。budget 非 dict 直接返回（结构门/validate 另行报
    STRUCTURE 走重试）。
    """
    budget = data.get("budget")
    if not isinstance(budget, dict):
        return
    extra: list[str] = []
    noise: list[str] = []
    for key, blk in budget.items():
        if key in BUDGET_CATS or key in ("total", "perPerson"):
            continue  # 合法键不处置（分类 + 求和三数，剥离会破坏预算自洽）
        if isinstance(blk, dict) and isinstance(blk.get("items"), list):
            extra.append(key)   # 溢出分类：items 并入 other，金额无损
        else:
            noise.append(key)   # 其余一切形态（字符串/list/None…）：剥离
    if extra:
        other = budget.get("other")
        if not isinstance(other, dict):  # 不存在或形态不符均重建
            other = {"items": [], "subtotal": 0}
            budget["other"] = other
        if not isinstance(other.get("items"), list):
            other["items"] = []
        for key in extra:
            other["items"].extend(budget.pop(key)["items"])
    for key in noise:
        budget.pop(key)


def _format_travelers(adults: int, children: int, elders: int) -> str:
    """人类可读中文人数串：数量为 0 的类别不出现；全为 0 回退 "0 人"。

    与 render/markdown.py._party_text 的拼装口径一致（三处口径统一）。
    """
    parts: list[str] = []
    if adults:
        parts.append(f"{adults} 成人")
    if children:
        parts.append(f"{children} 儿童")
    if elders:
        parts.append(f"{elders} 老人")
    return " ".join(parts) if parts else "0 人"


def _reconcile_party(data: dict, req: TripRequest) -> None:
    """人数机械修正（权威覆盖，M2b Task 6）：消灭「用户说 2 人、产物写 1 人」。

    出行人数以需求状态为唯一权威，绝不信任 LLM 自由生成的 adults/travelers
    （LLM 可能照抄样例写 adults=1）。用 req 的 adults/children/elders 覆盖 tripData
    顶层同名字段，并把 travelers 规范化为人类可读中文串；覆盖后 markdown 人数行 /
    HTML hero / 人均预算分母三处口径随之一致。与 _canonicalize_budget /
    _fill_hotel_string_defaults 同层：确定性修正，在 validate 之前原地修复
    （须先于 normalize，使人均分母用修正后的总人数），不消耗 LLM 重试。
    """
    data["adults"] = req.adults
    data["children"] = req.children
    data["elders"] = req.elders
    data["travelers"] = _format_travelers(req.adults, req.children, req.elders)


def build_itinerary(req: TripRequest, digest: DigestCard, llm: LLM,
                    max_retries: int = 2, *,
                    insights: list[dict] | None = None) -> dict:
    """LLM 编排行程 → normalize 机械修正 → validate_trip 校验 → issues 回灌重试；耗尽抛 ItineraryError。

    insights（可选）：KB.rules_for 合并的偏好规则（全局在前），非空时注入 user prompt；
    缺省 None 时 prompt 与旧版完全一致（既有调用方零改动）。
    """
    base_prompt = _base_user_prompt(req, digest, insights)
    max_attempts = 1 + max_retries
    issues: list[Issue] = []
    retry_note = ""
    attempt = 0
    for attempt in range(1, max_attempts + 1):
        try:
            data = llm.complete_json(ORCHESTRATION_SYSTEM, base_prompt + retry_note)
        except LLMParseError as exc:
            if attempt >= max_attempts:
                raise ItineraryError([], attempt,
                                     detail=f"最后一次输出无法解析为 JSON：{exc}") from exc
            retry_note = ("\n上一版输出无法解析为 JSON。"
                          "请重新编排并只输出一个 JSON 对象，即完整 tripData。")
            continue
        if not isinstance(data, dict):  # 上游知悉项：list 可穿透，消费侧视为解析失败
            issues = [Issue(
                STRUCTURE_ISSUE_TYPE, "$",
                "顶层不是 JSON 对象",
                "顶层必须是一个 JSON 对象（完整 tripData），不要输出数组或其它类型",
            )]
        else:
            issues = _structure_issues(data)
            if not issues:
                # 机械修正先行：溢出分类归一 + budget 求和 + dayLabel 归一均
                # 是确定性计算，在 validate 前原地修复（warnings 忽略），不
                # 消耗 LLM 重试；budget 非 dict 时 canonicalize/normalize 均
                # 跳过，留给 validate 报 STRUCTURE 走重试。
                _canonicalize_budget(data)
                # 人数机械修正（权威覆盖 LLM 生成的 adults/travelers）：须先于
                # normalize，使人均分母用修正后的总人数（adults+children+elders），
                # 同样属确定性修正不消耗重试。
                _reconcile_party(data, req)
                if isinstance(data.get("budget"), (dict, type(None))):
                    normalize(data, [])
                # F1 机械兜底：hotels 字符串展示字段缺失补 ""（run10/11 崩溃源），
                # 同为确定性修正不消耗重试；name 不补，缺了已在结构门拦截重试。
                _fill_hotel_string_defaults(data)
                # 期望人数经参数传入 validate（不写进 tripData 污染对外形状）；
                # reconcile 已对齐顶层人数，此处为兜底防线。
                issues = validate_trip(
                    data, expected_party=(req.adults, req.children, req.elders))
                if not issues:
                    return data
        retry_note = _retry_suffix(issues)
    raise ItineraryError(issues, attempt)


def translate_tripdata(data: dict, llm: LLM) -> dict:
    """中文 tripData → LLM 翻译英文版 → validate_trip → issues 回灌重试 1 次。

    与 build_itinerary 同款循环骨架（attempt 上限 2 = 首次 + 1 次重试）：
    complete_json → 顶层 dict 检查 → validate_trip（结构校验通用；
    DAY_REF_IN_TEXT 对英文正文同样有效）→ 通过则 normalize 机械兜底
    （budget subtotal/total/perPerson 确定性重算，warnings 忽略）后返回；
    issues 非空拼 fix_hint 进下一轮。LLMParseError 首轮计入重试（提示重发
    JSON），末轮原样上抛；LLMError 直接上抛——两者由管线层捕获降级
    （英文版失败不阻塞中文主产物）。重试耗尽抛 TranslateError（携带 issues）。
    """
    base_prompt = json.dumps(data, ensure_ascii=False)
    retry_note = ""
    issues: list[Issue] = []
    for attempt in (1, 2):  # 首次 + 1 次重试
        try:
            en_data = llm.complete_json(TRANSLATE_SYSTEM, base_prompt + retry_note)
        except LLMParseError:
            if attempt >= 2:
                raise
            retry_note = ("\n上一版输出无法解析为 JSON。"
                          "请重新翻译并只输出一个 JSON 对象，即完整英文 tripData。")
            continue
        if not isinstance(en_data, dict):
            issues = [Issue(
                STRUCTURE_ISSUE_TYPE, "$",
                "顶层不是 JSON 对象",
                "顶层必须是一个 JSON 对象（完整英文 tripData），不要输出数组或其它类型",
            )]
        else:
            issues = validate_trip(en_data)
            if not issues:
                # normalize 机械兜底（与 build_itinerary 同款）：budget
                # subtotal/total/perPerson 重算与 dayLabel 归一是确定性计算，
                # 翻译环节数值漂移在此无损修复（warnings 忽略）。
                if isinstance(en_data.get("budget"), (dict, type(None))):
                    normalize(en_data, [])
                return en_data
        retry_note = _retry_suffix(issues)
    raise TranslateError(issues)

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
自订住宿机械保证（_apply_booked_hotel：req.hotel 非空时 hotels 固化为这一家、
budget.accommodation 清零，同样先于 normalize）→
hotels 字符串展示字段机械兜底（F1：
highlights/area/rating 缺失/None 补 ""，页面 JS 对空串安全，同样不消耗
重试；name 不兜底，缺了由形状门拦截）→ validate_trip 只把关机械修不了的
issue（TIME_ORDER/DAY_REF_IN_TEXT/WEATHER_ICON/MEAL_FIELDS/
TICKETS_ACTIVITY_MISMATCH/STRUCTURE；expected_party=req 三人数，期望值经
参数传入不写进 tripData）→ issues 为空返回，非空拼进下一轮
user prompt。深度模式 link_check 开启时另校验衔接缓冲（LINK_CHECK，Task 8 E4）：
LINK_CHECK 只触发 1 次重排，再出现则丢弃并降级为 tips「【衔接提示】」，不阻塞出稿。
LLMParseError 捕获后同样作为一轮失败继续重试；LLMError 直接上抛（放弃）。
"""
from __future__ import annotations

import json
from dataclasses import asdict

from .assets.generate import normalize
from .distill import DigestCard, render_digest_text
from .enhancements import Enhancements, normal_preset
from .llm import LLM, LLMParseError
from .models import TripRequest
from .timing import EventFn, timed
from .validate import LINK_CHECK, Issue, validate_trip

STRUCTURE_ISSUE_TYPE = "STRUCTURE"  # 结构类 issue_type（validate 侧同名常量语义一致）
# budget 五分类键（与 validate._BUDGET_CATS 口径一致，双实现不互相 import 私有名；
# 也是归一后的合法键集合——五分类之外的含 items 键由 _canonicalize_budget 并入 other）
BUDGET_CATS = ("transport", "accommodation", "food", "tickets", "other")
# hotels 字符串展示字段：页面 JS 对其调 .split() 等方法，undefined 会崩渲染（run10/11）
_HOTEL_STRING_FIELDS = ("highlights", "area", "rating")
# 金额浮点容差（与 validate._EPS 同口径）：判断门票与景点两侧是否真的失配
_MONEY_EPS = 0.01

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

【用户约束忠实性】（2026-12-25 核查波新增）
- tips 与正文只能声称执行了用户真实提出过的要求或约束（依据：【用户行程请求】的 preferences/字段，以及【最近对话】若有）
- 严禁编造用户未提出的约束或偏好——**无论是否使用"已按用户要求…"句式**（典型违规：虚构"餐饮避开牛肉和海鲜"这类食材忌口断言、虚构预算上限、虚构时间偏好）
- 菜单可基于同行人群做"清淡易消化、软烂适口"等通用化安排，但不得写成具体食材忌口断言，除非用户原话明确提出
- 通用行业建议（如"建议提前预约""注意防寒"）不受此限，但不得归因为用户的要求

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
- tickets 只收景点门票（景区/场馆门票、缆车索道等入区费用），一景点一条，金额与对应 activity 的 cost 一致；
  交通与住宿的费用绝不计入 tickets：往返大交通（机票/火车）、机场车站接驳、市内交通、包车一律计入 transport，
  酒店房费一律计入 accommodation（2026-12-26 修：旧措辞「与对应非餐 activity 的 cost 一致」曾被误解为把所有
  非餐活动的 cost 塞进 tickets，导致机票在 transport 与 tickets 重复计入、总预算虚高一倍）
- 可靠度标注：官方实查价格不加标注；参考价加 ~；估算价加 ≈（标在 note 或 price 相关文本）
- 用户未填预算（请求中 budget 为 null）时按"舒适档"基准估算，禁止按穷游档压价（2026-12-25 核查波新增）：
  - 住宿按合理房型计：每间房不超过 2 人，总人数超过 2 人时按多间或家庭房计算，items 项名写明房型与间数（如"XX酒店标准间×2间×3晚 ≈¥350/晚"）
  - 市内交通与机场/车站接驳按人数与天数给足量（网约车/地铁组合估算），不得只给一笔象征性小额
  - 餐饮按人数×餐数估算，每餐人均与 meal.perPerson 口径一致
  - items 项名带估算依据（单价×数量/晚数/天数），保证总价与"舒适档"档次匹配

【格式约定】
- weather.icon 只能取：sunny / cloudy / overcast / rainy / stormy / snowy / partlyCloudy
- 正文禁止出现日编号（D3、Day 3 之类），引用某天一律写具体日期（MM/DD）；日编号只出现在 dayLabel

【输出结构（严格遵守）】
顶层必填键（缺一即视为无效输出）：title(str)、dateRange(str)、travelers(str)、adults(int)、children(int)、elders(int)、generationDate(str)、weather(obj)、days(arr)、hotels(arr)、budget(obj)、tips(arr[str])
- weather：{summary(str), avgHigh(int℃), avgLow(int℃), rainfall(str), clothing(str), tips(str)}
- days[i]：{date("MM/DD"), weekday(str), dayLabel(str), theme(str), weather(obj), activities(arr)}；days[i].theme 是当日主题一句话（如「紫禁城一整天（明史核心）」），不得取页面主题枚举值（classic/imperial 等）
- days[i].weather：{icon(见【格式约定】枚举), high(int℃), low(int℃)}
- days[i].activities[j]：{time("HH:MM"), name(str), duration(str), cost(num), transport(str), note(str)}
- 餐点活动在 activities[j] 内追加 meal：{name(str), cuisine(str), perPerson(num), recommended(str), location(str)}
- hotels[i]：{name(str), area(str), pricePerNight(num), highlights(str), rating(str)}
- budget：{transport, accommodation, food, tickets, other} 五分类（每类 {items:[{name(str), cost(num)}], subtotal(num)}）＋ total(num) ＋ perPerson(num)；除五分类与 total/perPerson 外不得新增任何 budget 顶层键
- tips[i]：str
- 顶层 theme（可选枚举，页面配色主题，与 days[i].theme 当日主题无关）：classic / imperial / seaside / highland / snow —— 皇城古都→imperial，海滨→seaside，山地高原→highland，冰雪→snow，其余 classic"""

# 衔接缓冲规则（深度模式 E4，Task 8）：enhancements.link_check 为真时追加在 ORCHESTRATION_SYSTEM
# 末尾（普通模式 system prompt 逐字不变），与 validate._check_links 的两条规则同口径
LINK_RULES_BLOCK = """【衔接缓冲】
- 到达日：落地后至少预留 1.5 小时（取行李+进城）再安排首个活动
- 返程日：末个活动结束到前往机场/起飞至少预留 2 小时（转场+值机）"""

# 人群适配规则（深度模式 B3）：enhancements.crowd 且有儿童/老人时追加在 system 末尾
# （与 LINK_RULES_BLOCK 同款机制）；familyNote 只依据附录「人群适配资料」节
CROWD_RULES_BLOCK = """【人群适配】
- 活动可选字段 familyNote（str，一句话）：只依据「人群适配资料」节写推车/母婴室/无障碍信息，无资料不写该字段"""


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


def _booked_hotel_block(req: TripRequest) -> str:
    """客人已自订住宿时注入的编排约束块；hotel 为空时整段省略（不留空标题）。"""
    if not req.hotel:
        return ""
    return (
        "\n\n【客人已自订住宿】\n"
        f"- 客人已自行预订「{req.hotel}」，住宿以它为准，不要再推荐其它酒店；\n"
        "- hotels 只保留这一家（name 填该酒店名）；\n"
        "- 每日行程围绕该酒店位置就近串联景点与用餐；\n"
        "- 该酒店已自订，费用不计入预算：budget.accommodation 置空（items 为空、subtotal 0）。"
    )


def _render_history(history: list[dict] | None) -> str:
    """最近对话段落：非空渲染「【最近对话】」块（行程级修正的事实来源），空整段省略。

    行程级修正（如"把长城改为长陵"）往往不落在要素字段里、只活在对话中——不注入
    N4 就会"摘要改了、正式行程照旧"（2026-12-24 用户实测）。旧摘要（role="summary"）
    一并传入作编排蓝本，但被用户后续修正推翻的内容以修正为准（段首指令已写明）。
    """
    if not history:
        return ""
    lines = ["【最近对话】其中用户做出的行程修正/调整**必须**落实到行程编排；"
             "其中【文字摘要】可作为行程蓝本，但被用户后续修正推翻的内容以修正为准。"]
    for m in history:
        speaker = "用户" if m.get("role") == "user" else "助手"
        content = (m.get("content") or "").strip()
        if content:
            lines.append(f"{speaker}：{content}")
    return "\n".join(lines)


def _base_user_prompt(req: TripRequest, digest: DigestCard,
                      insights: list[dict] | None = None,
                      history: list[dict] | None = None) -> str:
    """编排 user prompt：精选卡文本 → 附录块（深度模式 E1，digest.appendix 非空时
    "\n\n"+附录，已含 OPEN/CLOSE UGC 边界）→ 【用户行程请求】→ 对话/规则/自订住宿块 → 指令。

    appendix 为 ""（普通模式）时 prompt 与引入前逐字一致。
    """
    rules = _render_insights(insights)
    rules_block = f"\n\n{rules}" if rules else ""
    history_block = _render_history(history)
    history_block = f"\n\n{history_block}" if history_block else ""
    appendix_block = f"\n\n{digest.appendix}" if digest.appendix else ""
    return (
        f"{render_digest_text(digest)}{appendix_block}\n\n"
        f"【用户行程请求】{json.dumps(asdict(req), ensure_ascii=False)}"
        f"{history_block}{rules_block}{_booked_hotel_block(req)}\n\n"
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


# 目的地主题兜底（B1）：req.destination 精确命中时机械覆盖 data["theme"]——
# 确定性修正不消耗 LLM 重试，不信任 LLM 对主题的自选（与 _apply_booked_hotel 同层）
THEME_HINTS = {"北京": "imperial"}


def _apply_theme_hint(data: dict, req: TripRequest) -> None:
    """主题覆盖（优先级从高到低，2026-12-28 模板可选）：
    ① req.theme 显式指定（普通模式 api 层锁 "classic" 原版；深度模式用户色卡选择）
    ② THEME_HINTS 目的地兜底（北京→imperial）
    ③ 保留 LLM 值（缺省/非枚举由渲染层回落 classic）。"""
    explicit = getattr(req, "theme", None)
    if explicit:
        data["theme"] = explicit
        return
    hint = THEME_HINTS.get(req.destination)
    if hint:
        data["theme"] = hint


def _apply_booked_hotel(data: dict, req: TripRequest) -> None:
    """客人已自订住宿的机械保证（住宿以它为准 + 不计入预算）。

    LLM 可能无视 prompt 里的「客人已自订」约束照样推荐多家酒店、并把住宿费计入
    预算；与 _reconcile_party 同层——在 normalize/validate 前原地确定性覆盖，
    不消耗 LLM 重试（属确定性修正，非模型自修）：
    - hotels 覆盖为单条自订记录（booked=True，供页面区分「推荐」与「已自订」）
    - budget.accommodation 清空为零（items 空数组仍满足 budget 五分类结构门），
      再交由随后的 normalize 重算 total/perPerson，使总额不含住宿费。
    req.hotel 为空（未自订）时不做任何改动——旧行为逐字不变。
    """
    if not req.hotel:
        return
    data["hotels"] = [{
        "name": req.hotel,
        "area": "",
        "pricePerNight": 0,
        "highlights": "",
        "rating": "",
        "booked": True,
    }]
    budget = data.get("budget")
    if isinstance(budget, dict):
        budget["accommodation"] = {"items": [], "subtotal": 0}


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


def _count(data: dict, key: str) -> int:
    """顶层人数键的安全取整（非 int/缺省/bool 一律按 0）。"""
    value = data.get(key)
    return value if isinstance(value, int) and not isinstance(value, bool) else 0


def _repair_display_strings(data: dict) -> None:
    """dateRange / travelers 强制为展示字符串（run9 页面崩溃形态的机械兜底）。

    run9（M3.1-Flash）：顶层 dateRange 被写成 dict（{startDate, endDate}）→ 页面 JS
    对字符串约定调 .split() 读到对象 → TypeError → renderTips 中断 → 贴士 0 条且
    plan.html < 50KB。这两者是纯展示字符串，validate 不校验其类型，一旦漂移就直通
    页面；故与 _fill_hotel_string_defaults 同层，在 validate 前确定性修复
    （不消耗 LLM 重试、不改变业务语义）：

    - dateRange：dict 带 start/end（或 startDate/endDate）→ "start 至 end"；其余形态 str()
    - travelers：dict 带 description/desc → 用它；否则按顶层人数重拼
      （与 _format_travelers 同口径）；其余形态 str()
    """
    date_range = data.get("dateRange")
    if date_range is not None and not isinstance(date_range, str):
        if isinstance(date_range, dict):
            start = date_range.get("startDate") or date_range.get("start")
            end = date_range.get("endDate") or date_range.get("end")
            date_range = (f"{start} 至 {end}" if start and end
                          else " 至 ".join(str(v) for v in date_range.values()))
        else:
            date_range = str(date_range)
        data["dateRange"] = date_range

    travelers = data.get("travelers")
    if travelers is not None and not isinstance(travelers, str):
        if isinstance(travelers, dict):
            desc = travelers.get("description") or travelers.get("desc")
            travelers = str(desc) if desc else _format_travelers(
                _count(data, "adults"), _count(data, "children"), _count(data, "elders"))
        else:
            travelers = str(travelers)
        data["travelers"] = travelers


def _align_tickets_with_activities(data: dict) -> bool:
    """门票分类与行程景点金额失配时，按「非餐活动一景点一条」重建 tickets 分项。

    校验口径（validate._check_tickets）：budget.tickets.items 合计必须等于 activities
    里「景点类活动」的 cost 合计——门票与景点是硬绑定的。模型偶发把两侧算成不同数
    （2026-12-21 实测：活动侧 607、门票侧不等，三次重试同错、烧 32,652 tokens 后
    编排失败）。这条约束纯属确定性计算，不必消耗 LLM 重试：以活动侧为准重建分项
    （name 取活动名、cost 取活动费用），再由 normalize 重算 subtotal/total/perPerson。

    只在真的失配时重建——一致时保留模型给的分项名（往往更细，如「门票+缆车+摆渡车」）。
    cost 非数值的活动不计入两侧（它们由 validate 另报 STRUCTURE 交给模型改数字）。
    交通/住宿类活动（2026-12-26 修）：其 cost 属 transport/accommodation 分类，重建时
    必须排除——旧口径无过滤，机票/接驳/包车被机械塞进 tickets 造成重复记账
    （19:23 会话实测：总预算虚高一倍）。特征词口径与 validate._check_tickets 一致。
    特征词只匹配活动名（2026-12-27 修：此前连 transport 一起匹配，景点写「地铁/网约车
    怎么去」就被整条误伤——故宫/景山门票漏计（10:33 会话实测）；纯交通活动的名字
    本身含「飞往/返回/接驳」等词，只匹配名字足够拦截防重复计）。
    返回是否做过重建。
    """
    _NON_TICKET_KW = ("飞机", "航班", "飞往", "返回", "机场", "火车站", "高铁", "动车",
                      "接驳", "包车", "网约车", "出租车", "地铁", "直通车", "入住", "酒店")

    def _is_non_ticket(a: dict) -> bool:
        hay = f"{a.get('name', '')}"
        return any(k in hay for k in _NON_TICKET_KW)

    budget = data.get("budget")
    if not isinstance(budget, dict):
        return False
    tickets = budget.get("tickets")
    if not isinstance(tickets, dict):
        return False
    act_sum = 0.0
    items = []
    for day in data.get("days") or []:
        if not isinstance(day, dict):
            continue
        for a in day.get("activities") or []:
            if not isinstance(a, dict) or a.get("meal"):
                continue
            if _is_non_ticket(a):
                continue
            c = a.get("cost", 0)
            if isinstance(c, (int, float)) and not isinstance(c, bool) and c:
                act_sum += c
                items.append({"name": str(a.get("name") or "景点门票"), "cost": c})
    t_sum = 0.0
    for item in tickets.get("items") or []:
        if not isinstance(item, dict):
            continue
        c = item.get("cost", 0)
        if isinstance(c, (int, float)) and not isinstance(c, bool):
            t_sum += c
    if abs(t_sum - act_sum) <= _MONEY_EPS:
        return False
    tickets["items"] = items
    return True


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
                    insights: list[dict] | None = None,
                    history: list[dict] | None = None,
                    enhancements: Enhancements | None = None,
                    events: EventFn | None = None) -> dict:
    """LLM 编排行程 → normalize 机械修正 → validate_trip 校验 → issues 回灌重试；耗尽抛 ItineraryError。

    insights（可选）：KB.rules_for 合并的偏好规则（全局在前），非空时注入 user prompt；
    缺省 None 时 prompt 与旧版完全一致（既有调用方零改动）。
    history（可选，2026-12-24 修）：最近对话——行程级修正（换景点等）只活在对话里，
    注入后 N4 才能编排出与摘要/修正一致的行程；缺省 None 时 prompt 不含对话块。
    enhancements（可选，深度模式 Task 2）：增强项开关，缺省 None → normal_preset()。
    附录注入（Task 7，E1）不经此开关：distill 已按 enhancements.appendix 把附录写进
    digest.appendix，_base_user_prompt 据此注入。
    link_check（Task 8，E4）：为真时 system 追加 LINK_RULES_BLOCK、validate_trip 开启衔接
    校验；LINK_CHECK 问题只触发 1 次重排，再出现或首现于末轮（无剩余重试）则丢弃并把
    「【衔接提示】+ message」追加进 data["tips"]（降级不阻塞出稿；其余 issue 的重试逻辑不变）。
    普通模式不校验衔接，零变化。
    crowd（批C Task 9，B3）：enhancements.crowd 且 req 有儿童/老人时 system 追加
    CROWD_RULES_BLOCK，允许 LLM 给活动写 familyNote（normalize 机械清理非 str/超长）。
    events（可选，深度模式 Task 3）：每次 llm.complete_json 尝试退出时发 timing 事件
    （stage=orchestrate.attempt<N>，N 从 1 起，解析失败那轮也发）；缺省 None 静默。
    """
    enhancements = enhancements or normal_preset()
    link_check = bool(enhancements and enhancements.link_check)
    crowd_check = bool(enhancements and enhancements.crowd) and bool(req.children or req.elders)
    system = ORCHESTRATION_SYSTEM + ("\n\n" + LINK_RULES_BLOCK if link_check else "")
    if crowd_check:
        system += "\n\n" + CROWD_RULES_BLOCK
    base_prompt = _base_user_prompt(req, digest, insights, history)
    max_attempts = 1 + max_retries
    issues: list[Issue] = []
    retry_note = ""
    link_retry_used = False  # LINK_CHECK 只重排 1 次（重排 = 完整编排重跑 60-90s，D5 时间预算）
    attempt = 0
    deep_sub = bool(events) and enhancements.is_deep  # n4 子步骤（2026-12-28，仅深度）
    for attempt in range(1, max_attempts + 1):
        if deep_sub:
            events("n4s.attempt", f"第 {attempt}/{max_attempts} 次编排中…")
        try:
            with timed(events, f"orchestrate.attempt{attempt}"):
                data = llm.complete_json(system, base_prompt + retry_note)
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
                # 目的地主题兜底（B1）：先于 canonicalize 确定性修正链第一棒
                _apply_theme_hint(data, req)
                _canonicalize_budget(data)
                # 客人已自订住宿：hotels 固化为那一家、住宿费清零（须先于
                # normalize 以重算 total/perPerson），确定性保证不消耗重试。
                _apply_booked_hotel(data, req)
                # 人数机械修正（权威覆盖 LLM 生成的 adults/travelers）：须先于
                # normalize，使人均分母用修正后的总人数（adults+children+elders），
                # 同样属确定性修正不消耗重试。
                _reconcile_party(data, req)
                # 门票↔景点金额确定性对齐（V1 失败复现）：validate._check_tickets 要求
                # budget.tickets.items 合计 = 非餐活动 cost 合计，模型偶发两侧不一致
                # （实测活动侧 607、门票侧不等，三次重试同错耗尽）；以活动侧为准重建，
                # 同属确定性修正不消耗重试，且须先于 normalize 以便重算 subtotal/total。
                _align_tickets_with_activities(data)
                if isinstance(data.get("budget"), (dict, type(None))):
                    normalize(data, [])
                # F1 机械兜底：hotels 字符串展示字段缺失补 ""（run10/11 崩溃源），
                # 同为确定性修正不消耗重试；name 不补，缺了已在结构门拦截重试。
                _fill_hotel_string_defaults(data)
                # 展示字段类型兜底：dateRange/travelers 必须是字符串（run9 页面
                # .split() 崩溃源），同为确定性修正不消耗重试。
                _repair_display_strings(data)
                # 期望人数经参数传入 validate（不写进 tripData 污染对外形状）；
                # reconcile 已对齐顶层人数，此处为兜底防线。link_check 仅深度模式开启。
                issues = validate_trip(
                    data, expected_party=(req.adults, req.children, req.elders),
                    link_check=link_check)
                if link_check and any(i.issue_type == LINK_CHECK for i in issues):
                    if link_retry_used or attempt == max_attempts:
                        # 降级（E4 D5）：衔接重排额度已用完、或首现即末轮（无剩余重试）仍违规
                        # → 丢弃 LINK_CHECK，把警示写进 tips 供用户自行调整，不阻塞出稿；
                        # 剩余 issue（若有）照常回灌重试。
                        if not isinstance(data.get("tips"), list):
                            data["tips"] = []
                        for iss in issues:
                            if iss.issue_type == LINK_CHECK:
                                tip = "【衔接提示】" + iss.message
                                if tip not in data["tips"]:
                                    data["tips"].append(tip)
                        issues = [i for i in issues if i.issue_type != LINK_CHECK]
                        if deep_sub:
                            events("n4s.link", "衔接违规已降级为贴士")
                    else:
                        link_retry_used = True  # 首次出现且仍有重试额度：照常回灌重排（额度 1 次）
                        if deep_sub:
                            events("n4s.link", "衔接重排中…")
                if not issues:
                    return data
        retry_note = _retry_suffix(issues)
    raise ItineraryError(issues, attempt)


def translate_tripdata(data: dict, llm: LLM) -> dict:
    """中文 tripData → LLM 翻译英文版 → 机械修正 → validate_trip → issues 回灌重试 1 次。

    与 build_itinerary 同款循环骨架（attempt 上限 2 = 首次 + 1 次重试）+ 同款
    「机械修正先行」：complete_json → 顶层 dict 检查 → 确定性兜底（tickets↔
    activities 金额对齐、budget 求和/人均重算、展示字段补齐——2026-12-25 起，
    此前缺这层导致 LLM 金额漂移只能靠重试、越修越错）→ validate_trip → 通过
    则返回；issues 非空拼 fix_hint 进下一轮。LLMParseError 首轮计入重试（提示
    重发 JSON），末轮原样上抛；LLMError 直接上抛——两者由管线层捕获降级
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
            # 机械修正先行（2026-12-25 修"翻译金额漂移越修越错"）：与
            # build_itinerary 同款确定性兜底——tickets↔activities 金额对齐、
            # budget 求和/人均重算、展示字段兜底，均在 validate 前原地修复、
            # 不消耗重试。此前翻译路径缺这层，LLM 金额漂移（实测门票差额 160
            # 两轮反向改错 + total/perPerson 未同步求和）只能靠 fix_hint 回灌
            # 重试，而数值精确对齐恰是 LLM 弱项 → 重试耗尽 TranslateError、
            # 定版英文页静默缺失（plan-bbd38a35 实录）。
            # theme 为枚举值机械透传（B1）：防 LLM 翻译丢键致双语页主题不一致；
            # 非 str（None/缺失）不透传，英文页由渲染层回落 classic
            if isinstance(data.get("theme"), str):
                en_data["theme"] = data["theme"]
            _canonicalize_budget(en_data)
            _align_tickets_with_activities(en_data)
            if isinstance(en_data.get("budget"), (dict, type(None))):
                normalize(en_data, [])
            _fill_hotel_string_defaults(en_data)
            _repair_display_strings(en_data)
            issues = validate_trip(en_data)
            if not issues:
                return en_data
        retry_note = _retry_suffix(issues)
    raise TranslateError(issues)

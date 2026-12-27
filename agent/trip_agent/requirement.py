"""trip_agent.requirement — 需求状态机（N1 多轮补全要素，产出 TripRequest）。"""
from __future__ import annotations

from dataclasses import dataclass, field

from trip_agent.models import TripRequest


@dataclass
class RequirementState:
    """用户旅行需求的可空要素状态，随对话逐步补全直至核心四要素齐备。

    hotel（客人已自订的酒店名）为可选要素：不参与 missing_core/is_ready 判定，
    缺失绝不阻塞规划，仅在已填时计入摘要并透传给 TripRequest。
    """

    origin: str | None = None
    destination: str | None = None
    start_date: str | None = None
    days: int | None = None
    adults: int | None = None
    children: int = 0
    elders: int = 0
    budget: int | None = None
    preferences: list[str] = field(default_factory=list)
    hotel: str | None = None

    def apply_patch(self, patch: dict) -> None:
        """合并一次抽取结果：仅接受合法要素键，非法/强转失败键静默忽略。

        清除语义（2026-12-26 修）：合法键值显式为 null → 该要素置回空（状态移除、
        要素栏胶囊消失）。此前 null 走数字 int() 强转失败被静默忽略，LLM 只能口头
        答应「去掉预算」，状态永远保留、要素栏与规划照旧带上旧值。
        """
        for key, value in patch.items():
            if key in ("origin", "destination", "start_date", "hotel"):
                if value is None:
                    setattr(self, key, None)
                elif isinstance(value, str) and value:
                    setattr(self, key, value)
            elif key in ("days", "adults", "children", "elders", "budget"):
                if value is None:
                    # children/elders 语义是「随行人数，默认 0」不可空（2026-12-26 修）：
                    # 置 None 会让 summary()/to_request() 的加法炸 TypeError，
                    # 整个 /api/summary 跟着 500（LLM 过度清除时真实发生）
                    setattr(self, key, 0 if key in ("children", "elders") else None)
                else:
                    try:
                        setattr(self, key, int(value))
                    except (TypeError, ValueError):
                        continue
            elif key == "preferences":
                if value is None:
                    self.preferences = []
                elif isinstance(value, list):
                    for item in value:
                        if item not in self.preferences:
                            self.preferences.append(item)

    def missing_core(self) -> list[str]:
        """核心要素缺失清单（顺序：start_date/days/party/destination）。

        origin（出发地）不在此列——本地游/同城出行可不填（M2b Task 5）。
        """
        missing: list[str] = []
        if not self.start_date:
            missing.append("start_date")
        if self.days is None or self.days <= 0:
            missing.append("days")
        if not self.adults or self.adults <= 0:
            missing.append("party")
        if not self.destination:
            missing.append("destination")
        return missing

    def is_ready(self) -> bool:
        """核心四要素齐备即可进入推荐。"""
        return self.missing_core() == []

    def to_request(self) -> TripRequest:
        """is_ready 前提下转换为管线共享的 TripRequest。"""
        if not self.is_ready():
            raise ValueError(f"核心需求未齐备，缺失：{self.missing_core()}")
        return TripRequest(
            origin=self.origin or None,
            destination=self.destination or "",
            start_date=self.start_date or "",
            days=self.days or 0,
            adults=self.adults or 0,
            children=self.children or 0,
            elders=self.elders or 0,
            budget=self.budget,
            preferences=self.preferences,
            hotel=self.hotel,
        )

    def summary(self) -> str:
        """一行中文摘要：已填要素值 + 缺失项提示（供 N1 prompt 与 SSE state 事件）。"""
        filled: list[str] = []
        if self.origin:
            filled.append(f"出发地 {self.origin}")
        if self.destination:
            filled.append(f"目的地 {self.destination}")
        if self.start_date:
            filled.append(f"出发日期 {self.start_date}")
        if self.days is not None:
            filled.append(f"行程 {self.days} 天")
        if self.adults and self.adults > 0:
            party = f"成人 {self.adults} 人"
            # or 0 兜底（2026-12-26 修）：存量库里 children/elders 可能已被过度清除成
            # null（修复前 apply_patch 照单全收），None + None 会炸 500
            extras = (self.children or 0) + (self.elders or 0)
            if extras > 0:
                party += f"、随行 {extras} 人"
            filled.append(party)
        if self.budget is not None:
            filled.append(f"预算 {self.budget} 元")
        if self.preferences:
            filled.append("偏好 " + "、".join(self.preferences))
        if self.hotel:
            filled.append(f"入住酒店 {self.hotel}")
        text = "已确认：" + ("；".join(filled) if filled else "暂无")
        labels = {
            "destination": "目的地",
            "start_date": "出发日期",
            "days": "行程天数",
            "party": "出行人数",
        }
        missing = [labels[name] for name in self.missing_core()]
        if missing:
            text += "｜待补充：" + "、".join(missing)
        return text

"""trip_agent.models — 管线共享数据模型（入口请求 / 采集产物）。"""
from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class TripRequest:
    """用户行程请求（M1 由调用方构造，M2 由 N2 解析产出）。

    origin 可空（M2b Task 5 解禁）：本地游/同城出行无出发地，取 None；
    collect 据此跳过机票查询。其余字段语义与顺序不变。
    """

    origin: str | None
    destination: str
    start_date: str
    days: int
    adults: int
    children: int
    elders: int
    budget: int | None
    preferences: list[str] = field(default_factory=list)

"""trip_agent.models — 管线共享数据模型（入口请求 / 采集产物）。"""
from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class TripRequest:
    """用户行程请求（M1 由调用方构造，M2 由 N2 解析产出）。

    origin 可空（M2b Task 5 解禁）：本地游/同城出行无出发地，取 None；
    collect 据此跳过机票查询。其余字段语义与顺序不变。

    hotel 可空（酒店要素）：客人已自订的入住酒店名，缺省 None 表示未自订。
    N1 只问一次且不做必填校验；非空时编排层住宿以它为准且不计入预算。

    theme 可空（2026-12-28 模板可选）：页面主题显式指定（五枚举之一）——普通模式
    api 层锁 "classic"（原版外观）；深度模式为用户色卡选择，None 表示不指定
    （LLM 自选 + THEME_HINTS 目的地兜底照常）。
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
    hotel: str | None = None
    theme: str | None = None

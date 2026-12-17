"""trip_agent.tools — 外部工具客户端集合（flyai / 小红书 / 天气 / 搜索）。

`Tools` dataclass 聚合四个客户端，供 pipeline（Task 4）注入使用。

失败语义：
- `None` = 该维度可降级（工具失败，跳过该维度继续）
- `[]` = 调用成功但无数据
"""
from __future__ import annotations

from dataclasses import dataclass, field

from .flyai import FlyaiClient
from .search import SearchClient
from .weather import WeatherClient
from .xhs import XhsClient

__all__ = ["Tools", "FlyaiClient", "XhsClient", "WeatherClient", "SearchClient"]


@dataclass
class Tools:
    """聚合 flyai / xhs / weather / search 四个工具客户端。"""

    flyai: FlyaiClient = field(default_factory=FlyaiClient)
    xhs: XhsClient = field(default_factory=XhsClient)
    weather: WeatherClient = field(default_factory=WeatherClient)
    search: SearchClient = field(default_factory=SearchClient)

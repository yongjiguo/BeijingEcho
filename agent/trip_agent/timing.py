"""trip_agent.timing — 各环节耗时打点：统一 `timing` 事件格式（两种模式都打）。

项目没有 logging 模块，打点只走 events 回调：CLI 下 _stderr_events 打印到 stderr
（即日志）；api._bridge 把 node == "timing" 转成 SSE `timing` 事件，
data = {"stage": str, "seconds": number}，前端对未知事件天然忽略。

阶段名固定：collect、collect.hotels/weather/xhs/flights/food/xhs_detail/crowd
（采集各路，池任务内计时；food/xhs_detail/crowd 为深度模式增强路）、
distill、orchestrate.attempt<N>（编排每次尝试，N 从 1 起，含解析失败那轮）、
validate（管线防御终检）、render（评审/正式两条产物路径）、en（英文版，成功与
降级都打）。普通模式是时间账单的对照基线。

零行为变化：timing 是附加事件，不改任何既有事件 / prompt / 产物；events 为 None
时静默（零开销）。
"""
from __future__ import annotations

import json
import time
from contextlib import contextmanager
from typing import Callable, Iterator

EventFn = Callable[[str, str], None]


def emit_timing(events: EventFn, stage: str, seconds: float) -> None:
    """发一条 timing 事件：events("timing", json.dumps({"stage", "seconds"}))，
    seconds 四舍五入到 2 位。"""
    events("timing", json.dumps({"stage": stage, "seconds": round(seconds, 2)}))


@contextmanager
def timed(events: EventFn | None, stage: str) -> Iterator[None]:
    """包住要打点的代码块：退出时（无论是否异常）发一条 timing 事件。

    用 time.perf_counter()；events 为 None 时不计时、不发事件（零开销）。
    """
    if events is None:
        yield
        return
    start = time.perf_counter()
    try:
        yield
    finally:
        emit_timing(events, stage, time.perf_counter() - start)

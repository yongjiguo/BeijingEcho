"""trip_agent.cancel — 协作式取消：SSE 客户端断开后令后台管线尽快停下。

- `PipelineCancelled`：取消信号异常。管线在检查点抛出；api 的规划 worker
  捕获后静默收尾（不向已断开的客户端再推任何事件）。
- `CancelToken`：线程安全取消标志（`threading.Event` 实现）。`cancel()` 幂等；
  `cancelled` 只读属性；`raise_if_cancelled()` 已取消则抛 `PipelineCancelled`。

典型用法：SSE 生成器 `finally` 中 `token.cancel()`（客户端断开时生成器被关闭，
finally 必然执行），后台 worker 在 run_pipeline 的各检查点观察并提前退出。
"""
from __future__ import annotations

import threading


class PipelineCancelled(Exception):
    """管线取消信号：在取消检查点抛出，调用方（api 规划 worker）静默收尾。"""


class CancelToken:
    """线程安全取消标志（`threading.Event` 实现）。

    - `cancel()`：置位（幂等，重复调用无副作用）
    - `cancelled`：只读布尔状态
    - `raise_if_cancelled()`：已取消则抛 `PipelineCancelled`，否则返回 None
    """

    def __init__(self) -> None:
        self._event = threading.Event()

    def cancel(self) -> None:
        """置位取消标志（线程安全、幂等）。"""
        self._event.set()

    @property
    def cancelled(self) -> bool:
        """是否已取消。"""
        return self._event.is_set()

    def raise_if_cancelled(self) -> None:
        """已取消则抛 PipelineCancelled；否则无副作用返回。"""
        if self._event.is_set():
            raise PipelineCancelled("管线已取消")

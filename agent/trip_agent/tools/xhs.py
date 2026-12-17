"""trip_agent.tools.xhs — 小红书笔记搜索（mcporter → xiaohongshu.search_feeds）。

通过 subprocess 调 `mcporter call`，输出按 JSON 解析为 list[dict]，按 limit 截断。

失败语义（返回 None = 该维度可降级）：与 flyai 相同——CLI 失败 / 非 JSON /
解析不出非空 list 均返回 None。`_run_cli` 复用 flyai 模块的实现并导入本模块
命名空间（`xhs._run_cli` 为模块级属性，可被测试 monkeypatch）。
"""
from __future__ import annotations

from .flyai import _parse_items, _run_cli


class XhsClient:
    """`mcporter` 客户端：search_notes → 小红书搜索笔记。"""

    def __init__(self, cmd: str = "mcporter"):
        self.cmd = cmd

    def search_notes(self, keyword: str, limit: int = 5) -> list[dict] | None:
        notes = _parse_items(_run_cli([
            self.cmd, "call", "xiaohongshu.search_feeds", f"keyword={keyword}",
        ]))
        if notes is None:
            return None
        return notes[:max(limit, 0)]

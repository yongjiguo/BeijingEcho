"""trip_agent.tools.xhs — 小红书笔记搜索（mcporter → xiaohongshu.search_feeds）
与笔记详情（xiaohongshu.get_feed_detail，深度模式 E3）。

通过 subprocess 调 `mcporter call`：search_notes 输出按 JSON 解析为 list[dict]，
按 limit 截断；fetch_detail 解析为单个 dict（笔记全文）。

失败语义（返回 None = 该维度可降级）：与 flyai 相同——CLI 失败 / 非 JSON /
解析不出非空结果均返回 None。`_run_cli` 复用 flyai 模块的实现并导入本模块
命名空间（`xhs._run_cli` 为模块级属性，可被测试 monkeypatch）。
"""
from __future__ import annotations

import json

from .flyai import _NESTED_KEYS, _parse_items, _run_cli

# 笔记引用键名：搜索结果里笔记 id 的常见别名（按序取首个非空字符串值）
FEED_ID_KEYS = ("id", "noteId", "note_id", "feedId")
# 详情接口鉴权参数的键名（部分搜索结果无此字段 → 不传）
XSEC_KEYS = ("xsec_token", "xsecToken")


def feed_ref(note: dict) -> tuple[str, str | None] | None:
    """从搜索结果笔记项取详情引用 (feed_id, xsec_token)；取不到 id → None。"""
    if not isinstance(note, dict):
        return None
    feed_id = next((note[k] for k in FEED_ID_KEYS
                    if isinstance(note.get(k), str) and note[k]), None)
    if feed_id is None:
        return None
    token = next((note[k] for k in XSEC_KEYS
                  if isinstance(note.get(k), str) and note[k]), None)
    return feed_id, token


def _parse_detail(raw: str | None) -> dict | None:
    """stdout → dict：顶层 list / 非 JSON / 空 → None；顶层 dict 若只是 data 类容器
    包裹（{"data": {...}}）则取容器内的 dict（`_extract_list` 同款思路），否则原样返回。"""
    if not raw:
        return None
    try:
        data = json.loads(raw)
    except ValueError:
        return None
    if not isinstance(data, dict):
        return None
    for key in _NESTED_KEYS:
        inner = data.get(key)
        if isinstance(inner, dict):
            return inner or None
    return data or None


class XhsClient:
    """`mcporter` 客户端：search_notes → 小红书搜索笔记；fetch_detail → 单篇笔记全文。"""

    def __init__(self, cmd: str = "mcporter"):
        self.cmd = cmd

    def search_notes(self, keyword: str, limit: int = 5) -> list[dict] | None:
        notes = _parse_items(_run_cli([
            self.cmd, "call", "xiaohongshu.search_feeds", f"keyword={keyword}",
        ]))
        if notes is None:
            return None
        return notes[:max(limit, 0)]

    def fetch_detail(self, feed_id: str, xsec_token: str | None = None) -> dict | None:
        """xiaohongshu.get_feed_detail：按 feed_id（及可选 xsec_token）取笔记全文。

        `_parse_items` 只认 list，详情是单个 dict，故走 `_parse_detail`；
        CLI 失败 / 非 JSON / 解析不出 dict → None（调用方跳过该篇）。
        """
        args = [self.cmd, "call", "xiaohongshu.get_feed_detail", f"feed_id={feed_id}"]
        if xsec_token:
            args.append(f"xsec_token={xsec_token}")
        return _parse_detail(_run_cli(args))

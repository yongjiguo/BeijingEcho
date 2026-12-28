"""trip_agent.tools.xhs — 小红书笔记搜索（mcporter → xiaohongshu.xhs_search_feeds）
与笔记详情（xiaohongshu.xhs_get_feed_detail，深度模式 E3）。

服务端为 @the-thing/xiaohongshu-mcp（stdio 型，扫码登录，登录态持久化于
XHS_COOKIES_PATH），经 `mcporter config add xiaohongshu --command xhs-mcp` 注册。
搜索返回包裹 {"success", "keyword", "count", "feeds": [...]}，详情返回
{"success", "detail": {...}}——包裹键 feeds/detail 已入 flyai._KNOWN_LIST_KEYS /
_NESTED_KEYS，本模块按需解包。

通过 subprocess 调 `mcporter call`：search_notes 输出按 JSON 解析为 list[dict]，
按 limit 截断；fetch_detail 解析为单个 dict（笔记全文）。

失败语义（返回 None = 该维度可降级）：与 flyai 相同——CLI 失败 / 非 JSON /
解析不出非空结果均返回 None。`_run_cli` 复用 flyai 模块的实现并导入本模块
命名空间（`xhs._run_cli` 为模块级属性，可被测试 monkeypatch）。
"""
from __future__ import annotations

import json
import threading

from .flyai import _NESTED_KEYS, _parse_items, _run_cli

# 进程内互斥：collect 并行池的 food 路与 xhs 路会同时调 search_notes（两个 Chrome
# 并发拉起互扰、双双失败——2026-12-28 生产实测 36.5s 双估算 vs 单路 17s 成功）。
# CLI 调用串行化；xhs_detail 路本就串行（E3 顺序保证），锁不改变其时序。
_CLI_LOCK = threading.Lock()

# 笔记引用键名：搜索结果里笔记 id 的常见别名（按序取首个非空字符串值）
FEED_ID_KEYS = ("id", "noteId", "note_id", "feedId")
# 详情接口鉴权参数的键名（部分搜索结果无此字段 → 不传）
XSEC_KEYS = ("xsec_token", "xsecToken")
# CLI 超时：常态搜索约 7-20 秒（Chrome 冷启动 + 页面加载）；flyai 默认 20 秒实测不够。
# mcporter 层 --timeout 90 秒覆盖冷启动抖动；subprocess 层须大于 mcporter 层（100 秒）。
XHS_CLI_TIMEOUT = 100
_MCPORTER_TIMEOUT_MS = "90000"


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


# 详情内容门（审查遗留 D2）：解包后的 dict 须含下列任一键才算笔记详情，
# 否则视为错误包裹 → None（调用方跳过该篇降级）。title/name + desc/content/text
# 是 distill 附录的消费键；note/noteCard 是真实服务的内层包裹形。
_DETAIL_KEYS = ("title", "name", "desc", "content", "text", "note", "noteCard")


def _parse_detail(raw: str | None) -> dict | None:
    """stdout → dict：顶层 list / 非 JSON / 空 / 显式失败（success=false）→ None；
    顶层 dict 若是 data 类容器或 detail 包裹则取内层 dict，否则原样返回；
    内层不含任何笔记内容键（_DETAIL_KEYS）→ None（错误包裹不放行）。"""
    if not raw:
        return None
    try:
        data = json.loads(raw)
    except ValueError:
        return None
    if not isinstance(data, dict):
        return None
    if data.get("success") is False:
        return None
    for key in _NESTED_KEYS:
        inner = data.get(key)
        if isinstance(inner, dict):
            data = inner or None
            break
    if not isinstance(data, dict):
        return None
    return data if any(k in data for k in _DETAIL_KEYS) else None


class XhsClient:
    """`mcporter` 客户端：search_notes → 小红书搜索笔记；fetch_detail → 单篇笔记全文。"""

    def __init__(self, cmd: str = "mcporter"):
        self.cmd = cmd

    def search_notes(self, keyword: str, limit: int = 5) -> list[dict] | None:
        with _CLI_LOCK:
            notes = _parse_items(_run_cli([
                self.cmd, "call", "xiaohongshu.xhs_search_feeds", f"keyword={keyword}",
                "--timeout", _MCPORTER_TIMEOUT_MS,
            ], timeout=XHS_CLI_TIMEOUT))
        if notes is None:
            return None
        return notes[:max(limit, 0)]

    def fetch_detail(self, feed_id: str, xsec_token: str | None = None) -> dict | None:
        """xiaohongshu.xhs_get_feed_detail：按 feed_id（及可选 xsec_token）取笔记全文。

        `_parse_items` 只认 list，详情是单个 dict，故走 `_parse_detail`；
        CLI 失败 / 非 JSON / 解析不出 dict → None（调用方跳过该篇）。
        """
        args = [self.cmd, "call", "xiaohongshu.xhs_get_feed_detail", f"feedId={feed_id}"]
        if xsec_token:
            args.append(f"xsecToken={xsec_token}")
        args += ["--timeout", _MCPORTER_TIMEOUT_MS]
        with _CLI_LOCK:
            return _parse_detail(_run_cli(args, timeout=XHS_CLI_TIMEOUT))

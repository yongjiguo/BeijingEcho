"""trip_agent.tools.flyai — flyai CLI 封装（机票 / 酒店 / POI 搜索）。

通过 subprocess 调 `flyai` CLI（默认 20s 超时），输出按 JSON 解析为 list[dict]。

失败语义（返回 None = 该维度可降级）：
- CLI 不存在 / 超时 / 非零退出 / 无 stdout
- 输出非 JSON
- 解析不出非空 list（含顶层包一层 {"data": [...]} 的 unwrap）

模块级 `_run_cli` / `_parse_items` 可被测试 monkeypatch。
"""
from __future__ import annotations

import json
import subprocess

CLI_TIMEOUT = 20


def _run_cli(cmd_args: list[str], timeout: int = CLI_TIMEOUT) -> str | None:
    """执行 CLI 返回 stdout；非零退出 / 超时 / 启动失败 / 输出非 JSON → None。"""
    try:
        proc = subprocess.run(cmd_args, capture_output=True, text=True, timeout=timeout)
    except (subprocess.TimeoutExpired, OSError):
        return None
    if proc.returncode != 0 or not proc.stdout:
        return None
    try:
        json.loads(proc.stdout)
    except ValueError:
        return None
    return proc.stdout


_KNOWN_LIST_KEYS = ("data", "results", "items", "flights", "hotels", "pois")


def _extract_list(data: object) -> list | None:
    """顶层 list 原样；顶层 dict 按已知键名顺序取 list 值字段（unwrap 一层）。

    已知键均无 list 值（含多个未知键 list 字段，如 {"errors": [...]}）→ None
    （保守降级，防止把错误列表当数据）。
    """
    if isinstance(data, list):
        return data
    if isinstance(data, dict):
        for key in _KNOWN_LIST_KEYS:
            value = data.get(key)
            if isinstance(value, list):
                return value
    return None


def _parse_items(raw: str | None) -> list[dict] | None:
    """stdout → list[dict]；解析不出非空 list 一律 None（flyai 维度空结果也降级为 None）。"""
    if not raw:
        return None
    try:
        items = _extract_list(json.loads(raw))
    except ValueError:
        return None
    return items if items else None


class FlyaiClient:
    """`flyai` CLI 客户端：search_flights / search_hotels / search_poi。"""

    def __init__(self, cmd: str = "flyai"):
        self.cmd = cmd

    def search_flights(self, origin: str, dest: str, dep_date: str) -> list[dict] | None:
        return _parse_items(_run_cli([
            self.cmd, "search-flight",
            "--origin", origin, "--destination", dest, "--dep-date", dep_date,
        ]))

    def search_hotels(self, dest: str, check_in: str, check_out: str) -> list[dict] | None:
        return _parse_items(_run_cli([
            self.cmd, "search-hotels",
            "--dest-name", dest, "--check-in-date", check_in, "--check-out-date", check_out,
        ]))

    def search_poi(self, city: str, category: str) -> list[dict] | None:
        return _parse_items(_run_cli([
            self.cmd, "search-poi",
            "--city-name", city, "--category", category,
        ]))

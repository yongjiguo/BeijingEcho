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
import os
import shutil
import subprocess
from pathlib import Path

CLI_TIMEOUT = 20

# npm 全局 bin 常见位置：服务进程的 PATH 往往不含它们（如 ~/.npm-global/bin），
# 直接 subprocess.run(["flyai", ...]) 会抛 OSError → 维度静默降级为空。
_CLI_DIRS = ("~/.npm-global/bin", "/usr/local/bin", "/opt/homebrew/bin")


def _resolve_cli(cmd: str) -> str:
    """把外部 CLI 名解析为可执行文件路径；解析不到原样返回（行为同旧版）。

    顺序：本来就是路径 → 环境变量 <CMD>_CLI → PATH 命中 → npm 全局 bin 常见目录。
    flyai 与 mcporter（xhs）共用本函数，一处修好两者的 PATH 问题。
    """
    if not cmd:
        return cmd
    if os.sep in cmd or Path(cmd).is_file():
        return cmd
    override = os.environ.get(cmd.upper().replace("-", "_") + "_CLI", "").strip()
    if override:
        return override
    found = shutil.which(cmd)
    if found:
        return found
    for folder in _CLI_DIRS:
        candidate = Path(folder).expanduser() / cmd
        if candidate.is_file():
            return str(candidate)
    return cmd


def _cli_env() -> dict:
    """子进程环境：把 CLI 目录与 node 常见目录补进 PATH。

    只解析出绝对路径还不够——flyai/mcporter 是 node 脚本（shebang `#!/usr/bin/env node`），
    若子进程 PATH 里没有 node，脚本照样起不来（exit 127）。故同时补齐 PATH。
    """
    env = dict(os.environ)
    parts = [p for p in env.get("PATH", "").split(os.pathsep) if p]
    for folder in _CLI_DIRS:
        full = str(Path(folder).expanduser())
        if full not in parts:
            parts.append(full)
    env["PATH"] = os.pathsep.join(parts)
    return env


def _run_cli(cmd_args: list[str], timeout: int = CLI_TIMEOUT) -> str | None:
    """执行 CLI 返回 stdout；非零退出 / 超时 / 启动失败 / 输出非 JSON → None。"""
    args = list(cmd_args)
    if args:
        args[0] = _resolve_cli(args[0])
    try:
        proc = subprocess.run(args, capture_output=True, text=True, timeout=timeout,
                              env=_cli_env())
    except (subprocess.TimeoutExpired, OSError):
        return None
    if proc.returncode != 0 or not proc.stdout:
        return None
    try:
        json.loads(proc.stdout)
    except ValueError:
        return None
    return proc.stdout


# 已知 list 值键名：flyai 实际返回 {"data": {"itemList": [...]}}；
# "feeds" 为小红书搜索包裹（{"success", "keyword", "count", "feeds": [...]}）
_KNOWN_LIST_KEYS = ("data", "results", "items", "flights", "hotels", "pois", "itemList", "feeds")
# 嵌套一层再找 list 的容器键（flyai/fliggy 的 {"data": {...}} 包裹）；
# "detail" 为小红书详情包裹（{"success", "detail": {...}}）
_NESTED_KEYS = ("data", "result", "response", "detail")


def _extract_list(data: object) -> list | None:
    """顶层 list 原样；顶层 dict 先按已知键名取 list 值，再向 data 类容器下钻一层。

    覆盖 flyai 真实形状 {"data": {"itemList": [...]}}（此前只认扁平 {"data": [...]}，
    导致拿到数据也判为 None）。已知键均无 list 且容器内也找不到 → None（保守降级，
    防止把 {"errors": [...]} 这类错误列表当数据）。
    """
    if isinstance(data, list):
        return data
    if isinstance(data, dict):
        for key in _KNOWN_LIST_KEYS:
            value = data.get(key)
            if isinstance(value, list):
                return value
        for key in _NESTED_KEYS:
            inner = data.get(key)
            if isinstance(inner, dict):
                found = _extract_list(inner)
                if found is not None:
                    return found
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

    def keyword_search(self, query: str) -> list[dict] | None:
        """关键词搜在售线路（B4 推荐反推）：keyword-search → _parse_items。"""
        return _parse_items(_run_cli([
            self.cmd, "keyword-search", "--query", query,
        ]))

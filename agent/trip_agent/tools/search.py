"""trip_agent.tools.search — Bing Web Search v7 兜底搜索。

GET https://api.bing.microsoft.com/v7.0/search?q=...，
头 `Ocp-Apim-Subscription-Key` 携带 API key（环境变量名由 api_key_env 决定，
默认 SEARCH_API_KEY），解析 webPages.value 为 list[dict]。

失败语义（返回 [] = 无数据）：未设 key / 网络失败 / 非 JSON / 结构不符。
模块级 `_http_get` 可被测试 monkeypatch。
"""
from __future__ import annotations

import json
import os
import urllib.error
import urllib.parse
import urllib.request

HTTP_TIMEOUT = 10
SEARCH_URL = "https://api.bing.microsoft.com/v7.0/search"


def _http_get(url: str, headers: dict[str, str] | None = None,
              timeout: int = HTTP_TIMEOUT) -> str | None:
    """GET 指定 URL 返回 body 文本；网络失败 / 超时 → None。"""
    req = urllib.request.Request(url, headers=headers or {})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.read().decode("utf-8", errors="replace")
    except (urllib.error.URLError, TimeoutError, OSError):
        return None


class SearchClient:
    """Bing Web Search v7 客户端：web_search(query)。"""

    def __init__(self, api_key_env: str = "SEARCH_API_KEY"):
        self.api_key_env = api_key_env

    def web_search(self, query: str) -> list[dict]:
        """通用搜索；未设 key / 失败 / 无数据一律返回 []。"""
        key = os.environ.get(self.api_key_env)
        if not key:
            return []
        url = SEARCH_URL + "?" + urllib.parse.urlencode({"q": query})
        raw = _http_get(url, headers={"Ocp-Apim-Subscription-Key": key})
        if raw is None:
            return []
        try:
            data = json.loads(raw)
        except ValueError:
            return []
        pages = data.get("webPages") if isinstance(data, dict) else None
        value = pages.get("value") if isinstance(pages, dict) else None
        return value if isinstance(value, list) else []

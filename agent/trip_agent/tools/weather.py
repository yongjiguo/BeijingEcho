"""trip_agent.tools.weather — wttr.in 天气预报（?format=j1）。

urllib.request GET（10s 超时，带浏览器类 User-Agent——wttr.in 对 curl 类 UA
返回非 JSON 文本）。j1 的 weather 数组取前 days 天，每天映射为
{"condition": ..., "high": ..., "low": ...}：
- high/low 用当天顶层 maxtempC / mintempC 转 int（j1 原始字符串，转失败保持原值）
- condition 取 hourly 中间条目的 weatherDesc[0].value

失败语义（返回 [] = 无数据）：网络失败 / 非 JSON / 结构不符。
模块级 `_http_get` 可被测试 monkeypatch。
"""
from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request

HTTP_TIMEOUT = 10
FORECAST_URL = "https://wttr.in/{city}?format=j1"
_USER_AGENT = "Mozilla/5.0 (compatible; trip-agent/1.0)"


def _http_get(url: str, timeout: int = HTTP_TIMEOUT) -> str | None:
    """GET 指定 URL 返回 body 文本；网络失败 / 超时 → None。"""
    req = urllib.request.Request(url, headers={"User-Agent": _USER_AGENT})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.read().decode("utf-8", errors="replace")
    except (urllib.error.URLError, TimeoutError, OSError):
        return None


def _condition_of(day: dict) -> str:
    hourly = day.get("hourly")
    if not isinstance(hourly, list) or not hourly:
        return ""
    mid = hourly[len(hourly) // 2]
    desc = mid.get("weatherDesc") if isinstance(mid, dict) else None
    if isinstance(desc, list) and desc and isinstance(desc[0], dict):
        return str(desc[0].get("value", ""))
    return ""


def _to_int(value: object) -> object:
    """温度转 int（j1 原始字符串 "3"/"-5" → 3/-5）；空值/转失败保持原值。"""
    try:
        return int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return value


def _map_days(data: object, days: int) -> list[dict]:
    """j1 JSON → [{"condition", "high", "low"}] × days；结构不符 → []。"""
    if not isinstance(data, dict):
        return []
    weather = data.get("weather")
    if not isinstance(weather, list):
        return []
    mapped = []
    for day in weather[:max(days, 0)]:
        if isinstance(day, dict):
            mapped.append({
                "condition": _condition_of(day),
                "high": _to_int(day.get("maxtempC")),
                "low": _to_int(day.get("mintempC")),
            })
    return mapped


class WeatherClient:
    """wttr.in 客户端：get_forecast(city, days)。"""

    def get_forecast(self, city: str, days: int) -> list[dict]:
        """城市 days 天预报；失败返回 []。"""
        raw = _http_get(FORECAST_URL.format(city=urllib.parse.quote(city, safe="")))
        if raw is None:
            return []
        try:
            data = json.loads(raw)
        except ValueError:
            return []
        return _map_days(data, days)

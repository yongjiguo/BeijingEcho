"""trip_agent.tools.weather — 天气预报（Open-Meteo 主路径 + wttr.in 兜底）。

主路径 Open-Meteo（免费无 key）：geocoding 中文地名 → 经纬度，再取 forecast
逐日预报（最多 16 天），WMO 天气码映射为中文天气。geocoding 未命中
（results 缺失/空/None）时直接返回 []，不请求 forecast URL。
兜底 wttr.in（?format=j1，最多 3 天）：j1 的 weather 数组取前 days 天。

两个源每天均映射为 {"condition": ..., "high": ..., "low": ...}：
- Open-Meteo：condition 用 WMO 码查 WMO_TEXT（未知码 → "多云"），high/low
  用 temperature_2m_max/min 转 int（转失败保持原值）
- wttr.in：condition 取 hourly 中间条目的 weatherDesc[0].value；high/low 用
  当天顶层 maxtempC / mintempC 转 int（j1 原始字符串，转失败保持原值）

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
GEOCODING_URL = "https://geocoding-api.open-meteo.com/v1/search"
OM_FORECAST_URL = "https://api.open-meteo.com/v1/forecast"
_USER_AGENT = "Mozilla/5.0 (compatible; trip-agent/1.0)"

# WMO 4680 天气码 → 中文天气；未知码兜底「多云」
WMO_TEXT: dict[int, str] = {
    0: "晴",
    1: "多云", 2: "多云",
    3: "阴",
    45: "雾", 48: "雾",
    51: "毛毛雨", 52: "毛毛雨", 53: "毛毛雨", 54: "毛毛雨", 55: "毛毛雨", 56: "毛毛雨", 57: "毛毛雨",
    61: "小雨",
    63: "中雨",
    65: "大雨", 80: "大雨", 81: "大雨", 82: "大雨",
    66: "冻雨", 67: "冻雨",
    71: "雪", 72: "雪", 73: "雪", 74: "雪", 75: "雪", 76: "雪", 77: "雪", 85: "雪", 86: "雪",
    95: "雷阵雨", 96: "雷阵雨", 97: "雷阵雨", 98: "雷阵雨", 99: "雷阵雨",
}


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


def _open_meteo(city: str, days: int) -> list[dict]:
    """Open-Meteo 主路径：geocoding → forecast 逐日映射（最多 16 天）。

    geocoding 未命中（results 缺失/空/None/非 JSON）→ []，不请求 forecast URL；
    forecast 的 daily 缺失/非 dict/None/非 JSON → []。
    """
    geo_url = (f"{GEOCODING_URL}?name={urllib.parse.quote(city, safe='')}"
               f"&count=1&language=zh&format=json")
    raw = _http_get(geo_url)
    if raw is None:
        return []
    try:
        geo = json.loads(raw)
    except ValueError:
        return []
    results = geo.get("results") if isinstance(geo, dict) else None
    if not results:
        return []
    loc = results[0]
    if not isinstance(loc, dict):
        return []
    lat, lon = loc.get("latitude"), loc.get("longitude")
    if not isinstance(lat, (int, float)) or not isinstance(lon, (int, float)):
        return []  # 坐标缺失/非法 → 免无效请求，落 wttr 兜底
    fc_url = (f"{OM_FORECAST_URL}?latitude={lat}&longitude={lon}"
              f"&daily=weather_code,temperature_2m_max,temperature_2m_min"
              f"&forecast_days={min(max(days, 0), 16)}&timezone=Asia/Shanghai")
    raw = _http_get(fc_url)
    if raw is None:
        return []
    try:
        data = json.loads(raw)
    except ValueError:
        return []
    daily = data.get("daily") if isinstance(data, dict) else None
    if not isinstance(daily, dict):
        return []
    times = daily.get("time")
    if not isinstance(times, list):
        return []
    codes = daily.get("weather_code") or []
    tmaxs = daily.get("temperature_2m_max") or []
    tmins = daily.get("temperature_2m_min") or []
    mapped = []
    for i, _ in enumerate(times):
        mapped.append({
            "condition": WMO_TEXT.get(codes[i] if i < len(codes) else None, "多云"),
            "high": _to_int(tmaxs[i] if i < len(tmaxs) else None),
            "low": _to_int(tmins[i] if i < len(tmins) else None),
        })
    return mapped


class WeatherClient:
    """天气客户端（Open-Meteo 主路径，wttr.in 兜底）：get_forecast(city, days)。"""

    def get_forecast(self, city: str, days: int) -> list[dict]:
        """城市 days 天预报；Open-Meteo 有数据先返回，否则走 wttr.in；失败返回 []。"""
        om_days = _open_meteo(city, days)
        if om_days:
            return om_days
        raw = _http_get(FORECAST_URL.format(city=urllib.parse.quote(city, safe="")))
        if raw is None:
            return []
        try:
            data = json.loads(raw)
        except ValueError:
            return []
        return _map_days(data, days)

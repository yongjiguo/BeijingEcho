# agent/trip_agent/render/html.py
"""HTML renderer: thin wrapper that reuses travel-planner generate.py as-is."""
import pathlib

import trip_agent.assets.generate as g


def render_html(trip_data: dict, out_path: pathlib.Path, lang: str = "zh",
                weather_daily: list[dict] | None = None) -> pathlib.Path:
    """Normalize trip_data in place, render via generate.py, write out_path, return it.

    weather_daily（可选）：采集侧逐日温度，传入 normalize 使 days[].weather 的
    high/low 缺失时被回填（消灭页面 `undefined°`）；缺省 None 时行为与旧版一致。
    """
    warnings = []  # normalize 的告警忽略不抛
    g.normalize(trip_data, warnings, weather_daily)
    html_text = g.render(trip_data, lang)
    out_path = pathlib.Path(out_path)
    out_path.write_text(html_text, encoding="utf-8")
    return out_path


def render_review(trip_data: dict, out_path: pathlib.Path, lang: str = "zh",
                  weather_daily: list[dict] | None = None) -> pathlib.Path:
    """Normalize in place, render the editable review page, return the actual versioned path.

    评审模式（agent 版评审闭环）：页面 = 正式模板 + 注入评审层（review-layer.html）。
    文件名按 stem 自动带版本号（plan-review-v1.html、v2 …），旧版由 emit_review 清理。
    """
    warnings = []
    g.normalize(trip_data, warnings, weather_daily)
    page = g.render(trip_data, lang)
    budget = trip_data.get("budget") or {}
    out_path = pathlib.Path(out_path)
    stem = g.REVIEW_TAIL_RE.sub("", out_path.stem)
    version = g.next_review_version(str(out_path.parent), stem)
    g.emit_review(page, str(out_path), lang, budget, warnings, False)
    return out_path.parent / ("%s-v%d.html" % (stem, version))

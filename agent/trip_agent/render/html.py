# agent/trip_agent/render/html.py
"""HTML renderer: thin wrapper that reuses travel-planner generate.py as-is."""
import pathlib

import trip_agent.assets.generate as g


def render_html(trip_data: dict, out_path: pathlib.Path, lang: str = "zh") -> pathlib.Path:
    """Normalize trip_data in place, render via generate.py, write out_path, return it."""
    warnings = []  # normalize 的告警忽略不抛
    g.normalize(trip_data, warnings)
    html_text = g.render(trip_data, lang)
    out_path = pathlib.Path(out_path)
    out_path.write_text(html_text, encoding="utf-8")
    return out_path

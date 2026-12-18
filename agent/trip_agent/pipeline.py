"""trip_agent.pipeline — M1 管线编排：N3 采集 → N4 精选+编排 → N5 渲染+验收。

run_pipeline 顺序（Task 8 审查裁决）：collect（内部发 n3 事件）→
events("n4") 开始 → distill → build_itinerary → 防御性 validate_trip →
events("n4") 结束 → events("n5") 开始 → render_html（normalize 原地改写
trip_data）→ render_markdown → 写 tripData.json → verify_page →
events("n5") 结束 → PipelineResult。normalize 后同一 dict 贯穿 md/json/
verify 三产物，保证一致；verify 在文件产出后调用。

CLI（Task 11 消费入口）：
    python -m trip_agent.pipeline --req <req.json> --out <dir> [--db <kb.sqlite>]
- req.json：TripRequest 九字段 asdict 形状，缺字段给默认值
  （children=0, elders=0, budget=None, preferences=[]），fields 反射构造
- 事件默认打印 stderr，格式 "<NODE>|<message>"（如 n3|开始采集）
- --db 缺省 agent/kb.sqlite；退出码：成功 0，ItineraryError/异常 1（错误到 stderr）
"""
from __future__ import annotations

import argparse
import json
import sys
from dataclasses import dataclass, fields
from pathlib import Path
from typing import Callable

from .collect import collect
from .distill import DigestCard, distill
from .kb import KB
from .llm import LLM, LLMError, LLMParseError
from .models import TripRequest
from .plan import ItineraryError, TranslateError, build_itinerary, translate_tripdata
from .render.html import render_html
from .render.markdown import render_markdown
from .tools import Tools
from .validate import validate_trip
from .verify import VerifyReport, verify_page

EventFn = Callable[[str, str], None]
DEFAULT_DB = Path("agent/kb.sqlite")


@dataclass
class PipelineResult:
    """管线产物（Task 11 消费）。trip_data 为 normalize 后的最终 dict。

    en_html_path/en_md_path：英文版行程产物（N5 英文版子步骤产出）；
    翻译失败降级跳过时为 None（英文版失败绝不阻塞中文主产物）。
    """

    trip_data: dict
    html_path: Path
    md_path: Path
    verify: VerifyReport
    digest: DigestCard
    en_html_path: Path | None = None
    en_md_path: Path | None = None


def run_pipeline(req: TripRequest, kb: KB, tools: Tools, llm: LLM,
                 workdir: Path, events: EventFn) -> PipelineResult:
    """N3→N4→N5 全管线：采集 → 精选 → 编排 → 渲染 → 验收。"""
    workdir = Path(workdir)
    workdir.mkdir(parents=True, exist_ok=True)

    bundle = collect(req, kb, tools, workdir, events)  # n3 事件由 collect 发

    events("n4", "精选与编排开始")
    digest = distill(bundle, req)
    insights = kb.rules_for(req.destination)  # 偏好规则：全局 + 目的地（M2b-1）
    trip_data = build_itinerary(req, digest, llm, insights=insights)
    issues = validate_trip(trip_data)  # 防御终检：build_itinerary 返回前已验证，理论为空
    if issues:
        raise ItineraryError(issues, attempts=1, detail="管线终检意外未通过")
    events("n4", "行程编排完成")

    events("n5", "渲染与验收开始")
    html_path = render_html(trip_data, workdir / "plan.html")  # 原地 normalize
    md_path = workdir / "plan.md"
    md_path.write_text(render_markdown(trip_data), encoding="utf-8")
    (workdir / "tripData.json").write_text(
        json.dumps(trip_data, ensure_ascii=False, indent=2), encoding="utf-8")
    report = verify_page(html_path, trip_data)

    # 英文版子步骤：翻译 → 双渲染（plan-en.html + plan-en.md）。失败降级跳过
    # （TranslateError/LLMError/LLMParseError），绝不阻塞中文主产物。
    en_html_path: Path | None = None
    en_md_path: Path | None = None
    events("n5", "生成英文版…")
    try:
        en_data = translate_tripdata(trip_data, llm)
        en_html_path = render_html(en_data, workdir / "plan-en.html", lang="en")
        en_md_path = workdir / "plan-en.md"
        en_md_path.write_text(render_markdown(en_data, lang="en"), encoding="utf-8")
    except (TranslateError, LLMError, LLMParseError):
        events("n5", "英文版生成失败（不影响中文版）")

    events("n5", "渲染与验收完成")

    return PipelineResult(trip_data=trip_data, html_path=html_path,
                          md_path=md_path, verify=report, digest=digest,
                          en_html_path=en_html_path, en_md_path=en_md_path)


def load_request(path: Path) -> TripRequest:
    """req.json（TripRequest asdict 形状）→ TripRequest；缺字段给默认值。"""
    payload = json.loads(Path(path).read_text(encoding="utf-8"))
    names = {f.name for f in fields(TripRequest)}
    kwargs = {k: payload[k] for k in names if k in payload}
    kwargs.setdefault("children", 0)
    kwargs.setdefault("elders", 0)
    kwargs.setdefault("budget", None)
    kwargs.setdefault("preferences", [])
    return TripRequest(**kwargs)


def _stderr_events(node: str, message: str) -> None:
    print(f"{node}|{message}", file=sys.stderr)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="trip_agent.pipeline",
        description="旅行规划 M1 管线：N3 采集 → N4 精选编排 → N5 渲染验收")
    parser.add_argument("--req", required=True, type=Path,
                        help="行程请求 JSON（TripRequest asdict 形状）")
    parser.add_argument("--out", required=True, type=Path, help="产物输出目录")
    parser.add_argument("--db", type=Path, default=DEFAULT_DB,
                        help="知识库 SQLite 路径（缺省 agent/kb.sqlite）")
    args = parser.parse_args(argv)
    try:
        req = load_request(args.req)
        result = run_pipeline(req, KB(args.db), Tools(), LLM(),
                              args.out, _stderr_events)
    except Exception as exc:  # ItineraryError / LLMError / IO 等一律退出码 1
        print(f"pipeline 失败：{exc}", file=sys.stderr)
        return 1
    print(f"pipeline 完成：{result.html_path} | {result.md_path}"
          f" | verify.passed={result.verify.passed}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

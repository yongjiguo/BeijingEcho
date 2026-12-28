"""trip_agent.pipeline — M1 管线编排：N3 采集 → N4 精选+编排 → N5 渲染+验收。

run_pipeline 顺序（Task 8 审查裁决）：collect（内部发 n3 事件）→
events("n4") 开始 → distill → build_itinerary → 防御性 validate_trip →
events("n4") 结束 → events("n5") 开始 → render_html（normalize 原地改写
trip_data）→ render_markdown → 写 tripData.json → verify_page →
events("n5") 结束 → PipelineResult。normalize 后同一 dict 贯穿 md/json/
verify 三产物，保证一致；verify 在文件产出后调用。

耗时打点（深度模式 Task 3）：collect / distill / validate / render / en 各环节
退出时发 timing 事件（events("timing", json)，stage + seconds，异常也发）；
编排各次尝试由 build_itinerary 发 orchestrate.attempt<N>，采集各路由 collect 发
collect.<路>。两种模式都打（普通模式是时间账单的对照基线），既有事件零变化。

可靠度声明（深度模式 Task 4，E7）：enhancements.declare 为真时，防御性 validate 之后
由 declare_mode 机械写入 trip_data["generationMode"]="deep" 与
trip_data["reliability"]（collect 的 bundle.reliability 原样复制，不经 LLM）；英文版
（run_pipeline 英文块与 finalize_review 定版块）翻译后经 inherit_declarations 回填两键
（LLM 会把等级值译成英文，模板映射依赖中文等级键）。普通模式两键不存在，行为零变化。

CLI（Task 11 消费入口）：
    python -m trip_agent.pipeline --req <req.json> --out <dir> [--db <kb.sqlite>]
- req.json：TripRequest asdict 形状（十字段，hotel 可选），缺字段给默认值
  （children=0, elders=0, budget=None, preferences=[], hotel=None），fields 反射构造
- 事件默认打印 stderr，格式 "<NODE>|<message>"（如 n3|开始采集；timing|{"stage":…}）
- --db 缺省 agent/kb.sqlite；退出码：成功 0，ItineraryError/异常 1（错误到 stderr）
"""
from __future__ import annotations

import argparse
import json
import sys
from dataclasses import dataclass, fields
from pathlib import Path
from typing import Callable

from .cancel import CancelToken, PipelineCancelled
from .collect import collect
from .distill import DigestCard, distill
from .enhancements import Enhancements, deep_preset, normal_preset  # 再导出：调用方可从 pipeline 导入
from .kb import KB
from .llm import LLM, LLMError, LLMParseError
from .models import TripRequest
from .plan import ItineraryError, TranslateError, build_itinerary, translate_tripdata
from .render.html import render_html, render_review
from .render.markdown import render_markdown
from .timing import timed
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

    评审模式（run_pipeline(..., review=True)）：只产 tripData.json + 评审页
    （review_path）；正式页三件套与英文版一律为 None，延后到定版
    （finalize_review）才生成——硬约束门禁：未定版不生成任何正式页。
    """

    trip_data: dict
    html_path: Path | None = None
    md_path: Path | None = None
    verify: VerifyReport | None = None
    digest: DigestCard | None = None
    en_html_path: Path | None = None
    en_md_path: Path | None = None
    review_path: Path | None = None


@dataclass
class FinalizeResult:
    """定版产物：中英正式页（plan.html / plan.md / plan-en.html / plan-en.md）。"""

    html_path: Path
    md_path: Path
    verify: VerifyReport
    en_html_path: Path | None = None
    en_md_path: Path | None = None


def declare_mode(trip_data: dict, reliability: dict[str, str]) -> None:
    """E7 可靠度声明（深度模式）：机械汇总写入 tripData，不经 LLM。

    写 trip_data["generationMode"] = "deep" 与 trip_data["reliability"] = dict(reliability)
    （键 = collect 维度名 flights/hotels/poi_facts/weather/xhs_notes，值 ∈ 实查/实查(缓存)/
    参考/估算/本地游，按 collect 固定顺序）。两键随数据走完初稿 → 英文版 → 定版：
    tripData.json 落盘，模板按 generationMode 显示深度徽章、按 reliability 渲染声明区。
    普通模式不调用本函数——tripData 键集合与引入前一致。
    """
    trip_data["generationMode"] = "deep"
    trip_data["reliability"] = dict(reliability)


def inherit_declarations(en_data: dict, trip_data: dict) -> None:
    """英文版回填声明两键（原值覆盖，非仅补缺）。

    translate_tripdata 经 LLM 翻译，会把等级值译成英文（如 参考 → Reference），而模板的
    等级→标签/class 映射依赖中文等级键，故 en_data 无条件取 trip_data 的原值。
    trip_data 不含某键（普通模式）时不写——英文 tripData 键集合同样不变。
    run_pipeline 英文块与 finalize_review 定版块两处都要调用。reliability 取拷贝，
    不与中文版共享同一引用（任一侧后续改动不串到另一侧）。
    """
    for key in ("generationMode", "reliability"):
        if key in trip_data:
            en_data[key] = dict(trip_data[key]) if key == "reliability" else trip_data[key]


def run_pipeline(req: TripRequest, kb: KB, tools: Tools, llm: LLM,
                 workdir: Path, events: EventFn,
                 cancel: CancelToken | None = None,
                 review: bool = False,
                 history: list[dict] | None = None,
                 enhancements: Enhancements | None = None) -> PipelineResult:
    """N3→N4→N5 全管线：采集 → 精选 → 编排 → 渲染 → 验收。

    cancel（可选，Task 2）：传入 CancelToken 时在若干检查点协作式取消——已取消
    则抛 PipelineCancelled（api 规划 worker 捕获后静默收尾，且不落地最终产物）。
    缺省 None 时与旧版逐字一致（零取消检查点开销、产物照常产出）。

    review（可选，评审闭环）：True 时 N5 只产 tripData.json + 评审页
    （plan-review-vN.html），不产 plan.html / plan.md / plan-en.*（硬约束门禁：
    未定版不生成任何正式页）；正式页改由 finalize_review 在定版时生成。

    history（可选，2026-12-24 修）：最近对话（含摘要与用户修正）——行程级修正
    只活在对话里，透传给 N4 编排，正式行程才能与最新摘要/修正一致。

    enhancements（可选，深度模式 Task 2）：增强项开关，原样透传给 collect /
    distill / build_itinerary；缺省 None → normal_preset()（全关），行为与引入前
    逐字一致。declare 为真时（Task 4，E7）在防御性 validate 之后写声明两键
    （declare_mode），英文版块回填（inherit_declarations）；普通模式不写。

    耗时打点（深度模式 Task 3）：collect / distill / validate / render / en 各环节
    退出时经 events 发 timing 事件（异常路径也发）；events 透传给 collect（各路）
    与 build_itinerary（编排各次尝试）。两种模式都打，既有事件零变化。
    """
    workdir = Path(workdir)
    workdir.mkdir(parents=True, exist_ok=True)
    enhancements = enhancements or normal_preset()

    if cancel is not None:                       # ① 进入 collect 前
        cancel.raise_if_cancelled()

    with timed(events, "collect"):
        bundle = collect(req, kb, tools, workdir, events,  # n3 事件由 collect 发
                         enhancements=enhancements)

    events("n4", "精选与编排开始")
    if cancel is not None:                       # ② collect 之后（N4 LLM 编排前）
        cancel.raise_if_cancelled()
    with timed(events, "distill"):
        digest = distill(bundle, req, enhancements=enhancements)
    if enhancements.is_deep:                      # n4 子步骤（2026-12-28，仅深度）
        events("n4s.distill", "精选卡就绪")
    insights = kb.rules_for(req.destination)  # 偏好规则：全局 + 目的地（M2b-1）
    trip_data = build_itinerary(req, digest, llm, insights=insights,
                                history=history, enhancements=enhancements,
                                events=events)  # 编排各次尝试 orchestrate.attempt<N>
    with timed(events, "validate"):
        issues = validate_trip(trip_data)  # 防御终检：build_itinerary 返回前已验证，理论为空
        if issues:
            raise ItineraryError(issues, attempts=1, detail="管线终检意外未通过")
    if enhancements.declare:                      # E7：机械汇总写入 tripData（不经 LLM）
        declare_mode(trip_data, bundle.reliability)
    events("n4", "行程编排完成")

    if cancel is not None:                       # ③ build_itinerary 之后（N5 前）
        cancel.raise_if_cancelled()

    events("n5", "渲染与验收开始")
    if review:
        # 评审模式：只落 tripData.json + 评审页；正式页延后到定版（硬约束门禁）
        json_path = workdir / "tripData.json"
        json_tmp = workdir / "tripData.json.tmp"
        with timed(events, "render"):
            review_path = render_review(trip_data, workdir / "plan-review.html",
                                        weather_daily=digest.weather_daily)  # 原地 normalize
            json_tmp.write_text(json.dumps(trip_data, ensure_ascii=False, indent=2),
                                encoding="utf-8")
            if cancel is not None:                   # ④ 评审产物落盘（rename）前
                try:
                    cancel.raise_if_cancelled()
                except PipelineCancelled:
                    json_tmp.unlink(missing_ok=True)
                    review_path.unlink(missing_ok=True)
                    raise
            json_tmp.replace(json_path)
        events("n5", "行程初稿已生成，等待评审")
        return PipelineResult(trip_data=trip_data, review_path=review_path, digest=digest)

    # 产物保护：先写 .tmp 临时名，取消检查通过后再 rename 正式名——取消发生时
    # workdir 内既无 plan.html/plan.md/tripData.json 正式产物，也无 .tmp 残留。
    html_path = workdir / "plan.html"
    md_path = workdir / "plan.md"
    json_path = workdir / "tripData.json"
    html_tmp = workdir / "plan.html.tmp"
    md_tmp = workdir / "plan.md.tmp"
    json_tmp = workdir / "tripData.json.tmp"
    tmp_paths = (html_tmp, md_tmp, json_tmp)
    with timed(events, "render"):
        render_html(trip_data, html_tmp, weather_daily=digest.weather_daily)  # 原地 normalize（逐日温度回填）
        md_tmp.write_text(render_markdown(trip_data), encoding="utf-8")
        json_tmp.write_text(json.dumps(trip_data, ensure_ascii=False, indent=2),
                            encoding="utf-8")

        if cancel is not None:                       # ④ 渲染产物落盘（rename）前
            try:
                cancel.raise_if_cancelled()
            except PipelineCancelled:
                for path in tmp_paths:               # 清理临时文件，绝不落地半成品
                    path.unlink(missing_ok=True)
                raise

        html_tmp.replace(html_path)
        md_tmp.replace(md_path)
        json_tmp.replace(json_path)
        report = verify_page(html_path, trip_data)

    # 英文版子步骤：翻译 → 双渲染（plan-en.html + plan-en.md）。失败降级跳过
    # （TranslateError/LLMError/LLMParseError），绝不阻塞中文主产物。
    en_html_path: Path | None = None
    en_md_path: Path | None = None
    if cancel is not None:                       # ⑤ 英文版子步骤前
        cancel.raise_if_cancelled()
    events("n5", "生成英文版…")
    with timed(events, "en"):                    # 成功与降级两条路径都打点（包在 try 外）
        try:
            en_data = translate_tripdata(trip_data, llm)
            inherit_declarations(en_data, trip_data)  # E7：英文版回填声明两键（普通模式不写）
            en_html_path = render_html(en_data, workdir / "plan-en.html", lang="en",
                                       weather_daily=digest.weather_daily)
            en_md_path = workdir / "plan-en.md"
            en_md_path.write_text(render_markdown(en_data, lang="en"), encoding="utf-8")
        except (TranslateError, LLMError, LLMParseError):
            events("n5", "英文版生成失败（不影响中文版）")

    events("n5", "渲染与验收完成")

    return PipelineResult(trip_data=trip_data, html_path=html_path,
                          md_path=md_path, verify=report, digest=digest,
                          en_html_path=en_html_path, en_md_path=en_md_path)


def finalize_review(workdir: Path, llm: LLM, events: EventFn,
                    cancel: CancelToken | None = None) -> FinalizeResult:
    """定版：由 workdir/tripData.json 产出中英正式页（评审门禁放行后的唯一出口）。

    评审模式（run_pipeline(review=True)）只产 tripData.json + 评审页；用户点
    「最终定版」后由本函数生成 plan.html / plan.md / plan-en.html / plan-en.md。
    英文版翻译失败降级跳过（绝不阻塞中文正式页）。tripData 含 E7 声明两键
    （深度模式）时英文版经 inherit_declarations 回填；普通模式不含、不写。
    """
    workdir = Path(workdir)
    json_path = workdir / "tripData.json"
    if not json_path.is_file():
        raise FileNotFoundError("缺少 tripData.json：%s" % json_path)
    trip_data = json.loads(json_path.read_text(encoding="utf-8"))

    if cancel is not None:
        cancel.raise_if_cancelled()
    events("n5", "定版：生成中英正式页…")

    html_path = workdir / "plan.html"
    md_path = workdir / "plan.md"
    render_html(trip_data, html_path)
    md_path.write_text(render_markdown(trip_data), encoding="utf-8")
    report = verify_page(html_path, trip_data)

    en_html_path: Path | None = None
    en_md_path: Path | None = None
    try:
        en_data = translate_tripdata(trip_data, llm)
        inherit_declarations(en_data, trip_data)  # E7：定版英文页同样回填（普通模式不写）
        en_html_path = render_html(en_data, workdir / "plan-en.html", lang="en")
        en_md_path = workdir / "plan-en.md"
        en_md_path.write_text(render_markdown(en_data, lang="en"), encoding="utf-8")
    except (TranslateError, LLMError, LLMParseError) as exc:
        # 降级不静默（2026-12-25 修）：此前失败详情（校验 issues/解析错误）完全
        # 不留痕，排障只能烧 token 重跑复现（plan-bbd38a35 实录：门票金额漂移
        # 两轮重试耗尽，根因靠手动复现才拿到）。
        print(f"[finalize] 英文版生成失败（不影响中文版）：{exc!r}", file=sys.stderr)
        events("n5", "英文版生成失败（不影响中文版）")

    events("n5", "定版完成")
    return FinalizeResult(html_path=html_path, md_path=md_path, verify=report,
                          en_html_path=en_html_path, en_md_path=en_md_path)


def load_request(path: Path) -> TripRequest:
    """req.json（TripRequest asdict 形状）→ TripRequest；缺字段给默认值。"""
    payload = json.loads(Path(path).read_text(encoding="utf-8"))
    names = {f.name for f in fields(TripRequest)}
    kwargs = {k: payload[k] for k in names if k in payload}
    kwargs.setdefault("origin", None)
    kwargs.setdefault("children", 0)
    kwargs.setdefault("elders", 0)
    kwargs.setdefault("budget", None)
    kwargs.setdefault("preferences", [])
    kwargs.setdefault("hotel", None)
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

"""trip_agent.api — M2a FastAPI SSE 服务：对话/规划路由 + 管线桥接 + 测试页。

路由（Task 6 冒烟消费，接口契约逐字锁定）：
- POST /api/chat {"session_id": str|None, "message": str} → text/event-stream：
  无 session_id 先建会话 → store 取 state+recent_messages(6) → chat_turn →
  apply_patch → save_state → add_message(user+assistant) → SSE：message(reply)
  + state → N2 硬门：destination 缺失且 candidates_needed → recommend →
  candidates 事件；state.is_ready() 且消息命中确认词（_is_confirm）→
  message("要素齐了，开始为你规划") + 起规划（同 /api/plan 逻辑桥接
  progress/result/error）；is_ready 但未确认 → message 确认等待文案，不自动
  开工（用户实测反馈修复：防"追问可选项"与"自动开工"先后矛盾）。
  硬门以状态机 destination 缺失为准，不只依赖 candidates_needed 字段。
- POST /api/plan {"session_id": str, "destination_choice": str|None}：
  destination_choice 非空时回填 state.destination → 后台 ThreadPoolExecutor
  线程跑 pipeline.run_pipeline，queue.Queue 桥接 events → SSE：progress 逐条
  yield → 成功 set_plan_dir + result（plan_url=/t/<dir名>）；异常 → error
  事件正常收尾（不悬挂连接）。
- GET /t/{dir_name} → runs_dir/<dir_name>/plan.html（FileResponse；目录名
  白名单 ^[a-zA-Z0-9-]+$ 防路径遍历）
- GET /t/{dir_name}/{filename} → 同目录产物文件（英文版共生成 M2a 重构：
  filename 精确白名单 plan.html/plan.md/plan-en.html/plan-en.md；.md 出
  text/markdown; charset=utf-8——「复制文字版」与英文文字版数据源）
- GET / → agent/api/static/index.html 测试页（Cache-Control: no-cache 防
  浏览器缓存旧版前端）

SSE 事件协议 6 种（data 均为 JSON）：message {role,text} / state {requirement
九字段,missing,session_id} / candidates {candidates 五键,reply} /
progress {node,message} / result {plan_url,summary,detail{title,date_range,
days,travelers,total,per_person,weather_summary,budget_reliability_note,
usage——UI 摘要卡数据源，无值字段省略；usage 为本次规划 LLM 总消耗
{prompt_tokens,completion_tokens,total_tokens}，fake 路径全 0}} /
error {message,usage（同上，失败也透出已烧 token 量；queue 超时分支除外——
worker 仍在跑，并发读累计值不安全）}。

并发与线程约束（Task 4 审查裁决）：SessionStore **禁止跨线程共享单例**——
每请求在 handler 线程新建实例用完即弃；后台规划线程内 KB/Tools/LLM 懒构造
（工厂函数可 monkeypatch 注入测试替身）；SSE 生成器内落库同样新建实例。
pipeline 调用形式固定为 `from trip_agent import pipeline` +
`pipeline.run_pipeline(...)` 属性访问（保证测试可注入 pipe_mod.run_pipeline）。

启动：`cd agent && .venv/bin/uvicorn trip_agent.api:app --port 8000`。
"""
from __future__ import annotations

import json
import queue
import re
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel

from trip_agent import chat as chat_mod
from trip_agent import pipeline
from trip_agent.kb import KB
from trip_agent.recommend import recommend_destinations
from trip_agent.requirement import RequirementState
from trip_agent.session_store import SessionStore
from trip_agent.tools import Tools

_DIR_NAME_RE = re.compile(r"^[a-zA-Z0-9-]+$")
# /t/{dir}/{filename} 文件名精确白名单（英文版共生成 M2a）：只放行四种管线产物，
# 防 /t/plan-x/../../etc/passwd 类路径遍历与任意文件读取
_PLAN_FILES = ("plan.html", "plan.md", "plan-en.html", "plan-en.md")
# session_id 白名单（Task 5 审查裁决）：workdir = runs_dir / f"plan-{sid[:8]}"
# 恶意 sid（如 "../.."）可路径注入上跳写 runs 父目录，故 chat/plan 入口强校验
_SESSION_ID_RE = re.compile(r"^[a-zA-Z0-9]{1,32}$")
STATIC_DIR = Path(__file__).resolve().parent.parent / "api" / "static"
# 缺陷修复（用户反馈2）：runs/db/kb 路径一律基于本文件位置绝对化——旧版用
# Path("agent/runs") 相对 cwd，README 指引 `cd agent && uvicorn` 启动时解析为
# agent/agent/runs（不存在）→ /t/* 全 404"打不开"；绝对化后任意 cwd 均可达
AGENT_DIR = Path(__file__).resolve().parent.parent
PLAN_WORKERS = 2  # 后台规划线程池上限（本地单用户）
PIPELINE_QUEUE_TIMEOUT = 600.0  # 单条桥接事件最长等待（LLM 300s 超时 × 多阶段余量）
READY_MESSAGE = "要素齐了，开始为你规划"
# 方案 A（用户验收反馈）：要素齐但未确认时的等待文案（须含"预算未填按舒适档"说明）
CONFIRM_WAIT_MESSAGE = ("核心要素齐了，随时可以开始规划～预算没填的话我会按舒适档安排。"
                        "点击下方按钮或回复「开始」即可。")
HISTORY_LIMIT = 6  # N1 滚动窗口（chat.HISTORY_MAX_TURNS 同口径）

# 确认意图关键词（方案 A + 收紧裁决）：高置信多字词，子串匹配任一命中即确认。
# 删除单字/短子串"行"/"ok"/"go"（误命中率高："行程改成5天"含"行"、"good"含"go"
# 会被误判确认直接开工）；"规划"→"规划吧"、"可以"剔除（"不可以"含"可以"）。
_CONFIRM_WORDS = ("开始", "开始吧", "规划吧", "好的", "确认", "没问题", "就这么定")

_SSE_HEADERS = {"Cache-Control": "no-cache"}


def _is_confirm(text: str) -> bool:
    """确认词判定：要素齐后须用户显式确认才起规划（防追问与自动开工矛盾）。"""
    lowered = (text or "").lower()
    return any(word in lowered for word in _CONFIRM_WORDS)


class ChatBody(BaseModel):
    """POST /api/chat 请求体。"""

    session_id: str | None = None
    message: str


class PlanBody(BaseModel):
    """POST /api/plan 请求体。"""

    session_id: str
    destination_choice: str | None = None


def _sse(event: str, payload: dict) -> str:
    """单条 SSE 帧（data 为单行 JSON，客户端按空行分块）。"""
    return f"event: {event}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"


def _default_tools() -> Tools:
    """工具集懒构造工厂（monkeypatch api_mod._default_tools 注入测试替身）。"""
    return Tools()


def _default_kb(kb_path: Path) -> KB:
    """知识库懒构造工厂：每规划任务新建实例（sqlite 连接不跨线程共享）。"""
    return KB(kb_path)


def _state_event(state: RequirementState, sid: str) -> str:
    """state 事件帧：九字段 requirement + 缺失清单 + session_id。"""
    return _sse("state", {
        "requirement": asdict(state),
        "missing": state.missing_core(),
        "session_id": sid,
    })


def _result_detail(td: dict) -> dict:
    """result 事件 detail 组装（UI 摘要卡数据源）：字段全部从 trip_data 取，
    各键 .get 兜底（测试 fake 常给极简 trip_data），无值字段省略不炸。"""
    detail = {}
    if td.get("title"):
        detail["title"] = td["title"]
    if td.get("dateRange"):
        detail["date_range"] = td["dateRange"]
    days = td.get("days")
    if isinstance(days, (list, tuple)):
        detail["days"] = len(days)
    elif isinstance(days, int) and not isinstance(days, bool):
        detail["days"] = days
    if td.get("travelers"):
        detail["travelers"] = td["travelers"]
    budget = td.get("budget") if isinstance(td.get("budget"), dict) else {}
    if budget.get("total") is not None:
        detail["total"] = budget["total"]
    if budget.get("perPerson") is not None:
        detail["per_person"] = budget["perPerson"]
    weather = td.get("weather") if isinstance(td.get("weather"), dict) else {}
    if weather.get("summary"):
        detail["weather_summary"] = weather["summary"]
    if td.get("budget_reliability_note"):
        detail["budget_reliability_note"] = td["budget_reliability_note"]
    return detail


def create_app(db_path: Path, runs_dir: Path,
               kb_path: Path = Path("agent/kb.sqlite")) -> FastAPI:
    """构建 FastAPI 应用（依赖注入便于测试；模块级 app 供 uvicorn）。"""
    db_path = Path(db_path)
    runs_dir = Path(runs_dir)
    kb_path = Path(kb_path)
    application = FastAPI(title="trip-agent", version="M2a")
    # 仅供测试预置数据（app.state.store.create_session）；路由内部一律每请求
    # 新建 SessionStore——禁止跨线程共享单例（Task 4 审查实测会炸）
    application.state.store = SessionStore(db_path)
    application.state.db_path = db_path
    application.state.runs_dir = runs_dir
    application.state.kb_path = kb_path

    def _plan_events(sid: str, state: RequirementState):
        """规划 SSE 生成器：后台线程跑 run_pipeline，queue.Queue 桥接事件。

        chat 自动规划与 /api/plan 共用。worker 内 to_request/依赖构造/run_pipeline
        全程在后台线程；生成器线程只消费 queue；落库在生成器内新建 SessionStore。
        llm 在 submit 前构造（仅读环境变量无 IO，线程共享安全）、由 worker 闭包
        使用；生成器在 result/error（q.put 即 worker 已收尾，写入可见）读一次
        llm.total_usage 附到事件——本次规划的 LLM 总消耗。
        """
        q: queue.Queue = queue.Queue()
        workdir = runs_dir / f"plan-{sid[:8]}"
        executor = ThreadPoolExecutor(max_workers=PLAN_WORKERS)
        llm = chat_mod._default_llm()

        def _bridge(node: str, message: str) -> None:
            q.put(("progress", (node, message)))

        def _worker() -> None:
            try:
                req = state.to_request()
                result = pipeline.run_pipeline(
                    req=req,
                    kb=_default_kb(kb_path),
                    tools=_default_tools(),
                    llm=llm,
                    workdir=workdir,
                    events=_bridge,
                )
                q.put(("result", result))
            except Exception as exc:  # ItineraryError/LLMError/RuntimeError 等 → error 收尾不悬挂
                q.put(("error", exc))

        executor.submit(_worker)

        def _gen():
            try:
                yield _sse("progress", {"node": "plan", "message": "开始规划"})
                while True:
                    try:
                        kind, payload = q.get(timeout=PIPELINE_QUEUE_TIMEOUT)
                    except queue.Empty:
                        yield _sse("error", {"message": "规划超时，请稍后重试"})
                        return
                    if kind == "progress":
                        node, message = payload
                        yield _sse("progress", {"node": node, "message": message})
                        continue
                    elif kind == "result":
                        SessionStore(db_path).set_plan_dir(sid, workdir.name)
                        td = payload.trip_data if isinstance(payload.trip_data, dict) else {}
                        budget = td.get("budget") or {}
                        summary = (f"{td.get('title', '')}"
                                   f"｜预估 ¥{budget.get('total', 0)}")
                        detail = _result_detail(td)
                        # 英文版共生成（M2a）：en_html_path 非 None 时透出英文页
                        # URL（前端摘要卡加「English Version」按钮）；None 省略字段
                        if getattr(payload, "en_html_path", None):
                            detail["en_plan_url"] = f"/t/{workdir.name}/plan-en.html"
                        detail["usage"] = dict(llm.total_usage)
                        yield _sse("result",
                                   {"plan_url": f"/t/{workdir.name}",
                                    "summary": summary,
                                    "detail": detail})
                        return
                    yield _sse("error", {"message": str(payload),
                                         "usage": dict(llm.total_usage)})
                    return
            finally:
                executor.shutdown(wait=False)

        return _gen()

    @application.post("/api/chat")
    def api_chat(body: ChatBody):
        if body.session_id and not _SESSION_ID_RE.match(body.session_id):
            raise HTTPException(status_code=400, detail="非法 session_id")
        store = SessionStore(db_path)  # 每请求新建实例
        sid = body.session_id if body.session_id else store.create_session()
        state = store.get_state(sid)
        history = store.recent_messages(sid, HISTORY_LIMIT)
        turn = chat_mod.chat_turn(state, history, body.message,
                                  chat_mod._default_llm())
        state.apply_patch(turn.patch)
        store.save_state(sid, state)
        store.add_message(sid, "user", body.message)
        store.add_message(sid, "assistant", turn.reply)

        def _gen():
            yield _sse("message", {"role": "assistant", "text": turn.reply})
            yield _state_event(state, sid)
            # N2 硬门：以状态机 destination 缺失为准，不只依赖 candidates_needed
            if "destination" in state.missing_core() and turn.candidates_needed:
                card = recommend_destinations(state, chat_mod._default_llm(),
                                              _default_tools())
                yield _sse("candidates",
                           {"candidates": card.candidates, "reply": card.reply})
            elif state.is_ready() and _is_confirm(body.message):
                # 用户显式确认 → 起规划（同 /api/plan 桥接）
                yield _sse("message", {"role": "assistant", "text": READY_MESSAGE})
                yield from _plan_events(sid, state)
            elif state.is_ready():
                # 方案 A：要素齐但未确认 → 不自动开工，等确认（前端据 state
                # missing=[] 显示「开始规划」按钮）
                yield _sse("message", {"role": "assistant",
                                       "text": CONFIRM_WAIT_MESSAGE})

        return StreamingResponse(_gen(), media_type="text/event-stream",
                                 headers=_SSE_HEADERS)

    @application.post("/api/plan")
    def api_plan(body: PlanBody):
        if not _SESSION_ID_RE.match(body.session_id):
            raise HTTPException(status_code=400, detail="非法 session_id")
        store = SessionStore(db_path)  # 每请求新建实例
        state = store.get_state(body.session_id)
        if body.destination_choice:
            state.apply_patch({"destination": body.destination_choice})
            store.save_state(body.session_id, state)
        return StreamingResponse(_plan_events(body.session_id, state),
                                 media_type="text/event-stream",
                                 headers=_SSE_HEADERS)

    @application.get("/t/{dir_name}/{filename}")
    def serve_plan_file(dir_name: str, filename: str):
        """行程产物文件路由（英文版共生成 M2a 重构）：filename 精确白名单
        {plan.html, plan.md, plan-en.html, plan-en.md}——防路径遍历与任意文件
        读取（目录名白名单同样适用）；.md 出 text/markdown; charset=utf-8
        （「复制文字版」数据源），.html 出 text/html。"""
        if not _DIR_NAME_RE.match(dir_name):
            raise HTTPException(status_code=400, detail="非法目录名")
        if filename not in _PLAN_FILES:
            raise HTTPException(status_code=400, detail="非法文件名")
        file_path = runs_dir / dir_name / filename
        if not file_path.is_file():
            raise HTTPException(status_code=404, detail="文件不存在")
        if filename.endswith(".md"):
            return FileResponse(file_path, media_type="text/markdown; charset=utf-8")
        return FileResponse(file_path, media_type="text/html")

    @application.get("/t/{dir_name}")
    def serve_plan_page(dir_name: str):
        if not _DIR_NAME_RE.match(dir_name):
            raise HTTPException(status_code=400, detail="非法目录名")
        html_path = runs_dir / dir_name / "plan.html"
        if not html_path.is_file():
            raise HTTPException(status_code=404, detail="行程不存在")
        return FileResponse(html_path, media_type="text/html")

    @application.get("/")
    def serve_index():
        # 缺陷修复（用户反馈1）：no-cache 强制浏览器每次校验版本——旧版无
        # Cache-Control，浏览器启发式缓存旧 index.html（无 showPlanCta 逻辑），
        # 服务端确认等待文案（新）与旧前端（无按钮）错位 → "没看见开始按钮"
        return FileResponse(STATIC_DIR / "index.html", media_type="text/html",
                            headers={"Cache-Control": "no-cache"})

    return application


app = create_app(AGENT_DIR / "sessions.sqlite", AGENT_DIR / "runs",
                 kb_path=AGENT_DIR / "kb.sqlite")

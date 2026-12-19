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
- GET / → React 构建产物 agent/web/dist/index.html（存在时）；否则回退
  agent/api/static/index.html 旧测试页（Cache-Control: no-cache 防浏览器
  缓存旧版前端）。/assets 静态挂载指向 dist/assets（仅目录存在时挂载）。
- /api/kb 路由组（知识库设置面板，M2a 设置抽屉数据源）：
  GET /api/kb/overview → {counts:{curated,fact,insight,pricing},sample_dests}；
  GET/PUT /api/kb/facts + DELETE /api/kb/facts/{dest}/{category}/{key}
  （curated 层 403 拒绝编辑/删除——档案只能改源头重新导入）；
  GET/POST /api/kb/insights + DELETE /api/kb/insights/{id}；
  POST /api/kb/import → subprocess 跑 trip_agent.kb import-tour-operator
  （超时 60s，幂等 UPSERT）。每请求懒新建 KB 实例（连接不跨线程共享）。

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
import inspect
import os
import queue
import re
import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
from datetime import date
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from trip_agent import chat as chat_mod
from trip_agent import pipeline
from trip_agent.cancel import CancelToken, PipelineCancelled
from trip_agent.kb import KB, LAYER_CURATED, LAYER_FACT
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
# React 前端（agent/web）构建产物目录：/ 路由与 /assets 静态挂载的数据源。
# 模块级常量便于测试 monkeypatch（构造临时 dist 验证新页分支）。
WEB_DIST_DIR = AGENT_DIR / "web" / "dist"
PLAN_WORKERS = 2  # 后台规划线程池上限（本地单用户）
PIPELINE_QUEUE_TIMEOUT = 600.0  # 单条桥接事件最长等待（LLM 300s 超时 × 多阶段余量）
READY_MESSAGE = "要素齐了，开始为你规划"
# 方案 A（用户验收反馈）：要素齐但未确认时的等待文案（须显式写明暂停语义
# "不会自动开始"，并保留"预算未填按舒适档"说明）
CONFIRM_WAIT_MESSAGE = ("核心要素齐了，我在等你确认，不会自动开始——"
                        "预算没填的话我会按舒适档安排。"
                        "点击下方按钮或回复「开始」即可。")
HISTORY_LIMIT = 6  # N1 滚动窗口（chat.HISTORY_MAX_TURNS 同口径）

# 确认意图关键词（方案 A + 收紧裁决）：高置信多字词，子串匹配任一命中即确认。
# 删除单字/短子串"行"/"ok"/"go"（误命中率高："行程改成5天"含"行"、"good"含"go"
# 会被误判确认直接开工）；"规划"→"规划吧"、"可以"剔除（"不可以"含"可以"）。
_CONFIRM_WORDS = ("开始", "开始吧", "规划吧", "好的", "确认", "没问题", "就这么定")

_SSE_HEADERS = {"Cache-Control": "no-cache"}

# 同会话规划互斥（Task 3）：同一 session_id 并发触发规划（/api/plan 或 chat 确认
# 路径）时只允许一个进入管线，其余立即收到 error 事件——消除"两个 worker 并发写
# 同一个 plan-{sid[:8]} 目录"的竞态。进程内锁（本地单进程部署足够）；GUARD 保护
# dict 的取/建；条目本身很小且**不删除**，避免"释放后删除 / 新请求重建"竞态。
PLAN_BUSY_MESSAGE = "该会话已有规划正在进行中，请稍候"
_PLAN_LOCKS: dict[str, threading.Lock] = {}
_PLAN_LOCKS_GUARD = threading.Lock()


def _plan_lock_key(sid: str) -> str:
    """锁键 = 实际共享资源粒度：workdir = runs_dir / f"plan-{sid[:8]}"。

    修复轮 P3-1：原先按**完整 sid** 建键，但真正的共享资源只取前 8 位——两个
    不同 sid 只要前 8 位相同（客户端可自传 sid）就会各持各的锁、并发写同一
    plan-{sid[:8]} 目录，竞态未被覆盖。统一取 sid[:8] 与 workdir 同粒度。
    """
    return sid[:8]


def _acquire_plan_lock(sid: str) -> bool:
    """非阻塞取得该 sid 的规划锁；已有规划在跑则返回 False（不阻塞、不排队）。"""
    key = _plan_lock_key(sid)
    with _PLAN_LOCKS_GUARD:
        lock = _PLAN_LOCKS.get(key)
        if lock is None:
            lock = threading.Lock()
            _PLAN_LOCKS[key] = lock
    return lock.acquire(blocking=False)


def _release_plan_lock(sid: str) -> None:
    """释放该 sid 的规划锁（条目保留：删除会与并发的取/建有竞态）。"""
    lock = _PLAN_LOCKS.get(_plan_lock_key(sid))
    if lock is not None:
        lock.release()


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


class FactPutBody(BaseModel):
    """PUT /api/kb/facts 请求体（编辑既有 fact 或新增采集层 fact）。"""

    dest: str
    category: str
    key: str
    payload: dict
    ttl_days: int | None = None
    verified_at: str | None = None


class InsightPostBody(BaseModel):
    """POST /api/kb/insights 请求体（偏好规则手动录入）。"""

    dest: str | None = None
    text: str
    tags: list[str] = []


class KbImportBody(BaseModel):
    """POST /api/kb/import 请求体（tour-operator 精选层导入）。"""

    source_path: str


# curated 层为 tour-operator 档案导入的只读数据：改/删一律 403（改源头重新导入）
CURATED_FORBIDDEN_MESSAGE = "curated 层源自 tour-operator 档案，请修改源头后重新导入"
KB_IMPORT_TIMEOUT = 60.0  # subprocess 导入上限（27 条 JSON 本地导入远小于此）


def _sse(event: str, payload: dict) -> str:
    """单条 SSE 帧（data 为单行 JSON，客户端按空行分块）。"""
    return f"event: {event}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"


def _default_tools() -> Tools:
    """工具集懒构造工厂（monkeypatch api_mod._default_tools 注入测试替身）。"""
    return Tools()


def _default_kb(kb_path: Path) -> KB:
    """知识库懒构造工厂：每规划任务新建实例（sqlite 连接不跨线程共享）。"""
    return KB(kb_path)


def _accepts_cancel(fn) -> bool:
    """run_pipeline 是否接受 cancel 关键字参数。

    规划 worker 需把 CancelToken 传给 run_pipeline；但既有测试以 6 参签名替身
    monkeypatch run_pipeline（不含 cancel）。仅在真实接受时传参，兼容既有替身。
    """
    try:
        return "cancel" in inspect.signature(fn).parameters
    except (TypeError, ValueError):  # 无法取签名（内建等）→ 保守视为不接受
        return False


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
    # 取消令牌观测点（Task 2）：每规划任务 sid → CancelToken，供测试断言断开后
    # 后台线程确实被取消；覆盖写入即可，不影响任何路由的对外行为。
    application.state.active_tokens: dict[str, CancelToken] = {}

    def _plan_events(sid: str, state: RequirementState):
        """规划 SSE 生成器：后台线程跑 run_pipeline，queue.Queue 桥接事件。

        chat 自动规划与 /api/plan 共用。worker 内 to_request/依赖构造/run_pipeline
        全程在后台线程；生成器线程只消费 queue；落库在生成器内新建 SessionStore。
        llm 在 submit 前构造（仅读环境变量无 IO，线程共享安全）、由 worker 闭包
        使用；生成器在 result/error（q.put 即 worker 已收尾，写入可见）读一次
        llm.total_usage 附到事件——本次规划的 LLM 总消耗。

        同会话互斥（Task 3）：入口先抢 sid 级规划锁；抢不到说明该会话已有规划在跑
        → 返回只 yield 一条 error 事件的生成器（HTTP 仍 200，不启动 worker、不建
        executor），避免并发写同一 plan-{sid[:8]} 目录。
        """
        if not _acquire_plan_lock(sid):
            def _rejected():
                yield _sse("error", {"message": PLAN_BUSY_MESSAGE})
            return _rejected()
        # 修复轮 P3-2：抢锁成功→返回生成器之间的构造/装配阶段若抛异常（queue /
        # ThreadPoolExecutor / _default_llm 构造或 submit 失败），必须释放锁后
        # 重新抛出，否则该 sid 的锁被永久占用、后续同会话规划全被误拒。
        def _bridge(node: str, message: str) -> None:
            q.put(("progress", (node, message)))

        def _worker() -> None:
            try:
                req = state.to_request()
                kwargs = dict(
                    req=req,
                    kb=_default_kb(kb_path),
                    tools=_default_tools(),
                    llm=llm,
                    workdir=workdir,
                    events=_bridge,
                )
                if _accepts_cancel(pipeline.run_pipeline):
                    kwargs["cancel"] = token  # 断开 → 管线在检查点抛 PipelineCancelled
                result = pipeline.run_pipeline(**kwargs)
                q.put(("result", result))
            except PipelineCancelled:
                # 客户端已断开：静默收尾，不再向队列（已断开的连接）推任何事件。
                # 必须置于 except Exception 之前，否则取消会被误当错误事件推送。
                return
            except Exception as exc:  # ItineraryError/LLMError/RuntimeError 等 → error 收尾不悬挂
                q.put(("error", exc))

        try:
            q: queue.Queue = queue.Queue()
            workdir = runs_dir / f"plan-{sid[:8]}"
            executor = ThreadPoolExecutor(max_workers=PLAN_WORKERS)
            llm = chat_mod._default_llm()
            token = CancelToken()
            application.state.active_tokens[sid] = token  # 观测点：断开后可断言已取消
            executor.submit(_worker)
        except BaseException:
            _release_plan_lock(sid)
            raise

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
                # 客户端断开（生成器被关闭）或正常结束都会执行：置位取消令牌，
                # 令仍在后台跑的 worker 在下一个检查点提前退出，不再烧 token。
                token.cancel()
                executor.shutdown(wait=False)
                # 回收观测点（Task 2 审查 P3-2）：长跑服务里 sid→token 会无界增长，
                # 流结束（完成/异常/取消/断开四路径）即移除。
                application.state.active_tokens.pop(sid, None)
                # 释放同会话规划锁（四路径同上）：放下一个规划请求进管线。
                _release_plan_lock(sid)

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
        # 偏好规则沉淀（M2b-1）：对话中抽取的偏好/否定信号写入 KB（source=dialog，
        # dest 取已应用的 state.destination，缺省「全局」；text 为空跳过）
        if turn.insight_patch:
            kb = _default_kb(kb_path)
            # Task 9 审查补漏：dest 同样需 strip——LLM 抽取的目的地可能带前后空白
            # （如 " 北京 "），否则与面板通道（已 strip）写入的同一规则 dest 不等，
            # 导致 put_insight 的 (dest, text) 去重失效、重复行混入 rules_for 上限
            dest = (state.destination or "").strip() or "全局"
            for item in turn.insight_patch:
                text = (item.get("text") or "").strip()
                if text:
                    kb.put_insight(dest, text, source="dialog", tags=[])
        store.add_message(sid, "user", body.message)
        store.add_message(sid, "assistant", turn.reply)

        # 分支判定前置：等待确认分支的 CONFIRM_WAIT_MESSAGE 需在 state 事件**之前**
        # 发出，使最终顺序为 message(回复) → message(确认文案) → state(要素卡+CTA)，
        # CTA 据 state 追加后落在确认文案**下方**（Task 12：文案说"点击下方按钮"，
        # 按钮就必须在其下方）。candidates / 确认开工分支保持各自原顺序不变。
        candidates_branch = ("destination" in state.missing_core()
                             and turn.candidates_needed)
        confirm_branch = state.is_ready() and _is_confirm(body.message)
        waiting_confirm = (state.is_ready() and not confirm_branch
                           and not candidates_branch)

        def _gen():
            yield _sse("message", {"role": "assistant", "text": turn.reply})
            if waiting_confirm:
                # 要素齐但未确认 → 确认等待文案先于 state 发出（方案 A：不自动开工）
                yield _sse("message", {"role": "assistant",
                                       "text": CONFIRM_WAIT_MESSAGE})
            yield _state_event(state, sid)
            # N2 硬门：以状态机 destination 缺失为准，不只依赖 candidates_needed
            if candidates_branch:
                card = recommend_destinations(state, chat_mod._default_llm(),
                                              _default_tools())
                yield _sse("candidates",
                           {"candidates": card.candidates, "reply": card.reply})
            elif confirm_branch:
                # 用户显式确认 → 起规划（同 /api/plan 桥接）
                yield _sse("message", {"role": "assistant", "text": READY_MESSAGE})
                yield from _plan_events(sid, state)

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
        # React 前端挂载（M2b Task 8）：**默认仍走旧页**（agent/api/static/index.html），
        # 仅当显式设置环境变量 TRIP_AGENT_UI=react **且** dist/index.html 存在时才返回
        # 新页——迁移期"旧页可切换"：未构建、未开启开关时行为与迁移前完全一致，零破坏、
        # 可回退（否则构建产物一出现就会把不完整的新页亮给正在使用的用户）。
        # no-cache 强制浏览器每次校验版本（防旧页/旧前端缓存错位）。
        react_index = WEB_DIST_DIR / "index.html"
        use_react = (os.environ.get("TRIP_AGENT_UI", "").strip().lower() == "react"
                     and react_index.is_file())
        target = react_index if use_react else STATIC_DIR / "index.html"
        return FileResponse(target, media_type="text/html",
                            headers={"Cache-Control": "no-cache"})

    # React 构建产物静态资源挂载（js/css 由 dist/index.html 以 /assets/... 引用）；
    # 仅在目录存在时挂载，未构建（无 dist/assets）不得抛异常。
    _assets_dir = WEB_DIST_DIR / "assets"
    if _assets_dir.is_dir():
        application.mount("/assets", StaticFiles(directory=str(_assets_dir)),
                          name="assets")

    # ---- /api/kb 路由组（知识库设置面板）：每请求懒新建 KB 实例（连接不跨线程共享） ----

    def _find_fact_row(kb: KB, dest: str, category: str, key: str) -> dict | None:
        """按三元组定位 facts 行（list_facts 结果中匹配 key）；不存在返回 None。"""
        for row in kb.list_facts(dest=dest, category=category, limit=5000):
            if row["key"] == key:
                return row
        return None

    @application.get("/api/kb/overview")
    def api_kb_overview():
        """四层计数（SQL COUNT）+ facts 去重目的地前 10（抽屉概览 tab 数据源）。"""
        kb = _default_kb(kb_path)
        counts = {
            "curated": kb.conn.execute(
                "SELECT COUNT(*) FROM facts WHERE layer=?", (LAYER_CURATED,)).fetchone()[0],
            "fact": kb.conn.execute(
                "SELECT COUNT(*) FROM facts WHERE layer=?", (LAYER_FACT,)).fetchone()[0],
            "insight": kb.conn.execute(
                "SELECT COUNT(*) FROM insights").fetchone()[0],
            "pricing": kb.conn.execute(
                "SELECT COUNT(*) FROM pricing").fetchone()[0],
        }
        sample_dests = [r[0] for r in kb.conn.execute(
            "SELECT DISTINCT dest FROM facts ORDER BY dest LIMIT 10").fetchall()]
        return {"counts": counts, "sample_dests": sample_dests}

    @application.get("/api/kb/facts")
    def api_kb_list_facts(dest: str | None = None, category: str | None = None,
                          layer: str | None = None, limit: int = 500):
        kb = _default_kb(kb_path)
        return kb.list_facts(dest=dest, category=category, layer=layer, limit=limit)

    @application.put("/api/kb/facts")
    def api_kb_put_fact(body: FactPutBody):
        """编辑 fact：payload 校验（dict + 可 JSON 序列化）；curated 层 403 拒绝；
        读原行保留 layer（原行不存在视为新增采集层 fact）后 UPSERT。"""
        try:
            json.dumps(body.payload, ensure_ascii=False)
        except (TypeError, ValueError):
            raise HTTPException(status_code=400, detail="payload 必须可 JSON 序列化")
        kb = _default_kb(kb_path)
        row = _find_fact_row(kb, body.dest, body.category, body.key)
        if row is not None and row["layer"] == LAYER_CURATED:
            raise HTTPException(status_code=403, detail=CURATED_FORBIDDEN_MESSAGE)
        layer = row["layer"] if row is not None else LAYER_FACT
        verified_at = body.verified_at or date.today().isoformat()
        kb.put_fact(body.dest, body.category, body.key, body.payload,
                    layer=layer, verified_at=verified_at, ttl_days=body.ttl_days)
        return {"ok": True, "layer": layer}

    @application.delete("/api/kb/facts/{dest}/{category}/{key}")
    def api_kb_delete_fact(dest: str, category: str, key: str):
        kb = _default_kb(kb_path)
        row = _find_fact_row(kb, dest, category, key)
        if row is not None and row["layer"] == LAYER_CURATED:
            raise HTTPException(status_code=403, detail=CURATED_FORBIDDEN_MESSAGE)
        if not kb.delete_fact(dest, category, key):
            raise HTTPException(status_code=404, detail="该事实不存在")
        return {"ok": True}

    @application.get("/api/kb/insights")
    def api_kb_list_insights(dest: str | None = None, limit: int = 500):
        kb = _default_kb(kb_path)
        return kb.list_insights(dest=dest, limit=limit)

    @application.post("/api/kb/insights")
    def api_kb_post_insight(body: InsightPostBody):
        if not (body.text or "").strip():
            raise HTTPException(status_code=400, detail="text 不能为空")
        dest = (body.dest or "").strip() or "全局"
        kb = _default_kb(kb_path)
        kb.put_insight(dest, body.text.strip(), source="manual", tags=body.tags)
        return {"ok": True}

    @application.delete("/api/kb/insights/{insight_id}")
    def api_kb_delete_insight(insight_id: int):
        kb = _default_kb(kb_path)
        if not kb.delete_insight(insight_id):
            raise HTTPException(status_code=404, detail="该偏好规则不存在")
        return {"ok": True}

    @application.post("/api/kb/import")
    def api_kb_import(body: KbImportBody):
        """tour-operator 精选层导入：subprocess 跑 `python -m trip_agent.kb
        import-tour-operator`（幂等 UPSERT），cwd=AGENT_DIR 保证包可导入。"""
        source = Path(body.source_path)
        if not body.source_path.strip():
            raise HTTPException(status_code=400, detail="source_path 不能为空")
        if not source.is_dir():
            raise HTTPException(status_code=400,
                                detail=f"路径不存在或不是目录：{body.source_path}")
        cmd = [sys.executable, "-m", "trip_agent.kb", "import-tour-operator",
               "--source", str(source), "--db", str(kb_path)]
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True,
                                  timeout=KB_IMPORT_TIMEOUT, cwd=AGENT_DIR)
        except subprocess.TimeoutExpired:
            raise HTTPException(status_code=500,
                                detail=f"导入超时（{KB_IMPORT_TIMEOUT:.0f}s），请稍后重试")
        if proc.returncode != 0:
            raise HTTPException(status_code=500,
                                detail="导入失败：" + (proc.stderr or proc.stdout)[-400:])
        match = re.search(r"imported (\d+) records", proc.stdout)
        return {"ok": True, "output": proc.stdout.strip()[-400:],
                "imported": int(match.group(1)) if match else None}

    return application


app = create_app(AGENT_DIR / "sessions.sqlite", AGENT_DIR / "runs",
                 kb_path=AGENT_DIR / "kb.sqlite")

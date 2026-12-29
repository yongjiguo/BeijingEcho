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
- POST /api/plan {"session_id": str, "destination_choice": str|None, "depth": str|None}：
  destination_choice 非空时回填 state.destination → 后台 ThreadPoolExecutor
  线程跑 pipeline.run_pipeline，queue.Queue 桥接 events → SSE：progress 逐条
  yield → 成功 set_plan_dir + result（plan_url=/t/<dir名>）；异常 → error
  事件正常收尾（不悬挂连接）。depth=="deep"（深度模式 Task 9）时以
  enhancements=deep_preset() 起管线，其它任何值一律普通模式。
  断连保活（R1，2026-12-25）：客户端断开不取消，worker 跑完落库后经
  /api/sessions/{sid} 恢复——深度请求走同一路径天然继承。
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

SSE 事件协议 7 种（data 均为 JSON）：message {role,text} / state {requirement
要素（十字段，hotel 可选）,missing,session_id} / candidates {candidates 七键（原五键+xhs_note+season_note）,reply,dropped} /
progress {node,message} / timing {stage,seconds}（深度模式 Task 3：管线各环节耗时，
events("timing", json) 经 _bridge 独立 kind 转发；前端对未知事件天然忽略） /
result {plan_url,summary,detail{title,date_range,
days,travelers,total,per_person,weather_summary,budget_reliability_note,
generation_mode（仅深度：tripData.generationMode=="deep" 时为 "deep"，前端挂
「深度思考」徽章；普通模式省略）,usage——UI 摘要卡数据源，无值字段省略；usage
为本次规划 LLM 总消耗{prompt_tokens,completion_tokens,total_tokens}，fake 路径全 0}} /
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
import hashlib
import hmac
import inspect
import os
import queue
import re
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import (
    FileResponse,
    HTMLResponse,
    JSONResponse,
    RedirectResponse,
    StreamingResponse,
)
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from trip_agent import admin_api
from trip_agent import auth as auth_mod
from trip_agent import chat as chat_mod
from trip_agent import collect as collect_mod
from trip_agent import mail as mail_mod
from trip_agent import pipeline
from trip_agent import quota as quota_mod
from trip_agent import review as review_mod
from trip_agent.assets.generate import THEMES
from trip_agent.cancel import CancelToken, PipelineCancelled
from trip_agent.enhancements import Enhancements, deep_preset
from trip_agent.kb import KB, LAYER_CURATED, LAYER_FACT
from trip_agent.llm import LLMError, LLMParseError
from trip_agent.recommend import recommend_destinations
from trip_agent.render.html import render_review
from trip_agent import xfyun_asr
from trip_agent.requirement import RequirementState
from trip_agent.session_store import SessionStore
from trip_agent.tools import Tools

_DIR_NAME_RE = re.compile(r"^[a-zA-Z0-9-]+$")
# 产物 HTML/md 响应禁缓存（2026-12-25）：产物会被就地补丁/重渲，防浏览器启发式
# 缓存旧 HTML（no-cache = 可存但每次必须协商校验，文件变了拿新、没变 304）。
_NO_CACHE_HEADERS = {"Cache-Control": "no-cache"}
# /t/{dir}/{filename} 文件名精确白名单（英文版共生成 M2a）：只放行四种管线产物，
# 防 /t/plan-x/../../etc/passwd 类路径遍历与任意文件读取
_PLAN_FILES = ("plan.html", "plan.md", "plan-en.html", "plan-en.md")
# 评审闭环：评审页文件名 plan-review-v{n}.html（版本自动递增，旧版由 generate 清理）；
# 定版前 /t/<dir>/plan.html 不存在——硬约束门禁「未定版不生成任何正式页」。
REVIEW_STEM = "plan-review"
_REVIEW_FILE_RE = re.compile(r"^plan-review-v(\d+)\.html$")
_REVIEW_SUBMIT_BUSY = "该行程已有修订在生成中，请稍候"
_review_locks: dict[str, threading.Lock] = {}
_review_locks_guard = threading.Lock()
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
HEARTBEAT_INTERVAL = 15.0  # SSE 心跳间隔：空闲期持续发注释帧，断开在下次 send 即时暴露
READY_MESSAGE = "要素齐了，开始为你规划"
# 方案 A（用户验收反馈）：要素齐但未确认时的等待文案（须显式写明暂停语义
# "不会自动开始"，并保留"预算未填按舒适档"说明）
CONFIRM_WAIT_MESSAGE = ("核心要素齐了，我在等你确认，不会自动开始——"
                        "预算没填的话我会按舒适档安排。"
                        "有其他需求，可以直接在对话中告诉我就行；若没问题，"
                        "点击下方按钮或回复「开始吧」即可。")
HISTORY_LIMIT = 6  # N1 滚动窗口（chat.HISTORY_MAX_TURNS 同口径）

# 确认意图关键词（方案 A + 收紧裁决）：高置信多字词，子串匹配任一命中即确认。
# 删除单字/短子串"行"/"ok"/"go"（误命中率高："行程改成5天"含"行"、"good"含"go"
# 会被误判确认直接开工）；"规划"→"规划吧"、"可以"剔除（"不可以"含"可以"）。
# 2026-12-25 实测再收紧：裸"开始"移除——"元旦开始"（回答日期的口语）会误命中
# 直通开工跳过摘要阶段；改用"开始吧/再开始/开始规划/现在开始"等组合词。
_CONFIRM_WORDS = ("开始吧", "再开始", "开始规划", "现在开始",
                  "规划吧", "好的", "确认", "没问题", "就这么定")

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


class RegisterBody(BaseModel):
    """POST /api/auth/register 请求体。"""
    username: str
    password: str


class LoginBody(BaseModel):
    """POST /api/auth/login 请求体：account = 用户名或已验证邮箱。"""
    account: str
    password: str


class EmailBody(BaseModel):
    """绑定邮箱 / 忘记密码请求体。"""
    email: str


class ResetBody(BaseModel):
    """POST /api/auth/reset-password 请求体。"""
    token: str
    new_password: str


class ShareLinkBody(BaseModel):
    """POST /api/share-link 请求体（游客分享链接签发，2026-12-26）。"""

    dir: str


class PlanBody(BaseModel):
    """POST /api/plan 请求体。"""

    session_id: str
    destination_choice: str | None = None
    # 深度模式（Task 9）：仅精确 "deep" 触发 deep_preset()；其它值（"DEEP"/空串/null）
    # 一律回退普通模式，非字符串由 pydantic 拒收 422——非法值不得 500。
    depth: str | None = None
    # 页面主题（2026-12-28 模板可选）：深度模式用户色卡选择（五枚举之一，非法值 422）；
    # 普通模式忽略该字段（api 层锁 "classic" 原版外观）。
    theme: str | None = None


class SummaryBody(BaseModel):
    """POST /api/summary 请求体（要素齐后 CTA 上的「文字摘要」按钮）。"""

    session_id: str


class ReviewBody(BaseModel):
    """POST /api/review/{save,submit,finalize} 请求体（评审页三按钮上报的反馈包）。"""

    dir: str
    version: int | None = None
    overall: str = ""
    edits: list[dict] = []


class TitleBody(BaseModel):
    """POST /api/sessions/{id}/title 请求体（任务重命名；空串 = 清除自定义标题）。"""

    title: str = ""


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


def _accepts_review(fn) -> bool:
    """run_pipeline 是否接受 review 关键字参数（评审闭环门禁开关）。

    与 _accepts_cancel 同款兼容：既有测试替身为 6 参签名（不含 review），
    仅在真实接受时传参，避免 TypeError 把替身打成 error 事件。
    """
    try:
        return "review" in inspect.signature(fn).parameters
    except (TypeError, ValueError):
        return False


def _accepts_history(fn) -> bool:
    """run_pipeline 是否接受 history 关键字参数（2026-12-24 新增，同款兼容）。

    行程级修正（换景点等）只活在对话里——真实管线签名含 history 时传入最近对话，
    N4 编排才能编出与最新摘要/修正一致的行程；替身签名不含则跳过。
    """
    try:
        return "history" in inspect.signature(fn).parameters
    except (TypeError, ValueError):
        return False


def _accepts_param(fn, name: str) -> bool:
    """fn 是否接受名为 name 的关键字参数（通用探测；深度模式 Task 9 首用于 enhancements）。

    与 _accepts_cancel/_accepts_review/_accepts_history 同款兼容：既有测试以 6 参签名
    替身 monkeypatch run_pipeline，仅在真实接受时传参，避免 TypeError 把替身打成
    error 事件。
    """
    try:
        return name in inspect.signature(fn).parameters
    except (TypeError, ValueError):
        return False


def _llm_failure_detail(exc: Exception) -> str:
    """模型调用失败的对外文案：额度/限流（429）单独给可读提示，其余透传原始信息。"""
    text = str(exc)
    if "429" in text or "用量上限" in text or "rate_limit" in text:
        return "模型额度或频次已达上限（MiniMax 429）：请稍后重试，或补充 Token Plan 用量"
    return "模型调用失败：" + text[:200]


def _state_event(state: RequirementState, sid: str,
                 is_modification: bool = False) -> str:
    """state 事件帧：要素 requirement（含可选 hotel）+ 缺失清单 + session_id
    （+ is_modification：模型判定的"本轮是否在修改行程内容"，前端据此在已出
    摘要的会话里自动重生成摘要；仅 /api/chat 路径传 true/false）。"""
    return _sse("state", {
        "requirement": asdict(state),
        "missing": state.missing_core(),
        "session_id": sid,
        "is_modification": is_modification,
    })


def _default_task_title(created_at: str) -> str:
    """默认任务名（2026-12-26 用户定）：「plan：YYMMDD-HH:MM」，时间取会话创建时刻。

    created_at 为服务器本地时间（ECS=CST 北京时间）isoformat 秒级串；
    解析失败返回空串，由调用方回退旧兜底链。
    """
    try:
        dt = datetime.fromisoformat(created_at)
    except (TypeError, ValueError):
        return ""
    # 2026-12-26 用户定稿：半角冒号「Plan:YYMMDD-HH:MM」（前缀首字母大写）
    return f"Plan:{dt.strftime('%y%m%d')}-{dt.strftime('%H:%M')}"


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
        # 每天一行主题 + 逐步活动行（2026-12-25 二次升级：「复制摘要」要含每天的每个
        # 步骤）——daily_steps[i] = {label: "第N天 [日期：]主题", steps: ["HH:MM 名称（时长）", …]}。
        # 步骤行取 时间+名称（餐点用 meal.name）+时长，不含交通/备注（避免摘要爆长，
        # 交通细节仍在文字版全文）；date 缺失省日期段；无 theme/坏结构的天静默跳过。
        daily = []
        for idx, day in enumerate(days, 1):
            if not isinstance(day, dict) or not day.get("theme"):
                continue
            date = day.get("date")
            label = (f"第{idx}天 {date}：{day['theme']}" if date
                     else f"第{idx}天：{day['theme']}")
            steps = []
            for a in day.get("activities", []) or []:
                if not isinstance(a, dict):
                    continue
                meal = a.get("meal") if isinstance(a.get("meal"), dict) else {}
                name = meal.get("name") or a.get("name") or ""
                line = " ".join(p for p in (a.get("time", ""), name) if p)
                if a.get("duration"):
                    line += f"（{a['duration']}）"
                if line.strip():
                    steps.append(line)
            daily.append({"label": label, "steps": steps})
        if daily:
            detail["daily_steps"] = daily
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
    # 深度模式标识（深度模式 Task 9）：E7 declare_mode 在 tripData 写 generationMode="deep"，
    # 前端 ResultCard/ReviewCard 据此挂「深度思考」徽章；普通模式不写该键。
    if td.get("generationMode") == "deep":
        detail["generation_mode"] = "deep"
    return detail


# ---- 用户系统认证（2026-12-28：替代 2026-12-25 单口令防护） ----
# 三角色：游客（匿名 cookie）/ 注册用户 / 管理员。cookie 体系见 trip_agent.auth。
# 分享链接签名密钥独立派生（_share_secret）：优先显式 TRIP_AGENT_COOKIE_SECRET，
# 否则沿用旧口令/管理员密码——口令迁移场景（PASSPHRASE=ADMIN_PASSWORD）已发
# 分享链接保持有效（规格 §10 承诺）。
LOGIN_PAGE = """<!doctype html>
<html lang="zh"><head><meta charset="utf-8"/>
<meta name="viewport" content="width=device-width,initial-scale=1"/>
<title>行程管家 · 登录</title>
<style>
  body{margin:0;min-height:100vh;display:flex;align-items:center;justify-content:center;
       background:#f0f9ff;font-family:system-ui,-apple-system,"PingFang SC",sans-serif}
  .card{background:#fff;border-radius:14px;padding:36px 32px;width:330px;
        box-shadow:0 4px 24px rgba(3,105,161,.15);border:2.5px solid #0369A1}
  h1{margin:0 0 10px;font-size:19px;color:#0F172A;display:flex;align-items:center;gap:8px}
  .tabs{display:flex;gap:6px;margin-bottom:18px}
  .tabs button{flex:1;margin:0;padding:9px;font-size:14px;font-weight:600;border-radius:9px;
         background:#E0F2FE;color:#0369A1;border:1.5px solid #7DD3FC;cursor:pointer}
  .tabs button.on{background:#0369A1;color:#fff;border-color:#0369A1}
  input{width:100%;box-sizing:border-box;padding:11px 13px;font-size:14.5px;
        border:1.5px solid #0369A1;border-radius:10px;outline:none;color:#0F172A;margin-top:10px}
  input:focus{box-shadow:0 0 0 3px rgba(14,165,233,.18)}
  button.go{width:100%;margin-top:16px;padding:11px;font-size:14.5px;font-weight:600;
         background:#0369A1;color:#fff;border:none;border-radius:10px;cursor:pointer}
  button.go:hover{background:#075985}
  button.go:disabled{background:#BAE6FD;cursor:not-allowed}
  .err{display:none;margin-top:12px;font-size:13px;color:#C2410C}
  .forgot{margin-top:14px;font-size:12.5px;color:#0369A1;cursor:pointer;text-align:center}
  p.sub{margin:0;font-size:12px;color:#64748b}
</style></head><body>
<div class="card">
  <h1>&#129517; 行程管家</h1>
  <div class="tabs">
    <button id="tabL" class="on" onclick="sw('L')">登录</button>
    <button id="tabR" onclick="sw('R')">注册</button>
  </div>
  <div id="formL">
    <input id="acc" placeholder="用户名或邮箱" autofocus/>
    <input id="lpw" type="password" placeholder="密码"/>
    <button class="go" id="goL" onclick="doLogin()">登录</button>
    <div class="forgot" onclick="doForgot()">忘记密码？</div>
  </div>
  <div id="formR" style="display:none">
    <input id="ru" placeholder="用户名（3-32位字母数字下划线）"/>
    <input id="rpw" type="password" placeholder="密码（至少8位）"/>
    <input id="rpw2" type="password" placeholder="确认密码"/>
    <button class="go" id="goR" onclick="doRegister()">注册并进入</button>
    <p class="sub" style="margin-top:12px">游客试用中的行程将自动带入账号</p>
  </div>
  <div class="err" id="err"></div>
</div>
<script>
function sw(t){
  document.getElementById("tabL").className = t==="L" ? "on" : "";
  document.getElementById("tabR").className = t==="R" ? "on" : "";
  document.getElementById("formL").style.display = t==="L" ? "" : "none";
  document.getElementById("formR").style.display = t==="R" ? "" : "none";
  document.getElementById("err").style.display = "none";
}
function _err(m){var e=document.getElementById("err");e.textContent=m;e.style.display="block";}
function _post(url,body,btn){
  btn.disabled=true;var old=btn.textContent;btn.textContent="请稍候…";
  fetch(url,{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(body)})
  .then(function(r){return r.json().then(function(j){return {s:r.status,j:j};});})
  .then(function(x){
    if(x.s===200||x.s===201){location.href="/";return;}
    btn.disabled=false;btn.textContent=old;
    _err((x.j&&x.j.detail)||("失败（"+x.s+"）"));
  }).catch(function(){btn.disabled=false;btn.textContent=old;_err("网络异常，请重试");});
}
function doLogin(){
  var a=document.getElementById("acc").value,p=document.getElementById("lpw").value;
  if(!a||!p)return _err("请输入用户名/邮箱与密码");
  _post("/api/auth/login",{account:a,password:p},document.getElementById("goL"));
}
function doRegister(){
  var u=document.getElementById("ru").value,p=document.getElementById("rpw").value,
      p2=document.getElementById("rpw2").value;
  if(p!==p2)return _err("两次密码不一致");
  _post("/api/auth/register",{username:u,password:p},document.getElementById("goR"));
}
function doForgot(){
  var m=prompt("输入绑定邮箱，若已绑定将收到重置邮件：");
  if(!m)return;
  fetch("/api/auth/forgot-password",{method:"POST",headers:{"Content-Type":"application/json"},
    body:JSON.stringify({email:m})}).then(function(){_err("若该邮箱已绑定，将收到重置邮件（请查收）");});
}
document.getElementById("acc").addEventListener("keydown",function(e){if(e.key==="Enter")document.getElementById("lpw").focus();});
document.getElementById("lpw").addEventListener("keydown",function(e){if(e.key==="Enter")doLogin();});
document.getElementById("rpw2").addEventListener("keydown",function(e){if(e.key==="Enter")doRegister();});
</script>
</body></html>"""


def _share_secret() -> bytes:
    """分享链接签名密钥（独立于用户 cookie 密钥，保旧链接有效）：
    显式 TRIP_AGENT_COOKIE_SECRET → 旧 TRIP_AGENT_PASSPHRASE → TRIP_AGENT_ADMIN_PASSWORD。"""
    explicit = os.environ.get("TRIP_AGENT_COOKIE_SECRET")
    if explicit:
        return explicit.encode()
    base = (os.environ.get("TRIP_AGENT_PASSPHRASE")
            or os.environ.get("TRIP_AGENT_ADMIN_PASSWORD") or "")
    return hashlib.sha256(("trip-agent-cookie:" + base).encode()).digest()


def _sign(payload: str) -> str:
    return hmac.new(_share_secret(), payload.encode(), hashlib.sha256).hexdigest()


RESET_PASSWORD_PAGE = """<!doctype html><html lang="zh"><head><meta charset="utf-8"/>
<meta name="viewport" content="width=device-width,initial-scale=1"/><title>重置密码 · 行程管家</title>
<style>body{margin:0;min-height:100vh;display:flex;align-items:center;justify-content:center;
background:#f0f9ff;font-family:system-ui,"PingFang SC",sans-serif}
.card{background:#fff;border-radius:14px;padding:36px 32px;width:330px;
box-shadow:0 4px 24px rgba(3,105,161,.15);border:2.5px solid #0369A1}
h2{margin:0 0 14px;font-size:18px;color:#0F172A}
input{width:100%;box-sizing:border-box;padding:11px 13px;font-size:14.5px;
border:1.5px solid #0369A1;border-radius:10px;outline:none;margin-top:10px}
button{width:100%;margin-top:16px;padding:11px;font-size:14.5px;font-weight:600;
background:#0369A1;color:#fff;border:none;border-radius:10px;cursor:pointer}
.err{display:none;margin-top:12px;font-size:13px;color:#C2410C}</style></head><body>
<div class="card"><h2>设置新密码</h2>
<input id="p1" type="password" placeholder="新密码（至少8位）"/>
<input id="p2" type="password" placeholder="确认新密码"/>
<button onclick="go()">重置密码</button>
<div class="err" id="err"></div></div>
<script>
var TOKEN="__TOKEN__";
function go(){
  var p1=document.getElementById("p1").value,p2=document.getElementById("p2").value;
  if(p1!==p2){var e=document.getElementById("err");e.textContent="两次密码不一致";e.style.display="block";return;}
  fetch("/api/auth/reset-password",{method:"POST",headers:{"Content-Type":"application/json"},
    body:JSON.stringify({token:TOKEN,new_password:p1})}).then(function(r){
      return r.json().then(function(j){return{s:r.status,j:j};});})
  .then(function(x){
    if(x.s===200){document.body.innerHTML="<div style=\\"margin:40vh auto;text-align:center;font-family:system-ui\\"><h2>密码已重置</h2><p>请使用新密码重新登录</p><p><a href=\\"/login\\">去登录</a></p></div>";return;}
    var e=document.getElementById("err");e.textContent=(x.j&&x.j.detail)||"重置失败";e.style.display="block";});
}
</script></body></html>"""


def _ensure_admin(store):
    """确保管理员账号存在：TRIP_AGENT_ADMIN_PASSWORD 优先，缺省沿用旧口令
    TRIP_AGENT_PASSPHRASE 作初始密码（原口令直接登录，零感知迁移）。
    两者都未设置 → 不创建（存量会话不归属）。幂等：已存在即跳过。"""
    pwd = os.environ.get("TRIP_AGENT_ADMIN_PASSWORD") or os.environ.get(
        "TRIP_AGENT_PASSPHRASE")
    if not pwd:
        return None
    username = os.environ.get("TRIP_AGENT_ADMIN_USER") or "admin"
    existing = store.get_user_by_username(username)
    if existing is not None:
        return existing
    return store.create_user(username, auth_mod.hash_password(pwd), role="admin")


# ---- 游客分享链接（2026-12-26）：行程页免登只读白名单 ----
# 分享 URL = /t/{dir}/plan.html?e={过期时间戳}&s={HMAC("share:{dir}:{exp}")}；
# 与登录 cookie 共用密钥（_cookie_secret），payload 加 "share:" 域前缀防串用。
# 默认 30 天，重新点「分享」按钮即现场续签。白名单仅 /t/{dir} 与
# /t/{dir}/plan(-en).html：评审页 /t/{dir}/review、plan.md/plan-en.md（游客页
# 底部复制区探测 401 → 自动隐藏，属预期）与其余路径一律维持登录。
SHARE_TTL = 30 * 86400
_SHARE_PATH_RE = re.compile(r"^/t/([a-zA-Z0-9-]+)(/(plan(?:-en)?\.html))?$")


def _share_sign(dir_name: str, exp: int) -> str:
    return _sign(f"share:{dir_name}:{exp}")


def _check_share_query(request: Request, dir_name: str) -> bool:
    """校验 ?e=&s= 分享签名：格式、HMAC（constant-time）、未过期。"""
    e = request.query_params.get("e")
    s = request.query_params.get("s")
    if not e or not e.isdigit() or not s:
        return False
    if not hmac.compare_digest(_share_sign(dir_name, int(e)), s):
        return False
    return int(e) > time.time()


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
    # 取消令牌观测点（Task 2）：每规划任务 sid → CancelToken。2026-12-25 起断开不再
    # 取消（R1 保活），测试据此断言断开后 token 仍未置位；覆盖写入即可，不影响对外行为。
    application.state.active_tokens: dict[str, CancelToken] = {}
    # 深度规划标志（深度模式 Task 9）：sid → "deep"。抢锁成功且为深度请求时写入，
    # worker finally（放锁同处）pop；GET /api/sessions/{sid} 透出 planning_depth，
    # 前端刷新时据此还原「深度思考中」占位（普通规划 / 未在跑为 None）。
    application.state.plan_depth: dict[str, str] = {}

    # ---- 用户系统启动序：配置种子 → 管理员确保 → 存量会话归属迁移（幂等） ----
    boot = SessionStore(db_path)
    boot.init_configs({
        "guest_daily_std_limit": "3",
        "guest_daily_ip_limit": "15",
        "user_daily_std_limit": "3",
        "user_daily_deep_limit": "3",
        "user_daily_deep_limit_email_bonus": "1",
        "registration_open": "true",
    })
    _boot_admin = _ensure_admin(boot)
    if _boot_admin is None:
        # env 未配置但库里已有 admin（如密码已重置/曾用 env 启动过）→ 归属迁移
        # 仍需照跑（迁移目标不应依赖 env；全新无 env 部署库里无 admin 则跳过）。
        _boot_admin = boot.get_any_admin()
    if _boot_admin is not None:
        boot.migrate_legacy_sessions(f"u:{_boot_admin['id']}")

    # ---- 管理端点挂载（/api/admin/*，guard 保证仅 admin 可达，端点内再兜底复核） ----
    admin_api.register_admin_routes(application, db_path)

    # ---- 用户系统 auth_guard（2026-12-28，替代口令防护）----
    # 四级路径规则，默认拒绝（未入表的 /api/* 一律 401）：
    #   放行（无身份）：ACME、分享签名命中、/login、/api/auth/*、/verify-email、
    #     /reset-password、/content/*、favicon/avatar、/、GET /t/{dir}/review（游客评审页）
    #   游客可访问（受配额，owner 过滤在端点内）：chat/summary/plan/asr/review 写/
    #     sessions 读删/改标题
    #   要求登录：/api/share-link（游客 401）
    #   要求管理员：/api/admin/*、/api/kb/*（非 admin 403）
    GUEST_API_EXACT = {
        ("POST", "/api/chat"), ("POST", "/api/summary"), ("POST", "/api/plan"),
        ("POST", "/api/asr"),
        ("POST", "/api/review/save"), ("POST", "/api/review/submit"),
        ("POST", "/api/review/finalize"),
        ("GET", "/api/sessions"),
    }
    _SESSION_URL_RE = re.compile(r"^/api/sessions/([A-Za-z0-9]{1,32})(/title)?$")
    OPEN_PAGE_PATHS = {"/", "/login", "/verify-email", "/reset-password",
                       "/favicon.ico", "/avatar.svg", "/user-avatar.png"}

    def _guest_api_allowed(method: str, path: str) -> bool:
        if (method, path) in GUEST_API_EXACT:
            return True
        m2 = _SESSION_URL_RE.match(path)
        if m2:
            tail = m2.group(2) or ""
            if tail == "" and method in ("GET", "DELETE"):
                return True
            if tail == "/title" and method == "POST":
                return True
        return False

    def _resolve_identity(request: Request) -> dict:
        """身份三件套 + 无效细分。auth cookie 优先于 guest：raw_auth 存在但无效
        （封禁/iat 失效/格式坏）时不回退游客态——封禁立即踢下线（规格 §6.6），
        退游客态的唯一通道是显式登出（清 auth cookie）。"""
        secret = auth_mod.cookie_secret()
        store = SessionStore(db_path)
        raw_auth = request.cookies.get(auth_mod.COOKIE_AUTH)
        parsed = auth_mod.auth_ok(raw_auth, secret, store)
        if parsed:
            user = store.get_user(parsed["uid"])
            return {"subject": f"u:{parsed['uid']}", "role": parsed["role"],
                    "user": user, "guest_id": None, "invalid_kind": None}
        if raw_auth:
            # auth cookie 无效细分：签名有效但封禁/iat 失效 → "banned"(403)；
            # 格式/签名坏（含旧格式）→ "bad"(401)。都清 cookie。
            kind = "banned" if auth_mod.parse_auth_token(raw_auth, secret) else "bad"
            return {"subject": None, "role": None, "user": None, "guest_id": None,
                    "invalid_kind": kind}
        g = auth_mod.parse_guest_token(
            request.cookies.get(auth_mod.COOKIE_GUEST), secret)
        if g:
            return {"subject": f"g:{g['guest_id']}", "role": "guest", "user": None,
                    "guest_id": g["guest_id"], "invalid_kind": None}
        return {"subject": None, "role": None, "user": None, "guest_id": None,
                "invalid_kind": None}

    def _set_guest_cookie(resp, request: Request, guest_id: str | None = None):
        """匿名访客发放游客身份（HttpOnly，30 天，https 加 Secure）。
        guest_id 传入时使用该 ID（配合守卫签发身份前置：请求处理前即确定归属，
        避免 create_session(None) 产生 NULL 孤儿任务，2026-12-28 登出竞态实测）。"""
        gid = guest_id or auth_mod.new_guest_id()
        resp.set_cookie(
            auth_mod.COOKIE_GUEST,
            auth_mod.make_guest_token(gid, auth_mod.cookie_secret()),
            max_age=auth_mod.GUEST_TTL, httponly=True, samesite="lax",
            secure=request.url.scheme == "https",
        )
        return resp

    @application.middleware("http")
    async def auth_guard(request: Request, call_next):
        path = request.url.path
        method = request.method.upper()
        is_api = path.startswith("/api/")
        # ACME 证书验证必须匿名可达（2026-12-25 修，延续）。
        if path.startswith("/.well-known/acme-challenge/"):
            return await call_next(request)
        # 游客分享链接放行（2026-12-26 机制延续）：/t/{dir} 与 plan(-en).html 带有效签名。
        m = _SHARE_PATH_RE.match(path)
        if m and _check_share_query(request, m.group(1)):
            return await call_next(request)
        ident = _resolve_identity(request)
        request.state.subject = ident["subject"]
        request.state.role = ident["role"]
        request.state.user = ident["user"]
        request.state.guest_id = ident["guest_id"]

        if ident["subject"] is None:
            # 携带 auth cookie 但校验失败：封禁/iat 失效 → 403；格式坏 → 401。都清 cookie。
            if ident.get("invalid_kind"):
                code = 403 if ident["invalid_kind"] == "banned" else 401
                detail = ("账号不可用或登录已失效" if code == 403
                          else "登录已失效，请重新登录")
                resp = JSONResponse({"detail": detail}, status_code=code) if is_api \
                    else RedirectResponse("/login", status_code=302)
                resp.delete_cookie(auth_mod.COOKIE_AUTH)
                return resp
            allowed = (
                path in OPEN_PAGE_PATHS
                or path in ("/api/login",)  # 旧口令端点已删除 → 放行给 FastAPI 404
                or path.startswith("/content/")
                or path.startswith("/assets/")  # React 前端静态资源（游客加载必需）
                or path.startswith("/api/auth/")
                # 评审页已移出免身份白名单（最终审查 m3）：未定版草稿属 owner
                # 工作流页面——游客一律 302 /login，登录后仍受 _require_own_dir 归属校验
                or (is_api and _guest_api_allowed(method, path))
            )
            if not allowed:
                if is_api:
                    return JSONResponse({"detail": "请先登录"}, status_code=401)
                return RedirectResponse("/login", status_code=302)
            # 签发身份前置（2026-12-28 登出竞态修复）：登出会同时清 auth+guest 两个
            # cookie，零间隔的下一请求（如 POST /api/chat）在此以无 cookie 状态进入，
            # 若处理完才发 cookie，则 create_session(None) 产生 NULL 孤儿任务
            # （归属 None：任何身份不可见、续聊 404，本地实测复现）。故先确定游客 ID。
            # 注意：state.subject 保持 None 语义不变（兼容匿名直连与存量 NULL 会话
            # 归属放行），仅暴露 pending_guest_id 供建会话端点兜底归属。
            gid = auth_mod.new_guest_id()
            request.state.guest_id = gid
            # 归属键与常规游客一致带 "g:" 前缀（对齐 _resolve_identity 的
            # subject 格式），供建会话端点兜底归属
            request.state.pending_subject = f"g:{gid}"
            resp = await call_next(request)
            static = (path.startswith("/content/") or path.startswith("/assets/")
                      or path in {"/favicon.ico", "/avatar.svg", "/user-avatar.png"})
            if not static:
                _set_guest_cookie(resp, request, guest_id=gid)  # 与请求内身份一致
            return resp

        if ident["role"] == "guest":
            # 身份过渡端点（注册/登录/登出/me）与已删除的旧口令端点对游客放行
            if path.startswith("/api/auth/") or path == "/api/login":
                return await call_next(request)
            if is_api and not _guest_api_allowed(method, path):
                if path.startswith("/api/admin/") or path.startswith("/api/kb/"):
                    return JSONResponse({"detail": "请先登录（该功能需管理员）"},
                                        status_code=401)
                return JSONResponse({"detail": "请先登录"}, status_code=401)
            return await call_next(request)

        # 注册用户 / 管理员
        if is_api and (path.startswith("/api/admin/") or path.startswith("/api/kb/")) \
                and ident["role"] != "admin":
            return JSONResponse({"detail": "需要管理员权限"}, status_code=403)
        return await call_next(request)

    @application.get("/login")
    def login_page():
        """登录/注册双 Tab 页。"""
        return HTMLResponse(LOGIN_PAGE)

    # ---- 用户系统 auth 路由（2026-12-28） ----

    def _set_auth_cookie(resp, uid: int, role: str, request: Request):
        resp.set_cookie(
            auth_mod.COOKIE_AUTH,
            auth_mod.make_auth_token(uid, role, auth_mod.cookie_secret()),
            max_age=auth_mod.LOGIN_TTL, httponly=True, samesite="lax",
            secure=request.url.scheme == "https",
        )
        return resp

    def _inherit_guest_sessions(request: Request, store: SessionStore, uid: int):
        """游客数据继承：guest cookie 名下会话转移给新登录账号（转移非复制）。"""
        g = auth_mod.parse_guest_token(
            request.cookies.get(auth_mod.COOKIE_GUEST), auth_mod.cookie_secret())
        if g:
            gid = g["guest_id"]
            store._conn.execute(
                "UPDATE sessions SET owner_key = ? WHERE owner_key = ?",
                (f"u:{uid}", f"g:{gid}"),
            )
            store._conn.commit()

    @application.post("/api/auth/register")
    def api_auth_register(body: RegisterBody, request: Request):
        store = SessionStore(db_path)
        if (store.get_config("registration_open", "true") or "true").lower() != "true":
            raise HTTPException(status_code=403, detail="当前未开放注册")
        if not auth_mod.valid_username(body.username):
            raise HTTPException(status_code=422,
                                detail="用户名需 3-32 位字母数字下划线")
        if not auth_mod.valid_password(body.password):
            raise HTTPException(status_code=422, detail="密码至少 8 位")
        if store.get_user_by_username(body.username) is not None:
            raise HTTPException(status_code=409, detail="用户名已存在")
        u = store.create_user(body.username, auth_mod.hash_password(body.password))
        _inherit_guest_sessions(request, store, u["id"])  # 注册继承试用数据
        resp = JSONResponse({"id": u["id"], "username": u["username"],
                             "role": u["role"]}, status_code=201)
        return _set_auth_cookie(resp, u["id"], "user", request)  # 注册即登录

    @application.post("/api/auth/login")
    def api_auth_login(body: LoginBody, request: Request):
        store = SessionStore(db_path)
        account = body.account.strip()
        user = store.get_user_by_username(account)
        if user is None:
            user = store.get_user_by_email(auth_mod.norm_email(account))
        if user is None:  # 假 bcrypt 校验防时序侧信道；统一文案防枚举
            auth_mod.verify_password(body.password, auth_mod._DUMMY_HASH)
            raise HTTPException(status_code=401, detail="用户名或密码错误")
        if not auth_mod.verify_password(body.password, user["password_hash"]):
            raise HTTPException(status_code=401, detail="用户名或密码错误")
        if user["status"] != "active":
            raise HTTPException(status_code=403, detail="账号已被封禁")
        store.touch_last_login(user["id"])
        _inherit_guest_sessions(request, store, user["id"])
        resp = JSONResponse({"id": user["id"], "username": user["username"],
                             "role": user["role"]})
        return _set_auth_cookie(resp, user["id"], user["role"], request)

    @application.post("/api/auth/logout")
    def api_auth_logout():
        from fastapi import Response as FastAPIResponse
        resp = FastAPIResponse(status_code=204)
        resp.delete_cookie(auth_mod.COOKIE_AUTH)
        resp.delete_cookie(auth_mod.COOKIE_GUEST)
        return resp

    @application.get("/api/auth/me")
    def api_auth_me(request: Request):
        store = SessionStore(db_path)
        date = datetime.now(ZoneInfo("Asia/Shanghai")).strftime("%Y-%m-%d")
        role = getattr(request.state, "role", None)
        subject = getattr(request.state, "subject", None)
        if role in ("user", "admin") and subject:
            user = request.state.user or store.get_user(int(subject.split(":")[1]))
            std_used, deep_used = store.get_quota(subject, date)
            deep_limit = quota_mod.deep_limit_for(
                role, bool(user and user["email_verified"]), store)
            out = {
                "role": role,
                "username": user["username"] if user else None,
                "quota": {
                    "std_used": std_used,
                    # admin 不受额度限制（check_generation_quota 对 admin 直接放行
                    # 不落库），限额语义返回 null——前端据此显示「不限」而非误导性 0/3
                    "std_limit": None if role == "admin" else quota_mod._int_config(
                        store, "user_daily_std_limit", 3),
                    "deep_used": deep_used,
                    # deep_limit_for 对 admin 本就返回 None（不限）
                    "deep_limit": deep_limit,
                },
            }
            if user and user.get("email"):
                out["email"] = user["email"]
                out["email_verified"] = bool(user["email_verified"])
            return out
        g_used = store.get_quota(subject, date)[0] if subject else 0
        return {"role": "guest", "quota": {
            "std_used": g_used,
            "std_limit": quota_mod._int_config(store, "guest_daily_std_limit", 3),
            "deep_used": 0, "deep_limit": 0,
        }}

    @application.post("/api/auth/email")
    def api_auth_email(body: EmailBody, request: Request):
        if getattr(request.state, "role", None) not in ("user", "admin"):
            raise HTTPException(status_code=401, detail="请先登录")
        sender = mail_mod.get_mail_sender()
        if sender is None:
            raise HTTPException(status_code=503, detail="邮件服务未配置")
        base = os.environ.get("TRIP_AGENT_BASE_URL") or str(request.base_url).rstrip("/")
        # 占用/格式异常捕获（最终审查 M5）：EmailTaken → 409、格式坏 → 422，
        # 原先未捕获直接 500（规格 §9 要求 409 + 文案）。
        try:
            auth_mod.request_email_bind(
                SessionStore(db_path), sender, request.state.user["id"], body.email, base)
        except auth_mod.EmailTaken:
            raise HTTPException(status_code=409,
                                detail="该邮箱已被其他账号绑定")
        except ValueError:
            raise HTTPException(status_code=422, detail="邮箱格式不正确")
        return {"ok": True, "message": "验证邮件已发送，请查收"}

    @application.post("/api/auth/email/unbind")
    def api_auth_email_unbind(request: Request):
        if getattr(request.state, "role", None) not in ("user", "admin"):
            raise HTTPException(status_code=401, detail="请先登录")
        auth_mod.unbind_email_account(
            SessionStore(db_path), request.state.user["id"])
        return {"ok": True, "message": "邮箱已解绑"}

    @application.post("/api/auth/forgot-password")
    def api_auth_forgot(body: EmailBody, request: Request):
        sender = mail_mod.get_mail_sender()
        if sender is None:
            raise HTTPException(status_code=503, detail="邮件服务未配置")
        # 兜底与 bind 端点统一（最终审查 m2）：原硬编码 localhost 在未配
        # TRIP_AGENT_BASE_URL 的生产环境会发出打不开的重置链接。
        base = os.environ.get("TRIP_AGENT_BASE_URL") or str(request.base_url).rstrip("/")
        auth_mod.request_password_reset(
            SessionStore(db_path), sender, body.email, base)
        # 防枚举：无论邮箱是否存在统一成功文案
        return {"ok": True, "message": "若该邮箱已绑定，将收到重置邮件"}

    @application.post("/api/auth/reset-password")
    def api_auth_reset(body: ResetBody):
        try:
            auth_mod.reset_password(SessionStore(db_path), body.token,
                                    body.new_password)
        except auth_mod.InvalidToken:
            raise HTTPException(status_code=400, detail="链接无效或已过期，请重新申请")
        except ValueError:
            raise HTTPException(status_code=422, detail="密码至少 8 位")
        return {"ok": True, "message": "密码已重置，请重新登录"}

    _RESULT_PAGE = """<!doctype html><html lang="zh"><head><meta charset="utf-8"/>
<meta name="viewport" content="width=device-width,initial-scale=1"/><title>{title} · 行程管家</title>
<style>body{{margin:0;min-height:100vh;display:flex;align-items:center;justify-content:center;
background:#f0f9ff;font-family:system-ui,"PingFang SC",sans-serif}}
.card{{background:#fff;border-radius:14px;padding:40px 44px;text-align:center;
box-shadow:0 4px 24px rgba(3,105,161,.15);border:2.5px solid #0369A1}}
h2{{margin:0 0 10px;color:#0F172A}}p{{color:#475569;font-size:14px}}a{{color:#0369A1}}</style>
</head><body><div class="card"><h2>{title}</h2><p>{msg}</p><p><a href="/">返回首页</a></p></div></body></html>"""

    @application.get("/verify-email")
    def verify_email_page(request: Request):
        token = request.query_params.get("token", "")
        store = SessionStore(db_path)
        try:
            auth_mod.verify_email_token(store, token)
            title, msg = "验证成功", "邮箱已绑定，深度模式每日额度已 +1"
        except auth_mod.InvalidToken:
            title, msg = "验证失败", "链接无效或已过期，请重新绑定邮箱"
        except auth_mod.EmailTaken:
            title, msg = "验证失败", "该邮箱已被其他账号绑定"
        return HTMLResponse(_RESULT_PAGE.format(title=title, msg=msg))

    @application.get("/reset-password")
    def reset_password_page(request: Request):
        token = request.query_params.get("token", "")
        form = RESET_PASSWORD_PAGE.replace("__TOKEN__", token)
        return HTMLResponse(form)

    @application.post("/api/share-link")
    def api_share_link(body: ShareLinkBody, request: Request):
        """签发游客免登分享链接（2026-12-26）：HMAC 签名 + SHARE_TTL 过期。
        仅登录用户可签发自己名下行程（用户系统 2026-12-28：plan_dir 反查
        sessions.owner_key 归属校验）；返回相对 path，前端拼 origin 得完整
        URL。重新调用即续签（新的过期窗口）。"""
        if not _DIR_NAME_RE.match(body.dir):
            raise HTTPException(status_code=400, detail="非法目录名")
        # 归属校验：dir → session → owner_key 必须等于当前主体
        owner_row = SessionStore(db_path)._conn.execute(
            "SELECT s.owner_key FROM plan_dir p"
            " JOIN sessions s ON s.id = p.session_id WHERE p.dir_name = ?",
            (body.dir,),
        ).fetchone()
        subject = getattr(request.state, "subject", None)
        if owner_row is None or owner_row[0] is None or owner_row[0] != subject:
            raise HTTPException(status_code=404, detail="行程不存在")
        if not (runs_dir / body.dir / "plan.html").is_file():
            raise HTTPException(status_code=404, detail="行程不存在")
        exp = int(time.time()) + SHARE_TTL
        path = f"/t/{body.dir}/plan.html?e={exp}&s={_share_sign(body.dir, exp)}"
        return {"ok": True, "path": path, "expires_at": exp}

    def _plan_events(sid: str, state: RequirementState, history: list[dict] | None = None,
                     enhancements: Enhancements | None = None,
                     theme: str | None = None, quota_ctx: dict | None = None):
        """规划 SSE 生成器：后台线程跑 run_pipeline，queue.Queue 桥接事件。

        theme（可选，2026-12-28 模板可选）：深度模式的用户色卡选择（五枚举之一）。
        worker 内落到 req.theme 供编排层主题覆盖（优先级最高）；None = 不指定
        （LLM 自选 + THEME_HINTS 兜底照常）。普通模式由 api_plan 锁 "classic" 原版。
        chat 自动规划与 /api/plan 共用。worker 内 to_request/依赖构造/run_pipeline
        全程在后台线程；生成器线程只消费 queue；llm 在 submit 前构造（仅读环境变量
        无 IO，线程共享安全）、由 worker 闭包使用；生成器在 result/error（q.put 即
        worker 已收尾，写入可见）读一次 llm.total_usage 附到事件——本次规划的 LLM
        总消耗。history（可选，2026-12-24 修）：最近对话（含摘要与用户修正），透传
        给 run_pipeline 供 N4 编排吸收行程级修正。

        enhancements（可选，深度模式 Task 9）：非空即深度请求——抢锁成功后记
        plan_depth[sid]="deep"（会话视图 planning_depth 透出，worker 收尾 pop），
        worker 内按 _accepts_param 探测后以 enhancements= 传给 run_pipeline；None 时
        kwargs 不含该键，与引入前逐字一致。断连保活（R1，见生成器 finally 注释）对
        两种模式同路径生效。

        同会话互斥（Task 3）：入口先抢 sid 级规划锁；抢不到说明该会话已有规划在跑
        → 返回只 yield 一条 error 事件的生成器（HTTP 仍 200，不启动 worker、不建
        executor），避免并发写同一 plan-{sid[:8]} 目录。
        """
        if not _acquire_plan_lock(sid):
            # BUSY 拒绝不消耗配额（最终审查 M4）：调用方已扣，worker 未启动、
            # 无 refund 通道——在此同步退回（生成器可能不被消费，须在定义前退）。
            if quota_ctx and quota_ctx.get("subjects"):
                try:
                    quota_mod.refund_generation_quota(
                        SessionStore(db_path), quota_ctx["subjects"],
                        quota_ctx["date"], quota_ctx.get("mode", "std"))
                except Exception:  # 退回失败不影响 BUSY 拒绝
                    pass
            def _rejected():
                yield _sse("error", {"message": PLAN_BUSY_MESSAGE})
            return _rejected()
        # 修复轮 P3-2：抢锁成功→返回生成器之间的构造/装配阶段若抛异常（queue /
        # ThreadPoolExecutor / _default_llm 构造或 submit 失败），必须释放锁后
        # 重新抛出，否则该 sid 的锁被永久占用、后续同会话规划全被误拒。
        def _bridge(node: str, message: str) -> None:
            if node == "timing":                 # 耗时打点：独立 kind，message 为 JSON 串
                q.put(("timing", message))
                return
            q.put(("progress", (node, message)))

        def _worker() -> None:
            try:
                req = state.to_request()
                # 模板可选（2026-12-28）：普通模式锁 "classic" 原版外观；深度模式用
                # 用户色卡选择（None = 跟随智能推荐/目的地兜底）。req.theme 在编排层
                # 的优先级高于 LLM 自选与 THEME_HINTS。
                req.theme = "classic" if enhancements is None else theme
                kwargs = dict(
                    req=req,
                    kb=_default_kb(kb_path),
                    tools=_default_tools(),
                    llm=llm,
                    workdir=workdir,
                    events=_bridge,
                )
                if _accepts_cancel(pipeline.run_pipeline):
                    kwargs["cancel"] = token  # 取消令牌仅作观测点（2026-12-25 起断开不再取消）
                if _accepts_review(pipeline.run_pipeline):
                    kwargs["review"] = True   # 评审闭环：先出评审页，正式页延后到定版
                if history and _accepts_history(pipeline.run_pipeline):
                    kwargs["history"] = history  # 最近对话：N4 吸收行程级修正
                if enhancements is not None and _accepts_param(pipeline.run_pipeline, "enhancements"):
                    kwargs["enhancements"] = enhancements  # 深度模式：六项增强全开
                result = pipeline.run_pipeline(**kwargs)
                # plan_dir 在 worker 侧落库（2026-12-25 修"孤儿评审页"）：原先只在
                # 生成器消费到 result 时落库——规划是长流（约 1 分钟），期间页面
                # 刷新/关闭会掐断 SSE，result 永不送达 → plan_dir 永不落库，磁盘上
                # 已生成的评审页成为"孤儿"、刷新后无法恢复。提前到 worker 完成即写
                # （run_pipeline 正常返回 = 产物已在盘上），流断与否都不再丢登记。
                # 取消/异常路径不会走到这里，语义不变。
                SessionStore(db_path).set_plan_dir(sid, workdir.name)
                q.put(("result", result))
            except PipelineCancelled:
                # 客户端已断开：静默收尾，不再向队列（已断开的连接）推任何事件。
                # 必须置于 except Exception 之前，否则取消会被误当错误事件推送。
                # 取消不退配额（防刷，用户系统 2026-12-28）。
                return
            except Exception as exc:  # ItineraryError/LLMError/RuntimeError 等 → error 收尾不悬挂
                # 生成异常失败 → 自动退回配额（取消不退，用户系统 2026-12-28）
                if quota_ctx and quota_ctx.get("subjects"):
                    try:
                        quota_mod.refund_generation_quota(
                            SessionStore(db_path), quota_ctx["subjects"],
                            quota_ctx["date"], quota_ctx.get("mode", "std"))
                    except Exception:  # 退回失败不影响 error 收尾
                        pass
                q.put(("error", exc))
            finally:
                # 锁生命周期 = worker 生命周期（2026-12-25 修"断开锁泄漏"）：原先
                # release 绑在生成器 finally——客户端断开后生成器挂在 yield 处，
                # finally 被 GC 时序拖延（q.get 最长 600s），期间该会话所有重试规划
                # 的请求全部被 BUSY 拒绝（2026-12-25 实测用户连点 5 次）。worker 是
                # 共享目录的唯一写者，它收尾（完成/异常/取消）即放锁；生成器侧只在
                # "抢锁成功但装配失败"路径兜底（见下方 except BaseException）。
                # 深度标志须先于放锁 pop（深度模式 Task 9）：放锁后同会话的新一轮
                # 深度规划可立即写入 plan_depth[sid]，先放锁再 pop 会误删新持有者的条目。
                application.state.plan_depth.pop(sid, None)
                _release_plan_lock(sid)

        try:
            if enhancements is not None:      # 深度请求：标志随锁写入（会话视图透出）
                application.state.plan_depth[sid] = "deep"
            q: queue.Queue = queue.Queue()
            workdir = runs_dir / f"plan-{sid[:8]}"
            executor = ThreadPoolExecutor(max_workers=PLAN_WORKERS)
            llm = chat_mod._default_llm()
            token = CancelToken()
            application.state.active_tokens[sid] = token  # 观测点：R1 保活下断开后 token 仍不应置位
            executor.submit(_worker)
        except BaseException:
            # 装配失败：worker 未启动，深度标志与锁一并回滚（否则 planning_depth 残留）
            application.state.plan_depth.pop(sid, None)
            _release_plan_lock(sid)
            raise

        def _gen():
            try:
                yield _sse("progress", {"node": "plan", "message": "开始规划"})
                waited = 0.0
                while True:
                    try:
                        kind, payload = q.get(timeout=HEARTBEAT_INTERVAL)
                    except queue.Empty:
                        waited += HEARTBEAT_INTERVAL
                        if waited >= PIPELINE_QUEUE_TIMEOUT:
                            yield _sse("error", {"message": "规划超时，请稍后重试"})
                            return
                        # SSE 注释帧心跳（2026-12-25 修"断开不释放锁"）：原先在两次
                        # worker 事件之间流可沉默数分钟（LLM 编排期），客户端断开
                        # 无法被感知——生成器挂在 yield 处、finally 被 GC 拖延，锁与
                        # 取消令牌双双失守。空闲期每 15s 发一帧注释，断开在下次 send
                        # 即时暴露（OSError → 流收尾（不取消，见 finally 注释））。注释帧无
                        # "event: " 行，前端 handleBlock 对其返回 null 天然丢弃。
                        yield ": ping\n\n"
                        continue
                    if kind == "progress":
                        node, message = payload
                        yield _sse("progress", {"node": node, "message": message})
                        continue
                    elif kind == "timing":
                        yield _sse("timing", json.loads(payload))
                        continue
                    elif kind == "result":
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
                        # 评审闭环：result 同时透出 review_url（前端在对话里嵌评审页）；
                        # plan_url 为定版后的正式页地址（未定版前该路由 404，门禁）。
                        yield _sse("result",
                                   {"plan_url": f"/t/{workdir.name}",
                                    "review_url": f"/t/{workdir.name}/review",
                                    "review": True,
                                    "summary": summary,
                                    "detail": detail})
                        return
                    yield _sse("error", {"message": str(payload),
                                         "usage": dict(llm.total_usage)})
                    return
            finally:
                # 断开不再取消（2026-12-25 用户裁决）：手机网络对 30s+ SSE 长流
                # 不稳（实测 6/6 中途断开），原「断开即 cancel」把每次规划都掐死在
                # LLM 完成后的检查点——静默无产物、用户刷新重试死循环。现改为：
                # 断开后 worker 继续跑完并落盘（plan_dir 由 worker 侧落库），
                # 用户刷新/重进会话经 /api/sessions/{sid} 拿 review_url 恢复。
                # 代价：用户中途放弃时后台仍会跑完（少量 LLM 费用）；同会话
                # 规划期间重试被 plan lock 拦截（PLAN_BUSY_MESSAGE）。
                # 深度请求同路径继承（2026-12-27 对账）：depth=deep 与普通模式共用本生成器
                # 与 worker，断开后同样跑完落库、planning_depth 随 worker 收尾 pop。
                executor.shutdown(wait=False)
                # 回收观测点（Task 2 审查 P3-2）：长跑服务里 sid→token 会无界增长，
                # 流结束（完成/异常/取消/断开四路径）即移除。
                application.state.active_tokens.pop(sid, None)
                # 锁释放已移至 _worker finally（worker 收尾即放，2026-12-25）：此处
                # 不再 release——避免与"worker 已放锁、新规划已抢到"的竞态下误放
                # 新持有者的锁。

        return _gen()

    @application.post("/api/chat")
    def api_chat(body: ChatBody, request: Request):
        if body.session_id and not _SESSION_ID_RE.match(body.session_id):
            raise HTTPException(status_code=400, detail="非法 session_id")
        store = SessionStore(db_path)  # 每请求新建实例
        if body.session_id:
            # 归属校验（最终审查 M1）：传他人 sid 可读写其会话（消息泄露+污染），
            # 与 sessions 详情/删除同口径——非本人一律 404。
            _require_own_session(request, store, body.session_id)
            sid = body.session_id
        else:
            # 首聊建会话必须归属当前主体（修复轮补丁：create_session() 无 owner
            # 会造出无主会话，第二轮消息起被归属校验 404，对话无法继续）。
            # 登出竞态兜底（2026-12-28）：无 cookie 时 subject=None，守卫已签发
            # pending_guest_id——用其归属，杜绝 NULL 孤儿（实测：登出后零间隔
            # chat 曾产生归属 None 的任务，列表不可见、续聊 404）。
            owner = (getattr(request.state, "subject", None)
                     or getattr(request.state, "pending_subject", None))
            sid = store.create_session(owner)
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
            yield _state_event(state, sid, turn.is_modification)
            # N2 硬门：以状态机 destination 缺失为准，不只依赖 candidates_needed
            if candidates_branch:
                card = recommend_destinations(state, chat_mod._default_llm(),
                                              _default_tools())
                yield _sse("candidates",
                           {"candidates": card.candidates, "reply": card.reply,
                            "dropped": card.dropped})  # B5：severe 剔除候选随事件透出
            elif confirm_branch:
                # 用户显式确认 → 起规划（同 /api/plan 桥接；同样带最近对话）
                # 确认即生成：扣生成配额（用户系统 2026-12-28），超限 → error 事件
                try:
                    quota_ctx = _consume_generation_quota(request, "std")
                except quota_mod.QuotaExceeded as exc:
                    # status 字段（最终审查 m1）：前端 quota-guide 以 b.status===429
                    # 判定，缺省则注册引导不渲染（/api/plan 的 HTTP 429 路径有）。
                    yield _sse("error", {"message": exc.detail, "used": exc.used,
                                         "limit": exc.limit, "status": 429})
                    return
                yield _sse("message", {"role": "assistant", "text": READY_MESSAGE})
                yield from _plan_events(sid, state, history, quota_ctx=quota_ctx)

        return StreamingResponse(_gen(), media_type="text/event-stream",
                                 headers=_SSE_HEADERS)

    @application.post("/api/summary")
    def api_summary(body: SummaryBody, request: Request):
        """文字摘要：要素齐后，先让模型写一段**文字行程方案**（不生成正式页、不落 tripData）。

        2026-12-24 新增（用户口径）：产物落一条 role="summary" 的消息——这样它天然进对话
        历史，刷新/重放不会丢，且详情接口据此给出 text_summary_done，供前端把 CTA 从
        「文字摘要」切到第二阶段「开始规划」（直到用户点开工为止）。
        要素未齐一律 422（按钮本不该出现，防越权调用）；模型失败 503 人话提示。
        """
        if not _SESSION_ID_RE.match(body.session_id or ""):
            raise HTTPException(status_code=400, detail="非法 session_id")
        store = SessionStore(db_path)
        # 归属校验（最终审查 M1）：原 _require_session 只验存在性，游客可读他人
        # 行程要素摘要并把 summary 消息写进他人会话——改 _require_own_session 同口径。
        _require_own_session(request, store, body.session_id)
        state = store.get_state(body.session_id)
        if not state.is_ready():
            raise HTTPException(status_code=422,
                                detail="核心要素还没齐，补齐后再要文字摘要（%s）" % state.summary())
        try:
            # 最近对话必须传入（2026-12-24 修）：行程级修正（如"把长城改为长陵"）
            # 不落在要素字段里、只活在对话中，不传则新摘要照旧、修正丢失。
            history = store.recent_messages(body.session_id, HISTORY_LIMIT)
            text = chat_mod.text_summary(state, chat_mod._default_llm(), history)
        except (LLMError, LLMParseError) as exc:
            raise HTTPException(status_code=503, detail=_llm_failure_detail(exc))
        text = (text or "").strip()
        if not text:
            raise HTTPException(status_code=503, detail="模型调用失败：返回的摘要为空，请重试")
        store.add_message(body.session_id, "summary", text)
        return {"ok": True, "text": text}

    @application.post("/api/asr")
    async def api_asr(request: Request):
        """语音输入（2026-12-26 方案B：录音+云ASR）：前端 MediaRecorder 录音已由
        WebAudio 解码重采样为 16kHz/16bit/单声道裸 PCM 上传（octet-stream），本接口
        转发讯飞语音听写（iat v2）返回文本。登录保护由全局中间件承担；凭证缺失/
        音频非法/讯飞错误 → 502 人话提示（前端按钮态展示）。
        配额（用户系统 2026-12-28）：每次转写消耗 1 次标准额度（与生成同池防刷）；
        转写失败自动退回。"""
        pcm = await request.body()
        if not pcm:
            raise HTTPException(status_code=400, detail="音频为空")
        # 配额超限 → 429（最终审查 M3：原先未捕获 QuotaExceeded 致 500，
        # 与 /api/plan 同场景口径统一）
        try:
            quota_ctx = _consume_generation_quota(request, "std")
        except quota_mod.QuotaExceeded as exc:
            return JSONResponse({"detail": exc.detail, "used": exc.used,
                                 "limit": exc.limit}, status_code=429)
        try:
            text = await xfyun_asr.recognize(pcm)
        except xfyun_asr.ASRError as exc:
            quota_mod.refund_generation_quota(SessionStore(db_path),
                                              quota_ctx["subjects"],
                                              quota_ctx["date"], "std")
            raise HTTPException(status_code=502, detail=f"语音识别失败：{exc}")
        except Exception as exc:  # 网络中断/超时等非预期异常
            quota_mod.refund_generation_quota(SessionStore(db_path),
                                              quota_ctx["subjects"],
                                              quota_ctx["date"], "std")
            raise HTTPException(status_code=502, detail=f"语音识别服务不可用：{exc}")
        return {"ok": True, "text": text}

    @application.post("/api/plan")
    def api_plan(body: PlanBody, request: Request):
        if not _SESSION_ID_RE.match(body.session_id):
            raise HTTPException(status_code=400, detail="非法 session_id")
        # 深度模式角色门控（用户系统 2026-12-28）：游客禁用（后端强校验，前端置灰兜底）
        if body.depth == "deep" and getattr(request.state, "role", "guest") not in (
                "user", "admin"):
            raise HTTPException(status_code=403, detail="深度思考模式需注册后使用")
        # 模板可选（2026-12-28）：theme 校验提前到扣配额之前（最终审查 M4——
        # 原先在扣费之后 422，白扣 1 次额度）；仅深度模式生效——五枚举之一原样
        # 透传；普通模式锁 "classic"（用户选择不生效）。
        theme = body.theme
        if theme is not None and theme not in THEMES:
            raise HTTPException(status_code=422, detail="非法主题（须为 classic/imperial/seaside/highland/snow）")
        # 归属校验（最终审查 M1）：非本人会话一律 404，且必须先于扣配额——
        # 越权请求不得消耗调用者额度。
        store = SessionStore(db_path)  # 每请求新建实例
        _require_own_session(request, store, body.session_id)
        state = store.get_state(body.session_id)
        # 生成配额（用户系统 2026-12-28）：成功启动扣减；worker 异常自动退回
        try:
            quota_ctx = _consume_generation_quota(
                request, "deep" if body.depth == "deep" else "std")
        except quota_mod.QuotaExceeded as exc:
            return JSONResponse({"detail": exc.detail, "used": exc.used,
                                 "limit": exc.limit}, status_code=429)
        if body.destination_choice:
            state.apply_patch({"destination": body.destination_choice})
            store.save_state(body.session_id, state)
        # 最近对话必须传给规划（2026-12-24 修）：行程级修正（换景点等）只活在
        # 对话里，不传则正式行程/评审页不会体现摘要里的修正。
        history = store.recent_messages(body.session_id, HISTORY_LIMIT)
        # 深度模式（Task 9）：仅精确 "deep" 触发；其它值（"DEEP"/空串/null）一律普通
        # 模式，非字符串由 pydantic 拒收 422——非法值不得 500。
        enhancements = deep_preset() if body.depth == "deep" else None
        return StreamingResponse(_plan_events(body.session_id, state, history, enhancements,
                                              theme=theme, quota_ctx=quota_ctx),
                                 media_type="text/event-stream",
                                 headers=_SSE_HEADERS)

    # ---------- 评审闭环：评审页路由 + 三按钮接口（保存 / 提交修订 / 定版） ----------
    def _review_workdir(dir_name: str) -> Path:
        """评审接口的目录校验（白名单 + 存在性）→ workdir；不合法抛 HTTPException。"""
        if not _DIR_NAME_RE.match(dir_name or ""):
            raise HTTPException(status_code=400, detail="非法目录名")
        workdir = runs_dir / dir_name
        if not workdir.is_dir():
            raise HTTPException(status_code=404, detail="行程不存在")
        return workdir

    def _require_own_dir(request: Request, dir_name: str) -> None:
        """评审操作归属校验（最终审查 M1）：dir 可从公开分享链接 URL 获得，
        不校验则任何游客可写他人草稿/烧 LLM 提交修订/定版他人行程。经 plan_dir
        反查 sessions.owner_key，非本人一律 404（不泄露存在性）——与 share-link
        签发端点同口径（规格 §9.2 改造清单漏列 review 端点，此处补齐）。"""
        if not _DIR_NAME_RE.match(dir_name or ""):
            raise HTTPException(status_code=400, detail="非法目录名")
        row = SessionStore(db_path)._conn.execute(
            "SELECT s.owner_key FROM plan_dir p"
            " JOIN sessions s ON s.id = p.session_id WHERE p.dir_name = ?",
            (dir_name,),
        ).fetchone()
        subject = getattr(request.state, "subject", None)
        if row is None or row[0] is None or row[0] != subject:
            raise HTTPException(status_code=404, detail="行程不存在")

    def _latest_review_path(workdir: Path):
        """最新评审页（版本号最大）的绝对路径；无则 None。"""
        best = None
        try:
            names = os.listdir(workdir)
        except OSError:
            return None
        for name in names:
            m = _REVIEW_FILE_RE.match(name)
            if m:
                ver = int(m.group(1))
                if best is None or ver > best[0]:
                    best = (ver, name)
        return (workdir / best[1]) if best else None

    @application.get("/t/{dir_name}/review")
    def serve_review_page(dir_name: str, request: Request):
        """评审页路由（须声明在 /t/{dir}/{filename} 之前，否则 review 会被当文件名）。

        服务最新版本 plan-review-v{n}.html；no-cache 避免版本切换后旧页缓存错位。
        归属校验（最终审查 M1/m3）：评审页是 owner 工作流页面（未定版草稿），
        不再免身份放行，且仅目录归属者可看。
        """
        _require_own_dir(request, dir_name)
        workdir = _review_workdir(dir_name)
        path = _latest_review_path(workdir)
        if path is None:
            raise HTTPException(status_code=404, detail="评审页不存在")
        return FileResponse(path, media_type="text/html",
                            headers={"Cache-Control": "no-cache"})

    @application.post("/api/review/save")
    def api_review_save(body: ReviewBody, request: Request):
        """保存草稿：反馈包落到 workdir/review-draft-v{n}.json（localStorage 之外的防丢）。"""
        _require_own_dir(request, body.dir)  # 归属校验（最终审查 M1）
        workdir = _review_workdir(body.dir)
        version = body.version or 1
        path = workdir / ("review-draft-v%d.json" % version)
        path.write_text(json.dumps(body.model_dump(), ensure_ascii=False, indent=2),
                        encoding="utf-8")
        return {"ok": True, "saved": path.name, "edits": len(body.edits)}

    @application.post("/api/review/submit")
    def api_review_submit(body: ReviewBody, request: Request):
        """提交修订：LLM 按反馈改 tripData → 写 changelog → 重渲评审页（版本 +1）。

        同一 dir 串行（非阻塞锁抢不到返回 409）；LLM 校验失败（ReviewError）返回 422。
        调用模型前先做指令可行性预检（review.infeasible_ticket_removal）：门票预算与
        行程景点硬绑定，「只删门票不改景点」的指令自相矛盾，直接以 422 + 人话提示
        回前端（前端既有 toast 会展示 detail），省一次注定无解的模型调用。

        深度初稿（tripData.generationMode == "deep"）走 review.apply_feedback_deep：
        修订后若新增了景点/酒店，即时采集资料（collect.collect_entities，目的地取自
        任务列表里 plan_dir == body.dir 的会话；取不到目的地就不采集）注入 prompt
        重跑一次，可靠度并入 reliability、衔接复检写 tips。普通初稿路径不变。
        """
        _require_own_dir(request, body.dir)  # 归属校验（最终审查 M1）
        workdir = _review_workdir(body.dir)
        with _review_locks_guard:
            lock = _review_locks.setdefault(body.dir, threading.Lock())
        if not lock.acquire(blocking=False):
            raise HTTPException(status_code=409, detail=_REVIEW_SUBMIT_BUSY)
        try:
            json_path = workdir / "tripData.json"
            if not json_path.is_file():
                raise HTTPException(status_code=404, detail="该行程尚无 tripData.json")
            version = body.version or 1
            feedback = body.model_dump()
            (workdir / ("feedback-v%d.json" % version)).write_text(
                json.dumps(feedback, ensure_ascii=False, indent=2), encoding="utf-8")
            old_data = json.loads(json_path.read_text(encoding="utf-8"))
            infeasible = review_mod.infeasible_ticket_removal(old_data, feedback)
            if infeasible:
                raise HTTPException(status_code=422, detail=infeasible)
            llm = chat_mod._default_llm()
            try:
                if old_data.get("generationMode") == "deep":
                    store = SessionStore(db_path)  # 每请求新建实例
                    dest = next((s.get("destination") for s in store.list_sessions()
                                 if s.get("plan_dir") == body.dir), None)
                    enrich = ((lambda ents: collect_mod.collect_entities(dest, ents, _default_tools()))
                              if dest else (lambda ents: {"context": "", "reliability": {}}))
                    new_data = review_mod.apply_feedback_deep(old_data, feedback, llm, enrich)
                else:
                    new_data = review_mod.apply_feedback(old_data, feedback, llm)
            except review_mod.ReviewError as exc:
                raise HTTPException(status_code=422, detail=str(exc))
            except (LLMError, LLMParseError) as exc:
                raise HTTPException(status_code=503, detail=_llm_failure_detail(exc))
            n_changes = review_mod.write_changelog(
                old_data, new_data, str(workdir / review_mod.CHANGELOG_NAME), version + 1)
            json_path.write_text(json.dumps(new_data, ensure_ascii=False, indent=2),
                                 encoding="utf-8")
            review_path = render_review(new_data, workdir / "plan-review.html")
            return {"ok": True, "version": version + 1, "changes": n_changes,
                    "review_url": f"/t/{body.dir}/review", "review_file": review_path.name}
        finally:
            lock.release()

    @application.post("/api/review/finalize")
    def api_review_finalize(body: ReviewBody, request: Request):
        """最终定版：由 tripData.json 生成中英正式页（评审门禁放行后的唯一出口）。"""
        _require_own_dir(request, body.dir)  # 归属校验（最终审查 M1）
        workdir = _review_workdir(body.dir)
        json_path = workdir / "tripData.json"
        if not json_path.is_file():
            raise HTTPException(status_code=404, detail="该行程尚无 tripData.json")
        version = body.version or 1
        (workdir / ("feedback-v%d.json" % version)).write_text(
            json.dumps(body.model_dump(), ensure_ascii=False, indent=2), encoding="utf-8")
        llm = chat_mod._default_llm()
        try:
            result = pipeline.finalize_review(workdir, llm, lambda n, m: None)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc))
        payload = {
            "ok": True,
            "plan_url": f"/t/{body.dir}",
            "md_url": f"/t/{body.dir}/plan.md",
            "verify_passed": bool(result.verify and result.verify.passed),
        }
        # 定版响应补最新行程数据（2026-12-26 修）：修订改过时间/预算后，对话结果卡
        # 一直复用首次规划的旧快照——根因是修订只更新磁盘与评审页 iframe，评审卡上的
        # detail 快照不随修订更新，而定版响应原先又不带新数据。此时 tripData.json 已是
        # 最新，直接返回重建的 detail/summary，前端优先采用。
        try:
            td = json.loads(json_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            td = None
        if isinstance(td, dict):
            payload["detail"] = _result_detail(td)
            budget = td.get("budget") if isinstance(td.get("budget"), dict) else {}
            payload["summary"] = (f"{td.get('title', '')}"
                                  f"｜预估 ¥{budget.get('total', 0)}")
        if result.en_html_path is not None:
            payload["en_plan_url"] = f"/t/{body.dir}/plan-en.html"
        return payload

    # ---------- 任务列表（会话 = 一个任务）：列表 / 详情（历史重放） / 删除 / 重命名 ----------
    _TASK_STATUS_LABEL = {"chatting": "对话中", "planning": "规划中",
                          "review": "评审中", "finalized": "已定版"}

    def _task_view(row: dict) -> dict:
        """会话行 → 任务列表项：补磁盘侧状态（最新评审版本 / 是否已定版）与自动标题。

        标题口径（2026-12-26 用户定）：用户重命名 > 「plan：YYMMDD-HH:MM」（创建时刻，
        替代原目的地兜底——此前一律显示「北京」）> 首条用户消息前 16 字 > 「未命名行程」。
        状态口径：已出正式页 → finalized；有评审页 → review；有行程目录 → planning；
        否则 chatting。磁盘探测失败一律降级（不抛错）——任务列表不该被单个坏目录打成 500。
        """
        dir_name = row.get("plan_dir")
        workdir = (runs_dir / dir_name) if dir_name else None
        review_version = None
        finalized = False
        if workdir is not None and workdir.is_dir():
            finalized = (workdir / "plan.html").is_file()
            try:
                names = os.listdir(workdir)
            except OSError:
                names = []
            for name in names:
                m = _REVIEW_FILE_RE.match(name)
                if m:
                    review_version = max(review_version or 0, int(m.group(1)))
        if finalized:
            status = "finalized"
        elif review_version is not None:
            status = "review"
        elif dir_name:
            status = "planning"
        else:
            status = "chatting"
        title = (row.get("title") or _default_task_title(row.get("created_at"))
                 or (row.get("first_user") or "")[:16] or "未命名行程")
        return {
            "session_id": row["session_id"],
            "title": title,
            "custom_title": row.get("title") or "",
            "destination": row.get("destination") or "",
            "created_at": row.get("created_at") or "",
            "updated_at": row.get("updated_at") or "",
            "last_message": (row.get("last_user") or "")[:60],
            "plan_dir": dir_name,
            "review_version": review_version,
            "finalized": finalized,
            "status": status,
            "status_label": _TASK_STATUS_LABEL[status],
        }

    def _require_session(store, session_id: str) -> dict:
        """白名单 + 存在性校验 → 会话行；不合法/不存在抛 HTTPException。"""
        if not _SESSION_ID_RE.match(session_id or ""):
            raise HTTPException(status_code=400, detail="非法 session_id")
        row = store.get_session(session_id)
        if row is None:
            raise HTTPException(status_code=404, detail="任务不存在")
        return row

    def _require_own_session(request: Request, store: SessionStore,
                             session_id: str) -> dict:
        """归属校验（2026-12-28 用户系统）：非本人会话一律 404（不泄露存在性）。"""
        row = _require_session(store, session_id)
        subject = getattr(request.state, "subject", None)
        if subject is not None and row.get("owner_key") != subject:
            raise HTTPException(status_code=404, detail="任务不存在")
        return row

    def _consume_generation_quota(request: Request, mode: str) -> dict:
        """生成入口扣配额（plan/asr；chat 对话不扣——对话是转化漏斗必经路径）。
        返回 quota_ctx（subjects/date）供失败退回；超限抛 QuotaExceeded → 429。"""
        store = SessionStore(db_path)
        role = getattr(request.state, "role", None) or "guest"
        subject = getattr(request.state, "subject", None) or ""
        user = getattr(request.state, "user", None)
        user_id = int(subject[2:]) if subject.startswith("u:") else None
        return quota_mod.check_generation_quota(
            store, role=role, guest_id=getattr(request.state, "guest_id", None),
            ip=quota_mod.client_ip(request),
            email_verified=bool(user and user.get("email_verified")),
            mode=mode, user_id=user_id)

    @application.get("/api/sessions")
    def api_sessions(request: Request):
        """任务列表（会话 = 一个任务），按最后活动时间倒序；仅本人会话。"""
        store = SessionStore(db_path)
        subject = getattr(request.state, "subject", None)
        return {"sessions": [_task_view(r)
                             for r in store.list_sessions(subject)]}

    @application.get("/api/sessions/{session_id}")
    def api_session_detail(session_id: str, request: Request):
        """单个任务的还原数据：完整对话 + 计划目录 + 评审/正式页 URL（历史重放用）。

        重放要做到与实时一致的结果卡/预览卡，光有 URL 不够，故这里补两样：
        - detail：六字段摘要（复用 _result_detail 从 tripData.json 重建）——实时事件
          里 detail 只存在于 SSE 流中，历史里没有任何地方存它，不重建则重放出来是空卡；
        - en_plan_url / summary：英文页是渲染时固化的静态文件，磁盘上在不在决定前端
          能不能给出「English」入口（2026-12-21 实测：产物在、重放却切不了英文），
          故按 plan-en.html 是否存在探测，探测失败一律当不存在、不抛错。

        2026-12-24 再补 requirement / missing：要素栏与「开始规划」按钮原先也只活在 SSE
        流里，刷新后整块丢失。需求状态本身一直落库（requirement_state 表，api_chat 每轮
        save_state），故按 state 补给，与实时 state 事件同形状；missing 由 missing_core()
        现算，要素齐则为空数组（前端据此重建开工按钮）。

        2026-12-27 再补 planning_depth（深度模式 Task 9）：与 planning 同源随锁走，
        深度规划进行中为 "deep"，否则 None——刷新后前端据 planning + planning_depth
        还原「深度思考中」或普通「规划进行中」占位并轮询。
        """
        store = SessionStore(db_path)
        row = _require_own_session(request, store, session_id)
        view = _task_view(row)
        dir_name = view["plan_dir"]
        view["messages"] = store.get_messages(session_id)
        # 是否已经出过「文字摘要」（role="summary" 的消息）——前端据此把 CTA 直接切到
        # 第二阶段「开始规划」；摘要本身就在 messages 里，重放时会照常渲染成助手气泡。
        view["text_summary_done"] = any(
            (m.get("role") == "summary") for m in view["messages"])
        # 规划进行中标志（2026-12-25 修"刷新后误显示开始规划按钮"）：锁 = worker
        # 生命周期（worker finally 即放），worker 在跑即 planning=true。前端刷新恢复
        # 时据此显示「规划进行中…」并轮询，而不是可点击的开工按钮——原口径下刷新
        # 后要素齐 + 无 plan_dir 就还原出 CTA，点击必然撞 BUSY 锁（实测截图）。
        _lock = _PLAN_LOCKS.get(_plan_lock_key(session_id))
        view["planning"] = bool(_lock is not None and _lock.locked())
        # 深度口径（深度模式 Task 9）：规划进行中为 "deep"（前端据此还原「深度思考中」
        # 文案而非普通占位）；普通规划 / 未在跑为 None。随 worker 生命周期写入与 pop，不落库。
        view["planning_depth"] = application.state.plan_depth.get(session_id)
        state = store.get_state(session_id)
        view["requirement"] = asdict(state)
        view["missing"] = state.missing_core()
        view["review_url"] = (f"/t/{dir_name}/review"
                              if dir_name and view["review_version"] else None)
        view["plan_url"] = f"/t/{dir_name}" if dir_name and view["finalized"] else None
        view["detail"] = None
        view["summary"] = ""
        view["en_plan_url"] = None
        if dir_name:
            workdir = runs_dir / dir_name
            json_path = workdir / "tripData.json"
            td = None  # 读不出/解析坏都留 None：避免退化成空 dict 后结果卡回退显示「｜预估 ¥0」
            if json_path.is_file():
                try:
                    td = json.loads(json_path.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    td = None
            if isinstance(td, dict):
                view["detail"] = _result_detail(td)
                budget = td.get("budget") if isinstance(td.get("budget"), dict) else {}
                view["summary"] = (f"{td.get('title', '')}"
                                   f"｜预估 ¥{budget.get('total', 0)}")
            if (workdir / "plan-en.html").is_file():
                view["en_plan_url"] = f"/t/{dir_name}/plan-en.html"
        return view

    @application.delete("/api/sessions/{session_id}")
    def api_session_delete(session_id: str, request: Request):
        """删除任务：软删除，只从任务列表移除——磁盘产物与行程页面保留（非破坏性）。"""
        store = SessionStore(db_path)
        _require_own_session(request, store, session_id)
        store.soft_delete_session(session_id)
        return {"ok": True, "removed": session_id,
                "note": "已从任务列表移除；磁盘产物与行程页面保留"}

    @application.post("/api/sessions/{session_id}/title")
    def api_session_rename(session_id: str, body: TitleBody, request: Request):
        """重命名任务；title 传空串即清除自定义标题（回到自动标题）。"""
        store = SessionStore(db_path)
        _require_own_session(request, store, session_id)
        title = (body.title or "").strip()
        if len(title) > 60:
            raise HTTPException(status_code=400, detail="标题过长（上限 60 字）")
        store.set_title(session_id, title)
        return {"ok": True, "title": title}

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
        # no-cache（2026-12-25）：产物文件会被就地补丁/重渲（如 back-agent 行为修正），
        # FileResponse 默认无缓存头 → 浏览器启发式缓存旧 HTML，iframe 内嵌页长期
        # 旧版本（用户手机实测初稿/终稿按钮补丁不生效的根因）。md 同理加头。
        if filename.endswith(".md"):
            return FileResponse(file_path, media_type="text/markdown; charset=utf-8",
                                headers=_NO_CACHE_HEADERS)
        return FileResponse(file_path, media_type="text/html",
                            headers=_NO_CACHE_HEADERS)

    @application.get("/t/{dir_name}")
    def serve_plan_page(dir_name: str):
        if not _DIR_NAME_RE.match(dir_name):
            raise HTTPException(status_code=400, detail="非法目录名")
        html_path = runs_dir / dir_name / "plan.html"
        if not html_path.is_file():
            raise HTTPException(status_code=404, detail="行程不存在")
        return FileResponse(html_path, media_type="text/html",
                            headers=_NO_CACHE_HEADERS)

    @application.get("/")
    def serve_index():
        # React 前端挂载：**默认走新页**（agent/web/dist/index.html，dist 已常态构建）；
        # 仅当显式设置环境变量 TRIP_AGENT_UI=legacy 或 dist 未构建时回退旧测试页
        # （agent/api/static/index.html）。2026-12-24 用户裁决翻转默认值：原迁移期
        # "默认旧页"曾致重启服务时漏带 TRIP_AGENT_UI=react 而整页回退旧壳。
        # no-cache 强制浏览器每次校验版本（防旧页/旧前端缓存错位）。
        react_index = WEB_DIST_DIR / "index.html"
        _ui = os.environ.get("TRIP_AGENT_UI", "").strip().lower()
        use_react = (_ui != "legacy" and react_index.is_file())
        target = react_index if use_react else STATIC_DIR / "index.html"
        return FileResponse(target, media_type="text/html",
                            headers={"Cache-Control": "no-cache"})

    # React 构建产物静态资源挂载（js/css 由 dist/index.html 以 /assets/... 引用）；
    # 仅在目录存在时挂载，未构建（无 dist/assets）不得抛异常。
    _assets_dir = WEB_DIST_DIR / "assets"
    if _assets_dir.is_dir():
        application.mount("/assets", StaticFiles(directory=str(_assets_dir)),
                          name="assets")

    # 智能体头像/favicon（2026-12-26）：public/avatar.svg 构建时原样拷到 dist 根，
    # StaticFiles 只挂 /assets，根路径文件需单独路由；受全局登录中间件保护，
    # 未登录时 favicon 请求 302 失败无碍（登录态浏览器请求自动带 cookie）。
    _avatar_file = WEB_DIST_DIR / "avatar.svg"
    if _avatar_file.is_file():
        @application.get("/avatar.svg")
        def avatar_svg():
            return FileResponse(_avatar_file, media_type="image/svg+xml",
                                headers={"Cache-Control": "max-age=86400"})

    # 使用者头像（2026-12-26 用户自备导游形象图）：同 avatar.svg 模式，
    # public/user-avatar.png 构建时拷到 dist 根，根路径文件需单独路由否则 404
    _user_avatar_file = WEB_DIST_DIR / "user-avatar.png"
    if _user_avatar_file.is_file():
        @application.get("/user-avatar.png")
        def user_avatar_png():
            return FileResponse(_user_avatar_file, media_type="image/png",
                                headers={"Cache-Control": "max-age=86400"})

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

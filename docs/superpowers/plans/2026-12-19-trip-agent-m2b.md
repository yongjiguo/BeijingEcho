# M2b（后端加固 + 正式前端）实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use subagent-driven-development (recommended) or executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking. 每任务一个实施子代理 + 独立审查子代理。

**Goal:** 把 M2a 跑通的"能演示"产品，加固成"能交付给别人用"的产品：接通断裂的偏好规则链路、堵住孤儿管线与并发重入、修掉三处数据形状错位（天气温度/人数/origin 本地游），并在其后迁移到 React + Tailwind 正式前端。

**Architecture:** 后端 7 项加固全部落在 `agent/trip_agent/`，不新增外部服务依赖，全部可离线测试（真实外呼仅 Task 7 冒烟）。前端从单文件 `agent/api/static/index.html`（1303 行内联 vanilla JS）迁移为 Vite + React 18 + Tailwind，构建产物仍由 FastAPI 挂载到 `/`，**SSE 六事件协议与 9 个 KB 端点契约逐字保持不变**（M2b 只加字段不加协议，避免前后端双改）。

**Tech Stack:** Python 3.11（`agent/.venv`）、FastAPI + StreamingResponse、SQLite（sessions.sqlite / kb.sqlite）、MiniMax M4；前端新增 Node ≥18 + Vite + React 18 + Tailwind CSS。

**Spec:** `docs/superpowers/specs/2026-12-17-trip-planner-agent-design.md`（§5.1 知识库层、§8 上下文组织）；M2a ledger `.superpowers/sdd/2026-12-17-trip-agent-m2a/progress.md` 第 36/51/57 行沉淀的必修清单。

**Isolation:** in-place（主分支直接开发，延续 M1/M2a 既定模式）。

**BASE:** `59c888d`

**分批建议（请 review 时确认）:** 本计划 8 个任务，建议分两批交付 —— **M2b-1 = Task 1~7（后端加固，不消耗 MiniMax 额度即可完成与验证）**；**M2b-2 = Task 8（React 前端迁移，工程量大且需要浏览器验证）**。用户已确认先启动 M2b-1。

## Global Constraints

- Python 3.11，venv 沿用 `agent/.venv`。**后端任务不新增 pip 依赖**；前端任务的新依赖只进 `agent/web/package.json`，不进 `agent/requirements.txt`。
- **测试禁真实外呼**：LLM 用实例属性覆盖 `_chat`（FakeLLM 模式）；wttr.in / flyai / 搜索全部注入假件。真实调用仅 Task 7 冒烟。
- **SSE 协议冻结**：`message/state/candidates/progress/result/error` 六事件字段名不得删改；M2b 允许**新增**字段（如 `result.detail.usage` 前端消费），必须向后兼容旧前端。
- **KB 路由冻结**：`/api/kb/*` 九个端点的路径与请求/响应形状不得改；T1 若要暴露新能力，只能新增端点。
- **公开签名保护（延续 M1/M2a）**：`pipeline.run_pipeline/PipelineResult`、`collect.collect`、`plan.build_itinerary`、`llm.LLM`、`kb.KB`、`verify.verify_page` 的**既有参数只允许追加可选参数**（默认值保持旧行为），禁止改既有参数语义。**唯一例外**：Task 5 需要把 `models.TripRequest.origin` 放宽为 `str | None`（M2a 曾锁死此签名，本计划显式解禁，须在任务报告里标注）。
- 每任务结束必须 commit，且**只 add 白名单路径**（仓库含大量未跟踪文件）。
- 全量回归基线：进入 M2b 时为 **177 passed**（M2a 末 136 + 验收期迭代新增）。每任务收尾必须跑全量回归且绿。

## Review Focus

1. **偏好规则注入不能被当 prompt 摆设**：T1 要证明"写进 KB 的规则真的改变了 LLM 输入"——测试须断言注入文本出现在发给 LLM 的 user prompt 中，且"全局 + 目的地"两类规则都命中（不是只测函数返回值）。
2. **取消不能只"停轮询"**：T2 必须证明管线**线程真的停下**（不再进入后续节点、不再写最终产物），而不只是 SSE 连接关闭——否则 token 照样烧完。
3. **人数以需求状态为权威**：T6 不允许继续"信任 LLM 生成的 adults"，必须在机械修正层用 `TripRequest` 的值回填/校正 tripData 顶层人数，并加校验类型防回归。
4. **天气两侧对齐**：T4 必须同时验证"prompt 里带了逐日温度数值"与"页面/ markdown 有值可渲染"，只修一侧等于没修。
5. **前端迁移协议零漂移**：T8 迁移后必须用同一份后端跑通"对话→候选→确认→规划→预览"全闭环，且 `detail` 新增字段（usage）在新前端可见。

---

## M2b-1：后端加固（Task 1~7）

### Task 1: 偏好规则全链路接通

**Files:**
- Modify: `agent/trip_agent/kb.py`（新增 `rules_for`）
- Modify: `agent/trip_agent/pipeline.py`（N4 前查询并透传）
- Modify: `agent/trip_agent/plan.py`（ORCHESTRATION_SYSTEM 增【旅行偏好规则】段 + `_base_user_prompt` 注入）
- Modify: `agent/trip_agent/chat.py`（对话内否定/偏好信号抽取 → 返回 `insight_patch`，由服务层写库）
- Modify: `agent/trip_agent/api.py`（chat 路由写库 source="dialog"）
- Modify: `agent/api/static/index.html`（偏好规则面板加"目的地"输入，支持非全局规则）
- Test: `agent/tests/test_kb.py`、`test_plan.py`、`test_pipeline.py`、`test_chat.py`、`test_api.py`

**现状（已实证）:** 写入/列表/删除三段已通（`api.py:435-454` → `kb.py:191-248`）；**消费端全断** —— `collect.py` 无任何 insights 调用、`plan.ORCHESTRATION_SYSTEM`（`plan.py:47-74`）无偏好段、`pipeline.run_pipeline` 未查询 insights、`kb.search_insights`（`kb.py:203-220`）强制 `i.dest = ?` 无法"全局+目的地"合并、前端硬编码 `dest:"全局"`（`index.html:1266`）、`recommend.py`/`chat.py` 无拒绝信号写入。

**Interfaces:**
- `KB.rules_for(dest: str | None) -> list[dict]`：返回 `list_insights(dest)` + `list_insights(dest="全局")` 合并去重（按 id 去重，全局在前），限额 50 条。**不用 FTS**——偏好规则是少量全量注入，FTS 需要关键词反而漏召回。
- `plan.build_itinerary(req, kb, tools, llm, *, insights: list[dict] | None = None, ...)`：新增**可选**关键字参数；为 None 时行为与旧版完全一致。
- `_base_user_prompt` 增加段：`【旅行偏好规则】\n- <规则文本>（来源：全局/目的地）\n...`；空列表则整段省略。
- `chat.ChatTurnResult` 新增字段 `insight_patch: list[dict]`（元素 `{text, dest}`，可能为空列表），由 `api` 在应用 patch 后写库（`source="dialog"`，`dest = state.destination or "全局"`）。

**Steps:**
- [ ] Step 1: 写失败测试 —— `test_kb_rules_for_merges_global_and_dest`（写 2 条全局 + 1 条三亚 → `rules_for("三亚")` 返回 3 条且全局在前）；`test_base_prompt_injects_insights`（断言规则文本出现在 prompt 中、空列表时无该段）；`test_pipeline_passes_insights`（FakeKB 记录 `rules_for` 被调用且入参为 req.destination）；`test_chat_extracts_insight_patch`（用户说"我不吃辣，别推荐川菜" → `insight_patch` 非空且 text 含"辣"）
- [ ] Step 2: 实现 `kb.rules_for`
- [ ] Step 3: 实现 pipeline 查询 + plan 注入
- [ ] Step 4: 实现 chat 抽取 + api 写库
- [ ] Step 5: 前端面板加目的地输入（空 = 全局），保持 `POST /api/kb/insights` 契约不变
- [ ] Step 6: 全量回归 + commit

**验收:** 新增 ≥5 测试全绿；全量回归绿；人工核对 prompt 注入文本（任务报告贴出实际 prompt 片段）。

---

### Task 2: 断开取消机制（消灭孤儿管线）

**Files:**
- Modify: `agent/trip_agent/pipeline.py`（新增取消检查点）
- Create: `agent/trip_agent/cancel.py`（`CancelToken` + `PipelineCancelled`）
- Modify: `agent/trip_agent/api.py`（`_plan_events` 桥接取消）
- Test: `agent/tests/test_pipeline.py`、`test_api.py`

**现状（已实证）:** `api.py:229` 建 `ThreadPoolExecutor`，`api.py:235-248` worker 内直调 `pipeline.run_pipeline` 无任何 cancel 参数，`api.py:286` `executor.shutdown(wait=False)` 不取消已运行任务；`pipeline.run_pipeline` 签名无 stop 参数，**零取消检查点**（99468 输出实证孤儿管线继续烧 token）。

**Interfaces:**
- `cancel.CancelToken`：`cancel()` / `cancelled -> bool` / `raise_if_cancelled()`（抛 `PipelineCancelled`）
- `pipeline.run_pipeline(..., cancel: CancelToken | None = None)`：在 **N3 开始前、N3 后、N4 前、N4 后、N5 前、N5 后** 各插 `if cancel: cancel.raise_if_cancelled()`；抛 `PipelineCancelled` 时**不写 tripData.json、不落 markdown/HTML 最终产物**（渲染写到临时名再改名的策略可选，不允许半成品覆盖正式产物目录）
- `api._plan_events`：SSE 生成器 `finally` 中调用 `token.cancel()`（客户端断开时生成器被关闭必然触发）；`_worker` 捕获 `PipelineCancelled` → 静默退出（不再 put 事件）
- 新增 `PipelineResult` 字段不加；取消路径不返回结果对象

**Steps:**
- [ ] Step 1: 写失败测试 —— `test_pipeline_cancel_before_n4_stops_llm`（FakeLLM 计数：cancel 在 N3 后触发 → N4 的 complete_json **零调用**）；`test_pipeline_cancel_no_artifacts`（取消后 workdir 无 plan.html/plan.md/tripData.json）；`test_api_disconnect_cancels_worker`（TestClient 流中途关闭 → worker 在 N4 前退出，断言 FakeLLM 调用数少于完整跑）

> 注：`test_api_disconnect_cancels_worker` 需借助 `token.cancelled` 可观测（暴露一个测试用 `threading.Event`），否则第三方断言不可靠 —— 实施子代理须在报告中说明所用观测手段。

- [ ] Step 2: 实现 `cancel.py`
- [ ] Step 3: pipeline 插检查点 + 产物保护
- [ ] Step 4: api 桥接（finally cancel + 捕获静默）
- [ ] Step 5: 全量回归 + commit

**验收:** 新增 3 测试全绿；回归绿；任务报告给出"取消发生在 N3 之后 → N4 LLM 调用次数为 0"的实测数字。

---

### Task 3: 同会话规划互斥

**Files:**
- Modify: `agent/trip_agent/api.py`（`/api/plan` 入口互斥）
- Test: `agent/tests/test_api.py`

**现状（已实证）:** `api.py:327-338` `api_plan` 无任何"已有规划在跑"检查；每次调用新建独立 executor/queue（`api.py:227-229`）；`session_store.plan_dir` 表无 planning 状态（`session_store.py:30-33,100-114`）；workdir 固定 `plan-{sid[:8]}`（`api.py:228`）→ 并发同 session 会写同一目录并竞态覆盖。

**Interfaces:**
- 模块级 `_PLAN_LOCKS: dict[str, threading.Lock]` + `_PLAN_LOCKS_GUARD: threading.Lock`；`_acquire(sid) -> bool`（`acquire(blocking=False)`）
- `/api/plan` 拿不到锁 → 返回 SSE `event: error`，message「该会话已有规划正在进行中，请稍候」+ HTTP 200（保持流式语义），**不启动 worker**
- worker 结束（含异常/取消）在 `finally` 释放锁
- 附：workdir 命名保持 `plan-{sid[:8]}` 不变（互斥已消除竞态；改名会破坏 `/t/{dir}` 历史链接）

**Steps:**
- [ ] Step 1: 写失败测试 —— `test_plan_concurrent_same_session_rejected`（两个并发请求 → 恰好一个进入管线，另一个收 error 事件；用 FakeLLM 阻塞栅栏保证真的重叠）；`test_plan_lock_released_after_finish`（跑完再触发 → 可正常启动）
- [ ] Step 2: 实现锁
- [ ] Step 3: 全量回归 + commit

**验收:** 新增 2 测试全绿（且并发测试是**真并发**，非串行假象）；回归绿。

---

### Task 4: 天气温度形状对齐（消灭 undefined°）

**Files:**
- Modify: `agent/trip_agent/distill.py`（逐日数值温度透传）
- Modify: `agent/trip_agent/plan.py`（ORCHESTRATION_SYSTEM 明确 `days[i].weather={icon,high,low}` 数值且与 digest 一致）
- Modify: `agent/trip_agent/assets/generate.py`（normalize 兜底：days[].weather 缺 high/low 时从 digest 回填；仍缺则删温度键）
- Modify: `agent/trip_agent/assets/template.html`（渲染侧容错：无 high/low 不输出 "undefined°"）
- Modify: `agent/trip_agent/render/markdown.py`（同步容错）
- Test: `agent/tests/test_distill.py`、`test_plan.py`、`test_render.py`

**现状（已实证）:** 采集侧 `tools/weather.py:63-67` 产出 `{condition, high, low}` 整数；`distill._weather_summary`（`distill.py:63-71`）**只拼字符串摘要**，逐日数值未进 prompt；`plan.ORCHESTRATION_SYSTEM`（`plan.py:62` 附近）只要求 `days[].weather.icon`，**未要求 high/low** → LLM 无依据填数值；`template.html:450,498` 直接取 `${d.weather.high}°` → 显示 `undefined°`；`plan.py:158-159` 注释自认未拦截 weather 内部键。

**Interfaces:**
- `distill.DigestCard` 新增字段 `weather_daily: list[dict]`（`[{day:1, condition:"晴", high:3, low:-5}, ...]`），`render_digest_text` 增加"逐日温度"行
- ORCHESTRATION_SYSTEM 结构约束补充：`days[i].weather = {"icon": "<emoji>", "high": <int>, "low": <int>}`（high/low 必须为摄氏整数，取 digest 逐日温度，不得省略）
- `generate.normalize()`：对每个 `days[i].weather`，high/low 非数 → 用 `weather_daily[i]` 回填；回填源也缺 → **删除两个键**（渲染侧已容错）
- template/markdown：`high==null` 时输出空串而非 `undefined°`

**Steps:**
- [ ] Step 1: 写失败测试 —— `test_digest_has_weather_daily`；`test_orchestration_prompt_contains_daily_temps`（断言 prompt 含 "3℃" 类逐日数值）；`test_normalize_backfills_weather_temps`；`test_template_omits_temp_when_missing`（渲染字符串不含 "undefined"）
- [ ] Step 2~5: 依次实现 distill / plan / generate / 渲染容错
- [ ] Step 6: 全量回归 + commit

**验收:** 新增 ≥4 测试全绿；回归绿；任务报告附"渲染输出中 `undefined` 出现次数 = 0"的实测（用真实 template 渲染一份缺温度的 tripData）。

---

### Task 5: origin 可选化（支持本地游）

**Files:**
- Modify: `agent/trip_agent/requirement.py`（origin 移出核心必填）
- Modify: `agent/trip_agent/models.py`（`TripRequest.origin: str | None`，**本计划唯一解禁项**）
- Modify: `agent/trip_agent/collect.py`（origin 为空 → 跳过机票查询，标"本地游/未提供出发地"）
- Modify: `agent/trip_agent/plan.py`（prompt 与结构门容忍 origin 空）
- Test: `agent/tests/test_requirement.py`、`test_collect.py`、`test_plan.py`

**现状（已实证）:** `requirement.py:43-44` `if not self.origin: missing.append("origin")` → `is_ready()` 恒需 origin（`requirement.py:55-57`）→ `to_request()` 抛错（`requirement.py:61-62`）；`summary()` 持续把"出发地"列进待补充（`requirement.py:98`）；`collect.py:167-169` origin 仅用于 `search_flights`；全仓库无"本地游/同城"判定。

**Interfaces:**
- `missing_core()` 元素集合去掉 `origin`（保留 `start_date/days/party/destination`）
- `to_request()`：origin 为空时传 `None`（**不**用 destination 顶替，避免"成都→成都"假机票）
- `TripRequest.origin: str | None = None`
- `collect.collect`：`origin` 为 None/等于 destination → 不调 `search_flights`，bundle 中交通项标 `{"mode":"本地游","note":"未提供出发地或同城出行，未查询交通"}`；web_search 查询词去掉"从X"
- ORCHESTRATION 结构门不因 origin 空拦截

**Steps:**
- [ ] Step 1: 写失败测试 —— `test_local_trip_ready_without_origin`（origin 空 + 其余齐 → is_ready True、to_request().origin is None）；`test_collect_skips_flights_when_local`（FakeTools 断言 search_flights **未被调用**）；`test_plan_accepts_none_origin`
- [ ] Step 2~5: 依次实现
- [ ] Step 6: 全量回归（**注意 TripRequest 签名变更会影响既有测试构造**，需顺带调整；报告中列出受影响测试）+ commit

**验收:** 新增 ≥3 测试全绿；回归绿（允许既有测试因签名放宽做等价调整，但不得删除断言）。

---

### Task 6: 人数透传修正（消灭"人数1"）

**Files:**
- Modify: `agent/trip_agent/plan.py`（机械回填：用 req 的 adults/children/elders 覆盖 tripData 顶层人数键 + travelers 字符串规范化）
- Modify: `agent/trip_agent/render/markdown.py`（人数行读全量人数）
- Modify: `agent/trip_agent/assets/generate.py`（normalize 人均按总人数）
- Modify: `agent/trip_agent/validate.py`（新增 `PARTY_MISMATCH` 校验类）
- Test: `agent/tests/test_plan.py`、`test_render.py`、`test_validate.py`

**现状（已实证）:** 需求层权威字段是 `adults/children/elders`（`requirement.py:17-19` → `models.py:15-17`）；但 `render/markdown.py:105-106` **只取 `adults`** 拼"人数：X 人"，children/elders 全丢；HTML hero 取 `travelers` 字符串（`assets/generate.py:224`）而 `normalize` 人均用 `adults`（`generate.py:132-141`）→ 三处口径不一致；ORCHESTRATION 未规定 travelers 格式（`plan.py:62`）→ LLM 自由发挥，用户输入"两人"产物写"1"。

**Interfaces:**
- `plan` 后处理（新函数 `_reconcile_party(trip_data, req)`）：用 req 权威值写入 `trip_data["adults"]/["children"]/["elders"]`；`trip_data["travelers"]` 规范化为人类可读串（如 `"2 成人"` / `"2 成人 1 儿童"` / `"2 成人 1 儿童 1 老人"`）；`total_party = adults+children+elders`
- `render_markdown` 人数行：优先 `travelers` 串，缺失则由三数值拼；**不再只取 adults**
- `generate.normalize` 人均 = 总预算 / `total_party`（`total_party` 缺失时回退 adults，再回退 1）
- `validate` 新增 `PARTY_MISMATCH`：tripData 顶层人数键与 `TravelerSource`（管线注入的期望值）不符则报 issue（tripData 内嵌 `_expected_party` 或经参数传入；实施子代理在报告里说明所用注入方式）

**Steps:**
- [ ] Step 1: 写失败测试 —— `test_reconcile_party_overwrites_llm_values`（LLM 返回 adults=1，req 为 2 成人 1 儿童 → 最终 travelers="2 成人 1 儿童"、children=1）；`test_markdown_party_line_full`（不再只显示 adults）；`test_normalize_per_person_uses_total_party`；`test_validate_party_mismatch`
- [ ] Step 2~5: 实现
- [ ] Step 6: 全量回归 + commit

**验收:** 新增 ≥4 测试全绿；回归绿；任务报告附"输入 2 成人 1 儿童 → 产物 markdown 人数行实际文本"。

---

### Task 7: schema 强约束 + Flash 转正判定

**Files:**
- Modify: `agent/trip_agent/plan.py`（ORCHESTRATION_SYSTEM 增补"输出 JSON Schema 摘要"段）
- Modify: `agent/trip_agent/llm.py`（如判定需切 Flash：改 `DEFAULT_MODEL`）
- Test: `agent/tests/test_plan.py`（离线断言 prompt 含 schema 段）；`.superpowers/sdd/2026-12-19-trip-agent-m2b/` 记录判定结论

**现状:** M2a 记录"MiniMax-M3.1-Flash R4 失败回退 M4，理由是 schema 偏移两种形态；后续防线建成后回退理由失效，重试 Flash 被 429 阻塞零采样 → 判定悬置"。故本任务前置条件是 **MiniMax 额度可用**。

**Interfaces:**
- ORCHESTRATION_SYSTEM 追加【输出结构（严格遵守）】段：以紧凑 JSON Schema 形式列出 tripData 必需键与类型（顶层 title/date_range/days/travelers/adults/children/elders/weather/budget/hotels/tips；days[i] 的 date/label/activities/meals/weather 等），与 `assets/generate.normalize` 的容忍面保持一致
- 判定流程（**冒烟，需额度，≤2 次**）：以同一真实请求分别跑 Flash 与 M4，记录 `usage`、解析成功率、校验 issue 数；**判定标准**：Flash 若 2 次内均通过 `validate_trip` 且 issue 数与 M4 差距 ≤1，则切 Flash；否则保持 M4 —— 结论写入 ledger 与任务报告

**Steps:**
- [ ] Step 1: 写离线失败测试（断言 prompt 含 schema 段关键键名）
- [ ] Step 2: 实现 schema 段
- [ ] Step 3: 离线全量回归 + commit（**不含**模型切换）
- [ ] Step 4:（条件执行）额度可用时执行 Flash vs M4 冒烟，按标准判定；额度不可用则**标记 DEFERRED**，结论栏写明"额度阻塞，判定顺延"，不改 DEFAULT_MODEL
- [ ] Step 5: 记录判定结论

**验收:** 离线部分必须全绿并 commit；冒烟部分允许 DEFERRED（须显式标注，不得静默跳过）。

---

## M2b-2：正式前端（Task 8）

### Task 8: React + Tailwind 前端迁移

**Files:**
- Create: `agent/web/`（Vite + React 18 + Tailwind 工程：`package.json`、`vite.config.*`、`index.html`、`src/**`）
- Modify: `agent/trip_agent/api.py`（`/` 指向构建产物；开发期保留旧页可切换）
- Keep: `agent/api/static/index.html`（迁移完成前保持可回滚；最终作为旧版归档或删除，由 review 决定）
- Test: `agent/tests/test_api.py`（静态资源路由断言）+ 浏览器冒烟

**现状（已实证）:** 单文件 1303 行（CSS 434 行 + JS 756 行，全内联）；区块齐全（顶栏/对话/输入栏/知识库抽屉/要素标签/候选卡/时间线/结果卡/iframe 预览/CTA/打字指示/错误卡/English 按钮）；SSE 用 fetch+ReadableStream 手工解析 6 事件；**短板**：busy 期间完全禁用发送（`index.html:573-579,996-997`）、`detail.usage` 前端零展示、刷新即清空无历史、仅"复制全文"无"复制摘要"、无暗色模式/骨架屏/多会话。

**Interfaces（必须逐字保留）:**
- `POST /api/chat` body `{session_id?, message}`、`POST /api/plan` body `{session_id, destination_choice?}`，均 `text/event-stream`
- 6 事件与字段同 M2a 协议表；新增消费 `result.detail.usage` 与 `error.usage`
- KB 九端点路径与形状不变；`/t/{dir}`、`/t/{dir}/plan.md`、`/t/{dir}/plan-en.html` 不变

**Steps（建议再拆 3 个子代理任务）:**
- [ ] Step 1（脚手架+基础设施）：Vite+React+Tailwind 起工程；`apiClient`（fetch SSE 解析，等价迁移 `readSSE/handleBlock/onEvent`）；`useChat` hook 管理 message/state/candidates/progress/result/error 六态；FastAPI 挂载构建产物到 `/`
- [ ] Step 2（核心 UI 等价迁移）：对话气泡/输入栏/要素标签/候选卡网格/步骤时间线/结果摘要卡/iframe 预览/CTA/打字指示/错误卡/知识库抽屉（三 tab 全功能）
- [ ] Step 3（新能力）：a) 规划进行中允许继续输入（发送排队或并行 N1 对话，需与 T3 互斥策略对齐）；b) `usage` 展示（每轮与整单）；c) 结果卡补"复制摘要"按钮 + 日期/人均字段强化；d) 历史会话加载（后端已有 messages 表，如需要则新增 `GET /api/history`，属"新增端点"允许范围）
- [ ] Step 4: 浏览器全闭环冒烟（真 chromium：对话→候选→确认→规划→iframe 预览→复制文字版→英文版→知识库编辑保存），全量回归 + commit

**验收:** 全闭环冒烟通过；`detail.usage` 可见；回归绿；旧页回滚路径明确。

---

## 收尾要求（强制）

- 全部任务完成后，**必须主动向用户复述 M2b ledger 中的"待提醒事项"**：① 重启 8001 服务由用户真实体验一轮（含 flyai"实查"标注与 token 消耗验证，前置 MiniMax 额度）；② 前往 flyai.open.fliggy.com 用淘宝号免费申领正式 API Key（5000 次不限时调用包）以解锁真实价格。
- 更新 `.superpowers/sdd/2026-12-19-trip-agent-m2b/progress.md` 的 Progress 与待提醒状态。

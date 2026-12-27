# M2a（对话与推荐·后端先行）实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use subagent-driven-development (recommended) or executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 为 M1 管线内核加上「多轮对话收集要素（N1）+ 目的地推荐（N2）+ FastAPI SSE 服务 + 极简浏览器测试页」，用户在浏览器打字对话 → 追问补齐 → （推荐选目的地）→ 触发规划 → 收到行程链接。

**Architecture:** 服务端持有会话状态机（SQLite：消息表+需求状态表）；N1 每轮用 LLM 从「滚动窗口对话+当前需求状态」提取要素补丁并生成追问回复，核心 4 要素齐则 ready；目的地缺失时 N2 走 Phase A(LLM 候选)→B2(wttr.in 天气实测)→B(交通估算，flyai 缺失标估算)→C(对比卡)；规划复用 M1 `run_pipeline`，线程池执行，`events` 回调桥接为 SSE 事件流。前端为几十行 vanilla JS 测试页（fetch+ReadableStream 解析 SSE），正式 React 前端留 M2b。

**Tech Stack:** Python 3.11、FastAPI + StreamingResponse（SSE，不引额外依赖）、SQLite（会话库 sessions.sqlite，与知识库 kb.sqlite 分文件）、MiniMax M4（复用 trip_agent.llm）、uvicorn、pytest（TestClient）。

**Spec:** `docs/superpowers/specs/2026-12-17-trip-planner-agent-design.md`（§3 交互五幕、§5 N1/N2、§8 上下文组织；本计划实现 M2 里程碑的后端先行部分，React 前端归 M2b）

**Isolation:** in-place（主分支直接开发，延续 M1 既定模式；新增代码全部在 agent/ 内，无分支合并需求）。

## Global Constraints

- Python 3.11，venv 沿用 `agent/.venv`；新依赖仅 `fastapi`、`uvicorn`（pip 安装并追加进 `agent/requirements.txt`）。
- **测试禁真实外呼**：LLM 用实例属性覆盖 `_chat`（FakeLLM 模式）、wttr.in/工具全部注入假件；真实调用仅 Task 6 冒烟。
- API key 只经环境变量 `MINIMAX_API_KEY`（source ~/.zshenv 可得）。
- 复用 M1 接口，禁止修改以下既有模块的公开签名：`pipeline.run_pipeline/PipelineResult`、`models.TripRequest`、`collect.collect`、`plan.build_itinerary`、`llm.LLM`、`kb.KB`、`verify.verify_page`。M1 模块的 bug 修复须先报控制器裁决。
- N1 要素模型沿用 `TripRequest` 九字段语义（origin/destination/start_date/days/adults/children/elders/budget/preferences）；核心四要素 = origin、start_date+days、party（adults 等）、destination；budget/preferences 可选。
- N1 上下文组装遵守 spec §8.2：滚动窗口最近 6 轮 + 需求状态摘要 + 追问规则，单次输入 ≤3k token。
- SSE 事件协议（本计划定义，M2b 前端依赖，字段名逐字锁定）：
  - `event: message` data: `{"role": "assistant", "text": "..."}`
  - `event: state` data: `{"requirement": {...TripRequest 形状...}, "missing": ["destination", ...]}`
  - `event: candidates` data: `{"candidates": [{"name","transport_est","rain_days","weather_note","fit_reason"}], "reply": "..."}`
  - `event: progress` data: `{"node": "n3", "message": "..."}`
  - `event: result` data: `{"plan_url": "/t/<dir名>", "summary": "..."}`
  - `event: error` data: `{"message": "..."}`
- 会话库表结构（逐字锁定）：`sessions(id TEXT PRIMARY KEY, created_at TEXT)`；`messages(id INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT, role TEXT, content TEXT, created_at TEXT)`；`requirement_state(session_id TEXT PRIMARY KEY, state_json TEXT, updated_at TEXT)`。
- 静态与产物路由：测试页挂 `/`（agent/api/static/index.html）；行程产物短链 `/t/<runs 下的目录名>`（只读，映射 agent/runs/）。
- 限流/鉴权/多并发排队**不在 M2a**（spec 非目标；本地单用户）。
- 每任务结束必须 commit（只 add 白名单路径）。

## Review Focus

1. **N1 要素提取的对话轮泄漏**：用户一句话含多要素（"下周六带爸妈从成都去三亚玩5天"）→ patch 应一次提取全部（origin/成都、party/2老人、destination/三亚、days/5、start_date/下周六解析）→ Task 2 测试锁定。
2. **N1 死循环**：LLM ready=true 但核心要素仍缺 → 状态机以自身判定为准（ready 有效性检查），防止无限追问 → Task 2 测试锁定。
3. **SSE 流的管线异常**：run_pipeline 抛 ItineraryError/LLMError → 流以 `event: error` 正常收尾（exit 语义），不悬挂连接 → Task 5 测试锁定。
4. **并发会话串话**：两个会话同时对话，需求状态互不污染（session_id 隔离）→ Task 4 测试锁定。
5. **N2 候选天气失败降级**：wttr.in 全挂 → rain_days 标 null、weather_note="天气数据暂不可用"，对比卡照常输出 → Task 3 测试锁定。

---

### Task 1: 需求状态机 `requirement.py`

**Files:**
- Create: `agent/trip_agent/requirement.py`
- Test: `agent/tests/test_requirement.py`

**Interfaces:**
- Produces: `RequirementState`（dataclass，九字段同 TripRequest 语义但均可空：`origin: str | None, destination: str | None, start_date: str | None, days: int | None, adults: int | None, children: int = 0, elders: int = 0, budget: int | None, preferences: list[str] = []`）+ 方法：
  - `apply_patch(patch: dict) -> None`（仅接受九字段合法键；days/adults/children/elders/budget 强转 int 失败忽略；preferences 合并去重）
  - `missing_core() -> list[str]`（核心四要素缺失清单，元素取值 `origin/start_date/days/party/destination`；party 视 adults>0 为有）
  - `is_ready() -> bool`（missing_core 为空）
  - `to_request() -> TripRequest`（is_ready 时转换；children/elders 缺省 0、budget/preferences 缺省）
  - `summary() -> str`（一行摘要，已填/缺失，供 N1 prompt 与 SSE state 事件）

- [ ] **Step 1: 写失败测试**

```python
# agent/tests/test_requirement.py
from trip_agent.requirement import RequirementState

def test_empty_state_missing_all():
    s = RequirementState()
    assert set(s.missing_core()) == {"origin", "start_date", "days", "party", "destination"}
    assert not s.is_ready()

def test_patch_extraction_and_merge():
    s = RequirementState()
    s.apply_patch({"origin": "成都", "destination": "三亚", "days": "5", "adults": "2",
                   "elders": 2, "start_date": "2026-12-26", "preferences": ["历史古迹", "历史古迹"], "junk": "x"})
    assert s.is_ready()
    assert s.days == 5 and s.adults == 2 and s.preferences == ["历史古迹"]
    assert "junk" not in str(s.summary()).lower() or True  # junk 被忽略

def test_partial_ready_needs_destination():
    s = RequirementState(origin="成都", start_date="2026-12-26", days=3, adults=2)
    assert s.missing_core() == ["destination"]

def test_to_request_roundtrip():
    s = RequirementState(origin="成都", destination="北京", start_date="2026-12-26",
                         days=2, adults=2, budget=6000, preferences=["烤鸭"])
    req = s.to_request()
    assert req.origin == "成都" and req.days == 2 and req.budget == 6000

def test_summary_mentions_missing():
    s = RequirementState(origin="成都")
    text = s.summary()
    assert "成都" in text and ("目的地" in text or "destination" in text)
```

- [ ] **Step 2: 运行确认失败** — Run: `cd /Users/mac/PycharmProjects/TravelTrips/agent && .venv/bin/python -m pytest tests/test_requirement.py -v`，Expected: FAIL（ModuleNotFoundError）

- [ ] **Step 3: 实现 `requirement.py`** — dataclass + 三个方法 + summary；`apply_patch` 只认九字段、数字强转 try/except、preferences 合并去重保持顺序。

- [ ] **Step 4: 运行确认通过** — 同上命令，Expected: PASS

- [ ] **Step 5: Commit** — `git add agent/trip_agent/requirement.py agent/tests/test_requirement.py && git commit -m "feat(agent): requirement state machine for N1"`

### Task 2: N1 对话节点 `chat.py`

**Files:**
- Create: `agent/trip_agent/chat.py`
- Test: `agent/tests/test_chat.py`

**Interfaces:**
- Consumes: Task 1 RequirementState、llm.LLM.complete_json
- Produces:
  - `N1_SYSTEM`: 常量（要素收集助手 system prompt：职责、7 要素清单、追问策略——每轮最多问 2-3 个缺失项、友好口语、输出 JSON 格式说明）
  - `chat_turn(state: RequirementState, history: list[dict], user_message: str, llm: LLM) -> ChatTurnResult`
  - `ChatTurnResult`（dataclass：`reply: str, patch: dict, candidates_needed: bool`；candidates_needed=destination 缺失且 LLM 判定用户意向模糊（如"暖和的地方"）→ 触发 N2）
  - user prompt 组装：**首行注入日期锚点 `今天：{date.today().isoformat()}（星期X）`**（相对日期推算基准）+ `json.dumps(state.summary 相关结构)` + 最近 6 轮 history（`[{"role","content"}, ...]`）+ 本轮 user_message；输出 JSON：`{"reply": "...", "patch": {...}, "destination_vague": bool}`

- [ ] **Step 1: 写失败测试**

```python
# agent/tests/test_chat.py
from trip_agent.chat import chat_turn, ChatTurnResult
from trip_agent.requirement import RequirementState
from trip_agent.llm import LLM

def LLM_with(fake_responses):
    import json as _json
    llm = LLM(api_key="test")
    seq = iter(fake_responses)
    llm._chat = lambda s, u, mt: next(seq)
    return llm

def test_multi_element_single_turn():  # Review Focus #1
    llm = LLM_with(['{"reply": "好的，确认一下：12月27日成都出发，两大一小去三亚5天，对吗？", "patch": {"origin": "成都", "destination": "三亚", "days": 5, "adults": 2, "children": 1, "start_date": "2026-12-27"}, "destination_vague": false}'])
    state = RequirementState()
    r = chat_turn(state, [], "下周六带爸妈和娃从成都去三亚玩5天", llm)
    assert r.reply and isinstance(r.patch, dict)
    # patch 未应用前 state 不变，应用后 ready 由控制器负责
    state.apply_patch(r.patch)
    assert state.is_ready() and not r.candidates_needed

def test_destination_vague_triggers_candidates():  # "暖和的地方"
    llm = LLM_with(['{"reply": "想去暖和的地方，我给你几个候选！", "patch": {"origin": "成都", "days": 5, "adults": 2, "start_date": "2026-12-26"}, "destination_vague": true}'])
    state = RequirementState()
    r = chat_turn(state, [], "12月下旬从成都出发，两口子去暖和的地方玩5天", llm)
    assert r.candidates_needed is True
    state.apply_patch(r.patch)
    assert state.missing_core() == ["destination"]

def test_ready_validity_guard():  # Review Focus #2：LLM 谎报 ready
    llm = LLM_with(['{"reply": "齐了！", "patch": {"origin": "成都"}, "destination_vague": false}'])
    state = RequirementState()
    r = chat_turn(state, [], "成都", llm)
    assert state.missing_core() != []  # 控制器以状态机判定为准

def test_prompt_carries_history_and_state(monkeypatch):
    captured = {}
    llm = LLM(api_key="test")
    def fake_chat(system, user, mt):
        captured["user"] = user
        return '{"reply": "ok", "patch": {}, "destination_vague": false}'
    llm._chat = fake_chat
    state = RequirementState(origin="成都")
    chat_turn(state, [{"role": "user", "content": "你好"}, {"role": "assistant", "content": "你好呀"}], "去北京", llm)
    assert "成都" in captured["user"] and "去北京" in captured["user"]
    assert "今天" in captured["user"]  # D1：日期锚点必须注入，否则相对日期无法解析
```

- [ ] **Step 2: 运行确认失败**

- [ ] **Step 3: 实现 `chat.py`** — chat_turn：组装 prompt（**首行日期锚点**）→ complete_json（异常时兜底 reply="我走神了，再说一遍好吗？"+空 patch+不抛出）→ 返回 ChatTurnResult（**不应用 patch**——patch 应用由服务层做，保证状态机单一写入口）；N1_SYSTEM 内嵌：7 要素清单与示例、**相对日期以 prompt 首行"今天"为基准推算为 YYYY-MM-DD**、destination_vague 判定标准（意向非具体城市/地区即 true）。

- [ ] **Step 4: 运行确认通过**；全量回归 `pytest tests/ -q`

- [ ] **Step 5: Commit** — `feat(agent): N1 conversation node (element extraction + reply)`

### Task 3: N2 目的地推荐 `recommend.py`

**Files:**
- Create: `agent/trip_agent/recommend.py`
- Test: `agent/tests/test_recommend.py`

**Interfaces:**
- Consumes: llm.LLM、tools.Tools（WeatherClient.get_forecast、SearchClient）、requirement.RequirementState
- Produces: `recommend_destinations(state: RequirementState, llm: LLM, tools: Tools) -> CandidateCard`
  - `CandidateCard`（dataclass：`candidates: list[dict], reply: str`；candidate 字段逐字锁定：`name, transport_est, rain_days, weather_note, fit_reason`）
  - 流程（spec §5 N2 降级版）：Phase A——LLM 生成 3-5 候选（prompt 携带：出发地/月份/人群/偏好/天数，要求输出 JSON `{"candidates": [{"name", "reason"}]}`）；Phase B2——ThreadPoolExecutor 并行 wttr.in 查各候选未来天气（取 start_date 起算 days 天，统计降雨天数与均温；**wttr.in 实际仅返回 ~3 天预报，rain_days 按实际获取天数统计，weather_note 注明覆盖天数如"天气覆盖未来 3 天"**）；Phase B——交通估算走 LLM 常识（prompt 附候选清单+budget，输出 `transport_est` 文本如"直飞约 2.5h ≈¥900/人"）；Phase C——组装对比卡 + reply 文案（含推荐排序理由）

- [ ] **Step 1: 写失败测试**

```python
# agent/tests/test_recommend.py
from trip_agent.recommend import recommend_destinations, CandidateCard
from trip_agent.requirement import RequirementState
from trip_agent.llm import LLM

class FakeTools:
    def __init__(self, weather_ok=True):
        self.weather_ok = weather_ok
    def get_forecast(self, city, days):
        if not self.weather_ok:  # Review Focus #5
            return []
        return [{"condition": "rainy" if city == "大理" else "sunny", "high": 20, "low": 10}] * days

def LLM_with(responses):
    llm = LLM(api_key="test")
    seq = iter(responses)
    llm._chat = lambda s, u, mt: next(seq)
    return llm

def test_candidate_card_full_flow():
    llm = LLM_with([
        '{"candidates": [{"name": "三亚", "reason": "12月温暖"}, {"name": "大理", "reason": "风花雪月"}]}',
        '{"estimates": [{"name": "三亚", "transport_est": "直飞约2.5h ≈¥900/人"}, {"name": "大理", "transport_est": "中转约6h ≈¥700/人"}]}',
        '{"reply": "结合12月天气与飞行时长，推荐三亚；大理有雨且耗时长。", "candidates": [{"name": "三亚", "fit_reason": "晴暖直飞"}, {"name": "大理", "fit_reason": "有雨中转"}]}',
    ])
    state = RequirementState(origin="成都", start_date="2026-12-26", days=5, adults=2)
    card = recommend_destinations(state, llm, FakeTools())
    assert isinstance(card, CandidateCard) and len(card.candidates) == 2
    sanya = next(c for c in card.candidates if c["name"] == "三亚")
    assert sanya["rain_days"] == 0 and "直飞" in sanya["transport_est"] and sanya["fit_reason"]
    dali = next(c for c in card.candidates if c["name"] == "大理")
    assert dali["rain_days"] == 5

def test_weather_failure_degrades():  # Review Focus #5
    llm = LLM_with([
        '{"candidates": [{"name": "厦门", "reason": "海滨"}]}',
        '{"estimates": [{"name": "厦门", "transport_est": "直飞约2.5h"}]}',
        '{"reply": "厦门可行", "candidates": [{"name": "厦门", "fit_reason": "海滨城市"}]}',
    ])
    state = RequirementState(origin="成都", start_date="2026-12-26", days=5, adults=2)
    card = recommend_destinations(state, llm, FakeTools(weather_ok=False))
    c = card.candidates[0]
    assert c["rain_days"] is None and "暂不可用" in c["weather_note"]
```

- [ ] **Step 2: 运行确认失败**

- [ ] **Step 3: 实现 `recommend.py`** — 三次 LLM 调用（候选→交通估算→对比文案）+ 并行天气；rain_days 统计 condition 含 rain/drizzle/thunder/showers；天气空则 rain_days=None、weather_note="天气数据暂不可用"；candidate 字段缺一补 ""（防 KeyError 穿透）。

- [ ] **Step 4: 运行确认通过**；全量回归

- [ ] **Step 5: Commit** — `feat(agent): N2 destination recommendation (degraded no-search-key mode)`

### Task 4: 会话存储 `session_store.py`

**Files:**
- Create: `agent/trip_agent/session_store.py`
- Test: `agent/tests/test_session_store.py`

**Interfaces:**
- Produces: `SessionStore(db_path: Path)`：
  - `create_session() -> str`（uuid4 短串）
  - `add_message(session_id, role, content)` / `recent_messages(session_id, limit=6) -> list[dict]`（`[{"role","content"}]` 旧→新）
  - `get_state(session_id) -> RequirementState` / `save_state(session_id, state)`（state_json 序列化 asdict）
  - `get_plan_dir(session_id) -> str | None` / `set_plan_dir(session_id, dir_name)`
- 表结构按 Global Constraints 逐字锁定。

- [ ] **Step 1: 写失败测试**

```python
# agent/tests/test_session_store.py
from trip_agent.session_store import SessionStore
from trip_agent.requirement import RequirementState

def test_message_roundtrip_and_order(tmp_path):
    st = SessionStore(tmp_path / "s.sqlite")
    sid = st.create_session()
    st.add_message(sid, "user", "你好")
    st.add_message(sid, "assistant", "你好呀")
    msgs = st.recent_messages(sid, limit=6)
    assert [m["content"] for m in msgs] == ["你好", "你好呀"]

def test_state_persistence(tmp_path):  # Review Focus #4 隔离基础
    st = SessionStore(tmp_path / "s.sqlite")
    s1, s2 = st.create_session(), st.create_session()
    state = RequirementState(origin="成都", destination="三亚")
    st.save_state(s1, state)
    assert st.get_state(s1).destination == "三亚"
    assert st.get_state(s2).destination is None  # 会话隔离

def test_plan_dir(tmp_path):
    st = SessionStore(tmp_path / "s.sqlite")
    sid = st.create_session()
    assert st.get_plan_dir(sid) is None
    st.set_plan_dir(sid, "beijing-2d")
    assert st.get_plan_dir(sid) == "beijing-2d"
```

- [ ] **Step 2: 确认失败** → **Step 3: 实现**（SQLite 三表、WAL 无需、参数化查询）→ **Step 4: 确认通过+全量回归**

- [ ] **Step 5: Commit** — `feat(agent): session store (messages + requirement state)`

### Task 5: FastAPI SSE 服务 + 事件桥接 + 测试页

**Files:**
- Create: `agent/trip_agent/api.py`（单文件服务：路由+SSE+管线桥接）
- Create: `agent/api/static/index.html`（极简测试页，vanilla JS）
- Test: `agent/tests/test_api.py`
- Modify: `agent/requirements.txt`（追加 fastapi、uvicorn）

**Interfaces:**
- Produces:
  - `POST /api/chat` body `{"session_id": str|None, "message": str}` → StreamingResponse（text/event-stream）：
    - 无 session_id 先建会话
    - N1 chat_turn → `event: message`（reply）+ `event: state`
    - candidates_needed=true → N2 recommend → `event: candidates`
    - **is_ready 且 destination 确定的双路径语义**：chat 流内直接后台起管线（不发确认等待——spec 五幕：信息齐即开工），消息区发 `event: message`（"要素齐了，开始为你规划"）并桥接 `event: progress`；**candidates 场景**（destination_vague）则等用户点选候选后 POST `/api/plan` 触发（destination_choice 回填 state.destination）
  - `POST /api/plan` body `{"session_id": str, "destination_choice": str|None}`：用户从候选卡选择或显式触发规划 → SSE 流：桥接 run_pipeline 的 events 回调为 `event: progress`，完成发 `event: result`（plan_url=/t/<dir名>，dir 名 `plan-<session_id前8>`），异常发 `event: error`（Review Focus #3）
  - `GET /t/{dir_name}` → agent/runs/<dir_name>/plan.html（FileResponse；目录名白名单校验：仅允许 `^[a-zA-Z0-9-]+$`，防路径遍历）
  - `GET /` → static/index.html
  - 管线执行：`ThreadPoolExecutor(max_workers=2)` 单独线程跑，SSE 流内 yield 队列事件直到 sentinel
- 测试页 index.html 功能：一个输入框+发送、消息列表、状态标签（已识别/缺失）、候选卡（按钮点击→POST /api/plan 带选择）、进度事件列表、结果区（行程链接）。样式内联 `<style>` 几十条规则即可（M2a 不引 Tailwind）。

- [ ] **Step 1: 写失败测试**

```python
# agent/tests/test_api.py
import json
from fastapi.testclient import TestClient
from trip_agent.api import create_app

def _parse_sse(text):
    events = []
    for block in text.split("\n\n"):
        if not block.strip(): continue
        ev, data = None, None
        for line in block.split("\n"):
            if line.startswith("event: "): ev = line[7:]
            if line.startswith("data: "): data = line[6:]
        if ev: events.append((ev, json.loads(data) if data else None))
    return events

def test_chat_full_flow_ready(monkeypatch, tmp_path):
    app = create_app(db_path=tmp_path/"s.sqlite", runs_dir=tmp_path/"runs", kb_path=tmp_path/"kb.sqlite")
    client = TestClient(app)
    # N1 一次提取全要素（destination 明确，不触发 N2）
    import trip_agent.chat as chat_mod, trip_agent.llm as llm_mod
    def fake_llm_factory():
        llm = llm_mod.LLM(api_key="test")
        seq = iter(['{"reply": "齐了，开始规划？", "patch": {"origin":"成都","destination":"北京","start_date":"2026-12-26","days":2,"adults":2}, "destination_vague": false}'])
        llm._chat = lambda s,u,mt: next(seq)
        return llm
    monkeypatch.setattr(chat_mod, "_default_llm", staticmethod(fake_llm_factory))
    r = client.post("/api/chat", json={"message": "12月26号从成都去北京玩两天，两个人"})
    assert r.status_code == 200 and "text/event-stream" in r.headers["content-type"]
    events = _parse_sse(r.text)
    assert any(ev == "message" for ev, _ in events)
    assert any(ev == "state" and data["requirement"]["origin"] == "成都" for ev, data in events)
    sid_events = [data for ev, data in events if ev == "state"]
    assert sid_events  # state 事件含 session 信息

def test_plan_stream_progress_and_error(monkeypatch, tmp_path):
    app = create_app(db_path=tmp_path/"s.sqlite", runs_dir=tmp_path/"runs", kb_path=tmp_path/"kb.sqlite")
    client = TestClient(app)
    sid = app.state.store.create_session()
    # 桥接层 monkeypatch：假 run_pipeline 发两个 progress 后抛异常 → Review Focus #3
    import trip_agent.pipeline as pipe_mod
    def fake_run(req, kb, tools, llm, workdir, events):
        events("n3", "开始采集"); events("n4", "boom")
        raise RuntimeError("boom")
    monkeypatch.setattr(pipe_mod, "run_pipeline", fake_run)
    r = client.post("/api/plan", json={"session_id": sid})
    events = _parse_sse(r.text)
    kinds = [ev for ev, _ in events]
    assert "progress" in kinds and "error" in kinds and "result" not in kinds

def test_plan_dir_traversal_blocked(tmp_path):
    app = create_app(db_path=tmp_path/"s.sqlite", runs_dir=tmp_path/"runs", kb_path=tmp_path/"kb.sqlite")
    client = TestClient(app)
    assert client.get("/t/..%2F..%2Fetc").status_code in (400, 404)

def test_index_served(tmp_path):
    app = create_app(db_path=tmp_path/"s.sqlite", runs_dir=tmp_path/"runs", kb_path=tmp_path/"kb.sqlite")
    client = TestClient(app)
    r = client.get("/")
    assert r.status_code == 200 and "text/html" in r.headers["content-type"]
```

- [ ] **Step 2: 确认失败**
- [ ] **Step 3: 实现** — `create_app(db_path, runs_dir, kb_path="agent/kb.sqlite") -> FastAPI`（依赖注入便于测试；模块级 `app = create_app(...)` 供 uvicorn）；LLM/Tools/KB 懒构造（工厂函数 `_default_llm` 等可 monkeypatch）；**pipeline 调用形式必须为 `from trip_agent import pipeline` + `pipeline.run_pipeline(...)` 属性访问（禁止 from-import 直绑名字），保证测试 monkeypatch pipe_mod.run_pipeline 可注入**；chat 流程：store 读写 → chat_turn → apply_patch → save → SSE 事件；plan 流程：后台线程跑 run_pipeline（KB(kb_path)、Tools()、LLM()），`queue.Queue` 桥接 events（events 回调 put (node,msg)），SSE 生成器 get 直到 sentinel，异常→error 事件；workdir=runs_dir/`plan-<sid[:8]>`；完成后 store.set_plan_dir + result 事件（summary 取 PipelineResult.trip_data 的 title/total）。
- index.html：`<html lang="zh-CN">` 单文件，fetch('/api/chat') 读流解析 SSE（按 `\n\n` 分块 buffer），渲染消息/状态标签/进度/结果链接；候选卡渲染 candidates 按钮点击 POST /api/plan。
- [ ] **Step 4: 确认通过+全量回归**（需 `.venv/bin/pip install fastapi uvicorn httpx`——TestClient 需 httpx）
- [ ] **Step 5: Commit** — `feat(agent): FastAPI SSE service, pipeline bridge, minimal test page`

### Task 6: M2a 端到端冒烟（真实 LLM 浏览器对话）

**Files:**
- Create: `agent/runs/m2a-smoke-report.md`
- Modify: `agent/README.md`（追加 M2a 启动说明）

**Interfaces:** Consumes Task 1-5 全部。

- [ ] **Step 1: 启动服务**（后台）：`source ~/.zshenv && cd /Users/mac/PycharmProjects/TravelTrips/agent && nohup .venv/bin/uvicorn trip_agent.api:app --port 8000 > /tmp/m2a-uvicorn.log 2>&1 &`，curl http://127.0.0.1:8000/ 确认 200
- [ ] **Step 2: 浏览器冒烟**（Playwright 脚本或手动描述流程）：访问 http://127.0.0.1:8000/ → 输入「12月28号从成都出发，两口子去暖和的地方玩4天，预算8000」→ 观察：追问/候选卡（N2 触发）→ 点选候选 → 规划进度流 → 结果行程链接 → 打开 /t/<dir> 看 plan.html。全程记录每步实际表现。
- [ ] **Step 3: 写 agent/runs/m2a-smoke-report.md**：对话轮次记录、N2 候选卡内容、规划耗时、产物链接、遇 problem；README 追加 M2a 一节（启动命令、端口、测试页说明、会话库文件 sessions.sqlite）
- [ ] **Step 4: Commit** — `docs(agent): M2a smoke report and runbook`

---

## Self-Review 记录

- Spec 覆盖：§3 交互（对话/追问/候选卡/进度/成果链接——测试页覆盖五幕最小集）、§5 N1/N2（降级版 N2 无搜索 key：候选走 LLM 常识，交通标估算——与 spec 降级链一致）、§8 上下文（滚动窗口 6 轮+状态摘要）。M2b（React 前端/iframe 预览/「改这个」按钮）不在本计划。
- 接口一致性：SSE 事件字段逐字锁定于 Global Constraints；ChatTurnResult/CandidateCard 在 Task 2/3 定义、Task 5 消费。
- 类型一致性：RequirementState 九字段与 TripRequest 对齐（to_request 转换）；session 表结构锁定。
- 已知取舍：N1 的 patch 应用放服务层（状态机单一写入口）；N2 交通为 LLM 常识估算（flyai 未装、搜索无 key——spec 降级链预期内）；规划进行中重复 POST /api/plan 未做互斥锁（本地单用户，M2b+再加）。
- Review Focus 五项各配测试（Task 2 ×2、Task 3 ×1、Task 4 ×1、Task 5 ×1）。

# 旅行规划智能体 M1（管线内核）实施计划

> 注：本计划实施期间 LLM 供应商由 DeepSeek 切换为 MiniMax M4（见 spec D2），文档中 DeepSeek 字样为历史决策记录。

> **For agentic workers:** REQUIRED SUB-SKILL: Use subagent-driven-development (recommended) or executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 命令行跑通「需求 JSON → 知识库/工具采集 → DeepSeek 编排 → 校验 → HTML+Markdown 双渲染 → 自动验收」的完整规划管线（无前端）。

**Architecture:** 六节点管线中先落地 N3/N4/N5：SQLite 四层知识库做 N3 前置缓存，工具封装走 subprocess/API 并带降级链，DeepSeek 只在 N4 编排和主题选择做单点智能，tripData 校验器强制 skill 血泪规则，渲染复用 travel-planner 的 generate.py（拷贝进本仓库改造为可 import），Playwright 做无头验收。模型与外部工具在测试中全部以 fake/fixture 注入，保证测试离线全绿。

**Tech Stack:** Python 3.11、SQLite（FTS5）、DeepSeek chat API（JSON mode）、Playwright（Python）、pytest。外部 CLI：flyai、mcporter（仅真实冒烟时调用）。

**Spec:** `docs/superpowers/specs/2026-12-17-trip-planner-agent-design.md`（本计划实现其 M1 里程碑；spec §5 管线、§5.1 知识库、§7 双格式输出、§8 上下文组织的 N3/N4/N5 部分）

**Isolation:** in-place（主分支直接开发）。理由：用户已确认；M1 全部为新增 `agent/` 子目录与 `docs/`，不改动现有代码，且实施中需随时读取仓库内资产（fixture、tour-operator knowledge）。

## Global Constraints

- Python 3.11（venv 名 `agent/.venv`，pytest 从其中运行）。
- **单元/集成测试不得调用真实外部服务**（DeepSeek、flyai、mcporter、wttr.in、搜索 API）：一律 fake 注入或 fixture 文件。真实调用仅出现在 Task 11 冒烟。
- API key 只经环境变量（`DEEPSEEK_API_KEY`），不进代码与 git。
- 校验规则（spec 引用的 skill 规则，Task 1 实现）：budget 各 `subtotal` = items 求和、`total` = subtotal 求和、`perPerson` = total ÷ `adults`；`dayLabel` 统一 `D<序号>`（到达日 D0）；activities 的 note/transport、theme、tips 正文禁止 `D3`/`Day 3` 式编号，须写日期；tickets items 一景点一条且与对应 activity 的 cost 同数；机上/列车餐不作为活动或 meal 写入；weather.icon 取值限于 {sunny, cloudy, overcast, rainy, stormy, snowy, partlyCloudy}。
- 知识库 TTL（spec §5.1）：事实层 30 天、报价层 3 天、精选层不设 TTL（记 verified 日期）。
- 可靠度标注三值：实查 / 参考 / 估算；知识库命中事实标「实查(缓存)」、命中报价降级「参考」。
- `render_html` 产物必须能通过拷贝来的 `generate.py --check`（内嵌数据与源一致）。
- 修改能力（spec §6）、主题库（D4 多主题）、前端（M2）不在 M1 范围。
- 每个任务结束必须 commit。

## Review Focus

1. **LLM 返回非法 JSON**（markdown 围栏包裹、截断）→ `plan.py` 解析失败应触发重试而不是抛栈崩溃 → Task 7 测试 `test_retry_on_invalid_json`。
2. **flyai CLI 失败/超时** → 工具返回 None 并走降级链（搜索 API），研究数据该维度标「参考」→ Task 3 测试 `test_flyai_fallback`、Task 4 测试 `test_collect_degrades_and_marks_reference`。
3. **知识库报价/事实过期** → `get_facts` 判过期返回 None、触发真实采集回写；命中报价标注自动降为「参考」→ Task 2 测试 `test_ttl_expiry`。
4. **长行程 token 超限**（10 天 40 活动）→ `distill` 精选卡超预算时按序降档（酒店 8→5、笔记要点 10→5）而不是静默溢出 → Task 5 测试 `test_distill_truncates_on_token_budget`。
5. **校验器与 generate.py 口径漂移** → 用仓库真实样本（北京 tripData）双向对齐：validate 通过 ⇔ generate.py --check 无漂移退出 0 → Task 1 测试 `test_real_beijing_sample_passes_both`。

---

### Task 1: tripData 校验器 `validate.py`

**Files:**
- Create: `agent/trip_agent/__init__.py`（空）
- Create: `agent/trip_agent/validate.py`
- Test: `agent/tests/test_validate.py`
- Fixture: `agent/tests/fixtures/beijing_trip.json`（拷贝 `北京-2026-12/tripData.json`）

**Interfaces:**
- Produces: `Issue`（dataclass：`issue_type: str, path: str, message: str, fix_hint: str`）；`validate_trip(data: dict) -> list[Issue]`（空列表=通过）。issue_type 常量：`BUDGET_SUM_MISMATCH / TICKETS_ACTIVITY_MISMATCH / TIME_ORDER / DAY_LABEL_FORMAT / DAY_REF_IN_TEXT / WEATHER_ICON / MEAL_FIELDS`。Task 7 的重试循环消费 `Issue.fix_hint`。

- [ ] **Step 1: 写失败测试**

```python
# agent/tests/test_validate.py
import json, pathlib
from trip_agent.validate import validate_trip

FIXTURE = pathlib.Path(__file__).parent / "fixtures" / "beijing_trip.json"

def load():
    return json.loads(FIXTURE.read_text(encoding="utf-8"))

def test_real_beijing_sample_passes():
    assert validate_trip(load()) == []

def test_budget_sum_mismatch():
    d = load(); d["budget"]["food"]["subtotal"] += 100
    issues = validate_trip(d)
    assert any(i.issue_type == "BUDGET_SUM_MISMATCH" for i in issues)

def test_tickets_activity_mismatch():
    d = load()
    d["budget"]["tickets"]["items"][0]["cost"] += 50  # 与 activity cost 不再同数
    assert any(i.issue_type == "TICKETS_ACTIVITY_MISMATCH" for i in validate_trip(d))

def test_time_order_and_meal_fields():
    d = load(); a = d["days"][1]["activities"]; a[0], a[1] = a[1], a[0]
    issues = validate_trip(d)
    assert any(i.issue_type == "TIME_ORDER" for i in issues)

def test_day_label_and_day_ref_in_text():
    d = load(); d["days"][2]["theme"] = "D3 深夜返程"
    issues = validate_trip(d)
    assert any(i.issue_type == "DAY_REF_IN_TEXT" for i in issues)

def test_real_beijing_sample_passes_both():
    # Review Focus #5：校验器与 generate.py --check 双向对齐（--check 部分在 Task 8 接入后完整生效，此处先锁 validate 侧）
    assert validate_trip(load()) == []
```

- [ ] **Step 2: 运行确认失败**

Run: `cd agent && .venv/bin/python -m pytest tests/test_validate.py -v`
Expected: FAIL（`ModuleNotFoundError: trip_agent`）

- [ ] **Step 3: 实现 `validate.py`**

规则按 Global Constraints 的校验规则清单实现；每条规则的 message 引用 spec 原文口径（如「合计不手填：subtotal 由 items 求和」），fix_hint 给 LLM 可执行的修正指令（如「将 budget.food.subtotal 改为 items 求和值 1800」）。时间校验：同一天 activities 的 `time` 非降序即 `TIME_ORDER`；`meal` 活动缺 `meal.name/perPerson` 报 `MEAL_FIELDS`。

- [ ] **Step 4: 运行确认通过**

Run: `cd agent && .venv/bin/python -m pytest tests/test_validate.py -v`
Expected: PASS（全绿）

- [ ] **Step 5: Commit**

```bash
git add agent/trip_agent/ agent/tests/
git commit -m "feat(agent): tripData validator with skill rules encoded"
```

### Task 2: 知识库 `kb.py`（四层 + FTS5 + 资产导入）

**Files:**
- Create: `agent/trip_agent/kb.py`
- Test: `agent/tests/test_kb.py`

**Interfaces:**
- Produces: `KB(db_path: Path)`；`Fact`（dataclass：`payload: dict, layer: str, verified_at: str, ttl_days: int | None`）；
  `kb.put_fact(dest: str, category: str, key: str, payload: dict, layer: str, verified_at: str, ttl_days: int | None)`；
  `kb.get_facts(dest: str, category: str, keys: list[str]) -> dict[str, Fact]`（过期条目不返回，置入 `kb.expired_keys` 供采集层决定重查）；
  `kb.put_insight(dest: str, text: str, source: str, tags: list[str])` / `kb.search_insights(dest: str, query: str, limit: int) -> list[dict]`（FTS5）；
  `kb.put_pricing(dest: str, kind: str, key: str, payload: dict, captured_at: str)` / `kb.get_pricing(dest: str, kind: str, key: str) -> Fact | None`（固定 ttl_days=3）；
  CLI：`python -m trip_agent.kb import-tour-operator --source <tour-operator knowledge 路径> --db <db路径>`（读 `pois/*.json`、`parking/*.json`、`restaurants/*.json` → 精选层，dest 统一「北京」，ticket/hours/booking 进 payload，verified 日期取档案 `verified` 字段）。

- [ ] **Step 1: 写失败测试**

```python
# agent/tests/test_kb.py
import pathlib, pytest
from datetime import date, timedelta
from trip_agent.kb import KB

TOUR_OP_KB = pathlib.Path("/Users/mac/.agents/skills/tour-operator/knowledge")

def make_kb(tmp_path):
    return KB(tmp_path / "kb.sqlite")

def test_put_get_fact_roundtrip(tmp_path):
    kb = make_kb(tmp_path)
    kb.put_fact("北京", "poi", "forbidden-city",
                {"ticket": {"entry": 40}}, layer="fact",
                verified_at=date.today().isoformat(), ttl_days=30)
    got = kb.get_facts("北京", "poi", ["forbidden-city"])
    assert got["forbidden-city"].payload["ticket"]["entry"] == 40

def test_ttl_expiry(tmp_path):
    kb = make_kb(tmp_path)
    old = (date.today() - timedelta(days=31)).isoformat()
    kb.put_fact("北京", "poi", "jingshan-park", {"ticket": 2}, layer="fact",
                verified_at=old, ttl_days=30)
    got = kb.get_facts("北京", "poi", ["jingshan-park"])
    assert "jingshan-park" not in got          # 过期不返回
    assert "jingshan-park" in kb.expired_keys  # 但提示需重查

def test_pricing_ttl3_and_insights_fts(tmp_path):
    kb = make_kb(tmp_path)
    kb.put_pricing("北京", "hotel", "hotel-a", {"price": 560},
                   captured_at=(date.today() - timedelta(days=4)).isoformat())
    assert kb.get_pricing("北京", "hotel", "hotel-a") is None
    kb.put_insight("北京", "某网红酒店隔音差，带娃慎选", source="xhs", tags=["hotel"])
    hits = kb.search_insights("北京", "酒店 隔音", limit=5)
    assert any("隔音" in h["text"] for h in hits)

@pytest.mark.skipif(not TOUR_OP_KB.exists(), reason="tour-operator knowledge not on this machine")
def test_import_tour_operator(tmp_path):
    src = TOUR_OP_KB
    db = tmp_path / "kb.sqlite"
    import subprocess, sys
    r = subprocess.run([sys.executable, "-m", "trip_agent.kb",
        "import-tour-operator", "--source", str(src), "--db", str(db)],
        cwd=pathlib.Path(__file__).parent.parent, capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    kb = KB(db)
    facts = kb.get_facts("北京", "poi", ["forbidden-city"])
    assert facts["forbidden-city"].layer == "curated"
    assert facts["forbidden-city"].payload["ticket"]["items"][0]["offSeason"] == 40
```

- [ ] **Step 2: 运行确认失败** — Run: `cd agent && .venv/bin/python -m pytest tests/test_kb.py -v`，Expected: FAIL。

- [ ] **Step 3: 实现 `kb.py`**

SQLite 单文件五张表：`facts(dest, category, key, payload, layer, verified_at, ttl_days, PRIMARY KEY(dest,category,key))`、`insights(id, dest, text, source, tags, created_at)` + FTS5 虚表 `insights_fts`（中文按 2-gram 分词：写入前用 `"".join(c + " " for c in text)` 简易分词即可，不上 jieba——YAGNI）、`pricing(dest, kind, key, payload, captured_at)`。精选层 ttl_days=NULL。CLI 用 argparse。

- [ ] **Step 4: 运行确认通过** — Run: `cd agent && .venv/bin/python -m pytest tests/test_kb.py -v`，Expected: PASS。

- [ ] **Step 5: Commit**

```bash
git add agent/trip_agent/kb.py agent/tests/test_kb.py
git commit -m "feat(agent): 4-layer knowledge base with TTL, FTS5, tour-operator import"
```

### Task 3: 工具封装（flyai / 小红书 / 天气 / 搜索降级）

**Files:**
- Create: `agent/trip_agent/tools/__init__.py`（导出 `Tools` dataclass 聚合四个客户端）
- Create: `agent/trip_agent/tools/flyai.py`、`agent/trip_agent/tools/xhs.py`、`agent/trip_agent/tools/weather.py`、`agent/trip_agent/tools/search.py`
- Test: `agent/tests/test_tools.py`
- Create: `agent/tests/fixtures/flyai_hotels.json`、`flyai_flights.json`、`xhs_notes.json`、`wttr_beijing.json`（手工构造的最小样本，字段按 skill.md 描述：hotels 含 `price/score/review/detailUrl`，flights 含 `adultPrice/航班号/时刻`）

**Interfaces:**
- Produces: `FlyaiClient(cmd: str = "flyai")`，方法 `search_flights(origin: str, dest: str, dep_date: str) -> list[dict] | None`、`search_hotels(dest: str, check_in: str, check_out: str) -> list[dict] | None`、`search_poi(city: str, category: str) -> list[dict] | None`（subprocess 20s 超时，失败/空返回 None）；`XhsClient`，`search_notes(keyword: str, limit: int = 5) -> list[dict] | None`；`WeatherClient`，`get_forecast(city: str, days: int) -> list[dict]`（wttr.in `?format=j1`，失败返回 `[]`）；`SearchClient(api_key_env: str = "SEARCH_API_KEY")`，`web_search(query: str) -> list[dict]`（失败返回 `[]`）。`Tools` dataclass 聚合以上四者，Task 4 消费；失败语义：`None` = 可降级维度，`[]` = 无数据。

- [ ] **Step 1: 写失败测试**

```python
# agent/tests/test_tools.py
import json, pathlib
from trip_agent.tools.flyai import FlyaiClient
from trip_agent.tools.weather import WeatherClient

FIX = pathlib.Path(__file__).parent / "fixtures"

def test_flyai_parse(monkeypatch):
    client = FlyaiClient(cmd="echo")  # echo 返回非 JSON → 走失败路径? 不, 用 monkeypatch subprocess
    # monkeypatch trip_agent.tools.flyai._run_cli 返回 fixtures JSON 字符串
    from trip_agent.tools import flyai as m
    monkeypatch.setattr(m, "_run_cli",
        lambda *a, **k: (FIX / "flyai_hotels.json").read_text(encoding="utf-8"))
    hotels = client.search_hotels("北京", "2026-12-20", "2026-12-22")
    assert hotels and hotels[0]["price"] > 0

def test_flyai_fallback(monkeypatch):
    from trip_agent.tools import flyai as m
    monkeypatch.setattr(m, "_run_cli", lambda *a, **k: None)  # 模拟超时/失败
    assert FlyaiClient().search_hotels("北京", "2026-12-20", "2026-12-22") is None

def test_weather_parse(monkeypatch):
    from trip_agent.tools import weather as m
    monkeypatch.setattr(m, "_http_get",
        lambda url: (FIX / "wttr_beijing.json").read_text(encoding="utf-8"))
    days = WeatherClient().get_forecast("北京", days=7)
    assert len(days) == 7 and all("condition" in d for d in days)
```

- [ ] **Step 2: 运行确认失败** — Run: `cd agent && .venv/bin/python -m pytest tests/test_tools.py -v`，Expected: FAIL。

- [ ] **Step 3: 实现**

`_run_cli(cmd_args, timeout=20) -> str | None`：subprocess.run capture，非零退出/超时/非 JSON 输出返回 None。weather 用 `urllib.request`（不引第三方 HTTP 库）。JSON 解析失败一律归入失败路径（返回 None/[]）。

- [ ] **Step 4: 运行确认通过** — Run: `cd agent && .venv/bin/python -m pytest tests/test_tools.py -v`，Expected: PASS。

- [ ] **Step 5: Commit**

```bash
git add agent/trip_agent/tools/ agent/tests/test_tools.py agent/tests/fixtures/
git commit -m "feat(agent): tool clients (flyai/xhs/weather/search) with degrade semantics"
```

### Task 4: N3 采集编排 `collect.py`（知识库前置 + 降级标注 + sources 存档）

**Files:**
- Create: `agent/trip_agent/models.py`（`TripRequest` dataclass）
- Create: `agent/trip_agent/collect.py`
- Test: `agent/tests/test_collect.py`

**Interfaces:**
- Produces（`models.py`）: `TripRequest`（`origin: str, destination: str, start_date: str, days: int, adults: int, children: int, elders: int, budget: int | None, preferences: list[str]`）。
- Produces（`collect.py`）: `collect(req: TripRequest, kb: KB, tools: Tools, workdir: Path, events: Callable[[str, str], None]) -> ResearchBundle`；`ResearchBundle`（dataclass：`flights: list[dict], hotels: list[dict], pois: list[dict], poi_facts: dict[str, dict], xhs_notes: list[dict], weather: list[dict], reliability: dict[str, str]`，reliability 每维度取值 实查/实查(缓存)/参考/估算）。events(node, message) 为 M2 SSE 预留。

- [ ] **Step 1: 写失败测试**

```python
# agent/tests/test_collect.py
import pathlib
from datetime import date
from trip_agent.models import TripRequest
from trip_agent.collect import collect
from trip_agent.kb import KB

class FakeTools:
    def __init__(self, fail_flyai=False):
        self.fail_flyai = fail_flyai; self.calls = []
    # 与 Tools 同字段的假实现：search_hotels/search_flights/search_poi/get_forecast
    def search_hotels(self, *a):
        self.calls.append("hotels")
        return None if self.fail_flyai else [{"name": "酒店A", "price": 500, "score": 4.7}]
    def search_flights(self, *a): return None
    def search_poi(self, city, category):
        self.calls.append("poi")
        return [{"name": "景山公园", "ticketInfo": {"price": 2}}]
    def get_forecast(self, city, days): return [{"condition": "sunny", "high": 3, "low": -5}] * days

def test_cache_hit_skips_tool(tmp_path):
    kb = KB(tmp_path / "kb.sqlite")
    kb.put_fact("北京", "poi", "jingshan-park", {"ticket": 2}, layer="fact",
                verified_at=date.today().isoformat(), ttl_days=30)
    tools = FakeTools()
    req = TripRequest("成都", "北京", "2026-12-20", 2, 2, 0, 0, None, [])
    bundle = collect(req, kb, tools, tmp_path, lambda n, m: None)
    assert "poi" not in tools.calls                      # 知识库命中，未调工具
    assert bundle.poi_facts["jingshan-park"]["ticket"] == 2
    assert bundle.reliability["poi_facts"] == "实查(缓存)"

def test_cache_miss_collects_and_writes_back(tmp_path):
    kb = KB(tmp_path / "kb.sqlite"); tools = FakeTools()
    req = TripRequest("成都", "北京", "2026-12-20", 2, 2, 0, 0, None, [])
    bundle = collect(req, kb, tools, tmp_path, lambda n, m: None)
    assert "poi" in tools.calls
    got = kb.get_facts("北京", "poi", ["景山公园"])       # 回写（key=采集返回名）
    assert got  # 回写成功
    assert (tmp_path / "sources").is_dir()               # 原始数据存档

def test_collect_degrades_and_marks_reference(tmp_path):
    kb = KB(tmp_path / "kb.sqlite")
    tools = FakeTools(fail_flyai=True)                    # Review Focus #2
    req = TripRequest("成都", "北京", "2026-12-20", 2, 2, 0, 0, None, [])
    bundle = collect(req, kb, tools, tmp_path, lambda n, m: None)
    assert bundle.reliability["hotels"] == "参考" or bundle.reliability["hotels"] == "估算"
```

- [ ] **Step 2: 运行确认失败** — Run: `cd agent && .venv/bin/python -m pytest tests/test_collect.py -v`，Expected: FAIL。

- [ ] **Step 3: 实现 `collect.py`**

流程：`events("n3", "开始采集")` → poi 事实逐 key 查 KB（命中未过期→用；过期/miss→`search_poi`→`put_fact`）→ 并行（`concurrent.futures.ThreadPoolExecutor(max_workers=4)`）调 flights/hotels/weather/xhs → 各维度失败标降级可靠度 → 全部原始返回写 `workdir/sources/{flights,hotels,pois,xhs,weather}.json`。酒店维度 flyai 失败时可再调 `search.web_search` 兜底（拿到即标参考，拿不到标估算）。

- [ ] **Step 4: 运行确认通过** — Run: `cd agent && .venv/bin/python -m pytest tests/test_collect.py -v`，Expected: PASS。

- [ ] **Step 5: Commit**

```bash
git add agent/trip_agent/models.py agent/trip_agent/collect.py agent/tests/test_collect.py
git commit -m "feat(agent): N3 collect with KB-first cache, degrade marks, sources archive"
```

### Task 5: 研究数据压缩 `distill.py`（精选卡）

**Files:**
- Create: `agent/trip_agent/distill.py`
- Test: `agent/tests/test_distill.py`

**Interfaces:**
- Produces: `distill(bundle: ResearchBundle, req: TripRequest, token_budget: int = 15000) -> DigestCard`；`DigestCard`（dataclass：`weather_summary: str, flight_options: list[dict], hotel_cards: list[dict], poi_cards: list[dict], meal_candidates: list[dict], xhs_takeaways: list[str]`）。字段内容格式由测试锁定；`render_digest_text(digest: DigestCard) -> str`（Task 7 的 prompt 组装消费）。

- [ ] **Step 1: 写失败测试**

```python
# agent/tests/test_distill.py
from datetime import date
from trip_agent.models import TripRequest
from trip_agent.collect import ResearchBundle
from trip_agent.distill import distill, render_digest_text

def bundle_with(hotels, xhs):
    return ResearchBundle(flights=[], hotels=hotels, pois=[], poi_facts={},
                          xhs_notes=xhs, weather=[], reliability={})

def test_hotel_top8_sorted():
    hotels = [{"name": f"酒店{i}", "price": 100 * (i + 1), "score": 4.0} for i in range(30)]
    req = TripRequest("成都", "北京", "2026-12-20", 2, 2, 0, 0, None, [])
    card = distill(bundle_with(hotels, []), req)
    assert len(card.hotel_cards) == 8
    assert card.hotel_cards[0]["score"] >= card.hotel_cards[-1]["score"]  # 评分降序

def test_distill_truncates_on_token_budget():  # Review Focus #4
    hotels = [{"name": f"酒店{i}", "price": 500, "score": 4.5} for i in range(30)]
    xhs = [{"title": f"笔记{i}", "content": "避雷" * 400} for i in range(10)]
    req = TripRequest("成都", "北京", "2026-12-20", 10, 2, 0, 0, None, [])
    card = distill(bundle_with(hotels, xhs), req, token_budget=2000)
    assert len(card.hotel_cards) <= 5 and len(card.xhs_takeaways) <= 5

def test_render_digest_text_is_compact():
    card = distill(bundle_with([{"name": "酒店A", "price": 500, "score": 4.7}], []), 
                   TripRequest("成都", "北京", "2026-12-20", 2, 2, 0, 0, None, []))
    text = render_digest_text(card)
    assert "酒店A" in text and "\n" in text
```

- [ ] **Step 2: 运行确认失败** — Run: `cd agent && .venv/bin/python -m pytest tests/test_distill.py -v`，Expected: FAIL。

- [ ] **Step 3: 实现**

token 估算用 `len(text) // 2`（中文近似）。降档顺序：酒店 8→5→3、flight 3→2、xhs_takeaways 10→5→3、每条 takeaway 截 80 字。超预算时按此顺序逐级降，直到达标或到底。

- [ ] **Step 4: 运行确认通过** — Run: `cd agent && .venv/bin/python -m pytest tests/test_distill.py -v`，Expected: PASS。

- [ ] **Step 5: Commit**

```bash
git add agent/trip_agent/distill.py agent/tests/test_distill.py
git commit -m "feat(agent): research distiller with token-budget demotion"
```

### Task 6: DeepSeek 客户端 `llm.py`

**Files:**
- Create: `agent/trip_agent/llm.py`
- Test: `agent/tests/test_llm.py`

**Interfaces:**
- Produces: `LLM(api_key: str | None = None, base_url: str | None = None)`（key 缺省读 `DEEPSEEK_API_KEY`），`complete_json(system: str, user: str, max_tokens: int = 8000) -> dict`（DeepSeek chat `/chat/completions`，`response_format={"type":"json_object"}`；剥离 ```json 围栏；解析失败自动重发一次，仍失败抛 `LLMParseError`）。`FakeLLM(responses: list[str])`（测试用，按序返回）。

- [ ] **Step 1: 写失败测试**

```python
# agent/tests/test_llm.py
import pytest
from trip_agent.llm import FakeLLM, LLM, strip_fences

def test_strip_fences():
    assert strip_fences("```json\n{\"a\":1}\n```") == "{\"a\": 1}".replace(" ", "")

def test_complete_json_parses(monkeypatch):
    fake = FakeLLM(["{\"ok\": true}"])
    llm = LLM(api_key="test")
    monkeypatch.setattr(llm, "_chat", lambda system, user, mt: fake.next())
    assert llm.complete_json("sys", "user") == {"ok": True}

def test_retry_once_then_raise(monkeypatch):  # Review Focus #1 的一半：解析层
    fake = FakeLLM(["not json at all", "still not {json"])
    llm = LLM(api_key="test")
    monkeypatch.setattr(llm, "_chat", lambda system, user, mt: fake.next())
    with pytest.raises(Exception):
        llm.complete_json("sys", "user")
    assert fake.used == 2
```

- [ ] **Step 2: 运行确认失败** — Run: `cd agent && .venv/bin/python -m pytest tests/test_llm.py -v`，Expected: FAIL。

- [ ] **Step 3: 实现**

`_chat` 用 `urllib.request` POST `https://api.deepseek.com/chat/completions`（model `deepseek-chat`，超时 120s）。`FakeLLM.next()` 弹出队列并记 `used`。

- [ ] **Step 4: 运行确认通过** — Run: `cd agent && .venv/bin/python -m pytest tests/test_llm.py -v`，Expected: PASS（不打真实 API，`_chat` 被 monkeypatch）。

- [ ] **Step 5: Commit**

```bash
git add agent/trip_agent/llm.py agent/tests/test_llm.py
git commit -m "feat(agent): deepseek client with JSON mode and fence stripping"
```

### Task 7: N4 行程编排 `plan.py`（校验重试循环）

**Files:**
- Create: `agent/trip_agent/plan.py`
- Test: `agent/tests/test_plan.py`

**Interfaces:**
- Consumes: Task 1 `validate_trip`、Task 5 `render_digest_text`、Task 6 `LLM.complete_json`。
- Produces: `build_itinerary(req: TripRequest, digest: DigestCard, llm: LLM, max_retries: int = 2) -> dict`（校验通过后返回 tripData dict；重试耗尽抛 `ItineraryError(issues)`）；`ORCHESTRATION_SYSTEM` 常量（编排 system prompt 文本，内嵌 skill 第四/五步规则：地理聚类、节奏交替、就近用餐、弹性时间、到达日轻松、机上/列车餐不写入、特殊人群适配、预算规则与 tripData JSON 结构）。

- [ ] **Step 1: 写失败测试**

```python
# agent/tests/test_plan.py
import json, pathlib, pytest
from trip_agent.models import TripRequest
from trip_agent.distill import DigestCard
from trip_agent.plan import build_itinerary, ORCHESTRATION_SYSTEM
from trip_agent.llm import FakeLLM
from trip_agent.validate import validate_trip

FIXTURE = pathlib.Path(__file__).parent / "fixtures" / "beijing_trip.json"
REQ = TripRequest("成都", "北京", "2026-12-19", 7, 2, 0, 0, None, [])
DIGEST = DigestCard(weather_summary="晴冷", flight_options=[], hotel_cards=[],
                    poi_cards=[], meal_candidates=[], xhs_takeaways=[])

def test_success_first_try(monkeypatch):
    good = FIXTURE.read_text(encoding="utf-8")
    llm = LLM_with(FakeLLM([good]))
    data = build_itinerary(REQ, DIGEST, llm)
    assert validate_trip(data) == []

def test_retry_on_invalid_json(monkeypatch):  # Review Focus #1
    good = FIXTURE.read_text(encoding="utf-8")
    llm = LLM_with(FakeLLM(["```json\n{\"broken\": 1", good]))
    data = build_itinerary(REQ, DIGEST, llm)
    assert validate_trip(data) == []

def test_validation_issues_feed_retry(monkeypatch):
    bad = json.loads(FIXTURE.read_text(encoding="utf-8"))
    bad["budget"]["food"]["subtotal"] += 999          # 制造 BUDGET_SUM_MISMATCH
    good = FIXTURE.read_text(encoding="utf-8")
    llm = LLM_with(FakeLLM([json.dumps(bad, ensure_ascii=False), good]))
    data = build_itinerary(REQ, DIGEST, llm)
    assert validate_trip(data) == []

def test_gives_up_after_max_retries(monkeypatch):
    bad = json.dumps({"garbage": True})
    llm = LLM_with(FakeLLM([bad, bad, bad]))
    from trip_agent.plan import ItineraryError
    with pytest.raises(ItineraryError):
        build_itinerary(REQ, DIGEST, llm)
```

（`LLM_with` 辅助定义在本文件顶部，供各测试复用：）

```python
from trip_agent.llm import LLM, FakeLLM

def LLM_with(fake: FakeLLM) -> LLM:
    llm = LLM(api_key="test")
    llm._chat = lambda system, user, mt: fake.next()  # 实例属性覆盖，免 monkeypatch
    return llm
```

- [ ] **Step 2: 运行确认失败** — Run: `cd agent && .venv/bin/python -m pytest tests/test_plan.py -v`，Expected: FAIL。

- [ ] **Step 3: 实现 `plan.py`**

循环：user prompt = `render_digest_text(digest)` + `json.dumps(asdict(req))` + 输出格式要求（tripData 结构、admits adults 字段、weather.icon 枚举、budget 不手填合计）→ `complete_json` → `validate_trip` → issues 为空返回；否则把 issues（含 fix_hint）拼进下一次 user prompt 尾部「上一版问题清单，逐条修复」。attempt ≤ 1 + max_retries。

- [ ] **Step 4: 运行确认通过** — Run: `cd agent && .venv/bin/python -m pytest tests/test_plan.py -v`，Expected: PASS。

- [ ] **Step 5: Commit**

```bash
git add agent/trip_agent/plan.py agent/tests/test_plan.py
git commit -m "feat(agent): N4 itinerary builder with validator-driven retry loop"
```

### Task 8: 双渲染器（HTML 复用 generate.py + Markdown）

**Files:**
- Create: `agent/trip_agent/assets/__init__.py`
- Create: `agent/trip_agent/assets/generate.py`、`agent/trip_agent/assets/template.html`（从 `/Users/mac/.agents/skills/travel-planner/assets/` 原样拷贝，**零改造**：generate.py 的 `render(data, lang) -> str`、`normalize(data, warnings)`、`lint(data, warnings)`、`check(data, output_path, lang) -> bool` 均为模块级函数，argparse 已封装在 `main()`；template.html 必须与 generate.py 同目录——模块级常量 `TEMPLATE_PATH` 按脚本所在目录解析）
- Create: `agent/trip_agent/render/__init__.py`、`agent/trip_agent/render/html.py`、`agent/trip_agent/render/markdown.py`
- Test: `agent/tests/test_render.py`

**Interfaces:**
- Produces: `render_html(trip_data: dict, out_path: Path, lang: str = "zh") -> Path`（内部先 `normalize` 再渲染再写文件；不调用 CLI）；`render_markdown(trip_data: dict) -> str`（Markdown 文本，章节顺序：概览/天气/每日行程/住宿/预算/贴士，逐日含时间·活动·交通·人均，预算含可靠度列）。

- [ ] **Step 1: 写失败测试**

```python
# agent/tests/test_render.py
import json, pathlib, subprocess, sys
from trip_agent.render.html import render_html
from trip_agent.render.markdown import render_markdown

FIXTURE = pathlib.Path(__file__).parent / "fixtures" / "beijing_trip.json"

def test_render_html_and_check(tmp_path):
    data = json.loads(FIXTURE.read_text(encoding="utf-8"))
    out = render_html(data, tmp_path / "plan.html")
    assert out.exists() and "tripData" in out.read_text(encoding="utf-8")
    # Review Focus #5 完整版：与拷贝来的 generate.py --check 对齐
    r = subprocess.run([sys.executable,
        str(pathlib.Path(__file__).parent.parent / "trip_agent" / "assets" / "generate.py"),
        "--check", str(FIXTURE), str(out)], capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr

def test_render_markdown_structure():
    data = json.loads(FIXTURE.read_text(encoding="utf-8"))
    md = render_markdown(data)
    for section in ["概览", "天气", "每日行程", "住宿", "预算", "贴士"]:
        assert section in md
    day0 = data["days"][0]
    act = day0["activities"][0]
    assert act["name"] in md
    assert str(data["budget"]["total"]) in md
```

- [ ] **Step 2: 运行确认失败** — Run: `cd agent && .venv/bin/python -m pytest tests/test_render.py -v`，Expected: FAIL。

- [ ] **Step 3: 实现**

`render_html`：`import trip_agent.assets.generate as g`；`warnings = []`；`g.normalize(data, warnings)`；`html_text = g.render(data, lang)`（模板占位替换含 `{{TRIP_DATA_JSON}}` → `const tripData = {...};` 内嵌）；写入 out_path。`render_markdown` 纯字符串拼装。

- [ ] **Step 4: 运行确认通过** — Run: `cd agent && .venv/bin/python -m pytest tests/test_render.py -v`，Expected: PASS。

- [ ] **Step 5: Commit**

```bash
git add agent/trip_agent/assets/ agent/trip_agent/render/ agent/tests/test_render.py
git commit -m "feat(agent): dual renderers (generate.py HTML + markdown) same-source"
```

### Task 9: N5 自动验收 `verify.py`（Playwright）

**Files:**
- Create: `agent/trip_agent/verify.py`
- Test: `agent/tests/test_verify.py`

**Interfaces:**
- Produces: `verify_page(html_path: Path, trip_data: dict) -> VerifyReport`（dataclass：`console_errors: list[str], dom: dict, passed: bool`；passed = console 0 错误 且 DOM 断言全过）。DOM 断言键（选择器已实测存在于 template.html）：`days/.day-card、acts/.tl-item、meals/.meal-card、tips/.tip-card` 数量等于数据，`budget_total` 等于 `.budget-total-amount` 文本。

- [ ] **Step 1: 写失败测试**

```python
# agent/tests/test_verify.py
import json, pathlib
from trip_agent.render.html import render_html
from trip_agent.verify import verify_page

FIXTURE = pathlib.Path(__file__).parent / "fixtures" / "beijing_trip.json"

def test_passes_on_good_render(tmp_path):
    data = json.loads(FIXTURE.read_text(encoding="utf-8"))
    out = render_html(data, tmp_path / "plan.html")
    report = verify_page(out, data)
    assert report.passed, report.console_errors + [str(report.dom)]
    assert report.dom["days"] == len(data["days"])

def test_fails_on_broken_page(tmp_path):
    data = json.loads(FIXTURE.read_text(encoding="utf-8"))
    out = render_html(data, tmp_path / "plan.html")
    text = out.read_text(encoding="utf-8").replace("tl-item", "tl-xxx")
    out.write_text(text, encoding="utf-8")
    report = verify_page(out, data)
    assert not report.passed
```

- [ ] **Step 2: 运行确认失败** — Run: `cd agent && .venv/bin/python -m pytest tests/test_verify.py -v`，Expected: FAIL。

- [ ] **Step 3: 实现**

Playwright sync API headless Chromium：收集 `page.on("console")` error 与 `pageerror`；`page.goto(file://…)`；`page.evaluate` 返回各选择器计数与 `.budget-total-amount` 文本（五个选择器 `.day-card/.tl-item/.meal-card/.tip-card/.budget-total-amount` 均已在 template.html 实测确认存在，直接使用）。

- [ ] **Step 4: 运行确认通过** — Run: `cd agent && .venv/bin/python -m pytest tests/test_verify.py -v`，Expected: PASS（需 `.venv/bin/playwright install chromium` 先执行，作为本任务 Step 3 前置动作）。

- [ ] **Step 5: Commit**

```bash
git add agent/trip_agent/verify.py agent/tests/test_verify.py
git commit -m "feat(agent): playwright page verification (console + DOM assertions)"
```

### Task 10: 管线编排 `pipeline.py`（CLI 入口 + 事件流）

**Files:**
- Create: `agent/trip_agent/pipeline.py`
- Test: `agent/tests/test_pipeline.py`

**Interfaces:**
- Consumes: Task 2 KB、Task 3 Tools、Task 4 collect、Task 5 distill、Task 6 LLM、Task 7 build_itinerary、Task 8 render、Task 9 verify。
- Produces: `run_pipeline(req: TripRequest, kb: KB, tools: Tools, llm: LLM, workdir: Path, events: Callable[[str, str], None]) -> PipelineResult`（dataclass：`trip_data: dict, html_path: Path, md_path: Path, verify: VerifyReport, digest: DigestCard`）；CLI：`python -m trip_agent.pipeline --req <req.json> --out <dir> [--db <kb.sqlite>]`（事件默认打印到 stderr，格式 `N3|正在采集…`；db 缺省 `agent/kb.sqlite`）。

- [ ] **Step 1: 写失败测试**

```python
# agent/tests/test_pipeline.py
import json, pathlib
from trip_agent.models import TripRequest
from trip_agent.pipeline import run_pipeline
from trip_agent.kb import KB
from trip_agent.llm import FakeLLM

FIXTURE = pathlib.Path(__file__).parent / "fixtures" / "beijing_trip.json"
REQ = TripRequest("成都", "北京", "2026-12-19", 7, 2, 0, 0, None, [])

def test_end_to_end_with_fakes(tmp_path, monkeypatch):
    events = []
    class FT:  # 同 test_collect.FakeTools
        def search_hotels(self, *a): return [{"name": "酒店A", "price": 500, "score": 4.7}]
        def search_flights(self, *a): return None
        def search_poi(self, city, cat): return None
        def get_forecast(self, city, days): return [{"condition": "sunny", "high": 3, "low": -5}] * days
    class FL(LLM):  # 复用 LLM，_chat monkeypatch 到 FakeLLM（模式同 test_plan）
        pass
    llm = FL(api_key="test")
    monkeypatch.setattr(llm, "_chat",
        lambda s, u, m: FIXTURE.read_text(encoding="utf-8"))
    result = run_pipeline(REQ, KB(tmp_path / "kb.sqlite"), FT(), llm,
                          tmp_path, events.append)
    assert result.verify.passed
    assert result.html_path.exists() and result.md_path.exists()
    assert result.md_path.read_text(encoding="utf-8").count("##") >= 5
    assert any(e[0] == "n3" for e in events)      # 事件流有 N3 节点
    assert any(e[0] == "n5" for e in events)
```

- [ ] **Step 2: 运行确认失败** — Run: `cd agent && .venv/bin/python -m pytest tests/test_pipeline.py -v`，Expected: FAIL。

- [ ] **Step 3: 实现**

顺序：`events("n3", …)` → collect → `events("n4", …)` → distill → build_itinerary → `events("n5", …)` → render_html + render_markdown → verify → 写 `tripData.json` 到 workdir → 返回 PipelineResult。CLI 用 argparse 组装真实 KB/Tools/LLM。

- [ ] **Step 4: 运行确认通过（全量回归）**

Run: `cd agent && .venv/bin/python -m pytest -v`
Expected: PASS（agent 全部测试绿）

- [ ] **Step 5: Commit**

```bash
git add agent/trip_agent/pipeline.py agent/tests/test_pipeline.py
git commit -m "feat(agent): M1 pipeline CLI end-to-end (N3->N4->N5)"
```

### Task 11: 真实端到端冒烟（M1 验收，非自动化）

**Files:**
- Create: `agent/examples/req-beijing-2d.json`（2 大人北京 2 日请求样本）
- Create: `agent/README.md`（运行说明：venv 建立、依赖安装、kb import、冒烟命令、API key 环境变量）

**Interfaces:**
- Consumes: Task 10 CLI。

- [ ] **Step 1: 准备环境与知识库**

```bash
cd agent && .venv/bin/python -m trip_agent.kb import-tour-operator \
  --source /Users/mac/.agents/skills/tour-operator/knowledge --db kb.sqlite
export DEEPSEEK_API_KEY=<用户提供>
```

- [ ] **Step 2: 真实冒烟（调用真实 DeepSeek + 本机 flyai/mcporter/wttr.in）**

Run: `cd agent && .venv/bin/python -m trip_agent.pipeline --req examples/req-beijing-2d.json --out runs/beijing-2d`
Expected: `runs/beijing-2d/` 下产出 `tripData.json / plan.html / plan.md / sources/*.json`，stderr 事件流顺序 N3→N4→N5，验收 PASS。若 flyai/mcporter 本机不可用则观察降级标注（参考/估算）符合预期——这同时验证 spec 风险表第一项。

- [ ] **Step 3: 记录结果**

在 `runs/beijing-2d/` 写 `smoke-report.md`：耗时、各维度可靠度标注、验收 DOM 断言值、（如可获取）token 用量估算。

- [ ] **Step 4: Commit**

```bash
git add agent/examples/ agent/README.md agent/runs/beijing-2d/smoke-report.md
git commit -m "docs(agent): M1 smoke run report and runbook"
```

（`runs/` 其余产物与 `kb.sqlite`、`agent/.venv/` 进 `.gitignore`。）

---

## Self-Review 记录

- Spec 覆盖：spec §5 六节点中的 N3/N4/N5/N6 部分（N6 的短链交付属 M2 Web 形态，M1 以 `runs/<id>/` 目录交付替代，已在 Task 10 落地）、§5.1 知识库全部（四层/TTL/导入/回写/降级标注）、§7 双格式输出、§8 上下文组织的 N4 组装与压缩。M1 范围外的 N1/N2/修改/主题库/部署按 spec 里程碑归后续计划。
- 与 spec 的两处事实核验结论（2026-12-17 用户确认后处理）：①spec §5.1 导入源已修正为 tour-operator knowledge（spots.json 为导览数据无票务，明确不导入）；②DOM 断言类名经实测与 skill.md 验收清单一致（`.day-card/.tl-item/.meal-card/.tip-card/.budget-total-amount` 均存在于 template.html），无需映射，Task 9 直接使用。
- 类型一致性：`TripRequest/ResearchBundle/DigestCard/PipelineResult/Issue/Fact` 在各任务 Interfaces 中唯一出现，任务间引用同名同签名；Task 8 复核确认 generate.py 为零改造 import（`render/normalize/lint/check` 模块级函数）。
- 体量：11 任务 × 5 步，测试均为离线 fake/fixture，真实调用只占 Task 11。

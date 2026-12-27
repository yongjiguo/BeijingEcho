# 基建批 1（工具链接入 + B1–B5 + 两项修复）实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use subagent-driven-development (recommended) or executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 让生产环境的采集层真正拿到真实数据（小红书接入、Open-Meteo、飞猪形状适配），修掉 E2 从未生效的路径，并补齐基建 B1 主题化 / B3 人群评估 / B4 推荐反推 / B5 季节陷阱。

**Architecture:** 服务器运维一步（小红书 MCP 常驻 + 扫码）不改业务代码；其余改动分布在 `tools/`（flyai keyword_search、Open-Meteo）、`collect/distill`（形状适配、E2、crowd 路）、`recommend`（反推与季节陷阱）、`plan + assets`（theme、familyNote）与候选卡前端。所有新路径在工具缺失时退回现状；`classic` 主题与无工具环境的 prompt 逐字不变。

**Tech Stack:** Python 3.11（`agent/.venv`，pytest）、FastAPI SSE、React 18 + Vite（`agent/web`）、Playwright（test_render DOM 断言）、飞猪 CLI `@fly-ai/flyai-cli`（免 key）、`xiaohongshu-mcp` + mcporter（服务器）、Open-Meteo HTTP API（免 key）。

**Spec:** `docs/superpowers/specs/2026-12-27-infra-batch1-design.md`（D1–D8 决策；§3 数据层、§4 推荐层、§5 呈现层、§6 降级、§8 三批）。

**Isolation:** in-place（主分支直接开发）。用户选择；理由：延续深度模式那轮的工作方式，工作区无其它会话，部署时直接 rsync。

## Global Constraints

- Python 3.11，venv `agent/.venv`；测试命令 `cd agent && .venv/bin/python -m pytest tests/<file>.py -q -p no:cacheprovider`；全量 `tests -q -p no:cacheprovider --ignore=tests/e2e`，收尾必须全绿（当前基线 **384 passed**）。
- **不申请任何 key**（无 Bing / 和风 / Tavily）；小红书鉴权是服务器扫码登录。
- **普通模式零行为变化**，仅两处允许变化：B1 的 `tripData.theme` 键（含编排 prompt 新增一条 theme 规则）、B4/B5 的推荐增强（工具缺失时 prompt 与现状逐字一致）。`classic` 主题的页面外观与现状**逐字一致**。
- 可靠度取值限于：实查 / 实查(区间) / 实查(缓存) / 参考 / 估算 / 本地游；新增「实查(区间)」须同时补 `generate.py` UI 中英两档。
- 限流：单次推荐外部调用 ≤ 2（飞猪 keyword-search 1 次 + 小红书 search_feeds 1 次）；CLI 超时 20s 自动放弃；人群路：search_feeds 1 次（limit 2）+ fetch_detail ≤ 2 次。
- 常量按 spec：`THEMES = ("classic","imperial","seaside","highland","snow")`；`THEME_HINTS = {"北京": "imperial"}`；`XHS_FOOD_LIMIT = 3`；`XHS_CROWD_LIMIT = 2`；Open-Meteo `forecast_days ≤ 16`、`timezone=Asia/Shanghai`；`--grad-end` 缺省 `#8B5CF6`、`--hero-grad` 缺省 `linear-gradient(135deg, #0EA5E9 0%, #6366F1 50%, #8B5CF6 100%)`。
- 模板 / JS 新增文本禁止出现字面量 `undefined`（test_render 源文本门）。
- 每任务一次 commit，信息沿用 `feat(scope): 中文描述` / `fix(scope): …`；**只 `git add` 本任务白名单路径**（仓库有无关未提交文件，禁止 `git add -A`）。
- 既有「零变化」机器门（`test_pipeline_deep_preset_identical_to_default` 等）随本批允许的变化同步更新，不得删除断言力度。

## Review Focus

1. **飞猪返回旧扁平形状或混入 web_search 结果**（价格有数字也有「¥2xx」串）：精选卡排序与渲染不得抛 TypeError，两种形状都能出可读行（Task 2 测试 `test_hotel_cards_sorts_mixed_prices_without_error`）。
2. **Open-Meteo 返回天数少于请求**（远期只给部分天）：按实际返回渲染，不补空、不越界（Task 4 测试 `test_open_meteo_short_forecast_uses_available_days`）。
3. **小红书未登录 / 不可用**：E2、B3、B4 三处都拿到 None → 不抛、不阻塞、退回现状（Task 3/5/8 的 `xhs_fn=None` / 无 `search_notes` 用例）。
4. **LLM 把全部候选都标 severe**：候选不得为空卡——保留风险最轻的一个并带 season_note（Task 6 测试 `test_all_severe_keeps_least_risky`）。
5. **LLM 输出非法 / 缺省 `theme`，或把北京选成 classic**：渲染回落 classic；北京被 `THEME_HINTS` 机械覆盖为 imperial（Task 7 测试）。

---

## 文件结构

| 文件 | 职责 | 任务 |
|---|---|---|
| 服务器 `/etc/systemd/system/xiaohongshu-mcp.service`、`agent/README.md` 部署节 | 小红书 MCP 常驻与运维口径 | T1 |
| `agent/trip_agent/tools/weather.py` | Open-Meteo 主路径 + wttr.in 兜底 | T4 |
| `agent/trip_agent/tools/flyai.py` | `keyword_search` | T5 |
| `agent/trip_agent/collect.py` | 掩码价「实查(区间)」、E2 重写、crowd 采集路 | T2/T3/T8 |
| `agent/trip_agent/distill.py` | 航班/酒店形状适配、附录人群节 | T2/T8 |
| `agent/trip_agent/enhancements.py` | 第六布尔 `crowd` | T8 |
| `agent/trip_agent/plan.py` | theme 规则与 `THEME_HINTS`、`CROWD_RULES_BLOCK` | T7/T9 |
| `agent/trip_agent/recommend.py` | B4 反推、B5 季节陷阱 | T5/T6 |
| `agent/trip_agent/api.py` | candidates 事件 `dropped` | T6 |
| `agent/trip_agent/assets/generate.py` + `template.html` | REL_LEVEL/REL_DIM、`{{TRIP_THEME}}` 与主题 CSS、familyNote 标签 | T2/T7/T9 |
| `agent/web/src/hooks/useChat.js`、`App.jsx`、`components/CandidateGrid.jsx`、`styles.css` | 候选卡新字段与 dropped | T5/T6 |

---

# 批 A：数据层与运维

### Task 1: 小红书服务接入（控制器执行，需用户扫码）

**Files:**
- Create（服务器）: `/etc/systemd/system/xiaohongshu-mcp.service`
- Modify: `agent/README.md`（部署节追加小红书运维口径）；**仅当**核验发现参数名不同：`agent/trip_agent/tools/xhs.py:22-24` 与 `agent/tests/test_tools.py::test_xhs_fetch_detail`

**Interfaces:**
- Produces: 服务器 `127.0.0.1:18060` 的小红书 MCP；mcporter 服务器名 `xiaohongshu`（`search_feeds(keyword, limit)` / `get_feed_detail(feed_id, xsec_token)` 或核验后的真实参数名）。

- [ ] **Step 1: 安装并发现启动参数**

Run（服务器）: `npm i -g xiaohongshu-mcp && xiaohongshu-mcp --help`
Expected: 帮助输出含端口参数（技能 install.sh 口径为 `--port 18060`）；记录真实 binary 名与参数。

- [ ] **Step 2: 写 systemd 单元并启动**

```ini
[Unit]
Description=xiaohongshu MCP (trip-agent)
After=network.target

[Service]
Environment=HOME=/root
ExecStart=/usr/bin/xiaohongshu-mcp --port 18060
Restart=always
RestartSec=3

[Install]
WantedBy=multi-user.target
```
Run: `systemctl daemon-reload && systemctl enable --now xiaohongshu-mcp && systemctl is-active xiaohongshu-mcp`
Expected: `active`（binary 路径以 Step 1 为准）

- [ ] **Step 3: 注册到 mcporter 并核验工具名**

Run: `mcporter config add xiaohongshu --url http://127.0.0.1:18060 --scope home && mcporter list xiaohongshu --schema`
Expected: 列出 `search_feeds` 与 `get_feed_detail`，记录参数名；另有登录/二维码类工具（名称按输出）。

- [ ] **Step 4: 用户扫码登录**

Run: 按 Step 3 输出调用二维码工具 → 把二维码给用户扫 → 调用登录状态工具确认已登录。
Expected: 登录状态为真。

- [ ] **Step 5: 验证搜索可用**

Run: `mcporter call xiaohongshu.search_feeds keyword="北京 旅游"`；`cd /opt/trip-agent && PYTHONPATH=/opt/trip-agent .venv/bin/python -c "from trip_agent.tools.xhs import XhsClient; n=XhsClient().search_notes('北京 旅游'); print(len(n or []))"`
Expected: 两者均返回 ≥1 条笔记。

- [ ] **Step 6: 参数名对账**

若 `get_feed_detail` 参数名不是 `feed_id` / `xsec_token`：改 `xhs.py` 的 `FEED_ID_KEYS` / `XSEC_KEYS` 与 `test_tools.py::test_xhs_fetch_detail` 断言；本地 `pytest tests/test_tools.py -q` 全绿。一致则跳过。

- [ ] **Step 7: README 部署节 + 提交**

README 追加：服务名、端口、重扫口径（cookie 过期表现为搜索恒空）。`git add agent/README.md [agent/trip_agent/tools/xhs.py agent/tests/test_tools.py]` → `git commit -m "docs(deploy): 小红书 MCP 常驻服务与扫码运维口径"`（有代码改动时 `fix(xhs): get_feed_detail 参数名对齐真实服务`）。

### Task 2: 飞猪真实形状适配（精选卡航班/酒店 + 掩码价「实查(区间)」）

**Files:**
- Modify: `agent/trip_agent/distill.py:142-162`（`_hotel_cards` / `_flight_options`）、`:427-437`（render 行）、`agent/trip_agent/collect.py:308`（`rel_hotels`）、`agent/trip_agent/assets/generate.py:85-87,142-144`（UI `REL_LEVEL`）
- Test: `agent/tests/test_distill.py`、`agent/tests/test_collect.py`、`agent/tests/test_render.py`

**Interfaces:**
- Produces: `DigestCard.hotel_cards[i] = {"name", "price": str（无 ¥ 前缀，掩码串原样）, "score"}`；`flight_options[i] = {"flightNo", "depTime", "arrTime", "adultPrice"}`（兼容扁平与 `journeys[0].segments[0]` 嵌套）；`_price_sort_key(price) -> float`（解析前导数字，掩码「2xx」→ 200，解析失败 → 0）；`reliability["hotels"]` 取「实查(区间)」当任一 `price` 含「x」；UI `REL_LEVEL["实查(区间)"]`：zh「实时查询(价格区间)」/ en「Live lookup (price range)」。

- [ ] **Step 1: 写失败测试**

`tests/test_distill.py`：
```python
HOTEL_REAL = {"name": "速8精选酒店北京国贸西大望路店", "price": "¥2xx", "rate": "4.5"}
FLIGHT_REAL = {"journeys": [{"segments": [{"marketingTransportNo": "KN5158", "depDateTime": "2027-01-15 22:05:00", "arrDateTime": "2027-01-16 00:30:00"}]}], "ticketPrice": "340.00"}

def test_hotel_cards_strip_yuan_and_fallback_rate():
    c = _hotel_cards([HOTEL_REAL])[0]; assert c == {"name": HOTEL_REAL["name"], "price": "2xx", "score": "4.5"}
def test_hotel_cards_sorts_mixed_prices_without_error():
    cards = _hotel_cards([{"name": "A", "price": "¥1xx"}, {"name": "B", "price": 318}, {"name": "C", "price": "¥9xx"}])
    assert [c["name"] for c in cards] == ["A", "B", "C"]
def test_hotel_line_no_double_yuan_no_none():
    text = render_digest_text(DigestCard("", [], [{"name": "A", "price": "2xx", "score": None}], [], [], [], reliability={}))
    assert "- A ¥2xx" in text and "None" not in text and "¥¥" not in text
def test_flight_options_nested_and_flat():
    assert _flight_options([FLIGHT_REAL]) == [{"flightNo": "KN5158", "depTime": "22:05", "arrTime": "00:30", "adultPrice": "340.00"}]
    assert _flight_options([{"flightNo": "CA4101", "depTime": "08:00", "adultPrice": 900}]) == [{"flightNo": "CA4101", "depTime": "08:00", "arrTime": None, "adultPrice": 900}]
def test_flight_line_renders_route():
    text = render_digest_text(DigestCard("", [{"flightNo": "KN5158", "depTime": "22:05", "arrTime": "00:30", "adultPrice": "340.00"}], [], [], [], [], reliability={}))
    assert "- KN5158 22:05→00:30 ¥340.00" in text
```
`tests/test_collect.py`：`test_hotels_masked_price_marks_range`（search_hotels 返回含「¥1xx」→ `reliability["hotels"] == "实查(区间)"`；返回「¥318」→「实查」）。
`tests/test_render.py`：`test_reliability_range_label_bilingual`（深度数据 `reliability={"hotels": "实查(区间)"}` → 中文页芯片含「实时查询(价格区间)」，英文页含「Live lookup (price range)」）。

- [ ] **Step 2: 跑测试确认失败**

Run: `cd agent && .venv/bin/python -m pytest tests/test_distill.py tests/test_collect.py tests/test_render.py -q -p no:cacheprovider -k "hotel or flight or range"`
Expected: FAIL

- [ ] **Step 3: 实现**

`_hotel_cards`：`price = str(h.get("price") or "").lstrip("¥￥")`；`score = h.get("score") if h.get("score") is not None else h.get("rate")`；排序键改用 `_price_sort_key`。`_flight_options`：按 Interfaces 投影，`depTime/arrTime` 取 `depDateTime/arrDateTime` 的 `[-8:-3]`。render 行：酒店 `- {name} ¥{price}{ ' ' + score + '分' if score else ''}`；航班 `- {flightNo} {depTime}→{arrTime} ¥{adultPrice}`（arrTime 缺省省略箭头段）。`collect`：`rel_hotels = "实查(区间)" if any("x" in str(h.get("price", "")) for h in hotels if isinstance(h, dict)) else rel_hotels`（仅当 `rel_hotels == "实查"` 时改写）。UI 两档补键。

- [ ] **Step 4: 跑测试确认通过 + 全量**

Run: `cd agent && .venv/bin/python -m pytest tests -q -p no:cacheprovider --ignore=tests/e2e`
Expected: 全绿（≥ 384 + 新增）

- [ ] **Step 5: Commit**

```bash
git add agent/trip_agent/distill.py agent/trip_agent/collect.py agent/trip_agent/assets/generate.py agent/tests/test_distill.py agent/tests/test_collect.py agent/tests/test_render.py
git commit -m "fix(distill): 精选卡适配飞猪真实形状——航班嵌套/酒店掩码价，掩码价标「实查(区间)」"
```

### Task 3: E2 美食采集修复（小红书优先 + 搜索兜底）

**Files:**
- Modify: `agent/trip_agent/collect.py:202-222`（`_collect_food`），删除 `FOOD_CATEGORY` 常量
- Test: `agent/tests/test_collect.py`

**Interfaces:**
- Produces: `_collect_food(req, tools, xhs_fn) -> tuple[list[dict], str]`：主源 `_run_xhs(xhs_fn, f"{dest} 美食 人均{tag}", XHS_FOOD_LIMIT)`；为空且 `web_search` 返回非空 → `_food_from_web(results) -> list[dict]`（`{"title": r.get("title"), "content": r.get("snippet") or json.dumps(r, ensure_ascii=False)}`），「参考」；否则「估算」。

- [ ] **Step 1: 写失败测试**

```python
def test_collect_food_xhs_primary():   # search_notes 有结果 → food 即笔记、reliability["food"]=="参考"、search_poi 未被调用
def test_collect_food_web_fallback():  # search_notes → None，web_search 返回 [{"title": "t", "snippet": "s"}] → food == [{"title": "t", "content": "s"}]、"参考"
def test_collect_food_all_empty_estimates():  # 两者皆空 → [] 与「估算」
def test_collect_food_xhs_raises_degrades():  # search_notes 抛 RuntimeError、web 空 → [] 与「估算」，collect 不抛
```
既有 `test_collect_food_when_enabled`（flyai 路径）改名为 `test_collect_food_xhs_primary` 重写；人群标签用例保留。

- [ ] **Step 2: 跑测试确认失败**

Run: `cd agent && .venv/bin/python -m pytest tests/test_collect.py -q -p no:cacheprovider -k food`
Expected: FAIL

- [ ] **Step 3: 实现**（按 Interfaces；`web_fn = _resolve(tools, "web_search", "search")`，调用包 try/except）

- [ ] **Step 4: 跑测试确认通过**

Run: `cd agent && .venv/bin/python -m pytest tests/test_collect.py tests/test_distill.py -q -p no:cacheprovider`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add agent/trip_agent/collect.py agent/tests/test_collect.py
git commit -m "fix(collect): E2 美食采集改小红书优先、搜索兜底——移除从未生效的飞猪美食类目"
```

### Task 4: B2 天气源升级（Open-Meteo 主路径）

**Files:**
- Modify: `agent/trip_agent/tools/weather.py`
- Test: `agent/tests/test_tools.py`；Create fixtures: `agent/tests/fixtures/open_meteo_geocoding_beijing.json`、`open_meteo_forecast_16d.json`

**Interfaces:**
- Produces: `GEOCODING_URL = "https://geocoding-api.open-meteo.com/v1/search"`、`OM_FORECAST_URL = "https://api.open-meteo.com/v1/forecast"`、`WMO_TEXT: dict[int, str]`（0 晴 / 1、2 多云 / 3 阴 / 45、48 雾 / 51–57 毛毛雨 / 61 小雨 / 63 中雨 / 65、80–82 大雨 / 66、67 冻雨 / 71–77、85、86 雪 / 95–99 雷阵雨 / 其它「多云」）、`_open_meteo(city: str, days: int) -> list[dict]`；`get_forecast` 先 Open-Meteo，空则 wttr.in。`_http_get(url, timeout)` 签名不变。

- [ ] **Step 1: 写失败测试**

```python
def test_open_meteo_16_days_mapping(monkeypatch):  # geocoding URL → fixture；forecast URL → 16 天 fixture；断言 len==16、[0]["condition"]=="晴"、weather_code 61→"小雨"、95→"雷阵雨"、high/low 为 int、请求 URL 含 forecast_days=16 与 timezone=Asia/Shanghai
def test_open_meteo_short_forecast_uses_available_days(monkeypatch):  # 请求 7 天、fixture 只给 3 天 → len==3，不补空
def test_open_meteo_geocoding_miss_falls_back_to_wttr(monkeypatch):  # geocoding → {"results":[]}，wttr URL → wttr_beijing.json → 结果来自 wttr（condition "Sunny"），且 forecast URL 未被请求
def test_open_meteo_network_failure_returns_empty(monkeypatch):  # 全部 None → []
```

- [ ] **Step 2: 跑测试确认失败**

Run: `cd agent && .venv/bin/python -m pytest tests/test_tools.py -q -p no:cacheprovider -k open_meteo`
Expected: FAIL

- [ ] **Step 3: 实现**

`_open_meteo`：geocoding `?name=<quote(city)>&count=1&language=zh&format=json` → `results[0].latitude/longitude`；forecast `?latitude=&longitude=&daily=weather_code,temperature_2m_max,temperature_2m_min&forecast_days={min(max(days,0),16)}&timezone=Asia/Shanghai` → 按 `daily.time` 长度逐日映射 `{"condition": WMO_TEXT.get(code, "多云"), "high": int, "low": int}`（转失败保持原值）。

- [ ] **Step 4: 跑测试确认通过 + 全量**

Run: `cd agent && .venv/bin/python -m pytest tests/test_tools.py tests/test_pipeline.py -q -p no:cacheprovider`
Expected: PASS（既有 `test_weather_day_mapping` / `test_weather_fallback` 仍绿）

- [ ] **Step 5: Commit**

```bash
git add agent/trip_agent/tools/weather.py agent/tests/test_tools.py agent/tests/fixtures/open_meteo_geocoding_beijing.json agent/tests/fixtures/open_meteo_forecast_16d.json
git commit -m "feat(weather): Open-Meteo 16 天逐日主路径（WMO 码映射中文），wttr.in 兜底"
```

**控制器步骤（批 A 完成后）**：部署后端到 ECS 并重启 → 深度规划 3 类（本地游 / 跨城 / 目的地未知）+ 同请求普通对照 → 汇总 `timing` 时间账单 → 按账单决定深度模式裁剪与按钮文案校准（PlanCta / PlanningBlock 两处字串）。

---

# 批 B：推荐层

### Task 5: B4 推荐反推（飞猪标题反推 + 小红书验证）

**Files:**
- Modify: `agent/trip_agent/tools/flyai.py:143-147`（`FlyaiClient.keyword_search`）、`agent/trip_agent/recommend.py:47-59`（指令）、`:89-116`（prompt 组装）、`:183-234`（流程）、`agent/web/src/components/CandidateGrid.jsx`
- Test: `agent/tests/test_tools.py`、`agent/tests/test_recommend.py`

**Interfaces:**
- Produces: `FlyaiClient.keyword_search(self, query: str) -> list[dict] | None`（`[cmd, "keyword-search", "--query", query]`）；`_month_label(start_date) -> str`（"2026-12" → "12月"，缺省「近期」）；`_flyai_titles(tools, state) -> list[str]`（查询 `f"{origin}出发 {days}日游"`，无出发地 `f"{days}日游 热门目的地"`，取前 10 条 `info.title`）；`_xhs_titles(tools, names, state) -> list[str]`（`f"{names[0]} {names[1]} {month} 旅游 推荐"`，limit 5，取 `title`）；`_phase_a_user(state, market_titles=None)` / `_phase_c_user(rows, xhs_titles=None)` 追加「【市场在售线路（参考）】」「【小红书近期讨论（参考）】」块（R2 边界句）；Phase C 输出每候选 `xhs_note`，进入 `CandidateCard.candidates[i]["xhs_note"]`。

- [ ] **Step 1: 写失败测试**

`tests/test_tools.py`：`test_flyai_keyword_search_parse`（monkeypatch `_run_cli` 返回 `{"data":{"itemList":[{"info":{"title":"九寨沟·3天纯玩"}}]}}` → `[{"info":{...}}]`；参数含 `keyword-search` 与 `--query`）。
`tests/test_recommend.py`：
```python
class FakeTools2(FakeTools):  # 加 keyword_search / search_notes，记录 query
def test_b4_evidence_blocks_in_prompts():  # prompts[0] 含「【市场在售线路（参考）】」与标题；prompts[2] 含「【小红书近期讨论（参考）】」；xhs query 含 top-2 名与 "12月"；候选含 xhs_note
def test_b4_no_tools_prompt_unchanged():   # FakeTools（无两方法）→ 三个 prompt 与改前基线逐字相等
def test_b4_xhs_missing_keeps_market_only():  # 有 keyword_search 无 search_notes → Phase A 带标题、Phase C 无小红书块
```

- [ ] **Step 2: 跑测试确认失败**

Run: `cd agent && .venv/bin/python -m pytest tests/test_tools.py tests/test_recommend.py -q -p no:cacheprovider -k "keyword or b4"`
Expected: FAIL

- [ ] **Step 3: 实现**（Phase C 指令 JSON 加 `"xhs_note": "一句话"`；`rows` 带 `season_note` 由 Task 6 加，本任务只加 `xhs_note`；前端 `CandidateGrid` 在 reason 下加 `{c.xhs_note && <div className="line cand-xhs">小红书：{c.xhs_note}</div>}`，`styles.css` 加 `.cand-xhs`）

- [ ] **Step 4: 跑测试 + 构建**

Run: `cd agent && .venv/bin/python -m pytest tests/test_recommend.py tests/test_tools.py tests/test_api.py -q -p no:cacheprovider && cd web && npm run build`
Expected: PASS；构建无报错

- [ ] **Step 5: Commit**

```bash
git add agent/trip_agent/tools/flyai.py agent/trip_agent/recommend.py agent/web/src/components/CandidateGrid.jsx agent/web/src/styles.css agent/tests/test_tools.py agent/tests/test_recommend.py
git commit -m "feat(recommend): B4 推荐反推——飞猪在售线路标题反推候选，小红书讨论验证（≤2 次外部调用）"
```

### Task 6: B5 季节陷阱（标注 + severe 剔除 + dropped）

**Files:**
- Modify: `agent/trip_agent/recommend.py:47-50`（Phase A 指令）、`:62-67`（CandidateCard）、`:185-199`（解析）、`:208-234`（rows/card）；`agent/trip_agent/api.py:833-834`；`agent/web/src/hooks/useChat.js:193-196`、`App.jsx:33-34`、`components/CandidateGrid.jsx`、`styles.css`
- Test: `agent/tests/test_recommend.py`、`agent/tests/test_api.py`

**Interfaces:**
- Produces: Phase A JSON `{"candidates": [{"name", "reason", "season_note", "season_risk"}], "dropped": [{"name", "reason"}]}`，`season_risk ∈ none|minor|severe`；`_pick_candidates(phase_a) -> tuple[list[dict], list[dict]]`（存活候选含 season_note；severe 剔除；**若剔除后为空，保留 season_risk 最轻的一个**；无效 risk 视为 none）；`CandidateCard.dropped: list[dict] = field(default_factory=list)`；candidates 事件 `{"candidates", "reply", "dropped"}`；候选项新增可选 `season_note`。

- [ ] **Step 1: 写失败测试**

`tests/test_recommend.py`：
```python
def test_b5_severe_dropped_with_reason():   # Phase A 返回 severe+minor → 候选只含 minor 且带 season_note；card.dropped == [{"name": ..., "reason": ...}]；Phase C 入参 rows 含 season_note
def test_all_severe_keeps_least_risky():    # 全 severe → 候选 1 个（带 season_note），dropped 为其余
def test_b5_invalid_risk_treated_none():    # season_risk "unknown" → 保留
def test_b5_missing_fields_backward_compatible()  # 旧形状（无 season_*）→ 与现状输出逐字一致、dropped == []
```
`tests/test_api.py`：`test_candidates_event_carries_dropped`（monkeypatch `recommend_destinations` 返回含 dropped 的卡 → SSE `candidates` 事件 data 含同值）。

- [ ] **Step 2: 跑测试确认失败**

Run: `cd agent && .venv/bin/python -m pytest tests/test_recommend.py tests/test_api.py -q -p no:cacheprovider -k "b5 or dropped or least_risky"`
Expected: FAIL

- [ ] **Step 3: 实现后端**

Phase A 指令加季节评估要求；`_pick_candidates` 按 Interfaces；rows 加 `season_note`；`CandidateCard` 加 `dropped`；api 事件加键。

- [ ] **Step 4: 实现前端**

`useChat`：块加 `dropped: (data && data.dropped) || []`；`App.jsx`：`<CandidateGrid … dropped={b.dropped} />`；`CandidateGrid`：天气行下 `{c.season_note && <div className="line cand-season">⚠ {c.season_note}</div>}`，网格底部 `{(dropped || []).length > 0 && <div className="cand-dropped">已排除：{dropped.map(d => d.name + "（" + d.reason + "）").join("；")}</div>}`；CSS 两类。

- [ ] **Step 5: 跑测试 + 构建**

Run: `cd agent && .venv/bin/python -m pytest tests/test_recommend.py tests/test_api.py -q -p no:cacheprovider && cd web && npm run build`
Expected: PASS；构建无报错

- [ ] **Step 6: Commit**

```bash
git add agent/trip_agent/recommend.py agent/trip_agent/api.py agent/web/src/hooks/useChat.js agent/web/src/App.jsx agent/web/src/components/CandidateGrid.jsx agent/web/src/styles.css agent/tests/test_recommend.py agent/tests/test_api.py
git commit -m "feat(recommend): B5 季节陷阱——候选标注 season_note，致命风险剔除并在候选卡显示理由"
```

---

# 批 C：呈现层

### Task 7: B1 主题化（五主题 + hero 纳入 + 北京兜底）

**Files:**
- Modify: `agent/trip_agent/plan.py:106-115`（输出结构加 theme 规则）、`:332` 前新增 `THEME_HINTS` 与 `_apply_theme_hint`、`:590` 附近调用；`agent/trip_agent/assets/generate.py:27`（`THEMES`）、`:349`（替换表）；`agent/trip_agent/assets/template.html:2`（`data-theme`）、`:8-34`（`--grad-end/--hero-grad`）、`:55-58`（hero）、`:201,271,356`（渐变）、末尾追加四主题块
- Test: `agent/tests/test_plan.py`、`agent/tests/test_render.py`

**Interfaces:**
- Produces: `THEMES = ("classic", "imperial", "seaside", "highland", "snow")` **单一来源在 generate.py**（plan.py 的提示词按字面列出五个名字，测试断言与 `THEMES` 一致）；`THEME_HINTS = {"北京": "imperial"}`；`_apply_theme_hint(data: dict, req: TripRequest) -> None`（`req.destination` 命中则覆盖 `data["theme"]`）；`{{TRIP_THEME}}` 替换值 `theme if theme in THEMES else "classic"`；`tripData.theme` 可选键（普通模式也输出）。

- [ ] **Step 1: 写失败测试**

`tests/test_plan.py`：
```python
def test_theme_rule_in_orchestration_prompt():  # ORCHESTRATION_SYSTEM 含 "theme"；from trip_agent.assets.generate import THEMES → 五个名字都出现在提示词里
def test_theme_hint_overrides_llm_for_beijing():  # LLM 返回 theme "classic"、req.destination=="北京" → data["theme"]=="imperial"
def test_theme_hint_ignores_other_cities():     # 目的地 "青岛" → 保留 LLM 的 "seaside"
```
`tests/test_render.py`：
```python
def test_theme_attribute_five_and_fallback():  # 五主题各渲染出对应 data-theme；theme="neon" / 缺省 → classic
def test_classic_theme_css_unchanged():        # 模板含 --hero-grad 现状值与 --grad-end #8B5CF6；不含 [data-theme="classic"] 覆盖块；.hero 用 var(--hero-grad)；三处渐变用 var(--grad-end)
def test_imperial_block_nine_vars():           # [data-theme="imperial"] 块含 #B91C1C / #D97706 / --grad-end / --hero-grad
```

- [ ] **Step 2: 跑测试确认失败**

Run: `cd agent && .venv/bin/python -m pytest tests/test_plan.py tests/test_render.py -q -p no:cacheprovider -k theme`
Expected: FAIL

- [ ] **Step 3: 实现后端**

输出结构追加一行：`- theme（可选枚举）：classic / imperial / seaside / highland / snow —— 皇城古都→imperial，海滨→seaside，山地高原→highland，冰雪→snow，其余 classic`；`_apply_theme_hint` 在 `_canonicalize_budget` 之前调用；generate.py 加 `THEMES` 与替换。

- [ ] **Step 4: 实现模板**（按 spec §5.1 表写四个主题块，每块 9 个变量；`classic` 不写块）

- [ ] **Step 5: 跑测试 + 全量 + 构建**

Run: `cd agent && .venv/bin/python -m pytest tests -q -p no:cacheprovider --ignore=tests/e2e`
Expected: 全绿（深度模式的 deep/normal 对照用例两边 prompt 同增 theme 规则，仍相等）

- [ ] **Step 6: Commit**

```bash
git add agent/trip_agent/plan.py agent/trip_agent/assets/generate.py agent/trip_agent/assets/template.html agent/tests/test_plan.py agent/tests/test_render.py
git commit -m "feat(theme): B1 行程页主题化——五枚举 data-theme 覆盖九变量（含 hero），北京兜底 imperial，classic 零变化"
```

### Task 8: B3 人群评估——采集与附录

**Files:**
- Modify: `agent/trip_agent/enhancements.py`（第六布尔）、`agent/trip_agent/collect.py:45-81`（`ResearchBundle.crowd_notes`）、`:318-336`（接入）、`agent/trip_agent/distill.py:288-299`（附录节）
- Test: `agent/tests/test_pipeline.py:302-303`（预设断言改六布尔）、`agent/tests/test_collect.py`、`agent/tests/test_distill.py`

**Interfaces:**
- Produces: `Enhancements.crowd: bool = False`（`deep_preset()` → 六项 True）；`ResearchBundle.crowd_notes: list[dict] = field(default_factory=list)`；`XHS_CROWD_LIMIT = 2`；`_collect_crowd(req, tools, xhs_fn) -> tuple[list[dict], str]`（儿童优先关键词 `f"{dest} 带娃 婴儿车 母婴室"`，否则 `f"{dest} 带老人 无障碍 轮椅"`；`_run_xhs(..., XHS_CROWD_LIMIT)` → `_fetch_xhs_details(tools, notes, limit=2)` 有详情用详情；有 → 「参考」/ 无 → 「估算」）；collect 在 E3 之后串行小步（stage `collect.crowd`），`sources/crowd.json`，`reliability["crowd"]` 置于 `xhs_detail` 之后；`_crowd_lines(notes) -> list[str]` 与附录节「【人群适配资料】」（每篇 ≤ 500 字、R2 中和，排在美食之后）。

- [ ] **Step 1: 写失败测试**

`tests/test_pipeline.py`：L302-303 改为六布尔（`Enhancements(False×6)` / `Enhancements(True×6)`）。
`tests/test_collect.py`：
```python
def test_collect_crowd_when_children():     # req.children=1、crowd=True、DetailTools 有 search_notes/fetch_detail → crowd_notes 非空、reliability["crowd"]=="参考"、crowd.json 存在、关键词含 "带娃 婴儿车"
def test_collect_crowd_elders_keyword():    # elders=1 → 关键词含 "带老人 无障碍"
def test_collect_crowd_not_triggered():     # 无儿童老人 或 crowd=False → search_notes 调用次数不增、无 crowd 键
def test_collect_crowd_xhs_none_estimates():  # xhs 不可用 → [] 与「估算」
```
`tests/test_distill.py`：`test_appendix_crowd_section_after_food`（bundle.crowd_notes 非空 → 附录含「【人群适配资料】」且位于「【美食参考】」之后；空 → 无该节）。

- [ ] **Step 2: 跑测试确认失败**

Run: `cd agent && .venv/bin/python -m pytest tests/test_pipeline.py tests/test_collect.py tests/test_distill.py -q -p no:cacheprovider -k "crowd or preset"`
Expected: FAIL

- [ ] **Step 3: 实现**（按 Interfaces）

- [ ] **Step 4: 跑测试 + 全量**

Run: `cd agent && .venv/bin/python -m pytest tests -q -p no:cacheprovider --ignore=tests/e2e`
Expected: 全绿

- [ ] **Step 5: Commit**

```bash
git add agent/trip_agent/enhancements.py agent/trip_agent/collect.py agent/trip_agent/distill.py agent/tests/test_pipeline.py agent/tests/test_collect.py agent/tests/test_distill.py
git commit -m "feat(deep): B3 人群评估采集——Enhancements.crowd 第六布尔，小红书人群关键词 + 详情进附录"
```

### Task 9: B3 人群评估——输出与呈现

**Files:**
- Modify: `agent/trip_agent/plan.py:119` 后新增 `CROWD_RULES_BLOCK`、`:555-556`（system 追加）；`agent/trip_agent/assets/generate.py`（normalize 清理 `familyNote`、UI `REL_DIM` 加 `crowd`）；`agent/trip_agent/assets/template.html:626`（活动行标签）、CSS `.family-tag`
- Test: `agent/tests/test_plan.py`、`agent/tests/test_render.py`

**Interfaces:**
- Produces: `CROWD_RULES_BLOCK = "【人群适配】…"`（活动可选字段 `familyNote`（str，一句话），只依据「人群适配资料」节写，无资料不写）；追加条件 `bool(enhancements and enhancements.crowd) and bool(req.children or req.elders)`；normalize：`familyNote` 非 str → 删除，超 120 字截断；`REL_DIM["crowd"]`：zh「人群适配」/ en「Family access」；模板 `.family-tag`（有 `familyNote` 才渲染，前缀 `tripData.children ? "👶" : "🧓"`）。

- [ ] **Step 1: 写失败测试**

`tests/test_plan.py`：
```python
def test_crowd_block_only_when_children_or_elders():  # crowd=True 且 children=1 → system 含 CROWD_RULES_BLOCK；crowd=True 无人群 → 不含；crowd=False 有儿童 → 不含
```
`tests/test_render.py`：
```python
def test_family_note_rendered_and_cleaned():  # normalize 后：activities[0].familyNote="午门有无障碍坡道" 保留；activities[1].familyNote=123 被删；playwright 页面可见 .family-tag 文本；reliability={"crowd":"参考"} → 芯片含「人群适配」
```

- [ ] **Step 2: 跑测试确认失败**

Run: `cd agent && .venv/bin/python -m pytest tests/test_plan.py tests/test_render.py -q -p no:cacheprovider -k "crowd or family"`
Expected: FAIL

- [ ] **Step 3: 实现**（`renderDays` 在 `a.note` 之后：`if (a.familyNote) html += '<div class="family-tag">' + (tripData.children ? '👶 ' : '🧓 ') + a.familyNote + '</div>'`；沿用模板既有 innerHTML 写法）

- [ ] **Step 4: 跑测试 + 全量 + 构建**

Run: `cd agent && .venv/bin/python -m pytest tests -q -p no:cacheprovider --ignore=tests/e2e && cd web && npm run build`
Expected: 全绿；构建无报错

- [ ] **Step 5: Commit**

```bash
git add agent/trip_agent/plan.py agent/trip_agent/assets/generate.py agent/trip_agent/assets/template.html agent/tests/test_plan.py agent/tests/test_render.py
git commit -m "feat(deep): B3 人群评估输出——深度+儿童/老人时活动可带 familyNote，仅依据资料节"
```

---

## 完成标准

- `tests/`（不含 e2e）全绿；`npm run build` 通过。
- **控制器收尾**：部署（后端 rsync + 前端 dist rsync + 重启）→ 浏览器冒烟（候选卡季节提示/小红书行/已排除；北京行程页 imperial 主题；带娃深度规划 familyNote 与声明区「人群适配」）→ 深度规划 3 类 + 普通对照时间账单 → 按账单校准深度按钮文案并提交。

## 本计划不包含

- 申请任何搜索 / 天气 key；`xiaohongshu-mcp` 之外的 UGC 源。
- 深度模式遗留小项（餐点去重、`_parse_detail` 收严等）——另轮处理。

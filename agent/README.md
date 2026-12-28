# trip_agent — 旅行规划智能体 M1 管线内核

M1 管线：**N3 采集（知识库前置 + 外部工具）→ N4 精选与编排（MiniMax M3.1-Flash）→ N5 渲染与验收（HTML/Markdown + Playwright DOM 断言）**。

## 环境要求

- Python 3.11（venv 建议 `.venv`）
- macOS（Playwright 1.55.0 在 macOS ≥13.5 以下版本之外的说明见下）
- 可联网；`MINIMAX_API_KEY` 环境变量（MiniMax TokenPlanPlus 订阅，国内端点）

## 1. 建立 venv 并安装依赖

```bash
cd agent
python3.11 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/playwright install chromium
```

> **playwright 锁定 1.55.0 的原因**：1.66 的 node driver 要求 macOS ≥13.5，
> 在更低版本（如 13.2.1）上直接崩溃，故 requirements.txt 固化 `playwright==1.55.0`。

## 2. 环境变量

| 变量 | 用途 | 必需 |
|---|---|---|
| `MINIMAX_API_KEY` | N4 编排 LLM（MiniMax M3.1-Flash，OpenAI 兼容端点 api.minimax.cn） | ✅ 缺失时快速失败 |
| `SEARCH_API_KEY` | Web 搜索兜底（可选）。**搜索降级维度端点待更换**：Bing v7 已于 2025-08 退役，当前无 key 时该维度自动标「估算」；接入博查/Brave 时仅需改 `tools/search.py` 端点函数 | ❌ |

天气无需任何 key：主源 Open-Meteo（免费，16 天逐日，WMO 码映射中文），wttr.in 兜底（基建批 1 T4）。

本机 `MINIMAX_API_KEY` 放在 `~/.zshenv`，每条命令前 `source ~/.zshenv`。

## 3. 导入知识库（精选层）

```bash
cd agent
.venv/bin/python -m trip_agent.kb import-tour-operator \
  --source /Users/mac/.agents/skills/tour-operator/knowledge \
  --db /Users/mac/PycharmProjects/TravelTrips/agent/kb.sqlite
```

验证（预期 27 行：poi 12 / parking 9 / restaurant 6，全部 curated 层、幂等可重跑）：

```bash
sqlite3 agent/kb.sqlite "SELECT category, layer, COUNT(*) FROM facts GROUP BY 1,2;"
```

## 4. 真实冒烟（端到端）

`mcporter`（小红书笔记搜索）不在默认 PATH，需先追加；本机若未装 `flyai`，
机票/酒店/POI 维度自动降级标注「参考/估算」（属预期行为）。

```bash
source ~/.zshenv && export PATH="$PATH:/Users/mac/.npm-global/bin" && cd agent
.venv/bin/python -m trip_agent.pipeline \
  --req examples/req-beijing-2d.json \
  --out /Users/mac/PycharmProjects/TravelTrips/agent/runs/beijing-2d \
  --db /Users/mac/PycharmProjects/TravelTrips/agent/kb.sqlite
```

- 事件流走 stderr（`n3|...` → `n4|...` → `n5|...`），退出码 0=成功 / 1=失败
- 产物：`runs/beijing-2d/` 下 `tripData.json` / `plan.html` / `plan.md` / `sources/*.json`，
  verify（Playwright DOM 断言）在管线内自动执行
- 单次真实冒烟约 2-5 分钟（主要耗时在 M4 编排 LLM 生成）

## 5. 小红书 MCP 服务部署（@the-thing/xiaohongshu-mcp）

stdio 型服务，扫码登录一次后 cookies 持久化（`XHS_COOKIES_PATH`），经 mcporter 注册为
`xiaohongshu` 供 `trip_agent.tools.xhs` 调用（`xhs_search_feeds` / `xhs_get_feed_detail`）。

**ECS（生产，root@8.160.177.27）**：

```bash
npm i -g @the-thing/xiaohongshu-mcp        # /usr/bin/xhs-mcp
apt-get install -y /tmp/google-chrome*.deb # 或官方源 google-chrome-stable
cat > /usr/local/bin/chrome-wrapper <<'SH'
#!/bin/sh
exec /usr/bin/google-chrome --no-sandbox --disable-dev-shm-usage "$@"
SH
chmod +x /usr/local/bin/chrome-wrapper     # root 必须禁 sandbox
mcporter config add xiaohongshu --command /usr/bin/xhs-mcp --scope home \
  --env XHS_COOKIES_PATH=/root/.xiaohongshu-cookies.json \
  --env PUPPETEER_EXECUTABLE_PATH=/usr/local/bin/chrome-wrapper
```

**本地（macOS）**：`npm i -g @the-thing/xiaohongshu-mcp mcporter`（`~/.npm-global/bin` 需
symlink 进 PATH）；`mcporter config add xiaohongshu --command xhs-mcp --scope home` 加
`XHS_COOKIES_PATH`。登录：`mcporter call xiaohongshu.xhs_login --timeout 300000`（弹窗扫码）。
**服务器登录态迁移（免扫码）**：本地起 `ssh -D 1080 ECS` 隧道，本地配置加
`XHS_PROXY=socks5://127.0.0.1:1080` 后 `xhs_check_login` 刷新 cookies（session 活跃 IP
变为机房）→ scp cookies 文件到服务器同路径。

**上游补丁（重装包后必须重打，两处）**：
1. `src/xhs/common.js`：`prepareLoggedInPage` 把 `loadCookies(page)` 提前到首次
   `page.goto` 之前、删除原「裸访问→注入→二次访问」的两段式——机房 IP 下游客→登录的
   同会话突变会命中「安全限制」拦截页（2026-12-28 实证）；
2. `src/xhs/login.js`：`isLoggedInOnPage` 的 `waitForSelector` timeout 8s → 20s——
   机房 IP 风控随机慢速放行时登录元素可迟至 ~10s 才渲染，8s 窗口会误判「未登录」。

## 6. 离线测试

```bash
cd agent && .venv/bin/python -m pytest
```

全部测试离线（FakeLLM / FakeTools / fixtures），不产生任何真实外呼。

## 7. M2a 对话服务（SSE 测试页）

对话式规划闭环：N1 要素对话 → N2 目的地候选卡 → 点击候选 → N3/N4/N5 规划进度流 → 出行程链接。

### 启动

```bash
source ~/.zshenv
# 在仓库根目录（TravelTrips/）下执行——api.py 的 sessions/runs/kb 默认路径
# 是相对仓库根的 agent/ 前缀，cwd 不对会把产物写到 agent/agent/ 下
PYTHONPATH=agent agent/.venv/bin/uvicorn trip_agent.api:app --port 8000
```

- `--port` 可换（本机 8000 若被占用，如 `--port 8001`）
- 启动后 `curl http://127.0.0.1:8000/` 应返回 200

### 测试页

浏览器打开 `http://127.0.0.1:8000/`：

1. 输入需求（如「12月30号从成都出发，两口子去暖和的地方玩4天，预算8000」）发送
2. N1 抽取要素并追问缺失项；说「暖和的地方」这类模糊意向会触发 N2 候选卡（3–5 个候选，含天气/交通/理由）
3. 点击候选卡的「选它，开始规划」→ 页面实时滚动 n3/n4/n5 进度
4. 完成后出现 result 区块，点「打开行程页面」查看 `/t/<plan-dir>` 的 plan.html
5. 单次规划约 2–7 分钟（主要耗时在 M4 编排 LLM）

### 会话与产物文件

| 文件 | 说明 |
|---|---|
| `agent/sessions.sqlite` | 会话库（session_id、要素状态（含可选酒店）、对话消息、plan_dir）；删掉即重置全部会话 |
| `agent/runs/plan-<sid前8位>/` | 每次规划的产物目录：`plan.html` / `plan.md` / `tripData.json` / `sources/*.json` |
| `agent/kb.sqlite` | 知识库（N3 采集前置事实，见 §3 导入） |

SSE 事件 7 种：`message` / `state` / `candidates`（含 `dropped`，B5 季节剔除的候选） / `progress` / `timing`（深度模式各环节耗时，前端忽略） / `result` / `error`（data 均为单行 JSON）。接口安全：session_id 白名单 `^[a-zA-Z0-9]{1,32}$`，`/t/<dir>` 目录名白名单 `^[a-zA-Z0-9-]+$`。

产物页特性（基建批 1）：行程页支持五主题 `data-theme`（classic 为默认外观零变化，北京机械兜底 imperial，海滨/山地/冰雪由 LLM 按提示词选）；深度模式 + 儿童/老人时活动可带 `familyNote`（页面 👶/🧓 人群标签，仅依据小红书人群适配资料）；页底「数据可靠度」声明区覆盖八维（含人群适配）。

## 8. React 正式前端（M2b-2，可选启用）

新前端在 `agent/web/`（Vite + React 18 + Tailwind），功能与 §6 旧测试页对等，并多三项能力：
规划进行中仍可继续对话（补充需求）、结果卡展示本次 token 消耗、「复制摘要」按钮。

**默认仍走旧测试页**（`agent/api/static/index.html`）：仅当显式设置环境变量 `TRIP_AGENT_UI=react`
**且** 已构建产物时才启用新前端——保证迁移期零破坏、可随时回退。

### 启用步骤（**顺序不能反**）

```bash
# 1) 先构建（首次需 npm install）
cd agent/web && npm install && npm run build && cd ../..

# 2) 再启动服务（带上开关）
PYTHONPATH=agent TRIP_AGENT_UI=react agent/.venv/bin/uvicorn trip_agent.api:app --port 8000
```

⚠️ **必须先构建、再启动**：`/assets` 静态挂载是在**服务启动时**判定的。若启动之后才构建，
`/` 会返回新页但 `/assets/*` 全部 404，页面白屏（重启服务即可解决）。

### 回退到旧页

不设 `TRIP_AGENT_UI`（或设为其它值）重启服务即可——旧页文件从未被改动，随时可用。


# trip_agent — 旅行规划智能体 M1 管线内核

M1 管线：**N3 采集（知识库前置 + 外部工具）→ N4 精选与编排（MiniMax M4）→ N5 渲染与验收（HTML/Markdown + Playwright DOM 断言）**。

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
| `MINIMAX_API_KEY` | N4 编排 LLM（MiniMax M4，OpenAI 兼容端点 api.minimax.cn） | ✅ 缺失时快速失败 |
| `SEARCH_API_KEY` | Web 搜索兜底（可选）。**搜索降级维度端点待更换**：Bing v7 已于 2025-08 退役，当前无 key 时该维度自动标「估算」；接入博查/Brave 时仅需改 `tools/search.py` 端点函数 | ❌ |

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

## 5. 离线测试

```bash
cd agent && .venv/bin/python -m pytest
```

全部测试离线（FakeLLM / FakeTools / fixtures），不产生任何真实外呼。

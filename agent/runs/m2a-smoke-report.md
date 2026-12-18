# M2a 端到端真实冒烟报告（Task 6）

- 时间：2026-12-18 11:57–12:01（Asia/Shanghai）
- 方式：Playwright chromium（headless 真浏览器）驱动测试页，fetch 拦截记录 SSE 原文
- 服务：`uvicorn trip_agent.api:app --port 8001`（**8000 被本机 lanhu_mcp_server 常驻进程占用**，改用 8001，功能等价）
- LLM：MiniMax M4（reasoning_effort=low），真实外呼

## 0. 携带的审查裁决修复（Task 5）

| # | 修复 | 落点 | 测试 |
|---|---|---|---|
| 1 | session_id 白名单 `^[a-zA-Z0-9]{1,32}$`，chat/plan 不匹配 → 400（防 workdir 路径注入上跳 runs 父目录） | `trip_agent/api.py` 两处各 +2 行 | `test_session_id_whitelist_rejects_malicious`（恶意 sid `../..` → 400，另覆盖超长 33 字符与含中文 sid） |
| 2 | `test_chat_full_flow_ready` 真实 wttr.in 外呼消除：monkeypatch `api_mod._default_tools` 注入天气假件（flyai/search/xhs 无 key/CLI 缺失本就降级不外呼） | `tests/test_api.py` +6 行 | 该测试改后通过，且 test_api 全文件耗时降至 ~2.6s（修复前含 10s 级 wttr.in 超时） |

全量回归：**136 passed, 0 failed, 0 skipped**（135 基线 + 1 新增；任务书预估 137 系把修复 2 误计为新增，修复 2 按裁决为修改现有测试，不新增计数）。

## 1. 冒烟对话全记录（真实 LLM）

**会话 session_id：`6c6e62f87e70`**

| 轮次 | 角色 | 内容 |
|---|---|---|
| 1 | 用户 | 「12月30号从成都出发，两口子去暖和的地方玩4天，预算8000」 |
| 1 | assistant（N1） | 「收到：2026年12月30日从成都出发，两口子玩4天，总预算8000元，想去暖和的地方。目的地还没定，你更倾向三亚、西双版纳，还是北海这类城市？」 |
| — | state 事件 | 已抽取：origin=成都，start_date=2026-12-30，days=4，adults=2，budget=8000，preferences=[暖和]；missing=[destination] → N1 一次抽取五要素，仅追问目的地 ✓ |
| — | assistant（N2 reply） | 五候选综合排序说明（三亚首选：均温约24℃、预计仅2个雨天、成都直飞约2.5–3小时…） |
| 2 | 用户（点击候选按钮） | 「选择目的地：三亚」→ POST /api/plan |

## 2. N2 候选卡内容（5 个候选，卡内含 交通/天气/理由/「选它，开始规划」按钮）

| 候选 | 交通（估算） | 天气 | 理由摘要 |
|---|---|---|---|
| 三亚 | 直飞约2.5–3h ≈¥900–1300/人 | 未来 3 天均温 24℃，雨 2 天 | 温暖度与海滩体验最佳，综合第一 |
| 西双版纳 | 直飞约2h ≈¥700–1000/人 | 均温 18℃，雨 2 天 | 雨林/傣族风情/夜市，排名第二 |
| 海口 | 直飞约2.5h ≈¥700–1000/人 | 均温 19℃，雨 3 天 | 选择多消费低，慢节奏休闲，第三 |
| 万宁 | 直飞海口约2.5h+高铁约1h，全程4–5h ≈¥900–1200/人 | 均温 21℃，雨 3 天 | 冲浪海湾鲜明但换乘耗时，第四 |
| 攀枝花 | 高铁约5–6h ≈¥150–250/人；或直飞约1.5h ≈¥500–800/人 | 均温 11℃，雨 1 天 | 交通成本最低但暖冬感弱，第五 |

N2 如实声明「天气仅覆盖未来 3 天，不能代表整个 12 月；机票价格随日期舱位波动」，并对攀枝花候选给出「邛海、泸山实际位于西昌，出发前应重新核对」的事实纠错。

## 3. 规划进度与耗时（点击三亚 → result）

SSE progress 序列（8 条，全部实时渲染到测试页进度框）：

```
plan|开始规划 → n3|开始采集 → n3|POI 事实就绪（0 条）→ n3|采集完成
→ n4|精选与编排开始 → n4|行程编排完成 → n5|渲染与验收开始 → n5|渲染与验收完成
```

- **规划耗时：190.7s（约 3.2 分钟，处于预期 2–7 分钟区间）**
- result 事件：`plan_url=/t/plan-6c6e62f8`，summary=「成都出发·三亚暖冬四日休闲之旅｜预估 ¥7844」
- 无 error 事件，无服务崩溃

## 4. 产物验证（plan.html 真浏览器打开）

- `GET /t/plan-6c6e62f8` → 200；页面 title/h1 =「成都出发·三亚暖冬四日休闲之旅」
- 日期范围 2026-12-30 至 2027-01-02，4 个行程日全部渲染（daysContainer children=4）
- 预算：总 ¥7,844 / 人均 ¥3,922（与 result summary 一致）
- **页面 JS 零错误**（pageerror 监听为空）
- 产物目录：本次服务以 `agent/` 为 cwd 启动，`Path("agent/runs")` 相对解析 → 实际落盘 `agent/agent/runs/plan-6c6e62f8/`（tripData.json / plan.html / plan.md / sources/*.json 齐全）；见 §6 concerns 相对路径说明

## 5. M2a 验收结论（对照 plan §spec 交互五幕）

| 幕 | 预期 | 实测 | 结论 |
|---|---|---|---|
| 对话 | 输入自然语言需求，N1 抽取要素 | 一句话抽出 5 要素，state 事件实时更新状态栏 | ✅ |
| 追问 | 缺失要素口语化追问 | 仅追问目的地，一次问清且给倾向选项 | ✅ |
| 候选卡 | destination_vague → N2 卡（3–5 候选+天气+交通） | 5 候选卡，含天气/交通/理由/选它按钮 | ✅ |
| 进度 | 点选后 N3→N4→N5 进度事件流 | 8 条 progress 实时渲染 | ✅ |
| 成果链接 | result 事件出行程链接，plan.html 可打开 | /t/plan-6c6e62f8 渲染正常，零 JS 错误 | ✅ |

**M2a 端到端冒烟：通过（五幕全绿）。**

## 6. Concerns（不影响验收，记录备查）

1. **plan.html 天气概览 `undefined°`**：tripData `weather.daily[].temperature` 为 LLM 输出的字符串区间（"23~28℃"），模板按数值 high/low 渲染 → 显示 `undefined°/undefined°`。行程/预算/住宿主渲染不受影响、无 JS 崩溃。属 M1 模板字段与编排字段形状错位（plan.py F3 注已知 weather 内部键不做拦截），建议 M2b 前在模板侧兼容字符串温度或编排侧拆分 high/low。
2. **相对路径陷阱**：`api.py` 模块级 `app = create_app(Path("agent/sessions.sqlite"), Path("agent/runs"))` 为相对路径，随启动 cwd 漂移——从 `agent/` 目录启动时产物落 `agent/agent/runs/`、会话库落 `agent/agent/sessions.sqlite`（本次冒烟即此形态；12-17 的 `agent/agent/kb.sqlite` 为此前遗留同因）。README 已按实测写明正确启动姿势（仓库根目录 + PYTHONPATH=agent）。
3. **端口**：任务书指定 8000，本机 8000 被无关常驻进程（lanhu_mcp_server，已运行 89 天）占用，冒烟改 8001，README 补充 `--port` 可换端口说明。
4. N2 交通/价格为 LLM 常识估算并如实标注 ≈（flyai 未装、搜索无 key，与 spec 降级链一致）。

---

# Flash 防线齐备重试验证（2026-12-18 晚，M2a 接口冒烟）

**结论：BLOCKED（外部额度阻塞）——防线代码层已就绪（三道 schema 门 weather/budget 五分类/hotels.name + hotels 字段机械兜底 + budget 第六分类 canonicalize + normalize 前置，152 passed 全绿），但真实冒烟 2/2 次均死于 MiniMax Token Plan 用量上限 429（错误码 2056）：N1 抽取即被供应商拒绝，Flash 的 schema 风险点（weather/budget/hotels 形态）零采样机会，产物零产出、全程零 LLM 消耗。R4 的回退理由（schema 偏移）既未被推翻也未被复现——防线齐备假设未获真实验证，Flash 转正判定悬置，已按契约回退 M4。**

## F1. 代码改动（TDD 双向，净效果零 diff）

- 切换：`test_llm.py` model 断言改 `"MiniMax-M3.1-Flash"` → RED（`1 failed, 16 passed`，`assert 'MiniMax-M4' == 'MiniMax-M3.1-Flash'`）→ `llm.py DEFAULT_MODEL` 切换 → 全量回归 **152 passed 全绿**（a2d1cfd 基线一致）。
- 回退：反向 TDD 同路径（RED 1 failed → `DEFAULT_MODEL` 回 `"MiniMax-M4"` → **152 passed 全绿**）。`git diff` 确认 llm.py/test_llm.py 相对 HEAD **零差异**（完全回退）——本次 commit 仅含本报告章节。

## F2. 冒烟记录（2/2 用尽，全程零 LLM 消耗）

前置：`agent/runs/` 清理至仅剩 m2a-smoke-report.md → 服务重启（8001，Flash 常量生效）→ `GET / 200`。

| # | 时刻 | 请求 | 结果 |
|---|---|---|---|
| 冒烟 1 | 23:24:47 | POST /api/chat「12月30号从成都去北京玩3天，两个人」（新会话 `013d84545311`） | **429**：message 事件如实透出「AI 服务调用失败：MiniMax HTTP 429…已达到 Token Plan 用量上限…」（Report #3 如实文案生效）；state 五要素全空（N1 未产出 patch）；SSE 正常收尾无悬挂 |
| 冒烟 2（重跑 1/1） | 23:24:59 | 同消息（新会话 `261127a0a250`） | **429 同款零差异** |
| 额度探测（先例同 R6.1，429 拒绝零计费） | 23:25 | 直发 `max_tokens=200` 最小请求（Flash） | **仍 429**，完整全文见下 |

429 全文（探测原样；chat SSE 内因 chat.py `[:120]` 截断无 (2056)/request_id 尾巴，Report #3 已知行为）：

```
MiniMax HTTP 429: {"type":"error","error":{"type":"rate_limit_error","message":"已达到 Token Plan 用量上限：请升级 Token Plan 套餐或购买积分补充用量。 (2056)","http_code":"429"},"request_id":"0774835f01074522051b93fc1daa6a1d"}
```

## F3. usage 记录（Report #5 新功能首次实战 = 全 0 特殊首秀）

三次请求（冒烟×2 + 探测×1）均 429 被拒：供应商拒绝无成功响应 → 无 usage 数字，`last_usage/total_usage` 保持全 0，`[llm] usage:` stderr 行零出现（与 Report #5 Concern #4「429 路径无 usage 可打印」语义一致）。**usage 非 0 数字的真实首秀仍未达成（需额度恢复后重测）。**

## F4. 与 M4 run16 对比（Flash 侧无数据，baseline 留档）

| 维度 | M4 run16（beijing-2d 管线，10:34） | Flash 本次（接口冒烟） |
|---|---|---|
| 耗时 | ≈255-260s 全管线（N3→N4→N5） | N1 即拒（<1s 失败收尾） |
| usage tokens | ≈11-13k completion（单编排请求） | **0**（429 拒绝零消耗） |
| verify | passed=True（15 次冒烟以来首次） | 未触达 |
| 产物质量 | DOM 5/5、预算 ¥6,000 三数自洽、tickets 交叉一致 | 无产物 |
| schema 门触发/重试 | 零触发零重试 | 未触达（N1 之前已死） |
| 速度参照（历史） | run10 134s / run11 378s / run16 255-260s | R4.2 实测 17-27s 全管线（17× 优势，本次未复测） |

## F5. 归档建议（M2b）

1. **Flash 转正判定悬置**：本次 BLOCKED 纯属外部额度，非模型/schema/代码问题；两轮冒烟连 N1 都未到达，schema 门/hotels 兜底/canonicalize/normalize 四道防线全部零触发（覆盖域内有效性维持 run15/16 的实测结论）。
2. **M2b schema 强约束（prompt 内嵌 JSON Schema + few-shot）落地后再启用 Flash**（维持任务书预设路径）：M4 在 temperature=1.0 下 schema 同样抖动（R5.6 两次两形态、R7 杂音键），schema 强约束对两模型同等受益；届时 Flash 的 17× 速度优势（R4.2 实测）值得以同款接口冒烟（≤2 次）重新评估。
3. **恢复条件唯一**：MiniMax Token Plan 额度（升级套餐/购买积分/等待刷新）——额度恢复后重跑本冒烟流程即可完成「防线齐备后 Flash」的判定闭环。

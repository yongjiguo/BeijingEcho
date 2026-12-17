# M1 真实端到端冒烟报告 — beijing-2d（2026-12-17）

**结论：BLOCKED — N3 采集层全部按预期工作（含降级路径），N4 编排在真实 MiniMax M4 上因 `llm.py` 参数配置不足而稳定失败（3/3 次尝试）。产物只到 N3 存档，N4/N5 未产出。**

## 1. 运行环境

- 命令：`python -m trip_agent.pipeline --req examples/req-beijing-2d.json --out runs/beijing-2d --db kb.sqlite`
- 请求：成都→北京，2026-12-26 出发 2 天，2 成人，预算 6000，偏好「历史古迹/烤鸭」
- 知识库：`kb.sqlite` 导入 tour-operator 精选层 **27 条**（poi 12 / parking 9 / restaurant 6，全部 curated 层，幂等重跑验证通过）
- 工具实况：flyai 未装（预期）、mcporter 在 PATH（`~/.npm-global/bin`）、wttr.in 免费直连、`SEARCH_API_KEY` 未设、`MINIMAX_API_KEY` 来自 `~/.zshenv`

## 2. 三次尝试记录（重跑上限 3 次已用尽）

| # | 耗时 | 退出码 | 失败点与错误 |
|---|---|---|---|
| run1 | 131s | 1 | `n4|精选与编排开始` 后：`pipeline 失败：MiniMax 请求失败: The read operation timed out` |
| run2 | 122s | 1 | 同上 |
| run3 | 121s | 1 | 同上（最后一次重跑机会） |

三次均在 llm.py `HTTP_TIMEOUT=120s` 读超时处死亡（非流式请求：服务端思考+生成完毕才返回，120s 无数据即断）。

## 3. stderr 事件序列（三次一致）

```
n3|开始采集
n3|POI 事实就绪（0 条）
n3|采集完成
n4|精选与编排开始
pipeline 失败：MiniMax 请求失败: The read operation timed out
```

事件顺序 N3→N4 符合设计；N5 未到达。

## 4. 各维度可靠度标注（N3 实况，来自 sources/*.json 与 collect 逻辑）

| 维度 | 标注 | 证据 |
|---|---|---|
| weather | **实查** | wttr.in 成功返回 2 天预报：`Sunny -8~1℃` / `Smoky haze -7~0℃`（sources/weather.json） |
| flights | **估算** | flyai 未装 → SEARCH_API_KEY 未设无兜底 → `[]`（预期降级路径 ✓，验证 spec 风险表第一项） |
| hotels | **估算** | 同上 |
| poi_facts | **参考** | fact 层无缓存 + search_poi 失败 → 0 条（预期降级路径 ✓；curated 层 12 条 poi 在 M1 collect 中不被消费——collect 只查 `layer=fact`，属设计现状） |
| xhs_notes | **估算** | `mcporter call xiaohongshu.search_feeds` 返回不可用（空/非 JSON）→ `[]` |

## 5. DOM 断言实际值

**未执行**。Playwright verify（`.day-card/.tl-item/.meal-card/.tip-card/.budget-total-amount`）位于 N5，管线在 N4 失败终止，plan.html 未产出。

## 6. 知识库命中情况

- 导入层：27 条 curated 全部入库成功（`imported 27 records`），幂等重跑 count 不变。
- 管线消费：`poi_facts` 查询 `layer=fact` 层——首次运行无 fact 缓存，且 search_poi（flyai）不可用，故 `POI 事实就绪（0 条）`，「curated/fact 缓存命中」路径本次未被触发。第二次规划若 search_poi 成功回写 fact 层才会体现「实查(缓存)」。
- digest 规模：prompt 仅 261 字符（诊断实测）——降级后精选卡近乎只剩天气一节。

## 7. miniMax M4 编排重试次数

管线级不可见（build_itinerary 重试不发事件）。按 llm.py/plan.py 逻辑推算：每次运行 = 最多 3 轮编排尝试 × 每轮 complete_json 内部最多 2 次 HTTP 请求。三次运行均在**第一轮第一次 HTTP 请求**的 120s 读超时处终止，未进入重试。

## 8. 根因诊断（两轮 /tmp 诊断脚本，未改任何管线源码）

**诊断 1**（`/tmp/diag_llm_timeout.py`：与管线完全同路径组装 prompt，运行时 patch `HTTP_TIMEOUT=300`）：
- 两次请求均在 300s 内返回，但 `content` 均为**空字符串** → `LLMParseError: 两次 JSON 解析均失败；第一次输出片段: ''；第二次输出片段: ''`

**诊断 2**（`/tmp/diag2_response_structure.py`：同 payload 直接观察响应原文）：

```
http_status=200 elapsed=106.9s
finish_reason=length
content_len=0  reasoning_len=27223
usage={"completion_tokens": 8000, "completion_tokens_details": {"reasoning_tokens": 8000}, "prompt_tokens": 338}
```

**结论（实测确凿）**：MiniMax-M4 thinking 模式下，「完整 tripData 编排」任务的思考即消耗满 8000 token 预算：
1. `reasoning_tokens=8000` 吃满 `DEFAULT_MAX_TOKENS` → `finish_reason=length` → `content` 为空 → complete_json 解析必败（即使不超时）；
2. 生成 8000 thinking tokens 实测 ~107s，常越过 `HTTP_TIMEOUT=120s` 边缘 → 三次冒烟均 read timeout。

即 **`llm.py` 两个常量与 M4 thinking 特性不匹配**：`DEFAULT_MAX_TOKENS = 8000` 不足（thinking 无剩余空间）、`HTTP_TIMEOUT = 120` 不足（需 ≥300s）。重试无法解决（确定性失败，非偶发网络）。

**修复方向（属管线代码修改，按契约未执行，需裁决）**：
- `llm.py`: `HTTP_TIMEOUT` 120 → 300；`DEFAULT_MAX_TOKENS` 8000 → ≥16000（需确认 MiniMax M4 上限），或请求参数关闭 thinking（若 API 支持）
- 修复后重跑冒烟即可走通（N3 已验证无障碍）

## 9. 产物清单（runs/beijing-2d/）

| 文件 | 状态 |
|---|---|
| sources/weather.json | ✅ N3 实查存档 |
| sources/flights.json | ✅ N3 存档（空，降级） |
| sources/hotels.json | ✅ N3 存档（空，降级） |
| sources/pois.json | ✅ N3 存档（空，降级） |
| sources/xhs.json | ✅ N3 存档（空，降级） |
| tripData.json | ❌ 未产出（N4 失败） |
| plan.html | ❌ 未产出（DOM 断言未执行） |
| plan.md | ❌ 未产出 |

## 10. 遇到的问题及处置

| 问题 | 处置 |
|---|---|
| run1/run2/run3 全部 120s 读超时 | 按「修复属实施范畴可重跑」重跑 2 次；第 3 次前做 2 轮诊断确证根因为配置性失败而非偶发，重跑无法成功，停止消耗重跑额度 |
| POI 事实 0 条 | 属 flyai 缺失的预期降级（验收点之一），非问题 |
| curated 层 27 条未被管线消费 | 观察：collect 只查 fact 层，curated 的 parking/restaurant/poi 留待后续里程碑消费，本次不动代码 |

---

# Fix Round 1 — reasoning_effort=low（2026-12-17 控制器裁决后实施）

**结论：BLOCKED（第 4/5 次尝试仍失败）— low 档生效（thinking 8000→6368、content 从空→4856 字符），但编排请求实测 116.7s 贴死 120s timeout，且 8000 token 预算仍被吃满导致 JSON 截断解析失败，确定性失败格局未变。两个常量（HTTP_TIMEOUT / DEFAULT_MAX_TOKENS）需控制器重新裁决。**

## R1.1 代码修复（TDD，已落地并通过回归）

- `llm.py`：供应商配置块新增模块级常量 `REASONING_EFFORT = "low"`（含官方依据注释：M4 thinking 不可关闭 disabled 返回 400，五档 low/medium/high/xhigh/max），请求体新增 `"reasoning_effort": REASONING_EFFORT`；docstring 同步。`HTTP_TIMEOUT=120` 与 `DEFAULT_MAX_TOKENS=8000` 按裁决保持不变。
- `test_llm.py`：`test_chat_posts_contract_and_extracts_content` 补断言 `captured["body"]["reasoning_effort"] == "low"`（TDD：先 RED `KeyError: 'reasoning_effort'` → 改实现 → GREEN）。
- 全量回归：**80 passed 全绿**（stash 验证基线即 80——本次加的是断言而非新测试函数，控制器预期的 81 系记忆偏差，无测试丢失）。

## R1.2 连通性复测（low 档小请求）

`complete_json` 发"含 3 个 key 的 JSON"小请求：**attempt1 一次成功，elapsed=1.3s**，解析结果完全符合 schema（destination=北京/days=2/highlights 恰 4 元素）。对比修复前同路径 107s+空 content，low 档对小任务效果显著。

## R1.3 第 4/5 次尝试记录（重跑上限用尽）

| # | 耗时 | 退出码 | 结果 |
|---|---|---|---|
| run4 | ~150s | 1 | N3 正常（sources 重新存档），N4 首请求 120s read timeout |
| run5 | ~150s | 1 | 同上（第 2 次、也是最后一次重跑额度） |

stderr 事件序列与前三次完全一致（N3 三事件 → n4|精选与编排开始 → read timeout）。

## R1.4 low 档真实编排请求诊断（/tmp/diag_n4_low.py，与管线同路径组装 prompt，timeout=300 直发）

```
prompt_chars=261  prompt_tokens=770
OK elapsed=116.7s http=200 finish=length
usage={"total_tokens": 8770, "prompt_tokens": 770, "completion_tokens": 8000,
       "completion_tokens_details": {"reasoning_tokens": 6368}}
content_len=4856  reasoning_len=22065
parse=FAIL: Expecting ',' delimiter: line 199 (content 在 4856 字符处被 length 截断)
content_head='{\n  "title": "成都出发｜北京冬日古迹与烤鸭之旅", ...'（开头正常，中断于 days 中段）
```

**三个实测结论**：
1. **low 档生效**：reasoning_tokens 8000→6368、content 0→4856 字符（对比 §8 诊断 2）——官方"low 档简单任务 ~50 tokens thinking"不适用于编排复杂任务，实测仍思考 6368 tokens；
2. **116.7s 贴死 120s timeout**：run4/run5 的 read timeout 非偶发，是边缘确定性（±几秒服务器波动即越线）；生成速率 ~68.5 tokens/s；
3. **8000 预算仍不足**：thinking 6368 + tripData 正文（截断处已 4856 字符）>8000 → `finish_reason=length` → JSON 必截断 → 解析必败 → 3 轮重试每轮同格局。

即：**控制器裁决前提"low 档下实测验证，超了再说"中"超了"已实测成立**。low 档单独不足以闭环，`llm.py` 两个常量仍需调整：`DEFAULT_MAX_TOKENS` 8000 → ≥16000（预估总需求 11000-13000 completion tokens：thinking 6368 + 正文 5000-7000）、`HTTP_TIMEOUT` 120 → ≥300（16000 tokens @68.5 tokens/s ≈ 234s）。二者调整后重跑即可走通（N3 已反复验证无障碍）。

## R1.5 N3 复验（run4/run5，与首轮一致）

weather 实查正常（wttr.in 2 天）、flights/hotels/pois/xhs 四维度降级 `[]`、POI 事实 0 条、事件序列 N3→N4 顺序正确——N3 层结论与首轮一致，无回归。

## R1.6 DOM 断言与产物

run4/run5 均死于 N4，plan.html/tripData.json/plan.md 未产出，DOM 断言（`.day-card/.tl-item/.meal-card/.tip-card/.budget-total-amount`）无从取值，同 §5。

## R1.7 消耗说明

本轮新增：2 次冒烟（run4/run5，各死于首请求无 completion 产出）+ 1 次连通性复测（1.3s 小请求）+ 1 次 N4 诊断请求（8000 completion tokens）。诊断均为定位"超了再说"裁决所需数据，TokenPlanPlus 订阅额度边际≈0。

---

# Fix Round 2 — 16k tokens / 300s timeout（2026-12-17 控制器裁决后实施）

**结论：BLOCKED（第 6/7 次尝试）— 16k/300s 常量修复本身已被实测证明生效（超时+截断这一确定性故障层被彻底解决，LLM 首次完整产出 tripData 并进入 lint 校验阶段）；但暴露出下一层问题：第 6 次死于 N4 lint 预算自洽校验（3 轮重试同败，M4 未按 lint 修复指令自洽数值），第 7 次死于 MiniMax Token Plan 用量上限 HTTP 429（外部配额耗尽，非代码问题）。重跑额度 2/2 用尽。**

## R2.1 代码修复（TDD，已落地并通过全量回归）

- `llm.py`：`DEFAULT_MAX_TOKENS` 8000 → **16000**；`HTTP_TIMEOUT` 120 → **300**（控制器裁决值，其余一切不动，`REASONING_EFFORT="low"` 保留）；docstring 中"超时 120s"同步为 300s。
- `test_llm.py`：新增 `test_orchestration_limits` 断言两常量新值（含裁决依据注释：编排总需求预估 11000-13000 completion tokens；16000 @68.5 tok/s ≈ 234s → 300s 留余量）；`test_chat_posts_contract_and_extracts_content` 的 timeout 断言 120 → 300 同步更新。
- TDD 过程：先 RED（`assert 120 == 300` 两处失败）→ 改实现 → 全量回归 **81 passed 全绿**（80 基线 + 新增 1 个测试函数）。

## R2.2 第 6 次尝试（16k/300s 修复后首次冒烟）

| 项 | 值 |
|---|---|
| 耗时 | **472s**（23:30:53 → 23:38:45） |
| 退出码 | 1 |
| 失败点 | N4 校验循环：`共尝试 3 次，tripData 仍未通过校验` |

stderr 事件序列：`n3|开始采集 → n3|POI 事实就绪（0 条）→ n3|采集完成 → n4|精选与编排开始 → pipeline 失败：行程编排失败…`——N3 照常通过，**首次深入到 N4 的 lint 校验阶段**（此前 5 次均死于 HTTP 层）。

最后校验问题全文：

```
[BUDGET_SUM_MISMATCH] budget.transport.subtotal：将 budget.transport.subtotal 改为 items 求和值 0
[BUDGET_SUM_MISMATCH] budget.tickets.subtotal：将 budget.tickets.subtotal 改为 items 求和值 0
[BUDGET_SUM_MISMATCH] budget.total：将 budget.total 改为各分类 subtotal 求和值 0
[BUDGET_SUM_MISMATCH] budget.perPerson：将 budget.perPerson 改为 total ÷ adults = 0
[TICKETS_ACTIVITY_MISMATCH] budget.tickets.items：tickets 一景点一条且与对应 activity cost 同数：调整 budget.tickets.items 使分项合计等于 4,386，并同步 budget.tickets.subtotal
```

**解读**：M4 产出的 tripData 已有实质行程主体（tickets 分项合计 4,386 说明 days/activities 已成型），但 transport/tickets 的 subtotal 与 items 脱节（items 求和为 0 而 subtotal 非零方向不自洽）、tickets.items 为空、total/perPerson 未按规则联动。lint 层给出了明确的数值修复指令，M4 三轮重试均未按指令修到位——属**模型对 lint 规则的遵循质量/编排 prompt 问题**（temperature=1.0 生成抖动放大），不再是常量配置问题。

**M4 编排结论（fix round 2 实测）**：
1. `HTTP_TIMEOUT=300` 生效：472s 运行中无任何 read timeout（对照 run1-5 的 120s 必炸）；
2. `DEFAULT_MAX_TOKENS=16000` 生效：LLM 响应首次可完整解析（对照 content 0→4856 截断），tripData 进入 lint 校验——"thinking 吃满预算 + JSON 必截断"确定性故障层已消除；
3. 16k/300s 是必要非充分条件：通过校验还需 M4 在重试轮内按 lint 指令自洽预算数值，该层成功率待配额恢复后实测。

## R2.3 第 7 次尝试（重跑额度 1/1）

| 项 | 值 |
|---|---|
| 耗时 | **227s**（23:39:17 → 23:43:04） |
| 退出码 | 1 |
| 失败点 | N4 请求 HTTP 429（Token Plan 用量上限） |

429 响应全文：

```
{"type":"error","error":{"type":"rate_limit_error","message":"已达到 Token Plan 用量上限：请升级 Token Plan 套餐或购买积分补充用量。 (2056)","http_code":"429"},"request_id":"07733608d30e25e939c4486dc1a61ebd"}
```

N3 照常通过（sources 重新存档），N4 进行约 209s（≈1 个大请求量级）后 429——**外部配额耗尽，非代码问题**。7 次冒烟 + 3 次诊断的 8k-16k 级大请求累计消耗触顶；重跑额度用尽，等待额度恢复/升级前无法继续实测。

## R2.4 N3 复验（第 6/7 次，与历次一致）

weather 实查（wttr.in 正常返回）、flights/hotels/pois/xhs 四维度降级 `[]`、POI 事实 0 条、事件序列 N3→N4 顺序正确——N3 六次运行零失败，无回归。

## R2.5 产物与 DOM 断言

第 6/7 次均死于 N4：`tripData.json / plan.html / plan.md` 未产出；DOM 断言（`.day-card/.tl-item/.meal-card/.tip-card/.budget-total-amount`）、dayLabel D0/D1、预算三数自洽、md 六节、html>50KB、`report.passed=True` 均无从取值。sources 五件套由第 7 次 N3 重新存档（weather 135B 实查、其余 `[]`）。

## R2.6 最终验收结论

**M1 冒烟仍未闭环（BLOCKED），但故障层已下移一层**：

| 层 | 状态 |
|---|---|
| N3 采集（含全部降级路径） | ✅ 6 次运行反复验证无障碍 |
| N4 HTTP 层（超时/截断） | ✅ 16k/300s 修复实测生效（第 6 次 472s 无超时、content 完整解析） |
| N4 校验层（lint 数值自洽） | ❌ 第 6 次新暴露：M4 3 轮未按 lint 指令修复预算自洽——需新一轮裁决（方向：N4 重试 prompt 中强化 lint 修复指令的优先级/注入 lint 错误上下文，属 plan.py 范畴） |
| 外部配额 | ❌ MiniMax Token Plan 用量上限（2056），需升级套餐/购积分/等待刷新后复测 |

**遗留两个独立阻塞**：①N4 编排质量（lint 自洽通过率）——代码层问题，需控制器裁决修复方向；②Token Plan 额度——外部资源，需用户干预。二者解决后重跑冒烟即可完成 M1 验收（N3 与 HTTP 层已稳定，预期只需解决 lint 通过率）。

## R2.7 消耗说明

本轮新增：2 次冒烟 + 0 次诊断脚本。第 6 次按 3 轮 × ≤2 请求推算产生 2-6 个 16k 上限大请求（实际 completion 以 thinking ~6368 + 正文 ~5000-7000 计，单请求 ~11000-13000 tokens）；第 7 次 ≥1 个大请求后 429。本轮粗估消耗 40k-90k completion tokens——**第 7 次的 429 表明订阅总额度已触顶**（7 次冒烟 + 3 次诊断的累计效应），后续复测前必须先解决额度。

---

# Fix Round 4 — 切换 MiniMax-M3.1-Flash（2026-12-18 额度恢复后实施）

**结论：BLOCKED（第 8/9 次尝试，重跑额度用尽）— 模型切换本身成功且收益巨大（编排请求 472s → 27s 量级，预算三数自算自洽、零 LLM 重试），但 M3.1-Flash 对 tripData schema 的遵循度系统性弱于 M4：两次运行两种不同的形态偏移，第 8 次崩在 markdown 渲染（顶层 weather=list），第 9 次管线跑通 exit=0 但产物验收不过（页面 JS 崩 + 预算/天气/住宿三类内容静默残缺 + html<50KB）。属模型 schema 行为差异，非管线回归。**

## R4.1 代码改动（TDD，已落地，95 passed 全绿）

- `llm.py`：`DEFAULT_MODEL "MiniMax-M4" → "MiniMax-M3.1-Flash"`（仅此一个常量；REASONING_EFFORT="low"/16000/300s 全部不动——M3.1-Flash 同为 always-thinks 但支持 reasoning_effort 调节，OpenAI 兼容端点/max_completion_tokens/Bearer 认证与 M4 完全一致）。
- `test_llm.py`：`test_chat_posts_contract_and_extracts_content` 的 model 断言同步改为 `"MiniMax-M3.1-Flash"`。
- TDD 过程：先 RED（`assert 'MiniMax-M4' == 'MiniMax-M3.1-Flash'` 失败）→ 改常量 → 全量回归 **95 passed 全绿**（fix round 3 后 82 基线 + 其它后续新增测试，与控制器预期一致）。

## R4.2 第 8 次尝试（M3.1-Flash 首次冒烟）

| 项 | 值 |
|---|---|
| 耗时 | **17s** |
| 退出码 | 1 |
| 通过层 | N3 ✓ → N4 ✓（**LLM 编排首次一次通过、零重试**） |
| 失败点 | N5 `render_markdown`：`pipeline 失败：'list' object has no attribute 'get'` |

事件序列：`n3|开始采集 → n3|POI 事实就绪（0 条）→ n3|采集完成 → n4|精选与编排开始 → n4|行程编排完成 → n5|渲染与验收开始 → pipeline 失败：…`——plan.html 已产出，死于其后的 plan.md 渲染。

## R4.3 崩溃点定位（/tmp/diag_r4_md_crash.py，零 LLM 消耗）

`generate.render` 是模板替换式（tripData 整体 JSON 内嵌 HTML，只读顶层标量），html 成功；`render_markdown` 逐元素 `.get()`。从 plan.html 内嵌 `{{TRIP_DATA_JSON}}` 提取第 8 次真实 tripData 复现：

```
File ".../render/markdown.py", line 40, in render_markdown
    lines.append("- 概况：%s" % w.get("summary", ""))
AttributeError: 'list' object has no attribute 'get'
```

第 8 次 tripData 顶层形态：`weather` 为 **list**（逐日数组 `[{date, icon, condition, temperatureC}, …]`），`dateRange`/`travelers` 为 dict，其余（days/hotels/budget/meal）形态正常。markdown 渲染器假定 weather 为 dict（`{summary, avgHigh, avgLow, rainfall, clothing, tips}`）→ line 38 `or {}` 对非空 list 不兜底 → line 40 崩。

**校验缺口链（为何没被拦住）**：`plan.py` 结构门对 weather 只查存在性不查类型（注释明示"类型问题留给 validate_trip"）；`validate.py` 只查 `days[].weather.icon` 枚举、不覆盖顶层 weather 形态——两头放行漏到渲染层。

## R4.4 第 9 次尝试（重跑额度 1/1）

| 项 | 值 |
|---|---|
| 耗时 | **27s** |
| 退出码 | 0（管线全程跑通） |
| verify | **passed=False** |

事件序列完整：`n3×3 → n4×2 → n5|渲染与验收开始 → n5|渲染与验收完成 → pipeline 完成：…plan.html | …plan.md | verify.passed=False`。五件套产出，但验收未过（详见 R4.5）。

## R4.5 产物核验矩阵（brief Step 4 全项）

| 核验项 | 结果 | 证据 |
|---|---|---|
| 五件套齐全（tripData/plan.html/plan.md/sources×5） | ✅ | runs/beijing-2d/ 全部在盘 |
| tripData dayLabel D0/D1 | ✅ | D0=12/26 抵达日、D1=12/27，序号正确 |
| weather.icon 合法 | ✅ | days[].weather.icon 与 weather.periods[].icon 均 `cloudy` ∈ 枚举 |
| 预算三数自洽（tripData 内） | ✅ | 交通 2700+住宿 900+门票 34+餐饮 580=total 4214=perPerson 2107×2；页面 DOM `¥4,214` 一致 |
| tickets 一景点一条 | ✅ | 天坛 34 元（与 activity cost 同数）+前门街区 0 元各一条 |
| plan.md 六节 | ⚠️❌ | 六节标题齐全，但内容残缺：天气节五字段全空、预算表分类明细全空（仅总计行）、住宿行四个字段空、概览日期/出行输出 dict repr |
| plan.html >50KB | ❌ | **42441 bytes** |
| verify report.passed=True | ❌ | **False**：console 1 错误 + tips DOM 0 |
| 可靠度标注 | ✅ | tripData 内价格普遍带 `≈` 与"以实际…为准"标注，与估算降级场景一致 |

DOM 断言值（verify_page 重跑取数）：

| 断言 | 期望 | 实测 | 判定 |
|---|---|---|---|
| `.day-card` | 2 | 2 | ✓ |
| `.tl-item` | 12 | 12 | ✓ |
| `.meal-card` | 3 | 3 | ✓ |
| `.tip-card` | 8 | **0** | ✗ |
| `.budget-total-amount` | ¥4214 | ¥4,214（数值容差内） | ✓ |
| console errors | 0 | **1**：`Cannot read properties of undefined (reading 'split')` | ✗ |

## R4.6 第 9 次 tripData 的 schema 偏移证据（对照管线约定）

第 9 次 LLM 输出内容质量好（行程合理、预算自算自洽、零重试），但**形态系统性偏离 prompt 约定**，且与第 8 次偏移方式不同（非确定性单点，是 schema 约束力弱）：

| 字段 | 管线约定（prompt/markdown/模板） | M3.1-Flash 实际输出 | 后果 |
|---|---|---|---|
| 顶层 weather | dict：`{summary, avgHigh, avgLow, rainfall, clothing, tips}` | 第 8 次 list（逐日数组）/ 第 9 次 dict 但嵌套 `{location, periods[]}` 无约定字段 | 第 8 次崩渲染；第 9 次 md 天气节全空 |
| budget | dict 五分类：`{transport, accommodation, food, tickets, other}` 各含 `{items[], subtotal}` | `{currency, categories[], total, perPerson, limit, remaining}` | normalize 重算空转（侥幸自洽）；md 预算分类明细全空；页面预算明细区不渲染 |
| dateRange / travelers | 字符串 | dict（`{startDate, endDate}` / `{total, description}`） | 页面 JS `.split` 崩（console error），tips 渲染中断（DOM 0/8），html<50KB |
| hotels[] 元素 | `area/pricePerNight/highlights/rating` | `location/checkInDate/checkOutDate/cost` | md 住宿行字段全空 |
| meal.recommended | 推荐菜名字符串 | 布尔 `true` | md 显示 `推荐：True` |

**页面 JS 崩溃传导**：模板 JS 对 dateRange（字符串约定）调 `.split()` 读到 dict→undefined 抛错，渲染流程中断在 tips 区之前——故 `.tip-card` 0 个、html 42KB<50KB，而 days/acts/meals/budget-total 在崩溃点之前已渲染正常。

## R4.7 与 M4 run6 对比及最终验收结论

| 维度 | M4 run6（fix round 2） | M3.1-Flash run9（本次） |
|---|---|---|
| 编排耗时 | 472s（含 3 轮 lint 重试） | **27s 全管线（零重试）** |
| schema 形态 | 与管线约定高度对齐 | **系统性偏移**（见 R4.6 五项） |
| 预算数值 | 不自洽（lint 3 轮同败） | **自算自洽**（normalize 空转、零重试） |
| verify | 未到达 | passed=False（console 崩 + tips 0） |

**M1 验收结论（对照 plan §14）：未通过。**
1. **端到端**：管线 exit=0、五件套齐全 ✅，但 verify.passed=False ❌；
2. **成果质量**：行程主体（每日行程/贴士/DOM 日程卡/预算总计）质量好 ✅，天气节/住宿/预算明细/贴士卡片四类内容残缺 ❌，html<50KB ❌；
3. **文字版同源**：plan.md 与 tripData 同 dict 生成 ✅，但同样继承 schema 偏移残缺 ❌；
4. **知识库命中**：POI 事实 0 条（首次无缓存 + search_poi 不可用），curated 层不被管线消费——与历次一致，维持备查。

**阻塞定性**：M3.1-Flash 的 schema 遵循力不足以直接替换 M4 通过现有校验链。修复方向属管线/编排裁决范畴（不在本回合白名单内），候选：①plan.py prompt 中内嵌 tripData JSON Schema 强约束 + few-shot；②validate_trip/结构门补顶层 weather/dateRange/travelers/budget 形态校验（把偏移拦进 LLM 重试而非漏到渲染）；③渲染层防御（markdown/weather 等字段按形态自适应）。回退选项：恢复 DEFAULT_MODEL="MiniMax-M4"（配置一行，额度已恢复，配合 fix round 3 normalize 前置，run6 的预算失败面已被消解，M4 路径预期可达 verify.passed=True）。

## R4.8 消耗说明

本轮新增：2 次冒烟（第 8 次 17s 死于渲染层、第 9 次 27s 全程）+ 2 个零 LLM 诊断脚本（从 plan.html 内嵌 JSON 复现 markdown 崩溃点；重跑 verify_page 取 DOM 断言）+ 1 次 N3 复用。第 8 次 1 个编排请求、第 9 次 1 个编排请求，均一次成功零重试——M3.1-Flash 单次编排消耗显著低于 M4（无 thinking 重试放大）。失败样本 plan.html 已存 /tmp/smoke_r4_fail1_plan.html 备查，诊断脚本均在 /tmp 未触碰项目文件。

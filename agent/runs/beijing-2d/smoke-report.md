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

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

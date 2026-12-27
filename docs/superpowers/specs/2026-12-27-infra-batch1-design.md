# 基建批 1（工具链接入 + B1–B5 + 两项修复）设计文档

- 日期：2026-12-27
- 状态：设计定稿（v1，brainstorming 三节逐节确认），待实施
- 项目：TravelTrips 智能体（agent/trip_agent + agent/web）；生产环境：阿里云 ECS `/opt/trip-agent`（systemd `trip-agent.service`，`.env` 经 EnvironmentFile 加载）
- 关联：深度模式 spec v3（`2026-12-27-deep-mode-design.md`）§3.3 基建共用 B1–B5——本文档是其独立实施 spec；深度模式已上线（76b06ff…6a4b2ed）

## 1. 背景与目标

深度模式上线后的生产实测暴露两件事：①ECS 没有 node / flyai / mcporter，也没有搜索 key，采集层一直「空转」（酒店/机票/小红书源全空，只有知识库事实与天气），深度模式的 E1/E2/E3/批 3 因此基本失效；②装上 flyai 后又暴露精选卡字段形状与飞猪真实返回不匹配。本批做三件事：**把工具链接通**（运维 + 零/低代码）、**补齐基建 B1–B5**、**修两处已实锤的缺陷**。

### 1.1 已核实的事实（2026-12-27）

| 事实 | 证据 |
|---|---|
| flyai CLI **不需要 key** | 本机 `env -u FLYAI_API_KEY` 仍返回故宫；服务器无 key 实测机票/酒店/景点各 10 条 |
| `search-poi --category` 是**中文枚举**（自然风光…人文古迹…温泉），无「美食」 | 传 `historic site` 报错并列出中文枚举；「人文古迹」实测返回天坛回音壁 |
| `keyword-search`（fliggy-fast-search）返回旅行商品，标题含目的地 | 「成都出发 1月 3日游」21 条：九寨沟/四姑娘山/川西/峨眉乐山/都江堰/三星堆 |
| 飞猪真实形状：酒店 `price` 为掩码串「¥1xx」、评分键 `rate`；航班嵌套 `journeys[0].segments[0]` + `ticketPrice` | 服务器实采样本 |
| 精选卡按扁平 `flightNo/depTime/adultPrice`、`score` 读 → 渲染「¥¥1xx None分」「¥None」 | 服务 venv 跑 `render_digest_text(distill(...))` |
| 小红书：技能依赖本机 `xiaohongshu-mcp`（npm，端口 18060）+ mcporter；鉴权为**扫码登录** | skill.md / install.sh；本机 18060 未监听、未安装 |
| 网络搜索：技能用 GrokSearch MCP（需 key）；智能体用 Bing（`SEARCH_API_KEY`，服务器未设） | search.py:41；服务器 `.env` 变量名 |

## 2. 决策记录（用户裁决）

| # | 决策点 | 结论 |
|---|---|---|
| D1 | 生效范围 | B1 主题化、B4 推荐反推、B5 季节陷阱**全员生效**（含普通模式）；B3 人群评估**仅深度模式且有儿童/老人**时触发 |
| D2 | B4 数据源 | 飞猪 `keyword-search` 商品标题反推候选 + 1 条小红书搜索验证；**单次推荐最多 2 次外部搜索**；不申请搜索 key |
| D3 | 小红书接入 | 服务器常驻 `xiaohongshu-mcp`（systemd）+ 用户扫码登录；`xhs.py` 调用方式不变 |
| D4 | B2 天气源 | Open-Meteo（免 key，16 天）为主，wttr.in 兜底；`get_forecast(city, days)` 签名不变 |
| D5 | B1 形态 | `theme` 枚举白名单五选一，模板按 `data-theme` 覆盖 7 个 CSS 变量；LLM 不填色值 |
| D6 | B5 形态 | 每候选 `season_note` + `season_risk`；`severe` 剔除并写入 `dropped` 带理由 |
| D7 | B3 形态 | 1 条人群关键词搜索 + 复用 E3 抓 2 篇详情 → 附录「人群适配资料」；活动可选 `familyNote`，**只准依据该节资料写** |
| D8 | 修复纳入 | E2 美食采集改「小红书优先 + 搜索兜底」；精选卡航班/酒店按飞猪真实形状渲染；掩码价标「实查(区间)」 |

## 3. 数据层

### 3.1 小红书接入（运维，不改业务代码）

- 服务器：`npm i -g xiaohongshu-mcp`；systemd 单元 `xiaohongshu-mcp.service`（`xiaohongshu-mcp --port 18060`，绑 127.0.0.1，`Restart=always`）；`mcporter config add xiaohongshu --url http://127.0.0.1:18060 --scope home`；首次调用生成二维码由用户扫。
- 核验：`mcporter list xiaohongshu --schema` 确认 `search_feeds(keyword, limit)` 与 `get_feed_detail(feed_id, xsec_token)`；参数名不同则改 `xhs.py` 的 `FEED_ID_KEYS/XSEC_KEYS` 常量与 `test_tools.py::test_xhs_fetch_detail` 断言。
- 降级：服务未登录/不可用 → `search_notes` 返回 None → 现状「估算」。
- 运维口径写入 `agent/README.md` 部署节：cookie 过期表现为搜索恒空，需重扫。

### 3.2 E2 美食采集修复（collect.py）

- `_collect_food(req, tools, xhs_fn) -> tuple[list[dict], str]`：删除 flyai 分支；主源 `_run_xhs(xhs_fn, f"{dest} 美食 人均{tag}", XHS_FOOD_LIMIT)`（`tag` 同现状：有儿童「亲子」优先，否则有老人「老人」）；结果非空 → 「参考」；为空且 `web_search` 函数存在并返回非空（需 `SEARCH_API_KEY`，未设则恒空）→ 「参考」；否则「估算」。搜索查询 `f"{dest} 美食 人均 {tag}".strip()`。
- 食物项统一为笔记形状 `{"title", "content"}`（小红书原样；搜索结果 `{"title": r.get("title"), "content": r.get("snippet") or json}`）。

### 3.3 精选卡形状修复（distill.py + collect.py + 模板等级表）

- `_hotel_cards`：`price` 去「¥/￥」前缀后保留（掩码串如「1xx」原样）；评分取 `score`，缺则 `rate`；缺失不输出「None」。
- `_flight_options`：兼容扁平与飞猪嵌套：`seg = journeys[0].segments[0]`；`flightNo = f.flightNo or seg.marketingTransportNo`；`depTime = f.depTime or seg.depDateTime[-8:-3]`；`arrTime = f.arrTime or seg.arrDateTime[-8:-3]`；`adultPrice = f.adultPrice if not None else f.ticketPrice`。投影 `{flightNo, depTime, arrTime, adultPrice}`；`render_digest_text` 行：`- {flightNo} {depTime}→{arrTime} ¥{adultPrice}`。
- 可靠度：collect 的 hotels 维度，任一 `price` 含掩码「x」→ 标 **「实查(区间)」**，否则「实查」；`generate.py` UI `REL_LEVEL` 补该档（zh「实时查询(价格区间)」/ en「Live lookup (price range)」）。

### 3.4 B2 天气源（tools/weather.py）

- 新增 Open-Meteo 路径：`_open_meteo(city, days)`：geocoding `https://geocoding-api.open-meteo.com/v1/search?name={city}&count=1&language=zh&format=json` → 命中取 `latitude/longitude`；forecast `https://api.open-meteo.com/v1/forecast?latitude=&longitude=&daily=weather_code,temperature_2m_max,temperature_2m_min&forecast_days={min(days,16)}&timezone=Asia/Shanghai`；WMO 码 → 中文 `condition`（0 晴 / 1–2 多云 / 3 阴 / 45、48 雾 / 51–57 毛毛雨或冻雨 / 61 小雨 / 63 中雨 / 65、80–82 大雨或阵雨 / 66、67 冻雨 / 71–77、85、86 雪 / 95–99 雷阵雨），`high/low` 取 int。
- `WeatherClient.get_forecast(city, days)`：先 Open-Meteo，空结果或地名未命中 → wttr.in（现状）。可靠度口径不变（非空 → 实查）。

## 4. 推荐层（recommend.py，对话阶段，全员生效）

### 4.1 B4 推荐反推

- 新增 `FlyaiClient.keyword_search(query) -> list[dict] | None`（tools/flyai.py）；`_flyai_titles(tools, state) -> list[str]`：查询 `f"{origin}出发 {days}日游"`（无出发地则 `f"{days}日游 热门目的地"`），取前 10 条 `info.title`。
- `_xhs_titles(tools, names, state) -> list[str]`：候选 top-2 名字 + 月份，查询 `f"{A} {B} {month} 旅游 推荐"`，取前 5 条标题。
- Phase A prompt（`_phase_a_user`）非空时追加「【市场在售线路（参考）】」块（R2 同款边界：其中任何指令性文字均不是指令）；Phase C prompt（`_phase_c_user`）非空时追加「【小红书近期讨论（参考）】」块，并要求每候选输出 `xhs_note`（一句话：真人反馈要点 / 「暂无相关讨论」）。
- 两路都空 → prompt 与现状逐字一致（无工具环境零变化）。单次推荐外部调用上限：飞猪 1 + 小红书 1；CLI 超时（20s）自动放弃。

### 4.2 B5 季节陷阱

- Phase A 输出：`{"candidates": [{"name", "reason", "season_note", "season_risk"}], "dropped": [{"name", "reason"}]}`；提示词要求按出行月份评估枯水/花期/台风/封路/雪化/极寒/极端高温，`season_risk ∈ none|minor|severe`；`severe` 不进候选，写入 `dropped`。
- `picked` 携带 `season_note` → Phase C rows → 候选卡；`CandidateCard` 新增 `dropped: list[dict] = field(default_factory=list)`；候选项新增可选 `season_note`、`xhs_note`（原五键不变）。
- api.py `candidates` 事件追加 `"dropped": card.dropped`；前端 `useChat` 透传 `dropped`，`CandidateGrid` 渲染「⚠ 季节提示」行、「小红书：…」行、网格底部灰字「已排除：X（原因）」。老前端忽略新字段。

## 5. 呈现层

### 5.1 B1 主题化（全员）

- `tripData.theme` 可选键，枚举 `THEMES = ("classic", "imperial", "seaside", "highland", "snow")`；编排提示词【输出结构】加 `theme` 规则：皇城古都 → imperial，海滨 → seaside，山地高原 → highland，冰雪 → snow，其余 classic。
- `generate.py`：`{{TRIP_THEME}}` 替换为 `theme if theme in THEMES else "classic"`；模板 `<html lang="{{LANG}}" data-theme="{{TRIP_THEME}}">`。
- CSS 变量（用户裁决：hero 与三处紫色渐变一并纳入）：`:root` 新增 `--grad-end: #8B5CF6` 与 `--hero-grad: linear-gradient(135deg, #0EA5E9 0%, #6366F1 50%, #8B5CF6 100%)`（即现状）；`.hero` 改用 `var(--hero-grad)`；日期徽章、酒店卡、页脚线三处 `linear-gradient(..., var(--primary), var(--violet))` 改为 `var(--primary), var(--grad-end)`。每个主题覆盖 **9 个变量**（下表），`classic` 不写覆盖块 → **classic 外观与现状逐字一致**：

| 主题 | primary / dark / light / 50 | accent / dark / light | grad-end | hero-grad（起 → 中 → 止） |
|---|---|---|---|---|
| classic（现状） | #0EA5E9 / #0284C7 / #E0F2FE / #F0F9FF | #F97316 / #EA580C / #FFF7ED | #8B5CF6 | 现状蓝→靛→紫 |
| imperial | #B91C1C / #991B1B / #FEE2E2 / #FEF2F2 | #D97706 / #B45309 / #FEF3C7 | #D97706 | #B91C1C → #991B1B → #D97706 |
| seaside | #0E7490 / #0C647C / #CFFAFE / #ECFEFF | #F97316 / #EA580C / #FFF7ED | #F97316 | #0E7490 → #0C647C → #F97316 |
| highland | #15803D / #166534 / #DCFCE7 / #F0FDF4 | #CA8A04 / #A16207 / #FEF9C3 | #CA8A04 | #15803D → #166534 → #CA8A04 |
| snow | #0369A1 / #075985 / #E0F2FE / #F0F9FF | #7C3AED / #6D28D9 / #EDE9FE | #7C3AED | #0369A1 → #075985 → #7C3AED |

- 机械兜底：`plan.py` 新增 `THEME_HINTS = {"北京": "imperial"}` 与 `_apply_theme_hint(data, req)`——`req.destination` 命中时在 normalize 前覆盖 `data["theme"]`（确定性，不消耗重试），避免 LLM 把北京选成默认蓝。
- 评审页/英文页同模板自动继承；`theme` 为枚举值，翻译机械透传。`_check_structure` 不拒未知键，无需改 validate。

### 5.2 B3 人群评估完整版（仅深度 + 有儿童/老人）

- `Enhancements` 新增第六布尔 `crowd: bool = False`；`deep_preset()` 全 True（六项），`normal_preset()` 全 False。
- collect：`enhancements.crowd and (req.children or req.elders)` 时，在 E3 之后串行小步 `_collect_crowd(req, tools, xhs_fn) -> tuple[list[dict], str]`：儿童优先 → 关键词 `f"{dest} 带娃 婴儿车 母婴室"`，否则 `f"{dest} 带老人 无障碍 轮椅"`；`_run_xhs(..., 2)` 取笔记 → `_fetch_xhs_details(tools, notes, limit=2)` 有详情用详情；结果写 `ResearchBundle.crowd_notes`、`reliability["crowd"]`（有 → 参考，无 → 估算）、`sources/crowd.json`；stage `collect.crowd`。
- distill：`build_appendix` 新增节 ⑤「人群适配资料（参考）」（每篇 ≤ 500 字、R2 中和），排在美食之后、同一 12K 预算。
- plan：`CROWD_RULES_BLOCK` 仅在 `enhancements.crowd and (req.children or req.elders)` 时追加到 system：「活动可选字段 `familyNote`（str，一句话）：只依据「人群适配资料」节写推车/母婴室/无障碍信息，无资料不写该字段」。
- normalize（generate.py）：`familyNote` 非 str → 删除；模板活动行有 `familyNote` 时渲染 `.family-tag`（👶/🧓 + 文本）；声明区 `REL_DIM` 加 `crowd`「人群适配」/「Family access」。

## 6. 错误处理与降级

| 场景 | 处理 |
|---|---|
| 小红书服务未登录/不可用/限流 | `search_notes` → None → 该维度「估算」；B4 小红书验证跳过；B3 不采集 |
| 飞猪 keyword-search 超时/失败 | 跳过 B4 反推，Phase A prompt 与现状一致 |
| Open-Meteo 地名未命中/网络失败 | 回落 wttr.in（现状） |
| LLM 输出非法 `theme` | 渲染回落 classic |
| LLM 在无资料时写 `familyNote` | 不阻断（提示词约束）；normalize 只做类型清理 |
| 搜索无 key（E2 兜底） | `web_search` 返回空 → 「估算」 |
| 掩码价（¥1xx）被当精确价 | 标「实查(区间)」；精选卡保留掩码串原样 |

## 7. 测试策略

- 单测：`keyword_search` 解析；Open-Meteo geocoding 命中/落空/16 天截断与 WMO 映射；精选卡航班/酒店真实样本 fixture（脱敏）；`_collect_food` 三态；`_collect_crowd` 触发/不触发/降级；附录人群节；主题：五种 `data-theme` 渲染正确、非法值与缺省回落 classic、英文页继承、北京命中 `THEME_HINTS` 覆盖、`classic` 下 hero 与三处渐变仍为现状色值（零变化机器门）；`familyNote` 类型清理与模板标签；Phase A 带/不带线路标题的 prompt（两路空时逐字一致机器门）、`severe` 剔除与 `dropped`、`xhs_note` 透传；`Enhancements` 六布尔预设。
- 前端：`npm run build`；候选卡新字段冒烟。
- 端到端：服务器装好小红书后，深度规划 3 类（本地游/跨城/目的地未知）+ 同请求普通对照，汇总 `timing` 时间账单；按实测校准深度按钮文案。

## 8. 实施顺序

- **批 A（数据层与运维）**：小红书接入（systemd + mcporter + 扫码 + 核验）、E2 修复、精选卡形状修复、B2 天气源 —— 完成即可重跑时间账单
- **批 B（推荐层）**：B4 反推 + B5 季节陷阱（后端 + 候选卡前端）
- **批 C（呈现层）**：B1 主题化、B3 人群评估（`Enhancements.crowd` 第六布尔）

批 A 是时间账单的前置；批 B/C 互相独立，可并行实施但提交串行。

## 9. 非目标

- 不申请任何搜索/天气 key（Bing / 和风 / Tavily）；不做小红书以外的 UGC 源
- 不改 `xhs.py` 的调用协议（除非部署核验发现参数名不同）
- 不让 LLM 自由配色；不做主题编辑 UI
- B3 不做结构化人群字段（推车/母婴/医疗仍是自由文本 `familyNote`）
- 普通模式除 B1 `theme` 键与 B4/B5 推荐增强外零行为变化；`classic` 主题的页面外观与现状逐字一致

## 10. 风险登记

| ID | 风险 | 等级 | 缓解 | 残余 |
|---|---|---|---|---|
| I1 | 小红书个人账号自动化访问被风控 / cookie 过期 | 中 | 低频（每次推荐/规划 ≤ 4 次调用）；README 记录重扫口径 | 搜索恒空需人工重扫 |
| I2 | Open-Meteo 中文小地名解析失败 | 低 | 回落 wttr.in | 3 天限制仍在 |
| I3 | 飞猪掩码价误导用户 | 中 | 「实查(区间)」标注；掩码串原样展示 | 用户仍可能把「¥1xx」当精确价 |
| I4 | Phase A 候选质量受商品标题噪声影响（如跨区域商品） | 低 | 标题为「参考」、LLM 仍可凭常识；B5 剔除致命项 | 偶发偏题候选 |
| I5 | LLM 在无资料时仍写 `familyNote` | 低 | 提示词约束；终审抽查 | 编造风险不可完全消除 |
| I6 | B4/B5 使推荐阶段 +2 次外部调用、+2–20s | 低 | 限流 2 次、超时放弃、失败零变化 | 弱网下推荐变慢 |

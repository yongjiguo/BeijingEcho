# tour-operator — 外宾地接行程与报价技能 · 设计文档（Spec）

- 日期：2026-12-12
- 状态：待用户审阅
- 技能名：**tour-operator**（已定稿）；安装目录：`~/.agents/skills/tour-operator/`
- 来源：由 travel-planner（tianxingyang/skills-travel-planner，含 2026-12-12 本地补丁）复制改造而来，之后独立演进，不随 travel-planner 官方更新变化

## 1. 目标与成功标准

**目标**：为面向外国游客的北京地接 / 陪游 tour operator 提供一个技能。每接一单，用一份数据生成两份单文件 HTML：①给客人看的英文行程与报价页；②给自己看的中文成本利润表。阶梯价、利润、美元换算全部由脚本确定性计算。

**成功标准**：
1. 一份 `tourData.json` 执行一条命令，生成客人版（英文）与内部成本表（中文）两份页面，离线可打开
2. 客人版页面不含任何成本、加成、利润信息：`--check` 泄露扫描通过，人工查看网页源码也看不到相关字段
3. 阶梯价、利润、美元换算全部由脚本计算，`test_generate.py` 全部通过
4. 任何数据修改后执行「重新生成 → `--check`」均通过
5. 用一单真实询盘完整跑通：问询 → 行程 → 成本 → 定价 → 两份页面 → 浏览器验收

## 2. 使用者与读者

- **操作者**：tour operator 本人（通过对话驱动技能）
- **读者 A**：外国客人，只看英文客人版页面
- **读者 B**：operator 自己，看中文内部成本表
- **典型场景**：客人询盘（日期、人数、兴趣）→ 规划行程 → 录入成本 → 定价 → 把客人版页面发给客人

## 3. 已确认的业务决策

| 议题 | 决策 |
|---|---|
| 报价模式 | 两种都支持，每单选一种：`package`（打包价 + 可选项）/ `itemized`（服务费 + 代付实报实销） |
| 计价单位 | 人数阶梯价（每人单价随人数档位变化） |
| operator 承担的成本 | 用车类（停车费、行程内打车费，以及油费 / 过路费 / 包车费，如有）+ 自己作为陪游的门票 |
| 客人门票 | operator 先垫付，之后向客人收回（打包进报价或按原价单列，取决于报价模式） |
| 暂不计入 | 客人餐费、保险、自己的人工日薪、平台佣金 |
| 币种 | 人民币为主，括注美元；汇率可配置 |
| 与 travel-planner 的关系 | 复制成独立技能 |

## 4. 技能结构

```
tour-operator/
├── SKILL.md                    ← 工作流说明（frontmatter 仅 name + description）
├── scripts/
│   ├── generate.py             ← 一份数据 → 客人版 + 内部版；含 --check 校验
│   └── test_generate.py        ← 计算与校验的自动化测试（unittest）
├── assets/
│   ├── guest-template.html     ← 客人版页面模板（英文）
│   └── cost-template.html      ← 内部成本表模板（中文）
└── references/
    ├── data-schema.md          ← tourData 字段说明
    └── operator-profile.json   ← 默认参数：品牌、汇率、档位、加成、条款
```

- 运行环境：Python 3.11，仅标准库，无第三方依赖
- `SKILL.md` 控制在 500 行以内；字段细节放 `references/data-schema.md`
- **触发**：description 写明「tour operator 给外国客人出行程和报价」，触发词包括：给客人做行程、外宾报价、报价单、这单成本多少、利润、tour quote、guest itinerary。并与 travel-planner（客人自己自由行）、beijing-trip（个人北京行程）明确区分；点名「用 tour-operator」最稳

## 5. 工作流（SKILL.md）

| 步骤 | 做什么 |
|---|---|
| 1. 接单问询 | 收集日期、人数、到离信息、兴趣 / 必去、酒店位置、报价模式；已给出的不再问 |
| 2. 调研编排行程 | 沿用 travel-planner：天气预报、门票实查价（FlyAI，失败降级联网搜索）、闭馆与放票规则、餐饮推荐、地理聚类编排；operator 已给路线时只补细节（开放时间、门票、路程） |
| 3. 录入成本项 | 停车费、行程内打车费、自己的门票；每项标注来源（verified 实查 / reference 参考 / estimate 估算） |
| 4. 计算阶梯建议价 | 脚本按「成本 ×（1 + 加成）」给出各档建议价；operator 可手动改价，脚本重算利润 |
| 5. 生成两份页面 | `generate.py tourData.json`（默认输出到数据文件所在目录，可用 `--out` 指定） |
| 6. 校验 | `generate.py --check tourData.json` + 浏览器验收 |
| 7. 交付 | 打开内部成本表供核对；说明数据可靠度；客人版可直接发文件 |

- **首次使用**：先核对 `operator-profile.json`（品牌名、联系方式、汇率、档位、加成），未填品牌名时生成要告警
- **继承 travel-planner**：天气、门票实查、行程编排原则、D0 起编号、合计由脚本求和、`--check`、渲染验收清单、英文页翻译约定（地名用通行英文名，餐厅 / 酒店名后保留中文）、改数据必须「重新生成 → check」
- **砍掉**：目的地推荐流程、机票搜索、国际大交通衔接验证
- **改动**：客人页不再每次让 ui-ux-pro-max 定制设计，改为固定模板渲染（理由见 §8.4）
- **备注分流**：活动的 `note` 与顶层 `tips` 客人可见；成本提示、采购渠道、备选方案等内部备注必须写进活动的 `internalNote`，只出现在内部成本表

## 6. 数据模型

### 6.1 tourData.json（每单一份，唯一数据源）

行程部分沿用 travel-planner 的 tripData（`title`、`dateRange`、`travelers`、`generationDate`、`weather`、`days`、`hotels`、`tips`），差异如下：

- 顶层新增 `pax`：本单实际客人数
- 顶层新增 `slug`：用于输出文件名（小写字母、数字、连字符）；缺省取数据文件所在目录的目录名
- 活动新增 `ticket: { price, source }`：该景点客人门票单价（每人）与价格来源；不再使用 travel-planner 的活动 `cost` 标签
- 活动新增 `internalNote`：仅内部可见的备注
- `adults` 与 `budget` 块移除，由 `pax` 与 `operator` 块取代
- `hotels` 可选：为空时客人页不显示住宿版块
- 餐费一律自理，不计入报价（第一版）
- **语言分流**：客人可见字段一律英文（`title`、`dateRange`、`travelers`、`weather`、`days` 下的主题与活动、`meal`、`hotels`、`tips`、`inclusions`、`exclusions`、`addOns.name`）；内部字段用中文（`internalNote`、`costs` 各项的 `name`）

`operator` 块：

```json
"operator": {
  "quoteMode": "package",
  "fx": { "usdCny": 7.2 },
  "tiers": [
    { "label": "1 guest",    "min": 1, "max": 1 },
    { "label": "2-3 guests", "min": 2, "max": 3 },
    { "label": "4-6 guests", "min": 4, "max": 6 }
  ],
  "costs": {
    "group": [
      { "name": "停车费（2 天）", "cost": 100, "date": "04/10 ~ 04/11", "source": "reference" },
      { "name": "行程内打车", "cost": 60, "source": "estimate" }
    ],
    "guide": [ { "name": "我的门票·故宫 + 天坛", "cost": 200, "source": "verified" } ]
  },
  "pricing": {
    "markup": 0.3,
    "roundTo": 10,
    "override": {},
    "serviceFeePerDay": 600,
    "serviceDays": 2,
    "addOns": [ { "name": "Mutianyu cable car (round trip)", "price": 140, "unit": "person" } ]
  },
  "inclusions": ["Private guide throughout", "All entrance tickets listed in the itinerary", "In-city transport and parking"],
  "exclusions": ["Hotel", "Meals", "Personal expenses"],
  "validUntil": "2027-01-31"
}
```

| 字段 | 含义 |
|---|---|
| `quoteMode` | `package` 打包 / `itemized` 实报实销 |
| `fx.usdCny` | 汇率：美元 = 人民币 ÷ 该值 |
| `tiers` | 人数档位，须连续、不重叠、按人数升序 |
| `costs.group` | 整团固定成本（用车类）；itemized 模式下作为代付项 |
| `costs.guide` | operator 自己的门票 |
| 成本项的 `date` / `source` | 发生日期（可选）/ 金额来源（缺省按 estimate） |
| `pricing.markup` | 加成比例（0.3 = 30%） |
| `pricing.roundTo` | 建议价向上取整的步长（元） |
| `pricing.override` | 手动指定的某档每人单价，键为档位 label，如 `{"2-3 guests": 750}` |
| `pricing.serviceFeePerDay` / `serviceDays` | itemized 模式的每团每天服务费 / 陪同天数（缺省为行程天数） |
| `pricing.addOns` | 可选项；`unit` 为 `person`（每人）或 `group`（每团） |
| `inclusions` / `exclusions` | 客人页的费用包含 / 不包含清单 |
| `validUntil` | 报价有效期 |

### 6.2 operator-profile.json（默认参数）

```json
{
  "brand": { "name": "", "contact": "", "whatsapp": "", "email": "" },
  "fx": { "usdCny": 7.2 },
  "tiers": [
    { "label": "1 guest",    "min": 1, "max": 1 },
    { "label": "2-3 guests", "min": 2, "max": 3 },
    { "label": "4-6 guests", "min": 4, "max": 6 }
  ],
  "pricing": { "markup": 0.3, "roundTo": 10, "serviceFeePerDay": 600 },
  "terms": {
    "deposit": "30% deposit to confirm; balance in CNY cash or by bank transfer on day 1",
    "cancellation": "Free cancellation up to 7 days before the tour; deposit non-refundable afterwards",
    "paymentMethods": ["CNY cash", "Bank transfer", "Alipay / WeChat Pay"]
  }
}
```

- 以上数值为初始默认值，首次使用时由 operator 确认修改
- 每单创建时把 profile 的 `fx`、`tiers`、`pricing` 默认值、`terms` 复制一份快照进 `tourData.json`；之后修改 profile 不影响已生成的报价
- `tourData.json` 中已有的值优先于 profile

## 7. 计算规则（全部由 generate.py 计算，不手填）

记号：
- `V` = 行程中所有活动 `ticket.price` 之和（客人门票每人合计）
- `G` = `costs.guide` 之和（operator 自己的门票）
- `U` = `costs.group` 之和（用车类）
- 打包模式下整团固定成本 `F = U + G`
- `k` = `markup`，`step` = `roundTo`，`n_t` = 档位 t 的 `min`

### 7.1 打包模式（package）

1. 档位 t 每人成本：`cost_t = F ÷ n_t + V`（按档内最少人数算，保证该档任何人数都不亏）
2. 建议价：`suggest_t = ceil(cost_t × (1 + k) ÷ step) × step`
3. 最终价：`price_t = override[label_t]`（有则用），否则 `suggest_t`
4. 美元：`usd_t = round(price_t ÷ usdCny)`（取整美元；页面上的所有美元金额均按此规则换算）
5. 本单（`pax = n`，所在档 t）：收入 = `price_t × n`；成本 = `F + V × n`；到手 = 收入 − 成本；利润率 = 到手 ÷ 收入

### 7.2 实报实销模式（itemized）

1. 服务费收入 = `serviceFeePerDay × serviceDays`
2. 代付项（原价收回，不赚不赔）：客人门票 `V × pax` + 用车 `U`
3. 到手 = 服务费收入 − `G`；利润率 = 到手 ÷ 服务费收入
4. 客人页显示代付项预估合计，并注明「按实际发生结算，多退少补」

### 7.3 可选项

`addOns` 只在客人页列出单价（人民币 + 美元），不计入基础报价与基础利润；内部成本表单列为代付项。

### 7.4 示例（成本数据同 §6.1，2 天团、2 位客人、加成 30%、汇率 7.2）

停车 ¥100 + 打车 ¥60 → `U = 160`；自己的门票 ¥200 → `G = 200`；`F = 360`；行程门票合计 `V = 400`

| 档位 | 按几人算 | 每人成本 | 建议价/人 | 美元 |
|---|---|---|---|---|
| 1 guest | 1 | 760 | ¥990 | ≈ $138 |
| 2-3 guests | 2 | 580 | ¥760 | ≈ $106 |
| 4-6 guests | 4 | 490 | ¥640 | ≈ $89 |

本单 2 人：收入 ¥1,520 − 成本 ¥1,160（360 + 400×2）= 到手 ¥360，利润率约 24%。

## 8. 页面设计

两份页面均为单文件 HTML（CSS / JS 内联），离线可打开；客人版固定英文，内部版固定中文。

### 8.1 客人版（英文，`<团名>-itinerary.html`）

| 版块 | 内容 |
|---|---|
| 头部 | 品牌名、联系方式、行程标题、日期、人数 |
| 概览 | 天气摘要、每日主题一览 |
| 逐日行程 | 时间轴：景点、时长、交通方式、预约提醒（来自 `note`）；餐饮为推荐，标人均参考价与「自理」 |
| 住宿建议（可选） | 有 `hotels` 时显示，注明「仅供参考、自行预订」 |
| 费用 | **package**：阶梯价表（每档每人 ¥ + ≈$，本单所在档高亮并显示合计）+ 可选项单价 + 费用包含 / 不包含 + 有效期。**itemized**：服务费（每天 / 合计）+ 代付明细（门票逐项原价、用车预估）+ 预估合计 + 不包含 |
| 预订须知 | 定金、取消政策、支付方式 |
| 实用贴士 | 穿衣、证件、支付、上网（来自 `tips`） |

**禁止出现**：成本明细、加成比例、利润、operator 自己的门票、`internalNote`、用车具体金额（打包模式下只写「已包含」；itemized 模式下作为代付项列出预估金额）。

### 8.2 内部成本表（中文，`internal/<团名>-cost-sheet.html`）

| 版块 | 内容 |
|---|---|
| 本单概览 | 人数、所在档位、报价模式、汇率 |
| 成本明细 | 整团固定成本 / 自己的门票 / 客人门票垫付（按景点逐项 × 人数），逐项列出并标注来源 |
| 阶梯价表 | 每档：按几人算、每人成本、建议价、定价、美元、该档利润率（按该档最少人数算） |
| 本单结算 | 收入、成本、到手、利润率、折美元（itemized 模式为：服务费收入、代付合计、到手） |
| 告警区 | 亏本的档、定价低于建议价的档、估价项清单、超出最大档位 |
| 可选项 | 代付项金额，不计入利润 |

### 8.3 客人页内嵌数据的白名单

客人页只内嵌 `guestData`（由脚本从 `tourData` 投影生成），字段限于：

- `title`、`dateRange`、`pax`、`weather`、`tips`
- `days`：`date`、`weekday`、`dayLabel`、`theme`、`weather`，以及 `activities` 的 `time`、`name`、`duration`、`transport`、`note`、`meal`（`name`、`cuisine`、`perPerson`、`recommended`、`location`）；`ticket.price` 仅在 itemized 模式下导出
- `hotels`（如有）
- `quote`：`mode`、`tiers`（`label`、`min`、`max`、`pricePerPerson`、`pricePerPersonUsd`）、`addOns`（`name`、`price`、`priceUsd`、`unit`）、`inclusions`、`exclusions`、`validUntil`；itemized 模式另含 `serviceFeePerDay`、`serviceDays`、`passThrough`、`estimatedTotal`
- `terms`、`brand`

`operator.costs`、`operator.pricing`（`markup`、`override` 等）、`internalNote` 及任何利润数字一律不进入客人页。

### 8.4 为什么客人页用固定模板渲染

- **防泄露**：定制页面需要把数据内嵌进 HTML，一旦嵌入含成本的完整数据，客人查看源码即可看到成本和利润。固定模板由脚本只投影客人可见字段，从机制上杜绝
- **品牌一致**：每份报价同一套视觉
- **仍可调**：模板留配色变量，可按季节换主题色

## 9. 输出目录

默认建在当前工作目录的 `tours/` 下；在 TravelTrips 仓库中使用时即 `TravelTrips/tours/`：

```
tours/<团名>-<出发年月>/
├── tourData.json                  ← 含成本，勿外发
├── <团名>-itinerary.html          ← 客人版
├── internal/
│   └── <团名>-cost-sheet.html     ← 内部成本表
└── sources/                       ← 调研原始数据（可选）
```

- 文件名中的团名取 `slug`
- 仓库 `.gitignore` 追加：`tours/*/tourData.json`、`tours/*/internal/`、`tours/*/sources/`，防止含成本文件被误提交
- 仓库的 Cloudflare Pages 只部署 `dist/`；需要给客人发链接时，只把客人版 HTML 放进部署目录

## 10. 校验、测试与验收

### 10.1 generate.py --check

| # | 检查 | 失败表现 |
|---|---|---|
| 1 | 两份页面内嵌数据与源数据一致（客人页比对投影结果，内部页比对完整数据） | 退出码 1 |
| 2 | 成本求和、阶梯价、利润重算一致 | 告警；`--strict` 下退出码 2 |
| 3 | 档位连续、不重叠、升序；人越多的档每人价不能更贵 | 告警；`--strict` 下退出码 2 |
| 4 | 亏本检查：任一档定价低于该档每人成本（itemized 模式为到手 ≤ 0） | 报错，退出码 1（两份页面仍会生成，供调价前查看；不算通过） |
| 5 | 泄露扫描：①解析客人页内嵌 `guestData`，递归断言不含 `costs`、`pricing`、`internalNote` 等非白名单键；②页面源码不含内部关键词（利润、加成、到手、成本表、markup、profit）；③所有非空 `internalNote` 文本未出现在客人页中 | 退出码 1 |
| 6 | 继承的 lint：日编号残留、活动时间顺序、天气图标取值、必填字段缺失 | 告警；`--strict` 下退出码 2 |
| 7 | 模板占位符全部填充、页面 lang 属性正确 | 退出码 1 |

退出码约定：0 通过 / 1 失败（校验不通过或存在亏本档）/ 2 `--strict` 下有告警。

### 10.2 test_generate.py（unittest，标准库）

覆盖：阶梯价计算、取整、手动改价后重算、美元换算、itemized 模式、亏本报错、档位不单调告警、档位重叠告警、profile 缺省值回填、客人页投影白名单、泄露扫描、`--check` 漂移检测。

### 10.3 浏览器验收（每单交付前）

console 0 错误；DOM 断言（天数、活动数、阶梯价行数、合计金额）；截图目检首屏与费用区。

### 10.4 真实验收

用一单真实询盘完整走一遍工作流，两份页面均通过 `--check` 与浏览器验收。

## 11. 错误处理

| 情况 | 处理 |
|---|---|
| `tourData.json` 缺 `pax`、`costs` | 报错退出，指出缺失字段路径 |
| 缺 `fx`、`tiers`、`markup`、`roundTo`、`serviceDays`、`terms` | 取 profile 默认值回填，并打印提示 |
| `operator-profile.json` 缺失或不是合法 JSON | 报错退出，给出文件路径 |
| `pax` 超出最大档位 | 告警，提示新增档位 |
| 门票或成本项缺 `source` | 默认按 `estimate`，并在内部表告警区列出 |
| 模板占位符未填充 | 报错退出 |
| 内嵌数据与源不一致 | 退出码 1，提示重新生成 |

## 12. 非目标（第一版不做）

多币种（欧元等）、客人页多语言、在线支付 / 预订表单、自动抓取汇率、PDF 导出、与 beijing-trip 景点库打通、餐费与保险计入报价、平台佣金与人工日薪核算。以上结构上预留了扩展位（成本项为清单、档位可增删），需要时再加。

## 13. 风险与应对

| 风险 | 应对 |
|---|---|
| 触发串线：与 travel-planner、beijing-trip 抢同一个请求 | description 明确分工与触发词；SKILL.md 提示优先点名使用 |
| 含成本文件被误提交或误发 | `.gitignore` 排除；内部表固定放在 `internal/`；客人页白名单投影 + 泄露扫描 |
| 估价项失真导致报价偏差 | 每项标注来源；内部表告警区列出全部估价项 |
| 技能目录不在 git 中，误删难恢复 | 独立技能不受 travel-planner 更新影响；需要备份时可复制到仓库（非第一版必需） |

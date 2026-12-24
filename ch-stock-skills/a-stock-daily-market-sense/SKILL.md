---
name: a-stock-daily-market-sense
description: 基于 Tushare Pro A 股日线与 Baostock 风格指数生成盘后市场研报，面向产业趋势波段范式：用大盘温度（趋势/极值/前瞻/集中度四卡）+ 宏观风险记分卡（油价/美债/汇率/避险）定环境闸门，用主线生命周期与领导股健康度选产业趋势主线，主线内用双轨（大盘权重估值锚定 + 中小盘流动性挖掘）筛关注个股，用仓位矩阵把环境映射成研究仓位档位。当用户要求复盘每日/历史 A 股盘面、指数与市场风格、赚钱效应与上涨主线、爆量下跌、特征分组，或做特征分组因子挖掘，或需要大盘温度/宏观量化/仓位控制参考、或想知道主线里大票估值贵不贵、小票里新资金在挖什么时使用。脚本只输出确定性证据与统计；主题归纳、星级评定、仓位档位适配、研报写作由模型完成。不提供具体个股买卖指令。
---

# Tushare Daily Market Sense

## 目标

基于 Tushare 日线、指数、成交额与本地情绪历史，为 A 股盘后复盘生成结构化研报。范式定位为**产业趋势波段**：用大盘温度（趋势/极值/前瞻/集中度四卡）与宏观量化（油价/美债/汇率/避险）定环境闸门，仓位集中在大周期产业趋势主线，用主线生命周期与领导股健康度做波段，用仓位矩阵做仓位控制。

不做单股基本面深度研究、港股/美股/基金/期货/加密分析、超短线交易决策、自动下单、组合优化。脚本只负责取数、计算、筛选、切分 JSON；主题归纳、风险措辞、仓位档位适配和研报写作由模型完成。

**仓位边界（区别于旧一刀切红线）**：报告可输出"研究仓位框架 / 仓位档位适配"（环境状态 → 档位映射），但仍禁止具体个股买卖指令、止损价、目标价与"满仓/清仓"式绝对指令。判定方法见 `references/methodology/position_matrix.md`。

## 核心理念

**成交额优先。** 所有强弱判断都要有成交额证据：上涨主线按成交额厚度确认，爆量下跌按放量异常与跌幅强度识别，特征分组按命中规则与成交额证据分开呈现。

主题主线由模型基于业务事实临时归纳，不套现成行业或概念标签。共同性不足时明确写“暂不构成主线”或“资金轮动”。

## 适用场景与边界

- 每日/历史 A 股盘后复盘。
- 指数与市场风格、情绪趋势分析。
- 赚钱效应与上涨主线、即时及短中期催化、主线细分线路。
- 爆量下跌、特征分组（容量上涨、月线平台突破、10:30 前涨停、折扣启动等）。
- 特征分组量化回溯与相对收益因子挖掘（独立研究线，不进日报）。

不用于盘中实时监控、个股深度基本面研究、买卖建议。默认只使用 D 及以前数据；只有用户明确要求后验时才允许 `--allow-future`。

## 工作流程

0. **环境与仓位闸门**：先跑宏观风险记分卡（走能力运行时，产物必须落 module_context 目录，否则报告里的宏观数字过不了溯源门禁）：

   ```bash
   python3 scripts/_shared/skill_runtime/runner.py --skill-root . run daily.macro-risk-scorecard -- \
     --asof 20260429 --output reports/module_context_20260429/macro_risk_scorecard.json
   ```

   得到宏观风险等级后，连同 `trend_state_card`/`extreme_state`/`forward_odds`/`turnover_concentration` 四卡一起，按 `references/methodology/position_matrix.md` 判定当日仓位档位（S 进攻 / A 标准 / B 中性 / C 防守 / D 冰点布局）；记分卡阈值与降级行为见 `references/methodology/macro_risk_framework.md`。这一步对应报告第 1 章（环境与仓位总闸门），决定全篇基调——环境不许可时，主线章节降级为"观察清单"而非"进攻方向"。
1. **生成证据包**：解析日期后运行 `scripts/run_daily_panel.py`，产出完整 evidence、模块级 JSON 与 K 线展示数据；模块 1 同时带四张机判卡——趋势状态卡（`trend_state_card`，所处阶段）、极值状态（`extreme_state`，底部出清分 / 顶部拥挤分）、前瞻轴（`forward_odds`，情绪脉冲 + 同类日之后的条件分布）与成交额集中度卡（`turnover_concentration`，CR 分位 + 被动/主动驱动分解）。详见 `references/execution_flow.md`。
2. **分模块撰写**：按最小上下文边界加载各模块 JSON + 方法论 + 模板。模块编号沿用历史值，报告章节按产业趋势波段结构（dms/2.x）组织——模块与章节的映射见 `references/execution_flow.md`。模块 3 赚钱效应采用两阶段契约：首轮只输出临时主题映射与 `stars: null`；统计脚本完成后由模型按证据锁定星级，只有存在 ★★★ 主线时才做催化与细分线路推演。详见 `references/methodology/module3_money_effect.md` 与 `references/execution_flow.md`。
3. **聚合成稿**：读取模块 1、3、4、5 输出与 `references/methodology/output_discipline.md`，补一句话盘面判断、风险传导提示和语气校准。
4. **门禁晋级**：模型只把草稿写入 `reports/.staging/`；用 `report.finalize-markdown` 校验结构、数值证据与禁用语后原子晋级。HTML 只能由 `report.render-html` 基于已有成功收据的 Markdown 生成。
5. **生命周期落库与清理**：报告通过门禁后，把主线判定沉淀进 PG 生命周期台账——这是 HTML 渲染的**前置条件**，台账缺当日记录时 `report.render-html` 直接失败（泳道图会照画，但最后一列是空的）；只有最终收据与审计均通过才清理临时 evidence。详见 `references/theme_lifecycle.md` 与 `references/execution_flow.md`。

## 数据获取

环境变量：

```bash
TUSHARE_TOKEN=your_token
ALPHA_DB_BACKEND=postgresql
ALPHA_PG_URL=postgresql://alpha_user:alpha_pass@/alpha_data?host=/tmp
TAVILY_API_KEY=your_token  # 催化搜索主路径；缺失时可由宿主 Web Search 降级
```

数据库连接统一走 `scripts/_shared/db_core.py`（开发仓库中为 `shared/data/db_core.py`）。首次进入任意 Agent 环境时先运行 `python3 scripts/_shared/db_ping.py --alpha-schema`。

首次安装依赖时运行：

```bash
python3 -m pip install -r requirements.txt
python3 -m playwright install chromium
```

第二条命令安装渲染门禁所需的 Chromium；只安装 Python 包还不能运行浏览器门禁。

生产执行统一走能力运行时。同步后的 Skill 使用 `scripts/_shared/skill_runtime/runner.py`；源仓库开发态对应 `../../shared/skill_runtime/runner.py`。底层脚本只用于调试，直接调用不会产生可交付收据。

基础命令：

```bash
python3 scripts/_shared/skill_runtime/runner.py --skill-root . run daily.build-evidence -- \
  --asof 20260429 --lookback 120 --market-trend-days 90 --index 000300.SH
```

极值状态卡的分位基准存在 `dms_extreme_daily` 表里，**新环境第一次跑要先补历史**（只需一次，之后每日增量）：

```bash
python3 scripts/extreme_state_card.py --asof 20260429 --backfill 300
```

没补历史也能出卡，只是阈值会退回固定水平，`percentile_source` 会写明。

市场风格因子随 `daily.build-evidence` 一起算，数据全部来自已有数据源：Tushare `index_daily`（经 PG `stock_index_daily` 缓存，国证风格指数从 2002-12-31 起）为主，某条序列核验不过时整条换 Baostock，不拼接。**新环境第一次跑会一次性回补约 20 条指数的完整历史**（约 20 秒，之后每日增量）；读数进 evidence，日频曲线旁路写 `reports/style_factors_YYYYMMDD.json` 供 HTML 用。单独调试：

```bash
python3 scripts/style_factors.py --asof 20260429
```

成交额集中度卡的分位基准存在 `dms_concentration_daily` 表里，同样**新环境第一次跑要先补历史**（一次即可，之后每日增量）：

```bash
python3 scripts/turnover_concentration.py --asof 20260429 --backfill 500
```

没补历史时集中度读数会标 `insufficient_history`，不判读被动/主动。

前瞻轴不需要预热——它直接读 `market_history` 的 6 年市场宽度和拼接后的中证1000 序列，滚动分位攒满 250 天即生效：

```bash
python3 scripts/forward_odds.py --asof 20260429          # 随卡输出，未命中的信号只留存根
python3 scripts/forward_odds.py --asof 20260429 --full   # 附事件清单与逐年留一，调参时用
```

模块 3 首轮完成后，运行统计脚本（锁星后再跑第 4 章双轨的两个取数，命令见 `references/methodology/dual_track.md`：`daily.valuation-anchor` 出指数 10 年 / 个股 3 年估值分位，`daily.liquidity-scan` 出中小盘流动性门槛候选，产物都落 `module_context_YYYYMMDD/`）：

```bash
python3 scripts/_shared/skill_runtime/runner.py --skill-root . run daily.compute-theme-stats -- \
  --context reports/module_context_YYYYMMDD/module3_money_effect.json \
  --mapping reports/module_context_YYYYMMDD/module3_theme_map.json \
  --output reports/module_context_YYYYMMDD/module3_theme_stats.json
```

模型聚合后先写暂存稿，再完成 Markdown 和 HTML 两阶段晋级：

```bash
python3 scripts/_shared/skill_runtime/runner.py --skill-root . run report.finalize-markdown \
  --output-id dms-markdown --staged-path reports/.staging/report_20260429.md \
  --final-path reports/report_20260429.md --evidence reports/evidence_20260429_utf8.json

python3 scripts/_shared/skill_runtime/runner.py --skill-root . run report.render-html \
  --output-id dms-html --final-path reports/report_20260429.html \
  --source-artifact reports/report_20260429.md --evidence reports/evidence_20260429_utf8.json -- \
  --theme default
```

运行时把结果写到 `.staging/<run_id>/`，核对 evidence 与同日前置收据的路径和 SHA-256，完成内容、文本保全和浏览器门禁后才用原子替换写入正式路径。成功 audit 按运行保存在 `reports/.audits/<run_id>/`；失败时不得发布或 cleanup，保留暂存件、`reports/.receipts.jsonl` 与失败 audit，并在回复中给出 `run_id`、审计路径和首批失败项。完整规则见 `scripts/_shared/output_gate/references/output_gate.md`。

复制到 Site 或上线后仍要复验同一个构建，防止搬运或 CSP 破坏页面：

```bash
python3 scripts/_shared/html_report/render_check.py --target reports/report_20260429.html --stage local --out reports/report_20260429.render-check-local.json
# 从上一步审计 JSON 读取 build_id；site/online 必须与本地产物完全一致
BUILD_ID=$(python3 -c 'import json; print(json.load(open("reports/report_20260429.render-check-local.json"))["build_id"])')
python3 scripts/_shared/html_report/render_check.py --target <Site 路径>/report_20260429.html --stage site --expect-contract dms/1.5.0 --expect-build "$BUILD_ID" --out reports/report_20260429.render-check-site.json
python3 scripts/_shared/html_report/render_check.py --target <线上 URL> --stage online --expect-contract dms/1.5.0 --expect-build "$BUILD_ID" --out reports/report_20260429.render-check-online.json
```

退出码：`0` 通过、`1` 失败（**不得部署、不得 cleanup，留着审计文件排查**）、`2` 只跑了 `--static-only` 冒烟不算门禁。Site/online 审计留在 `reports/` 下，不进发布包。

契约与门禁的工作方式见 `references/render_contract.md`；改章节结构时要同步升 `scripts/render_report_html.py` 里 `DMS_CONTRACT` 的版本号。

常用参数与 `factor_backtest.py` / `factor_lab.py` 说明见 `references/cli_reference.md`。

## 输出规范

完整研报按产业趋势波段结构（契约 dms/2.4.0）输出：YAML frontmatter + 标题块（日期/数据来源/生成时间/说明）+ `## 一句话盘面判断` hero + 五个一级章——**1 环境与仓位总闸门、2 大盘温度与风格、3 产业趋势主线总览、4 主线内关注个股（多维筛选·并集）、5 亏钱效应（爆量下跌）**。章节用 `# N.` 一级标题、小节用 `## N.M`，章间用 `---` 分隔，结尾一行数据来源免责。每个判断段先给自然语言结论，再选择少量关键证据支撑；表格承载细项数据，段落解释这些数据意味着进攻、分歧、退潮、修复、拥挤还是扩散。

各章的方法论与数据来源：第 1 章的仓位档位判定读 `references/methodology/position_matrix.md`，宏观记分卡阈值见 `references/methodology/macro_risk_framework.md`；第 3 章主线判定沿用模块 3 两阶段锁星（`module3_money_effect.md`）；第 4 章是趋势锚/特征组/双轨三个并行维度取并集，固定 4.1 并集清单、4.2 趋势锚、4.3 特征组过滤、4.4 大盘估值锚定、4.5 中小盘流动性挖掘（含主线外潜在新线索）、4.6 交叉见顶检查，读 `references/methodology/mainline_stock_screening.md` 与 `references/methodology/dual_track.md`（两条轨道谁排前面沿用 `size_preference.md` 的量能-趋势判定）。第 1.2 节忠实引用四张机判卡的核心读数；集中度只写一条“CR1% 当日值｜状态”，分位与增速不进正文，口径回退与缺口在括号里一句交代，见 `references/methodology/turnover_concentration.md`。各根轴不一致时并列写；第 1 章只剩宏观、四卡与 1.3 档位裁决。第 2 章「大盘温度与风格」分三小节：`## 2.1 情绪趋势`（情绪指标表，首列「指标」+ `==趋势判断==`；HTML 在此挂情绪五图网格，创业板指 PE-TTM 图作为网格第 6 张图，PE 图是展示层机读图表，正文不做估值叙事）、`## 2.2 指数趋势`（指数表，首列「指数」+ `==指数趋势判断==`；HTML 在三张指数 K 线下挂一张通栏图「创业板指与美联储目标利率」，展示近五年资金中心、偏离率和利率周期。仅作观察，保持四卡、仓位、主线与交易规则不变，口径及缺失处理见 `references/methodology/chinext_fed_tide.md`）、`## 2.3 风格因子`（章末）：一张五列表（风格因子 / 当前偏向 / 20日 / 60日 / 延续还是在变，契约硬拦列名）+ 一段最多三句的判断；10 日、分位只在反向或极端时写进最后一列，规模稳健性与含分红核验只在有分歧时写一条核验提示，读法见 `references/methodology/style_factors.md`；只有 20 日与 60 日方向相反才能写"风格轮动/反转"（契约硬拦）。

所有强弱判断都要能回到成交额、放量倍数、涨跌幅、相对收益或回撤证据，但不要把所有可用指标塞进同一段。模块 3 的主题分组只作为内部推理步骤，不输出单独的主题分组陈列表，赚钱效应总览后直接进入主线判定；主线表的拥挤度列读 `amount_concentration` 的全市场成交额榜定档，成交额集中度本身不再单独成章。

**生成物瘦身**：数据集中放在所属表格或卡片，判断段解释新增含义，不逐行复述；摘要默认三句。聚合时按 `references/methodology/output_discipline.md` 去重后再送门禁。保留核心图表、数据表以及样本量、时点、缺口与口径说明；完整 evidence 不裁剪，HTML 不隐去 Markdown 正文。

遵循仓库项目级文风默认：讲人话、减少模板腔；同项罗列用 list 但每条说人话，结构化对照用表格。

每个一级大章节（1-4）里已有的总结/定性段落使用 Markdown 高亮样式 `==...==` 包裹。不要为了高亮额外新增“本节总结”段落。

禁止输出买卖建议。可以写“风险传导”“持续性待验证”“主线确认度”，不要写“买入/卖出/止损/目标价”。

**前瞻轴给的是条件分布，不是预测。** `forward_odds` 回答的是"历史上出现同类读数之后发生了什么"——引用时必须带该视窗的有效样本量与全样本基准对照（"历史上 13 次已完成 +3 日观察的同类日中，84.6% 收涨、均值 +3.40%，全样本基准 52.5% / +0.06%"），不得拿总触发数代替已完成观察数，也不得压缩成"大概率会涨""反弹在即"这类去掉了样本与基准的断言（契约会硬拦）。`pulse` 是四腿合取门槛不是分数，不得据腿数定性；只能引用 `gate_detail.publishable_horizons` 里列出的视窗。**顶部侧一律只输出回撤风险分布、不输出方向**，也不进 `==趋势判断==`——实证里多数顶部条件之后的前瞻收益仍为正，唯一站得住的只有"尾部变肥"。详见 `references/methodology/forward_odds.md`。

**退潮 / 深度退潮 / 冰点是风险状态描述，不等于看空。** 5 年回放（`evals/trend_state_review_2026-08.md`）里，冰点日之后 20 个交易日平均上涨 8.92%、81.8% 的时候在涨，深度退潮 +1.54%，都高于全样本的 +0.44%——档位越差前瞻收益反而越好。写模块 1 时不得把"退潮"翻译成"看空"，也不得暗示应当离场或减仓。同理，趋势轴与极值轴不一致时（退潮档里出现出清极值是 A 股最常见的底部形态）照实并列写，不许为了口径一致改写任一边的读数。

HTML 输出只改变呈现方式：必须保留 Markdown 研报中的所有文字、表格、引用和免责声明。图表只展示 evidence 中已有的 OHLC、成交金额与风格指数收盘序列数据，以及机判卡自带的近 100 个交易日逐日读数序列（趋势档/极值分/情绪脉冲/CR1% 集中度）与四个风格因子的比值小图（60 日 / 1 年 / 3 年切换，不画历史区间阴影），不得新增与 Markdown 不一致的分析结论。详见 `references/methodology/output_discipline.md`。

## 示例

### Input

用户：`复盘 2026-04-29 的 A 股盘面，重点看赚钱效应和容量上涨。`

### 执行

```bash
python3 scripts/_shared/skill_runtime/runner.py --skill-root . run daily.build-evidence -- --asof 20260429
python3 scripts/_shared/skill_runtime/runner.py --skill-root . run daily.compute-theme-stats -- \
  --context reports/module_context_20260429/module3_money_effect.json \
  --mapping reports/module_context_20260429/module3_theme_map.json \
  --output reports/module_context_20260429/module3_theme_stats.json
```

按 `references/execution_flow.md` 的最小上下文边界，加载各模块 JSON + 方法论 + 模板，逐模块撰写后聚合。

### Output 片段

```markdown
# A 股产业趋势波段复盘报告

日期：2026-04-29  
（标题块：数据来源 / 生成时间 / 说明）

## 一句话盘面判断

==宏观风险记分卡低等级，趋势卡上行，环境适配 A 标准档；赚钱效应集中在半导体设备（★★，占强势池成交额 34%），按主线确认纪律对待。==

# 1. 环境与仓位总闸门

## 1.1 宏观风险记分卡

| 信号 | 读数 | 阈值 | 命中 | 严重度 |
|---|---:|---:|:--:|---|
| Brent 原油 | 78.4 | ≥100 | ✘ | 高 |

## 1.2 大盘温度四卡

- 趋势状态：上行（第 6 日）
- 极值状态：底部出清分 0/6、顶部拥挤分 1/5
- 前瞻轴：情绪脉冲四腿全空（0/4），顶部侧信号全部未命中
- 成交额集中度：CR1% 31.20%｜存量搬家（CR5% 常态）

==档位裁决==：宏观低风险 + 趋势上行 + 存在 ★★ 主线 → **A 标准档**。

# 3. 产业趋势主线总览

| 主线 | 星级 | 成交额占比 | 位置 | 拥挤度 | 领导股 | 波段状态 |
|---|:--:|---:|---|---|---|---|
| 半导体设备 | ★★ | ~34% | 低位启动 | 中 | 北方华创、中微公司 | 低位修复、未满仓确认 |

# 4. 主线内关注个股（多维筛选 · 并集）

## 4.1 并集清单

| 个股 | 主线 / 细分 | 轨道 | A 趋势锚 | B 特征组 | C 双轨信号 | 信号强度 |
|---|---|:--:|:--:|:--:|:--:|---|
| 北方华创 | 半导体 / 设备 | 大盘 | ✔ | ✔ 容量上涨 | 合理 | 强（三维共振） |
| 甬矽电子 | 半导体 / 先进封装 | 中小 | — | ✔ 10:30 前涨停 | 新细分 + 新技术 | 强（特征组 + 双轨共振） |
```

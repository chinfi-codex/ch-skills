---
name: ch-market-master
description: 当用户要让主控把全库信息链路整合成一份市场研判时使用此 skill——"出今天的晨报 / 主控研判""把所有报告过一遍，告诉我现在环境怎么样""宏观信号和市场信号现在什么情况""今天该不该做、主线是哪条""本周全链路周复盘""光通信 / 算力这条线现在怎么看""今天哪些数据到了、要不要补跑"。它在调用时刻按 Orca 排期判断各数据域到没到，读取金库与本地 PostgreSQL 里已有的成品，在"宏观信号 + 市场信号"两块板上裁决环境档位、主线与触发器，按需补取或派发长任务，产物走站点渲染部署。不做单只个股深研（走 a-stock-analyzer）、盘后复盘本身（走 a-stock-daily-market-sense）、新闻采集与日报（走 ch-news-reporter）、业绩扫描（走 a-stock-earnings-forecast / a-stock-quarterly-report），不写买卖建议、目标价或交易指令。
---

# 市场主控研判

## 目标

1. **做什么**：每次被调用，把全库的信息链路读一遍——宏观与地缘、隔夜美股、A 股趋势复盘、主线台账、涨停池、业绩判分、GPU 与数据中心信用、金库里的研报结论——在"宏观信号"和"市场信号"两块板上回答四件事：环境能不能做（档位）、主线是哪条、谁代表它、什么会改变这两个判断（触发器）。同时按**调用时刻**判断哪些数据该到没到，决定补取还是派发。
2. **不做什么**：不重做盘后复盘、不重算档位与星级、不改任何台账、不采集新闻、不做个股深研；不写买卖建议、目标价、交易指令。它是读成品、做交叉核对、下综合判断的那一层。
3. **给谁用**：每天要手工把十几份报告在脑子里拼成一张图的主动研究者。目标是替掉这一步。

## 适用场景与边界

| 适用 | 不适用 |
|---|---|
| 「出今天的晨报 / 主控研判」（每交易日早上，或任何时刻） | 「今天 A 股盘面怎么样」→ a-stock-daily-market-sense |
| 「现在环境怎么样、主线是哪条、该盯什么」 | 「帮我分析 XX 股票」→ a-stock-analyzer |
| 「宏观信号 / 市场信号现在什么情况」 | 「今天有什么新闻」→ ch-news-reporter |
| 「本周全链路周复盘」 | 「这季财报谁最强」→ a-stock-earnings-review |
| 「今天数据到齐了吗、要不要补跑」 | 「把报告推到微信」→ 暂不使用推送，出口只走站点 |

**运行前置**：本地 PostgreSQL 可连（主控脚本自带 `ALPHA_DB_BACKEND=postgresql` 的默认值）；金库根目录可读（`ALPHAVAULT_ROOT`，或写在不入库的 `config/local.env` 里）；要查"任务跑成没"，Orca 的 profile 数据库可读。前两项任一不可用时按降级路径走（见「数据获取」末尾）。

## 领域方法论

框架只有两根支柱，细则在 `references/` 里，**动笔前按索引读对应的文件**。

- **支柱一，宏观信号——环境的闸门。** 七组信号（流动性锚、联储与通胀、大宗、地缘、海外风险资产、中国宏观与政策、AI 产业高频）各看水平、变化、背离三件事。宏观板对档位只有一个动作：**封顶**；宏观变好永远不是升档理由。→ `references/macro-signals.md`
- **支柱二，市场信号——温度计、主线、领导股。** 全部读 dms 已算好的成品，主控只做三件事：摆到一张板上、交叉核对、找背离。档位基线取 dms 当日裁决，单日信号不翻转趋势。→ `references/market-signals.md`
- **两板怎么接。** 档位只用 dms 的五档；裁决顺序是取基线、看附加风险项够不够格封顶、冲突取保守；触发器用五线制；每期先结算上期再谈本期。→ `references/synthesis.md`

方法论**最大限度复用现有**：档位与单线口径来自 dms 的仓位矩阵，主线八态来自 dms 的生命周期台账，外部参照的时序规则（R-019）与 L1→L4 决策流来自金库 `wiki/04-交易方法论/`，触发器的骨架来自金库 8 月的交易计划。主控自己新增的只有三样：跨期结算、按调用时刻的到货判断、跨源的综合裁决。

四条贯穿全篇的规矩：

1. **权重决定话语权，不决定篇幅。** 🟢 可单独支撑事实，🟡 需同向佐证，🔴 只作线索。两个独立环节命中同一件事，共振比任何单点权威都值钱。
2. **分歧比共识值钱，背离比读数值钱。** 不挑一个写，也不和稀泥；把分歧或背离的结构写出来，裁决点没到之前它本身就是结论。
3. **事实与推断可分辨，但不分列。** 事实带数字和出处，推断用 `→` 引出、独立成行。不拆成"事实 / 推断"两个小标题。
4. **说人话。** 代号、字段名、规则 ID 一律翻成日常说法；判断力体现在把事情讲透，不在用了多少专业词。

## 工作流程

按可独立验证的产物切七步。

1. **定模式与窗口**
   用户没说就按晨报。晨报窗口是"上期截稿至今"（默认回看 2 个自然日）；周报取本周；问答不设窗口。调用时刻决定你能看到什么，先读 `references/arrival-and-dispatch.md` 第二节。

2. **一次取齐**
   跑 `scripts/evidence_pack.py`（晨报与周报加 `--mode weekly`；问答加 `--mode adhoc`）。它把七只手跑一遍、落一份证据包到 `reports/<日期>/evidence.json`，并打一份"每部分多大、跑没跑成、有没有缺口"的摘要。先读摘要，再用 `view --part` 逐部分取读，不要一次把整包读进上下文。

3. **看到货，决定补取还是派发**
   读 `arrival` 部分：`critical_ready` 为真就直接进下一步。有缺口（`overdue` / `not_fired` / `task_failed` / `unknown`）或关键产物 `in_progress`，按 `references/arrival-and-dispatch.md` 第四节的决策树处置，并把处置写进 frontmatter 的 `arrival_decisions`。三条铁律：先读成品，缺口才重跑；**无人值守时不派发长任务**，按"基线缺失"降级出稿；用户在场时先说清耗时与副作用再派，单期最多 3 个。

4. **上期结算**
   读 `prev` 部分。有上期，就把上期每条触发器拿本期读数逐条标成已兑现 / 已证伪 / 待定；待定的原样带过来、保留编号。没有上期就写一句"本期为首期，无上期结算"。

5. **两板读数**
   读 `digest`（各报告的结论块）、`market`、`panels`、`macro`、`vault`，按 `macro-signals.md` 和 `market-signals.md` 填两块板：每个信号标状态、找背离、挑出本期真正动了的变化。`site-panels.md` 第三节的口径坑写之前必读。

6. **综合裁决，成稿**
   按 `synthesis.md` 裁决档位、主线与触发器，再按 `references/report-template.md` 的骨架写。frontmatter 的裁决块是契约（`master-verdict/1`），下一期的结算全靠它。写完对照 `references/qa-lessons.md` 自查一遍。

7. **校验、渲染、交付**
   先跑 `scripts/validate_verdict.py`，不过不改不渲染。再跑 `scripts/render_master_html.py` 出仪表盘式 HTML。正式出刊时按模板里的上线三步部署到站点；影子运行或试跑时 HTML 输出到别处，不进 `site/`。

## 数据获取（脚本抓手）

全部只读取数加确定性计算，**任何分档、归因、结论都不在脚本里**。

| 脚本 | 职责 | 调用方式 | 返回 |
|---|---|---|---|
| `scripts/evidence_pack.py` | 一次取齐七个部分，落证据包并打摘要 | `python3 scripts/evidence_pack.py [--mode morning\|weekly\|adhoc] [--days 2] [--only a,b] [--skip a,b]`；`… view --file <包> --part arrival` | stdout 摘要 JSON；证据包在 `reports/<日期>/evidence.json` |
| `scripts/chain_arrival.py` | 按调用时刻判各数据域到没到、Orca 任务跑成没 | `python3 scripts/chain_arrival.py [--now 2026-11-30T07:40] [--only dms,geo]` | JSON；`summary.gaps` 是缺口，`pending_today` 是今天还没到点的 |
| `scripts/upstream_digest.py` | 抽各上游报告的 hook 与关键块 | `python3 scripts/upstream_digest.py [--only dms,geo]` | JSON；趋势复盘多一个 `parsed`（档位、宏观风险、趋势态） |
| `scripts/market_state.py` | dms 落在 PG 与趋势卡里的机判读数 | `python3 scripts/market_state.py [--asof 2026-11-27]` | JSON；`trend_state` 六档态与计数器、`pg.*` 极值 / 集中度 / 主线台账 / 涨停池 |
| `scripts/site_panels.py` | 九个数据域的读数与规则信号 | `python3 scripts/site_panels.py --days 2 --compact` | JSON；证据包默认用 compact |
| `scripts/macro_snapshot.py` | 宏观核心指标区间变动与数据健康 | `python3 scripts/macro_snapshot.py --days 2` | JSON；`data_health` 先看 |
| `scripts/vault_delta.py` | 金库摄取增量、结论、催化事件、地缘台账 | `python3 scripts/vault_delta.py --days 2`（周报 `--week`） | JSON；`--part registry\|conclusions\|catalysts\|geo` 可单取 |
| `scripts/prev_verdict.py` | 上期的裁决块与触发器 | `python3 scripts/prev_verdict.py` | JSON；首期 `available=false` |
| `scripts/validate_verdict.py` | 成稿契约校验 | `python3 scripts/validate_verdict.py --report <md>` | JSON；退出码 1 表示有硬错误 |
| `scripts/render_master_html.py` | 仪表盘式 HTML（站点出口） | `python3 scripts/render_master_html.py --report <md> --evidence <包> --output <html>` | stdout JSON；退出码 2 表示报告读不了或缺 frontmatter，1 表示渲染失败——都不产出文件 |

环境变量：`ALPHA_PG_URL`（连接串，默认本机 socket）、`ALPHAVAULT_ROOT`（金库根目录）、`ORCA_PROFILE_DB`（Orca 的 profile 数据库，默认 local-default）、`DMS_SKILL_DIR`（找不到 dms 时指定）。金库根目录这类本机私有路径不写死在代码里：放环境变量，或写进 `config/local.env`（每行一个 `KEY=VALUE`，该文件不入库），取证入口会代传给各只手。调别家脚本时的运行坑（cwd、解释器、环境变量、名字不一致）集中在 `references/arrival-and-dispatch.md` 第七节。

降级策略：

- PG 不可达：`evidence_pack.py` 以退出码 3 结束并说明原因。这是硬前置，不要绕过去用记忆里的数出稿。
- Orca 不可读：到货探测退回内置的排期快照，`schedule.source` 标 `builtin_snapshot`；此时没有运行结果可用，缺口的处置只凭产物判断。
- 某只手失败：证据包里该部分标 `available=false` 并带原因，其余照常。单域缺失只降级该域，不放弃整篇。
- dms 成品缺失：档位沿用上期，置信度标"低"，附加风险项加"数据缺口"。

## 调度与派发

主控的"控"体现在两件事上，规则全文在 `references/arrival-and-dispatch.md`，工具清单在 `references/tool-registry.md`。

- **到货判断**：`chain_arrival.py` 直接读 Orca 里正在运行的任务（清单、cron、启停、运行记录），以 Orca 为准。七种到货状态各有默认处置；今天还没到点的任务看 `pending_today`，在报告里写"某数据今晚才出"，不要去抢跑。
- **补取与派发**：工具分四层——常驻取证、按需补证（秒到分钟）、派发长任务（分钟到半小时，会改台账）、出口。缺口先问"裁决用不用得上"，再问"有没有轻量替身"，都没有才考虑派发。

## 输出规范

| 维度 | 怎么做 | 为什么 |
|---|---|---|
| 结构 | 摘要 → 上期结算 → 宏观信号 → 市场信号 → 综合研判 → 触发器 → 观察日历 → 附录（数据面与取证）。frontmatter 必须符合 `master-verdict/1` | 结构稳定才能跨期对比；裁决块是下一期结算的依据 |
| 配重 | 两块信号板是主体；综合研判不超过全篇两成；附录只放监测与路由 | 这份报告的产出是裁决与触发器，不是信息搬运 |
| 长度 | 晨报正文 1500–6000 字；周报 3000–12000 字 | 防止把结论堆成流水账 |
| 语言 | 讲人话、中立分析。同项罗列用 list 且每条是完整句子；只有"信号 × 读数""主线 × 状态"这类对照才用表格 | 仓库级文风默认 |
| 不写 | 买卖建议、目标价、交易指令；结论编号 `C-xxx-01`；规则与字段代号；独立的 `---` 分隔行 | 前三类越界或读者不认识；最后一类渲染后会变成字面文本 |
| 行长 | 一行一个论点簇，中文超过约 120 字就在语义处断行；`→` 推断独立成行 | 渲染后一行就是一个视觉块 |
| 数据呈现 | 金额与价格保留原始单位与口径；百分比两位小数；融资读数标数据日；快照与结算价并列时标时点 | 跨来源拼装最容易在单位和口径上出错 |
| 触发器 | 3–6 条（晨报至少 1 条），每条带编号、线型、可观测的"如果"、判断怎么变的"就"、期限 | 核不了的条件下期没法结算 |
| 口径 | 报告头一行交代窗口；其余口径说明贴着它修饰的那个数就地写 | 读者看到数的同时就知道能不能用 |

## 示例

**输入**：「出今天的晨报」，周六下午调用。

**流程**：晨报模式 → `evidence_pack.py`（约 3 秒，七个部分全部跑成）→ 到货摘要显示 12 个定时产物全部到齐、今天还有 22:00 爬虫与 23:30 摄取没到点 → 没有上期（首期）→ 读摘要块与读数：趋势复盘裁决 B 档（上期 C）、宏观"中"、趋势"退潮·修复中"第 5 日、没有 ★★ 主线；地缘直接对抗路径 33 对主路径 37；隔夜 SOXX +4.76% 与 A 股同向（R-019 确认态）→ 裁决：B 档由市场轴升上来，附加风险项都够不上封顶，主线结论是"等第二条腿" → 写 4 条触发器 → 校验通过 → 渲染。

**输出节选**见 `references/report-template.md` 第五节。

**边界条件**：

- 周一早上 07:10 调用，地缘日报与 GPU 还是 `overdue`、趋势复盘要今晚 19:00 才有新一期：用上周五的趋势复盘做市场板；地缘读台账状态加金十快讯补证；报告头写明"A 股读数为上一交易日；地缘日报尚未到货，结论以台账为准"。
- 无人值守时趋势复盘 `task_failed`：不重跑 dms；档位沿用上期、置信度"低"、附加风险项"数据缺口"；汇报以 `blocked` 或 `updated` 开头并写明建议补跑趋势复盘。

## 参考索引

| 主题 | 文件 | 何时读 |
|---|---|---|
| 宏观信号七组、传导路径、状态判定、关键变化怎么挑、措辞对照 | `references/macro-signals.md` | 写宏观信号前 |
| 市场信号四层、四项背离、主线八态与单线口径、R-019 三态 | `references/market-signals.md` | 写市场信号前 |
| 五档档位、裁决顺序、附加风险项判据、触发器五线制、跨期结算 | `references/synthesis.md` | 写综合研判与触发器前 |
| 一天信息到达时间、七种到货状态、补取与派发决策树、运行坑 | `references/arrival-and-dispatch.md` | 取证之后、动笔之前；任何需要调别家工具的时候 |
| 全库工具登记（是什么、怎么调、有什么坑） | `references/tool-registry.md` | 要补取或派发时 |
| 骨架、frontmatter 契约、上线三步、三种模式差异 | `references/report-template.md` | 组织报告时 |
| 九个数据域的真相源与口径坑、信号写法、规则代号对照 | `references/site-panels.md` | 写附录的数据域信号前（必读） |
| 产业链五维框架、权重与置信、分歧写法、假设变化表 | `references/chain-framework.md` | 周报写产业链证据前；晨报深挖某条链时 |
| 事故库 | `references/qa-lessons.md` | 成稿后自查；每次失手后追加 |
| 07:00 晨报自动化的提示词模板 | `assets/orca-0700-prompt.md` | 切换 Orca 晨报任务时 |

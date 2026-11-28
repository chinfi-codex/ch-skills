# 数据域读数与规则信号：各域读什么、信号怎么来、怎么写

本文服务报告附录里的「数据域信号」块，以及任何需要判断"某个读数可不可信"的时候。它回答两个问题：**站点各数据域最新读数是什么**，以及**数据里有没有规则级的异动**。它的定位是监测与路由——每条信号给出证据数字、指向哪份原报告或哪张表，读者据此决定要不要深挖。它不是盘面复盘，不是行情判断。

"某域今天该不该到、到了没"不归本文管，那是 `chain_arrival.py` 和 `arrival-and-dispatch.md` 的事；本文只管"到了的话读数怎么用"。

## 一、脚本产物怎么看

`scripts/site_panels.py` 输出一份 JSON：

- `window`：本次扫描窗口（自然日，闭区间）。
- `parts.<域>.available / as_of / readings / signals`：每域一块；`available=false` 时带 `reason`，该域在报告里写一行降级说明即可，不要因为一域缺失放弃整节。
- `all_signals`：全部域的信号汇总，已按 high → medium → low 排序；`signal_counts` 给各级条数。证据包默认带 `--compact`：同一规则命中多条（比如十几个 GPU 型号各自触发）会归并成"几条 + 两条样例"，长列表只留前几项并标注原长度，`all_signals` 不再重复输出。读数与阈值不变。
- PG 不可达时文件类域（journals / site_deck / usmarket）照常输出，PG 类域整体降级，脚本退出码仍为 0。

**信号全部是固定规则的机械判定，阈值集中在脚本顶部 `RULES` 字典。** 信号 = 线索，不等于结论。认为某条是误报时，在报告里说明为什么不采用（如"基数太小""采集当日未到点"），不要当没看见——下一期它还会冒出来。

## 二、九个数据域：真相源与读数口径

| 域（part） | 真相源 | 关键读数 | 正常节奏 |
|---|---|---|---|
| `journals` | `journal/` 各目录文件名日期 | 六种时序产物的最新日期与滞后天数 | 地缘日报每日；趋势复盘按 A 股交易日；美股观察池周二~周六；AI 日报周二/五/日；周复盘每周 |
| `site_deck` | `site/data/status-deck.json` 的 `generated_at`；`site/data/earnings*/` 各 JSON 的 mtime | 卡组生成时间、业绩数据文件年龄 | 卡组每日 07:30 自动化刷新 |
| `earnings_report` | PG `qreport_verdict / qreport_period_overview / qreport_theme_trend` | 报告期、tier / quality_call / fulfillment 分布、窗口内判分增量、主线趋势方向 | 披露季每晚 21:00 自动化增量判分 |
| `earnings_forecast` | PG `forecast_cache / forecast_verdict / forecast_theme_trend` | 窗口新增披露、正/负向类型分布、强档聚簇、主线趋势 | 随披露季节奏，无每日自动化 |
| `macro` | PG `macro_daily_snapshots` | 核心指标最新值（BRENT/GOLD/US10Y/USD_CNY/WTI/天然气/BTC）、缺日 | 每日采集；**当天快照未到点不算缺** |
| `trend_review` | PG `dms_extreme_daily / dms_concentration_daily / theme_daily_state` | 涨跌停占比、量能比、CR1/CR5、环境分档、主线星级与状态分布、融资余额 | A 股交易日 19:00 复盘自动化 |
| `gpu` | PG `gpu_price_observations / gpu_supply_observations / gpu_alerts / token_app_observations` | 按需价 7 日变动、可售张数 7 日变动、窗口内告警、token 应用榜前五 | 每日 06:20 自动化 |
| `dc_credit` | PG `dc_observations / dc_events / dc_instruments` | 关键利差 5 日变动（IG/HY 指数 OAS、5/10 年 CMBS、个券离散度、档位中位）、窗口内事件 | 工作日 06:30 自动化 |
| `usmarket` | `RAW/crawlers/usmarket-report/us-*.json` | QQQ/SOXX 单日与 20 日趋势、池内异动票数 | 周二~周六 06:00 自动化 |

宏观区间变动与数据健康（卡值 / 缺日 / 中国月度数据滞后）**不在本脚本**，仍归 `macro_snapshot.py`；两脚本同一窗口跑，报告里宏观章用后者，数据面章用前者的最新读数做交叉核对。

（探针的扫描范围不含产业链日报与主控研判——它们到没到由 `chain_arrival.py` 判；盘前简报与交易计划已停用，仍留在 `journals` 域里只作停更提示。）

## 三、口径坑（写报告前必看）

- **dms 系列字段是百分数单位**：`limit_up_share=0.916` 是 0.916%，`cr_5pct=44.889` 是 44.889%。不要再乘 100。
- **DC 利差单位是 bp**；IG 单日 ≥40bp 的跳变历史上有数据采集回滚造成的假信号先例，高幅信号先核数据再采用（脚本已在信号里带这句提醒）。
- GPU 价格读数固定用 `on_demand` 中位口径；供给可售张数基数小于 5 张时不出信号（小样本百分比无意义），读数里仍能看到。
- `stock_margin.rzye` 近期为 NULL，融资读数一律走 `dms_extreme_daily` 的 `rzye_yi / margin_bp`。
- 主线趋势（`qreport_theme_trend / forecast_theme_trend`）样本不足 2 只不出信号；读数列表里仍在，要写就请手工说明样本小。
- 「未归主线」的个股不构成主线聚簇信号（它们没有共同主题），只进窗口计数。
- 业绩预告披露有季节节奏，窗口零新增是常态不是故障；连续 5 个交易日无新增才出低级提示。
- 扫描当天不算账：end 为今天时，新鲜度只要求昨天及更早的排期日（如 19:00 的复盘在 08:00 扫描时不该被判滞后）；历史回扫（end 早于今天）则严格要求 end 当天的产物必须存在。

## 四、怎么写「数据面扫描」这一节

固定三块，顺序不变：

1. **新鲜度一览**：一张小表——数据域 / 最新数据日 / 窗口内增量 / 状态（正常 / 滞后 / 长期未更新）。全正常的域合并成一两行也可以；**滞后与长期未更新的域必须逐行列出并说明原因**（如自动化停用、采集失败），这是本节的及格线。
2. **异动信号清单**：按域分组、高严重度在前。每条写法 = 一句话现象 + 关键数字 + 为什么值得看（或为什么不采用）。**禁止出现 rule_id、表名、字段名**——按下面对照表翻成人话。
3. **路由**：一两句把信号指到该去的地方——指向某份原报告（趋势复盘 / GPU 监控页）、或指向本报告的产业章。

交叉纪律：信号指向某条产业链时（如业绩聚簇、GPU 涨价），在该链章节里承接展开，数据面小节只写一句"见第 X 章"，不两边各写一遍。high 级信号必须进摘要。零信号是合法结果——写"本期各数据域无规则级异动"一句即可，不要硬凑。

## 五、rule_id → 人话对照（正文禁止出现 rule_id）

| rule_id | 报告里的说法 |
|---|---|
| JOURNAL_STALE / JOURNAL_DORMANT | 某产物没有按节奏更新 / 长期未更新（疑似停更） |
| DECK_STALE / DECK_MISSING | 站点卡组超过一天没刷新 / 卡组文件缺失 |
| ER_OUT_CLUSTER | 某条主线业绩报告集中被判剔除 |
| ER_QUALITY_CLUSTER | 某条主线集中出现业绩质量存疑 / 虚高 |
| ER_MISS_CLUSTER | 某条主线集中兑现低于预告 |
| ER_THEME_DOWN / EF_THEME_DOWN | 业绩口径下某主线趋势被下修 |
| ER_STALE / EF_STALE | 业绩判分 / 预告披露超过预期节奏没更新 |
| EF_STRONG_CLUSTER | 某条主线强档业绩预告聚簇（景气信号） |
| EF_WARN_SPIKE | 窗口内负向预告显著压过正向 |
| MACRO_STALE / MACRO_GAP | 宏观快照滞后 / 窗口内缺日 |
| TR_LIMIT_DOWN / TR_LIMIT_UP_HOT | 跌停占比抬升（恐慌参考）/ 涨停占比过热 |
| TR_AMT_SPIKE / TR_AMT_SHRINK | 显著放量 / 缩量 |
| TR_CR_JUMP | 头部成交集中度单日跳变 |
| TR_ENV_CHANGE | 成交额环境分档切换 |
| TR_STAR3_SWING / TR_TRANSITION | 高星主线数单日突变 / 主线状态集中迁移 |
| TR_MARGIN_DOWN | 融资余额连续多日下降 |
| TR_STALE | 复盘机判数据没覆盖最近交易日 |
| GPU_ALERT_* | 算力监控告警（涨价 / 跌价 / 供给扩张 / 收缩 / 库存宽松） |
| GPU_PRICE_7D / GPU_SUPPLY_7D | 某型号算力价格 / 可售量 7 日大幅变动 |
| GPU_TOKEN_TOP1 | token 消耗榜榜首集中度过高 |
| GPU_STALE | 算力价格观测滞后 |
| DC_SPREAD_MOVE | 某项信用利差 5 日明显走阔 / 收窄 |
| DC_EVENT_* | 信用监控事件触发（规则产物穿透） |
| DC_STALE | 信用观测滞后 |
| US_QQQ_MOVE / US_STALE | QQQ 单日大波动 / 美股观察池证据滞后 |

## 六、阈值在哪改

全部阈值集中在 `scripts/site_panels.py` 顶部 `RULES` 字典，每个键带注释。调阈值只影响信号触发，不影响读数本身。新增数据域 = 加一个 probe 函数 + 注册进 `pg_parts` / `file_parts` + 在本文档第二节补一行。

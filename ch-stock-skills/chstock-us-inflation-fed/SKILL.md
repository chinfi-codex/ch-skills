---
name: chstock-us-inflation-fed
description: 当用户要分析美国 CPI/PCE 通胀及细分子项、近 6/12 个月趋势和边际变化、核心 PCE 距联储 2% 目标还有多远、未来 1—3 个月通胀路径、FOMC 加息/降息/维持概率、Polymarket 或 Kalshi 利率定价、联储主席与委员最新发言/声明/纪要的政策意图，或要生成 shared 样式 HTML Dashboard 时使用此 skill。适用提问包括“美国通胀怎么看”“做一份 12 个月 CPI/PCE 与联储政策报告”“核心 PCE 什么时候回到 2%”“结合 Waller/Jefferson 最新讲话判断下次会议”“11 月 CPI 已出为什么没抓到”“把美国通胀分析做成网页”。脚本动态滚动取数，区分官方实绩、Nowcast、模型情景、讲话事实和意图推导；BLS 优先、FRED 兜底并检查镜像滞后。不用于中国宏观、单纯股债行情、个股估值、交易建议或替代正式数据终端。
---

# 美国通胀与联储政策

## 目标

1. **做什么**：产出可追溯的 12 个月 CPI/PCE evidence、2% PCE 目标与边际分析、3 个月情景预测、官员讲话意图推导和自包含 HTML。
2. **不做什么**：不把 Nowcast 当实绩；不在脚本里决定加息幅度或鹰鸽立场；不给交易建议。
3. **给谁用**：宏观研究员、关注美国通胀和联储路径的投资者、需要固定格式网页报告的使用者。

## 领域方法论

- **PCE 是目标，CPI 是高频结构证据。** 同比目标差距与月度动能要分开：环比降温时，同比仍可能因基数效应上升。
- **边际看三层**：本月环比相对上月的变化、3/6 个月年化差、非重叠子项减速广度。避免用重叠总项重复计数。
- **实际值优先于预测值。** BLS 已到新月份而 FRED 未更新时使用 BLS；某月出现官方实绩后，对应 Nowcast 必须退出该指标。
- **意图推导必须可追溯。** 先引用官方原文，再写条件式推导和置信度；非政策讲话不提取短期利率信号。
- 详细规则按需读 `references/methodology.md`、`references/speech_inference.md`、`references/source_notes.md`。

## 工作流程

### 1. 建立运行目录并采集

在 skill 根目录执行，`RUN_DIR` 使用 `outputs/<日期或运行ID>/`：

```bash
python3 scripts/collect_inflation.py --months 12 --output "$RUN_DIR/inflation.json"
python3 scripts/collect_nowcast.py --output "$RUN_DIR/nowcast.json"
python3 scripts/collect_fed_text.py --output "$RUN_DIR/fed_text.json" --text-dir "$RUN_DIR/fed_text"
python3 scripts/collect_fed_odds.py --output "$RUN_DIR/fed_odds.json"
```

只需原始通胀数据时可只运行第一个脚本。地区联储索引会增加耗时；排障或离线测试可加 `--no-regional`。

FRED 主机暂时不可达但有上一轮 `inflation.json` 时，可加 `--previous <上一轮/inflation.json>` 使用显式缓存降级。缓存只填缺失序列，首屏会标源失败和真实截止月；不要把缓存降级写成联网更新成功。

### 2. 先审数据，再写判断

查看 `inflation.json`：

- `latest_official_month` 与 `release_status`：总体/核心、SA/NSA 是否形成完整最新月。
- `source_health`：BLS 是否成功、FRED 是否 `STALE`、是否处于降级模式。
- `pce_latest_month`：PCE 与 CPI 发布节奏不同，不对齐是正常现象。

若用户声称新 CPI 已发布，重新运行采集器并核对官方月份；不要凭日历断言已发布，也不要用 Nowcast 补成实绩。

### 3. 模型填写 analysis 与报告

按 `references/analysis.schema.json` 写 `$RUN_DIR/analysis.json`，并按 `references/report_template.md` 写 `$RUN_DIR/report.md`。

- `pce_scenarios` 是模型给出的显式假设，脚本只负责指数与同比推算。
- `speaker_interpretations` 的 URL 必须来自本次 `fed_text.json`；`evidence` 写事实摘要，`inference` 写条件式推导，`confidence` 写高/中/低。
- `data_expectations` 必须与采集器官方月份一致；不一致会被拒绝，防止旧分析套用新数据。

### 4. 构建 evidence 并渲染

```bash
python3 scripts/build_evidence.py \
  --inflation "$RUN_DIR/inflation.json" \
  --nowcast "$RUN_DIR/nowcast.json" \
  --fed-text "$RUN_DIR/fed_text.json" \
  --fed-odds "$RUN_DIR/fed_odds.json" \
  --analysis "$RUN_DIR/analysis.json" \
  --output "$RUN_DIR/evidence.json"

python3 scripts/render_report_html.py \
  --input "$RUN_DIR/report.md" \
  --evidence "$RUN_DIR/evidence.json" \
  --fresh-inflation "$RUN_DIR/inflation.json" \
  --output "$RUN_DIR/report.html" --strict --gate
```

`--fresh-inflation` 是防止旧 evidence 被渲染成新报告的硬门禁，不要省略。

## 降级与排障

- BLS 失败、FRED 成功：可以出报告，但首屏必须显示降级与真实截止月。
- Nowcast 失败：保留官方实绩，删除预测段落或明确缺口，不编造预估值。
- 联储文本失败：不写官员意图，只使用已成功抓取的声明/纪要。
- 利率市场失败：省略概率图，不沿用旧概率冒充当前定价。
- 真实缺月保持 `null` 和断线；尤其不得前填 2025 年 10 月 CPI。

## 输出规范

| 维度 | 要求 |
|---|---|
| 默认窗口 | 12 个月实绩 + 3 个月情景预测 |
| 结构 | 模板 11 节，首屏先展示源状态和目标差距 |
| 数据标识 | `actual` / `nowcast` / `model_scenario` / `speech_fact` / `model_inference` |
| 风格 | 中文、结论先行、每条推导附条件与证伪点 |
| 数字 | 环比/同比用 %，变化量用 pp；3/6 个月年化不写成预测 |
| 引用 | 讲话、声明、纪要、Nowcast 与市场快照保留 URL 和时间戳 |
| 交付 | evidence.json、report.md、report.html、render-check-local.json |

## 示例

**输入**：做一份美国 12 个月 CPI/PCE 报告，以 2% PCE 为目标，结合最新联储发言预测三个月，并输出 HTML。

**执行**：四个采集器 → 检查源状态 → 写 analysis/report → build_evidence → strict + browser gate。

**输出摘要**：说明核心 PCE 当前目标差距、月度速度是否接近 0.165%、缺口在扩大还是收窄、政策基准与反向情景；附 HTML 和数据截止时间，不给买卖建议。

## 验证

```bash
python3 -m unittest discover -s tests -v
```

重点回归：BLS 新于 FRED、实绩覆盖 Nowcast、缺失不前填、动态日期、PCE 目标数学、概率归一化和讲话事实/推导分离。

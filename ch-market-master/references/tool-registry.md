# 全库工具登记表

主控能调的全部工具，按"什么时候调"分四层（L0 常驻取证、L1 按需补证、L2 派发长任务、L3 出口）。处置规则在 `arrival-and-dispatch.md`，这里只管"是什么、怎么调、有什么坑"。2026-11-28 盘点。

## 一、登记表

| skill（目录名） | 给主控什么 | 怎么调 | 层 | 联网 / 依赖 / 坑 |
|---|---|---|---|---|
| `a-stock-daily-market-sense`（dms） | 档位、四卡、主线生命周期、锚股——市场信号的主供应商 | 读成品：`market_state.py`、`upstream_digest.py`。补一个六档趋势态：`scripts/trend_state_card.py --asof YYYYMMDD`。全流程（受管）：在 skill 根目录走 runner，`daily.macro-risk-scorecard` → `daily.build-evidence --asof` → `daily.compute-theme-stats` → `report.finalize-markdown` → `report.render-html`，最后 `theme_lifecycle.py record` 落台账 | L0 / L1 / L2 | 联网；`TUSHARE_TOKEN`、`TAVILY_API_KEY`；**必须带 `ALPHA_DB_BACKEND=postgresql`**。另外三张卡的脚本会写库，别为拿读数去调 |
| `a-stock-pool-tracker` | 涨停池：哪条线有资金在试 | 读成品：`market_state.py` 的 pool 段（SQL 只读）。全流程九步：`pool_scan.py --output` → `pool_cli.py annotate` → `pool_track.py` → `pool_cli.py event/verdict` → `pool_capacity.py --date` → 重跑 track → `pool_cli.py review-signal` → `pool_review.py --strict` → `render_report_html.py` | L0 / L2 | 联网；`TUSHARE_TOKEN` 必需。`pool_cli.py` 的任何子命令都会先建表；`degraded=true` 表示没扫描，不等于没票入池 |
| `chstock-usmarket-report` | 隔夜美股与观察池 | 读成品：`site_panels` 美股域、日报摘要。补催化：`scripts/web_search.py "问题" --topic news --days 7`。重跑：`scripts/generate_report.py --no-sync [--enrich-tickers "A,B"]` | L0 / L1 / L2 | 联网；`TAVILY_API_KEY`；不登录飞书就加 `--no-sync`；Yahoo 会 403/429 降级 |
| `ch-news-reporter` | 地缘日报、AI 日报 | 读成品：`upstream_digest.py`。补采集：在 skill 根目录 `scripts/_shared/skill_runtime/runner.py --skill-root . run news.collect -- --date today --only-missing`。出刊：`news.prepare-evidence` → `report.finalize-markdown` → `report.render-html` | L0 / L1 / L2 | 联网；`JIN10_AUTH_TOKEN`（11-27 起返回 401）、`TAVILY_API_KEY` 等；必须在 skill 根目录下跑；`macro_daily` 主题已停更 |
| `chstock-macro-monitor`（name `macro-monitor`） | 盘中实时宏观 | `scripts/macro_monitor.py [all\|market\|china-macro\|cpi\|ppi\|soci\|pmi\|fx\|us-rates\|crypto\|energy] [--use-backup]`，结果打 stdout | L1 | 联网；`JIN10_AUTH_TOKEN`、`ALPHAVANTAGE_API_KEY`、`TUSHARE_TOKEN`；金十 MCP 要 httpx；`sources` 状态看 OK / ERROR / RATE_LIMITED |
| `chstock-market-telegraphs`（name `market-telegraph-fullfeed`） | 金十快讯全量原文 | `scripts/market_telegraph_fullfeed.py [--hours 2] [--limit N] [--format normalized] [--output P]` | L1 | 联网；免 key。只有金十，没有财联社 |
| `chstock-us-inflation-fed` | 美国 CPI/PCE、联储意图、FOMC 概率 | 四个采集器免 key：`collect_inflation.py --months 12 --output`、`collect_nowcast.py`、`collect_fed_text.py --text-dir`、`collect_fed_odds.py`。整份报告：`build_evidence.py`（五个入参全必填）→ `render_report_html.py --strict --gate` | L1 / L2 | 联网；必须在 skill 根目录下跑；Kalshi 报价常为空，Polymarket 为主 |
| `ch-gpu-compute-monitor` | AI 产业高频：租赁价与可售量 | 读成品：`site_panels` gpu 域。重算指标：`scripts/metrics.py --output evidence/gpu-<date>.json` | L0 / L1 / L2 | 联网；PG；冷启动 `usable=false` 是正确状态 |
| `ch-dc-credit-monitor` | AI 融资环境：信用利差 | 读成品：`site_panels` dc_credit 域。重算指标：`scripts/metrics.py --output evidence/dc-<date>.json` | L0 / L1 / L2 | 联网；PG；`--with-sec` 要 `SEC_CONTACT_EMAIL`；美股休市时数据日滞后属正常 |
| `a-stock-earnings-forecast` | 业绩预告判分 | 读成品：`site_panels` earnings_forecast 域。重扫：`scripts/forecast_scan.py --period YYYYMMDD [--no-tushare]` → `verdict.py context` / `record` → `render_period_html.py` | L0 / L2 | 联网；在工作目录下跑，产物写 `./reports/`；几分钟到二三十分钟 |
| `a-stock-quarterly-report` | 正式财报判分 | 读成品：`site_panels` earnings_report 域。重扫：`report_scan.py --period [--codes]` → `verdict.py` → `render_period_html.py` | L0 / L2 | 联网；`TUSHARE_TOKEN` 必需；首次约 30 分钟 |
| `a-stock-earnings-review` | 预告与正式报告合并研判、定价进度 | `scripts/season_merge.py --period`、`scripts/price_context.py --period --codes A,B` | L2 | 联网；在工作目录下跑；读上两个 skill 的 JSON |
| `us-ai-semi-earnings` | 美股 AI/半导体财报季 | 读台账：`chain_arrival` 的 usearn 域。重扫：`earnings_scan.py --frame CY2026Q3 [--no-av]`；读原文：`read_source.py transcript\|press-release\|search` | L0 / L1 / L2 | 联网；`SEC_CONTACT_EMAIL` 必需；Alpha Vantage 每天 25 次 |
| `a-stock-analyzer`（name `stock-ai-analyzer`） | 单只个股基本面深研 | `scripts/data_fetcher.py pack <code> --date A~B --evidence-out … --context-out … --module-context-dir …` → `thesis_scan.py` | L2 | 联网；`TUSHARE_TOKEN`；Deep 模式很重，派发前说清耗时 |
| `chstock-cninfo-announcement`（name `cninfo-announcement-search`） | 巨潮公告 | `scripts/cninfo_announcement_search.py --tabtype fulltext\|relation --date A~B --stock 300017 [--searchkey K] --output P` | L1 | 联网；免 key |
| `chstock-interactive-qa` | 互动易问答 | `scripts/interactive_qa_search.py (--keyword K \| --company 名) [--date-from] [--date-to] [--limit 20]` | L1 | 联网；免 key |
| `shared/web_search` | 联网核查的统一入口 | `multi_search.py`（Tavily / DeepSeek / 元宝三路，选型见其 README） | L1 | 联网；按引擎要 `TAVILY_API_KEY` 或 `DEEPSEEK_API_KEY` |
| `shared/yahoo_http` | Yahoo 行情加固 GET | `from yahoo_http import yahoo_get` | L1 | 联网；免 key |
| 金库 `system/tools/trend_state.py` | 决策仪表盘与规则武装表（纯读） | `python3 system/tools/trend_state.py --date YYYY-MM-DD` | L1 | PG；带 `ALPHA_DB_BACKEND=postgresql` |
| 金库 `system/tools/build_index.py` | 重建 wiki 与 journal 索引 | `python3 system/tools/build_index.py && python3 system/tools/build_index.py --check` | L3 | 构建期间不得并发跑 |
| 金库 `system/tools/refresh_site_deck.py` | 站点构建 + 指纹闸门 + 部署 + 记台账 | `env -u HTTP_PROXY -u HTTPS_PROXY -u ALL_PROXY -u NODE_OPTIONS python3 system/tools/refresh_site_deck.py --scope pages` | L3 | 禁止直调 `wrangler pages deploy`；只写自己的栏目与索引 |

暂时不用的出口：`notify_push`（推送）。主控的出口先定只走站点渲染部署。

## 二、主控自己的手

| 脚本 | 职责 | 只读 |
|---|---|---|
| `scripts/evidence_pack.py` | 一次取齐七个部分，落一份证据包，打摘要 | 是 |
| `scripts/chain_arrival.py` | 按调用时刻判各数据域到没到、Orca 任务跑成没 | 是（Orca 库以只读方式打开） |
| `scripts/upstream_digest.py` | 抽各上游报告的 hook 与关键块 | 是 |
| `scripts/market_state.py` | dms 落在 PG 与趋势卡里的机判读数 | 是 |
| `scripts/site_panels.py` | 九个数据域的读数与规则信号（`--compact`） | 是 |
| `scripts/macro_snapshot.py` | 宏观核心指标区间变动与数据健康 | 是 |
| `scripts/vault_delta.py` | 金库摄取增量、结论、催化事件、地缘台账 | 是 |
| `scripts/prev_verdict.py` | 上期的裁决块与触发器 | 是 |
| `scripts/validate_verdict.py` | 成稿契约校验 | 是 |
| `scripts/render_master_html.py` | 仪表盘式 HTML（站点出口） | 只写 `--output` 指定的文件 |

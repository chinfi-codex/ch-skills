# Orca 晨报任务提示词模板（主控接管 07:00 档时使用）

这份文件是部署素材，不是给模型读的方法论。把下面「提示词正文」整段贴进 Orca 的自动化任务（替换现在那条 07:00 晨报任务的提示词，或新建一条）。三处占位符按本机实际填——它们都是本机私有信息，只贴进 Orca，不要写回仓库：

- `{VAULT_ROOT}`：金库根目录，与 `config/local.env` 里 `ALPHAVAULT_ROOT` 的值相同
- `{SKILL_DIR}`：主控 skill 的安装目录（Orca 用的那个 Agent 品牌目录下）
- `{SITE_BASE}`：站点根地址（Cloudflare Pages 的正式域名）

切换前确认：`skill_sync.py` 已经把 `ch-market-master` 同步到 `{SKILL_DIR}`，且带上了 `scripts/_shared/`（db_core 与 html_report 捆绑副本）。rrule 仍是 `0 7 * * *`，时区 Asia/Shanghai。

---

## 提示词正文

【运行环境】本任务由 Orca 定时触发，无会话上下文，须自包含执行。工作目录固定为 {VAULT_ROOT}：开工第一件事 cd 到该目录，脚本导致 cwd 漂移时显式 cd 回来。数据库只用本地 PostgreSQL。结束时把本次结果摘要写进最终回复。

【任务】执行「市场主控研判」每日晨报流水线（全库信息链路整合：按调用时刻判断数据到货，在宏观信号与市场信号两块板上裁决环境档位、主线与触发器）。

【必须先读】以运行时读取的 {SKILL_DIR}/ 最新版为准：SKILL.md，以及它"参考索引"里标注为本流程必读的 references（arrival-and-dispatch、macro-signals、market-signals、synthesis、report-template、site-panels、qa-lessons）。本提示词只是触发器，不复制方法论。

【环境变量】每个 shell 开头都显式导出（非交互 shell 里没有这些变量，缺了数据库会被静默切到本地空库）：
- export ALPHAVAULT_ROOT={VAULT_ROOT}
- export ALPHA_DB_BACKEND=postgresql

【取证】python3 {SKILL_DIR}/scripts/evidence_pack.py --days 2
读它打印的摘要；再用 view --part <部分> 逐部分取读，不要一次把整包读进上下文。

【到货与派发】本次是无人值守运行：
- 补取（L1，秒到分钟的只读取数）允许；派发长任务（L2：重跑趋势复盘、涨停池、美股日报、业绩扫描、个股深研、新闻日报等会改台账或跑半小时的流程）一律不做。
- 关键产物缺失或任务失败：按 references/arrival-and-dispatch.md 第四节降级出稿——档位沿用上期、置信度标"低"、附加风险项加"数据缺口"，并在汇报里写明建议补跑哪个任务。
- 关键产物还在宽限期内：用上一期成品先出稿，报告头写明"某数据尚未到货，预计几点"。

【成稿】按 references/report-template.md 的晨报骨架写当日《市场主控研判》，frontmatter 必须符合 master-verdict/1 契约（裁决块、主线清单、触发器、上期结算、到货处置）。要点：
- 先用 prev_verdict 的结果做上期结算，再写本期；待定的触发器原样保留编号。
- 档位只取 dms 当日裁决为基线，主控只做"附加风险项是否封顶"的判断；升档只认市场轴。
- 触发器 1–6 条，每条的"如果"必须可观测（数字、日期或行情位）。
- 讲人话：不出现规则代号、字段名、结论编号；不出现独立的 --- 分隔行；不写买卖建议、目标价、交易指令。
- 正文 1500–6000 字。写完对照 references/qa-lessons.md 自查。

【落盘】写入 journal/产业跟踪/YYYY-MM-DD市场主控研判.md（frontmatter：title 与文件名同干、type: 产业跟踪、created / updated / sources: 实际引用证据条目数 / hook ≤130 中文字，写定后不改）。当日已有同名文件则覆盖更新。

【校验与渲染】
1. python3 {SKILL_DIR}/scripts/validate_verdict.py --report "journal/产业跟踪/YYYY-MM-DD市场主控研判.md"——不通过就改稿重跑，不得带着硬错误往下走。
2. python3 {SKILL_DIR}/scripts/render_master_html.py --report "journal/产业跟踪/YYYY-MM-DD市场主控研判.md" --evidence "{SKILL_DIR}/reports/YYYYMMDD/evidence.json" --output "site/industry-tracking/YYYY-MM-DD市场主控研判.html"
   （证据包路径以取证那一步打印的 file 为准。）

【上线】
1. 重建索引：python3 system/tools/build_index.py && python3 system/tools/build_index.py --check
2. 部署（去代理直连，vault 根目录）：env -u HTTP_PROXY -u HTTPS_PROXY -u ALL_PROXY -u NODE_OPTIONS python3 system/tools/refresh_site_deck.py --scope pages。若 wrangler fetch failed：先 curl 探直连，不通再按既有先例用代理预加载注入重试。禁止直调 wrangler pages deploy。
3. 验证：curl -sL {SITE_BASE}/industry-tracking/YYYY-MM-DD市场主控研判.html 返回 200 且页面含 mmb- 仪表盘标记；industry-tracking 列表页含当日条目。历史别名域名会假 200，不要用它判定上线。

【硬边界】只写 journal/产业跟踪 下当日的《市场主控研判》与索引；不写研究报告类目录、不碰台账 / 交易计划 / RAW 原文；不调用会改台账的长任务；site HTML 只能由渲染器产出、不手改；构建期间不得并发跑 build_index.py；临时文件放 /tmp 并在结束前清理。

【汇报】最终回复以四态之一的英文状态词开头，后接中文说明——下一期主控靠认这个词判断本任务跑没跑成：
- updated：来源数 / 档位（上期→本期）/ 触发器数 / 缺口与处置 / 部署地址 / 线上验证结果
- unchanged：与上期判断一致，说明依据
- skipped：依据（如非交易日且无新增证据）
- blocked：卡在哪一步、错误要点、是否部署了陈旧数据

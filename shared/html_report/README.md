# shared/html_report

仓库级 HTML 报告渲染框架。各报告型 skill 把 Markdown 研报 + JSON 证据包套成一份自包含的单页 HTML(图表不依赖外部 CDN)。

设计目标:**新 skill 出 HTML 只写一张"薄清单"**——怎么读自己的数据、画哪几张图——其余(命令行、Markdown→HTML、主题、校验、图表工具、染色/hero 装饰)全部由本包提供。

## 声明式组件计划（RenderPlan）

Agent 不直接写 SVG、HTML 或 ChartHook JS，而是选择已注册组件、提供命名数据集和稳定章节锚点。共享层负责参数校验、静态 SVG/HTML、浏览器增强、组件 manifest 和位置验收；现有 `ChartHook` / `StaticFigure` API 保留给尚未迁移的 skill。

```python
from html_report import RenderPlan

plan = RenderPlan(
    datasets={
        "members": {
            "columns": [{"key": "name", "label": "名称"}],
            "rows": [{"name": "示例"}],
        }
    },
    components=[{
        "id": "member-table",
        "type": "data_table",
        "purpose": "精确对照成员名称",
        "dataset": "members",
        "anchor": {"section": "hero", "placement": "section_end"},
        "options": {},
        "encoding": {},
        "empty_policy": "error",
        "on_missing_anchor": "error",
    }],
)
builder.add_render_plan(plan)
```

组件目录可用 `python3 -m html_report.component_registry` 查看，共 42 项：

- 内容展示：`prose` / `data_table` / `matrix_table` / `status_badge` / `callout` / `summary_hero` / `metric_grid` / `card_grid` / `disclosure` / `version_timeline`
- 趋势：`line_chart` / `normalized_line` / `xy_line_chart` / `log_line_chart` / `line_area_combo` / `sparkline`
- 比较：`bar_chart` / `diverging_bar` / `ranked_bar` / `stacked_bar` / `stacked_area` / `progress_scale`
- 关系与增强：`scatter_plot` / `heat_wall` / `range_band` / `reference_overlay` / `small_multiples`
- 状态与事件：`state_ribbon` / `state_matrix` / `event_timeline` / `event_calendar` / `lifecycle_swimlane` / `state_timeline`
- 语义组合：`ohlcv_chart` / `metric_row_board` / `valuation_band` / `credit_curve` / `credit_ladder` / `ordinal_position_map` / `tracking_history` / `master_detail_explorer` / `dashboard_deck`

每个注册条目都包含输入形态、参数白名单、必需参数、组合关系和关键约束；42 项均有真实静态渲染及最小样例测试。`reference_overlay` 必须引用前面已声明且支持叠加的图：折线类合并 `references`，`ohlcv_chart` 合并精确 `event_markers`，不支持的宿主直接报错；合并结果记录在计划返回的 `composed` 中。`small_multiples` 只承载同构子图。

计划遵循以下边界：

- 数据集由领域 adapter 准备，组件不读取 evidence、数据库或选择业务判断。
- 未知组件、未知参数、重复 ID、非有限数值、缺必需字段会在写 HTML 前失败。
- 缺失不转零、不前值补齐；`empty_policy=error|empty|omit` 必须显式。
- 锚点优先使用 `SectionContract` 的 section key。无 section key 的简版可在 `anchor.legacy_titles` 显式声明标题回退；两者都找不到时按 `on_missing_anchor` 处理，核心图默认失败而非追加到文末。
- 所有组件都有完整静态输出。`components.js` 只做筛选、详情、窗口切换和验收，不承担第二套绘图实现。
- `dataset="markdown"` 仅用于声明式正文装饰（hero、pill、折叠、版本和有序列表卡）；无 JS 时保留原 Markdown 内容。

## 一张薄清单长什么样（兼容 API）

```python
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parent / "_shared"))

from html_report import (
    HtmlReportBuilder, ChartHook, RenderJob,
    render_report, PillDecoration, HeroDecoration,
)

def add_arguments(parser):                 # 可选:本 skill 额外的命令行参数
    parser.add_argument("--evidence", default=None)

def build_job(args) -> RenderJob:          # 唯一要写的:读数据 + 选图表
    md = Path(args.input).read_text(encoding="utf-8")
    evidence = load_my_evidence(args.evidence)        # 域:自己的 evidence schema
    charts = extract_my_payload(evidence)             # 域:整形成 JS 好用的 payload
    builder = HtmlReportBuilder(title=args.title or Path(args.input).stem,
                                theme=args.theme, meta_text="…")
    builder.add_decoration(PillDecoration(MY_PILL_RULES))   # 词表是数据
    builder.add_decoration(HeroDecoration(heading_prefix="核心判断"))
    builder.add_chart_hook(ChartHook(name="my-charts", payload=charts, js=MY_CHARTS_JS))
    out = Path(args.output) if args.output else Path(args.input).with_suffix(".html")
    return RenderJob(markdown_text=md, builder=builder, output_path=out,
                     summary={"…": "打印到 stdout 的诊断字段"})

if __name__ == "__main__":
    raise SystemExit(render_report(
        description="Render … to static HTML.",
        build_job=build_job, add_arguments=add_arguments))
```

`render_report` 统一负责:解析 `--input/--output/--title/--theme/--no-validate/--strict/--gate`、读 Markdown、跑 `build_job`、以"校验失败转 warning 不阻断"的策略渲染(`--strict` 才硬失败)、写文件、打印 JSON 摘要、把异常收成 `error: …` + 退出码 1。`--gate` 强制文本保全校验，不能与 `--no-validate` 混用。

带渲染契约的报告可用 `render_check.py` 跑浏览器门禁。`site` / `online` 阶段必须传 local 审计里的 `--expect-build`，防止同一契约版本下的旧缓存误通过；真实浏览器模式依赖 `playwright` Python 包及 Chromium 浏览器。可用 `HTML_REPORT_CHROME_PATH` 指定已有 Chrome/Chromium；macOS 会优先复用 `/Applications/Google Chrome.app` 中的 Chrome。

报告若把 K 线、行情序列或其它 JSON 拆成同名外置资产，必须通过
`write_json_asset_bundle()` 写入，并把返回的 `asset_version` 注入页面请求
参数（`?v=<asset_version>`），同时使用 `fetch(..., {cache: "no-cache"})`
要求浏览器重验证。稳定文件名不能单独作为缓存身份；页面主体与分片必须
共享同一次构建的内容指纹。`verify_json_asset_bundle()` 用于构建后校验清单、
字节数与 SHA-256。

## 四层结构

| 层 | 模块 | 职责 |
|---|---|---|
| CLI | `cli.py` | `render_report` / `RenderJob`,吃掉每个 skill 重复的 argparse + main 编排 |
| 装饰 | `decorations.py` | `PillDecoration` / `HeroDecoration` / `CollapsibleUpdatesDecoration` / `TimelineDecoration`,数据驱动,机制只一份 |
| 图表 | `chartkit.js` (`window.CK`) + `ChartHook` | 共享 SVG/DOM 工具 + 各 skill 自带的画图 JS |
| 外壳 | `builder.py` `markdown_engine.py` `text_validator.py` `themes/` | HTML 骨架、Markdown→HTML、文本保全校验、CSS 主题 |

## 装饰:换词表不换代码

```python
PillDecoration(rules=[(r"^(成长股|成熟龙头)$", "pill"),
                      (r"^(强|高)$", "pill neg")])          # 表格单元格按正则染成 pill
HeroDecoration(heading_prefix="一句话盘面判断",
               collect_tags=("P",), max_blocks=3,
               stop_at_numbered=True, number_units="%|pct|倍",
               keyword_pattern="上证|创业板|科创50")          # 把摘要标题升格成 hero 卡
CollapsibleUpdatesDecoration()      # ## 更新 YYYY-MM-DD：摘要 → 折叠卡(默认最新展开)
TimelineDecoration()                # 顶部 日期|版本号 表 + 文末 版本变更记录 表 → 可点版本时间轴
```

活报告(同一报告随时间多轮更新)用后两个装饰:更新章节折叠成带日期徽标 + 一句话摘要的卡片(id 为 `upd-<date>`,供其它组件跳转),两张版本表合成一条时间轴(节点弹出该版本主要变更/关键数字,可跳转对应更新卡;时间轴挂上后隐藏顶部两列表,不足 2 个版本不动作)。**添加顺序**:CollapsibleUpdates 在 Hero 之前(hero 收集遇 section/aside/blockquote 停止,不会吞卡),Timeline 在两者之后。带 `.css` 的装饰由 `add_decoration` 自动合并样式。

裸 JS 逃生舱仍在:`builder.add_ui_decoration(js_string)`。

## 结构化 callout 块

`markdown_engine` 认识注册在 `_STRUCTURED_BLOCKS` 的多行块——`==深度调研发现｜徽标A｜徽标B` 与 `==跟踪事项｜ID｜类型｜状态：…`(以 `==` 行收尾),渲染成 `<aside class="<prefix>-card">`(头部徽标 + `标签：值` 行)。卡片 CSS 由使用该块的 skill 随 `extra_css` 提供;行内 `==文字==` 渲染成 `<mark>`。

## 图表工具 `window.CK`

builder 在有 ChartHook 时,自动在 base-UI 脚本之后、各 hook IIFE 之前注入一次 `chartkit.js`,暴露 `window.CK`。hook JS 不再各自重定义 `svgEl`,直接用:

- `CK.svgEl(name, attrs)` / `CK.svgText(x, y, text, anchor, color, size)`
- `CK.fmt.date(v)` / `CK.fmt.num(v, d)` / `CK.fmt.signedPct(v)` / `CK.num(v)`
- `CK.tooltip(card)` / `CK.moveTip(tip, card, e)`
- `CK.card(cls, title, sub)` / `CK.legend([[label, color], …])` / `CK.grid(cls)`
- `CK.metricGrid([{title, value, subtitle, signValue}, …])` / `CK.metricCard(spec)` —— KPI / 指标卡,样式在 theme 里
- `CK.horizontalBarCard({title, subtitle, rows:[{label, value, meta}], maxRows})` —— 通用横向涨跌条,样式在 theme 里
- `CK.findHeading(root, texts[, sel])` / `CK.findNextTable(heading)` / `CK.insertAfter(root, texts, node)`

通用图表类型和 CSS 放在 shared；skill 独有的格式化(价格精度、亿/万亿 除数)、字段映射和"画哪些行"仍留在各自 hook 里,因为这些是领域判断。

### ChartHook JS 协议

每个 hook 的 JS 在专属 IIFE 中执行,渲染器自动注入:

- `__payload` — 当前 hook 的 payload(已经 JSON.parse)
- `window.__chartData` — 整个 envelope `{ hookName: payload, … }`,供跨 hook 取数

## 主题

- `default`:AlphaVault 站点风格(Google Material)——冷白底 + Google 蓝 + 红绿涨跌,默认值。CSS 与 AlphaVault Site 的 `siteCss()` 同源(Google Sans、g-palette、Material 卡片/阴影、4 色 logo 点)
- `claude`:Claude.ai 暖色风格——奶油底 + 黏土橙(clay)强调 + 衬线(serif)标题,编辑器质感
- `print`:黑白衬线、A4 友好,适合导出 PDF 或邮件附件

新增主题:在 `themes/` 下放 `<name>.css`,`list_themes()` 自动发现。

## 同步路径

源码在 `shared/html_report/`。通过 `skill-sync.yaml` 的 `shared.bundles` 同步到目标 skill 的 `scripts/_shared/html_report/`(纯渲染型 skill),或随整个 `shared/` 进 `scripts/_shared/`(同时需要 `db_core` 的 skill)。各 skill 用文件头的 `sys.path` 片段引导导入:

```python
_BUNDLED = Path(__file__).resolve().parent / "_shared"
_DEV = Path(__file__).resolve().parents[2] / "shared"
sys.path.insert(0, str(_BUNDLED if _BUNDLED.exists() else _DEV))   # 装包后用 _shared,开发时回落仓库 shared/
```

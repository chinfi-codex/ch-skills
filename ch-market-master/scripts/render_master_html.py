#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
《市场主控研判》仪表盘渲染器（ch-market-master 的「排版层」，站点出口）。

把研判 Markdown 渲染成「先看结论、再读全文」的自包含 HTML。顶部是确定性生成的仪表盘，
三块从上到下：
  裁决卡    六个读数——档位（上期→本期）、宏观风险、趋势态、主线、触发器、置信度，全部来自 frontmatter
  证据到货  每个数据域一枚状态点，条尾跟关键缺口 / 今日待到，来自证据包的 parts.arrival
  触发器    每条触发器一张小卡：线型徽标 +「如果 → 就」+ 期限
下方是完整正文（Markdown 走 html_report 默认主题渲染，与产业链日报同款），一字不删：摘要照常
留在正文里，仪表盘作为静态图插在「摘要」标题之前。

只做排版：不取数、不判断、不改写任何文字，读数缺了就显示「—」；插进 HTML 的字符串一律转义。
成功后 stdout 打一行 JSON：{"output": 路径, "bytes": 大小, "deck": {"tiles", "domains", "triggers"}}。
<title> 原样用 frontmatter 的 title——站点构建脚本要从里面取日期。

输入（均为脚本或模型已经写好的产物）：
  --report   journal/产业跟踪/YYYY-MM-DD市场主控研判.md（必需；frontmatter 契约 master-verdict/1）
  --evidence evidence_pack.py 产出的证据包 JSON（可选；只读 parts.arrival）
  --output   输出 HTML 路径（必需；目录不存在会自动创建，除它之外不写任何文件）
  --theme    html_report 主题，默认 default

用法：
  python3 scripts/render_master_html.py \
    --report "journal/产业跟踪/2026-11-28市场主控研判.md" \
    --evidence reports/20261128/evidence.json \
    --output "site/industry-tracking/2026-11-28市场主控研判.html"

环境变量：无。依赖 PyYAML 解析 frontmatter；html_report 框架按「本 skill 的 scripts/_shared →
同级 ch-news-reporter 的 scripts/_shared → 仓库 shared/ → 已安装的 skill 目录」依次查找。

退出码：0 成功（证据包缺失、读不了或没有 parts.arrival 时，只跳过到货条并在 stderr 提醒一句）；
2 报告不存在或读不了、缺 frontmatter、frontmatter 不是合法 YAML、框架加载失败、输出写不进去；
1 其余渲染失败（例如框架的文本保全校验没过），这时不产出文件。
"""

from __future__ import annotations

import argparse
import html
import json
import re
import sys
from datetime import date, datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

try:
    import yaml
except ImportError as exc:  # pragma: no cover
    print(f"缺少 PyYAML，解析不了 frontmatter（pip3 install pyyaml）：{exc}", file=sys.stderr)
    sys.exit(2)

# --- 定位 html_report 框架（跨 skill 复用；每一项都是直接装着 html_report 包的目录）---
_SKILL_DIR = Path(__file__).resolve().parent.parent
_SIBLING_BUNDLE = Path("ch-news-reporter") / "scripts" / "_shared"
_HTML_REPORT_CANDIDATES = [
    _SKILL_DIR / "scripts" / "_shared",                # 本 skill 随包同步的捆绑副本
    _SKILL_DIR.parent / _SIBLING_BUNDLE,               # 同级 skill 的捆绑副本（与 render_brief_html.py 同一条路）
    _SKILL_DIR.parent / "shared",                      # 仓库开发态：shared/html_report 才是源
    Path("~/.workbuddy/skills").expanduser() / _SIBLING_BUNDLE,
    Path("~/.zcode/skills").expanduser() / _SIBLING_BUNDLE,
]
for _cand in _HTML_REPORT_CANDIDATES:
    if (_cand / "html_report" / "builder.py").is_file():
        sys.path.insert(0, str(_cand))
        break

try:
    from html_report.builder import HtmlReportBuilder  # noqa: E402
    from html_report.figures import StaticFigure  # noqa: E402
    from html_report.markdown_engine import render_markdown  # noqa: E402
except Exception as exc:  # pragma: no cover
    print("无法加载 html_report 框架（试过 "
          f"{[str(c) for c in _HTML_REPORT_CANDIDATES]}）：{exc}", file=sys.stderr)
    sys.exit(2)


# ---------------------------------------------------------------------------
# Markdown 切片（frontmatter 与仪表盘落点）
# ---------------------------------------------------------------------------
_FRONTMATTER_RE = re.compile(
    r"\A---[ \t]*\r?\n(?P<yaml>.*?)[ \t]*\r?\n---[ \t]*(?:\r?\n|\Z)", re.DOTALL)
_HEADING_RE = re.compile(r"<h[1-6]\b[^>]*>(.*?)</h[1-6]>", re.S | re.I)
_TAG_RE = re.compile(r"<[^>]+>")
_SUMMARY_HEADING = "摘要"


def split_frontmatter(text: str) -> Tuple[Dict[str, Any], str]:
    """拆出文件头的 YAML frontmatter，返回 (解析出的字典, 去掉头部后的正文)。

    没有 frontmatter 时返回 ({}, 全文)；YAML 解析失败、或解析出来不是键值映射时抛 ValueError。
    """
    found = _FRONTMATTER_RE.match(text)
    if not found:
        return {}, text
    raw = found.group("yaml")
    body = text[found.end():].lstrip("\r\n")
    if not raw.strip():
        return {}, body
    try:
        data = yaml.safe_load(raw)
    except Exception as exc:
        raise ValueError(f"frontmatter 不是合法 YAML（{type(exc).__name__}: {exc}）") from exc
    if not isinstance(data, dict):
        raise ValueError("frontmatter 顶层必须是键值映射")
    return data, body


def heading_texts(body: str) -> List[str]:
    """正文里各级标题的纯文本，顺序与渲染结果一致（框架插静态图时看到的就是这份文本）。"""
    return [html.unescape(_TAG_RE.sub("", m.group(1))).strip()
            for m in _HEADING_RE.finditer(render_markdown(body))]


def pick_anchor(heads: List[str]) -> Optional[str]:
    """仪表盘插在哪个标题之前：先是正好叫「摘要」的，再是标题里带「摘要」的，都没有就退到第一个标题。"""
    hits = [t for t in heads if t == _SUMMARY_HEADING] \
        or [t for t in heads if _SUMMARY_HEADING in t]
    return (hits or heads or [None])[0]


# ---------------------------------------------------------------------------
# 仪表盘 HTML 片段（确定性：只搬运 frontmatter 与证据包里已有的字段）
# ---------------------------------------------------------------------------
_TIER_LABEL = {"S": "进攻", "A": "标准", "B": "中性", "C": "防守", "D": "冰点布局"}
_MODE_LABEL = {"morning": "晨报", "weekly": "周报", "adhoc": "问答"}
_LINE_CLASS = {"撤退线": "retreat", "确认线": "confirm", "升级线": "upgrade",
               "兑现线": "realize", "观察线": "watch"}
# 到货状态 → 悬停提示里的状态词，词义照 chain_arrival.py 开头的说明；配色见 DECK_CSS 的 .mmb-st-*。
_ARRIVAL_LABEL = {
    "on_time": "已到货", "in_progress": "进行中", "no_change": "无变化", "not_fired": "未触发",
    "overdue": "逾期未到", "task_failed": "任务失败", "unknown": "未知", "on_demand": "按需取",
    "unscheduled": "无排期", "disabled": "已停用",
}
_HOLLOW_STATES = ("unknown", "unscheduled", "disabled")   # 这三种画空心点：没有可报的状态
_DASH = "—"
_DRIVER_MAX = 60       # 档位卡里 tier_driver 的截断长度
_LABEL_MAX = 18        # 到货条上短标签的上限
_STAR_MAX = 5          # 最多画几颗星


def _esc(value: Any) -> str:
    return html.escape(str(value))


def _text(value: Any) -> str:
    """标量转展示文本：None → 空串；YAML 解析出来的日期对象 → ISO 写法；其余按 str。"""
    if value is None:
        return ""
    if isinstance(value, datetime):
        return value.isoformat(sep=" ", timespec="seconds")
    if isinstance(value, date):
        return value.isoformat()
    return str(value)


def _clip(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _dicts(value: Any) -> List[Dict[str, Any]]:
    """契约里的对象列表（main_lines / triggers）：缺了当空列表，不是对象的条目直接跳过。"""
    return [item for item in (value if isinstance(value, list) else []) if isinstance(item, dict)]


def _scalars(value: Any) -> List[str]:
    """契约里的字符串列表（extra_risks）：缺了当空列表，写成单个标量时也当成一项。"""
    if value is None:
        return []
    items = list(value) if isinstance(value, (list, tuple)) else [value]
    return [text for text in (_text(item).strip() for item in items) if text]


def _stars(value: Any) -> Optional[int]:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _when(value: Any) -> str:
    """证据包里的时刻（2026-11-27T19:00）写成 2026-11-27 19:00。"""
    return re.sub(r"^(\d{4}-\d{2}-\d{2})T(?=\d{2}:)", r"\1 ", _text(value).strip())


def _short_label(label: str) -> str:
    """到货条上的短标签：括号里的补充说明不上条（完整标签留在悬停提示里），超长再截断。"""
    head = re.split(r"[（(]", label, 1)[0].strip()
    return _clip(head or label, _LABEL_MAX)


def _tile(label: str, value_html: str, sub_parts: Optional[List[str]] = None, cls: str = "") -> str:
    sub = '<div class="mmb-tile-s">' + "".join(sub_parts) + "</div>" if sub_parts else ""
    return (f'<div class="mmb-tile{cls}"><div class="mmb-tile-l">{_esc(label)}</div>'
            f'<div class="mmb-tile-v">{value_html}</div>{sub}</div>')


def _tier_tile(verdict: Dict[str, Any]) -> str:
    """档位卡：上期 → 本期 档位与档名，小字是 tier_driver，有附加风险时跟一枚警示标签。"""
    tier = _text(verdict.get("tier")).strip()
    prev = _text(verdict.get("tier_prev")).strip()
    if tier:
        value = _esc(tier)
        if prev:
            value = (f'<span class="mmb-tile-prev">{_esc(prev)}</span>'
                     f'<span class="mmb-arrow">→</span>' + value)
        if tier in _TIER_LABEL:
            value += f" {_esc(_TIER_LABEL[tier])}档"
    else:
        value = _DASH
    sub_parts: List[str] = []
    driver = _clip(_text(verdict.get("tier_driver")).strip(), _DRIVER_MAX)
    if driver:
        sub_parts.append(f"<span>{_esc(driver)}</span>")
    risks = _scalars(verdict.get("extra_risks"))
    if risks:
        sub_parts.append('<span class="mmb-warn">附加风险：' + _esc(" · ".join(risks)) + "</span>")
    return _tile("档位", value, sub_parts, cls=" mmb-tile-tier")


def verdict_tiles(meta: Dict[str, Any]) -> Tuple[str, int]:
    """裁决卡：六个读数一行，返回 (HTML, 卡片数)。"""
    verdict = meta.get("verdict") if isinstance(meta.get("verdict"), dict) else {}

    def plain(key: str) -> str:
        return _esc(_text(verdict.get(key)).strip() or _DASH)

    lines = _dicts(meta.get("main_lines"))
    # 主线卡只数还在场或观察中的；已退潮、已沉寂的列在正文里，不计入"几条主线"
    live = [line for line in lines if str(line.get("state") or "") not in ("退潮", "沉寂")]
    stars = [n for n in (_stars(line.get("stars")) for line in live) if n is not None]
    top = max(stars) if stars else None
    main_value = f"{len(live)} 条"
    if len(live) != len(lines):
        main_value += f'<span class="mmb-tile-suffix">（另 {len(lines) - len(live)} 条已退潮或沉寂）</span>'
    if top and top > 0:
        main_value += ('<span class="mmb-tile-suffix"> · 最高 '
                       f'<span class="mmb-stars">{"★" * min(top, _STAR_MAX)}</span></span>')
    n_triggers = len(_dicts(meta.get("triggers")))

    cards = [
        _tier_tile(verdict),
        _tile("宏观风险", plain("macro_risk")),
        _tile("趋势态", plain("trend_state")),
        _tile("主线", main_value),
        _tile("触发器", f"{n_triggers} 条"),
        _tile("置信度", plain("confidence")),
    ]
    return (f'<div class="mmb-block"><div class="mmb-bt">本期裁决</div>'
            f'<div class="mmb-tiles">{"".join(cards)}</div></div>'), len(cards)


def _domain_title(dom: Dict[str, Any], state: str, full_label: str, shortened: bool) -> str:
    """到货条的悬停提示：完整标签（被缩短时才重复一遍）｜状态｜排期 / 应到 / 实到 / 下次。"""
    artifact = dom.get("artifact") if isinstance(dom.get("artifact"), dict) else {}
    got = _text(artifact.get("as_of")).strip() if artifact.get("available") else ""
    when = " / ".join((
        "排期 " + (_when(dom.get("scheduled_at")) or _DASH),
        "应到 " + (_text(dom.get("expected_date")).strip() or _DASH),
        "实到 " + (got or _DASH),
        "下次 " + (_when(dom.get("next_run_at")) or _DASH),
    ))
    head = [full_label] if shortened else []
    head.append(_ARRIVAL_LABEL.get(state, _ARRIVAL_LABEL["unknown"]))
    return "｜".join(head) + "｜" + when


def arrival_strip(arrival: Dict[str, Any]) -> Tuple[str, int]:
    """证据到货条：每个域一枚状态点，条尾跟汇总与今日待到，返回 (HTML, 域数)；没有域就整块不出。"""
    domains = _dicts(arrival.get("domains"))
    if not domains:
        return "", 0
    chips: List[str] = []
    for dom in domains:
        state = _text(dom.get("state")).strip()
        full = " ".join(_text(dom.get("label")).split()) or _text(dom.get("key")).strip() or _DASH
        short = _short_label(full)
        known = state in _ARRIVAL_LABEL
        classes = "mmb-dom mmb-st-" + (state if known else "unknown")
        if known and state in _HOLLOW_STATES:
            classes += " mmb-hollow"
        label_cls = "mmb-dom-l mmb-crit" if dom.get("critical") is True else "mmb-dom-l"
        chips.append(
            f'<span class="{classes}" title="{_esc(_domain_title(dom, state, full, short != full))}">'
            f'<span class="mmb-dot"></span><span class="{label_cls}">{_esc(short)}</span></span>'
        )

    tail: List[str] = []
    summary = arrival.get("summary") if isinstance(arrival.get("summary"), dict) else {}
    gaps = _dicts(summary.get("gaps"))

    def gap_name(gap: Dict[str, Any]) -> str:
        return _short_label(" ".join(_text(gap.get("label")).split()) or _text(gap.get("key")).strip())

    if summary.get("critical_ready") is True:
        tail.append('<span class="mmb-sum mmb-sum-ok">关键产物已到齐</span>')
    elif summary.get("critical_ready") is False:
        names = [gap_name(g) for g in gaps if g.get("critical") is True] \
            or [gap_name(g) for g in gaps]
        names = [name for name in names if name]
        gap_text = "关键缺口：" + _esc("、".join(names)) if names else "关键产物未到齐"
        tail.append(f'<span class="mmb-sum mmb-sum-gap">{gap_text}</span>')
    due_items: List[str] = []
    for item in _dicts(summary.get("pending_today")):
        label = " ".join(_text(item.get("label")).split()) or _text(item.get("key")).strip()
        at = _text(item.get("at")).strip()
        due_items.append(label + ("@" + at if at else ""))
    if due_items:
        tail.append('<span class="mmb-pend">今日待到：' + _esc("、".join(due_items)) + "</span>")

    now = _when(arrival.get("now"))
    note = f'<span class="mmb-note">截至 {_esc(now)}</span>' if now else ""
    return (f'<div class="mmb-block"><div class="mmb-bt">证据到货{note}</div>'
            f'<div class="mmb-strip">{"".join(chips + tail)}</div></div>'), len(domains)


def trigger_cards(meta: Dict[str, Any]) -> Tuple[str, int]:
    """触发器卡：每条一张小卡，返回 (HTML, 条数)；没有触发器时整块不出。"""
    triggers = _dicts(meta.get("triggers"))
    if not triggers:
        return "", 0
    cards: List[str] = []
    for trig in triggers:
        line = _text(trig.get("line")).strip()
        badge_cls = f" mmb-line-{_LINE_CLASS[line]}" if line in _LINE_CLASS else ""
        top = f'<span class="mmb-badge{badge_cls}">{_esc(line or "触发器")}</span>'
        tid = _text(trig.get("id")).strip()
        if tid:
            top += f'<span class="mmb-trig-id">{_esc(tid)}</span>'
        due = _text(trig.get("due")).strip()
        cards.append(
            f'<div class="mmb-trig"><div class="mmb-trig-top">{top}</div>'
            f'<div class="mmb-trig-if">{_esc(_text(trig.get("if")).strip())}</div>'
            f'<div class="mmb-trig-then"><span class="mmb-arrow">→</span>'
            f'{_esc(_text(trig.get("then")).strip())}</div>'
            + (f'<div class="mmb-trig-due">期限：{_esc(due)}</div>' if due else "")
            + "</div>"
        )
    return (f'<div class="mmb-block"><div class="mmb-bt">触发器</div>'
            f'<div class="mmb-trigs">{"".join(cards)}</div></div>'), len(triggers)


# 随仪表盘片段一起注入的样式：类名全部带 mmb- 前缀，只用 div / span，不碰框架的 p / table / h* 规则。
# 面色与线色跟主题变量走（给兜底值），状态色是固定映射，所以写死。
DECK_CSS = """
.mmb-deck{font-size:13px;line-height:1.55;color:var(--ink-2,#3c4043)}
.mmb-block+.mmb-block{margin-top:14px;padding-top:12px;border-top:1px solid var(--line-2,#e8eaed)}
.mmb-bt{display:flex;align-items:center;gap:8px;flex-wrap:wrap;margin-bottom:8px;font-size:12px;font-weight:600;letter-spacing:.02em;color:var(--ink-3,#5f6368)}
.mmb-note{font-weight:400;font-size:11px;color:var(--ink-4,#9aa0a6)}
.mmb-arrow{padding:0 2px;font-weight:400;color:var(--ink-4,#9aa0a6)}
/* 裁决卡：档位卡宽一些，放得下 tier_driver */
.mmb-tiles{display:grid;grid-template-columns:1.7fr repeat(5,minmax(0,1fr));gap:8px}
.mmb-tile{display:flex;flex-direction:column;gap:2px;min-width:0;padding:9px 12px;background:var(--surface-2,#f8f9fa);border:1px solid var(--line-2,#e8eaed);border-radius:10px}
.mmb-tile-l{font-size:11px;color:var(--ink-4,#9aa0a6)}
.mmb-tile-v{font-size:17px;font-weight:700;line-height:1.35;color:var(--ink-1,#202124);overflow-wrap:anywhere}
.mmb-tile-prev{font-weight:500;color:var(--ink-3,#5f6368)}
.mmb-tile-suffix{font-size:12px;font-weight:400;color:var(--ink-3,#5f6368);white-space:nowrap}
.mmb-stars{font-size:13px;color:#f9ab00;letter-spacing:1px}
.mmb-tile-s{display:flex;flex-direction:column;gap:3px;font-size:11.5px;line-height:1.5;color:var(--ink-3,#5f6368);overflow-wrap:anywhere}
.mmb-warn{padding:0 8px;font-size:11px;font-weight:600;line-height:1.6;color:#b06b00;background:#fef7e0;border-radius:var(--pill,999px)}
@media (max-width:1020px){.mmb-tiles{grid-template-columns:repeat(3,minmax(0,1fr))}.mmb-tile-tier{grid-column:1 / -1}}
@media (max-width:480px){.mmb-tiles{grid-template-columns:repeat(2,minmax(0,1fr))}}
/* 证据到货条 */
.mmb-strip{display:flex;flex-wrap:wrap;align-items:center;gap:6px}
.mmb-dom{display:inline-flex;align-items:center;gap:6px;max-width:100%;padding:3px 10px;font-size:12px;line-height:1.5;color:var(--ink-2,#3c4043);background:var(--surface,#fff);border:1px solid var(--line-2,#e8eaed);border-radius:var(--pill,999px);cursor:help}
.mmb-dot{flex:none;width:8px;height:8px;border-radius:50%;background:var(--c,#9aa0a6)}
.mmb-hollow .mmb-dot{background:transparent;box-shadow:inset 0 0 0 2px var(--c,#9aa0a6)}
.mmb-dom-l{min-width:0;overflow-wrap:anywhere}
.mmb-crit{font-weight:600;color:var(--ink-1,#202124)}
.mmb-st-on_time{--c:#188038}
.mmb-st-in_progress{--c:#e37400}
.mmb-st-no_change{--c:#9aa0a6}
.mmb-st-on_demand{--c:#64849c}
.mmb-st-overdue,.mmb-st-not_fired,.mmb-st-task_failed{--c:#d93025}
.mmb-st-unknown{--c:#9aa0a6}
.mmb-st-unscheduled,.mmb-st-disabled{--c:#c4c9cc}
.mmb-sum{padding:3px 10px;font-size:12px;line-height:1.6;border-radius:var(--pill,999px)}
.mmb-sum-ok{color:#188038;background:#e6f4ea}
.mmb-sum-gap{color:#d93025;background:#fce8e6;font-weight:600}
.mmb-pend{font-size:12px;line-height:1.6;color:var(--ink-3,#5f6368)}
/* 触发器卡：五种线型各一个固定的低饱和色 */
.mmb-trigs{display:grid;grid-template-columns:repeat(auto-fill,minmax(250px,1fr));gap:8px}
.mmb-trig{display:flex;flex-direction:column;gap:5px;min-width:0;padding:9px 12px;background:var(--surface,#fff);border:1px solid var(--line-2,#e8eaed);border-radius:10px}
.mmb-trig-top{display:flex;align-items:center;justify-content:space-between;gap:8px}
.mmb-badge{display:inline-block;padding:0 8px;font-size:11px;font-weight:600;line-height:1.6;border-radius:var(--pill,999px);background:var(--lb,#f1f3f4);color:var(--li,#5f6368)}
.mmb-line-retreat{--lb:#fef7e0;--li:#b06b00}
.mmb-line-confirm{--lb:#e8f0fe;--li:#1a73e8}
.mmb-line-upgrade{--lb:#f3e8fd;--li:#8430ce}
.mmb-line-realize{--lb:#e1f5f8;--li:#0b7c8c}
.mmb-line-watch{--lb:#f1f3f4;--li:#5f6368}
.mmb-trig-id{font-family:var(--font-mono,ui-monospace,Menlo,monospace);font-size:11px;color:var(--ink-4,#9aa0a6)}
.mmb-trig-if{font-size:13px;line-height:1.55;color:var(--ink-3,#5f6368);overflow-wrap:anywhere}
.mmb-trig-then{font-size:13px;font-weight:500;line-height:1.55;color:var(--ink-1,#202124);overflow-wrap:anywhere}
.mmb-trig-then .mmb-arrow{color:var(--ink-3,#5f6368)}
.mmb-trig-due{align-self:flex-end;margin-left:auto;font-size:11px;color:var(--ink-4,#9aa0a6)}
"""


# ---------------------------------------------------------------------------
# 证据包
# ---------------------------------------------------------------------------
def load_arrival(evidence: Optional[str]) -> Optional[Dict[str, Any]]:
    """取证据包里的 parts.arrival；读不到就在 stderr 提醒一句并返回 None，不阻断渲染。"""
    if not evidence:
        return None
    path = Path(evidence).expanduser()
    try:
        pack = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeDecodeError, ValueError) as exc:
        print(f"证据包读不了，跳过到货条：{path}（{exc}）", file=sys.stderr)
        return None
    arrival = pack.get("parts", {}).get("arrival") if isinstance(pack, dict) else None
    if not isinstance(arrival, dict):
        print(f"证据包里没有 parts.arrival，跳过到货条：{path}", file=sys.stderr)
        return None
    return arrival


# ---------------------------------------------------------------------------
# 主流程
# ---------------------------------------------------------------------------
def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(
        description="市场主控研判渲染：顶部仪表盘（裁决卡 / 证据到货 / 触发器）+ 完整正文")
    ap.add_argument("--report", required=True, help="研判 Markdown（带 master-verdict/1 frontmatter）")
    ap.add_argument("--evidence", default=None,
                    help="evidence_pack.py 产出的证据包 JSON（可选，只读 parts.arrival）")
    ap.add_argument("--output", required=True, help="输出 HTML 路径（目录不存在会自动创建）")
    ap.add_argument("--theme", default="default", help="html_report 主题，默认 default")
    args = ap.parse_args(argv)

    report_path = Path(args.report).expanduser()
    if not report_path.is_file():
        print(f"报告不存在：{report_path}", file=sys.stderr)
        return 2
    out_path = Path(args.output).expanduser()
    if out_path.resolve() == report_path.resolve():   # 别把研判 Markdown 盖成 HTML
        print(f"--output 不能指向 --report 本身：{out_path}", file=sys.stderr)
        return 2
    try:
        text = report_path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeDecodeError) as exc:
        print(f"报告读不了：{report_path}（{exc}）", file=sys.stderr)
        return 2
    try:
        meta, body = split_frontmatter(text)
    except ValueError as exc:
        print(f"{exc}：{report_path}", file=sys.stderr)
        return 2
    if not meta:
        print(f"缺 frontmatter：{report_path}（文件需以 --- 开头并带 master-verdict/1 裁决块）",
              file=sys.stderr)
        return 2

    title = _text(meta.get("title")).strip() or report_path.stem
    mode = _text(meta.get("mode")).strip()
    meta_text = "｜".join(
        bit for bit in (_text(meta.get("type")).strip(), _MODE_LABEL.get(mode, mode)) if bit)

    verdict_html, tiles = verdict_tiles(meta)
    trigger_html, triggers = trigger_cards(meta)
    arrival = load_arrival(args.evidence)
    arrival_html, domains = arrival_strip(arrival) if arrival else ("", 0)
    if arrival and not domains:
        reason = _text(arrival.get("reason")).strip() or "原因未注明"
        print(f"证据包的 parts.arrival 里没有数据域（{reason}），跳过到货条", file=sys.stderr)
    deck_html = '<div class="mmb-deck">' + verdict_html + arrival_html + trigger_html + "</div>"

    anchor = pick_anchor(heading_texts(body))
    if anchor is None:
        print("正文里一个标题都没有：仪表盘只能排在文末", file=sys.stderr)
    try:
        builder = HtmlReportBuilder(title=title, theme=args.theme, meta_text=meta_text)
    except ValueError as exc:  # 主题名不存在
        print(f"{exc}", file=sys.stderr)
        return 2
    # 仪表盘插在「摘要」标题之前；正文原样交给框架，摘要不从正文里抽走
    builder.add_figure(StaticFigure(html=deck_html, anchor=(anchor or _SUMMARY_HEADING,),
                                    placement="before", css=DECK_CSS))
    try:
        out_html = builder.render(body)
    except RuntimeError as exc:  # 框架的文本保全校验没过
        print(f"渲染失败，未写出文件：{exc}", file=sys.stderr)
        return 1

    try:
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(out_html, encoding="utf-8")
    except OSError as exc:
        print(f"输出写不进去：{out_path}（{exc}）", file=sys.stderr)
        return 2
    print(json.dumps({
        "output": str(out_path),
        "bytes": out_path.stat().st_size,
        "deck": {"tiles": tiles, "domains": domains, "triggers": triggers},
    }, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())

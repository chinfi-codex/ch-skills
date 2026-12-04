#!/usr/bin/env python3
"""Render a ch-news-reporter Markdown report as a self-contained HTML page.

All the generic machinery — CLI parsing, Markdown→HTML, theming, the chart kit
(``window.CK``), text-preservation validation and the pill/hero decorations —
comes from the shared ``html_report`` package (synced into ``scripts/_shared/``
as part of the whole ``shared`` bundle this skill already gets for db_core).

This file owns only the news-reporter-specific bits: inferring the report
profile from the filename, the per-profile pill vocabulary, the "一句话结论"
hero card, optional probability charts, and the ai_daily two-axis figures —
all configured in report_profiles.yaml. There is no judgement here: HTML is a
presentation layer over the finished Markdown, it adds no new conclusions and
drops no body text (the shared validator enforces the latter).
"""

from __future__ import annotations

import json
import re
import sys
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

SCRIPT_ROOT = Path(__file__).resolve().parent
_BUNDLED_SHARED = SCRIPT_ROOT / "_shared"
_DEV_SHARED = SCRIPT_ROOT.parents[1] / "shared"
sys.path.insert(0, str(_BUNDLED_SHARED if _BUNDLED_SHARED.exists() else _DEV_SHARED))

from html_report import (  # noqa: E402
    HtmlReportBuilder,
    RenderJob,
    RenderPlan,
    SectionContract,
    SectionSpec,
    render_report,
)
from profile_config import DEFAULT_PROFILE_CONFIG, load_profile, load_profiles, render_config  # noqa: E402
from news_component_plan import (  # noqa: E402
    ai_components,
    geo_components,
    key_events_component,
    markdown_components,
    probability_component,
)


# --------------------------------------------------------------------------- #
# Profile detection (from the report filename, e.g. macro_daily_2026-05-19.md)
# --------------------------------------------------------------------------- #
def profile_prefixes(config_path: Path) -> list[str]:
    return sorted(load_profiles(config_path), key=len, reverse=True)


def infer_profile(stem: str, config_path: Path) -> Optional[str]:
    for prefix in profile_prefixes(config_path):
        if stem.startswith(prefix):
            return prefix
    return None


# --------------------------------------------------------------------------- #
# Per-profile pill vocabulary. Pills only fire on plain-text cells (the shared
# decoration skips cells that already contain markup, e.g. **bolded** ones), so
# these target the un-bolded category columns each report uses.
# --------------------------------------------------------------------------- #
MACRO_PILLS = [
    (r"^数据事件$", "pill violet"),
    (r"^政策表态$", "pill"),
    (r"^预期调整$", "pill warn"),
    (r"^二次解读$", "pill warn"),
    (r"^地缘影响$", "pill neg"),
    (r"^(高位|高)$", "pill neg"),
    (r"^中(性|位)?$", "pill warn"),
    (r"^低(位)?$", "pill pos"),
    (r"^(收紧|偏紧)$", "pill neg"),
    (r"^(宽松|偏松|降温)$", "pill pos"),
]

IRAN_PILLS = [
    (r"^W1$", "pill warn"),  # 封锁执行 / 代理战
    (r"^W2$", "pill neg"),   # 美伊直接军事对抗
    (r"^W3$", "pill neg"),   # 多战线扩大战
    (r"^W4$", "pill neg"),   # 核阈值 / 系统性战争
    (r"^De$", "pill pos"),   # 去升级 / 停火重建
    (r"^(升级|恶化)$", "pill neg"),
    (r"^(缓和|降级)$", "pill pos"),
    (r"^(僵持|维持)$", "pill warn"),
]

AI_PILLS = [
    (r"^(收敛|趋势|确认)$", "pill pos"),
    (r"^(热度|噪音|存疑)$", "pill warn"),
]

# 商业航天:主要落在「融资与 IPO 进度变化表」的状态列,以及正文里的进展/失利状态词。
# 状态词是这份报告的硬约束(已受理 / 已问询 / 静力试验 / 出厂评审各是各的意思),
# 上色的同时也在提醒模型不要把状态写混。
SPACE_PILLS = [
    (r"^(入轨成功|发射成功|回收成功|复用成功|首飞成功)$", "pill pos"),
    (r"^(注册|发行|上市|获批|中标|签约)$", "pill pos"),
    (r"^(在轨|出厂评审|总装测试|静力试验|试车|转运|进场)$", "pill"),
    (r"^(辅导备案|已受理|已问询|已递表)$", "pill"),
    (r"^(失利|失败|推迟|延期|中止|归零)$", "pill neg"),
    (r"^(待确认|未经证实|传闻)$", "pill warn"),
]

PILL_SETS = {
    "macro": MACRO_PILLS,
    "geopolitical": IRAN_PILLS,
    "ai": AI_PILLS,
    "space": SPACE_PILLS,
}


# --------------------------------------------------------------------------- #
# Generic probability chart (optional; needs a watchboard JSON).
# --------------------------------------------------------------------------- #
DEFAULT_PROBABILITY_LABELS = [("A", "A"), ("B", "B"), ("C", "C")]


def configured_probability_labels(render: dict[str, Any]) -> list[tuple[str, str]]:
    raw = render.get("probability_labels") or DEFAULT_PROBABILITY_LABELS
    labels: list[tuple[str, str]] = []
    for item in raw:
        if isinstance(item, dict) and item.get("key"):
            labels.append((str(item["key"]), str(item.get("label") or item["key"])))
        elif isinstance(item, (list, tuple)) and item:
            key = str(item[0])
            labels.append((key, str(item[1] if len(item) > 1 else key)))
    return labels or DEFAULT_PROBABILITY_LABELS


def load_probabilities(
    watchboard_path: Optional[Path],
    labels: list[tuple[str, str]],
) -> Optional[Dict[str, object]]:
    if watchboard_path is None or not watchboard_path.exists():
        return None
    try:
        wb = json.loads(watchboard_path.read_text(encoding="utf-8"))
    except (ValueError, OSError):
        return None
    frame = wb.get("frame") if isinstance(wb, dict) else None
    probs = (frame or {}).get("probabilities") if isinstance(frame, dict) else None
    if not isinstance(probs, dict):
        return None
    clean: Dict[str, float] = {}
    for key, _label in labels:
        try:
            clean[key] = float(probs[key])
        except (KeyError, TypeError, ValueError):
            continue
    if not clean:
        return None
    return {
        "probabilities": clean,
        "path": str((frame or {}).get("path") or ""),
        "labels": [{"key": key, "label": label} for key, label in labels],
    }


PATH_PROB_JS = r"""
const probs = (__payload.probabilities) || {};
// Path keys are semantic identifiers, not one-letter display prefixes. v2 uses
// W1/W2/W3/W4/De, so truncating to the first character makes every W path lose
// its active highlight and mislabels the card as merely "W".
const curPath = String(__payload.path || "").trim();
const root = document.getElementById("report-body");
if (!root) return;
const labels = (__payload.labels || []).map(r => [String(r.key || ""), String(r.label || r.key || "")]);
const rows = labels.filter(r => r[0] && Number.isFinite(Number(probs[r[0]])));
if (!rows.length) return;

// anchor right after the 一句话结论 hero card, else after the first heading
const anchor = root.querySelector(".summary-card") || root.querySelector("h2, h3");
if (!anchor) return;

const grid = CK.grid("chart-grid");
const card = CK.card("chart-card", "路径概率", curPath ? `当前路径 ${curPath}` : "");
const palette = ["var(--pos)", "var(--orange)", "var(--neg)", "var(--accent)", "var(--violet)"];
const W = 480, padL = 88, padR = 52, padT = 12, rowH = 34;
const H = padT * 2 + rows.length * rowH;
const trackW = W - padL - padR;
const svg = CK.svgEl("svg", { viewBox: `0 0 ${W} ${H}`, role: "img" });
rows.forEach((r, i) => {
  const [key, label] = r;
  const v = Number(probs[key]) || 0;
  const y = padT + i * rowH;
  const barW = Math.max(1, trackW * (v / 100));
  const active = key === curPath;
  const color = palette[i % palette.length];
  svg.appendChild(CK.svgText(padL - 8, y + 17, label, "end", "var(--ink-3)", 12));
  svg.appendChild(CK.svgEl("rect", { x: padL, y: y + 5, width: trackW.toFixed(1), height: 18, rx: 4, fill: "var(--accent-soft)", opacity: 0.3 }));
  svg.appendChild(CK.svgEl("rect", { x: padL, y: y + 5, width: barW.toFixed(1), height: 18, rx: 4, fill: color, opacity: active ? 1 : 0.6 }));
  svg.appendChild(CK.svgText(padL + barW + 7, y + 18, v + "%", "start", active ? "var(--ink-2)" : "var(--ink-4)", 12));
});
card.appendChild(svg);
grid.appendChild(card);
anchor.after(grid);
if (window.__render) {
  window.__render.attest("profile-probabilities", {
    el: grid, rendered: 1, matched: 1, expected: 1, unmatched: []
  });
}
"""


# --------------------------------------------------------------------------- #
# ai_daily two-axis figures (optional; needs a watchboard JSON, and PostgreSQL
# for the cross-day parts). Static SVG rather than a ChartHook so the charts
# survive readers that block inline scripts — pushplus / WeChat being the ones
# these reports actually get read in.
# --------------------------------------------------------------------------- #
DATE_RE = re.compile(r"(\d{4}-\d{2}-\d{2})")


def report_date(watchboard: Dict[str, Any], stem: str) -> Optional[str]:
    for candidate in (str(watchboard.get("as_of") or ""), stem):
        found = DATE_RE.search(candidate)
        if found:
            return found.group(1)
    return None


def load_state_history(
    profile_name: str, end_date: Optional[str], days: int
) -> List[Tuple[str, Dict[str, Any]]]:
    """Oldest→newest (date_key, payload) for the trailing window.

    Best-effort: any database problem degrades to an empty history, which drops
    the migration band and the movement arrows but keeps the map itself.
    """
    if not end_date or days < 2:
        return []
    try:
        from db_adapter import get_connection, get_report_state_series  # noqa: E402

        start = (date.fromisoformat(end_date) - timedelta(days=days - 1)).isoformat()
        with get_connection() as conn:
            rows = get_report_state_series(conn, profile_name, start, end_date)
    except Exception:  # noqa: BLE001 — charts must never break the render
        return []
    history: List[Tuple[str, Dict[str, Any]]] = []
    for row in rows:
        raw = row.get("payload")
        payload = raw if isinstance(raw, dict) else json.loads(str(raw or "{}"))
        if isinstance(payload, dict):
            history.append((str(row.get("date_key")), payload))
    return history


def _load_watchboard(path_value: Optional[str]) -> Optional[Dict[str, Any]]:
    if not path_value:
        return None
    path = Path(path_value)
    if not path.exists():
        return None
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (ValueError, OSError):
        return None
    return payload if isinstance(payload, dict) else None


def load_axis_figures(
    args, profile_name: Optional[str], profile_render: Dict[str, Any], stem: str
) -> List[Any]:
    if not (profile_render.get("axis_chart") and args.watchboard and profile_name):
        return []
    path = Path(args.watchboard)
    if not path.exists():
        return []
    try:
        watchboard = json.loads(path.read_text(encoding="utf-8"))
    except (ValueError, OSError):
        return []
    if not isinstance(watchboard, dict):
        return []
    from ai_axis_charts import build_figures  # noqa: E402

    history = load_state_history(profile_name, report_date(watchboard, stem), args.history_days)
    return build_figures(watchboard, history)


# --------------------------------------------------------------------------- #
# geopolitical_daily dashboard (path board + nodes timeline + key events).
# Static figures like the ai_daily ones; history comes from report_state so the
# board can show day-over-day probability moves and a trailing sparkline.
# --------------------------------------------------------------------------- #
def load_path_board_figures(
    args, profile_name: Optional[str], profile_render: Dict[str, Any], stem: str
) -> Tuple[List[Any], Optional[Dict[str, Any]]]:
    if not (profile_render.get("path_board") and args.watchboard and profile_name):
        return [], None
    path = Path(args.watchboard)
    if not path.exists():
        return [], None
    try:
        watchboard = json.loads(path.read_text(encoding="utf-8"))
    except (ValueError, OSError):
        return [], None
    if not isinstance(watchboard, dict):
        return [], None
    from geo_path_board import build_geo_figures  # noqa: E402

    day = report_date(watchboard, stem)
    history = load_state_history(profile_name, day, args.history_days)
    labels = configured_probability_labels(profile_render)
    return build_geo_figures(watchboard, history, labels, day), watchboard


# --------------------------------------------------------------------------- #
# Title / meta derived from the report's H1 line (e.g. "# 每日宏观日报 | 2026-05-19").
# --------------------------------------------------------------------------- #
def derive_title_meta(
    markdown_text: str,
    stem: str,
    profile_name: Optional[str],
    profile: Optional[dict[str, Any]],
) -> Tuple[str, str]:
    h1 = ""
    for line in markdown_text.splitlines():
        if line.startswith("# "):
            h1 = line[2:].strip()
            break
    name, date = (stem, "")
    if h1:
        parts = [p.strip() for p in h1.split("|", 1)]
        name = parts[0] or stem
        date = parts[1] if len(parts) > 1 else ""
    label = str((profile or {}).get("title") or profile_name or "")
    meta_bits = [bit for bit in [label if label and label != name else "", date] if bit]
    return name, " · ".join(meta_bits)


# --------------------------------------------------------------------------- #
# Thin manifest.
# --------------------------------------------------------------------------- #
def add_arguments(parser) -> None:
    parser.add_argument(
        "--config", default=str(DEFAULT_PROFILE_CONFIG), help="Report profiles YAML path."
    )
    parser.add_argument(
        "--profile",
        default=None,
        help="Report profile. Defaults to the prefix inferred from the input filename.",
    )
    parser.add_argument(
        "--watchboard",
        default=None,
        help="Optional watchboard JSON. Profiles can enable a probability chart "
             "or the ai_daily two-axis figures in config.",
    )
    parser.add_argument(
        "--history-days",
        type=int,
        default=16,
        help="Trailing window (days) of report_state used by the ai_daily migration band.",
    )


def output_id_for_report(profile_name: Optional[str], stem: str) -> str:
    brief = stem.endswith("_brief")
    mapping = {
        "ai_daily": "ai-daily-html",
        "macro_daily": "macro-brief-html" if brief else "macro-daily-html",
        "geopolitical_daily": (
            "geopolitical-brief-html" if brief else "geopolitical-daily-html"
        ),
        "space_daily": "space-daily-html",
    }
    return mapping.get(str(profile_name or ""), "")


def load_output_contract(profile_name: Optional[str], stem: str) -> Optional[SectionContract]:
    output_id = output_id_for_report(profile_name, stem)
    if not output_id:
        return None
    plan_path = SCRIPT_ROOT.parent / "gate-plan.json"
    try:
        plan = json.loads(plan_path.read_text(encoding="utf-8"))
        output = plan["outputs"][output_id]
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise RuntimeError(f"cannot load compiled output contract {output_id!r}: {exc}") from exc
    raw_contract = output.get("contract") or {}
    sections = []
    for raw in raw_contract.get("sections") or []:
        level = raw.get("level")
        sections.append(
            SectionSpec(
                key=str(raw["key"]),
                patterns=[str(item) for item in raw.get("patterns") or []],
                required=bool(raw.get("required", True)),
                level=int(level) + 1 if level is not None else None,
            )
        )
    return SectionContract(
        version=str(output.get("contract_version") or "1"),
        sections=sections,
        order=str(raw_contract.get("order") or "any"),
    )


def build_job(args) -> RenderJob:
    input_path = Path(args.input)
    output_path = Path(args.output) if args.output else input_path.with_suffix(".html")
    markdown_text = input_path.read_text(encoding="utf-8")
    config_path = Path(args.config)
    profile_name = args.profile or infer_profile(input_path.stem, config_path)
    profile = load_profile(profile_name, config_path) if profile_name else None
    profile_render = render_config(profile or {}) if profile else {}
    title_name, meta_text = derive_title_meta(markdown_text, input_path.stem, profile_name, profile)
    title = args.title or title_name
    contract = load_output_contract(profile_name, input_path.stem)

    builder = HtmlReportBuilder(
        title=title, theme=args.theme, meta_text=meta_text, contract=contract
    )
    pill_set = str(profile_render.get("pill_set") or "")
    pill_rules = PILL_SETS.get(pill_set)
    plan_components = markdown_components(pill_rules or [])
    plan_datasets: Dict[str, Any] = {}

    board_figure_count = 0
    if bool(profile_render.get("path_board")):
        watchboard = _load_watchboard(args.watchboard)
        if watchboard is not None and profile_name:
            day = report_date(watchboard, input_path.stem)
            history = load_state_history(profile_name, day, args.history_days)
            board_components, board_datasets = geo_components(
                watchboard, history, configured_probability_labels(profile_render), day
            )
            plan_components.extend(board_components)
            plan_datasets.update(board_datasets)
            board_figure_count = len(board_components)
        # The ordered list remains the no-JS source; the plan only enhances it.
        plan_components.append(key_events_component())

    chart_added = False
    if bool(profile_render.get("probability_chart")) and not board_figure_count:
        wb_path = Path(args.watchboard) if args.watchboard else None
        payload = load_probabilities(wb_path, configured_probability_labels(profile_render))
        if payload is not None:
            probability, probability_dataset = probability_component(payload)
            plan_components.append(probability)
            plan_datasets.update(probability_dataset)
            chart_added = True

    axis_figure_count = 0
    if bool(profile_render.get("axis_chart")) and profile_name:
        watchboard = _load_watchboard(args.watchboard)
        if watchboard is not None:
            history = load_state_history(
                profile_name, report_date(watchboard, input_path.stem), args.history_days
            )
            axis_components, axis_datasets = ai_components(watchboard, history)
            plan_components.extend(axis_components)
            plan_datasets.update(axis_datasets)
            axis_figure_count = len(axis_components)

    builder.add_render_plan(RenderPlan(components=plan_components, datasets=plan_datasets))

    return RenderJob(
        markdown_text=markdown_text,
        builder=builder,
        output_path=output_path,
        summary={
            "profile": profile_name,
            "pills": bool(pill_rules),
            "probability_chart": chart_added,
            "path_board_figures": board_figure_count,
            "axis_figures": axis_figure_count,
        },
    )


if __name__ == "__main__":
    raise SystemExit(
        render_report(
            description="Render a ch-news-reporter Markdown report to static HTML.",
            build_job=build_job,
            add_arguments=add_arguments,
        )
    )

"""Deterministic Markdown-side checks for the DMS output contract.

The HTML section contract proves that anchors exist.  This module checks the
parts that only exist before rendering: declared degradations, their evidence,
dynamic 3.2 headings, highlighted judgment paragraphs and numeric provenance.
It returns an audit payload suitable for embedding in the render manifest and
raises ``ContractError`` for hard failures.
"""

from __future__ import annotations

from bisect import bisect_left
from collections.abc import Mapping
import math
import argparse
import json
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Iterable, List, Sequence, Tuple

SCRIPT_ROOT = Path(__file__).resolve().parent
_BUNDLED_SHARED = SCRIPT_ROOT / "_shared"
_DEV_SHARED = SCRIPT_ROOT.parents[2] / "shared"
sys.path.insert(0, str(_BUNDLED_SHARED if _BUNDLED_SHARED.exists() else _DEV_SHARED))

from html_report.contract import ContractError, SectionContract, SectionSpec, strip_numbering
from html_report.markdown_engine import render_markdown, strip_front_matter


_MD_HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*$", re.MULTILINE)
_TABLE_SEPARATOR_RE = re.compile(r"^\s*\|?\s*:?-+:?\s*(?:\|\s*:?-+:?\s*)*\|?\s*$")
_NUMBER_RE = re.compile(r"(?:(?<!\d)[+-])?(?:\d{1,3}(?:,\d{3}(?!\d))+|\d+)(?:\.\d+)?%?")
_NEGATION_GUARD = r"(?<!不构成)(?<!请勿)(?<!切勿)(?<!不宜)(?<!勿)(?<!并非)(?<!无)(?<!未)(?<!非)(?<!不)"
_TRADE_ACTION = r"(?:(?<!净)(?:买入|卖出)|加仓|止损)"
_INSTRUCTION_PREFIX = r"(?m)^[ \t]*(?:(?:[-*]|\d+[.、)])\s*)?(?:\*\*)?"
_FORBIDDEN_ADVICE_PATTERNS = {
    "actionable_trade_instruction": re.compile(
        _NEGATION_GUARD
        + r"(?:建议读者|建议投资者|我们建议|操作建议|交易建议|可考虑|应当|应该|宜|请|务必)"
        + r"(?:(?!不构成|请勿|切勿|不宜|勿|并非|无|未)[^。；\n]){0,24}"
        + _TRADE_ACTION
    ),
    "direct_trade_instruction": re.compile(
        _INSTRUCTION_PREFIX + _TRADE_ACTION + r"(?:\*\*)?(?:[：:\s]|$)"
    ),
    "standalone_price_target": re.compile(
        _INSTRUCTION_PREFIX + r"(?:目标价|止损价)(?:\*\*)?\s*(?:为|设为|看到|上看|下看|[:：])?"
        + r"\s*(?:人民币|[¥￥$])?\s*\d"
    ),
}
# 前瞻轴输出的是条件分布，不是预测。这几种写法把「历史上 N 次同类日之后……」
# 压缩成了一句去掉样本与基准的断言，正是 forward_odds.md 明令禁止的。
_FORBIDDEN_FORECAST_PATTERNS = {
    "bare_probability_claim": re.compile(
        _NEGATION_GUARD + r"(?:大概率|多半|基本上?)(?:会|将|要)?(?:上涨|反弹|回升|走强|下跌|回落|走弱)"
    ),
    "imminent_move_claim": re.compile(
        _NEGATION_GUARD + r"(?<!交叉)(?:反弹|下跌|回调|拐点|见底|见顶)(?:在即|已至|确认了?)"
    ),
}
_NUMERIC_EVIDENCE_KEYS = {
    "amount_concentration",
    "market_trend",
    "money_effect_samples",
    "volume_decline_samples",
    "feature_group_analysis_samples",
}
# 数值出处不止 evidence 一处：主题级统计由 theme_group_stats.py 单独算进
# module_context_<日期>/，M3/M4 交叉检查也一样。它们同样是脚本产物，却曾因为
# 不在取数集里而被判成「编造」——2026-08-19 的 27.45%、5.43% 就是这么被从
# 表格里赶进正文的。取数集按文件名前缀扩容，未知文件不自动纳入。
_AUX_PROVENANCE_GLOBS = (
    "module3_theme_stats.json",
    "module3_theme_map.json",
    "assembled_checks.json",
    # 产业趋势波段(2.x)：宏观风险记分卡的油价/美债/汇率读数与 evidence 同等可信，
    # 由 daily.macro-risk-scorecard 写入 module_context_<日期>/。
    "macro_risk_scorecard.json",
    # dms/2.4.0 第 4 章双轨：估值锚定与流动性扫描读数。
    "valuation_anchor.json",
    "liquidity_scan.json",
)
# 模型自建分组的派生聚合列：3.1 的风险类型是模型当场分的组，模板要求填组内
# 中位数，而偶数样本的中位数按定义要取中间两值的平均——这个数 evidence 里本来
# 就不会有。硬判会逼出「3.85 / 4.25」这种并列写法，所以只在这一节降为软告警。
_DERIVED_AGGREGATE_SECTIONS = ("m4_risk_types",)
_DERIVED_AGGREGATE_SUBSECTION_RE = re.compile(
    r"^#{1,4}[ \t]*(?:\d+(?:[.、]\d+)*[.、]?[ \t]*)?风险类型归纳(?:[（(][^\n）)]*[）)])?[ \t]*\n(.*?)(?=^#{1,4}[ \t]|\Z)",
    re.M | re.S,
)
# 数字限流针对的是判断段里的读数密度，不是模板强制的结构块。以下几类整段跳过：
# frontmatter、正文前的元信息、1.1 那张必须逐项照抄的状态卡、以及判据/口径声明。
_DEFINITION_PREFIXES = (
    "判据", "判定规则", "数据源", "数据基础", "分层口径", "口径", "字段口径",
    "时间口径", "来源", "注", "说明", "预筛", "前高折扣",
)
_CARD_BULLET_RE = re.compile(r"^[-*]\s*(?:\*\*)?([^*：:]+?)(?:\*\*)?\s*[：:]")
_STATE_CARD_LABELS = {
    "趋势状态", "前瞻轴", "极值状态", "成交额集中度", "极值轴", "计数器", "当日阈值", "相位证据", "升档说明",
    "近 5 日轨迹", "解除进度",
}
_BULLET_RE = re.compile(r"^[-*+]\s+|^\d+[.、)]\s+")
_THRESHOLD_RE = re.compile(r"[<>≤≥]")
# 窗口标签与时间戳不是读数：「5 日均」「20 日线」「120 日高点」「09:31」
# 「2026-08-19」都只是坐标，计进限流会让每段都超标。
_DATE_TOKEN_RE = re.compile(r"(?<!\d)(?:\d{4}-)?(?:0?[1-9]|1[0-2])-(?:0[1-9]|[12]\d|3[01])(?![\d%])")
_CLOCK_TOKEN_RE = re.compile(r"(?<!\d)\d{1,2}:\d{2}(?::\d{2})?")
_WINDOW_TOKEN_RE = re.compile(
    r"(?<![\d.])\d+(?:\.\d+)?\s*(?:个交易日|个月|个季度|日线|日均|日|天|周|月|年|季度)"
)
# 指数名里的数字也不是读数：科创50、沪深300、中证1000、国证2000、300成长。
_UNIT_SUFFIX = r"(?:[%亿万倍家只个日月年天周次条股元笔]|pct\b|bp\b)"
_NAME_NUMBER_RE = re.compile(
    rf"(?:科创|中证|沪深|国证|上证|深证|创业板)(?:2000|1000|800|500|300|100|50)(?![\d.])(?!{_UNIT_SUFFIX})"
    r"|300(?:成长|价值)", re.I
)


def _report_body(text: str) -> str:
    lines = []
    fence = None
    for line in strip_front_matter(text).splitlines():
        marker = re.match(r"^\s*(`{3,}|~{3,})", line)
        if fence:
            if line.strip().startswith(fence) and not line.strip().strip(fence[0]):
                fence = None
            lines.append("")
        elif marker:
            fence = marker[1]
            lines.append("")
        else:
            lines.append(line)
    return "\n".join(lines)


@dataclass(frozen=True)
class MarkdownSection:
    level: int
    title: str
    stripped: str
    body: str


def validate_dms_content(
    markdown_text: str,
    evidence: Mapping[str, Any],
    contract: SectionContract,
    aux_payloads: Sequence[Tuple[str, Any]] | None = None,
) -> Dict[str, Any]:
    """Validate DMS Markdown and return the content-contract audit payload.

    ``aux_payloads`` are ``(label, payload)`` pairs of *other* deterministic
    script outputs whose numbers are just as legitimate as evidence's — see
    ``_AUX_PROVENANCE_GLOBS``.  Passing none keeps the old evidence-only scope.
    """
    # Reuse the same renderer and resolver as the eventual HTML build.  This
    # makes heading existence/order/level failures part of one hard verdict.
    contract.stamp(render_markdown(markdown_text))
    markdown_text = _report_body(markdown_text)
    sections = _resolve_markdown_sections(markdown_text, contract.sections)
    problems: List[str] = []
    warnings: List[Dict[str, Any]] = []
    degraded: List[Dict[str, Any]] = []

    # 产业趋势波段契约（dms/2.x）重排了章节，没有 m3_mainline / m5_* 等旧键；
    # 它们的硬编码校验（星级、催化动态节、模块5 高亮）只适用于 legacy(1.5.0) 契约。
    # 全版本通用纪律——禁用交易指令、前瞻轴不得写成预测、表格数值溯源、段落数字限流——
    # 不随章节结构调整，对所有契约版本生效。
    legacy = contract.version.startswith("dms/1.")
    if legacy:
        rated_themes = _rated_theme_count(sections["m3_mainline"].body)
        three_star = _rated_theme_count(sections["m3_mainline"].body, cell_pattern=r"★★★")
        dynamic_titles = _validate_dynamic_catalyst(sections, three_star, problems)
    else:
        rated_themes = 0
        three_star = 0
        dynamic_titles = []

    for spec in contract.sections:
        section = sections.get(spec.key)
        if not spec.degraded_patterns or section is None:
            continue
        matched = _matches_degradation(section.body, spec)
        if not matched:
            continue
        ok, evidence_detail = _degradation_supported(
            spec.key,
            section.body,
            evidence,
            rated_themes=rated_themes,
        )
        row = {
            "section": spec.key,
            "heading": section.title,
            "pattern": matched,
            "evidence": evidence_detail,
        }
        degraded.append(row)
        if not ok:
            problems.append(
                f"[{spec.key}] declared degradation is not supported by evidence: {evidence_detail}"
            )

    highlight_detail = _validate_highlights(sections, markdown_text, problems)

    forbidden = [
        name
        for name, pattern in _FORBIDDEN_ADVICE_PATTERNS.items()
        if pattern.search(markdown_text)
    ]
    if forbidden:
        problems.append(f"forbidden trading-advice terms present: {forbidden}")

    forbidden_forecast = [
        name
        for name, pattern in _FORBIDDEN_FORECAST_PATTERNS.items()
        if pattern.search(markdown_text)
    ]
    if forbidden_forecast:
        problems.append(
            "forward-odds must stay a conditional distribution, not a forecast; "
            f"offending phrasing: {forbidden_forecast}"
        )

    forward_detail = _validate_forward_axis(sections, evidence, problems)
    style_detail = _validate_style_factors(
        sections, evidence, problems, compact_table=_contract_at_least(contract, (2, 4))
    )
    temp_macro_tables = _validate_temp_macro_tables(sections, contract, problems)

    provenance = _NumberProvenance(evidence, aux_payloads)
    table_readings = list(_table_readings(markdown_text))
    derived_only = _derived_only_tokens(markdown_text, sections, table_readings)
    table_numeric = _validate_table_numbers(
        markdown_text, evidence, problems, warnings,
        provenance=provenance, derived_only_tokens=derived_only, readings=table_readings,
    )
    paragraph_detail = _paragraph_warnings(markdown_text, provenance, table_numeric["tokens"])
    warnings.extend(paragraph_detail["warnings"])

    audit = {
        "status": "error" if problems else "ok",
        "contract_version": contract.version,
        "section_count": len(contract.sections),
        "order": contract.order,
        "degraded": degraded,
        "warnings": warnings,
        "detail": {
            "dynamic_sections": {
                "rated_theme_rows": rated_themes,
                "three_star_rows": three_star,
                "expected": three_star,
                "matched": len(dynamic_titles),
                "titles": dynamic_titles,
                "section_present": "m3_catalyst" in sections,
            },
            "highlights": highlight_detail,
            "forward_axis": forward_detail,
            "style_factors": style_detail,
            "temp_macro_tables": temp_macro_tables,
            "table_numbers": {key: value for key, value in table_numeric.items() if key != "tokens"},
            "paragraph_discipline": paragraph_detail["detail"],
            "forbidden_terms": forbidden,
            "forbidden_forecast_terms": forbidden_forecast,
        },
    }
    if problems:
        raise ContractError(
            f"DMS content contract {contract.version} failed:\n"
            + "\n".join(f"  - {problem}" for problem in problems)
        )
    return audit


def _resolve_markdown_sections(
    markdown_text: str,
    specs: Sequence[SectionSpec],
) -> Dict[str, MarkdownSection]:
    markdown_text = _report_body(markdown_text)
    matches = list(_MD_HEADING_RE.finditer(markdown_text))
    parsed: List[MarkdownSection] = []
    for index, match in enumerate(matches):
        level = len(match.group(1))
        end = len(markdown_text)
        for later in matches[index + 1 :]:
            if len(later.group(1)) <= level:
                end = later.start()
                break
        title = match.group(2).strip()
        parsed.append(
            MarkdownSection(
                level=level,
                title=title,
                stripped=strip_numbering(title),
                body=markdown_text[match.end() : end].strip(),
            )
        )

    resolved: Dict[str, MarkdownSection] = {}
    for spec in specs:
        hits: List[MarkdownSection] = []
        for pattern in spec.patterns:
            compiled = re.compile(pattern)
            hits = [
                section
                for section in parsed
                if compiled.search(section.stripped) or compiled.search(section.title)
            ]
            if hits:
                break
        if len(hits) == 1:
            resolved[spec.key] = hits[0]

    # ``contract.stamp`` already resolved every spec against the *rendered*
    # headings, so a miss here means the raw Markdown heading reads differently
    # from its rendered form — inline markup (``## 1.4 **市场风格**``) is the
    # usual cause, since rendering strips the tags and this scan does not.
    # Without this guard the callers below index ``sections[key]`` straight into
    # a KeyError, which reads like a crash rather than the contract failure it is.
    unresolved = [spec.key for spec in specs if spec.required and spec.key not in resolved]
    if unresolved:
        raise ContractError(
            "DMS content contract: these sections resolved in the rendered HTML but "
            f"not in the raw Markdown: {unresolved}. Check the headings for inline "
            "markup or duplicate titles."
        )
    return resolved


def _matches_degradation(body: str, spec: SectionSpec) -> str:
    for pattern in spec.degraded_patterns:
        if re.search(pattern, body, re.IGNORECASE):
            return pattern
    return ""


def _rated_theme_count(body: str, cell_pattern: str = r"★★★|★★") -> int:
    count = 0
    for line in _report_body(body).splitlines():
        if not line.lstrip().startswith("|") or _TABLE_SEPARATOR_RE.match(line):
            continue
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
        if any(re.fullmatch(cell_pattern, cell.strip("*_")) for cell in cells):
            count += 1
    return count


def _dynamic_theme_titles(body: str) -> List[str]:
    return [
        match.group(2).strip()
        for match in _MD_HEADING_RE.finditer(body)
        if len(match.group(1)) == 3 and re.search(r"★★★", match.group(2))
    ]


def _validate_dynamic_catalyst(
    sections: Mapping[str, MarkdownSection],
    three_star: int,
    problems: List[str],
) -> List[str]:
    """3.2 is the one section allowed to vanish, and its presence is not a choice.

    ``references/template/section3.md`` gates 3.2 on ★★★ alone: with no
    three-star mainline the whole section goes — heading and fallback sentence
    included — and with one or more, every one of them gets its own ``###``.
    So both directions are failures: a 3.2 that lingers with nothing to say, and
    a 3.2 that is missing while 3.1 named three-star mainlines.
    """
    section = sections.get("m3_catalyst")
    if three_star == 0:
        if section is not None:
            problems.append(
                "[m3_catalyst] 3.1 has no ★★★ row, so 3.2 must be omitted entirely "
                "(heading and fallback sentence included), but the section is present"
            )
        return []
    if section is None:
        problems.append(
            f"[m3_catalyst] 3.1 has {three_star} ★★★ row(s) but section 3.2 is missing"
        )
        return []
    titles = _dynamic_theme_titles(section.body)
    if len(titles) != three_star:
        problems.append(
            "[m3_catalyst] dynamic heading count mismatch: "
            f"3.1 has {three_star} ★★★ row(s), found {len(titles)} theme heading(s) "
            f"under 3.2 ({titles})"
        )
    return titles


def _dig(payload: Mapping[str, Any], *path: str) -> Any:
    current: Any = payload
    for key in path:
        if not isinstance(current, Mapping):
            return None
        current = current.get(key)
    return current


def _candidate_state(evidence: Mapping[str, Any], group_key: str) -> Tuple[bool, int, str]:
    group = _dig(evidence, "feature_group_analysis_samples", "groups", group_key)
    if not isinstance(group, Mapping):
        return False, 0, ""
    candidates = group.get("candidates")
    count = len(candidates) if isinstance(candidates, list) else 0
    return bool(group.get("available")), count, str(group.get("reason") or group.get("error") or "")


def _degradation_supported(
    key: str,
    body: str,
    evidence: Mapping[str, Any],
    *,
    rated_themes: int,
) -> Tuple[bool, str]:
    if key == "market_style":
        block = _dig(evidence, "market_trend", "market_style")
        # 有风格因子读数块的 evidence 以它为准：市场风格的主读数是风格因子，
        # Baostock 代理指数只剩量价背景；旧 evidence 没有这个块，沿用原判据。
        factors = block.get("style_factors") if isinstance(block, Mapping) else None
        if isinstance(factors, Mapping) and factors:
            available = bool(factors.get("available"))
            return not available, f"style_factors.available={available}"
        available = bool(block.get("available")) if isinstance(block, Mapping) else False
        return not available, f"market_style.available={available}"
    if key == "m3_mainline":
        return rated_themes == 0, f"3.1 rated_theme_rows={rated_themes}"
    if key == "m3_leaders":
        candidates = _dig(evidence, "money_effect_samples", "candidates")
        candidate_count = len(candidates) if isinstance(candidates, list) else 0
        ok = rated_themes == 0 or candidate_count == 0
        return ok, f"rated_theme_rows={rated_themes}, money_effect_candidates={candidate_count}"
    if key in {
        "m5_capacity_up",
        "m5_monthly_base",
        "m5_early_limit",
        "m5_discount_relaunch",
    }:
        group_key = {
            "m5_capacity_up": "capacity_up",
            "m5_monthly_base": "monthly_base_breakout",
            "m5_early_limit": "early_limit_up_1030",
            "m5_discount_relaunch": "discount_relaunch",
        }[key]
        available, count, reason = _candidate_state(evidence, group_key)
        reason_ok = not reason or reason in body
        return ((not available or count == 0) and reason_ok,
                f"available={available}, candidates={count}, reason={reason or 'none'}")
    if key == "m5_overlap":
        hits = _dig(evidence, "feature_group_analysis_samples", "overlap_hits")
        count = len(hits) if isinstance(hits, list) else 0
        return count == 0, f"overlap_hits={count}"
    return False, "no evidence rule registered"


def _validate_forward_axis(
    sections: Mapping[str, MarkdownSection],
    evidence: Mapping[str, Any],
    problems: List[str],
) -> Dict[str, Any]:
    """前瞻轴的三条硬纪律，机器化在这里（规则见 forward_odds.md）。

    为什么要机器拦：这三条全是「读数在、但作者顺手写强了」的失败模式，靠
    review 抓不稳。凡治理层依赖的，机器层就得有校验。
    """
    card = evidence.get("forward_odds") or {}
    pulse = card.get("pulse") or {}
    # 前瞻轴纪律语句所在章节随契约版本而变：legacy 在 1.1 情绪趋势；2.x 的前瞻轴
    # 读数在环境与仓位总闸门(1.2)或第 2 章大盘温度与风格都可能落地，取两章并集检查，
    # 避免模型把「情绪脉冲」写进第 2 章时 R1 误报缺失。
    body = "\n".join(dict.fromkeys(
        re.split(r"[；;。，,]\s*(?=(?:顶部|尾部|回撤风险|未来\s*\d+\s*日跌破))", line)[0]
        for key in ("sentiment_trend", "pos_gate", "temp_macro") if key in sections
        for line in sections[key].body.splitlines()
        if "前瞻轴" in line or "情绪脉冲" in line or "同类日" in line
    ))
    detail: Dict[str, Any] = {
        "card_available": bool(card.get("available")),
        "pulse_available": bool(pulse.get("available")),
        "gate": pulse.get("gate"),
    }
    if not card.get("available") or not pulse.get("available"):
        detail["checked"] = False
        return detail
    detail["checked"] = True

    # R1 读数在就必须出现在 1.1，不能整行吞掉
    detail["axis_line_present"] = "情绪脉冲" in body
    if not detail["axis_line_present"]:
        problems.append(
            "[sentiment_trend] forward axis reading is available but the 情绪脉冲 line is missing"
        )

    signal = next(
        (s for s in card.get("signals", []) if s.get("key") == "pulse_gate"), {}
    )
    gate_hit = bool(pulse.get("gate"))
    publishable = bool(signal.get("publishable"))

    # R2 没命中就不许出现「情绪脉冲触发」这个判断词
    claimed = bool(re.search(r"(?<!未)(?<!未达)(?<!无)(?<!非)(?<!不构成)情绪脉冲(?:已)?触发", body))
    detail["claimed_trigger"] = claimed
    if claimed and not (gate_hit and publishable):
        problems.append(
            "[sentiment_trend] 「情绪脉冲触发」claimed but "
            f"gate={gate_hit} / publishable={publishable}"
        )

    # R3 命中且可发布时，条件分布必须带样本量——概率不带 n 就是断言不是证据
    if gate_hit and publishable:
        events = (signal.get("sample") or {}).get("events")
        horizon_rows = {
            int(row["horizon_days"]): row
            for row in signal.get("horizons", [])
            if row.get("horizon_days") is not None
        }
        mentioned_horizons = sorted({
            int(match.group(1))
            for match in re.finditer(
                r"(?:\+|T\s*\+|未来)\s*(\d+)\s*(?=日|[/、]\s*\+)", body, re.IGNORECASE
            )
        })
        unknown = [days for days in mentioned_horizons if days not in horizon_rows]
        detail["unknown_horizons"] = unknown
        if unknown:
            problems.append(
                "[sentiment_trend] forward-odds cited horizons absent from evidence: "
                f"{unknown}"
            )
        gate_detail = signal.get("gate_detail") or {}
        published = gate_detail.get("publishable_horizons")
        # 兼容修复前已落盘的 evidence；新证据以同视窗三门槛合取后的列表为准。
        if published is None:
            published = (gate_detail.get("subsample_consistent") or {}).get("horizons") or []
            detail["publishable_horizons_source"] = "legacy_subsample_fallback"
        else:
            detail["publishable_horizons_source"] = "publishable_horizons"
        publishable_horizons = set(published)
        unsupported = [
            days for days in mentioned_horizons
            if days in horizon_rows and days not in publishable_horizons
        ]
        detail["mentioned_horizons"] = mentioned_horizons
        detail["publishable_horizons"] = sorted(publishable_horizons)
        detail["unsupported_horizons"] = unsupported
        if unsupported:
            problems.append(
                "[sentiment_trend] forward-odds cited from non-publishable horizons: "
                f"{unsupported}"
            )

        required = {
            f"+{days}": horizon_rows[days].get("n")
            for days in mentioned_horizons if days in horizon_rows
        } or {"events": events}
        detail["required_sample_sizes"] = required
        unique_sample_sizes = {value for value in required.values() if isinstance(value, int)}
        # 保留旧 audit 字段；多个视窗 n 不同的时候不再伪造一个统一样本量。
        detail["required_sample_size"] = (
            next(iter(unique_sample_sizes)) if len(unique_sample_sizes) == 1 else None
        )
        missing = [
            label for label, sample_n in required.items()
            if not _forward_sample_size_cited(body, sample_n)
        ]
        detail["sample_size_cited"] = not missing
        if not detail["sample_size_cited"]:
            problems.append(
                "[sentiment_trend] forward-odds cited without horizon-specific sample size: "
                f"{missing} require {required}"
            )
    return detail


_STYLE_TABLE_RE = re.compile(r"^[ \t]*\|\s*风格因子\s*\|", re.M)
# 「轮动 / 反转 / 切换」是方向性的风格判断词，只有机判读数里真有 20 日与 60 日
# 方向相反（rotation_code=reversal_20v60）才允许出现；10 日与 20 日相反只能叫
# 「短期出现变化」。
_STYLE_REVERSAL_RE = re.compile(r"(?<!未发生)(?<!尚未)(?<!并未)(?<!无)(?<!不构成)(?<!并非)风格(?:发生)?(?:轮动|反转|切换)(?!尚未确认)")
_EMOTION_TABLE_RE = re.compile(r"^[ \t]*\|\s*指标\s*\|", re.M)
# dms/2.4.0 起风格因子表固定五列：10 日、120 日与分位列退出正文（证据仍在 evidence），
# 10 日只在与 20 日反向时写进「延续还是在变」，分位只在极端位置写一句。
STYLE_TABLE_COLUMNS = ("风格因子", "当前偏向", "20日", "60日", "延续还是在变")
_STYLE_HEADER_LINE_RE = re.compile(r"^[ \t]*\|\s*风格因子\s*\|.*$", re.M)


def _contract_at_least(contract: SectionContract, minimum: Tuple[int, int]) -> bool:
    match = re.match(r"^dms/(\d+)\.(\d+)", contract.version)
    return bool(match) and (int(match.group(1)), int(match.group(2))) >= minimum
_INDEX_TABLE_RE = re.compile(r"^[ \t]*\|\s*指数\s*\|", re.M)


def _validate_temp_macro_tables(
    sections: Mapping[str, MarkdownSection],
    contract: SectionContract,
    problems: List[str],
) -> Dict[str, Any]:
    """第 2 章两张机读表是图表锚点，2.2.0 起硬判（legacy 锚点路径不同，不管）。

    情绪指标表（首列「指标」）挂情绪趋势五图，指数表（首列「指数」）挂指数 K 线
    与创业板 PE 图。09-29 起的平铺第 2 章把指数表写成散文，图表靠兜底锚点漂移——
    表在，图才在正确的位置。
    """
    if contract.version.startswith("dms/1."):
        return {"checked": False}
    detail: Dict[str, Any] = {"checked": True}
    if "sentiment_trend" in sections:
        detail["emotion_table"] = bool(_EMOTION_TABLE_RE.search(sections["sentiment_trend"].body.replace("**", "").replace("__", "")))
        if not detail["emotion_table"]:
            problems.append(
                "[sentiment_trend] 情绪指标表（首列表头「指标」）缺失——情绪趋势五图按它挂载"
            )
    if "index_trend" in sections:
        detail["index_table"] = bool(_INDEX_TABLE_RE.search(sections["index_trend"].body.replace("**", "").replace("__", "")))
        if not detail["index_table"]:
            problems.append(
                "[index_trend] 指数表（首列表头「指数」）缺失——指数 K 线与五年潮汐图按它挂载"
            )
    return detail


def _validate_style_factors(
    sections: Mapping[str, MarkdownSection],
    evidence: Mapping[str, Any],
    problems: List[str],
    compact_table: bool = False,
) -> Dict[str, Any]:
    """市场风格因子的硬纪律（规则见 methodology/style_factors.md）。

    R1 读数可用时，「风格因子」表必须在（legacy 在市场风格节，2.x 在第 1/2 章）；
    R2 「风格轮动/反转/切换」只能在至少一个风格因子 rotation_code=reversal_20v60 时写；
    R3（dms/2.4.0 起）表头固定为 STYLE_TABLE_COLUMNS 五列。
    """
    block = _dig(evidence, "market_trend", "market_style", "style_factors")
    detail: Dict[str, Any] = {"available": bool(isinstance(block, Mapping) and block.get("available"))}
    if not detail["available"]:
        detail["checked"] = False
        return detail
    detail["checked"] = True
    body = "\n".join(
        sections[key].body for key in ("market_style", "pos_gate") if key in sections
    )
    body = body.replace("**", "").replace("__", "")
    detail["table_present"] = bool(_STYLE_TABLE_RE.search(body))
    if not detail["table_present"]:
        problems.append(
            "[market_style] style factor readings are available but the 风格因子 table is missing"
        )
    elif compact_table:
        header = _STYLE_HEADER_LINE_RE.search(body).group(0)
        columns = tuple(cell.strip().replace(" ", "") for cell in header.strip().strip("|").split("|"))
        detail["table_columns"] = list(columns)
        if columns != STYLE_TABLE_COLUMNS:
            problems.append(
                "[market_style] 风格因子表须为五列 "
                f"{' | '.join(STYLE_TABLE_COLUMNS)}，实际为 {' | '.join(columns)}"
            )
    metrics = block.get("metrics") or {}
    reversals = [
        key for key in ("size", "growth", "small_tail", "dividend")
        if (metrics.get(key) or {}).get("rotation_code") == "reversal_20v60"
    ]
    detail["reversal_factors"] = reversals
    claimed = _STYLE_REVERSAL_RE.findall(body)
    detail["reversal_claims"] = claimed
    if claimed and not reversals:
        problems.append(
            f"[market_style] 「{claimed[0]}」claimed but no style factor has 20日与60日方向相反 "
            "(rotation_code=reversal_20v60)"
        )
    return detail


def _forward_sample_size_cited(body: str, sample_n: Any) -> bool:
    """只接受明确的 n=、样本量或「历史上 N 次同类日/样本/事件」引用。"""
    if not isinstance(sample_n, int) or isinstance(sample_n, bool) or sample_n <= 0:
        return False
    sample_patterns = (
        rf"(?<![A-Za-z0-9_])n\s*[=:：]\s*{sample_n}(?!\d)",
        rf"样本(?:量)?\s*(?:为|[=:：])?\s*{sample_n}(?!\d)",
        rf"历史(?:上)?\s*{sample_n}\s*次",
    )
    return any(re.search(pattern, body, re.IGNORECASE) for pattern in sample_patterns)


def _validate_highlights(
    sections: Mapping[str, MarkdownSection],
    markdown_text: str,
    problems: List[str],
) -> Dict[str, bool]:
    # output_discipline.md 点名的定性高亮。模块 1 的定性段自 2026-08 起就是
    # 1.1 末尾的「趋势判断」——原先承担这个角色的「市场状态与盘面定性」随 1.1
    # 一起移除了，所以高亮改落在 sentiment_trend 上。
    rules = {
        "sentiment_trend": r"趋势判断",
        "index_trend": r"指数趋势判断",
        "market_style": r"市场风格判断",
        "m3_leaders": r"主线\s*vs\s*资金轮动结论",
        "m4_decline_details": r"风险传导提示",
    }
    detail: Dict[str, bool] = {}
    for key, label_pattern in rules.items():
        if key not in sections:
            # 2.x 契约没有这些旧键；缺失即跳过，不报错。
            continue
        blocks = re.findall(r"==(.+?)==", _report_body(sections[key].body), re.DOTALL)
        present = any(re.search(label_pattern, block, re.IGNORECASE) for block in blocks)
        detail[key] = present
        if not present:
            problems.append(f"[{key}] required highlighted judgment paragraph is missing")
    # 模块 5 特征分组的 ==一句话判断== 高亮仅适用于含该章的 legacy(1.5.0) 契约。
    if "m5_overlap" in sections or "m5_capacity_up" in sections:
        anchor = sections.get("m5_capacity_up") or sections["m5_overlap"]
        chapters = re.split(r"(?m)^(?=#\s+)", _report_body(markdown_text))
        chapter = next((part for part in chapters if any(
            heading[2].strip() == anchor.title for heading in _MD_HEADING_RE.finditer(part)
        )), "")
        m5_match = any("一句话判断" in block for block in re.findall(r"==(.+?)==", chapter, re.S))
        detail["m5_verdict"] = bool(m5_match)
        if not m5_match:
            problems.append("[m5_verdict] required highlighted judgment paragraph is missing")
    return detail


def _canonical_number(token: str) -> str:
    text = token.strip().rstrip("%").replace(",", "")
    try:
        value = float(text)
    except ValueError:
        return text
    if value == 0:
        value = 0.0
    return f"{value:.8f}".rstrip("0").rstrip(".")


_EVIDENCE_IDENTIFIER_RE = re.compile(
    r"https?://\S+|\d{6}\.(?:SH|SZ|BJ)|(?<!\d)\d{4}-\d{2}-\d{2}"
    r"(?:[T ]\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:Z|[+-]\d{2}:?\d{2})?)?", re.I
)


def _evidence_number_forms(payload: Any) -> set[float]:
    values = set()

    def collect(item):
        if isinstance(item, (int, float)):
            if not isinstance(item, bool) and math.isfinite(item):
                values.add(float(item))
        elif isinstance(item, str):
            if len(item) == 8 and item.isdigit() and item.startswith(("19", "20")):
                return
            cleaned = _EVIDENCE_IDENTIFIER_RE.sub(" ", item)
            cleaned = _CLOCK_TOKEN_RE.sub(" ", _DATE_TOKEN_RE.sub(" ", cleaned))
            for token in _NUMBER_RE.findall(cleaned.replace("−", "-")):
                value = float(token.rstrip("%").replace(",", ""))
                if math.isfinite(value):
                    values.add(value)
        elif isinstance(item, Mapping):
            for key, child in item.items():
                # The five-year display series cannot authorize unrelated prose numbers.
                if key not in ("trade_date", "ts_code", "date", "fed_tide"):
                    collect(child)
        elif isinstance(item, (list, tuple)):
            for child in item:
                collect(child)

    collect(payload)
    return values


class _NumberProvenance:
    """Every number a deterministic script produced for this report date.

    Evidence is the backbone; aux payloads (theme stats, cross checks) carry the
    rest.  Membership is by canonical form, so 5.43 and 5.430% are one value.
    """

    def __init__(
        self,
        evidence: Mapping[str, Any],
        aux_payloads: Sequence[Tuple[str, Any]] | None = None,
    ) -> None:
        values = _evidence_number_forms(evidence)
        self.sources: List[str] = ["evidence"]
        for label, payload in aux_payloads or ():
            forms = _evidence_number_forms(payload)
            if not forms:
                continue
            values.update(forms)
            self.sources.append(label)

        self.forms = sorted(values)

    def __contains__(self, token: str) -> bool:
        text = token.rstrip("%").replace(",", "").replace("−", "-")
        try:
            value = float(text)
        except ValueError:
            return False
        if not math.isfinite(value):
            return False
        half = 0.5 * 10 ** -len(text.partition(".")[2])
        for scale in (1, 100, 0.01, 10000, 0.0001):
            index = bisect_left(self.forms, value / scale)
            for candidate in self.forms[max(0, index - 1):index + 1]:
                distance = abs(candidate * scale - value)
                if distance <= half + 8 * math.ulp(max(abs(value), 1.0)):
                    return True
        return False


def discover_aux_payloads(evidence_path: Path | None) -> List[Tuple[str, Any]]:
    """Sibling module-context files that also hold script-computed numbers.

    Layout is fixed by ``run_daily_panel.py``: ``reports/evidence_YYYYMMDD_utf8.json``
    next to ``reports/module_context_YYYYMMDD/``.  Missing or unreadable files are
    skipped — this widens provenance, it must never become a new way to fail.
    """
    if evidence_path is None:
        return []
    match = re.search(r"(\d{8})", evidence_path.name)
    if not match:
        return []
    context_dir = evidence_path.parent / f"module_context_{match.group(1)}"
    payloads: List[Tuple[str, Any]] = []
    for filename in _AUX_PROVENANCE_GLOBS:
        candidate = context_dir / filename
        if not candidate.is_file():
            continue
        try:
            payloads.append((filename, json.loads(candidate.read_text(encoding="utf-8"))))
        except (OSError, json.JSONDecodeError):
            continue
    return payloads


_DIRECTION_RE = re.compile(r"(?:低于|回撤|下跌|跌)\s*(?:MA\d+\s*)?$", re.I)


def _table_readings(markdown_text: str):
    """Yield the source offset, printed token and whether prose supplies its sign."""
    for offset, cells in _table_rows(markdown_text):
        for cell in cells[1:]:
            cell = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", cell).replace("−", "-")
            cell = _NAME_NUMBER_RE.sub(" ", _CLOCK_TOKEN_RE.sub(" ", _DATE_TOKEN_RE.sub(" ", cell)))
            cell = re.sub(r"[+\-]?\d+(?:\.\d+)?%?\s*[~～]\s*[+\-]?\d+(?:\.\d+)?%?", " ", cell)
            cell = re.sub(r"[<>≤≥~～]=?\s*[+\-]?\d+(?:\.\d+)?%?", " ", cell)
            cell = re.sub(r"MA\d+", " ", cell, flags=re.I)
            for match in _NUMBER_RE.finditer(cell):
                yield offset, match[0], bool(_DIRECTION_RE.search(cell[:match.start()]))


def _table_tokens(markdown_text: str) -> set[str]:
    return {token for _, token, _ in _table_readings(markdown_text)}


def _derived_only_tokens(markdown_text, sections, readings=None) -> set[str]:
    markdown_text = _report_body(markdown_text)
    ranges = []
    for key in _DERIVED_AGGREGATE_SECTIONS:
        if key in sections and sections[key].body:
            body = sections[key].body
            start = markdown_text.find(body)
            if start >= 0:
                ranges.append((start, start + len(body)))
    if not ranges:
        ranges = [m.span(1) for m in _DERIVED_AGGREGATE_SUBSECTION_RE.finditer(markdown_text)]
    inside, outside = set(), set()
    for offset, token, _ in readings if readings is not None else _table_readings(markdown_text):
        if any(start <= offset < end for start, end in ranges):
            inside.add(token)
        else:
            outside.add(_canonical_number(token))
    return {token for token in inside if _canonical_number(token) not in outside}


def _table_rows(markdown_text: str):
    in_table = False
    offset = 0
    for line in _report_body(markdown_text).splitlines(keepends=True):
        if not line.lstrip().startswith("|"):
            in_table = False
        elif _TABLE_SEPARATOR_RE.fullmatch(line.strip()):
            in_table = True
        elif in_table:
            yield offset, [cell.strip() for cell in line.strip().strip("|").split("|")]
        offset += len(line)


def _validate_table_numbers(
    markdown_text: str,
    evidence: Mapping[str, Any],
    problems: List[str],
    warnings: List[Dict[str, Any]],
    provenance: "_NumberProvenance | None" = None,
    derived_only_tokens: Iterable[str] = (),
    readings=None,
) -> Dict[str, Any]:
    directed, plain = set(), set()
    for _, token, directional in readings if readings is not None else _table_readings(markdown_text):
        (directed if directional else plain).add(token)
    unique_tokens = sorted(directed | plain)
    complete = _NUMERIC_EVIDENCE_KEYS.issubset(evidence.keys())
    if not complete:
        missing = sorted(_NUMERIC_EVIDENCE_KEYS - set(evidence.keys()))
        warnings.append({
            "rule": "table_numeric_evidence",
            "message": f"skipped for incomplete/synthetic evidence; missing {missing}",
        })
        return {
            "status": "skipped_incomplete_evidence",
            "checked": 0,
            "unmatched": [],
            "tokens": unique_tokens,
        }

    if provenance is None:
        provenance = _NumberProvenance(evidence)
    derived_set = set(derived_only_tokens)
    absent = [token for token in unique_tokens if token not in provenance
              and not (token in directed and token not in plain and "-" + token in provenance)]
    derived = [token for token in absent if token in derived_set]
    unmatched = [token for token in absent if token not in derived_set]
    if derived:
        warnings.append({
            "rule": "derived_group_aggregate",
            "sections": list(_DERIVED_AGGREGATE_SECTIONS),
            "values": derived,
            "message": "模型自建分组的派生聚合值，evidence 里没有原值，按软告警记录",
        })
    if unmatched:
        problems.append(
            "table numeric cells contain values absent from evidence: "
            + ", ".join(unmatched[:30])
            + (f" (+{len(unmatched) - 30} more)" if len(unmatched) > 30 else "")
        )
    return {
        "status": "error" if unmatched else "ok",
        "checked": len(unique_tokens),
        "unmatched": unmatched,
        "derived": derived,
        "sources": provenance.sources,
        "tokens": unique_tokens,
    }


def _strip_structural_blocks(markdown_text: str) -> str:
    """Drop frontmatter, tables, headings and fenced code before segmenting."""
    lines = [
        "" if line.lstrip().startswith(("|", "#")) or _TABLE_SEPARATOR_RE.match(line) else line
        for line in _report_body(markdown_text).splitlines()
    ]
    return "\n".join(lines)


def _paragraph_kind(paragraph: str) -> str:
    """Classify a paragraph so the numeric-limit rule only judges prose.

    The limit exists to stop judgment paragraphs from turning into number
    soup.  Template-mandated structure is not prose: the 1.1 state card must
    copy every reading verbatim, and 判据 / 数据源 / 口径 blocks restate fixed
    thresholds.  Counting those guaranteed a daily wall of warnings — and a
    gate that cries wolf every day gets routed around within a week.
    """
    lines = [line.strip() for line in paragraph.splitlines() if line.strip()]
    if not lines:
        return "empty"
    # 页眉元信息：日期、数据来源、生成时间、免责声明——每行都是「短标签：值」。
    if len(lines) >= 2 and all(re.match(r"^[^：:\s]{2,10}[：:]", line) for line in lines):
        return "metadata"
    bullets = [line for line in lines if _BULLET_RE.match(line)]
    if bullets and len(bullets) == len(lines):
        card_labels = [
            match.group(1).strip()
            for line in bullets
            if (match := _CARD_BULLET_RE.match(line))
            and match.group(1).strip() in _STATE_CARD_LABELS
        ]
        if len(card_labels) * 2 >= len(bullets):
            return "reading_card"
    plain = re.sub(r"^[\s=*`>-]+", "", lines[0])
    if plain.startswith(_DEFINITION_PREFIXES) and re.match(
        r"^[^\s]{1,6}\s*[：:=＝]", plain
    ):
        return "definition"
    if len(_THRESHOLD_RE.findall(paragraph)) >= 2:
        return "definition"
    return "prose"


def _reading_tokens(paragraph: str) -> List[str]:
    """Numbers that carry a reading — window labels and timestamps stripped."""
    text = _DATE_TOKEN_RE.sub(" ", paragraph.replace("−", "-"))
    text = re.sub(r"MA\d+", " ", text, flags=re.I)
    text = _CLOCK_TOKEN_RE.sub(" ", text)
    text = _NAME_NUMBER_RE.sub(" ", text)
    text = _WINDOW_TOKEN_RE.sub(" ", text)
    return _NUMBER_RE.findall(text)


def _paragraph_warnings(
    markdown_text: str,
    provenance: "_NumberProvenance",
    table_tokens: Sequence[str],
) -> Dict[str, Any]:
    table_token_set = {_canonical_number(token) for token in table_tokens}
    prose_text = _strip_structural_blocks(markdown_text)
    paragraphs = [part.strip() for part in re.split(r"\n\s*\n", prose_text) if part.strip()]
    warnings: List[Dict[str, Any]] = []
    unknown: List[Dict[str, Any]] = []
    skipped: Dict[str, int] = {}
    checked = 0
    for index, paragraph in enumerate(paragraphs, start=1):
        kind = _paragraph_kind(paragraph)
        if kind != "prose":
            skipped[kind] = skipped.get(kind, 0) + 1
            continue
        checked += 1
        plain = re.sub(r"^[\s=*`>-]+", "", paragraph)
        if re.match(r"\d{2,}", plain):
            warnings.append({
                "rule": "judgment_starts_with_digits",
                "paragraph": index,
                "text": plain[:100],
            })
        numbers = _reading_tokens(paragraph)
        if len(numbers) > 3:
            warnings.append({
                "rule": "paragraph_numeric_limit",
                "paragraph": index,
                "count": len(numbers),
                "text": plain[:100],
            })
        absent = sorted({
            token for token in numbers
            if token not in provenance
            and not ("-" + token in provenance and re.search(
                r"(?:低于|回撤|下跌|跌)\s*(?:MA\d+\s*)?" + re.escape(token), paragraph, re.I))
            and _canonical_number(token) not in table_token_set
        })
        if absent:
            unknown.append({"paragraph": index, "values": absent, "text": plain[:100]})
    if unknown:
        warnings.append({
            "rule": "paragraph_numbers_without_provenance",
            "count": len(unknown),
            "detail": unknown[:30],
        })
    return {
        "warnings": warnings,
        "detail": {
            "paragraphs_checked": checked,
            "paragraphs_skipped": skipped,
            "unknown_numeric_paragraphs": len(unknown),
            "provenance_sources": provenance.sources,
        },
    }


# 产业趋势波段契约（dms/2.x）。章节重排为「一句话盘面判断 hero → 环境与仓位总闸门 →
# 温度与风格 → 产业主线 → 主线内关注个股(三维并集) → 亏钱效应」，与渲染器
# 持有的 legacy(1.5.0) 契约并存——validate 阶段按章节指纹自动选型（select_contract）。
# 注意：outputs.yaml 的 dms-markdown sections 是同一份章节的 YAML 侧声明，二者必须
# 同步演进——tests/test_industry_swing_contract.py 有漂移守护。
# 2.1.0（2026-09-27）：原 1.3「指数与风格」拆开——指数表与指数趋势判断并入第 2 章，
# 风格因子挪到第 2 章底部，第 2 章改名「大盘温度与风格」；1.4 档位裁决顺延为 1.3。
# 章节键 temp_macro 保持历史值不动（同模块编号），标题正则兼认 2.0 的旧名。
# 2.2.0（2026-10-10）：第 2 章三个小节「情绪趋势 / 指数趋势 / 风格因子」入契约。
# 09-29 起连续四期报告把第 2 章写成平铺（无 h3、指数表降级为散文），图表全靠
# 兜底锚点才没丢——小节不入契正是这个塌法能过门禁的原因。三小节沿用 legacy 键，
# 图表 hook 因此直接锚到小节，temp_macro 的别名兜底退役为仅兼容旧章名。
# 2.3.0（2026-10-18）：删除第 6 章「仓位管理备忘」，报告在第 5 章收口；
# 第 1 章的仓位档位裁决保留。
# 2.4.0（2026-10-22）：第 4 章维度 C 由「规模偏好」改为双轨——4.4 大盘估值锚定、
# 4.5 中小盘流动性挖掘两个小节入契约（4.1 并集 / 4.2 趋势锚 / 4.3 特征组 / 4.6 交叉
# 见顶保留，不入契约以免锁死措辞）；风格因子表固定五列（R3）；集中度读数瘦身为
# 「CR1% 当日值｜状态」一行（呈现层改动，契约不拦）。
INDUSTRY_SWING_CONTRACT = SectionContract(
    version="dms/2.4.0-industry-swing",
    sections=[
        # 排版对齐 legacy：frontmatter + 标题块 + ## 一句话盘面判断 hero；
        # 章节用 # N.（渲染后 h2）。第 2 章小节 ## 2.M（渲染后 h3）自 2.2.0 起入契约。
        SectionSpec("hero_verdict", [r"^一句话盘面判断$"], level=3,
                    source="references/report_template.md:1"),
        SectionSpec("pos_gate", [r"环境与仓位总闸门"], level=2,
                    source="methodology/position_matrix.md"),
        SectionSpec("temp_macro", [r"大盘温度与(?:风格|宏观)"], level=2,
                    source="references/template/section1.md"),
        SectionSpec("sentiment_trend", [r"^情绪趋势$"], level=3,
                    source="references/template/section1.md:3"),
        SectionSpec("index_trend", [r"^指数趋势$"], level=3,
                    source="references/template/section1.md:24"),
        SectionSpec("market_style", [r"^风格因子$", r"^市场风格$"], level=3,
                    degraded_patterns=[r"风格证据不足，不强行定性"],
                    source="references/template/section1.md:34"),
        SectionSpec("industry_mainline", [r"产业趋势主线总览"], level=2,
                    source="references/template/section3.md"),
        SectionSpec("mainline_screening", [r"主线内关注个股"], level=2,
                    source="methodology/mainline_stock_screening.md"),
        SectionSpec("valuation_anchor", [r"估值锚定"], level=3,
                    source="methodology/dual_track.md"),
        SectionSpec("liquidity_mining", [r"流动性挖掘"], level=3,
                    source="methodology/dual_track.md"),
        SectionSpec("m4_decline", [r"亏钱效应（爆量下跌）"], level=2,
                    source="references/template/section4.md"),
    ],
    order="strict",
)


def select_contract(markdown_text: str, legacy: SectionContract | None) -> SectionContract | None:
    """按章节指纹在 legacy(1.5.0) 与 产业趋势波段(2.x) 之间选型。

    2.x 报告含「环境与仓位总闸门」「产业趋势主线总览」这类独有章节；legacy 报告含
    「情绪趋势」「特征分组」等旧章节。指纹命中谁就用谁，都不命中回退 legacy
    （回退后按 legacy 必选节报错，错误信息会列出缺失的 legacy 章节）。
    """
    if re.search(r"(?m)^#{1,6}[ \t]+[^\n]*(?:环境与仓位总闸门|产业趋势主线总览)", _report_body(markdown_text)):
        return INDUSTRY_SWING_CONTRACT
    return legacy


def main(argv: Sequence[str] | None = None) -> int:
    """CLI adapter used by the compiled output gate."""
    parser = argparse.ArgumentParser(description="Validate a staged DMS Markdown report.")
    parser.add_argument("--input", required=True, type=Path)
    parser.add_argument("--evidence", required=True, type=Path)
    parser.add_argument(
        "--aux",
        type=Path,
        action="append",
        default=[],
        help="额外的脚本产物 JSON，其中的数字与 evidence 同等可信；"
             "默认已自动纳入同日 module_context_YYYYMMDD/ 下的主题统计与交叉检查。",
    )
    args = parser.parse_args(argv)
    try:
        evidence = json.loads(args.evidence.read_text(encoding="utf-8"))
        aux_payloads = discover_aux_payloads(args.evidence)
        for path in args.aux:
            aux_payloads.append((path.name, json.loads(path.read_text(encoding="utf-8"))))
        # The renderer owns the canonical legacy(1.5.0) SectionContract.  Importing
        # it prevents a second 1.5.0 declaration from drifting independently.
        markdown_text = args.input.read_text(encoding="utf-8")
        contract = select_contract(markdown_text, None)
        if contract is None:
            from render_report_html import DMS_CONTRACT as contract
        audit = validate_dms_content(
            markdown_text, evidence, contract, aux_payloads
        )
    except Exception as exc:  # noqa: BLE001 - deterministic validator boundary
        print(json.dumps({"status": "error", "error": str(exc)}, ensure_ascii=False))
        return 1
    print(json.dumps(audit, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

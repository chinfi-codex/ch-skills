#!/usr/bin/env python3
"""
Stable runner for daily A-share market evidence generation.

This wrapper avoids Windows shell redirection issues by calling the panel
builder directly, clearing broken local proxy variables, and writing
both the full evidence pack and a compact report_context JSON.
"""

from __future__ import annotations

import argparse
import contextlib
import io
import json
import math
import os
from concurrent.futures import ThreadPoolExecutor
import shutil
import sys
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

import numpy as np

import market_panel


SCRIPT_ROOT = Path(__file__).resolve().parent
SKILL_ROOT = SCRIPT_ROOT.parent
DEFAULT_REPORTS_DIR = SKILL_ROOT / "reports"


def _json_dumps(value, **options):
    def clean(item):
        if isinstance(item, (float, np.floating)):
            return float(item) if math.isfinite(item) else None
        if isinstance(item, np.generic):
            return item.item()
        if isinstance(item, dict):
            return {key: clean(v) for key, v in item.items()}
        if isinstance(item, (tuple, list)):
            return [clean(v) for v in item]
        return item
    return json.dumps(clean(value), allow_nan=False, **options)


def clear_proxy_env(env: dict) -> dict:
    cleaned = env.copy()
    for key in (
        "HTTP_PROXY",
        "HTTPS_PROXY",
        "ALL_PROXY",
        "http_proxy",
        "https_proxy",
        "all_proxy",
    ):
        cleaned.pop(key, None)
    cleaned["PYTHONIOENCODING"] = "utf-8"
    return cleaned


def sibling_stderr_path(evidence_path: Path) -> Path:
    return evidence_path.with_name(f"{evidence_path.stem}.stderr.log")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Run market_panel.py safely and write UTF-8 evidence/context files."
    )
    parser.add_argument(
        "--cleanup", nargs="?", const="",
        default=None,
        metavar="YYYYMMDD",
        help="Delete intermediate artifacts (evidence/kline/stderr/context/module_context) for the date, keep report md/html, then exit.",
    )
    parser.add_argument("--asof", default=None, help="Analysis date, YYYYMMDD or YYYY-MM-DD. Defaults to today.")
    parser.add_argument("--offset", type=int, default=0, help="Trading-day offset from asof.")
    parser.add_argument("--allow-future", action="store_true", help="Allow positive offset for post-hoc checks.")
    parser.add_argument("--lookback", type=int, default=120, help="Number of trading days to load.")
    parser.add_argument("--index", default="000300.SH", help="Benchmark index ts_code.")
    parser.add_argument("--sample-limit", type=int, default=40, help="Generic candidate sample limit.")
    parser.add_argument("--market-trend-days", type=int, default=90, help="Market-trend window.")
    parser.add_argument("--index-kline-days", type=int, default=market_panel.DEFAULT_INDEX_KLINE_DAYS, help="Index candlestick window for HTML output.")
    parser.add_argument("--sleep", type=float, default=0.12, help="Sleep seconds between uncached API calls.")
    parser.add_argument("--fetch-workers", type=int, default=6, help="Max worker threads for cache/API fetching.")
    parser.add_argument("--no-cache", action="store_true", help="Disable cache in market_panel.py.")
    parser.add_argument("--refresh-cache", action="store_true", help="Force refetch and overwrite cache.")
    parser.add_argument("--with-limit", action="store_true", help="Fetch official limit_list_d stats.")
    parser.add_argument("--reports-dir", default=str(DEFAULT_REPORTS_DIR), help="Directory for generated files.")
    parser.add_argument("--evidence-out", default=None, help="Full evidence JSON output path.")
    parser.add_argument("--context-out", default=None, help="Legacy compact report_context JSON path; written only when set.")
    parser.add_argument("--module-context-dir", default=None, help="Directory for module-level subagent JSON files.")
    parser.add_argument("--no-module-context", action="store_true", help="Skip module-level subagent JSON files.")
    parser.add_argument("--no-trend-state", action="store_true")
    parser.add_argument("--no-extreme-state", action="store_true", help="Skip the extreme_state card (bottom washout score / top crowding score).")
    parser.add_argument("--extreme-backfill", type=int, default=0, help="Backfill N trading days of extreme-state metrics before scoring (first run: 300).")
    parser.add_argument("--no-forward-odds", action="store_true", help="Skip the forward_odds card (emotion pulse + conditional forward distributions).")
    parser.add_argument("--forward-odds-full", action="store_true", help="Include the event list and leave-one-year-out detail in forward_odds.")
    parser.add_argument("--no-concentration", action="store_true", help="Skip the turnover_concentration card (CR percentiles + passive/active split).")
    parser.add_argument("--concentration-backfill", type=int, default=0, help="Backfill N trading days of concentration metrics before the card (first run: 500).")
    parser.add_argument("--stderr-out", default=None, help="Stderr log output path.")
    parser.add_argument("--money-context-limit", type=int, default=80, help="Money-effect rows in context.")
    parser.add_argument("--decline-context-limit", type=int, default=20, help="Volume-decline rows in context.")
    parser.add_argument("--feature-context-limit", type=int, default=20, help="Module 5 feature-group rows per subgroup in context.")
    parser.add_argument("--amount-context-limit", type=int, default=20, help="Top-amount rows in context.")
    return parser


def build_panel_argv(args: argparse.Namespace, extra_args: List[str]) -> List[str]:
    argv = [
        "panel",
        "--lookback",
        str(args.lookback),
        "--index",
        args.index,
        "--sample-limit",
        str(args.sample_limit),
        "--market-trend-days",
        str(args.market_trend_days),
        "--index-kline-days",
        str(args.index_kline_days),
        "--sleep",
        str(args.sleep),
        "--fetch-workers",
        str(args.fetch_workers),
        "--offset",
        str(args.offset),
    ]
    if args.asof:
        argv.extend(["--asof", args.asof])
    if args.allow_future:
        argv.append("--allow-future")
    if args.no_cache:
        argv.append("--no-cache")
    if args.refresh_cache:
        argv.append("--refresh-cache")
    if args.with_limit:
        argv.append("--with-limit")
    argv.extend(extra_args)
    return argv


def default_stem(asof: Optional[str]) -> str:
    date = market_panel.normalize_date(asof) if asof else datetime.now().strftime("%Y%m%d")
    return f"evidence_{date}_utf8"


def refresh_and_verify_market_chart_data(resolved_date: str) -> Path:
    """Rebuild the HTML chart derivative from PostgreSQL and gate its date.

    The market-history update can legitimately be a no-op when the requested
    row is already present.  The chart JSON is still a derived artifact and
    therefore must be refreshed independently on every report run.
    """
    # 窗口锚在报告日：回溯历史日报时若锚在全表末尾，目标日不在记录里会被门禁拦下
    chart_path, metadata, record_dates = market_panel.write_market_history_json(
        end_date=resolved_date, return_metadata=True)
    window_end = metadata.get("window_end")
    if resolved_date not in record_dates:
        raise RuntimeError(
            "market chart data freshness gate failed: "
            f"required trade_date={resolved_date}, window_end={window_end or 'missing'}, "
            f"path={chart_path}"
        )
    return chart_path


@contextlib.contextmanager
def patched_environment(env: Dict[str, str]):
    original = os.environ.copy()
    try:
        os.environ.clear()
        os.environ.update(env)
        yield
    finally:
        os.environ.clear()
        os.environ.update(original)


def build_trend_state_card(resolved_date: str) -> Dict[str, Any]:
    """趋势轴状态卡（PG market_history 五计数器 + 六档状态机），失败不阻断研报。"""
    try:
        import trend_state_card

        return trend_state_card.build_block(resolved_date)
    except Exception as exc:
        return {"available": False, "reason": f"trend_state_card failed: {exc}"}


def build_extreme_state_card(resolved_date: str, backfill: int = 0) -> Dict[str, Any]:
    """极值状态卡（底部出清分 + 顶部拥挤分），失败不阻断研报。"""
    try:
        import extreme_state_card

        return extreme_state_card.build_block(resolved_date, backfill=backfill)
    except Exception as exc:
        return {"available": False, "reason": f"extreme_state_card failed: {exc}"}


def build_forward_odds_card(resolved_date: str, full: bool = False) -> Dict[str, Any]:
    """前瞻概率轴（情绪脉冲 + 条件分布），失败不阻断研报。"""
    try:
        import forward_odds

        return forward_odds.build_block(resolved_date, full=full)
    except Exception as exc:
        return {"available": False, "reason": f"forward_odds failed: {exc}"}


def build_concentration_card(resolved_date: str, backfill: int = 0) -> Dict[str, Any]:
    """成交额集中度卡（CR 分位 + 被动/主动分解），失败不阻断研报。"""
    try:
        import turnover_concentration

        return turnover_concentration.build_block(resolved_date, backfill=backfill)
    except Exception as exc:
        return {"available": False, "reason": f"turnover_concentration failed: {exc}"}


def write_module_contexts(
    evidence: dict,
    module_dir: Path,
    trend_card: Optional[Dict[str, Any]] = None,
    extreme_state: Optional[Dict[str, Any]] = None,
    forward_odds_card: Optional[Dict[str, Any]] = None,
    concentration_card: Optional[Dict[str, Any]] = None,
    report_context=None,
) -> None:
    module_dir.mkdir(parents=True, exist_ok=True)
    for name, payload in market_panel.build_module_contexts(evidence, report_context=report_context).items():
        if name == "module1_market_trend":
            if trend_card is not None:
                payload["trend_state_card"] = trend_card
            if extreme_state is not None:
                payload["extreme_state"] = extreme_state
            if forward_odds_card is not None:
                payload["forward_odds"] = forward_odds_card
            if concentration_card is not None:
                payload["turnover_concentration"] = concentration_card
        (module_dir / f"{name}.json").write_text(
            _json_dumps(payload, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )


def _forward_odds_summary(card: Optional[Dict[str, Any]]) -> Optional[str]:
    """一行摘要：脉冲门槛是否命中 + 命中信号里有几个过了发布门槛。"""
    card = card or {}
    if not card.get("available"):
        return card.get("reason")
    pulse = card.get("pulse") or {}
    gate = "命中" if pulse.get("gate") else f"未命中（{pulse.get('legs_hit')}/4 腿）"
    hits = [s for s in card.get("signals", []) if s.get("hit_today")]
    ok = sum(1 for s in hits if s.get("publishable"))
    return f"情绪脉冲 {gate}｜当日命中信号 {len(hits)} 个，其中 {ok} 个过发布门槛"


def _concentration_summary(card: Optional[Dict[str, Any]]) -> Optional[str]:
    """一行摘要：CR1% 读数 + 环境匹配分位 + 驱动状态（被动/主动）。"""
    card = card or {}
    if not card.get("available"):
        return card.get("reason")
    readings = card.get("readings") or {}
    top = readings.get("1pct") or {}
    if not top.get("available"):
        return top.get("reason")
    if top.get("cr_pct") is None:
        return "CR1% 数据缺失"
    cond = top.get("env_matched_percentile")
    cond_txt = f"{cond:g}" if isinstance(cond, (int, float)) else "样本不足"
    return (
        f"CR1% {top.get('cr_pct'):g}%"
        f"（环境匹配分位 {cond_txt}）"
        f"｜驱动 {top.get('state')}｜CR5% 状态 {(readings.get('5pct') or {}).get('state', 'n/a')}"
    )


def _style_factor_summary(evidence: dict) -> Optional[str]:
    """一行摘要：四个风格因子的 60 日方向 + 规模对照是否同向。"""
    block = (((evidence.get("market_trend") or {}).get("market_style") or {}).get("style_factors") or {})
    if not block.get("available"):
        return block.get("reason") or "style_factors missing"
    metrics = block.get("metrics") or {}
    parts = [
        f"{m.get('name')} 60日{(m.get('direction') or {}).get('60')}"
        for key in ("size", "growth", "small_tail", "dividend")
        if (m := metrics.get(key))
    ]
    check = (block.get("robustness_checks") or {}).get("size_csi1000_over_csi300") or {}
    return "｜".join(parts) + f"｜规模对照：{check.get('note')}"


def cleanup_intermediates(reports_dir: Path, date: str) -> Dict[str, Any]:
    """Deterministically remove intermediate artifacts for one date.

    Final deliverables (report_YYYYMMDD.md / .html) are never touched.
    """
    date = market_panel.normalize_date(date)
    removed: List[str] = []
    missing: List[str] = []
    candidates = [
        reports_dir / f"evidence_{date}_utf8.json",
        reports_dir / f"evidence_{date}_utf8.stderr.log",
        reports_dir / f"kline_{date}.json",
        reports_dir / f"style_factors_{date}.json",
        reports_dir / f"report_context_{date}.json",
        reports_dir / f"lifecycle_{date}.json",
        # Backward-compatible cleanup for artifacts produced before the
        # strategy-pick / factor-lab lifecycle was removed.  Current runs no
        # longer create these files, but upgrades should not strand old
        # intermediates in reports/.
        reports_dir / f"strategy_picks_{date}.json",
        reports_dir / f"calibration_{date}.json",
        reports_dir / f"profile_refresh_{date}.json",
        reports_dir / f"weekly_factor_pack_{date}.json",
    ]
    for path in candidates:
        if path.exists():
            path.unlink()
            removed.append(str(path))
        else:
            missing.append(str(path))
    # 因子挖掘决策包 + 明细（研究线临时产物，按组名 × 该日期成对清理）
    for extra in sorted(reports_dir.glob(f"factor_mining_*_{date}*.json")):
        extra.unlink()
        removed.append(str(extra))
    module_dir = reports_dir / f"module_context_{date}"
    if module_dir.is_dir():
        removed.extend(
            str(child)
            for child in sorted(module_dir.rglob("*"))
            if child.is_file() or child.is_symlink()
        )
        shutil.rmtree(module_dir)
        removed.append(str(module_dir))
    else:
        missing.append(str(module_dir))
    return {
        "date": date,
        "removed": removed,
        "not_found": missing,
        "kept": [
            str(reports_dir / f"report_{date}.md"),
            str(reports_dir / f"report_{date}.html"),
        ],
    }


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_parser()
    args, extra_args = parser.parse_known_args(argv)

    reports_dir = Path(args.reports_dir)

    if args.cleanup is not None:
        if not (args.cleanup or args.asof):
            parser.error("--cleanup requires a date or --asof")
        result = cleanup_intermediates(reports_dir, market_panel.normalize_date(args.cleanup or args.asof))
        print(_json_dumps(result, ensure_ascii=False, indent=2))
        return 0

    reports_dir.mkdir(parents=True, exist_ok=True)

    preliminary_evidence = Path(args.evidence_out) if args.evidence_out else reports_dir / f"{default_stem(args.asof)}.json"
    stderr_path = Path(args.stderr_out) if args.stderr_out else sibling_stderr_path(preliminary_evidence)

    stderr_path.parent.mkdir(parents=True, exist_ok=True)
    env = clear_proxy_env(os.environ)
    panel_argv = build_panel_argv(args, extra_args)
    stderr_buffer = io.StringIO()
    try:
        panel_args = market_panel.build_arg_parser().parse_args(panel_argv)
        panel_args.defer_chart = True
        with patched_environment(env), contextlib.redirect_stderr(stderr_buffer):
            evidence = market_panel.build_panel(panel_args)
    finally:
        stderr_path.write_text(stderr_buffer.getvalue(), encoding="utf-8")

    resolved_date = evidence.get("metadata", {}).get("resolved_trade_date") or market_panel.normalize_date(args.asof)
    jobs = [
        ("extreme_state", args.no_extreme_state, build_extreme_state_card, (args.extreme_backfill,)),
        ("trend_state_card", args.no_trend_state, build_trend_state_card, ()),
        ("forward_odds", args.no_forward_odds, build_forward_odds_card, (args.forward_odds_full,)),
        ("turnover_concentration", args.no_concentration, build_concentration_card, (args.concentration_backfill,)),
    ]
    try:
        with contextlib.redirect_stderr(stderr_buffer):
            market_chart_path = refresh_and_verify_market_chart_data(resolved_date)
            with ThreadPoolExecutor(max_workers=4) as executor:
                futures = {name: executor.submit(fn, resolved_date, *options)
                           for name, disabled, fn, options in jobs if not disabled}
                evidence.update({name: future.result() for name, future in futures.items()})
    finally:
        stderr_path.write_text(stderr_buffer.getvalue(), encoding="utf-8")
    extreme_state, trend_card, forward_odds_card, concentration_card = (evidence.get(job[0]) for job in jobs)
    evidence_path = Path(args.evidence_out) if args.evidence_out else reports_dir / f"evidence_{resolved_date}_utf8.json"
    evidence_path.parent.mkdir(parents=True, exist_ok=True)
    if args.stderr_out is None:
        final_path = sibling_stderr_path(evidence_path)
        if final_path != stderr_path:
            stderr_path.replace(final_path)
            stderr_path = final_path

    # stock_kline_records is display-layer data for the HTML renderer only
    # (historically ~half the evidence size); it ships as a sibling file so
    # the evidence pack the model reads stays lean.
    kline_payload = evidence.pop("stock_kline_records", None)
    kline_path = evidence_path.parent / f"kline_{resolved_date}.json"
    if kline_payload is not None:
        kline_path.write_text(_json_dumps(kline_payload, ensure_ascii=False), encoding="utf-8")

    # 风格因子日频曲线（2002 年起、约 600KB）同理只给 HTML 用，不进 evidence：
    # evidence 里只留读数，数字溯源门禁对着读数查。
    style_series_payload = evidence.pop("style_factor_series", None)
    style_series_path = evidence_path.parent / f"style_factors_{resolved_date}.json"
    if style_series_payload is not None:
        style_series_path.write_text(_json_dumps(style_series_payload, ensure_ascii=False), encoding="utf-8")

    evidence_path.write_text(_json_dumps(evidence, ensure_ascii=False), encoding="utf-8")

    context_path = None
    report_context = None
    if args.context_out or not args.no_module_context:
        # Legacy compact context, emitted only on explicit request.
        report_context = market_panel.build_report_context(
            evidence,
            money_limit=args.money_context_limit,
            decline_limit=args.decline_context_limit,
            feature_limit=args.feature_context_limit,
            amount_limit=args.amount_context_limit,
        )
    if args.context_out:
        context_path = Path(args.context_out)
        context_path.parent.mkdir(parents=True, exist_ok=True)
        context_path.write_text(_json_dumps(report_context, ensure_ascii=False, indent=2), encoding="utf-8")

    module_context_dir = None
    if not args.no_module_context:
        module_context_dir = Path(args.module_context_dir) if args.module_context_dir else reports_dir / f"module_context_{resolved_date}"
        write_module_contexts(evidence, module_context_dir, trend_card, extreme_state, forward_odds_card, concentration_card, report_context)

    print(_json_dumps({
        "resolved_trade_date": resolved_date,
        "trend_state": (trend_card or {}).get("state") if (trend_card or {}).get("available") else (trend_card or {}).get("reason"),
        "extreme_state": (
            f"出清 {(extreme_state or {}).get('washout', {}).get('score')}/6"
            f"｜顶部 {(extreme_state or {}).get('top', {}).get('score')}/5"
            if (extreme_state or {}).get("available") else (extreme_state or {}).get("reason")
        ),
        "forward_odds": _forward_odds_summary(forward_odds_card),
        "turnover_concentration": _concentration_summary(concentration_card),
        "evidence": str(evidence_path),
        "stock_klines": str(kline_path) if kline_payload is not None else None,
        "style_factors": _style_factor_summary(evidence),
        "style_factor_series": str(style_series_path) if style_series_payload is not None else None,
        "report_context": str(context_path) if context_path else None,
        "module_context_dir": str(module_context_dir) if module_context_dir else None,
        "market_chart_data": str(market_chart_path),
        "stderr": str(stderr_path),
    }, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        print(f"error: {exc}", file=sys.stderr)
        raise SystemExit(1)

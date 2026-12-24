#!/usr/bin/env python3
"""Render a daily-market-sense Markdown report as a self-contained HTML page.

All the generic machinery — CLI parsing, Markdown→HTML, theming, the chart kit
(``window.CK``), text-preservation validation and the pill/hero decorations —
comes from the shared ``html_report`` package (synced into ``scripts/_shared/``).
This file owns only the market-sense-specific bits: loading market_data.json /
evidence_*.json, extracting the index K-line + stock K-line + market-trend
payloads, the pill vocabulary and the JS that draws those charts.
"""

from __future__ import annotations

import json
import math
import re
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional


SCRIPT_ROOT = Path(__file__).resolve().parent
SKILL_ROOT = SCRIPT_ROOT.parent
DEFAULT_MARKET_DATA = SKILL_ROOT / "references" / "market_data.json"
INDEX_KLINE_DISPLAY_DAYS = 120
CARD_TIMELINE_DISPLAY_DAYS = 100
MONTHLY_KLINE_DISPLAY_MONTHS = 72

_BUNDLED_SHARED = SCRIPT_ROOT / "_shared"
_DEV_SHARED = SCRIPT_ROOT.parents[2] / "shared"
sys.path.insert(0, str(_BUNDLED_SHARED if _BUNDLED_SHARED.exists() else _DEV_SHARED))

from html_report import (  # noqa: E402
    ChartHook,
    HeroDecoration,
    HookExpectation,
    HtmlReportBuilder,
    PillDecoration,
    RenderJob,
    SectionContract,
    SectionSpec,
    render_report,
)
from html_report.contract import ContractError  # noqa: E402
from dms_output_contract import validate_dms_content  # noqa: E402


# --------------------------------------------------------------------------- #
# Section contract — the only place where the report's display titles matter.
#
# Section numbers deliberately do not appear in any pattern: they are stripped
# before matching, because they *do* drift — adding 1.1 市场状态定位 once pushed
# 情绪趋势 from 1.1 to 1.2 (silently detaching the trend-chart panel and dumping
# five charts at the end of the document), and removing that same section in
# 2026-08 pushed it straight back. Everything downstream addresses these
# sections by key via ``window.__sec``, so neither move touches the charts.
#
# 产业趋势波段(2.x) 章节键 → legacy(1.5.0) 图表锚点键的别名。2.x 报告把「指数趋势」
# 「情绪趋势」「市场风格」并进第 2 章（dms/2.1 起名为「大盘温度与风格」，
# 2.0 叫「大盘温度与宏观」，契约两名都认），「主线判定」改名「产业趋势主线总览」。
# dms/2.2.0 起第 2 章三个小节以 legacy 原名（情绪趋势/指数趋势/风格因子）入契约，
# 温度与风格三键直接命中、不再走别名；仍在服役的是主线两键（m3_mainline /
# m3_leaders → 2.x 章节）。图表 hook 仍按 legacy 键查 window.__sec；这段装饰在
# __sec 之上包一层别名解析，让 legacy 键透明落到 2.x 章节上，hook 代码一行不改。
SWING_SEC_ALIAS_JS = """
(function () {
  if (!window.__sec) return;
  const ALIAS = {
    m3_mainline: "industry_mainline",
    /* 主线内关注个股表(并集清单)是 2.x 的进攻端核心清单，K 线挂给它。 */
    m3_leaders: "mainline_screening",
  };
  const base = window.__sec;
  function resolve(key) {
    // 原名能查到就用原名（legacy 报告）；查不到再走别名（2.x 报告）。
    if (base.head(key)) return key;
    const mapped = ALIAS[key];
    return (mapped && base.head(mapped)) ? mapped : key;
  }
  const wrapped = {};
  ["head", "end", "blocks", "tail", "find", "contains"].forEach(function (fn) {
    wrapped[fn] = function (key) {
      const args = Array.prototype.slice.call(arguments);
      args[0] = resolve(key);
      return base[fn].apply(base, args);
    };
  });
  window.__sec = wrapped;
})();
"""


# Bump the version whenever references/template/section*.md changes structure.
# --------------------------------------------------------------------------- #
DMS_CONTRACT = SectionContract(
    version="dms/1.5.0",
    sections=[
        SectionSpec("hero_verdict", [r"^一句话盘面判断$"], level=3,
                    source="references/report_template.md:1"),
        SectionSpec("sentiment_trend", [r"^情绪趋势$"], level=3,
                    source="references/template/section1.md:3"),
        SectionSpec("index_trend", [r"^指数趋势$"], level=3,
                    source="references/template/section1.md:24"),
        SectionSpec("market_style", [r"^市场风格$"], level=3,
                    degraded_patterns=[r"风格证据不足，不强行定性"],
                    source="references/template/section1.md:34"),
        SectionSpec("m3_mainline", [r"^主线判定$"], level=3,
                    degraded_patterns=[r"无二星/三星主线，赚钱效应偏资金轮动"],
                    source="references/template/section3.md:7"),
        # 唯一允许整节缺席的一节：没有 ★★★ 主线时模板要求连标题带兜底句一起不输出
        # （d63d4a2）。所以它不是「降级为一句话」，而是真的不在——没有 degraded_patterns。
        # 在场与否由 _validate_dynamic_catalyst 对着 3.1 的 ★★★ 行数双向判定。
        SectionSpec("m3_catalyst", [r"^催化与细分线路推演$"], level=3, required=False,
                    source="references/template/section3.md:27"),
        SectionSpec("m3_leaders", [r"主线领导股与弹性股"], level=3,
                    degraded_patterns=[r"(?:领导股尚未浮现|暂无可靠的(?:领导股|弹性股)|(?:领导股|弹性股)证据不足)"],
                    source="references/template/section3.md:44"),
        SectionSpec("m4_decline", [r"^亏钱效应（爆量下跌）$"], level=2,
                    source="references/template/section4.md:1"),
        SectionSpec("m4_risk_types", [r"^风险类型归纳$"], level=3,
                    source="references/template/section4.md:5"),
        SectionSpec("m4_decline_details", [r"^高强度爆量下跌(?:个股)?明细$"], level=3,
                    source="references/template/section4.md:13"),
        SectionSpec("m5_capacity_up", [r"^容量上涨明细$"], level=3,
                    degraded_patterns=[r"暂无命中"],
                    source="references/template/section5.md:5"),
        SectionSpec("m5_monthly_base", [r"^(?:全市场)?月线平台突破明细$"], level=3,
                    degraded_patterns=[r"暂无命中", r"(?:月线|Tushare)[^。；\n]{0,20}(?:不可用|失败)"],
                    source="references/template/section5.md:13"),
        SectionSpec("m5_early_limit", [r"^10:30 前涨停明细$"], level=3,
                    degraded_patterns=[r"暂无命中", r"JRJ[^。；\n]{0,20}(?:不可用|error|错误)"],
                    source="references/template/section5.md:21"),
        SectionSpec("m5_discount_relaunch", [r"^折扣启动明细$"], level=3,
                    degraded_patterns=[r"暂无命中"],
                    source="references/template/section5.md:29"),
        SectionSpec("m5_overlap", [r"^交叉命中上涨归因$"], level=3,
                    degraded_patterns=[r"今日四组之间无交叉命中股票"],
                    source="references/template/section5.md:37"),
    ],
    order="strict",
)


# --------------------------------------------------------------------------- #
# Data loading (market-sense-specific)
# --------------------------------------------------------------------------- #
def load_market_data(path: Path) -> dict:
    if not path.exists():
        return {
            "metadata": {"missing": True, "source": str(path)},
            "columns": [],
            "records": [],
            "series": {},
            "quality": {"records_available": 0, "has_120_records": False},
        }
    return json.loads(path.read_text(encoding="utf-8"))


def report_trade_date(input_path: Path) -> Optional[str]:
    match = re.match(r"^report_(\d{8})$", input_path.stem)
    return match.group(1) if match else None


def market_data_for_report(payload: dict, trade_date: Optional[str], source_path: Path) -> dict:
    """Date-scope chart data and reject stale derivatives.

    A global market_data.json may extend beyond a historical report date, so
    the renderer filters future rows.  For dated daily reports, the requested
    date itself is mandatory; otherwise a stale JSON must fail closed.
    """
    records = payload.get("records") or []
    eligible = [
        row for row in records
        if isinstance(row, dict)
        and str(row.get("trade_date") or "")
        and (not trade_date or str(row.get("trade_date")) <= trade_date)
    ]
    eligible_dates = {str(row.get("trade_date")) for row in eligible}
    source_window_end = str((payload.get("metadata") or {}).get("window_end") or "")
    if trade_date and trade_date not in eligible_dates:
        raise RuntimeError(
            "market chart data freshness gate failed: "
            f"required trade_date={trade_date}, window_end={source_window_end or 'missing'}, "
            f"path={source_path}"
        )
    scoped = {}
    scoped_metadata = dict(payload.get("metadata") or {})
    if trade_date:
        scoped_metadata["report_trade_date"] = trade_date
        scoped_metadata["window_end"] = trade_date
    scoped["metadata"] = scoped_metadata
    scoped["records"] = sorted(eligible, key=lambda row: str(row["trade_date"]))[-90:]
    scoped_quality = dict(payload.get("quality") or {})
    scoped_quality["records_available"] = len(eligible)
    scoped_quality["has_120_records"] = len(eligible) >= 120
    scoped["quality"] = scoped_quality
    return scoped


def default_evidence_path(input_path: Path) -> Optional[Path]:
    match = re.match(r"^report_(\d{8})$", input_path.stem)
    if not match:
        return None
    return input_path.with_name(f"evidence_{match.group(1)}_utf8.json")


def default_kline_path(input_path: Path) -> Optional[Path]:
    match = re.match(r"^report_(\d{8})$", input_path.stem)
    if not match:
        return None
    return input_path.with_name(f"kline_{match.group(1)}.json")


def load_evidence(path: Optional[Path]) -> dict:
    if path is None or not path.exists():
        return {
            "metadata": {"missing": True, "source": str(path) if path is not None else ""},
            "market_trend": {"indices": {}},
        }
    return json.loads(path.read_text(encoding="utf-8"))


def load_stock_klines(evidence: dict, kline_path: Optional[Path]) -> dict:
    """Stock klines live in a sibling kline_YYYYMMDD.json; older evidence
    files carried them inline under stock_kline_records."""
    if kline_path is not None and kline_path.exists():
        return json.loads(kline_path.read_text(encoding="utf-8"))
    inline = evidence.get("stock_kline_records")
    return inline if isinstance(inline, dict) else {}


def _recent_bars(rows, limit, omit):
    dated = sorted(
        (row for row in rows if isinstance(row, dict)),
        key=lambda row: str(row.get("trade_date") or row.get("date") or ""),
    )
    return [{k: v for k, v in row.items() if k not in omit} for row in dated[-limit:]]


def _finite_number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def extract_index_kline_payload(evidence: dict, source_path: Optional[Path]) -> Dict[str, Any]:
    indices = ((evidence.get("market_trend") or {}).get("indices") or {})
    payload: Dict[str, Any] = {
        "metadata": {
            "source": str(source_path) if source_path is not None else "",
            "missing": bool((evidence.get("metadata") or {}).get("missing")),
        },
        "indices": {},
    }
    for key in ("shanghai", "chinext", "star50"):
        item = indices.get(key) or {}
        records = item.get("kline_records") if isinstance(item, dict) else []
        if isinstance(records, list):
            records = _recent_bars(records, INDEX_KLINE_DISPLAY_DAYS, {"vol"})
        else:
            records = []
        payload["indices"][key] = {
            "available": bool(item.get("available")) and bool(records),
            "name": item.get("name"),
            "ts_code": item.get("ts_code"),
            "trade_date": item.get("trade_date"),
            "kline_days": item.get("kline_days"),
            "kline_days_requested": item.get("kline_days_requested"),
            "records": records,
        }
    return payload


def extract_fed_tide(evidence: dict, report_day: Optional[str]) -> Optional[dict]:
    """Old evidence is unchanged. A new but incomplete block shows an explicit note."""
    indices = ((evidence or {}).get("market_trend") or {}).get("indices") or {}
    chip = indices.get("chinext") or {}
    if "fed_tide" not in chip:
        return None
    block = chip.get("fed_tide") or {}
    bad = {"available": False, "reason": "数据不完整或日期与报告不一致"}
    if not isinstance(block, dict):
        return bad
    if not block.get("available"):
        return {"available": False, "reason": str(block.get("reason") or bad["reason"])}
    rows = block.get("daily_series")
    if not isinstance(rows, list) or len(rows) < 2:
        return bad
    day = block.get("as_of")
    dates = (report_day, chip.get("trade_date"), (evidence.get("metadata") or {}).get("trade_date"))
    if not day or any(d and d != day for d in dates):
        return bad
    prev = ""
    for row in rows:
        if (not isinstance(row, dict) or not isinstance(row.get("trade_date"), str)
                or not re.fullmatch(r"[0-9]{8}", row["trade_date"]) or row["trade_date"] <= prev
                or not isinstance(row.get("phase"), str)
                or not all(_finite_number(row.get(k)) for k in ("close", "upper", "center", "deviation_pct"))):
            return bad
        prev = row["trade_date"]
    if prev != day or rows[-1] != block.get("latest"):
        return bad
    periods, events = block.get("tide_periods"), block.get("rate_events")
    if not isinstance(periods, list) or not periods or not isinstance(events, list):
        return bad
    valid = {r["trade_date"] for r in rows}
    if any(not isinstance(e, dict) or e.get("trade_date") not in valid
           or not _finite_number(e.get("upper")) or not _finite_number(e.get("delta_bp")) for e in events):
        return bad
    if any(not isinstance(p, dict) or p.get("start") not in valid or p.get("end") not in valid
           or not isinstance(p.get("phase"), str) or not isinstance(p.get("count"), int) for p in periods):
        return bad
    bars = chip.get("kline_records") or []
    if bars and _finite_number(bars[-1].get("close")) and not math.isclose(
            rows[-1]["close"], bars[-1]["close"], abs_tol=0.0001):
        return bad
    return block


def register_fed_tide(builder, evidence, report_day):
    payload = extract_fed_tide(evidence, report_day)
    if payload is None:
        return
    name = "chinext-fed-tide" if payload["available"] else "chinext-fed-tide-note"
    builder.add_chart_hook(
        ChartHook(name=name, payload=payload, js=(SCRIPT_ROOT / "chinext_fed_tide.js").read_text(encoding="utf-8")),
        expects=[HookExpectation(name=name, target_sec="index_trend", expect_count=1,
                                 note="三张指数 K 线后的五年潮汐图或数据缺失说明")],
    )


def extract_chinext_pe_payload(evidence: dict) -> Optional[Dict[str, Any]]:
    """创业板指 PE-TTM 图卡载荷；数据缺席或日期对不上创业板 K 线时返回 None。

    返回 None 等于不注册 hook、不声明期望——旧 evidence（没有 pe_ttm 块）重渲染
    不报警；新 evidence 数据对不上 K 线日期时打印告警，让缺失可追踪。
    """
    indices = ((evidence or {}).get("market_trend") or {}).get("indices") or {}
    chinext = indices.get("chinext") or {}
    block = chinext.get("pe_ttm") or {}
    if not isinstance(block, dict) or not block.get("available"):
        return None
    records = [
        row for row in (block.get("records") or [])
        if isinstance(row, dict) and row.get("trade_date") and _finite_number(row.get("pe_ttm"))
    ]
    if not records:
        return None
    kline_date = chinext.get("trade_date")
    if kline_date and block.get("as_of") and str(block["as_of"]) != str(kline_date):
        print(
            f"[warn] chinext pe_ttm as_of={block.get('as_of')} != kline trade_date={kline_date}; "
            "PE chart skipped",
            file=sys.stderr,
        )
        return None
    return {
        "name": "创业板指 PE-TTM",
        "ts_code": block.get("ts_code") or "399006.SZ",
        "as_of": block.get("as_of"),
        "latest": block.get("latest"),
        "percentile_full_history": block.get("percentile_full_history"),
        "history_start": block.get("history_start"),
        "history_days": block.get("history_days"),
        "records": records,
    }


def extract_stock_kline_payload(raw: dict, source_path: Optional[Path], missing: bool = False,
                                table_text: Optional[str] = None) -> Dict[str, Any]:
    raw = raw or {}
    by_ts_code = raw.get("by_ts_code") if isinstance(raw, dict) else {}
    name_to_ts_code = raw.get("name_to_ts_code") if isinstance(raw, dict) else {}
    payload: Dict[str, Any] = {
        "metadata": {
            "source": str(source_path) if source_path is not None else "",
            "missing": missing,
            "kline_days_requested": (raw.get("metadata") or {}).get("kline_days_requested") if isinstance(raw, dict) else None,
            "price_adjustment": (raw.get("metadata") or {}).get("price_adjustment") if isinstance(raw, dict) else None,
        },
        "by_ts_code": {},
        "name_to_ts_code": name_to_ts_code if isinstance(name_to_ts_code, dict) else {},
    }
    if not isinstance(by_ts_code, dict):
        return payload
    cells = set()
    codes = set()
    if table_text is not None:
        codes.update(re.findall(r"\d{6}\.(?:SH|SZ|BJ)", table_text.upper()))
        for line in table_text.splitlines():
            for cell in line.split("|"):
                label = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", cell)
                cleaned = re.sub(r"\s+", "", label).strip("*_`")
                cells.add(cleaned)
                cells.add(re.sub(r"[（(][^）)]*[）)]", "", cleaned))
        cells.discard("")

    def select_names(mapping):
        if table_text is None:
            return mapping
        return {compact: code for name, code in mapping.items()
                if (compact := "".join(name.split())) in cells or code in codes}

    payload["name_to_ts_code"] = select_names(payload["name_to_ts_code"])
    selected = codes | set(payload["name_to_ts_code"].values())
    for ts_code, item in by_ts_code.items():
        if not isinstance(item, dict):
            continue
        if table_text is not None and ts_code not in selected and "".join((item.get("name") or "").split()) not in cells:
            continue
        records = item.get("records")
        if isinstance(records, list):
            records = _recent_bars(records, INDEX_KLINE_DISPLAY_DAYS, {"vol"})
        else:
            records = []
        payload["by_ts_code"][str(ts_code)] = {
            "available": bool(item.get("available")) and bool(records),
            "name": item.get("name"),
            "ts_code": item.get("ts_code") or ts_code,
            "trade_date": item.get("trade_date"),
            "price_adjustment": item.get("price_adjustment") or payload["metadata"].get("price_adjustment"),
            "kline_days": item.get("kline_days"),
            "kline_days_requested": item.get("kline_days_requested"),
            "records": records,
        }

    # 月线平台突破组（4.2）的月线序列：多年底部箱体 + pivot + 突破月，供月线 K 线图。
    monthly_raw = raw.get("monthly") if isinstance(raw, dict) else None
    if isinstance(monthly_raw, dict):
        m_by = monthly_raw.get("by_ts_code")
        m_name = monthly_raw.get("name_to_ts_code")
        monthly_payload: Dict[str, Any] = {
            "by_ts_code": {},
            "name_to_ts_code": m_name if isinstance(m_name, dict) else {},
        }
        monthly_payload["name_to_ts_code"] = select_names(monthly_payload["name_to_ts_code"])
        selected = codes | set(monthly_payload["name_to_ts_code"].values())
        if isinstance(m_by, dict):
            for ts_code, item in m_by.items():
                if not isinstance(item, dict):
                    continue
                if table_text is not None and ts_code not in selected and "".join((item.get("name") or "").split()) not in cells:
                    continue
                records = item.get("records")
                records = _recent_bars(records, MONTHLY_KLINE_DISPLAY_MONTHS, {"pct_chg", "amount"}) if isinstance(records, list) else []
                monthly_payload["by_ts_code"][str(ts_code)] = {
                    "available": bool(records),
                    "name": item.get("name"),
                    "ts_code": item.get("ts_code") or ts_code,
                    "base_top_pivot": item.get("base_top_pivot"),
                    "base_start_month": item.get("base_start_month"),
                    "breakout_month": item.get("breakout_month"),
                    "records": records,
                }
        payload["monthly"] = monthly_payload
    return payload


def extract_state_timeline_payload(evidence: dict) -> Optional[Dict[str, Any]]:
    """状态卡的 100 个交易日轨迹：趋势档 + 极值分 + 情绪脉冲，按交易日对齐画在一张图上。

    三根轴分别来自 `trend_state_card.history`、`extreme_state.recent` 与
    `forward_odds.pulse_history`，都由脚本按日算好；渲染层只负责画，不重算任何
    读数。把三根轴叠在同一条日期轴上，是因为它们经常互相矛盾——退潮档里出现出清
    极值、或者「谨慎」档上蹦出一个脉冲门槛日，恰恰是最该被一眼看见的形态。
    任一轴缺失就少画一行，全缺才返回 None（此时不注册图表，门禁按 no_payload 记）。
    """
    trend = evidence.get("trend_state_card") or {}
    extreme = evidence.get("extreme_state") or {}
    forward = evidence.get("forward_odds") or {}
    states = [
        {"date": str(row.get("date") or ""), "state": str(row.get("state") or ""),
         "phase": row.get("phase") or "", "groups": row.get("groups") or []}
        for row in (trend.get("history") or [])
        if isinstance(row, dict) and row.get("date") and row.get("state")
    ] if trend.get("available") else []
    scores = [
        {"date": str(row.get("date") or ""), "washout": row.get("washout"), "top": row.get("top")}
        for row in (extreme.get("recent") or [])
        if isinstance(row, dict) and row.get("date")
    ] if extreme.get("available") else []
    pulse = [
        {"date": str(row.get("date") or ""), "legs": row.get("legs"), "gate": bool(row.get("gate"))}
        for row in (forward.get("pulse_history") or [])
        if isinstance(row, dict) and row.get("date")
    ] if forward.get("available") else []
    if not states and not scores and not pulse:
        return None
    states = sorted(states, key=lambda row: row["date"])[-CARD_TIMELINE_DISPLAY_DAYS:]
    scores = sorted(scores, key=lambda row: row["date"])[-CARD_TIMELINE_DISPLAY_DAYS:]
    pulse = sorted(pulse, key=lambda row: row["date"])[-CARD_TIMELINE_DISPLAY_DAYS:]
    return {
        "states": states,
        "scores": scores,
        "pulse": pulse,
        "display_days": CARD_TIMELINE_DISPLAY_DAYS,
        "washout_max": (extreme.get("washout") or {}).get("max_score", 6),
        "top_max": (extreme.get("top") or {}).get("max_score", 5),
        "pulse_max": forward.get("max_legs", 4),
        "data_through": ((trend.get("data_through") if trend.get("available") else None) or extreme.get("data_through")
                         or forward.get("data_through")),
    }


def extract_concentration_payload(evidence: dict) -> Optional[Dict[str, Any]]:
    """集中度卡的 100 个交易日轨迹：CR1% 单线 + 逐日驱动状态点。

    数据全部来自 `turnover_concentration.recent`（脚本按日算好），渲染层只画不
    算。卡缺失或序列为空返回 None（不注册图表，门禁按 no_payload 记账）。
    """
    card = evidence.get("turnover_concentration") or {}
    if not card.get("available"):
        return None
    recent = [
        {
            "date": str(row.get("date") or ""),
            "cr_1pct": row.get("cr_1pct"),
            "state": row.get("state"),
        }
        for row in (card.get("recent") or [])
        if isinstance(row, dict) and row.get("date")
    ]
    if not recent:
        return None
    recent = sorted(recent, key=lambda row: row["date"])[-CARD_TIMELINE_DISPLAY_DAYS:]
    return {
        "recent": recent,
        "display_days": CARD_TIMELINE_DISPLAY_DAYS,
        "data_through": card.get("data_through"),
    }


def _clean_style_series_records(records: Any, display_days: int) -> List[Dict[str, Any]]:
    cleaned: List[Dict[str, Any]] = []
    if not isinstance(records, list):
        return cleaned
    for row in records:
        if not isinstance(row, dict):
            continue
        trade_date = str(row.get("trade_date") or "").strip()
        close = row.get("close")
        if trade_date and _finite_number(close):
            cleaned.append({"trade_date": trade_date, "close": round(close, 2)})
    return sorted(cleaned, key=lambda item: item["trade_date"])[-display_days:]


def extract_style_series_payload(evidence: dict, display_days: int = 60) -> Optional[Dict[str, Any]]:
    style = ((evidence or {}).get("market_trend") or {}).get("market_style") or {}
    if not isinstance(style, dict) or not style.get("available"):
        return None
    indices = style.get("indices") or {}
    items: List[Dict[str, Any]] = []
    for key, item in indices.items():
        if not isinstance(item, dict) or not item.get("available"):
            continue
        series = item.get("series") or {}
        records = _clean_style_series_records(series.get("records"), display_days)
        if not records:
            continue
        items.append({
            "key": key,
            "name": item.get("name"),
            "style_role": item.get("style_role"),
            "proxy_note": item.get("proxy_note"),
            "records": records,
        })
    if not items:
        return None
    return {
        "display_days": int(display_days),
        "trade_date": style.get("trade_date"),
        "indices": items,
    }


STYLE_FACTOR_TABLE_MARKER = "风格因子"
_STYLE_FACTOR_TABLE_RE = re.compile(r"^[ \t]*\|\s*(?:\*\*|__)?风格因子(?:\*\*|__)?\s*\|", re.M)


def default_style_factor_path(input_path: Path) -> Optional[Path]:
    match = re.match(r"^report_(\d{8})$", input_path.stem)
    if not match:
        return None
    return input_path.with_name(f"style_factors_{match.group(1)}.json")


def style_factor_target_section(markdown_text: str, contract: Any) -> Optional[str]:
    """「风格因子」表落在哪个契约章节里（2.x 通常是第 1 章 1.3，legacy 是市场风格节）。

    放置校验按章节判定，所以期望章节必须在构建期从 Markdown 本身读出来，
    而不是写死——模型把 1.3 挪进第 2 章时图也跟着走，而不是被判越界。
    """
    from dms_output_contract import _resolve_markdown_sections

    try:
        sections = _resolve_markdown_sections(markdown_text, contract.sections)
    except ContractError:
        return None
    # 先查最细的节：legacy 的 market_style 是 h3，嵌在更大的章节里
    for key in ("market_style", "pos_gate", "temp_macro"):
        section = sections.get(key)
        if section is not None and _STYLE_FACTOR_TABLE_RE.search(section.body):
            return key
    return None


def extract_style_factor_payload(
    evidence: dict,
    series_path: Optional[Path],
    target_sec: str,
) -> Optional[Dict[str, Any]]:
    """风格因子面板载荷 = evidence 读数 + 旁路 style_factors_YYYYMMDD.json 日频曲线。

    读数不可用返回 None（报告里理应写了降级句、也就不会有「风格因子」表）；读数可用
    但曲线缺失或日期对不上则直接失败——拿别的日子的曲线配今天的读数，比不画更糟。
    """
    style = ((evidence or {}).get("market_trend") or {}).get("market_style") or {}
    block = style.get("style_factors") or {}
    if not block.get("available"):
        return None
    series: Optional[Dict[str, Any]] = None
    if series_path is not None and series_path.exists():
        series = json.loads(series_path.read_text(encoding="utf-8"))
    elif isinstance(evidence.get("style_factor_series"), dict):
        series = evidence["style_factor_series"]
    if not series:
        raise RuntimeError(
            "style factor series missing: evidence has style_factors readings but "
            f"{series_path} does not exist (rerun daily.build-evidence)"
        )
    if series.get("as_of") != block.get("as_of"):
        raise RuntimeError(
            "style factor series freshness gate failed: "
            f"series as_of={series.get('as_of')}, readings as_of={block.get('as_of')}, path={series_path}"
        )
    qa = [
        {k: e.get(k) for k in ("symbol", "name", "ts_code", "role", "ok", "source", "start", "end",
                                 "rows", "missing_trade_days", "max_abs_daily_return_pct", "valid_note",
                                 "crosscheck", "error")}
        for e in block.get("qa") or []
    ]
    keys = ("size", "growth", "small_tail", "dividend")
    views = {k: v for k, v in (series.get("views") or {}).items() if k in ("60d", "1y", "3y")}
    starts = [stat["from"] for key, stat in views.get("3y", {}).items() if key in keys and stat.get("from")]
    start = min(starts, default="")
    dates = series.get("dates") or []
    indices = [i for i, date in enumerate(dates) if date >= start]
    factors = {}
    for key, factor in (series.get("factors") or {}).items():
        if key in keys:
            levels = factor.get("level") or []
            factors[key] = {"level": [levels[i] if i < len(levels) else None for i in indices]}
    return {
        "target_sec": target_sec,
        "as_of": block.get("as_of"),
        "source": block.get("source"),
        "coverage": block.get("coverage"),
        "boundaries": block.get("boundaries") or [],
        "order": block.get("order") or [],
        "metrics": block.get("metrics") or {},
        "sensitivity": block.get("sensitivity_total_return") or [],
        "tr_note": block.get("total_return_note"),
        "tr_status": block.get("total_return_status") or {},
        "cells": block.get("style_cells") or [],
        "corr": block.get("factor_correlations") or {},
        "qa": qa,
        "dates": [dates[i] for i in indices],
        "factors": factors,
        "views": views,
    }


# --------------------------------------------------------------------------- #
# Decorations: pill vocabulary + "一句话盘面判断" hero card (mechanism lives in
# the shared package; here we only declare the market-sense-specific data).
# --------------------------------------------------------------------------- #
MARKET_SENSE_PILL_RULES = [
    (r"^高位强势股退潮$", "pill neg"),
    (r"^流动性杀跌$", "pill warn"),
    (r"^主线内部分歧$", "pill warn"),
    (r"^高位趋势$", "pill"),
    (r"^高$", "pill neg"),
    (r"^中$", "pill warn"),
    (r"^低$", "pill pos"),
    (r"^领导股$", "pill"),
    (r"^弹性股$", "pill violet"),
    (r"^启动型$|^持续换手型$|^分歧型$", "pill"),
    (r"^[ABC]$", "pill"),
]

HERO_KEYWORDS = "上证|创业板|科创50|国证2000|中证红利|半导体设备与材料|电力能源"
MARKET_SENSE_EXTRA_CSS = """
.fed-tide { margin: 14px 0; break-inside: avoid; font-variant-numeric: tabular-nums; }
.fed-tide .tide-head { display:flex; flex-wrap:wrap; align-items:center; justify-content:space-between; gap:6px; }
.fed-tide .chart-title { font-size:17px; margin:0; }
.fed-tide .legend { border:none; padding:0; margin:0; }
.fed-tide .tide-stats { display:grid; grid-template-columns:repeat(5,1fr); margin:14px 0; gap:10px; }
.fed-tide .tide-stats div { padding-left:14px; border-left:1px solid var(--line-1); }
.fed-tide .tide-stats div:first-child { padding-left:0; border:none; }
.fed-tide .tide-stats span,.fed-tide .tide-note { font-size:12px; line-height:1.65; color:var(--muted); }
.fed-tide .tide-stats b { display:block; font-size:19px; line-height:1.35; font-weight:600; }
.fed-tide .tide-note { margin-top:6px; }
.fed-tide .tide-scroll { overflow-x:auto; }
.fed-tide .tide-scroll:focus-visible { outline:2px solid var(--blue); }
.fed-tide .tide-scroll svg { display:block; width:100%; height:auto; min-width:820px; overflow:hidden; }
@media(max-width:700px) {
 .fed-tide .tide-stats { grid-template-columns:repeat(3,minmax(0,1fr)); }
 .fed-tide .tide-stats div { border:none; padding-left:0; }
 .fed-tide .tide-stats b { font-size:16px; }
}
@media print { .fed-tide .tide-scroll svg { min-width:0; } }

.trend-state-card { border: 1px solid var(--line-2); border-radius: 12px; padding: 14px 18px; margin: 14px 0 22px; background: rgba(127,127,127,.05); }
.trend-state-card .tsc-head { display: flex; align-items: center; gap: 10px; margin-bottom: 8px; flex-wrap: wrap; }
.trend-state-card .tsc-state { font-weight: 700; font-size: 14px; padding: 2px 12px; border-radius: 999px; }
.trend-state-card .tsc-state.s-pos { background: rgba(40,160,90,.14); color: #1e8449; }
.trend-state-card .tsc-state.s-std { background: rgba(127,127,127,.14); color: var(--ink-2, #555); }
.trend-state-card .tsc-state.s-warn { background: rgba(230,160,30,.16); color: #b9770e; }
.trend-state-card .tsc-state.s-neg { background: rgba(220,60,60,.14); color: #c0392b; }
.trend-state-card .tsc-state.s-ice { background: rgba(70,120,220,.16); color: #2e5fb8; }
.trend-state-card .tsc-extreme { font-weight: 600; font-size: 13px; padding: 2px 10px; border-radius: 999px; background: rgba(127,127,127,.12); color: var(--ink-2, #555); }
.trend-state-card .tsc-extreme.x-wash { background: rgba(70,120,220,.16); color: #2e5fb8; }
.trend-state-card .tsc-extreme.x-top { background: rgba(230,160,30,.16); color: #b9770e; }
.trend-state-card .tsc-through { margin-left: auto; font-size: 12px; color: var(--ink-3, #888); }
.trend-state-card ul { margin: 0; padding: 0; list-style: none; }
.trend-state-card li { padding: 5px 0; border-top: 1px dashed var(--line-2); font-size: 13px; line-height: 1.65; }
.trend-state-card li:first-child { border-top: 0; }
.state-timeline { margin-top: 12px; border-top: 1px dashed var(--line-2); padding-top: 10px; overflow-x: auto; }
.concentration-timeline { margin-top: 14px; }
.concentration-timeline .concentration-reading { margin-bottom: 6px; }
.concentration-timeline .concentration-caption { font-size: 12px; color: var(--ink-3, #888); margin-bottom: 4px; }
.concentration-timeline .concentration-chart { overflow-x: auto; }
.concentration-timeline .concentration-chart svg { width: 100%; min-width: 640px; }
.concentration-timeline .stl-legend { gap: 4px 12px; }
.concentration-timeline .stl-legend .cr-key { width: 16px; height: 2px; }
.concentration-timeline .stl-legend .driver-key { border-radius: 50%; }
.state-timeline svg { display: block; max-width: 100%; height: auto; }
.state-timeline .stl-legend { display: flex; flex-wrap: wrap; gap: 10px; margin-top: 6px; font-size: 11px; color: var(--ink-3, #888); }
.state-timeline .stl-legend span { display: inline-flex; align-items: center; gap: 4px; }
.state-timeline .stl-legend i { width: 10px; height: 10px; border-radius: 2px; display: inline-block; }
.kline-grid { grid-template-columns: repeat(3, minmax(0, 1fr)); }
.style-compare-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 16px; margin: 12px 0 22px; }
.style-compare-card { min-width: 0; margin: 0; }
.style-compare-legend { display: flex; flex-wrap: wrap; gap: 6px 12px; color: var(--ink-3); font-size: 12px; margin-top: 6px; padding-top: 6px; border-top: 1px solid var(--line-2); }
.style-compare-legend span { display: inline-flex; align-items: center; gap: 6px; font-family: var(--font-mono); }
.style-compare-legend svg { width: 24px; height: 8px; overflow: visible; }
.style-compare-note { margin-top: 6px; color: var(--ink-3); font-size: 12px; line-height: 1.55; }
@media (max-width: 900px) { .style-compare-grid { grid-template-columns: 1fr; } }
.sf-panel { margin: 14px 0 24px; }
.sf-head { font-size: 12px; color: var(--ink-3); margin-bottom: 10px; line-height: 1.6; }
.sf-panel th { position: static; }
.sf-panel td.sf-rowh { font-weight: 600; color: var(--ink-1); white-space: nowrap; }
.sf-note { font-size: 12px; color: var(--ink-3); margin-top: 6px; line-height: 1.55; }
.sf-toolbar { position: sticky; top: 0; z-index: 5; display: flex; flex-wrap: wrap; gap: 8px; align-items: center; padding: 8px 0; margin-bottom: 8px; background: var(--bg); border-bottom: 1px solid var(--line-2); }
.sf-toolbar span { font-size: 12px; color: var(--ink-3); margin-right: auto; }
.sf-range { background: var(--surface); border: 1px solid var(--line-2); border-radius: 6px; padding: 5px 12px; font-size: 12px; cursor: pointer; color: var(--ink-2); }
.sf-range.active { background: #27797b; border-color: #27797b; color: #fff; }
.sf-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 14px; }
.sf-chart-card { min-width: 0; margin: 0; }
.sf-window-note { font-size: 11.5px; color: var(--ink-3); margin-top: 4px; font-variant-numeric: tabular-nums; }
.sf-details { margin-top: 14px; border: 1px solid var(--line-2); border-radius: var(--r-md); padding: 8px 14px; font-size: 13px; line-height: 1.65; }
.sf-details summary { cursor: pointer; font-weight: 600; }
.sf-details h4 { margin: 14px 0 4px; font-size: 13px; }
.sf-table-wrap { overflow-x: auto; }
.sf-table-wrap table { border-collapse: collapse; width: 100%; min-width: 0; font-size: 12px; margin: 6px 0; }
.sf-table-wrap th, .sf-table-wrap td { padding: 5px 8px; border-bottom: 1px solid var(--line-2); text-align: left; white-space: nowrap; }
@media (max-width: 900px) { .sf-grid { grid-template-columns: 1fr; } }
@media (max-width: 900px) { .kline-grid { grid-template-columns: repeat(2, minmax(0, 1fr)); } }
@media (max-width: 560px) { .kline-grid { grid-template-columns: 1fr; } }
"""


# Upgrade the trend-state readings at the top of "1.1 情绪趋势" (the ULs whose
# first item is 趋势状态) into a styled state card with a coloured state badge;
# the sentiment table and the ==趋势判断== highlight stay outside the card.
# 2.x 报告的读数 UL 在第 1 章「环境与仓位总闸门」的 1.2 小节里，不在章头直后，
# 所以先在 pos_gate 全节里扫「趋势状态」开头的 UL；legacy 报告仍走节标题直后的
# 连续 UL 路径。pos_gate 必须排在 sentiment_trend 之前——别名装饰会把后者重映射
# 到 temp_macro（第 2 章），那里没有读数 UL。
TREND_STATE_CARD_JS = r"""(function () {
  const root = document.getElementById("report-body");
  if (!root) return;
  const sec = window.__sec;
  let insertAfter = null;
  let uls = [];
  if (sec) {
    for (const key of ["pos_gate", "sentiment_trend"]) {
      const h = sec.head(key);
      if (!h) continue;
      /* 2.x：读数 UL 藏在 1.2 小节里，扫整个 section 的顶层块 */
      for (const block of sec.blocks(key)) {
        if (block.tagName === "UL" && /^\s*趋势状态[：:]/.test(block.textContent)) {
          uls.push(block);
          break;
        }
      }
      if (uls.length) {
        insertAfter = uls[0];
        let next = insertAfter.nextElementSibling;
        while (next && next.tagName === "UL") {
          uls.push(next);
          next = next.nextElementSibling;
        }
        break;
      }
    }
  }
  if (!sec || !insertAfter) {
    if (window.__render) window.__render.fail("decoration:trend-state-card", "readings UL (趋势状态…) not found in [pos_gate]/[sentiment_trend]");
    return;
  }
  const card = document.createElement("aside");
  card.className = "trend-state-card";
  const head = document.createElement("div");
  head.className = "tsc-head";
  card.appendChild(head);
  insertAfter.after(card);
  uls.forEach(ul => card.appendChild(ul));

  const items = Array.from(card.querySelectorAll("li"));
  const trendLi = items.find(li => /^\s*趋势状态[：:]/.test(li.textContent));
  const m = trendLi && /^\s*趋势状态[：:]\s*(深度退潮|退潮|冰点|谨慎|标准|进攻)(\s*·\s*(?:企稳|修复中|恶化中))?(?:\s*[（(]第\s*(\d+)\s*日[）)])?/.exec(trendLi.textContent);
  if (m) {
    const cls = { "进攻": "s-pos", "标准": "s-std", "谨慎": "s-warn", "退潮": "s-neg", "深度退潮": "s-neg", "冰点": "s-ice" }[m[1]];
    const badge = document.createElement("span");
    badge.className = "tsc-state " + cls;
    badge.textContent = m[1] + (m[2] || "") + (m[3] ? "（第 " + m[3] + " 日）" : "");
    head.appendChild(badge);
    if (trendLi.textContent.trim() === m[0].trim()) trendLi.remove();
  }
  /* 极值轴单独起一个胶囊：它和趋势档是两根正交的轴，并排放才不会被读成
     "趋势档的补充说明"。行文里那条 li 同样收进卡头，避免重复。
     legacy 写「极值轴：出清 0/6 ｜ 顶部 0/5」，2.x 写「极值状态：底部出清分 0/6、
     顶部拥挤分 1/5」，两种都认；分母取行文里带的实际 max。 */
  const extremeLi = items.find(li => /^\s*极值(?:轴|状态)[：:]/.test(li.textContent));
  const ex = extremeLi && /极值(?:轴|状态)[：:][\s\S]*?出清(?:分)?[^0-9]*(\d+)\s*\/\s*(\d+)[^\n]*?顶部(?:拥挤分)?[^0-9]*(\d+)\s*\/\s*(\d+)/.exec(extremeLi.textContent);
  if (ex) {
    const wash = Number(ex[1]), washMaxTxt = Number(ex[2]) || 6;
    const top = Number(ex[3]), topMaxTxt = Number(ex[4]) || 5;
    const pill = document.createElement("span");
    pill.className = "tsc-extreme" + (wash >= 2 ? " x-wash" : (top >= 2 ? " x-top" : ""));
    pill.textContent = "出清 " + wash + "/" + washMaxTxt + " ｜ 顶部 " + top + "/" + topMaxTxt;
    head.appendChild(pill);
    if (extremeLi.textContent.trim() === ex[0].trim()) extremeLi.remove();
  }
  if (!head.childElementCount) head.remove();
})();"""


# --------------------------------------------------------------------------- #
# 100 个交易日轨迹时间轴：趋势档色带 + 极值分柱 + 情绪脉冲，全部按交易日对齐。
# 读数来自脚本，这里只负责画。
# --------------------------------------------------------------------------- #
STATE_TIMELINE_JS = r"""
const states = __payload.states || [];
const scores = __payload.scores || [];
const pulse = __payload.pulse || [];
const washMax = __payload.washout_max || 6;
const topMax = __payload.top_max || 5;
const pulseMax = __payload.pulse_max || 4;
const SEC = window.__sec;
const REPORT = window.__render;
const hook = "state-timeline";

/* 2.x：状态卡（.trend-state-card）在本装饰之前的 ui 装饰里已建好，时间轴挂进卡里；
   卡没建成时退到 pos_gate（2.x）或 sentiment_trend（legacy）的节标题，此时插在
   标题之后而不是标题内部——塞进 <h2> 里视觉上是断行的。 */
const anchor = document.querySelector(".trend-state-card")
  || (SEC && (SEC.head("pos_gate") || SEC.head("sentiment_trend")));
if (!anchor) {
  REPORT.fail("hook:" + hook, "no trend-state-card or [pos_gate]/[sentiment_trend] heading to anchor to");
  return;
}
if (!states.length && !scores.length && !pulse.length) {
  REPORT.attest(hook, { rendered: 0, matched: 0, expected: 1, unmatched: [{ name: "state-timeline", reason: "no_payload" }] });
  return;
}

const STATE_COLOR = {
  "进攻": "#1e8449", "标准": "#8a8a8a", "谨慎": "#d9a441",
  "退潮": "#d1604f", "深度退潮": "#a32f22", "冰点": "#2e5fb8"
};
const STATE_ORDER = ["进攻", "标准", "谨慎", "退潮", "深度退潮", "冰点"];

/* 两轴的日期取并集后排序：极值卡与趋势卡的可用窗口不一定一样长 */
const dates = Array.from(new Set([].concat(
  states.map(s => s.date), scores.map(s => s.date), pulse.map(s => s.date)
))).filter(Boolean).sort();
const stateBy = Object.fromEntries(states.map(s => [s.date, s]));
const scoreBy = Object.fromEntries(scores.map(s => [s.date, s]));
const pulseBy = Object.fromEntries(pulse.map(s => [s.date, s]));
/* 门槛日：脉冲轴唯一有判据意义的东西，画成贯穿全图的竖线，
   好让「这天趋势档是什么、出清分几分」一眼可对照 */
const gateDates = new Set(pulse.filter(p => p.gate).map(p => p.date));

const n = dates.length;
const padL = 52, padR = 18, padT = 16, padB = 24;
const cellW = Math.max(18, Math.min(38, Math.floor((700 - padL - padR) / Math.max(n, 1))));
const W = padL + padR + cellW * n;
const ribbonH = 26, gap = 10, barH = 26;
const rows = states.length ? [{ key: "ribbon", h: ribbonH }] : [];
if (scores.length) rows.push({ key: "washout", h: barH }, { key: "top", h: barH });
if (pulse.length) rows.push({ key: "pulse", h: barH });
const H = padT + padB + rows.reduce((a, r) => a + r.h, 0) + gap * (rows.length - 1);

const NS = "http://www.w3.org/2000/svg";
const svg = document.createElementNS(NS, "svg");
svg.setAttribute("viewBox", `0 0 ${W} ${H}`);
svg.setAttribute("width", String(W));
svg.setAttribute("height", String(H));
svg.style.minWidth = Math.min(W, 640) + "px";
svg.setAttribute("role", "img");
svg.setAttribute("aria-label", "近 " + n + " 个交易日的趋势档位、极值分与情绪脉冲轨迹");

function label(x, y, text, opts) {
  const t = document.createElementNS(NS, "text");
  t.setAttribute("x", String(x));
  t.setAttribute("y", String(y));
  t.setAttribute("font-size", (opts && opts.size) || "10");
  t.setAttribute("fill", (opts && opts.fill) || "currentColor");
  t.setAttribute("text-anchor", (opts && opts.anchor) || "start");
  if (opts && opts.weight) t.setAttribute("font-weight", opts.weight);
  t.setAttribute("opacity", (opts && opts.opacity) || "0.75");
  t.textContent = text;
  return t;
}

// —— 脉冲门槛日的贯穿竖线：先画，让它落在所有色带与柱子之下
gateDates.forEach(d => {
  const k = dates.indexOf(d);
  if (k < 0) return;
  const band = document.createElementNS(NS, "rect");
  band.setAttribute("x", String(padL + k * cellW));
  band.setAttribute("y", String(padT - 4));
  band.setAttribute("width", String(cellW));
  band.setAttribute("height", String(H - padT - padB + 8));
  band.setAttribute("fill", "#7b2fbe");
  band.setAttribute("fill-opacity", "0.12");
  const t = document.createElementNS(NS, "title");
  t.textContent = d + "　情绪脉冲四腿全中";
  band.appendChild(t);
  svg.appendChild(band);
});

let y = padT;
// —— 档位色带：同一档位连续的几天并成一段，段上写档位名
if (states.length) {
  svg.appendChild(label(4, y + ribbonH / 2 + 4, "趋势档", { size: "11", opacity: "0.85" }));
  let i = 0;
  while (i < n) {
    const cur = (stateBy[dates[i]] || {}).state || "";
    let j = i;
    while (j + 1 < n && ((stateBy[dates[j + 1]] || {}).state || "") === cur) j++;
    const x = padL + i * cellW;
    const w = (j - i + 1) * cellW;
    const rect = document.createElementNS(NS, "rect");
    rect.setAttribute("x", String(x + 0.5));
    rect.setAttribute("y", String(y));
    rect.setAttribute("width", String(Math.max(w - 1, 1)));
    rect.setAttribute("height", String(ribbonH));
    rect.setAttribute("rx", "3");
    rect.setAttribute("fill", cur ? (STATE_COLOR[cur] || "#8a8a8a") : "rgba(127,127,127,.18)");
    rect.setAttribute("fill-opacity", cur ? "0.85" : "1");
    const title = document.createElementNS(NS, "title");
    const phase = (stateBy[dates[i]] || {}).phase || "";
    title.textContent = dates[i] + (j > i ? " ~ " + dates[j] : "") + "　" + (cur || "无数据") + (phase ? "·" + phase : "");
    rect.appendChild(title);
    svg.appendChild(rect);
    if (cur) {
      const short = { "深度退潮": "深退", "标准": "标准", "进攻": "进攻" }[cur] || cur;
      const text = w >= cur.length * 12 + 8 ? cur : (w >= short.length * 10 + 6 ? short : "");
      if (text) {
        svg.appendChild(label(x + w / 2, y + ribbonH / 2 + 4, text,
          { anchor: "middle", fill: "#fff", opacity: "0.95", weight: "600", size: text === cur ? "11" : "9" }));
      }
    }
    i = j + 1;
  }
  y += ribbonH + gap;
}

// —— 极值分：0~max 的小柱，出清分向上、顶部分向上但换色，阈值线画在 2 分处
function bars(key, max, color, name, threshold) {
  svg.appendChild(label(4, y + barH / 2 + 4, name, { size: "11", opacity: "0.85" }));
  const thrY = y + barH - (threshold / max) * barH;
  const line = document.createElementNS(NS, "line");
  line.setAttribute("x1", String(padL)); line.setAttribute("x2", String(padL + n * cellW));
  line.setAttribute("y1", String(thrY)); line.setAttribute("y2", String(thrY));
  line.setAttribute("stroke", "currentColor");
  line.setAttribute("stroke-opacity", "0.25");
  line.setAttribute("stroke-dasharray", "3 3");
  svg.appendChild(line);
  dates.forEach((d, k) => {
    const v = (scoreBy[d] || {})[key];
    if (v === null || v === undefined) return;
    const h = (v / max) * barH;
    const rect = document.createElementNS(NS, "rect");
    rect.setAttribute("x", String(padL + k * cellW + 2));
    rect.setAttribute("y", String(y + barH - Math.max(1, h)));
    rect.setAttribute("width", String(Math.max(cellW - 4, 2)));
    rect.setAttribute("height", String(Math.max(h, v > 0 ? 2 : 1)));
    rect.setAttribute("rx", "1.5");
    rect.setAttribute("fill", color);
    rect.setAttribute("fill-opacity", v >= threshold ? "0.9" : "0.35");
    const title = document.createElementNS(NS, "title");
    title.textContent = d + "　" + name + " " + v + "/" + max;
    rect.appendChild(title);
    svg.appendChild(rect);
    if (v >= threshold) {
      svg.appendChild(label(padL + k * cellW + cellW / 2, y + barH - h - 2, String(v),
        { anchor: "middle", size: "9", fill: color, opacity: "0.95", weight: "600" }));
    }
  });
  y += barH + gap;
}
if (scores.length) {
  bars("washout", washMax, "#2a9d8f", "出清分", 2);
  bars("top", topMax, "#b9770e", "顶部分", 2);
}

// —— 情绪脉冲：腿数是描述、门槛才是判据，所以未满 4 腿一律画成同一种浅色，
//    只有四腿全中才实心加标记。绝不按腿数做渐变——那会把合取门槛读成连续强度。
if (pulse.length) {
  svg.appendChild(label(4, y + barH / 2 + 4, "情绪脉冲", { size: "11", opacity: "0.85" }));
  dates.forEach((d, k) => {
    const p = pulseBy[d];
    if (!p || p.legs === null || p.legs === undefined) return;
    const full = !!p.gate;
    // 非门槛日全部用同高浅条，腿数只留在 tooltip；只有四腿全中占满整行。
    // 这样 1/4、2/4、3/4 不会被视觉误读成连续增强的分数。
    const h = full ? barH : Math.max(4, Math.round(barH * 0.22));
    const rect = document.createElementNS(NS, "rect");
    rect.setAttribute("x", String(padL + k * cellW + 2));
    rect.setAttribute("y", String(y + barH - Math.max(1, h)));
    rect.setAttribute("width", String(Math.max(cellW - 4, 2)));
    rect.setAttribute("height", String(Math.max(h, p.legs > 0 ? 2 : 1)));
    rect.setAttribute("rx", "1.5");
    rect.setAttribute("fill", "#7b2fbe");
    rect.setAttribute("fill-opacity", full ? "0.9" : "0.28");
    const title = document.createElementNS(NS, "title");
    title.textContent = d + "　情绪脉冲 " + p.legs + "/" + pulseMax + (full ? "（四腿全中）" : "（未全中）");
    rect.appendChild(title);
    svg.appendChild(rect);
    if (full) {
      svg.appendChild(label(padL + k * cellW + cellW / 2, y + barH - h - 3, "▲",
        { anchor: "middle", size: "9", fill: "#7b2fbe", opacity: "1", weight: "600" }));
    }
  });
  y += barH + gap;
}

// —— 日期轴：密的时候隔几个标一个，末日必标
const step = cellW >= 34 ? 2 : (cellW >= 24 ? 3 : 4);
dates.forEach((d, k) => {
  // 末日必标；步进标签若紧挨末日就跳过，否则两个日期会叠在一起
  const isLast = k === n - 1;
  if (!isLast && (k % step !== 0 || n - 1 - k < 2)) return;
  const md = d.length >= 10 ? d.slice(5) : d;
  svg.appendChild(label(padL + k * cellW + cellW / 2, H - 6, md, { anchor: "middle", size: "9", opacity: "0.6" }));
});

const wrap = document.createElement("div");
wrap.className = "state-timeline";
const cap = document.createElement("div");
cap.style.cssText = "font-size:12px;opacity:.7;margin-bottom:4px;";
cap.textContent = "近 " + n + " 个交易日轨迹：趋势档 · 极值分 · 情绪脉冲"
  + (__payload.data_through ? "（数据截至 " + __payload.data_through + "）" : "");
wrap.appendChild(cap);
wrap.appendChild(svg);
const legend = document.createElement("div");
legend.className = "stl-legend";
(states.length ? STATE_ORDER : []).forEach(s => {
  const span = document.createElement("span");
  const dot = document.createElement("i");
  dot.style.background = STATE_COLOR[s];
  span.appendChild(dot);
  span.appendChild(document.createTextNode(s));
  legend.appendChild(span);
});
if (scores.length) {
  const note = document.createElement("span");
  note.textContent = "虚线 = 2 分线（出清区 / 顶部风险的起判点）";
  legend.appendChild(note);
}
if (pulse.length) {
  const span = document.createElement("span");
  const dot = document.createElement("i");
  dot.style.background = "#7b2fbe";
  span.appendChild(dot);
  span.appendChild(document.createTextNode("▲ 情绪脉冲四腿全中（紫色竖带标出当日）"));
  legend.appendChild(span);
}
wrap.appendChild(legend);
if (/^H[1-6]$/.test(anchor.tagName || "")) anchor.after(wrap); else anchor.appendChild(wrap);
REPORT.attest(hook, { rendered: 1, matched: 1, expected: 1, unmatched: [], el: wrap });
"""


# --------------------------------------------------------------------------- #
# 100 个交易日成交额集中度轨迹：CR1% 单线 + 非常态日的驱动状态点。
# 读数来自 turnover_concentration 卡，这里只负责画。dms/2.4.0 起去掉量能色带与
# CR5% 线：两档分歧已写在读数括号里，图只承担"头部占比怎么走"这一件事。
# --------------------------------------------------------------------------- #
CONCENTRATION_TIMELINE_JS = r"""
const rows = __payload.recent || [];
const SEC = window.__sec;
const REPORT = window.__render;
const hook = "concentration-timeline";

if (!SEC || !SEC.head("pos_gate")) {
  REPORT.attest(hook, { rendered: 0, matched: 0, expected: 1,
    unmatched: [{ name: hook, reason: "no_payload" }], note: "no [pos_gate] section" });
  return;
}
if (!rows.length) {
  REPORT.attest(hook, { rendered: 0, matched: 0, expected: 1,
    unmatched: [{ name: hook, reason: "no_payload" }] });
  return;
}

const STATE_COLOR = { passive: "#2e5fb8", rotation: "#d9a441", inflow: "#1e8449", overheat: "#c0392b" };
const STATE_LABEL = {
  passive: "被动集中", rotation: "存量搬家", inflow: "增量集中", overheat: "增量过热",
  insufficient_history: "历史不足",
};

const n = rows.length;
const padL = 52, padR = 18, padT = 16, padB = 24;
const cellW = Math.max(18, Math.min(38, Math.floor((700 - padL - padR) / Math.max(n, 1))));
const W = padL + padR + cellW * n;
const lineH = 110;
const H = padT + padB + lineH;

const NS = "http://www.w3.org/2000/svg";
const svg = document.createElementNS(NS, "svg");
svg.setAttribute("viewBox", `0 0 ${W} ${H}`);
svg.setAttribute("width", String(W));
svg.setAttribute("height", String(H));
svg.setAttribute("role", "img");
svg.setAttribute("aria-label", "近 " + n + " 个交易日的 CR1% 成交额集中度与驱动状态");

function label(x, y, text, opts) {
  const t = document.createElementNS(NS, "text");
  t.setAttribute("x", String(x));
  t.setAttribute("y", String(y));
  t.setAttribute("font-size", (opts && opts.size) || "10");
  t.setAttribute("fill", (opts && opts.fill) || "currentColor");
  t.setAttribute("text-anchor", (opts && opts.anchor) || "start");
  if (opts && opts.weight) t.setAttribute("font-weight", opts.weight);
  t.setAttribute("opacity", (opts && opts.opacity) || "0.75");
  t.textContent = text;
  return t;
}

/* CR1% 单线：纵轴按窗口内实际范围缩放，起伏才看得清 */
const topY = padT;
const vals = rows.map(r => r.cr_1pct).filter(v => v != null);
const vLo = vals.length ? Math.min.apply(null, vals) : 0;
const vHi = vals.length ? Math.max.apply(null, vals) : 1;
const span = Math.max(vHi - vLo, 1);
const vMin = Math.max(0, Math.floor(vLo - span * 0.15));
const vMax = Math.ceil(vHi + span * 0.15);
const yOf = v => topY + lineH - ((v - vMin) / Math.max(vMax - vMin, 1)) * lineH;
for (let g = 0; g <= 3; g++) {
  const v = vMin + (vMax - vMin) * g / 3;
  const gy = yOf(v);
  svg.appendChild(label(padL - 6, gy + 3, String(Math.round(v)), { anchor: "end", size: "9", opacity: "0.55" }));
  const line = document.createElementNS(NS, "line");
  line.setAttribute("x1", String(padL)); line.setAttribute("x2", String(padL + n * cellW));
  line.setAttribute("y1", String(gy)); line.setAttribute("y2", String(gy));
  line.setAttribute("stroke", "currentColor");
  line.setAttribute("stroke-opacity", g === 0 ? "0.3" : "0.12");
  svg.appendChild(line);
}
const pts = [];
rows.forEach((r, k) => {
  if (r.cr_1pct == null) return;
  pts.push([padL + k * cellW + cellW / 2, yOf(r.cr_1pct)]);
});
if (pts.length >= 2) {
  const pl = document.createElementNS(NS, "polyline");
  pl.setAttribute("points", pts.map(p => p.join(",")).join(" "));
  pl.setAttribute("fill", "none");
  pl.setAttribute("stroke", "#2a9d8f");
  pl.setAttribute("stroke-width", "1.8");
  pl.setAttribute("stroke-linejoin", "round");
  svg.appendChild(pl);
}
/* 非常态驱动状态：在 CR1% 线上打点。常态日不打——常态没有信息量。 */
rows.forEach((r, k) => {
  if (!r.state || r.state === "normal" || r.state === "insufficient_history" || r.cr_1pct == null) return;
  const dot = document.createElementNS(NS, "circle");
  dot.setAttribute("cx", String(padL + k * cellW + cellW / 2));
  dot.setAttribute("cy", String(yOf(r.cr_1pct)));
  dot.setAttribute("r", "4");
  dot.setAttribute("fill", STATE_COLOR[r.state] || "#8a8a8a");
  dot.setAttribute("stroke", "#fff");
  dot.setAttribute("stroke-width", "1.2");
  const title = document.createElementNS(NS, "title");
  title.textContent = r.date + "　" + (STATE_LABEL[r.state] || r.state) + "（CR1% " + r.cr_1pct + "%）";
  dot.appendChild(title);
  svg.appendChild(dot);
});

/* 每个交易日都能悬停读到 CR1% 与状态，常态日同样可查；不再增加逐日数值表。 */
rows.forEach((r, k) => {
  const hit = document.createElementNS(NS, "rect");
  hit.setAttribute("x", String(padL + k * cellW));
  hit.setAttribute("y", String(topY));
  hit.setAttribute("width", String(cellW));
  hit.setAttribute("height", String(lineH));
  hit.setAttribute("fill", "transparent");
  hit.setAttribute("tabindex", "0");
  const reading = r.date + " · CR1% " + (r.cr_1pct == null ? "缺失" : r.cr_1pct + "%")
    + " · " + (STATE_LABEL[r.state] || (r.state === "normal" ? "常态" : r.state) || "驱动状态缺失");
  hit.setAttribute("aria-label", reading);
  const title = document.createElementNS(NS, "title");
  title.textContent = reading;
  hit.appendChild(title);
  svg.appendChild(hit);
});

/* —— 日期轴：密的时候隔几个标一个，末日必标 */
const step = cellW >= 34 ? 2 : (cellW >= 24 ? 3 : 4);
rows.forEach((r, k) => {
  const isLast = k === n - 1;
  if (!isLast && (k % step !== 0 || n - 1 - k < 2)) return;
  const md = r.date.length >= 10 ? r.date.slice(5) : r.date;
  svg.appendChild(label(padL + k * cellW + cellW / 2, H - 6, md, { anchor: "middle", size: "9", opacity: "0.6" }));
});

const wrap = document.createElement("div");
wrap.className = "state-timeline concentration-timeline";
/* 把原读数移动到对应图上方，不克隆、不截断；口径、样本与缺口仍完整可见。
   只处理本章唯一的集中度读数，其他章节的分析不由渲染层改写。 */
const readings = Array.from(document.querySelectorAll("#report-body li")).filter(li =>
  SEC.contains("pos_gate", li) && /^\s*成交额集中度[：:]/.test(li.textContent));
if (readings.length === 1) {
  const source = readings[0];
  const oldList = source.parentElement;
  const list = document.createElement("ul");
  list.className = "concentration-reading";
  list.appendChild(source);
  wrap.appendChild(list);
  if (!oldList.children.length) oldList.remove();
}
const cap = document.createElement("div");
cap.className = "concentration-caption";
cap.textContent = (readings.length === 1 ? "" : "成交额集中度 · ") + "CR1% · 近 " + n + " 个交易日"
  + (__payload.data_through ? " · 截至 " + __payload.data_through : "");
wrap.appendChild(cap);
const chart = document.createElement("div");
chart.className = "concentration-chart";
chart.setAttribute("tabindex", "0");
chart.setAttribute("role", "region");
chart.setAttribute("aria-label", "集中度轨迹，窄屏可横向滚动查看完整日期");
chart.appendChild(svg);
wrap.appendChild(chart);
const legend = document.createElement("div");
legend.className = "stl-legend";
function legendItem(color, text, kind) {
  const span = document.createElement("span");
  const dot = document.createElement("i");
  dot.className = kind || "";
  dot.style.background = color;
  span.appendChild(dot);
  span.appendChild(document.createTextNode(text));
  legend.appendChild(span);
}
legendItem("#2a9d8f", "CR1%（前1%个股）", "cr-key");
Array.from(new Set(rows.filter(r => r.cr_1pct != null && r.state &&
  r.state !== "normal" && r.state !== "insufficient_history").map(r => r.state))).forEach(k => {
  legendItem(STATE_COLOR[k] || "#8a8a8a", "驱动：" + (STATE_LABEL[k] || k), "driver-key");
});
wrap.appendChild(legend);
/* 挂在状态卡之后：状态卡装着四张卡的读数 UL，集中度图是同一组读数的展开；
   卡没建成时退到 pos_gate 末块，作为兄弟节点插在其后（不塞进段落里）。 */
const anchor = document.querySelector(".trend-state-card") || SEC.tail("pos_gate");
if (anchor.classList && anchor.classList.contains("trend-state-card")) anchor.appendChild(wrap);
else anchor.after(wrap);
REPORT.attest(hook, { rendered: 1, matched: 1, expected: 1, unmatched: [], el: wrap });
"""


# --------------------------------------------------------------------------- #
# Chart drawing: index K-lines + stock-table K-lines.
# Reads its payload slice from __payload; draws with the shared chart kit (CK).
# --------------------------------------------------------------------------- #
KLINE_CHARTS_JS = r"""
const payload = __payload.index || {};
const stockPayload = __payload.stocks || {};
const klineDisplayDays = __payload.display_days || 120;
const indices = payload.indices || {};
const stockByCode = stockPayload.by_ts_code || {};
const stockNameIndex = stockPayload.name_to_ts_code || {};
const monthlyPayload = __payload.stocks_monthly || {};
const monthlyByCode = monthlyPayload.by_ts_code || {};
const monthlyNameIndex = monthlyPayload.name_to_ts_code || {};
const klineDisplayMonths = __payload.display_months || 72;
const reportBody = document.getElementById("report-body");
if (!reportBody) return;

const { svgEl, svgText } = CK;
const formatDate = CK.fmt.date;
const formatPercent = CK.fmt.signedPct;

const SEC = window.__sec;

function tableByHead(sec, key, head) {
  for (const block of sec.blocks(key)) {
    const tables = block.matches && block.matches("table") ? [block]
      : Array.from(block.querySelectorAll ? block.querySelectorAll("table") : []);
    for (const t of tables) {
      const th = t.querySelector("th");
      if (th && th.textContent.trim() === head) return t.closest(".table-wrap") || t;
    }
  }
  return null;
}
const REPORT = window.__render;

const indexConfigs = [
  { key: "shanghai", fallbackTitle: "上证指数" },
  { key: "chinext", fallbackTitle: "创业板指数" },
  { key: "star50", fallbackTitle: "科创50" }
];
const stockSectionConfigs = [
  { sec: "m3_leaders", hook: "klines.m3_leaders", gridLabel: "module3-leaders" },
  { sec: "m5_capacity_up", hook: "klines.m5_capacity_up", gridLabel: "module5-capacity-up" },
  { sec: "m5_early_limit", hook: "klines.m5_early_limit", gridLabel: "module5-early-limit" },
  { sec: "m5_discount_relaunch", hook: "klines.m5_discount_relaunch", gridLabel: "module5-discount-relaunch" }
];

insertIndexKlines();
insertStockTableKlines();
insertMonthlyBreakoutKlines();

function insertIndexKlines() {
  const hook = "klines.index";
  const unmatched = [];
  const prepared = [];
  indexConfigs.forEach(config => {
    const indexData = indices[config.key] || {};
    const rows = normalizeRows(indexData.records).slice(-klineDisplayDays);
    if (!rows.length) {
      unmatched.push({
        name: config.fallbackTitle,
        reason: (indexData.records || []).length ? "no_records_in_window" : "no_kline_data"
      });
      return;
    }
    prepared.push({ ...config, indexData, rows });
  });

  if (!prepared.length) {
    REPORT.attest(hook, { rendered: 0, matched: 0, expected: indexConfigs.length, unmatched: unmatched });
    return;
  }
  /* Anchor after the section's own table; no document-tail fallback — a chart
     that cannot find its section must fail the gate, not relocate itself. */
  /* 2.x 第 2 章里先是情绪表、后是指数表：按首列表头「指数」认准指数表，
     K 线才挂在指数表后面而不是情绪表后面；legacy 节里只有这一张表。 */
  const anchorEl = tableByHead(SEC, "index_trend", "指数")
    || SEC.find("index_trend", ".table-wrap") || SEC.tail("index_trend");
  if (!anchorEl) {
    REPORT.fail("hook:" + hook, "no insertion anchor inside section [index_trend]");
    return;
  }

  const grid = document.createElement("div");
  grid.className = "kline-grid";
  prepared.forEach(item => {
    grid.appendChild(buildKlineCard(item.rows, item.indexData, item.fallbackTitle));
  });
  anchorEl.after(grid);
  REPORT.attest(hook, {
    rendered: prepared.length, matched: prepared.length,
    expected: indexConfigs.length, unmatched: unmatched, el: grid
  });
}

function stockTableWrap(key) {
  const wraps = SEC.blocks(key).flatMap(block => block.matches(".table-wrap")
    ? [block] : Array.from(block.querySelectorAll(".table-wrap")));
  return wraps.find(wrap => readStockTable(wrap).hasStockColumn) || wraps[0];
}

function insertStockTableKlines() {
  stockSectionConfigs.forEach(config => {
    const tableWrap = stockTableWrap(config.sec);
    if (tableWrap && tableWrap.dataset.stockKlinesInserted === "1") return;
    const table = readStockTable(tableWrap);
    if (table.present && !table.hasStockColumn && table.rows) {
      REPORT.fail("hook:" + config.hook, "table in section [" + config.sec + "] has " + table.rows + " rows but no 股票 column");
      return;
    }
    if (!table.names.length) {
      /* No candidates today: the report writes 暂无命中 instead of a table. */
      REPORT.attest(config.hook, {
        rendered: 0, matched: 0, expected: 0, unmatched: [],
        note: table.present ? "table present, no rows" : "no table — section reports no candidates"
      });
      return;
    }

    const names = table.names;
    const unmatched = [];
    const prepared = [];
    names.forEach(name => {
      const stockData = findStockData(name);
      if (!stockData) { unmatched.push({ name: name, reason: "no_kline_data" }); return; }
      const rows = normalizeRows(stockData.records).slice(-klineDisplayDays);
      if (!rows.length) { unmatched.push({ name: name, reason: "no_records_in_window" }); return; }
      prepared.push({ rows, stockData: { ...stockData, name }, fallbackTitle: name });
    });

    if (!prepared.length) {
      REPORT.attest(config.hook, { rendered: 0, matched: 0, expected: names.length, unmatched: unmatched });
      return;
    }

    const grid = document.createElement("div");
    grid.className = `stock-kline-grid stock-kline-grid-${config.gridLabel}`;
    prepared.forEach(item => {
      grid.appendChild(buildKlineCard(item.rows, item.stockData, item.fallbackTitle));
    });
    tableWrap.after(grid);
    tableWrap.dataset.stockKlinesInserted = "1";
    REPORT.attest(config.hook, {
      rendered: prepared.length, matched: prepared.length,
      expected: names.length, unmatched: unmatched, el: grid
    });
  });
}

// 4.2 全市场月线平台突破：画月线 K 线 + 多年底部箱体阴影 + 箱体上沿 pivot 线 + 突破月标记。
function insertMonthlyBreakoutKlines() {
  const hook = "klines.m5_monthly_base";
  const tableWrap = stockTableWrap("m5_monthly_base");
  if (tableWrap && tableWrap.dataset.stockKlinesInserted === "1") return;
  const table = readStockTable(tableWrap);
  if (table.present && !table.hasStockColumn && table.rows) {
    REPORT.fail("hook:" + hook, "table in section [m5_monthly_base] has " + table.rows + " rows but no 股票 column");
    return;
  }
  if (!table.names.length) {
    REPORT.attest(hook, {
      rendered: 0, matched: 0, expected: 0, unmatched: [],
      note: table.present ? "table present, no rows" : "no table — section reports no candidates"
    });
    return;
  }

  const names = table.names;
  const unmatched = [];
  const prepared = [];
  names.forEach(name => {
    const data = findMonthlyData(name);
    if (!data) { unmatched.push({ name: name, reason: "no_kline_data" }); return; }
    const rows = normalizeRows(data.records).slice(-klineDisplayMonths);
    if (!rows.length) { unmatched.push({ name: name, reason: "no_records_in_window" }); return; }
    prepared.push({ rows, data: { ...data, name }, fallbackTitle: name });
  });

  if (!prepared.length) {
    REPORT.attest(hook, { rendered: 0, matched: 0, expected: names.length, unmatched: unmatched });
    return;
  }
  const grid = document.createElement("div");
  grid.className = "stock-kline-grid stock-kline-grid-module5-monthly-base";
  prepared.forEach(item => {
    grid.appendChild(buildMonthlyCard(item.rows, item.data, item.fallbackTitle));
  });
  tableWrap.after(grid);
  tableWrap.dataset.stockKlinesInserted = "1";
  REPORT.attest(hook, {
    rendered: prepared.length, matched: prepared.length,
    expected: names.length, unmatched: unmatched, el: grid
  });
}

function findMonthlyData(name) {
  const normalized = normalizeStockName(name);
  const code = name.match(/\d{6}\.(?:SH|SZ|BJ)/i);
  if (code && monthlyByCode[code[0].toUpperCase()]) return monthlyByCode[code[0].toUpperCase()];
  const tsCode = monthlyNameIndex[name] || monthlyNameIndex[normalized];
  if (!tsCode) return null;
  return monthlyByCode[tsCode] || null;
}

function buildMonthlyCard(rows, data, fallbackTitle) {
  const card = document.createElement("article");
  card.className = "kline-card";
  card.style.position = "relative";
  const title = document.createElement("div");
  title.className = "chart-title";
  title.textContent = `${data.name || fallbackTitle} 月线 · 多年底部箱体突破`;
  const subtitle = document.createElement("div");
  subtitle.className = "chart-subtitle";
  const first = rows[0];
  const last = rows[rows.length - 1];
  const pivot = toNumber(data.base_top_pivot);
  subtitle.textContent = `${formatMonth(first.trade_date)} 至 ${formatMonth(last.trade_date)} · ${rows.length} 个月`
    + (pivot > 0 ? ` · 箱体上沿 ${pivot.toFixed(2)}` : "");
  card.appendChild(title);
  card.appendChild(subtitle);
  card.appendChild(drawMonthlyKline(rows, card, data));
  card.appendChild(CK.legend([
    ["月K", "var(--neg)"],
    ["箱体上沿", "var(--orange)"],
    ["横盘箱体", "rgba(245,158,11,0.18)"],
    ["成交量", "rgba(100,116,139,0.55)"]
  ]));
  return card;
}

function drawMonthlyKline(rows, card, meta) {
  const width = 560;
  const height = 340;
  const pad = { left: 48, right: 14, top: 12, bottom: 24 };
  const usableW = width - pad.left - pad.right;
  const volPanelH = 64;
  const panelGap = 16;
  const priceH = height - pad.top - pad.bottom - volPanelH - panelGap;
  const volTop = pad.top + priceH + panelGap;
  const volBottom = volTop + volPanelH;
  const svg = svgEl("svg", { viewBox: `0 0 ${width} ${height}`, role: "img" });

  const pivot = toNumber(meta && meta.base_top_pivot);
  const allPrices = rows.flatMap(r => [r.high, r.low]).filter(Number.isFinite);
  if (pivot > 0) allPrices.push(pivot);
  let min = Math.min(...allPrices);
  let max = Math.max(...allPrices);
  if (!Number.isFinite(min) || !Number.isFinite(max)) { min = 0; max = 1; }
  if (min === max) { min -= 1; max += 1; }
  const span = max - min;
  min -= span * 0.05;
  max += span * 0.08;

  const x = idx => pad.left + (rows.length <= 1 ? usableW / 2 : idx / (rows.length - 1) * usableW);
  const y = price => pad.top + (max - price) / (max - min) * priceH;
  const candleWidth = Math.max(2, Math.min(7, usableW / Math.max(rows.length, 1) * 0.62));
  const vols = rows.map(r => r.vol).filter(v => Number.isFinite(v) && v > 0);
  const maxVol = vols.length ? Math.max(...vols) : 1;
  const volY = v => volBottom - (v / maxVol) * volPanelH;

  for (let i = 0; i <= 4; i += 1) {
    const gy = pad.top + priceH * i / 4;
    svg.appendChild(svgEl("line", { x1: pad.left, x2: width - pad.right, y1: gy, y2: gy, class: "grid-line" }));
  }
  svg.appendChild(svgEl("line", { x1: pad.left, x2: width - pad.right, y1: pad.top + priceH, y2: pad.top + priceH, class: "axis" }));
  svg.appendChild(svgEl("line", { x1: pad.left, x2: width - pad.right, y1: volBottom, y2: volBottom, class: "axis" }));

  // 横盘箱体阴影：箱体上沿成形月 → 突破月、上沿以下区域。
  const startIdx = findMonthIndex(rows, meta && meta.base_start_month);
  const breakIdx = findMonthIndex(rows, meta && meta.breakout_month);
  if (pivot > 0 && startIdx >= 0) {
    const bx = x(startIdx);
    const bxEnd = breakIdx >= 0 ? x(breakIdx) : x(rows.length - 1);
    const boxTop = y(pivot);
    const boxBottom = pad.top + priceH;
    svg.appendChild(svgEl("rect", {
      x: bx.toFixed(2), y: boxTop.toFixed(2),
      width: Math.max(1, bxEnd - bx).toFixed(2),
      height: Math.max(1, boxBottom - boxTop).toFixed(2),
      fill: "rgba(245,158,11,0.14)", stroke: "none"
    }));
  }

  const tooltip = CK.tooltip(card);
  rows.forEach((row, idx) => {
    const px = x(idx);
    const up = row.close >= row.open;
    const cls = up ? "kline-candle-up" : "kline-candle-down";
    if (Number.isFinite(row.vol) && row.vol > 0) {
      const barTop = volY(row.vol);
      svg.appendChild(svgEl("rect", {
        x: (px - candleWidth / 2).toFixed(2), y: barTop.toFixed(2),
        width: candleWidth.toFixed(2), height: Math.max(1, volBottom - barTop).toFixed(2),
        class: `amount-bar ${up ? "amount-bar-up" : "amount-bar-down"}`, rx: 1
      }));
    }
    const bodyTop = y(Math.max(row.open, row.close));
    const bodyBottom = y(Math.min(row.open, row.close));
    svg.appendChild(svgEl("line", {
      x1: px.toFixed(2), x2: px.toFixed(2),
      y1: y(row.high).toFixed(2), y2: y(row.low).toFixed(2),
      class: `kline-wick ${cls}`
    }));
    svg.appendChild(svgEl("rect", {
      x: (px - candleWidth / 2).toFixed(2), y: bodyTop.toFixed(2),
      width: candleWidth.toFixed(2), height: Math.max(1, bodyBottom - bodyTop).toFixed(2),
      class: cls, rx: 1, opacity: 0.88
    }));
  });
  CK.plotHover(svg, card, tooltip, pad.left, pad.top, usableW, volBottom - pad.top, rows.length, i => {
    const row = rows[i];
    tooltip.innerHTML = [
        `<div style="color:#94a3b8;font-size:11px;margin-bottom:2px;">${CK.esc(formatMonth(row.trade_date))}</div>`,
        `<div>开: ${formatNumber(row.open)} 高: ${formatNumber(row.high)}</div>`,
        `<div>低: ${formatNumber(row.low)} 收: ${formatNumber(row.close)}</div>`
      ].join("");
  });

  if (pivot > 0) {
    const py = y(pivot);
    svg.appendChild(svgEl("line", {
      x1: pad.left, x2: width - pad.right, y1: py.toFixed(2), y2: py.toFixed(2),
      stroke: "var(--orange)", "stroke-width": 1.3, "stroke-dasharray": "5 3", opacity: 0.95
    }));
    svg.appendChild(svgText(width - pad.right - 2, py - 4, `上沿 ${pivot.toFixed(2)}`, "end", "var(--orange)"));
  }

  if (breakIdx >= 0) {
    const bxp = x(breakIdx);
    svg.appendChild(svgEl("line", {
      x1: bxp.toFixed(2), x2: bxp.toFixed(2), y1: pad.top, y2: pad.top + priceH,
      stroke: "var(--neg)", "stroke-width": 1, "stroke-dasharray": "2 3", opacity: 0.6
    }));
    svg.appendChild(svgText(bxp, pad.top + 10, "突破", "middle", "var(--neg)"));
  }

  svg.appendChild(svgText(4, pad.top + 4, formatNumber(max), "start", "var(--text-tertiary)"));
  svg.appendChild(svgText(4, pad.top + priceH, formatNumber(min), "start", "var(--text-tertiary)"));
  svg.appendChild(svgText(4, volTop + 12, "成交量", "start", "var(--text-tertiary)"));
  return svg;
}

function findMonthIndex(rows, monthLabel) {
  if (!monthLabel) return -1;
  const target = String(monthLabel).replace(/[^0-9]/g, "").slice(0, 6);
  if (target.length < 6) return -1;
  for (let i = 0; i < rows.length; i += 1) {
    const ym = String(rows[i].trade_date || "").replace(/[^0-9]/g, "").slice(0, 6);
    if (ym === target) return i;
  }
  for (let i = 0; i < rows.length; i += 1) {
    const ym = String(rows[i].trade_date || "").replace(/[^0-9]/g, "").slice(0, 6);
    if (ym >= target) return i;
  }
  return -1;
}

function formatMonth(value) {
  const digits = String(value || "").replace(/[^0-9]/g, "");
  if (digits.length >= 6) return `${digits.slice(0, 4)}-${digits.slice(4, 6)}`;
  return formatDate(value);
}

/* Returns the names plus enough context to tell "this group had no candidates"
   (a table full of nothing, or the 暂无命中 paragraph the report writes
   instead of a table) apart from "this table is malformed" — the first is
   normal on a quiet day, the second is a defect the gate must surface. */
function readStockTable(tableWrap) {
  if (!tableWrap) return { names: [], rows: 0, hasStockColumn: false, present: false };
  const headers = Array.from(tableWrap.querySelectorAll("thead th")).map(c => normalizeStockName(c.textContent));
  /* 列名候选：legacy 主线表用「股票」，2.x 主线内关注个股表用「个股」。
     按纯股名列排序，任一命中即按该列取股名。 */
  const COLUMN_CANDIDATES = ["股票", "个股"];
  let stockIndex = -1;
  for (const col of COLUMN_CANDIDATES) {
    const idx = headers.indexOf(col);
    if (idx >= 0) { stockIndex = idx; break; }
  }
  const rows = tableWrap.querySelectorAll("tbody tr").length;
  if (stockIndex < 0) return { names: [], rows: rows, hasStockColumn: false, present: true };
  const names = Array.from(tableWrap.querySelectorAll("tbody tr"))
    .map(row => {
      const name = row.children[stockIndex]?.textContent.trim() || "";
      const code = row.children[headers.indexOf("代码")]?.textContent.match(/\d{6}\.(?:SH|SZ|BJ)/i);
      return code && !name.includes(code[0]) ? name + "（" + code[0] + "）" : name;
    })
    .filter(Boolean);
  return { names: names, rows: rows, hasStockColumn: true, present: true };
}

function findStockData(name) {
  const normalized = normalizeStockName(name);
  const code = name.match(/\d{6}\.(?:SH|SZ|BJ)/i);
  if (code && stockByCode[code[0].toUpperCase()]) return stockByCode[code[0].toUpperCase()];
  const tsCode = stockNameIndex[name] || stockNameIndex[normalized];
  if (!tsCode) return null;
  return stockByCode[tsCode] || null;
}

function normalizeStockName(value) {
  return String(value || "")
    .replace(/\s+/g, "")
    .replace(/[（(][^）)]*[）)]/g, "")
    .trim();
}

function normalizeRows(records) {
  return (Array.isArray(records) ? records : [])
    .map(row => ({
      trade_date: String(row.trade_date || ""),
      open: toNumber(row.open),
      high: toNumber(row.high),
      low: toNumber(row.low),
      close: toNumber(row.close),
      pct_chg: toNumber(row.pct_chg),
      amount: toNumber(row.amount),
      vol: toNumber(row.vol)
    }))
    .filter(row => row.trade_date && [row.open, row.high, row.low, row.close].every(Number.isFinite))
    .sort((a, b) => a.trade_date.localeCompare(b.trade_date));
}

function buildKlineCard(rows, indexData, fallbackTitle) {
  const card = document.createElement("article");
  card.className = "kline-card";
  card.style.position = "relative";

  const title = document.createElement("div");
  title.className = "chart-title";
  title.textContent = `${indexData.name || fallbackTitle} ${klineDisplayDays}日K线`;
  const subtitle = document.createElement("div");
  subtitle.className = "chart-subtitle";
  const first = rows[0];
  const last = rows[rows.length - 1];
  const requested = Number(indexData.kline_days_requested) || klineDisplayDays;
  subtitle.textContent = `${formatDate(first.trade_date)} 至 ${formatDate(last.trade_date)} · ${rows.length}/${requested} 个交易日`;
  card.appendChild(title);
  card.appendChild(subtitle);
  card.appendChild(drawKline(rows, card));

  card.appendChild(CK.legend([
    ["K线", "var(--neg)"],
    ["MA20", "var(--blue)"],
    ["MA60", "var(--orange)"],
    ["成交金额", "rgba(100,116,139,0.55)"]
  ]));
  return card;
}

function drawKline(rows, card) {
  const ma20 = rollingAverage(rows, 20);
  const ma60 = rollingAverage(rows, 60);
  const enriched = rows.map((row, idx) => ({
    ...row, idx,
    ma20: ma20[idx],
    ma60: ma60[idx]
  }));
  const width = 560;
  const height = 340;
  const pad = { left: 48, right: 14, top: 12, bottom: 24 };
  const usableW = width - pad.left - pad.right;
  const amountPanelH = 64;
  const panelGap = 16;
  const priceH = height - pad.top - pad.bottom - amountPanelH - panelGap;
  const amountTop = pad.top + priceH + panelGap;
  const amountBottom = amountTop + amountPanelH;
  const svg = svgEl("svg", { viewBox: `0 0 ${width} ${height}`, role: "img" });

  const allPrices = enriched.flatMap(row => [row.high, row.low, row.ma20, row.ma60]).filter(Number.isFinite);
  let min = Math.min(...allPrices);
  let max = Math.max(...allPrices);
  if (min === max) { min -= 1; max += 1; }
  const span = max - min;
  min -= span * 0.05;
  max += span * 0.05;

  const x = idx => pad.left + (enriched.length <= 1 ? usableW / 2 : idx / (enriched.length - 1) * usableW);
  const y = price => pad.top + (max - price) / (max - min) * priceH;
  const candleWidth = Math.max(2, Math.min(8, usableW / Math.max(enriched.length, 1) * 0.62));
  const amounts = enriched.map(row => row.amount).filter(value => Number.isFinite(value) && value > 0);
  const maxAmount = amounts.length ? Math.max(...amounts) : 1;
  const amountY = value => amountBottom - (value / maxAmount) * amountPanelH;

  for (let i = 0; i <= 4; i += 1) {
    const gy = pad.top + priceH * i / 4;
    svg.appendChild(svgEl("line", { x1: pad.left, x2: width - pad.right, y1: gy, y2: gy, class: "grid-line" }));
  }
  svg.appendChild(svgEl("line", { x1: pad.left, x2: width - pad.right, y1: pad.top + priceH, y2: pad.top + priceH, class: "axis" }));
  svg.appendChild(svgEl("line", { x1: pad.left, x2: width - pad.right, y1: amountBottom, y2: amountBottom, class: "axis" }));
  svg.appendChild(svgEl("line", { x1: pad.left, x2: width - pad.right, y1: amountTop, y2: amountTop, class: "grid-line", opacity: 0.55 }));

  const tooltip = CK.tooltip(card);

  enriched.forEach(row => {
    const px = x(row.idx);
    const up = row.close >= row.open;
    const cls = up ? "kline-candle-up" : "kline-candle-down";
    if (Number.isFinite(row.amount) && row.amount > 0) {
      const barTop = amountY(row.amount);
      const amountCls = up ? "amount-bar-up" : "amount-bar-down";
      svg.appendChild(svgEl("rect", {
        x: (px - candleWidth / 2).toFixed(2),
        y: barTop.toFixed(2),
        width: candleWidth.toFixed(2),
        height: Math.max(1, amountBottom - barTop).toFixed(2),
        class: `amount-bar ${amountCls}`,
        rx: 1
      }));
    }
    const bodyTop = y(Math.max(row.open, row.close));
    const bodyBottom = y(Math.min(row.open, row.close));
    const bodyHeight = Math.max(1, bodyBottom - bodyTop);
    svg.appendChild(svgEl("line", {
      x1: px.toFixed(2), x2: px.toFixed(2),
      y1: y(row.high).toFixed(2), y2: y(row.low).toFixed(2),
      class: `kline-wick ${cls}`
    }));
    svg.appendChild(svgEl("rect", {
      x: (px - candleWidth / 2).toFixed(2),
      y: bodyTop.toFixed(2),
      width: candleWidth.toFixed(2),
      height: bodyHeight.toFixed(2),
      class: cls, rx: 1, opacity: 0.88
    }));
  });
  CK.plotHover(svg, card, tooltip, pad.left, pad.top, usableW, amountBottom - pad.top, enriched.length, i => {
    const row = enriched[i];
    tooltip.innerHTML = [
        `<div style="color:#94a3b8;font-size:11px;margin-bottom:2px;">${CK.esc(formatDate(row.trade_date))}</div>`,
        `<div>开: ${formatNumber(row.open)} 高: ${formatNumber(row.high)}</div>`,
        `<div>低: ${formatNumber(row.low)} 收: ${formatNumber(row.close)}</div>`,
        `<div>涨跌幅: ${formatPercent(row.pct_chg)} · 成交额: ${formatAmount(row.amount)}</div>`
      ].join("");
  });

  drawMaLine(enriched, "ma20", "var(--blue)");
  drawMaLine(enriched, "ma60", "var(--orange)");

  svg.appendChild(svgText(4, pad.top + 4, formatNumber(max), "start", "var(--text-tertiary)"));
  svg.appendChild(svgText(4, pad.top + priceH, formatNumber(min), "start", "var(--text-tertiary)"));
  svg.appendChild(svgText(4, amountTop + 12, "成交金额", "start", "var(--text-tertiary)"));
  svg.appendChild(svgText(4, amountTop + 28, formatAmount(maxAmount), "start", "var(--text-tertiary)"));
  return svg;

  function drawMaLine(items, key, color) {
    const points = items.filter(row => Number.isFinite(row[key]));
    if (!points.length) return;
    const d = points.map((row, idx) => `${idx === 0 ? "M" : "L"} ${x(row.idx).toFixed(2)} ${y(row[key]).toFixed(2)}`).join(" ");
    svg.appendChild(svgEl("path", { d, class: "ma-line", style: `stroke: ${color}` }));
  }
}

function rollingAverage(rows, size) {
  let sum = 0;
  let valid = 0;
  return rows.map((row, i) => {
    if (Number.isFinite(row.close)) {
      sum += row.close;
      valid++;
    }
    if (i >= size && Number.isFinite(rows[i - size].close)) {
      sum -= rows[i - size].close;
      valid--;
    }
    return valid === size ? sum / size : null;
  });
}
function toNumber(value) { return CK.num(value); }
function formatNumber(value) {
  if (!Number.isFinite(value)) return "—";
  const abs = Math.abs(value);
  const digits = abs >= 1000 ? 1 : abs >= 100 ? 2 : 3;
  return value.toFixed(digits);
}
function formatAmount(value) {
  if (!Number.isFinite(value)) return "—";
  return `${(value / 100000).toFixed(2)}亿`;
}
"""


# --------------------------------------------------------------------------- #
# 创业板指 PE-TTM 估值温度卡：情绪趋势区 market-trends 五图网格的第 6 张图，
# 追加在网格尾部（2.x 网格在 temp_macro，legacy 在 sentiment_trend）。
# 数据来自 evidence market_trend.indices.chinext.pe_ttm（Tushare index_dailybasic）。
# 机读口径只呈现事实：曲线、最新值、全历史分位；估值判断留给正文。
# --------------------------------------------------------------------------- #
CHINEXT_PE_CHART_JS = r"""
const P = __payload || {};
const HOOK = "chinext-pe-ttm";
const rows = (P.records || []).filter(r => r && r.trade_date && CK.num(r.pe_ttm) !== null)
  .sort((a, b) => String(a.trade_date).localeCompare(String(b.trade_date)));
if (!rows.length) {
  window.__render.attest(HOOK, { rendered: 0, matched: 0, expected: 1,
    unmatched: [{ name: "chinext-pe-ttm", reason: "no_payload" }] });
  return;
}

const SEC = window.__sec;
const { svgEl, svgText } = CK;
const formatDate = CK.fmt.date;

const pctText = CK.num(P.percentile_full_history) !== null
  ? ` · 2010年以来分位 ${Number(P.percentile_full_history).toFixed(1)}%`
  : "";
const card = CK.card(
  "chart-card",
  "创业板指 PE-TTM",
  `截至 ${formatDate(P.as_of)} · 最新 ${CK.num(P.latest)?.toFixed(2) ?? "—"} 倍${pctText}`
);
card.classList.add("chinext-pe-card");

const width = 480, height = 200, pad = { left: 42, right: 16, top: 14, bottom: 28 };
const svg = svgEl("svg", { viewBox: `0 0 ${width} ${height}`, role: "img",
  "aria-label": "创业板指 PE-TTM 走势" });
const values = rows.map(r => Number(r.pe_ttm));
let vMin = Math.min(...values), vMax = Math.max(...values);
if (vMin === vMax) { vMin -= 1; vMax += 1; }
const x = i => pad.left + (i / Math.max(1, rows.length - 1)) * (width - pad.left - pad.right);
const y = v => pad.top + (1 - (v - vMin) / (vMax - vMin)) * (height - pad.top - pad.bottom);

/* 网格与轴刻度（三条横线：max / 中位 / min） */
[0, 1, 2].forEach(g => {
  const gy = pad.top + (g / 2) * (height - pad.top - pad.bottom);
  svg.appendChild(svgEl("line", { x1: pad.left, x2: width - pad.right, y1: gy, y2: gy,
    class: "axis", "stroke-width": g === 2 ? 1.2 : 0.6, opacity: g === 2 ? 0.9 : 0.45 }));
  const gv = vMax - (g / 2) * (vMax - vMin);
  svg.appendChild(svgText(pad.left - 6, gy + 3, gv.toFixed(1), "end", "var(--text-tertiary)"));
});
/* 首尾日期 */
svg.appendChild(svgText(pad.left, height - 8, formatDate(rows[0].trade_date), "start", "var(--text-tertiary)"));
svg.appendChild(svgText(width - pad.right, height - 8, formatDate(rows[rows.length - 1].trade_date), "end", "var(--text-tertiary)"));

const d = rows.map((r, i) => `${i === 0 ? "M" : "L"} ${x(i).toFixed(2)} ${y(Number(r.pe_ttm)).toFixed(2)}`).join(" ");
svg.appendChild(svgEl("path", { d, fill: "none", stroke: "var(--blue)", "stroke-width": 2 }));

/* 最新值端点强调 */
svg.appendChild(svgEl("circle", { cx: x(rows.length - 1), cy: y(Number(rows[rows.length - 1].pe_ttm)),
  r: 3.2, fill: "var(--blue)" }));

const tooltip = CK.tooltip(card);
const hit = svgEl("rect", { x: pad.left, y: pad.top, width: width - pad.left - pad.right,
  height: height - pad.top - pad.bottom, fill: "transparent", stroke: "none", style: "cursor:pointer" });
hit.addEventListener("mousemove", e => {
  const rect = svg.getBoundingClientRect();
  if (!rect.width) return;
  const px = (e.clientX - rect.left) * (width / rect.width);
  const idx = Math.max(0, Math.min(rows.length - 1,
    Math.round((px - pad.left) / (width - pad.left - pad.right) * (rows.length - 1))));
  tooltip.innerHTML = `<div style="color:#94a3b8;font-size:11px;margin-bottom:2px;">${CK.esc(formatDate(rows[idx].trade_date))}</div>` +
    `<div>PE-TTM: ${Number(rows[idx].pe_ttm).toFixed(2)} 倍</div>`;
  tooltip.style.opacity = "1";
  CK.moveTip(tooltip, card, e);
});
hit.addEventListener("mouseleave", () => { tooltip.style.opacity = "0"; });
svg.appendChild(hit);

card.appendChild(svg);
card.appendChild(CK.legend([["PE-TTM", "var(--blue)"]]));

/* 锚点：情绪趋势区 market-trends 的五图网格（2.x 在 temp_macro，legacy 在
   sentiment_trend），追加为第 6 张图。网格靠首卡标题「成交额趋势」辨认；
   找不到就失败，不另行搬家——没有五图网格说明情绪区没渲染，PE 卡挪去
   别处只会掩盖问题。 */
let grid = null;
for (const secKey of ["temp_macro", "sentiment_trend"]) {
  for (const block of SEC.blocks(secKey)) {
    const g = block.matches && block.matches(".chart-grid") ? block
      : (block.querySelector ? block.querySelector(".chart-grid") : null);
    if (!g) continue;
    const firstTitle = g.querySelector(".chart-title");
    if (firstTitle && firstTitle.textContent.trim() === "成交额趋势") { grid = g; break; }
  }
  if (grid) break;
}
if (!grid) {
  window.__render.fail("hook:" + HOOK, "market-trends chart grid not found in [temp_macro]/[sentiment_trend] — refusing to relocate the PE card");
  return;
}
grid.appendChild(card);
window.__render.attest(HOOK, { rendered: 1, matched: 1, expected: 1, unmatched: [], el: card });
"""


# --------------------------------------------------------------------------- #
# Market-style normalized comparison charts driven by evidence market_style.series.
# --------------------------------------------------------------------------- #
STYLE_COMPARE_JS = r"""
const payload = __payload || {};
const reportBody = document.getElementById("report-body");
if (!reportBody) return;

const styleItems = Array.isArray(payload.indices) ? payload.indices : [];


const { svgEl, svgText } = CK;
const formatDate = CK.fmt.date;
const displayDays = Number(payload.display_days) || 60;
const byKey = {};
styleItems.forEach(item => { byKey[item.key] = item; });

const chartDefs = [
  {
    title: `规模轴 · 归一化走势（${displayDays} 日，起点=100）`,
    keys: ["mega_cap", "csi300", "csi500", "csi1000", "guozheng2000"],
    footnoteKey: "guozheng2000",
    styles: {
      csi300: { color: "var(--blue)", width: 2.8, dash: "" },
      guozheng2000: { color: "var(--neg)", width: 2.1, dash: "" },
      csi500: { color: "var(--pos)", width: 2.0, dash: "9 5" },
      csi1000: { color: "var(--orange)", width: 2.0, dash: "4 4" },
      mega_cap: { color: "var(--ink-3)", width: 2.0, dash: "1 4" }
    }
  },
  {
    title: `成长 / 价值 / 红利 · 归一化走势（${displayDays} 日，起点=100）`,
    keys: ["csi300_growth", "csi300_value", "csi_dividend"],
    styles: {
      csi300_growth: { color: "var(--violet)", width: 2.8, dash: "" },
      csi300_value: { color: "var(--ink-3)", width: 2.0, dash: "9 5" },
      csi_dividend: { color: "var(--orange)", width: 2.0, dash: "1 4" }
    }
  }
];

const STYLE_HOOK = "style-compare";
const styleUnmatched = [];
const charts = [];
chartDefs.forEach(def => {
  const chart = prepareChart(def);
  if (chart) charts.push(chart);
  else styleUnmatched.push({ name: def.title, reason: "no_payload" });
});

if (!charts.length) {
  window.__render.attest(STYLE_HOOK, {
    rendered: 0, matched: 0, expected: chartDefs.length, unmatched: styleUnmatched
  });
  return;
}

/* The style panel sits after the 市场风格 table. The old pseudo-heading
   fallback (<p><strong>1.3 市场风格</strong></p>) is gone: the section contract
   now requires a real heading, and a report that lost one fails at build time
   with a message naming the section instead of quietly relocating a chart. */
const anchorEl = window.__sec.find("market_style", ".table-wrap") || window.__sec.tail("market_style");
if (!anchorEl) {
  window.__render.fail("hook:" + STYLE_HOOK, "no insertion anchor inside section [market_style]");
  return;
}

const grid = document.createElement("div");
grid.className = "style-compare-grid";
charts.forEach(chart => grid.appendChild(buildChartCard(chart)));
anchorEl.after(grid);
window.__render.attest(STYLE_HOOK, {
  rendered: grid.childElementCount,
  matched: charts.length,
  expected: chartDefs.length,
  unmatched: styleUnmatched,
  el: grid
});

function prepareChart(def) {
  const sliced = def.keys.map(key => {
    const item = byKey[key];
    if (!item) return null;
    const rows = normalizeRecords(item.records).slice(-displayDays);
    return rows.length ? { item, key, rows } : null;
  }).filter(Boolean);
  if (sliced.length < 2) return null;
  /* rebase every line of a chart from the latest common start date so the
     lines stay comparable when one series is shorter than the window */
  const commonStart = sliced.reduce(
    (acc, entry) => (entry.rows[0].trade_date > acc ? entry.rows[0].trade_date : acc),
    sliced[0].rows[0].trade_date
  );
  const series = sliced.map(({ item, key, rows }) => {
    const trimmed = rows.filter(row => row.trade_date >= commonStart);
    if (trimmed.length < 2 || !Number.isFinite(trimmed[0].close) || trimmed[0].close === 0) return null;
    const base = trimmed[0].close;
    const points = trimmed.map(row => ({
      date: row.trade_date,
      value: round2(row.close / base * 100)
    })).filter(point => Number.isFinite(point.value));
    if (points.length < 2) return null;
    return {
      key,
      name: item.name || key,
      styleRole: item.style_role || "",
      proxyNote: item.proxy_note || "",
      style: def.styles[key] || { color: "var(--blue)", width: 2, dash: "" },
      points
    };
  }).filter(Boolean);
  if (series.length < 2) return null;
  const dates = Array.from(new Set(series.flatMap(item => item.points.map(point => point.date)))).sort();
  return { def, series, dates };
}

function normalizeRecords(records) {
  return (Array.isArray(records) ? records : [])
    .map(row => ({
      trade_date: String(row.trade_date || ""),
      close: CK.num(row.close)
    }))
    .filter(row => row.trade_date && Number.isFinite(row.close))
    .sort((a, b) => a.trade_date.localeCompare(b.trade_date));
}

function buildChartCard(chart) {
  const start = chart.dates[0];
  const end = chart.dates[chart.dates.length - 1];
  const card = CK.card(
    "chart-card style-compare-card",
    chart.def.title,
    `${formatDate(start)} 至 ${formatDate(end)} · 数据截至 ${formatDate(payload.trade_date || end)} · Baostock`
  );
  card.appendChild(drawNormalizedLines(chart, card));
  card.appendChild(buildLineLegend(chart.series));
  const footnote = chart.def.footnoteKey ? (byKey[chart.def.footnoteKey] || {}).proxy_note : "";
  if (footnote) {
    const note = document.createElement("div");
    note.className = "style-compare-note";
    note.textContent = footnote;
    card.appendChild(note);
  }
  return card;
}

function drawNormalizedLines(chart, card) {
  const width = 560;
  const height = 280;
  const pad = { left: 44, right: 18, top: 14, bottom: 30 };
  const usableW = width - pad.left - pad.right;
  const usableH = height - pad.top - pad.bottom;
  const svg = svgEl("svg", { viewBox: `0 0 ${width} ${height}`, role: "img" });
  const allValues = chart.series.flatMap(item => item.points.map(point => point.value));
  let min = Math.min(...allValues, 100);
  let max = Math.max(...allValues, 100);
  if (min === max) { min -= 1; max += 1; }
  const span = max - min;
  min -= span * 0.04;
  max += span * 0.04;

  const dateIndex = new Map(chart.dates.map((date, idx) => [date, idx]));
  const x = date => pad.left + (chart.dates.length <= 1 ? usableW / 2 : dateIndex.get(date) / (chart.dates.length - 1) * usableW);
  const y = value => pad.top + (max - value) / (max - min) * usableH;

  for (let i = 0; i <= 4; i += 1) {
    const value = min + (max - min) * (4 - i) / 4;
    const gy = y(value);
    svg.appendChild(svgEl("line", { x1: pad.left, x2: width - pad.right, y1: gy, y2: gy, class: "grid-line" }));
    svg.appendChild(svgText(4, gy + 3, value.toFixed(1), "start", "var(--text-tertiary)"));
  }
  if (min <= 100 && max >= 100) {
    svg.appendChild(svgEl("line", {
      x1: pad.left, x2: width - pad.right, y1: y(100), y2: y(100),
      class: "axis", "stroke-width": 1.8, opacity: 0.85
    }));
  }
  svg.appendChild(svgEl("line", { x1: pad.left, x2: width - pad.right, y1: height - pad.bottom, y2: height - pad.bottom, class: "axis" }));

  const tickDates = pickTicks(chart.dates, 6);
  tickDates.forEach(date => {
    const px = x(date);
    svg.appendChild(svgEl("line", { x1: px, x2: px, y1: height - pad.bottom, y2: height - pad.bottom + 4, class: "axis" }));
    svg.appendChild(svgText(px, height - 10, formatDate(date).slice(5), "middle", "var(--text-tertiary)", 10));
  });

  chart.series.forEach(item => {
    const d = item.points.map((point, idx) => `${idx === 0 ? "M" : "L"} ${x(point.date).toFixed(2)} ${y(point.value).toFixed(2)}`).join(" ");
    svg.appendChild(svgEl("path", {
      d,
      fill: "none",
      stroke: item.style.color,
      "stroke-width": item.style.width,
      "stroke-linecap": "round",
      "stroke-linejoin": "round",
      "stroke-dasharray": item.style.dash || ""
    }));
  });

  const tooltip = CK.tooltip(card);
  const points = chart.series.map(item => new Map(item.points.map(p => [p.date, p.value])));
  CK.plotHover(svg, card, tooltip, pad.left, pad.top, usableW, usableH, chart.dates.length, i => {
    const date = chart.dates[i];
    tooltip.replaceChildren(document.createTextNode(formatDate(date)));
    chart.series.forEach((item, j) => {
      const value = points[j].get(date);
      if (value === undefined) return;
      const line = document.createElement("div");
      line.textContent = item.name + ": " + value.toFixed(1);
      tooltip.append(line);
    });
  });
  return svg;
}

function buildLineLegend(series) {
  const legend = document.createElement("div");
  legend.className = "style-compare-legend";
  series.forEach(item => {
    const entry = document.createElement("span");
    const icon = svgEl("svg", { viewBox: "0 0 24 8", "aria-hidden": "true" });
    icon.appendChild(svgEl("line", {
      x1: 1, x2: 23, y1: 4, y2: 4,
      stroke: item.style.color,
      "stroke-width": item.style.width,
      "stroke-linecap": "round",
      "stroke-dasharray": item.style.dash || ""
    }));
    entry.appendChild(icon);
    entry.appendChild(document.createTextNode(item.name));
    legend.appendChild(entry);
  });
  return legend;
}

function pickTicks(dates, count) {
  if (dates.length <= count) return dates;
  const out = [];
  const last = dates.length - 1;
  for (let i = 0; i < count; i += 1) {
    out.push(dates[Math.round(i * last / (count - 1))]);
  }
  return Array.from(new Set(out));
}

function round2(value) { return Math.round(value * 100) / 100; }
"""


# --------------------------------------------------------------------------- #
# 市场风格因子面板（style_factors.py 的读数 + 旁路日频曲线）。
# dms/2.4.0 起只画四个风格因子的小图（2×2，单层比值曲线，本窗口起点=100），
# 窗口 60 日 / 1 年 / 3 年切换，外加折叠的口径与数据质量附录。读数卡与窗口热力表
# 与 Markdown「风格因子」表重复，已删除；趋势与波动只在判断段里一句带过，不单独画图。
# 不画历史区间阴影；发布前回溯段只在文字里说明。
# --------------------------------------------------------------------------- #
STYLE_FACTORS_JS = r"""
const P = __payload || {};
const HOOK = "style-factors";
const targetSec = P.target_sec;
const COLORS = { size: "#27797b", growth: "#725c98", small_tail: "#b9763d", dividend: "#567450", market_trend: "#39547d", volatility: "#9c6666" };
const STYLE_KEYS = ["size", "growth", "small_tail", "dividend"];
const keys = STYLE_KEYS.filter(k => (P.factors || {})[k] && (P.metrics || {})[k]);
if (!keys.length) {
  window.__render.attest(HOOK, { rendered: 0, matched: 0, expected: 1, unmatched: [{ name: "style-factors", reason: "no_payload" }] });
  return;
}

/* 锚点：本节里第一列表头就是「风格因子」的那张表。找不到就是报告和声明不一致，直接失败。 */
let anchor = null;
for (const block of window.__sec.blocks(targetSec)) {
  const tables = block.matches && block.matches("table") ? [block] : Array.from(block.querySelectorAll ? block.querySelectorAll("table") : []);
  for (const t of tables) {
    const th = t.querySelector("th");
    if (th && th.textContent.trim() === "风格因子") { anchor = t.closest(".table-wrap") || t; break; }
  }
  if (anchor) break;
}
if (!anchor) {
  window.__render.fail("hook:" + HOOK, "no 风格因子 table inside section [" + targetSec + "]");
  return;
}

const { svgEl, svgText } = CK;
const M = P.metrics;
const F = P.factors;
const dates = P.dates || [];
const pct = v => (Number.isFinite(v) ? `${v > 0 ? "+" : ""}${v.toFixed(2)}%` : "—");
const fix = (v, d) => (Number.isFinite(v) ? v.toFixed(d == null ? 2 : d) : "—");
const el = (tag, cls, text) => { const e = document.createElement(tag); if (cls) e.className = cls; if (text != null) e.textContent = text; return e; };

const panel = el("section", "sf-panel");
panel.appendChild(el("div", "sf-head",
  `风格因子 · 行情截至 ${P.as_of} · 相对变化为比值涨跌，不是两组收益率相减 · ${P.source || ""}`));

/* 1. 三窗口切换 + 四张小图 */
const views = P.views || {};
const VIEW_ORDER = [["60d", "60 日"], ["1y", "1 年"], ["3y", "3 年"]];
const viewDefs = VIEW_ORDER.filter(([key]) => views[key] && keys.some(k => views[key][k])).map(([key, name]) => ({ key, name }));
if (!viewDefs.length) { window.__render.fail("hook:" + HOOK, "no style factor views"); return; }
const toolbar = el("div", "sf-toolbar");
toolbar.appendChild(el("span", "", "风格比值走势（本窗口起点 = 100，向上 = 小盘 / 成长 / 更小市值 / 红利）"));
const buttons = [];
viewDefs.forEach(v => {
  const b = el("button", "sf-range", v.name);
  b.type = "button";
  b.dataset.range = v.key;
  b.addEventListener("click", () => setView(v.key));
  toolbar.appendChild(b);
  buttons.push(b);
});
panel.appendChild(toolbar);

const grid = el("div", "sf-grid");
const chartCards = {};
keys.forEach(k => {
  const m = M[k];
  /* 小图标题只写因子名与正向含义：60 日读数、分位已在 Markdown 表里，不再复述 */
  const card = CK.card("chart-card sf-chart-card", m.name, `向上 = ${m.positive || ""}`);
  card.id = "sf-" + k;
  const note = el("div", "sf-window-note");
  const host = el("div", "sf-svg-host");
  card.append(host, note);
  grid.appendChild(card);
  chartCards[k] = { card, host, note, tip: CK.tooltip(card) };
});
panel.appendChild(grid);

/* 2. 口径、核验与数据质量（折叠） */
panel.appendChild(buildDetails());

anchor.after(panel);
setView(viewDefs.some(v => v.key === "1y") ? "1y" : (viewDefs[0] || {}).key);
if (grid.querySelector("svg")) {
  window.__render.attest(HOOK, { rendered: 1, matched: 1, expected: 1, unmatched: [], el: panel });
} else {
  window.__render.fail("hook:" + HOOK, "no drawable style factor series");
}

function windowIndices(stat) {
  const idx = [];
  for (let i = 0; i < dates.length; i += 1) {
    if (dates[i] >= stat.from && dates[i] <= stat.to) idx.push(i);
  }
  return idx;
}

function setView(view) {
  if (!view) return;
  buttons.forEach(b => b.classList.toggle("active", b.dataset.range === view));
  keys.forEach(k => {
    const stat = (views[view] || {})[k];
    const cc = chartCards[k];
    cc.host.innerHTML = "";
    if (!stat) { cc.note.textContent = "该窗口无数据"; return; }
    const idx = windowIndices(stat).filter(i => Number.isFinite(F[k].level[i]));
    if (idx.length < 2) { cc.note.textContent = "该窗口有效观测不足"; return; }
    const base = stat.raw_start;
    if (!Number.isFinite(base) || base === 0) {
      cc.note.textContent = "该窗口无有效基准";
      return;
    }
    const upper = idx.map(i => F[k].level[i] / base * 100);
    const panels = [{ values: upper, ref: 100, color: COLORS[k], unit: "本窗口起点=100", height: 150 }];
    cc.host.appendChild(drawPanels(k, idx, panels, cc));
    const change = Number.isFinite(stat.change) ? `${stat.change >= 0 ? "+" : ""}${stat.change.toFixed(2)}` : "—";
    cc.note.textContent = `${stat.from} → ${stat.to} ｜ 区间相对变化 ${change}%`;
  });
}

function drawPanels(k, idx, panels, cc) {
  const W = 560;
  const padL = 46, padR = 14, gap = 22, top = 10, bottom = 26;
  const H = top + panels.reduce((a, p) => a + p.height, 0) + gap * (panels.length - 1) + bottom;
  const usableW = W - padL - padR;
  const n = idx.length;
  const x = j => padL + (n <= 1 ? usableW / 2 : j / (n - 1) * usableW);
  const svg = svgEl("svg", { viewBox: `0 0 ${W} ${H}`, role: "img" });
  let y0 = top;
  const scales = [];
  panels.forEach((p, pi) => {
    const vals = p.values.concat(p.extra || []).filter(Number.isFinite);
    if (!vals.length) return;
    let lo = Math.min(...vals), hi = Math.max(...vals);
    if (p.ref != null) { lo = Math.min(lo, p.ref); hi = Math.max(hi, p.ref); }
    const padV = Math.max((hi - lo) * 0.09, 0.1);
    lo -= padV; hi += padV;
    const y = v => y0 + (hi - v) / (hi - lo) * p.height;
    scales.push({ y, p });
    for (let g = 0; g <= 3; g += 1) {
      const v = lo + (hi - lo) * g / 3;
      svg.appendChild(svgEl("line", { x1: padL, x2: W - padR, y1: y(v), y2: y(v), class: "grid-line" }));
      svg.appendChild(svgText(padL - 4, y(v) + 3, v.toFixed(Math.abs(hi - lo) < 5 ? 1 : 0), "end", "var(--text-tertiary)", 9));
    }
    if (p.ref != null) {
      svg.appendChild(svgEl("line", { x1: padL, x2: W - padR, y1: y(p.ref), y2: y(p.ref), stroke: "#999", "stroke-width": 0.8, "stroke-dasharray": "4 3" }));
    }
    svg.appendChild(svgText(padL, y0 - 1, p.unit, "start", "var(--text-tertiary)", 9));
    const line = (values, attrs) => {
      let d = "", pen = false;
      values.forEach((v, j) => {
        if (!Number.isFinite(v)) { pen = false; return; }
        d += `${pen ? "L" : "M"} ${x(j).toFixed(1)} ${y(v).toFixed(1)} `;
        pen = true;
      });
      if (d) svg.appendChild(svgEl("path", Object.assign({ d, fill: "none", "stroke-linejoin": "round" }, attrs)));
    };
    if (p.extra) line(p.extra, { stroke: "#929185", "stroke-width": 1, "stroke-dasharray": "3 3" });
    line(p.values, { stroke: p.color, "stroke-width": n > 1500 ? 1 : 1.6 });
    if (pi === 0) {
      const lastJ = n - 1;
      if (Number.isFinite(p.values[lastJ])) svg.appendChild(svgEl("circle", { cx: x(lastJ), cy: y(p.values[lastJ]), r: 2.8, fill: p.color }));
    }
    y0 += p.height + gap;
  });
  /* x 轴：首尾写全日期，中间按跨度写年月或月日 */
  const span = (Date.parse(dates[idx[n - 1]]) - Date.parse(dates[idx[0]])) / 86400000;
  const ticks = 5;
  for (let t = 0; t < ticks; t += 1) {
    const j = Math.round(t * (n - 1) / (ticks - 1));
    const d = dates[idx[j]];
    const label = t === 0 || t === ticks - 1 ? d : (span > 365 ? d.slice(0, 7) : d.slice(5));
    svg.appendChild(svgText(x(j), H - 8, label, t === 0 ? "start" : (t === ticks - 1 ? "end" : "middle"), "var(--text-tertiary)", 9));
  }
  /* 悬停：按像素反推最近的交易日，不给几千个日期各挂一个热区 */
  const hit = svgEl("rect", { x: padL, y: top, width: usableW, height: H - top - bottom, fill: "transparent" });
  const cursor = svgEl("line", { x1: 0, x2: 0, y1: top, y2: H - bottom, stroke: "#999", "stroke-width": 0.6, opacity: 0 });
  svg.appendChild(cursor);
  hit.addEventListener("mousemove", ev => {
    const r = svg.getBoundingClientRect();
    if (!r.width) return;
    const sx = (ev.clientX - r.left) * W / r.width;
    const j = Math.max(0, Math.min(n - 1, Math.round((sx - padL) / usableW * (n - 1))));
    cursor.setAttribute("x1", x(j)); cursor.setAttribute("x2", x(j)); cursor.setAttribute("opacity", 1);
    const rows = [`<div style="color:#94a3b8;font-size:11px">${CK.esc(dates[idx[j]])}</div>`];
    scales.forEach(({ p }, pi) => {
      const v = p.values[j];
      const lab = pi === 0 ? "相对强弱" : "60日相对变化";
      rows.push(`<div>${lab}: <strong>${pi === 0 ? fix(v) : pct(v)}</strong></div>`);
      if (p.extra && Number.isFinite(p.extra[j])) rows.push(`<div>含分红60日: <strong>${pct(p.extra[j])}</strong></div>`);
    });
    cc.tip.innerHTML = rows.join("");
    cc.tip.style.opacity = "1";
    CK.moveTip(cc.tip, cc.card, ev);
  });
  hit.addEventListener("mouseleave", () => { cc.tip.style.opacity = "0"; cursor.setAttribute("opacity", 0); });
  svg.appendChild(hit);
  return svg;
}

function table(headers, rows) {
  const wrap = el("div", "sf-table-wrap");
  const t = el("table");
  const thead = el("thead");
  const tr = el("tr");
  headers.forEach(h => tr.appendChild(el("th", "", h)));
  thead.appendChild(tr);
  const tbody = el("tbody");
  t.append(thead, tbody);
  rows.forEach(r => {
    const row = el("tr");
    r.forEach((c, i) => row.appendChild(el("td", i === 0 ? "sf-rowh" : "num", c)));
    tbody.appendChild(row);
  });
  wrap.appendChild(t);
  return wrap;
}

function buildDetails() {
  const d = el("details", "sf-details");
  d.appendChild(el("summary", "", "口径、全收益核验与数据质量"));
  (P.order || []).filter(k => M[k]).forEach(k => {
    const p = el("p");
    p.append(el("b", "", M[k].name), "：");
    p.appendChild(document.createTextNode(`${M[k].formula}；${M[k].description}`));
    d.appendChild(p);
  });
  d.appendChild(el("p", "", "四个风格因子在各窗口起点重设为100，终值减100即区间相对变化。三年与一年按日历年回溯，顺延到首个可用交易日；60日采用60个交易日收益区间（61个收盘观测）。图中不添加历史区间阴影。"));
  const releases = STYLE_KEYS.filter(k => M[k]).map(k => `${M[k].name}发布边界 ${M[k].release}`).join("；");
  d.appendChild(el("p", "", `发布前回溯段仅以文字说明（${releases}；趋势与波动随全指配对为 ${(M.market_trend || {}).release || "—"}）：曲线保留这些观测，历史分位排除它们及预热不足的窗口，只比较当日之前、至少252个样本。`));

  d.appendChild(el("h4", "", "含分红（全收益）敏感性核验"));
  d.appendChild(el("p", "", P.tr_note || ""));
  if ((P.sensitivity || []).length) {
    d.appendChild(table(["因子", "10日", "20日", "60日", "120日", "与价格口径方向"],
      P.sensitivity.map(r => [r.name + (r.extension ? "（DMS 扩展：H00922/H00985）" : ""),
        pct(r.relative_10d_pct), pct(r.relative_20d_pct), pct(r.relative_60d_pct), pct(r.relative_120d_pct),
        r.all_directions_agree ? "全部一致" : "存在差异"])));
  }
  Object.entries(P.tr_status || {}).forEach(([g, st]) => { if (st !== "complete") d.appendChild(el("p", "sf-note", `${g}：${st}`)); });

  if ((P.cells || []).length) {
    d.appendChild(el("h4", "", "六个风格格子与全指（价格口径绝对收益）"));
    d.appendChild(table(["指数", "20日", "60日", "120日"],
      P.cells.map(c => [c.name, pct(c.return_20d_pct), pct(c.return_60d_pct), pct(c.return_120d_pct)])));
  }
  const corrKeys = Object.keys(P.corr || {});
  if (corrKeys.length) {
    d.appendChild(el("h4", "", "四个风格因子日度对数价差相关系数（全样本）"));
    d.appendChild(table([""].concat(corrKeys.map(k => (M[k] || {}).name || k)),
      corrKeys.map(a => [(M[a] || {}).name || a].concat(corrKeys.map(b => fix(P.corr[a][b], 3))))));
  }
  d.appendChild(el("h4", "", "来源与质量"));
  d.appendChild(el("p", "", "所有必需序列已核验：截止日期一致、日期唯一、价格为正、各自区间内交易日零缺失；不填充缺失价格、不跨源拼接，只允许整序列换源。"));
  d.appendChild(table(["序列", "代码", "来源", "开始", "结束", "行数", "缺失日", "交叉源差(bps)"],
    (P.qa || []).map(q => [q.name + (q.role === "total_return" ? "（可选）" : ""), q.ts_code || q.symbol, q.ok ? q.source : "失败",
      q.start || "—", q.end || "—", q.rows != null ? String(q.rows) : "—", q.missing_trade_days != null ? String(q.missing_trade_days) : "—",
      q.crosscheck ? `${fix(q.crosscheck.max_diff_bps)}（${q.crosscheck.overlap}日）` : "—"])));
  (P.qa || []).filter(q => q.valid_note || q.error).forEach(q => d.appendChild(el("p", "sf-note", `${q.name}：${q.valid_note || q.error}`)));
  const ul = el("ul");
  (P.boundaries || []).concat(P.coverage ? [P.coverage] : []).forEach(b => ul.appendChild(el("li", "", b)));
  d.appendChild(ul);
  return d;
}
"""


# --------------------------------------------------------------------------- #
# Market-trend mini-chart panel driven by market_data.json.
# --------------------------------------------------------------------------- #
MARKET_TRENDS_JS = r"""
const HOOK = "market-trends";
const data = __payload || {};
const records = Array.isArray(data.records) ? data.records.filter(r => r && r.trade_date).slice(-90) : [];
if (!records.length) {
  window.__render.fail("hook:" + HOOK, "market_data carries no dated records — the trend panel cannot be drawn");
  return;
}

const reportBody = document.getElementById("report-body");
const { svgEl, svgText } = CK;
const formatDate = CK.fmt.date;

const chartSection = document.createElement("div");
chartSection.className = "chart-grid";
chartSection.style.marginTop = "18px";

/* 融资余额 ÷ 全A流通市值：分子是 T-1 口径的融资余额（口径日见「融资数据日」列），
   分母是当日全A流通市值。两列都在同一条记录里自取，不引入跨行对齐；分子晚一天
   对 90 日趋势图的形状影响可忽略。历史行在回填前缺这两列，比例点自动缺省。 */
records.forEach(row => {
  const balance = row["融资余额"];
  const circMv = row["流通市值"];
  row["融资余额/流通市值"] = Number.isFinite(balance) && Number.isFinite(circMv) && circMv > 0
    ? balance / circMv * 100
    : null;
});

const charts = [
  { title: "成交额趋势", fields: [{ key: "成交额", color: "var(--blue)", scale: 1e9, unit: "万亿" }] },
  { title: "活跃度 / 情绪值", fields: [{ key: "活跃度", color: "var(--orange)" }, { key: "情绪值", color: "var(--purple)" }] },
  { title: "融资净买入 × 融资余额/流通市值", type: "bar",
    fields: [{ key: "融资净买入", color: "linear-gradient(90deg,var(--red) 50%,var(--green) 50%)", scale: 1e8, unit: "亿" }],
    secondary: { key: "融资余额/流通市值", color: "var(--blue)", unit: "%" } },
  { title: "上涨 vs 下跌家数占比", type: "share", fields: [{ key: "上涨", color: "var(--red)" }, { key: "下跌", color: "var(--green)" }] },
  { title: "涨停 vs 跌停家数", fields: [{ key: "涨停", color: "var(--red)" }, { key: "跌停", color: "var(--green)" }] },
];

charts.forEach(config => {
  const card = document.createElement("article");
  card.className = "chart-card";
  const title = document.createElement("div");
  title.className = "chart-title";
  title.textContent = config.title;
  const subtitle = document.createElement("div");
  subtitle.className = "chart-subtitle";
  card.appendChild(title);
  const drawable = drawChart(records, config, card, subtitle);
  if (subtitle.textContent) card.appendChild(subtitle);
  card.appendChild(drawable);
  const legendFields = config.secondary ? config.fields.concat([config.secondary]) : config.fields;
  card.appendChild(CK.legend(legendFields.map(field => [field.key, field.color])));
  chartSection.appendChild(card);
});

/* The panel belongs at the end of the sentiment-trend section. There is
   deliberately no "append to the document instead" fallback: that fallback is
   what silently moved five charts to the bottom of the page the day 情绪趋势
   was renumbered from 1.1 to 1.2. */
/* 2.x 的第 2 章在情绪表之后还有指数与风格两段，趋势图要紧跟情绪表，
   不能掉到风格因子下面；legacy 的情绪趋势节仍挂在节尾。 */
let insertAfter = null;
if (window.__sec.head("temp_macro")) {
  for (const block of window.__sec.blocks("temp_macro")) {
    const t = block.matches && block.matches("table") ? block
      : (block.querySelector ? block.querySelector("table") : null);
    const th = t && t.querySelector("th");
    if (th && th.textContent.trim() === "指标") { insertAfter = t.closest(".table-wrap") || t; break; }
  }
}
insertAfter = insertAfter || window.__sec.tail("sentiment_trend");
if (!insertAfter) {
  window.__render.fail("hook:" + HOOK, "section [sentiment_trend] not found — refusing to relocate the trend panel");
  return;
}
insertAfter.after(chartSection);
window.__render.attest(HOOK, {
  rendered: chartSection.childElementCount,
  matched: charts.length,
  expected: charts.length,
  unmatched: [],
  el: chartSection
});

function drawChart(rows, config, card, subtitle) {
  if (config.type === "share") return drawShareChart(rows, config, card, subtitle);
  const width = 480;
  const height = 200;
  /* 有副轴时右侧要留出刻度标签的位置 */
  const pad = { left: 42, right: config.secondary ? 46 : 16, top: 14, bottom: 28 };
  const usableW = width - pad.left - pad.right;
  const usableH = height - pad.top - pad.bottom;
  const svg = svgEl("svg", { viewBox: `0 0 ${width} ${height}`, role: "img" });
  const toPoints = field => rows.map((row, idx) => {
    const raw = row[field.key];
    const value = typeof raw === "number" ? raw / (field.scale || 1) : null;
    return { idx, date: row.trade_date, value };
  }).filter(p => Number.isFinite(p.value));
  const series = config.fields.map(field => {
    return { field, points: toPoints(field) };
  }).filter(item => item.points.length);
  /* 副轴系列（如 融资余额/流通市值 %）：独立值域、画成折线，不参与左轴缩放 */
  const secondary = config.secondary ? { field: config.secondary, points: toPoints(config.secondary) } : null;
  if (!series.length && !(secondary && secondary.points.length)) {
    svg.appendChild(svgText(width / 2, height / 2, "暂无数据", "middle", "var(--text-tertiary)"));
    subtitle.textContent = "该列暂无可绘制数值";
    return svg;
  }
  const leftSource = series.length ? series.flatMap(item => item.points) : secondary.points;
  const allValues = leftSource.map(p => p.value);
  if (config.type === "bar") allValues.push(0);
  let min = Math.min(...allValues);
  let max = Math.max(...allValues);
  if (min === max) { min -= 1; max += 1; }
  const span = max - min;
  min -= span * 0.08;
  max += span * 0.08;
  const x = idx => pad.left + (rows.length <= 1 ? usableW / 2 : idx / (rows.length - 1) * usableW);
  const y = value => pad.top + (max - value) / (max - min) * usableH;

  let yRight = null;
  let rmin = 0;
  let rmax = 0;
  if (secondary && secondary.points.length) {
    const rightValues = secondary.points.map(p => p.value);
    rmin = Math.min(...rightValues);
    rmax = Math.max(...rightValues);
    if (rmin === rmax) { rmin -= 1; rmax += 1; }
    const rspan = rmax - rmin;
    rmin -= rspan * 0.08;
    rmax += rspan * 0.08;
    yRight = value => pad.top + (rmax - value) / (rmax - rmin) * usableH;
  }
  for (let i = 0; i <= 4; i += 1) {
    const gy = pad.top + usableH * i / 4;
    svg.appendChild(svgEl("line", { x1: pad.left, x2: width - pad.right, y1: gy, y2: gy, class: "grid-line" }));
  }
  svg.appendChild(svgEl("line", { x1: pad.left, x2: width - pad.right, y1: height - pad.bottom, y2: height - pad.bottom, class: "axis" }));

  const tooltip = CK.tooltip(card);

  const isBar = config.type === "bar";
  const barWidth = isBar ? Math.max(2, usableW / rows.length * 0.55) : 0;
  const y0 = y(0);
  if (isBar) svg.appendChild(svgEl("line", {x1: pad.left, x2: width-pad.right, y1: y0, y2: y0, class: "axis"}));

  series.forEach(item => {
    if (isBar) {
      item.points.forEach(p => {
        const px = x(p.idx);
        const py = y(p.value);
        const barH = Math.abs(py - y0);
        const barY = p.value >= 0 ? py : y0;
        const barColor = p.value >= 0 ? "var(--red)" : "var(--green)";
        const rect = svgEl("rect", {
          x: (px - barWidth / 2).toFixed(2),
          y: barY.toFixed(2),
          width: barWidth.toFixed(2),
          height: Math.max(1, barH).toFixed(2),
          fill: barColor, rx: 2, opacity: 0.85
        });
        svg.appendChild(rect);
        const hit = svgEl("rect", {
          x: (px - barWidth / 2).toFixed(2),
          y: pad.top,
          width: barWidth.toFixed(2),
          height: usableH,
          fill: "transparent", stroke: "none",
          style: "cursor:pointer"
        });
        hit.addEventListener("mouseenter", () => {
          rect.setAttribute("opacity", "1");
          tooltip.innerHTML = `<div style="color:#94a3b8;font-size:11px;margin-bottom:2px;">${CK.esc(formatDate(p.date))}</div><div style="font-weight:600;">${item.field.key}: ${formatValue(p.value, item.field.unit)}</div>`;
          tooltip.style.opacity = "1";
        });
        hit.addEventListener("mousemove", e => CK.moveTip(tooltip, card, e));
        hit.addEventListener("mouseleave", () => {
          rect.setAttribute("opacity", "0.85");
          tooltip.style.opacity = "0";
        });
        svg.appendChild(hit);
      });
    } else {
      const d = item.points.map((p, i) => `${i === 0 ? "M" : "L"} ${x(p.idx).toFixed(2)} ${y(p.value).toFixed(2)}`).join(" ");
      svg.appendChild(svgEl("path", { d, class: "series-line", style: `stroke: ${item.field.color}` }));
      item.points.forEach(p => {
        svg.appendChild(svgEl("circle", {
          cx: x(p.idx).toFixed(2), cy: y(p.value).toFixed(2),
          r: 3.5, fill: item.field.color, stroke: "#ffffff", "stroke-width": 1.5
        }));
        const hit = svgEl("circle", {
          cx: x(p.idx).toFixed(2), cy: y(p.value).toFixed(2),
          r: 10, fill: "transparent", stroke: "none",
          style: "cursor:pointer"
        });
        hit.addEventListener("mouseenter", () => {
          tooltip.innerHTML = `<div style="color:#94a3b8;font-size:11px;margin-bottom:2px;">${CK.esc(formatDate(p.date))}</div><div style="font-weight:600;">${item.field.key}: ${formatValue(p.value, item.field.unit)}</div>`;
          tooltip.style.opacity = "1";
        });
        hit.addEventListener("mousemove", e => CK.moveTip(tooltip, card, e));
        hit.addEventListener("mouseleave", () => { tooltip.style.opacity = "0"; });
        svg.appendChild(hit);
      });
    }
  });

  if (secondary && secondary.points.length && yRight) {
    const item = secondary;
    const d = item.points.map((p, i) => `${i === 0 ? "M" : "L"} ${x(p.idx).toFixed(2)} ${yRight(p.value).toFixed(2)}`).join(" ");
    svg.appendChild(svgEl("path", { d, class: "series-line", style: `stroke: ${item.field.color}` }));
    item.points.forEach(p => {
      svg.appendChild(svgEl("circle", {
        cx: x(p.idx).toFixed(2), cy: yRight(p.value).toFixed(2),
        r: 3.5, fill: item.field.color, stroke: "#ffffff", "stroke-width": 1.5
      }));
      const hit = svgEl("circle", {
        cx: x(p.idx).toFixed(2), cy: yRight(p.value).toFixed(2),
        r: 10, fill: "transparent", stroke: "none",
        style: "cursor:pointer"
      });
      hit.addEventListener("mouseenter", () => {
        tooltip.innerHTML = `<div style="color:#94a3b8;font-size:11px;margin-bottom:2px;">${CK.esc(formatDate(p.date))}</div><div style="font-weight:600;">${item.field.key}: ${formatValue(p.value, item.field.unit)}</div>`;
        tooltip.style.opacity = "1";
      });
      hit.addEventListener("mousemove", e => CK.moveTip(tooltip, card, e));
      hit.addEventListener("mouseleave", () => { tooltip.style.opacity = "0"; });
      svg.appendChild(hit);
    });
    /* 右轴只标上下两个端值，与左轴标注密度对齐；用系列色标出归属 */
    svg.appendChild(svgText(width - 4, pad.top + 4, formatValue(rmax, item.field.unit), "end", item.field.color));
    svg.appendChild(svgText(width - 4, height - pad.bottom, formatValue(rmin, item.field.unit), "end", item.field.color));
  }
  const leftUnit = series.length ? config.fields[0].unit : (secondary ? secondary.field.unit : "");
  if (series.length) svg.appendChild(svgText(4, pad.top + 4, formatValue(max, leftUnit), "start", "var(--text-tertiary)"));
  if (series.length) svg.appendChild(svgText(4, height - pad.bottom, formatValue(min, leftUnit), "start", "var(--text-tertiary)"));
  return svg;
}

/* 同日一根柱：把当天的上涨/下跌家数按占比堆进同一根柱子里，红在下、绿在上，
   两色的交界高度就是当日上涨占比，和 50% 分界线一比就知道多空谁占上风。
   分母只算有方向的票（上涨 + 下跌），平盘不参与——问的是「动了的票里多数
   往哪走」，而不是「全市场有多少票在动」。 */
function drawShareChart(rows, config, card, subtitle) {
  const width = 480;
  const height = 200;
  const pad = { left: 42, right: 16, top: 14, bottom: 28 };
  const usableW = width - pad.left - pad.right;
  const usableH = height - pad.top - pad.bottom;
  const svg = svgEl("svg", { viewBox: `0 0 ${width} ${height}`, role: "img" });
  const [upField, downField] = config.fields;
  const bars = rows.map(row => {
    const up = row[upField.key];
    const down = row[downField.key];
    if (!Number.isFinite(up) || !Number.isFinite(down) || up + down <= 0) return null;
    return { date: row.trade_date, up, down, share: up / (up + down) };
  }).filter(Boolean);
  if (!bars.length) {
    svg.appendChild(svgText(width / 2, height / 2, "暂无数据", "middle", "var(--text-tertiary)"));
    subtitle.textContent = "该列暂无可绘制数值";
    return svg;
  }

  const y = share => pad.top + (1 - share) * usableH;
  [0, 0.25, 0.5, 0.75, 1].forEach(level => {
    const gy = y(level);
    svg.appendChild(svgEl("line", { x1: pad.left, x2: width - pad.right, y1: gy, y2: gy, class: "grid-line" }));
    svg.appendChild(svgText(4, gy + 3, `${Math.round(level * 100)}%`, "start", "var(--text-tertiary)"));
  });

  const slot = usableW / bars.length;
  const barWidth = Math.max(1, slot * 0.8);
  const tooltip = CK.tooltip(card);
  const hits = [];
  bars.forEach((bar, idx) => {
    const px = pad.left + slot * idx + (slot - barWidth) / 2;
    const boundary = y(bar.share);
    const upRect = svgEl("rect", {
      x: px.toFixed(2), y: boundary.toFixed(2),
      width: barWidth.toFixed(2),
      height: Math.max(0, y(0) - boundary).toFixed(2),
      fill: upField.color, opacity: 0.85
    });
    const downRect = svgEl("rect", {
      x: px.toFixed(2), y: y(1).toFixed(2),
      width: barWidth.toFixed(2),
      height: Math.max(0, boundary - y(1)).toFixed(2),
      fill: downField.color, opacity: 0.85
    });
    svg.appendChild(downRect);
    svg.appendChild(upRect);

    const hit = svgEl("rect", {
      x: (pad.left + slot * idx).toFixed(2), y: pad.top.toFixed(2),
      width: slot.toFixed(2), height: usableH.toFixed(2),
      fill: "transparent", stroke: "none",
      style: "cursor:pointer"
    });
    const upPct = (bar.share * 100).toFixed(1);
    const downPct = (100 - bar.share * 100).toFixed(1);
    hit.addEventListener("mouseenter", () => {
      upRect.setAttribute("opacity", "1");
      downRect.setAttribute("opacity", "1");
      tooltip.innerHTML = [
        `<div style="color:#94a3b8;font-size:11px;margin-bottom:2px;">${CK.esc(formatDate(bar.date))}</div>`,
        `<div style="font-weight:600;">${upField.key}: ${bar.up} 家（${upPct}%）</div>`,
        `<div style="font-weight:600;">${downField.key}: ${bar.down} 家（${downPct}%）</div>`
      ].join("");
      tooltip.style.opacity = "1";
    });
    hit.addEventListener("mousemove", e => CK.moveTip(tooltip, card, e));
    hit.addEventListener("mouseleave", () => {
      upRect.setAttribute("opacity", "0.85");
      downRect.setAttribute("opacity", "0.85");
      tooltip.style.opacity = "0";
    });
    hits.push(hit);
  });

  /* 分界线压在柱子上方，多空各半那条线任何时候都看得见 */
  svg.appendChild(svgEl("line", {
    x1: pad.left, x2: width - pad.right, y1: y(0.5), y2: y(0.5),
    class: "axis", "stroke-width": 1.4, opacity: 0.9
  }));
  svg.appendChild(svgEl("line", { x1: pad.left, x2: width - pad.right, y1: y(0), y2: y(0), class: "axis" }));
  hits.forEach(hit => svg.appendChild(hit));
  return svg;
}

function formatValue(value, unit) {
  if (!Number.isFinite(value)) return "—";
  const abs = Math.abs(value);
  const digits = abs >= 100 ? 0 : abs >= 10 ? 1 : 2;
  return `${value.toFixed(digits)}${unit || ""}`;
}
"""


# --------------------------------------------------------------------------- #
# Thin manifest: declare inputs, decorations and charts; shared runner does
# the rest (parse args, render, validate, write, print summary).
# --------------------------------------------------------------------------- #
def add_arguments(parser) -> None:
    parser.add_argument("--market-data", default=str(DEFAULT_MARKET_DATA), help="Derived market_data.json path.")
    parser.add_argument(
        "--evidence",
        default=None,
        help="Evidence JSON path. Defaults to sibling evidence_YYYYMMDD_utf8.json when input is report_YYYYMMDD.md.",
    )
    parser.add_argument(
        "--stock-klines",
        default=None,
        help="Stock kline JSON path. Defaults to sibling kline_YYYYMMDD.json; falls back to evidence stock_kline_records.",
    )
    parser.add_argument(
        "--style-factors",
        default=None,
        help="Style factor series JSON. Defaults to sibling style_factors_YYYYMMDD.json; falls back to evidence style_factor_series.",
    )
    parser.add_argument(
        "--lifecycle-days",
        type=int,
        default=22,
        help="主线生命周期区块的交易日窗口宽度。",
    )
    parser.add_argument(
        "--no-lifecycle",
        action="store_true",
        help="不注入主线生命周期区块（默认在 theme_daily_state 有数据时自动注入）。",
    )


def load_lifecycle_payload(input_path: Path, days: int) -> Optional[Dict[str, Any]]:
    """Trailing lifecycle window for the report date, or None.

    Availability is optional display-layer data: no date in the filename, DB
    unreachable or an empty ledger all skip the block without failing the
    render.  *Currency* is not optional — a ledger that has the window but
    nothing for the report date would draw a band with a blank last column,
    so that case is a hard failure pointing at the skipped record step.
    """
    m = re.search(r"(\d{4})-?(\d{2})-?(\d{2})", input_path.name)
    if not m:
        return None
    asof = "-".join(m.groups())
    try:
        from theme_lifecycle import build_window_payload, get_connection

        import db_core

        try:
            with get_connection() as conn:
                payload = build_window_payload(conn, asof, days)
        finally:
            db_core.close_pool()
    except (Exception, SystemExit) as exc:  # noqa: BLE001
        print(f"[theme-lifecycle] 跳过生命周期区块：{exc}", file=sys.stderr)
        return None
    if not payload.get("themes"):
        return None
    from theme_lifecycle import lifecycle_currency_gap

    gap = lifecycle_currency_gap(payload, asof)
    if gap:
        raise ContractError(
            f"主线生命周期台账没有当期数据：{gap}。\n"
            "  泳道图会照画，但最后一列是空的——先补执行流第 6 步（写 "
            f"reports/lifecycle_{asof.replace('-', '')}.json 后 "
            "`python3 scripts/theme_lifecycle.py record --input <该文件>`），再重跑渲染。\n"
            "  历史回补等确实不需要台账的场景，用 --no-lifecycle 明确跳过。"
        )
    return payload


def build_job(args) -> RenderJob:
    input_path = Path(args.input)
    output_path = Path(args.output) if args.output else input_path.with_suffix(".html")
    market_data_path = Path(args.market_data)
    evidence_path = Path(args.evidence) if args.evidence else default_evidence_path(input_path)
    kline_path = Path(args.stock_klines) if args.stock_klines else default_kline_path(input_path)
    markdown_text = input_path.read_text(encoding="utf-8")
    title = args.title or input_path.stem
    market_data = market_data_for_report(
        load_market_data(market_data_path),
        report_trade_date(input_path),
        market_data_path,
    )
    evidence = load_evidence(evidence_path)
    # 契约按章节指纹选型：legacy(1.5.0) 走 DMS_CONTRACT，产业趋势波段(2.x) 走
    # INDUSTRY_SWING_CONTRACT。指纹逻辑单一归 dms_output_contract.select_contract 所有。
    # is_swing 贯穿后续所有图表锚点与装饰——2.x 报告章节键不同，图表锚定要随之重映射。
    from dms_output_contract import (
        INDUSTRY_SWING_CONTRACT,
        discover_aux_payloads,
        select_contract,
    )

    active_contract = select_contract(markdown_text, DMS_CONTRACT)
    is_swing = active_contract is INDUSTRY_SWING_CONTRACT
    # 与 finalize 门禁同口径：自动纳入同日 module_context 下的主题统计、交叉检查与
    # 宏观风险记分卡，保证表格数字（如油价/美债）在渲染期也能溯源。
    content_contract_audit = validate_dms_content(
        markdown_text, evidence, active_contract, discover_aux_payloads(evidence_path)
    )
    index_kline_data = extract_index_kline_payload(evidence, evidence_path)
    stock_klines_raw = load_stock_klines(evidence, kline_path)
    stock_kline_source = kline_path if kline_path is not None and kline_path.exists() else evidence_path
    stock_kline_data = extract_stock_kline_payload(
        stock_klines_raw,
        stock_kline_source,
        table_text="\n".join(line for line in markdown_text.splitlines() if line.lstrip().startswith("|")),
        missing=bool((evidence.get("metadata") or {}).get("missing")) and not stock_klines_raw,
    )
    monthly = stock_kline_data.pop("monthly", {})
    # 风格因子面板：只在报告真的写了「风格因子」表时挂（HTML 只呈现 Markdown 已有的
    # 内容）；挂上之后旧的 Baostock 归一化对比图退场，两套风格图不并存。
    style_factor_path = (
        Path(args.style_factors) if getattr(args, "style_factors", None) else default_style_factor_path(input_path)
    )
    style_factor_target = (
        style_factor_target_section(markdown_text, active_contract)
        if STYLE_FACTOR_TABLE_MARKER in markdown_text else None
    )
    style_factor_payload = (
        extract_style_factor_payload(evidence, style_factor_path, style_factor_target)
        if style_factor_target else None
    )
    style_series_payload = None if is_swing or style_factor_payload else extract_style_series_payload(evidence)
    state_timeline_payload = extract_state_timeline_payload(evidence)
    concentration_payload = extract_concentration_payload(evidence)
    # 集中度轨迹图只挂在 2.x 报告上：legacy(1.x) 章节里没有 1.2 四卡读数，凭空
    # 插一张 evidence 里才有的图会违背「HTML 只呈现 Markdown 已有内容」的纪律。
    if concentration_payload is not None and (
        not is_swing or "成交额集中度" not in markdown_text
    ):
        concentration_payload = None

    builder = HtmlReportBuilder(
        title=title,
        theme=args.theme,
        extra_css=MARKET_SENSE_EXTRA_CSS,
        contract=active_contract,
        contract_audit=content_contract_audit,
    )
    builder.add_decoration(PillDecoration(MARKET_SENSE_PILL_RULES))
    # 2.x 报告先注入章节键别名装饰，再挂状态卡与图表——别名必须最先运行，
    # 后续 hook 才能把 legacy 锚点键解析到 2.x 章节。
    if is_swing:
        builder.add_ui_decoration(SWING_SEC_ALIAS_JS)
    builder.add_ui_decoration(TREND_STATE_CARD_JS)
    # HeroDecoration 锚定「一句话盘面判断」节；2.x 排版对齐 legacy 体例后同样有该节。
    builder.add_decoration(HeroDecoration(
        heading_prefix="一句话盘面判断",
        collect_tags=("P",),
        max_blocks=3,
        stop_at_numbered=True,
        number_units="%|pct|倍",
        keyword_pattern=HERO_KEYWORDS,
        stop_mode="any_heading",
    ))
    if is_swing:
        # 产业趋势波段(2.x) 章节键 → 图表锚点重映射。报告没有的模块(m5 特征分组、
        # 弹性股网格)直接不声明；指数 K 线、市场温度、风格、状态时间线挂到对应新节。
        kline_expects = [
            HookExpectation(name="klines.index", target_sec="temp_macro", expect_count=3,
                            note="上证 / 创业板 / 科创50"),
            HookExpectation(name="klines.m3_leaders", target_sec="mainline_screening",
                            expect_from="table_rows", note="主线内关注个股表"),
        ]
        market_trend_expects = [
            HookExpectation(name="market-trends", target_sec="temp_macro", expect_count=5,
                            note="成交额 / 活跃度 / 融资净买入（副轴：融资余额÷流通市值）/ 涨跌家数 / 涨跌停家数"),
        ]
        pe_expects = [
            HookExpectation(name="chinext-pe-ttm", target_sec="temp_macro", expect_count=1,
                            note="创业板指 PE-TTM 估值温度卡，情绪趋势五图网格的第 6 张图"),
        ]
        # dms/2.4.0：2.x 报告不再挂 Baostock 归一化对比图——风格方向一律以风格因子为准，
        # 那两张背景图与因子小图重复。legacy 报告照旧挂。
        style_series_payload = None
        style_expects = []
        state_timeline_expects = [
            # 2.x 读数 UL 在第 1 章 1.2（状态卡与时间轴跟着它走），不在第 2 章。
            HookExpectation(name="state-timeline", target_sec="pos_gate", expect_count=1,
                            note="100 个交易日趋势档色带 + 出清分 / 顶部分 / 情绪脉冲"),
        ]
        concentration_expects = [
            HookExpectation(name="concentration-timeline", target_sec="pos_gate", expect_count=1,
                            note="100 个交易日 CR1% 单线 + 驱动状态点"),
        ]
        lifecycle_target = "industry_mainline"
    else:
        kline_expects = [
            HookExpectation(name="klines.index", target_sec="index_trend", expect_count=3,
                            note="上证 / 创业板 / 科创50"),
            HookExpectation(name="klines.m3_leaders", target_sec="m3_leaders", expect_from="table_rows"),
            HookExpectation(name="klines.m5_capacity_up", target_sec="m5_capacity_up", expect_from="table_rows"),
            HookExpectation(name="klines.m5_monthly_base", target_sec="m5_monthly_base", expect_from="table_rows"),
            HookExpectation(name="klines.m5_early_limit", target_sec="m5_early_limit", expect_from="table_rows"),
            HookExpectation(name="klines.m5_discount_relaunch", target_sec="m5_discount_relaunch",
                            expect_from="table_rows"),
        ]
        market_trend_expects = [
            HookExpectation(name="market-trends", target_sec="sentiment_trend", expect_count=5,
                            note="成交额 / 活跃度 / 融资净买入（副轴：融资余额÷流通市值）/ 涨跌家数 / 涨跌停家数"),
        ]
        pe_expects = [
            HookExpectation(name="chinext-pe-ttm", target_sec="sentiment_trend", expect_count=1,
                            note="创业板指 PE-TTM 估值温度卡，情绪趋势五图网格的第 6 张图"),
        ]
        style_expects = [
            HookExpectation(name="style-compare", target_sec="market_style", expect_min=1,
                            note="规模轴 + 成长/价值/红利，任一轴缺数据记 no_payload"),
        ]
        state_timeline_expects = [
            HookExpectation(name="state-timeline", target_sec="sentiment_trend", expect_count=1,
                            note="100 个交易日趋势档色带 + 出清分 / 顶部分 / 情绪脉冲"),
        ]
        concentration_expects = []  # legacy 不挂集中度图（无对应章节读数）
        lifecycle_target = "m3_mainline"
    builder.add_chart_hook(
        ChartHook(
            name="klines",
            payload={
                "index": index_kline_data,
                "stocks": stock_kline_data,
                **({} if is_swing else {"stocks_monthly": monthly}),
                "display_days": INDEX_KLINE_DISPLAY_DAYS,
                "display_months": MONTHLY_KLINE_DISPLAY_MONTHS,
            },
            js=KLINE_CHARTS_JS,
        ),
        # One K-line bundle draws into its sections; each insertion attests
        # separately, so a single broken section is named rather than hidden
        # behind a bundle-level "it ran". 期望集合按契约版本(is_swing)重映射。
        expects=kline_expects,
    )
    register_fed_tide(builder, evidence, report_trade_date(input_path))
    builder.add_chart_hook(
        ChartHook(name="market-trends", payload={"records": market_data["records"]}, js=MARKET_TRENDS_JS),
        # The count is declared here and produced there: the JS builds its own
        # chart list, so a drift between the two is a real signal, not noise.
        expects=market_trend_expects,
    )
    # 创业板指 PE-TTM 估值温度卡：排在 market-trends 之后注册，PE 卡才能追加进
    # 情绪趋势五图网格的第 6 个空位。
    # evidence 无 pe_ttm 块（旧稿）时 payload 为 None——不注册 hook、不声明期望。
    chinext_pe_payload = extract_chinext_pe_payload(evidence)
    if chinext_pe_payload:
        builder.add_chart_hook(
            ChartHook(name="chinext-pe-ttm", payload=chinext_pe_payload, js=CHINEXT_PE_CHART_JS),
            expects=pe_expects,
        )
    if style_series_payload:
        builder.add_chart_hook(
            ChartHook(name="style-compare", payload=style_series_payload, js=STYLE_COMPARE_JS),
            expects=style_expects,
        )
    if style_factor_payload:
        builder.add_chart_hook(
            ChartHook(name="style-factors", payload=style_factor_payload, js=STYLE_FACTORS_JS),
            expects=[HookExpectation(
                name="style-factors", target_sec=style_factor_target, expect_count=1,
                note="读数卡 + 窗口热力表 + 四窗口详情图 + 口径与质检附录，挂在「风格因子」表之后",
            )],
        )
    if state_timeline_payload:
        builder.add_chart_hook(
            # 时间轴挂在状态卡里面，所以要排在 TREND_STATE_CARD_JS 之后执行；
            # chart hook 本来就在 ui decoration 之后跑，顺序天然成立。
            ChartHook(name="state-timeline", payload=state_timeline_payload, js=STATE_TIMELINE_JS),
            expects=state_timeline_expects,
        )
    if concentration_payload and concentration_expects:
        # 排在 state-timeline 之后：同一张状态卡先收读数、再挂轨迹图，集中度图
        # 追加在卡后，阅读顺序与 1.2 节读数的四行一致。
        builder.add_chart_hook(
            ChartHook(name="concentration-timeline", payload=concentration_payload,
                      js=CONCENTRATION_TIMELINE_JS),
            expects=concentration_expects,
        )

    lifecycle_payload = None if args.no_lifecycle else load_lifecycle_payload(input_path, args.lifecycle_days)
    if lifecycle_payload:
        from theme_lifecycle import HOOK_NAME, LIFECYCLE_JS_BODY

        builder.add_chart_hook(
            ChartHook(name=HOOK_NAME, payload=lifecycle_payload, js=LIFECYCLE_JS_BODY),
            expects=[HookExpectation(name="theme-lifecycle", target_sec=lifecycle_target, expect_count=1)],
        )

    return RenderJob(
        markdown_text=markdown_text,
        builder=builder,
        output_path=output_path,
        summary={
            "market_data": str(market_data_path),
            "evidence": str(evidence_path) if evidence_path is not None else None,
            "index_kline_records": {
                key: len((value or {}).get("records") or [])
                for key, value in (index_kline_data.get("indices") or {}).items()
            },
            "stock_kline_records": len(stock_kline_data.get("by_ts_code") or {}),
            "state_timeline_days": len((state_timeline_payload or {}).get("states") or []),
            "concentration_days": len((concentration_payload or {}).get("recent") or []),
            "style_factor_days": len((style_factor_payload or {}).get("dates") or []),
            "style_factor_section": style_factor_target,
            "style_series_records": {
                item["key"]: len(item.get("records") or [])
                for item in (style_series_payload or {}).get("indices", [])
            },
            "records_available": (market_data.get("quality") or {}).get("records_available", 0),
            "market_data_window_end": (market_data.get("metadata") or {}).get("window_end"),
            "theme_lifecycle_themes": len(lifecycle_payload["themes"]) if lifecycle_payload else 0,
            "content_contract": content_contract_audit,
        },
    )


if __name__ == "__main__":
    raise SystemExit(
        render_report(
            description="Render a Markdown daily market report to static HTML.",
            build_job=build_job,
            add_arguments=add_arguments,
        )
    )

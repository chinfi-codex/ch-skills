#!/usr/bin/env python3
"""Build auditable evidence; calculate metrics without choosing macro conclusions."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from common import (
    latest_month, month_range, read_json, shift_month, utc_now_iso, write_json,
)

SKILL_ROOT = Path(__file__).resolve().parents[1]
TARGET = 2.0


def pct(current: float | None, previous: float | None) -> float | None:
    if current is None or previous in (None, 0):
        return None
    return round((current / previous - 1) * 100, 3)


def annualized(values: dict[str, float], end: str, window: int) -> float | None:
    base = shift_month(end, -window)
    if end not in values or base not in values or values[base] <= 0:
        return None
    return round(((values[end] / values[base]) ** (12 / window) - 1) * 100, 3)


def filter_nowcasts(nowcast: dict[str, Any], cpi_actual: str | None,
                    pce_actual: str | None) -> tuple[dict[str, Any], list[str]]:
    """Actual observations win independently for CPI and PCE calendars."""
    clean = {}
    dropped = []
    for month, raw in (nowcast.get("monthly") or {}).items():
        item = {"month": month, "status": "nowcast", "updated": raw.get("updated")}
        for key in ("cpi", "core_cpi", "pce", "core_pce"):
            if key not in raw:
                continue
            actual = cpi_actual if key in {"cpi", "core_cpi"} else pce_actual
            if actual and month <= actual:
                dropped.append(f"{month}:{key}")
                continue
            item[key] = raw[key]
        if any(key in item for key in ("cpi", "core_cpi", "pce", "core_pce")):
            clean[month] = item
    return clean, sorted(dropped)


def compute_cpi(inflation: dict[str, Any]) -> tuple[list[dict[str, Any]], dict[str, Any], dict[str, Any], dict[str, int]]:
    latest = inflation["latest_official_month"]
    if not latest:
        return [], {}, {}, {"decelerating": 0, "total": 0}
    monthly = []
    for month in month_range(inflation["window_start"], latest):
        row = {"month": month, "label": f"{int(month[5:])}月"}
        for key in ("headline", "core", "energy", "shelter"):
            values = inflation["series"][key]
            row[f"{key}_mom"] = pct(values["sa"].get(month), values["sa"].get(shift_month(month, -1)))
            row[f"{key}_yoy"] = pct(values["nsa"].get(month), values["nsa"].get(shift_month(month, -12)))
        monthly.append(row)
    components = {}
    for key, item in inflation["series"].items():
        end = latest_month({month: value for month, value in item["sa"].items() if month <= latest})
        if not end:
            continue
        previous = shift_month(end, -1)
        values = item["sa"]
        components[key] = {
            "label": item["label"], "group": item["group"], "month": end,
            "latest_mom": pct(values.get(end), values.get(previous)),
            "previous_mom": pct(values.get(previous), values.get(shift_month(end, -2))),
            "ann3": annualized(values, end, 3), "ann6": annualized(values, end, 6),
            "ann12": annualized(values, end, 12),
            "source": item["sa_source"],
        }
    momentum = {
        key: {f"ann{window}": annualized(inflation["series"][key]["sa"], latest, window) for window in (3, 6, 12)}
        for key in ("headline", "core")
    }
    breadth = [row for row in components.values() if row["group"] == "core_breadth" and row["latest_mom"] is not None and row["previous_mom"] is not None]
    breadth_summary = {
        "decelerating": sum(row["latest_mom"] < row["previous_mom"] for row in breadth),
        "total": len(breadth),
    }
    return monthly, components, momentum, breadth_summary


def compute_pce_actual(inflation: dict[str, Any]) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    end = inflation["pce_latest_month"]
    if not end:
        return [], {}
    headline = inflation["pce"]["headline"]["index"]
    core = inflation["pce"]["core"]["index"]
    rows = []
    for month in month_range(inflation["window_start"], end):
        if month not in core:
            continue
        rows.append({
            "month": month, "label": f"{int(month[5:])}月", "status": "actual",
            "headline_index": headline.get(month), "core_index": core.get(month),
            "headline_mom": pct(headline.get(month), headline.get(shift_month(month, -1))),
            "core_mom": pct(core.get(month), core.get(shift_month(month, -1))),
            "headline_yoy": pct(headline.get(month), headline.get(shift_month(month, -12))),
            "core_yoy": pct(core.get(month), core.get(shift_month(month, -12))),
        })
    momentum = {f"ann{window}": annualized(core, end, window) for window in (3, 6, 12)}
    return rows, momentum


def project_pce(inflation: dict[str, Any], actual_rows: list[dict[str, Any]], nowcast: dict[str, Any],
                analysis: dict[str, Any]) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Apply explicit model assumptions; this function supplies arithmetic only."""
    scenarios = analysis.get("pce_scenarios") or []
    if not scenarios or not actual_rows:
        return actual_rows, {"rows": [], "scenarios": []}
    baseline_id = analysis.get("baseline_scenario", "baseline")
    headline_actual = dict(inflation["pce"]["headline"]["index"])
    core_actual = dict(inflation["pce"]["core"]["index"])
    actual_end = inflation["pce_latest_month"]
    max_assumption = max(
        (entry["month"] for scenario in scenarios for entry in scenario.get("monthly") or []),
        default=actual_end,
    )
    future_months = month_range(shift_month(actual_end, 1), max_assumption)
    projected_scenarios = []
    for scenario in scenarios:
        assumptions = {entry["month"]: entry for entry in scenario.get("monthly") or []}
        headline_path = dict(headline_actual)
        core_path = dict(core_actual)
        rows = []
        for month in future_months:
            estimate = nowcast.get(month, {})
            assumption = assumptions.get(month, {})
            h_mom = (estimate.get("pce") or {}).get("mom")
            c_mom = (estimate.get("core_pce") or {}).get("mom")
            status = "nowcast"
            if h_mom is None and assumption.get("headline_mom") is not None:
                h_mom = assumption["headline_mom"]
                status = "model_scenario"
            if c_mom is None and assumption.get("core_mom") is not None:
                c_mom = assumption["core_mom"]
                status = "model_scenario"
            if h_mom is None or c_mom is None:
                break
            previous = shift_month(month, -1)
            if previous not in headline_path or previous not in core_path:
                break
            headline_path[month] = headline_path[previous] * (1 + float(h_mom) / 100)
            core_path[month] = core_path[previous] * (1 + float(c_mom) / 100)
            year_ago = shift_month(month, -12)
            h_yoy = (estimate.get("pce") or {}).get("yoy")
            c_yoy = (estimate.get("core_pce") or {}).get("yoy")
            if h_yoy is None and year_ago in headline_path:
                h_yoy = pct(headline_path[month], headline_path[year_ago])
            if c_yoy is None and year_ago in core_path:
                c_yoy = pct(core_path[month], core_path[year_ago])
            if h_yoy is None or c_yoy is None:
                break
            rows.append({
                "month": month, "label": f"{int(month[5:])}月" + ("*" if status == "nowcast" else "F"),
                "status": status, "scenario": scenario["id"],
                "headline_mom": float(h_mom), "core_mom": float(c_mom),
                "headline_index": headline_path[month], "core_index": core_path[month],
                "headline_yoy": float(h_yoy), "core_yoy": float(c_yoy),
            })
        projected_scenarios.append({"id": scenario["id"], "label": scenario.get("label", scenario["id"]), "rows": rows})
    baseline = next((item for item in projected_scenarios if item["id"] == baseline_id), projected_scenarios[0])
    history = actual_rows + baseline["rows"]
    band_rows = []
    for metric, label in (("headline_yoy", "PCE"), ("core_yoy", "核心 PCE")):
        months = sorted({row["month"] for scenario in projected_scenarios for row in scenario["rows"]})
        for month in months:
            values = [row[metric] for scenario in projected_scenarios for row in scenario["rows"] if row["month"] == month and row[metric] is not None]
            center = next((row[metric] for row in baseline["rows"] if row["month"] == month), None)
            if center is None or not values:
                continue
            band_rows.append({
                "x": f"{int(month[5:])}月" + ("*" if month in nowcast else "F"),
                "series": label, "y": center, "low": min(values), "high": max(values),
            })
    return history, {"rows": band_rows, "scenarios": projected_scenarios}


def build_evidence(inflation: dict[str, Any], nowcast: dict[str, Any], fed_text: dict[str, Any],
                   fed_odds: dict[str, Any], analysis: dict[str, Any]) -> dict[str, Any]:
    expectations = analysis.get("data_expectations") or {}
    for key, actual in (("cpi_actual_through", inflation["latest_official_month"]), ("pce_actual_through", inflation["pce_latest_month"])):
        expected = expectations.get(key)
        if expected and actual and expected != actual:
            raise ValueError(f"stale analysis: {key}={expected}, collector found {actual}")
    monthly, components, momentum, breadth = compute_cpi(inflation)
    clean_nowcast, dropped = filter_nowcasts(nowcast, inflation["latest_official_month"], inflation["pce_latest_month"])
    pce_actual, pce_momentum = compute_pce_actual(inflation)
    pce_history, pce_forecast = project_pce(inflation, pce_actual, clean_nowcast, analysis)
    speakers = []
    source_items = {item["url"]: item for item in fed_text.get("items") or []}
    for item in analysis.get("speaker_interpretations") or []:
        source = source_items.get(item.get("url"))
        if source is None:
            continue
        speakers.append({
            "name": item.get("name") or source.get("speaker") or source["title"].split(",", 1)[0],
            "role": item.get("role", ""), "date": item.get("date") or source.get("date"),
            "title": source["title"], "url": source["url"],
            "evidence": item["evidence"], "inference": item["inference"],
            "confidence": item["confidence"], "stance": item.get("stance", "未定"),
            "source_excerpt": (source.get("policy_paragraphs") or [""])[0],
            "evidence_kind": "speech_fact+model_inference",
        })
    meta = {
        "report_date": analysis.get("report_date") or inflation["as_of_date"],
        "history_window": f"{inflation['window_start']}/{inflation['latest_official_month']}",
        "cpi_actual_through": inflation["latest_official_month"],
        "pce_actual_through": inflation["pce_latest_month"],
        "collected_at": inflation["collected_at"],
        "nowcast_as_of": nowcast.get("collected_at"),
        "market_as_of": fed_odds.get("collected_at"),
        "speeches_as_of": fed_text.get("collected_at"),
    }
    return {
        "schema_version": "us-inflation-fed/evidence/2.0",
        "meta": meta,
        "freshness": {
            "cpi_release_status": inflation["release_status"],
            "degraded": inflation["degraded"],
            "source_health": inflation["source_health"],
            "dropped_nowcast_metrics": dropped,
            "stale_analysis_blocked": True,
        },
        "monthly": monthly, "components": components,
        "headline_core_momentum": momentum, "breadth": breadth,
        "pce_history": pce_history,
        "pce_target": {
            "target": TARGET, "target_compatible_mom": round((1.02 ** (1 / 12) - 1) * 100, 4),
            "actual_core_momentum": pce_momentum,
        },
        "pce_forecast": pce_forecast,
        "forecast": analysis.get("cpi_forecast") or {},
        "scenario_comparison": analysis.get("scenario_comparison") or [],
        "policy": {**(analysis.get("policy") or {}), "meetings": fed_odds.get("meetings") or []},
        "speakers": speakers,
        "summary": analysis.get("summary") or {},
        "analysis": analysis,
        "nowcast": {"status": nowcast.get("status"), "monthly": clean_nowcast, "quarterly": nowcast.get("quarterly") or []},
        "source_manifest": {
            "inflation": inflation["source_health"], "nowcast": nowcast.get("status"),
            "fed_text": fed_text.get("status"), "fed_odds": fed_odds.get("status"),
            "speech_items": len(fed_text.get("items") or []),
            "unmatched_speaker_interpretations": len(analysis.get("speaker_interpretations") or []) - len(speakers),
        },
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--inflation", required=True)
    parser.add_argument("--nowcast", required=True)
    parser.add_argument("--fed-text", required=True)
    parser.add_argument("--fed-odds", required=True)
    parser.add_argument("--analysis", required=True, help="Model-authored scenarios and sourced speech interpretation.")
    parser.add_argument("--output", required=True)
    args = parser.parse_args()
    payload = build_evidence(
        read_json(args.inflation), read_json(args.nowcast), read_json(args.fed_text),
        read_json(args.fed_odds), read_json(args.analysis),
    )
    write_json(args.output, payload)
    print(json.dumps({
        "output": args.output, "meta": payload["meta"], "freshness": payload["freshness"],
        "breadth": payload["breadth"], "speakers": len(payload["speakers"]),
        "pce_forecast_points": len(payload["pce_forecast"]["rows"]),
    }, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

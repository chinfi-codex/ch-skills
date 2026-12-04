#!/usr/bin/env python3
"""Render standalone US inflation/Fed evidence without embedded macro judgments."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any, Dict, Sequence

SCRIPT_ROOT = Path(__file__).resolve().parent
_BUNDLED_SHARED = SCRIPT_ROOT / "_shared"
_DEV_SHARED = SCRIPT_ROOT.parents[2] / "shared"
sys.path.insert(0, str(_BUNDLED_SHARED if _BUNDLED_SHARED.exists() else _DEV_SHARED))

from html_report import (  # noqa: E402
    HtmlReportBuilder, RenderJob, RenderPlan, SectionContract, SectionSpec, render_report,
)


def add_arguments(parser) -> None:
    parser.add_argument("--evidence", required=True)
    parser.add_argument("--fresh-inflation", default=None, help="Fresh collector JSON; stale evidence is rejected when supplied.")


def component(component_id: str, component_type: str, purpose: str, dataset: str, section: str,
              *, options: Dict[str, Any] | None = None, title: str = "", subtitle: str = "",
              caption: str = "", color_semantics: str = "semantic", optional: bool = False) -> Dict[str, Any]:
    return {
        "id": component_id, "type": component_type, "purpose": purpose, "dataset": dataset,
        "encoding": {}, "options": options or {},
        "anchor": {"section": section, "placement": "section_end", "match": "first"},
        "engine": "static", "empty_policy": "omit" if optional else "error",
        "on_missing_anchor": "error", "title": title, "subtitle": subtitle, "caption": caption,
        "color_semantics": color_semantics,
    }


def points(rows: Sequence[Dict[str, Any]], field: str) -> list[Dict[str, Any]]:
    return [{"x": row["label"], "y": row[field]} for row in rows if row.get(field) is not None]


def build_plan(evidence: Dict[str, Any]) -> tuple[RenderPlan, Dict[str, Any]]:
    monthly = evidence["monthly"]
    if len(monthly) < 2:
        raise ValueError("at least two CPI months are required")
    latest, previous = monthly[-1], monthly[-2]
    components = evidence["components"]
    momentum = evidence["headline_core_momentum"]
    forecast = evidence.get("forecast") or {}
    policy = evidence.get("policy") or {}
    pce_history = evidence["pce_history"]
    target = evidence["pce_target"]["target"]
    target_mom = evidence["pce_target"]["target_compatible_mom"]
    meta = evidence["meta"]
    actual_pce = [row for row in pce_history if row.get("status") == "actual"]
    estimated_pce = [row for row in pce_history if row.get("status") != "actual"]
    if not actual_pce or not pce_history:
        raise ValueError("PCE actual history is required")
    latest_pce = pce_history[-1]
    previous_pce = pce_history[-2] if len(pce_history) > 1 else actual_pce[-1]
    latest_gap = latest_pce["core_yoy"] - target
    previous_gap = previous_pce["core_yoy"] - target
    core_gap = momentum["core"]["ann3"] - momentum["core"]["ann6"]
    breadth = evidence["breadth"]
    headline_delta = latest["headline_mom"] - previous["headline_mom"]
    core_delta = latest["core_mom"] - previous["core_mom"]
    summary = evidence.get("summary") or {
        "title": "核心 PCE 距 2% 目标", "value": f"{latest_gap:+.2f}pp",
        "description": "以 PCE 目标差距、月度动能和官方讲话证据判断政策路径。",
        "status": "目标差距",
    }
    summary = {**summary, "meta": summary.get("meta") or f"CPI 实绩至 {meta['cpi_actual_through']}｜PCE 实绩至 {meta['pce_actual_through']}"}
    source_health = evidence["freshness"]["source_health"]

    datasets: Dict[str, Any] = {
        "summary": summary,
        "source-health": {"items": [
            {"label": "CPI 官方最新月", "value": meta["cpi_actual_through"], "delta": evidence["freshness"]["cpi_release_status"], "tone": "accent"},
            {"label": "PCE 官方最新月", "value": meta["pce_actual_through"], "delta": "BEA/FRED", "tone": "accent"},
            {"label": "BLS 源状态", "value": source_health["bls"]["status"], "delta": str(source_health["bls"].get("latest_critical_month") or "—"), "tone": "pos" if source_health["bls"]["status"] == "OK" else "warn"},
            {"label": "FRED 镜像状态", "value": source_health["fred"]["status"], "delta": str(source_health["fred"].get("latest_critical_month") or "—"), "tone": "pos" if source_health["fred"]["status"] == "OK" else "warn"},
        ]},
        "hero-metrics": {"items": [
            {"label": f"{latest_pce['label']} 核心 PCE 同比", "value": latest_pce["core_yoy"], "suffix": "%", "delta": f"较上期 {latest_pce['core_yoy'] - previous_pce['core_yoy']:+.2f}pp", "tone": "neg"},
            {"label": f"{latest_pce['label']} 核心 PCE 环比", "value": latest_pce["core_mom"], "suffix": "%", "delta": f"2% 相容速度 {target_mom:.2f}%", "tone": "warn"},
            {"label": "核心 PCE 目标差距", "value": latest_gap, "suffix": "pp", "delta": f"较上期 {latest_gap - previous_gap:+.2f}pp", "tone": "warn"},
            {"label": f"{latest['label']} 减速核心子项", "value": f"{breadth['decelerating']}/{breadth['total']}", "delta": "非重叠 CPI 子项", "tone": "pos"},
        ]},
        "mom-history": {"series": [
            {"name": "CPI", "points": points(monthly, "headline_mom")},
            {"name": "核心 CPI", "points": points(monthly, "core_mom")},
            {"name": "住房", "points": points(monthly, "shelter_mom")},
        ]},
        "yoy-history": {
            "series": [{"name": "CPI", "points": points(monthly, "headline_yoy")}, {"name": "核心 CPI", "points": points(monthly, "core_yoy")}],
            "references": [{"axis": "y", "value": target, "label": "2% PCE 目标（参照）"}],
        },
        "energy-history": {"series": [{"name": "能源", "points": points(monthly, "energy_mom")}, {"name": "CPI", "points": points(monthly, "headline_mom")}]},
        "pce-yoy-history": {
            "series": [{"name": "PCE", "points": points(actual_pce, "headline_yoy")}, {"name": "核心 PCE", "points": points(actual_pce, "core_yoy")}],
            "references": [{"axis": "y", "value": target, "label": "2% 目标"}],
        },
        "pce-target-gap": {
            "categories": [row["label"] for row in pce_history[-5:]],
            "series": [
                {"name": "PCE 缺口", "values": [row["headline_yoy"] - target for row in pce_history[-5:]]},
                {"name": "核心 PCE 缺口", "values": [row["core_yoy"] - target for row in pce_history[-5:]]},
            ],
        },
        "pce-target-mom": {
            "series": [
                {"name": "核心 PCE 环比·实绩", "points": points(actual_pce, "core_mom")},
                {"name": "核心 PCE 环比·预测", "points": points([actual_pce[-1]] + estimated_pce, "core_mom")},
            ],
            "references": [{"axis": "y", "value": target_mom, "label": "2% 相容月度速度"}],
        },
        "forecast-metrics": {"items": [
            {"label": f"{latest_pce['label']} 核心目标差距", "value": latest_gap, "suffix": "pp", "delta": f"较上期 {latest_gap - previous_gap:+.2f}pp", "tone": "warn"},
            {"label": f"{latest_pce['label']} 核心环比", "value": latest_pce["core_mom"], "suffix": "%", "delta": f"目标速度的 {latest_pce['core_mom'] / target_mom:.1f} 倍", "tone": "warn"},
            {"label": f"{latest['label']} 核心 CPI 环比", "value": latest["core_mom"], "suffix": "%", "delta": f"较上期 {core_delta:+.2f}pp", "tone": "accent"},
            {"label": "核心 CPI 3m-6m 动能差", "value": core_gap, "suffix": "pp", "delta": "正值=近期增强", "tone": "warn"},
        ]},
    }

    marginal_keys = [key for key in ("energy", "gasoline", "food", "food_away", "core_goods", "used_cars", "shelter", "rent", "oer", "lodging", "services_ex_rent", "transport", "airfare", "maintenance", "medical", "electricity") if key in components and components[key]["latest_mom"] is not None and components[key]["previous_mom"] is not None]
    datasets["latest-marginal"] = {"rows": [
        {"label": "CPI", "value": round(headline_delta, 3)}, {"label": "核心 CPI", "value": round(core_delta, 3)},
    ] + [{"label": components[key]["label"], "value": round(components[key]["latest_mom"] - components[key]["previous_mom"], 3)} for key in marginal_keys]}
    momentum_keys = [key for key in ("core_goods", "shelter", "rent", "oer", "services_ex_rent", "transport", "airfare", "maintenance", "medical", "used_cars", "food_away") if key in components and components[key]["ann3"] is not None and components[key]["ann6"] is not None]
    datasets["momentum-compare"] = {
        "categories": ["核心 CPI"] + [components[key]["label"] for key in momentum_keys],
        "series": [
            {"name": "3 个月年化", "values": [momentum["core"]["ann3"]] + [components[key]["ann3"] for key in momentum_keys]},
            {"name": "6 个月年化", "values": [momentum["core"]["ann6"]] + [components[key]["ann6"] for key in momentum_keys]},
        ],
    }
    datasets["momentum-gap"] = {"rows": [
        {"label": "CPI", "value": round(momentum["headline"]["ann3"] - momentum["headline"]["ann6"], 2)},
        {"label": "核心 CPI", "value": round(core_gap, 2)},
    ] + [{"label": components[key]["label"], "value": round(components[key]["ann3"] - components[key]["ann6"], 2)} for key in momentum_keys]}

    cpi_band = []
    if forecast.get("labels"):
        for key, name in (("headline", "CPI"), ("core", "核心 CPI")):
            series = forecast[key]
            for index, label in enumerate(forecast["labels"]):
                cpi_band.append({"x": label, "series": name, "low": series["low"][index], "high": series["high"][index], "y": series["central"][index]})
    datasets["forecast-band"] = {"band": cpi_band}
    datasets["pce-forecast-band"] = {
        "band": evidence.get("pce_forecast", {}).get("rows") or [],
        "references": [{"axis": "y", "value": target, "label": "2% 目标"}],
    }
    meetings = policy.get("meetings") or []
    datasets["policy-probabilities"] = {
        "categories": [row["label"] for row in meetings],
        "segments": [{"name": label, "values": [row[key] for row in meetings]} for label, key in (("加息", "hike"), ("维持", "hold"), ("降息", "cut"))],
    }
    datasets["speaker-cards"] = {"items": [
        {"title": f"{row['name']}｜{row['stance']}", "body": [f"事实：{row['evidence']}", f"推导：{row['inference']}"], "meta": f"{row.get('date') or '—'}｜{row.get('role') or ''}｜置信度：{row['confidence']}"}
        for row in evidence.get("speakers") or []
    ]}
    scenarios = evidence.get("scenario_comparison") or []
    datasets["scenario-comparison"] = {
        "categories": [row["label"] for row in scenarios],
        "series": [{"name": "核心 PCE", "values": [row["core_pce"] for row in scenarios]}, {"name": "核心 CPI", "values": [row["core"] for row in scenarios]}],
    }
    first_core = actual_pce[0]["core_yoy"]
    last_actual_core = actual_pce[-1]["core_yoy"]
    notes = evidence.get("analysis", {}).get("chart_notes") or {}
    plan_components = [
        component("summary-hero", "summary_hero", "概括 PCE 目标缺口和政策方向", "summary", "hero", options={"heading": summary.get("title", "2% PCE 目标")}),
        component("source-health", "metric_grid", "在结论前展示官方月份和源状态", "source-health", "hero", options={"columns": 4}, title="数据新鲜度与来源状态", subtitle="实际值优先；镜像落后或降级必须显式可见"),
        component("hero-metrics", "metric_grid", "对照目标差距、月度速度和子项广度", "hero-metrics", "hero", options={"columns": 4, "value_format": {"digits": 2}}, title="2% PCE 目标仪表盘", subtitle="pp = 百分点；* Nowcast，F 模型情景"),
        component("mom-history", "line_chart", "比较滚动窗口 CPI 环比拐点", "mom-history", "history", options={"unit": "%", "show_points": True, "end_labels": True}, title=f"{len(monthly)} 个月 CPI 环比", subtitle=f"{monthly[0]['month']} 至 {monthly[-1]['month']}，季调，单位 %", caption="缺失月份保持断线，不用前值或 Nowcast 填补。"),
        component("yoy-history", "line_chart", "识别 CPI 同比拐点", "yoy-history", "history", options={"unit": "%", "show_points": True, "end_labels": True}, title=f"{len(monthly)} 个月 CPI 同比", subtitle="未季调；缺基期的月份留空", caption="CPI 不是联储目标口径，2% 线仅作尺度参照。"),
        component("energy-history", "line_chart", "显示能源对 CPI 的放大作用", "energy-history", "history", options={"unit": "%", "show_points": True, "end_labels": True}, title="能源与总体 CPI 环比", subtitle="季调，单位 %", caption="能源解释总体波动，核心 PCE 决定目标差距。"),
        component("pce-yoy-history", "line_chart", "以联储目标口径观察同比差距", "pce-yoy-history", "pce_target", options={"unit": "%", "show_points": True, "end_labels": True}, title="PCE 与核心 PCE 同比对照 2% 目标", subtitle=f"BEA 实绩，{actual_pce[0]['month']} 至 {actual_pce[-1]['month']}，单位 %", caption=f"核心 PCE 从 {first_core:.2f}% 到 {last_actual_core:.2f}%，窗口目标差距变化 {last_actual_core - first_core:+.2f}pp。"),
        component("pce-target-gap", "bar_chart", "比较目标缺口的边际方向", "pce-target-gap", "pce_target", options={"orientation": "vertical", "zero_baseline": True}, title="距 2% 目标的同比缺口", subtitle="PCE 同比减 2%，单位：百分点", caption=f"最新核心 PCE 目标差距为 {latest_gap:.2f}pp，较上期 {latest_gap - previous_gap:+.2f}pp。"),
        component("pce-target-mom", "line_chart", "比较核心 PCE 环比与目标相容速度", "pce-target-mom", "pce_target", options={"unit": "%", "show_points": True, "end_labels": True}, title="核心 PCE 月度动能与 2% 相容速度", subtitle=f"目标相容月增速约 {target_mom:.3f}%", caption="实绩、Nowcast 和模型情景分段标记；预测不覆盖已公布实绩。"),
        component("latest-marginal", "diverging_bar", "区分子项价格压力增强或减弱", "latest-marginal", "marginal", options={"zero_axis": True, "max_rows": 20, "sort": "input", "positive_semantics": "inflation_pressure"}, title=f"{latest['label']} 环比相对 {previous['label']} 的变化", subtitle="单位：百分点；正值=加速，负值=减速", caption=f"非重叠核心子项减速广度为 {breadth['decelerating']}/{breadth['total']}。", color_semantics="cn_market"),
        component("momentum-compare", "bar_chart", "比较近期与半年年化动能", "momentum-compare", "rotation", options={"orientation": "horizontal", "zero_baseline": True}, title="3 个月年化 vs 6 个月年化", subtitle="季调指数复合年化，单位 %", caption="3 个月高于 6 个月表示近期动能增强。"),
        component("momentum-gap", "diverging_bar", "量化近期与半年动能差", "momentum-gap", "rotation", options={"zero_axis": True, "max_rows": 20, "sort": "input", "positive_semantics": "inflation_pressure"}, title="动能差：3 个月减 6 个月年化", subtitle="单位：百分点", caption="正值=近期增强，负值=近期减弱。", color_semantics="cn_market"),
        component("forecast-metrics", "metric_grid", "比较预测期目标缺口变化", "forecast-metrics", "forecast", options={"columns": 4, "value_format": {"digits": 2}}, title="边际预测仪表盘", subtitle="预测来自显式模型情景假设"),
        component("forecast-band", "range_band", "展示 CPI 同比点预测和区间", "forecast-band", "forecast", options={"band_mode": "interval"}, title="CPI 同比预测路径", subtitle="点预测 + 情景区间，单位 %", caption=notes.get("cpi_forecast", "CPI 用于观察子项，不直接替代 PCE 目标判断。"), optional=True),
        component("pce-forecast-band", "range_band", "展示 PCE 预测路径和目标线", "pce-forecast-band", "forecast", options={"band_mode": "interval"}, title="PCE 同比预测路径与 2% 目标", subtitle="* Nowcast，F 模型情景；点预测 + 情景区间，单位 %", caption=notes.get("pce_forecast", "预测区间由显式情景假设计算，不是统计置信区间。"), optional=True),
        component("speaker-cards", "card_grid", "区分讲话事实、意图推导和置信度", "speaker-cards", "speakers", options={"layout": "grid", "max_items": 10}, title="官方讲话与条件式意图推导", subtitle="只使用已发布原文；推导不是 FOMC 承诺", caption="人员观点与正式声明、纪要分开使用。", optional=True),
        component("policy-probabilities", "stacked_bar", "对照政策意图与市场定价", "policy-probabilities", "policy", options={"mode": "absolute", "normalize": False, "segment_order": ["加息", "维持", "降息"]}, title="FOMC 行动概率", subtitle=f"市场快照：{meta.get('market_as_of') or '—'}，单位 %", caption="同一会议全部兄弟市场归一化；市场定价不是联储承诺。", optional=True),
        component("scenario-comparison", "bar_chart", "比较预测期末核心指标情景", "scenario-comparison", "scenarios", options={"orientation": "vertical", "zero_baseline": True}, title="预测期末：核心 PCE 与核心 CPI 情景", subtitle="单位 %；情景值不是市场概率", caption=notes.get("scenarios", "情景假设与证伪条件必须同时阅读。"), optional=True),
    ]
    return RenderPlan(components=plan_components, datasets=datasets), {
        "cpi_history_months": len(monthly), "pce_actual_months": len(actual_pce),
        "decelerating_core_components": breadth["decelerating"], "core_breadth_components": breadth["total"],
        "latest_core_pce_target_gap_pp": round(latest_gap, 2), "speech_evidence_count": len(evidence.get("speakers") or []),
    }


def build_job(args) -> RenderJob:
    evidence = json.loads(Path(args.evidence).read_text(encoding="utf-8"))
    if args.fresh_inflation:
        fresh = json.loads(Path(args.fresh_inflation).read_text(encoding="utf-8"))
        old_month = evidence["meta"]["cpi_actual_through"]
        new_month = fresh.get("latest_official_month")
        if old_month and new_month and old_month < new_month:
            raise ValueError(f"stale evidence: report CPI={old_month}, fresh collector={new_month}")
    plan, diagnostics = build_plan(evidence)
    contract = SectionContract(version="us-cpi-pce-fed-intent/2.0.0", sections=[
        SectionSpec("hero", ("核心判断",)), SectionSpec("history", ("十二个月趋势与拐点",)),
        SectionSpec("pce_target", ("以 2% PCE 为目标",)), SectionSpec("marginal", ("边际变化一",)),
        SectionSpec("rotation", ("边际变化二",)), SectionSpec("drivers", ("细分指标原因",)),
        SectionSpec("forecast", ("未来三个月边际预测",)), SectionSpec("speakers", ("联储人员最新发言与意图推导",)),
        SectionSpec("policy", ("联储利率路径",)), SectionSpec("scenarios", ("情景分析与验证指标",)),
        SectionSpec("sources", ("数据口径与来源",)),
    ])
    builder = HtmlReportBuilder(
        title=args.title or "美国通胀与联储政策：12 个月边际变化、2% PCE 目标与政策意图",
        theme=args.theme,
        meta_text=f"CPI {evidence['meta']['cpi_actual_through']}｜PCE {evidence['meta']['pce_actual_through']}｜actual / nowcast / model scenario",
        contract=contract,
        extra_css="""
@media (max-width: 780px) {
  .rc-metric-grid, .rc-card-grid { grid-template-columns: repeat(2, minmax(0, 1fr)) !important; }
  .report-figure .rf-card { padding: 14px 10px 10px; }
}
@media (max-width: 460px) {
  .rc-metric-grid, .rc-card-grid { grid-template-columns: 1fr !important; }
}
""",
    )
    applied = builder.add_render_plan(plan)
    output = Path(args.output) if args.output else Path(args.input).with_suffix(".html")
    return RenderJob(
        markdown_text=Path(args.input).read_text(encoding="utf-8"), builder=builder, output_path=output,
        summary={**diagnostics, "components": len(applied["rendered"]), "omitted": applied["omitted"], "contract": contract.version},
    )


if __name__ == "__main__":
    raise SystemExit(render_report(description="Render standalone US inflation/Fed analysis.", build_job=build_job, add_arguments=add_arguments))

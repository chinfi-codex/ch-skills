"""News watchboard/history adapters for the shared component RenderPlan.

All framework interpretation stays in ``ai_axis_charts`` / ``geo_path_board``.
This module only projects their normalized judgements into named datasets and
component choices; it does not create news conclusions or render raw HTML.
"""

from __future__ import annotations

import html
from datetime import date
from typing import Any, Dict, List, Optional, Sequence, Tuple

import ai_axis_charts as axis
import geo_path_board as geo


def component(component_id: str, component_type: str, purpose: str, dataset: str,
              section: str, *, legacy_titles: Sequence[str] = (), placement: str = "section_end",
              match: str = "first", options: Optional[Dict[str, Any]] = None,
              title: str = "", subtitle: str = "", caption: str = "") -> Dict[str, Any]:
    return {
        "id": component_id,
        "type": component_type,
        "purpose": purpose,
        "dataset": dataset,
        "encoding": {},
        "options": options or {},
        "anchor": {
            "section": section,
            "placement": placement,
            "match": match,
            "legacy_titles": list(legacy_titles),
        },
        "engine": "auto",
        "empty_policy": "error",
        "on_missing_anchor": "error",
        "title": title,
        "subtitle": subtitle,
        "caption": caption,
    }


def markdown_components(pill_rules: Sequence[Tuple[str, str]]) -> List[Dict[str, Any]]:
    result = [component(
        "news-summary-hero", "summary_hero", "把全页一句话结论放在阅读起点",
        "markdown", "hero", legacy_titles=("一句话结论",),
        options={"heading_prefix": "一句话结论", "stop_mode": "section"},
    )]
    if pill_rules:
        result.append(component(
            "news-status-badges", "status_badge", "区分报告中的分类与状态标签",
            "markdown", "hero", legacy_titles=("一句话结论",),
            options={"rules": [list(rule) for rule in pill_rules]},
        ))
    return result


def key_events_component() -> Dict[str, Any]:
    return component(
        "geo-key-events", "card_grid", "把今日边际变化整理为可扫描的事件卡",
        "markdown", "overview", legacy_titles=("战况速览",),
        options={"source": "ordered_list", "section": "overview", "heading_prefix": "今日边际变化"},
    )


def probability_component(payload: Dict[str, Any]) -> Dict[str, Any]:
    probabilities = payload.get("probabilities") or {}
    current = str(payload.get("path") or "")
    rows = []
    for item in payload.get("labels") or []:
        key = str(item.get("key") or "")
        if key not in probabilities:
            continue
        rows.append({
            "id": key,
            "label": f"{key} {str(item.get('label') or key).split(' ', 1)[-1]}",
            "value": probabilities[key],
            "active": key == current,
        })
    return component(
        "profile-probabilities", "ranked_bar", "比较各路径概率并标出当前路径",
        "news-probabilities", "hero", legacy_titles=("一句话结论",),
        options={"rank_by": "input", "active_key": current, "value_suffix": "%"},
        title="路径概率", subtitle=f"当前路径 {current}" if current else "",
    ), {"news-probabilities": {"rows": rows}}


def _previous(series: Sequence[Tuple[str, Dict[str, float]]], report_day: Optional[str]):
    previous = None
    for day, row in series:
        if report_day and day < report_day:
            previous = (day, row)
    if previous is None and len(series) >= 2 and series[-1][0] != report_day:
        previous = series[-1]
    return previous


def _history_points(series: Sequence[Tuple[str, Dict[str, float]]], key: str) -> List[Dict[str, Any]]:
    return [{"x": day, "y": row[key]} for day, row in series if key in row][-geo._SPARK_DAYS:]


def geo_components(watchboard: Dict[str, Any], history: Sequence[Tuple[str, dict]],
                   labels: Sequence[Tuple[str, str]], report_day: Optional[str]
                   ) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    components: List[Dict[str, Any]] = []
    datasets: Dict[str, Any] = {}
    keys = [key for key, _label in labels]
    today = geo._probs_of(watchboard, keys) or {}
    series = geo._prob_series(history, keys, report_day, today)
    frame = watchboard.get("frame") if isinstance(watchboard.get("frame"), dict) else {}
    current_path = str(frame.get("path") or "")

    if today:
        previous = _previous(series, report_day)
        rows = []
        for key, label in labels:
            if key not in today:
                continue
            previous_row = previous[1] if previous else {}
            delta = today[key] - previous_row[key] if key in previous_row else None
            rows.append({
                "id": key,
                "label": label.split(" ", 1)[-1] if " " in label else label,
                "value": today[key],
                "color": "var(--orange)" if key == "W2" else geo.PATH_COLORS.get(key, "var(--accent)"),
                "active": key == current_path,
                "badges": [key] + (["当前路径"] if key == current_path else []),
                "progress": {"value": today[key], "domain": [0, 100]},
                "delta": {"value": delta, "unit": "pp", "baseline_date": previous[0] if previous else None},
                "history": _history_points(series, key),
            })
        previous_day = previous[0] if previous else None
        caption = (
            f"隔日变动单位为百分点（基准 {html.escape(previous_day)}）；右端走势为近 "
            f"{min(len(series), geo._SPARK_DAYS)} 期概率轨迹。概率来自当日 watchboard 研判口径，非市场定价。"
            if previous_day else
            "无上一期可比，本板只画当日快照；概率来自当日 watchboard 研判口径，非市场定价。"
        )
        components.append(component(
            "geo-path-board", "metric_row_board", "比较战争路径概率及其跨日变化",
            "geo-path-rows", "hero", legacy_titles=("一句话结论",),
            options={"value_suffix": "%", "progress": {"domain": [0, 100]}},
            title="路径分支 · 战争轨迹概率",
            subtitle=(f"当前路径 {current_path} · " if current_path else "")
                     + (f"隔日基准 {previous_day}" if previous_day else "无隔日基准"),
            caption=caption,
        ))
        datasets["geo-path-rows"] = {"rows": rows}

    rung_rows = []
    rung_previous_days = []
    for key, name, badge, color in geo._RUNG_DEFS:
        current = geo._frame_value(watchboard, key)
        if current is None:
            continue
        rung_series = geo._rung_series(history, key, report_day, current)
        previous = None
        for day, value in rung_series:
            if report_day and day < report_day:
                previous = (day, value)
        if previous is None and len(rung_series) >= 2 and rung_series[-1][0] != report_day:
            previous = rung_series[-1]
        if previous:
            rung_previous_days.append(previous[0])
        rung_rows.append({
            "id": key,
            "label": name,
            "badges": [badge],
            "value": current,
            "color": "var(--orange)" if key == "econ_war_rung" else color,
            "progress": {"value": current, "domain": [0, 10], "ticks": list(range(11))},
            "delta": {"value": current - previous[1] if previous else None,
                      "unit": "档", "baseline_date": previous[0] if previous else None},
            "history": [{"x": day, "y": value} for day, value in rung_series][-geo._SPARK_DAYS:],
        })
    if rung_rows:
        previous_day = max(rung_previous_days) if rung_previous_days else None
        components.append(component(
            "geo-rung-board", "metric_row_board", "对照军事与经济战升级阶梯",
            "geo-rung-rows", "hero", legacy_titles=("一句话结论",),
            options={"value_suffix": "/10", "progress": {"domain": [0, 10], "ticks": list(range(11))}},
            title="升级阶梯 · 烈度读数",
            subtitle="军事与经济战两条阶梯并列 · " + (f"隔日基准 {previous_day}" if previous_day else "无隔日基准"),
            caption=(f"阶梯读数 1–10 档，隔日变动为档位差（基准 {html.escape(previous_day)}）；右端走势为近 16 期档位轨迹。"
                     if previous_day else "阶梯读数 1–10 档；无上一期可比，本板只画当日快照。"),
        ))
        datasets["geo-rung-rows"] = {"rows": rung_rows}

    events = _geo_events(watchboard, report_day)
    if events:
        categories = {item["category"]: item["color"] for item in events}
        days = sorted({item["date"] for item in events} | ({report_day} if report_day else set()))
        components.append(component(
            "geo-event-timeline", "event_timeline", "按日期比较关键节点及其影响渠道",
            "geo-events", "primary", legacy_titles=("主战线",), placement="before",
            options={"category_map": categories, "report_date": report_day or "", "lane_collision": "stack"},
            title="关键时间节点",
            subtitle=f"窗口 {days[0]} → {days[-1]} · {len(events)} 个节点",
            caption=f"节点来自当日 watchboard next_nodes（{len(events)} 个），距今按报告日 "
                    f"{html.escape(report_day) if report_day else '当日'} 计；节点保留完整影响路径说明。",
        ))
        datasets["geo-events"] = {"events": events}
    return components, datasets


def _geo_events(watchboard: Dict[str, Any], report_day: Optional[str]) -> List[Dict[str, Any]]:
    raw = watchboard.get("next_nodes")
    if not isinstance(raw, list):
        return []
    try:
        day0 = date.fromisoformat(str(report_day)) if report_day else None
    except ValueError:
        day0 = None
    events = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "").strip()
        date_text = str(item.get("date") or "").strip()[:10]
        affects = str(item.get("affects") or "").strip()
        if not name or not date_text:
            continue
        try:
            node_day = date.fromisoformat(date_text)
        except ValueError:
            continue
        color, category = geo._node_category(name, affects)
        days = (node_day - day0).days if day0 else None
        events.append({
            "date": date_text,
            "title": name,
            "category": category,
            "description": f"影响：{affects}" if affects else "",
            "color": color,
            "days": days,
            "date_line": date_text[5:] + (" · 今日" if days == 0 else f" · {days:+d}d" if days is not None else ""),
        })
    events.sort(key=lambda item: (item["date"], item["title"]))
    return events


def ai_components(watchboard: Dict[str, Any], history: Sequence[Tuple[str, dict]]
                  ) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    frame = watchboard.get("frame") if isinstance(watchboard.get("frame"), dict) else {}
    vectors, forms = axis.parse_vectors(frame), axis.parse_forms(frame)
    if not vectors and not forms:
        return [], {}
    objects = axis.parse_objects(watchboard)
    history = list(history)
    series = axis.stage_series(history) if len(history) >= 2 else {"vectors": {}, "forms": {}, "names": {}}
    moves = _axis_moves(vectors, series, history)
    components: List[Dict[str, Any]] = []
    datasets: Dict[str, Any] = {}

    map_data = _axis_map_data(watchboard, vectors, forms, objects, moves)
    datasets["ai-position-map"] = map_data
    window = len(history)
    if moves:
        caption = f"{window} 天窗口内档位位移 {len(moves)} 次：" + "、".join(
            f"{move['name']} {move['date']}" for move in moves[:3]
        ) + "。"
    elif window >= 2:
        caption = f"{window} 天窗口内档位一次都没动——今天是证据积累日，不是地图移动日。"
    else:
        caption = "无历史可比，本图只画当日快照。"
    if objects:
        caption += f" 星与圆点是今天定级的 {len(objects)} 个对象，落在它推动的矢量 × 形态那一格。"
    components.append(component(
        "ai-ordinal-position", "ordinal_position_map", "同时观察能力成熟度、渗透度与今日对象位置",
        "ai-position-map", "hero", legacy_titles=("一句话结论",),
        options={"unlinked_lane": True},
        title="双轴定位图 · 能力成熟度 × 渗透度",
        subtitle=f"{watchboard.get('as_of') or ''} · 纵轴档位 + 毕业三条完成度，横轴档位 + 五追问命中数".strip(" ·"),
        caption=caption,
    ))

    if series["vectors"] or series["forms"]:
        matrix, promotions, dropped = _axis_matrix_data(history, series)
        datasets["ai-state-matrix"] = matrix
        caption = f"每格一天，颜色是当天的档位。{window} 天里合计 {promotions} 次档位变化。"
        if dropped:
            caption += f"另有 {dropped} 项没结算就从 frame 里消失了，回去把 watchboard 补干净。"
        components.append(component(
            "ai-stage-matrix", "state_matrix", "比较矢量和形态在窗口内的档位迁移与消失",
            "ai-state-matrix", "tracking", legacy_titles=("待跟踪",), placement="before", match="last",
            options={"align_by": "id", "dropped_entities": "flag", "show_transition_count": True},
            title=f"{window} 天档位迁移带",
            subtitle=f"{history[0][0]} ~ {history[-1][0]} · 按 canonical id 对齐，全部取自 report_state",
            caption=caption,
        ))
    return components, datasets


def _axis_moves(vectors: List[dict], series: Dict[str, Any], history: Sequence[Tuple[str, dict]]) -> List[dict]:
    moves = []
    for vector in vectors:
        past = series["vectors"].get(vector["id"])
        held = axis.days_at_stage(past)
        if not held:
            continue
        vector["days_label"] = f"{'≥' if held[1] else ''}{held[0]} 天"
        if not held[1] and held[0] < len(past):
            prior_stage = past[len(past) - held[0] - 1]
            if isinstance(prior_stage, int) and prior_stage != vector["stage"]:
                moves.append({
                    "id": vector["id"], "name": vector["name"],
                    "from_stage": prior_stage, "from_score": prior_stage + 0.5,
                    "date": history[len(past) - held[0]][0][5:],
                })
    return moves


def _axis_map_data(watchboard: Dict[str, Any], vectors: List[dict], forms: List[dict],
                   objects: List[dict], moves: List[dict]) -> Dict[str, Any]:
    links = axis._link_map(vectors, forms)
    form_scores = {form["id"]: axis._score(form["pen"], form["asks"], 5) for form in forms}
    form_by_id = {form["id"]: form for form in forms}
    vector_by_id = {vector["id"]: vector for vector in vectors}
    items = []
    for vector in sorted(vectors, key=lambda item: (-item["stage"], item["id"])):
        linked_scores = [form_scores[fid] for fid in links[vector["id"]] if fid in form_scores]
        items.append({
            **vector,
            "x_score": sum(linked_scores) / len(linked_scores) if linked_scores else None,
            "y_score": axis._score(vector["stage"], vector["grad"], 3),
            "x_stage": form_by_id[links[vector["id"]][0]]["pen"] if links[vector["id"]] else 0,
            "y_stage": vector["stage"],
            "completion": vector["grad"] / 3 if vector["grad"] is not None else None,
            "unlinked": not bool(linked_scores),
        })
    object_rows = []
    for item in objects:
        form = form_by_id.get(item.get("form_id") or "")
        vector = vector_by_id.get(item.get("vector_id") or "")
        object_rows.append({
            **item,
            "x_score": form_scores.get(form["id"]) if form else None,
            "y_score": axis._score(vector["stage"], vector["grad"], 3) if vector else None,
            "x_stage": form["pen"] if form else 0,
            "y_stage": vector["stage"] if vector else 0,
        })
    return {
        "x_axis": {"label": "渗透度 →"},
        "y_axis": {"label": "能力成熟度 ↑"},
        "x_stages": [{"id": index, "label": axis.PEN_NAMES[index]} for index in (1, 2, 3)],
        "y_stages": [{"id": index, "label": axis.STAGE_NAMES[index]} for index in (1, 2, 3)],
        "items": items,
        "forms": [{**form, "score": form_scores[form["id"]],
                   "completion": form["asks"] / 5 if form["asks"] is not None else None} for form in forms],
        "objects": object_rows,
        "moves": moves,
        "as_of": watchboard.get("as_of"),
    }


def _axis_matrix_data(history: Sequence[Tuple[str, dict]], series: Dict[str, Any]):
    dates = [day for day, _payload in history]
    entities = []
    cells = []
    state_map = {
        "1": {"label": "档位 1", "color": "var(--warn)"},
        "2": {"label": "档位 2", "color": "var(--blue)"},
        "3": {"label": "档位 3", "color": "var(--pos)"},
        "gone": {"label": "未结算消失", "color": "var(--neg)"},
    }
    promotions = 0
    dropped = 0
    for kind, store, labels in (
        ("vector", series["vectors"], axis.STAGE_NAMES),
        ("form", series["forms"], axis.PEN_NAMES),
    ):
        ordered = sorted(store.items(), key=lambda pair: (
            -(pair[1][-1] if isinstance(pair[1][-1], int) else 0), pair[0]
        ))
        for object_id, values in ordered:
            name = series["names"].get(object_id, object_id)
            entities.append({"id": object_id, "label": name, "kind": kind})
            previous = None
            for day, value in zip(dates, values):
                if value is None:
                    continue
                state = str(value)
                cells.append({
                    "entity_id": object_id, "date": day, "state": state,
                    "label": "未结算消失" if value == "gone" else labels[value],
                    "color": "var(--neg)" if value == "gone" else axis.STAGE_COLORS.get(value, "var(--ink-4)"),
                })
                if isinstance(previous, int) and isinstance(value, int) and previous != value:
                    promotions += 1
                if value == "gone" and previous != "gone":
                    dropped += 1
                previous = value
    return {"entities": entities, "dates": dates, "cells": cells, "state_map": state_map}, promotions, dropped

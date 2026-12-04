"""Static HTML/SVG composite components for report pages.

Every renderer is a pure projection of ``component`` configuration and the
supplied ``data``.  The module deliberately has no browser runtime, raw-HTML
escape hatch, or domain-evidence loader.  Dynamic text and attribute values are
escaped; generated SVG geometry is derived only from finite numbers.
"""

from __future__ import annotations

import math
import re
from collections.abc import Mapping, Sequence
from typing import Any, Callable

from .component_kit import (
    PALETTE,
    color,
    empty_state,
    empty_tag,
    esc,
    field_name,
    fmt,
    num,
    options_of,
    encoding_of,
    padded_domain,
    points_path,
    rows,
    safe_id,
    scale,
    svg_text,
    tag,
    values_for,
)


__all__ = ["render", "EXAMPLES"]


def _is_sequence(value: Any) -> bool:
    return isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray))


def _list(value: Any) -> list[Any]:
    return list(value) if _is_sequence(value) else []


def _text(value: Any, default: str = "") -> str:
    return default if value is None else str(value)


def _get(row: Mapping[str, Any], name: str, *fallbacks: str) -> Any:
    for key in (name, *fallbacks):
        if key and key in row and row[key] is not None:
            return row[key]
    return None


def _field(component: Mapping[str, Any], role: str, default: str) -> str:
    spec = encoding_of(component).get(role)
    if isinstance(spec, Mapping):
        return _text(spec.get("field") or spec.get("name") or default, default)
    return field_name(component, role, default)


def _number_attr(value: Any) -> str:
    number = num(value)
    if number is None:
        return ""
    return f"{number:.6f}".rstrip("0").rstrip(".") or "0"


def _safe_css_color(value: Any, fallback: str = "var(--accent)") -> str:
    text = _text(value).strip()
    allowed = set(PALETTE) | {
        "var(--blue)", "var(--green)", "var(--red)", "var(--purple)",
        "var(--yellow)", "var(--ink-2)", "var(--ink-4)", "currentColor",
    }
    return text if text in allowed else fallback


def _digits(options: Mapping[str, Any], key: str = "digits", default: int = 2) -> int:
    value = num(options.get(key))
    return default if value is None else max(0, min(6, int(value)))


def _display(value: Any, digits: int = 2, suffix: str = "", signed: bool = False) -> str:
    number = num(value)
    if number is None:
        return _text(value, "—") if value is not None and value != "" else "—"
    prefix = "+" if signed and number > 0 else ""
    return prefix + fmt(number, digits) + suffix


def _dimension(options: Mapping[str, Any], key: str, default: int,
               minimum: int = 160, maximum: int = 2400) -> int:
    value = num(options.get(key))
    return default if value is None else max(minimum, min(maximum, int(value)))


def _flag(value: Any, default: bool = False) -> bool:
    if value is None:
        return default
    if isinstance(value, str):
        return value.strip().lower() not in {"", "0", "false", "no", "off", "none"}
    return bool(value)


def _limited(items: list[Any], options: Mapping[str, Any], *, tail: bool = False,
             alias: str | None = None) -> list[Any]:
    raw = options.get("max_rows", options.get("max_items"))
    if raw is None and alias:
        raw = options.get(alias)
    limit = num(raw)
    if limit is None or limit < 0:
        return items
    count = min(5000, int(limit))
    if count == 0:
        return []
    return items[-count:] if tail else items[:count]


def _root(kind: str, component: Mapping[str, Any], content: str, **extra: Any) -> str:
    options = options_of(component)
    title = component.get("title") or options.get("title")
    subtitle = component.get("subtitle") or options.get("subtitle")
    header = ""
    if title:
        header += tag("h3", esc(title), class_="rc-component-title")
    if subtitle:
        header += tag("p", esc(subtitle), class_="rc-component-subtitle")
    if header:
        header = tag("header", header, class_="rc-component-header")
    raw_id = component.get("id") or options.get("id")
    return tag(
        "section",
        header + content,
        class_=f"rc-component rc-{kind.replace('_', '-')}",
        data_component=kind,
        id=safe_id(raw_id) if raw_id is not None else None,
        **extra,
    )


def _empty(kind: str, component: Mapping[str, Any], reason: str = "暂无可绘制数据") -> str:
    return _root(kind, component, empty_state(reason))


def _svg(content: str, *, width: int, height: int, title: str, class_: str,
         **extra: Any) -> str:
    return tag(
        "svg",
        tag("title", esc(title)) + content,
        class_=class_,
        viewBox=f"0 0 {width} {height}",
        width=width,
        height=height,
        role="img",
        aria_label=title,
        xmlns="http://www.w3.org/2000/svg",
        **extra,
    )


def _legend(items: Sequence[tuple[str, str]]) -> str:
    if not items:
        return ""
    return tag("div", "".join(
        tag("span",
            empty_tag("i", class_="rc-legend-swatch", style=f"background:{css_color}")
            + tag("span", esc(label)),
            class_="rc-legend-item")
        for label, css_color in items
    ), class_="rc-legend")


def _plain(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, Mapping):
        return "；".join(f"{key}: {_plain(item)}" for key, item in value.items())
    if _is_sequence(value):
        return "、".join(_plain(item) for item in value)
    return _text(value)


def _detail_html(value: Any, depth: int = 0) -> str:
    """Render arbitrary detail data without treating any of it as trusted HTML."""
    if depth > 6:
        return esc(value)
    if isinstance(value, Mapping):
        if not value:
            return "—"
        return tag("dl", "".join(
            tag("dt", esc(key)) + tag("dd", _detail_html(item, depth + 1))
            for key, item in value.items()
        ), class_="rc-detail-list")
    if _is_sequence(value):
        if not value:
            return "—"
        return tag("ul", "".join(
            tag("li", _detail_html(item, depth + 1)) for item in value
        ), class_="rc-detail-items")
    if value is None or value == "":
        return "—"
    return esc(value)


def _data_table(headers: Sequence[str], body: Sequence[Sequence[Any]], class_: str = "") -> str:
    head = tag("tr", "".join(tag("th", esc(item), scope="col") for item in headers))
    body_html = "".join(
        tag("tr", "".join(tag("td", esc(cell)) for cell in row))
        for row in body
    )
    return tag("div",
               tag("table", tag("thead", head) + tag("tbody", body_html),
                   class_=f"rc-data-table {class_}".strip()),
               class_="rc-table-scroll")


def _tick_indexes(count: int, maximum: int = 6) -> list[int]:
    if count <= maximum:
        return list(range(count))
    return sorted({round(index * (count - 1) / (maximum - 1)) for index in range(maximum)})


def _path_segments(points: Sequence[tuple[float, float] | None]) -> str:
    segments: list[list[tuple[float, float]]] = []
    current: list[tuple[float, float]] = []
    for point in points:
        if point is None:
            if current:
                segments.append(current)
                current = []
        else:
            current.append(point)
    if current:
        segments.append(current)
    return " ".join(points_path(segment) for segment in segments)


def _sparkline(values: Any, *, width: int = 120, height: int = 32,
               title: str = "趋势", class_: str = "rc-sparkline",
               step: bool = False, css_color: str = "var(--accent)") -> str:
    normalized = []
    for item in _list(values):
        if isinstance(item, Mapping):
            item = _get(item, "y", "value", "close", "v")
        normalized.append(num(item))
    numeric = [value for value in normalized if value is not None]
    if len(numeric) < 2:
        return ""
    lo, hi = padded_domain(numeric)
    left, right, top, bottom = 3.0, width - 3.0, 3.0, height - 3.0
    points: list[tuple[float, float] | None] = []
    for index, value in enumerate(normalized):
        if value is None:
            points.append(None)
            continue
        x = (left + right) / 2 if len(normalized) == 1 else scale(
            (0, len(normalized) - 1), (left, right), index
        )
        points.append((x, scale((lo, hi), (bottom, top), value)))
    if step:
        commands = []
        pen = False
        for point in points:
            if point is None:
                pen = False
                continue
            x, y = point
            if not pen:
                commands.append(f"M{x:.2f} {y:.2f}")
            else:
                commands.extend((f"H{x:.2f}", f"V{y:.2f}"))
            pen = True
        path = " ".join(commands)
    else:
        path = _path_segments(points)
    content = empty_tag("path", d=path, fill="none", stroke=css_color,
                        stroke_width=1.8, class_="rc-sparkline-line")
    last = next(point for point in reversed(points) if point is not None)
    content += empty_tag("circle", cx=f"{last[0]:.2f}", cy=f"{last[1]:.2f}",
                         r=2.4, fill=css_color, class_="rc-sparkline-last")
    return _svg(content, width=width, height=height, title=title, class_=class_)


def _badges(value: Any) -> str:
    items = [value] if isinstance(value, (str, Mapping)) else _list(value)
    result = []
    for item in items:
        if isinstance(item, Mapping):
            label = item.get("label") or item.get("name") or item.get("value")
            tone = safe_id(item.get("tone") or item.get("kind") or "default")
        else:
            label, tone = item, "default"
        if label is None or label == "":
            continue
        result.append(tag("span", esc(label), class_=f"rc-badge rc-badge-{tone}"))
    return tag("span", "".join(result), class_="rc-badges") if result else ""


def _fraction(value: Any, maximum: Any = None) -> float | None:
    number = num(value)
    if number is None:
        return None
    base = num(maximum)
    if base is None or base <= 0:
        base = 1.0 if abs(number) <= 1 else 100.0
    return max(0.0, min(1.0, number / base))


def _progress(value: Any, maximum: Any = None, class_: str = "rc-progress",
              css_color: str = "") -> str:
    fraction = _fraction(value, maximum)
    if fraction is None:
        return ""
    percent = fraction * 100
    return tag("progress", esc(f"{_number_attr(percent)}%"), class_=class_,
               max="100", value=_number_attr(percent), aria_label=f"完成度 {_number_attr(percent)}%",
               style=f"accent-color:{css_color}" if css_color else None)


# --------------------------------------------------------------------------- #
# OHLCV


def _ma_specs(component: Mapping[str, Any], source: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    options = options_of(component)
    encoding = encoding_of(component)
    raw = options.get("ma_periods", options.get("moving_averages", options.get("ma")))
    if raw is None:
        raw = encoding.get("ma") or encoding.get("moving_averages")
    if isinstance(raw, (int, float, str, Mapping)):
        raw = [raw]
    specs: list[dict[str, Any]] = []
    for item in _list(raw):
        if isinstance(item, Mapping):
            field = _text(item.get("field") or item.get("name"))
            period_value = item.get("period") or item.get("window")
            if period_value is None:
                digits = "".join(char for char in field if char.isdigit())
                period_value = digits or None
            period = num(period_value)
            label = _text(item.get("label") or (f"MA{int(period)}" if period else field))
        else:
            field = ""
            if isinstance(item, str) and not item.strip().isdigit() and not item.strip():
                continue
            if isinstance(item, str) and not item.strip().lstrip("-").isdigit():
                field = item
                digits = "".join(char for char in item if char.isdigit())
                period = num(digits)
            else:
                period = num(item)
            if period is None:
                continue
            field = field or _field(component, f"ma{int(period)}", f"ma{int(period)}")
            label = f"MA{int(period)}"
        if period is None or period <= 0 or not field:
            continue
        specs.append({"period": int(period), "field": field, "label": label})
    if not specs and source:
        for key in source[0]:
            lower = key.lower()
            if lower.startswith("ma") and lower[2:].isdigit():
                period = int(lower[2:])
                specs.append({"period": period, "field": key, "label": f"MA{period}"})
    unique: dict[tuple[int, str], dict[str, Any]] = {}
    for spec in specs:
        unique[(spec["period"], spec["field"])] = spec
    return list(unique.values())


def _ohlcv_chart(component: Mapping[str, Any], data: Any) -> str:
    options = options_of(component)
    source = _limited(values_for(data, "rows", "ohlcv", "items", "data"), options,
                      tail=True, alias="max_points")
    date_field = _field(component, "date", "date")
    open_field = _field(component, "open", "open")
    high_field = _field(component, "high", "high")
    low_field = _field(component, "low", "low")
    close_field = _field(component, "close", "close")
    amount_field = _field(component, "amount", "amount")
    prepared = []
    for row in source:
        values = [num(_get(row, field)) for field in (open_field, high_field, low_field, close_field)]
        if any(value is None for value in values):
            continue
        amount = num(_get(row, amount_field, "volume", "turnover"))
        prepared.append({
            "row": row,
            "date": _text(_get(row, date_field, "trade_date", "day", "asof")),
            "open": values[0], "high": values[1], "low": values[2], "close": values[3],
            "amount": amount,
        })
    if not prepared:
        return _empty("ohlcv_chart", component)

    ma_specs = _ma_specs(component, [item["row"] for item in prepared])
    closes = [item["close"] for item in prepared]
    for spec in ma_specs:
        period = spec["period"]
        series: list[float | None] = []
        for index, item in enumerate(prepared):
            supplied = num(_get(item["row"], spec["field"]))
            if supplied is not None:
                series.append(supplied)
            elif index + 1 >= period:
                window = closes[index + 1 - period:index + 1]
                series.append(sum(window) / period)
            else:
                series.append(None)
        spec["values"] = series

    show_amount = _flag(options.get("show_amount"), True) and any(
        item["amount"] is not None for item in prepared
    )
    width = _dimension(options, "width", 960, 320)
    height = _dimension(options, "height", 440 if show_amount else 340, 240)
    left, right, top, bottom = 66.0, width - 22.0, 30.0, height - 42.0
    amount_height = 72.0 if show_amount else 0.0
    price_bottom = bottom - amount_height - (20.0 if show_amount else 0.0)
    plot_width, plot_height = right - left, price_bottom - top
    price_values = [item[key] for item in prepared for key in ("high", "low")]
    price_values.extend(value for spec in ma_specs for value in spec["values"] if value is not None)
    domain = padded_domain(price_values)
    digits = _digits(options, "price_digits", _digits(options))
    slot = plot_width / len(prepared)
    body_width = max(2.0, min(18.0, slot * 0.62))
    xs = [left + slot * (index + 0.5) for index in range(len(prepared))]
    color_semantics = _text(
        component.get("color_semantics") or options.get("color_semantics") or "semantic"
    ).strip().lower()
    # Theme variables carry the actual colours; the component only chooses the
    # market's direction convention.  CN is red-up/green-down, US the reverse.
    up_color = "var(--neg)" if color_semantics == "cn_market" else "var(--pos)"
    down_color = "var(--pos)" if color_semantics == "cn_market" else "var(--neg)"

    content = []
    for index in range(5):
        value = domain[0] + (domain[1] - domain[0]) * index / 4
        y = scale(domain, (price_bottom, top), value)
        content.append(empty_tag("line", x1=left, x2=right, y1=f"{y:.2f}", y2=f"{y:.2f}",
                                 stroke="var(--line-2)", class_="rc-grid-line"))
        content.append(svg_text(left - 8, y + 4, fmt(value, digits), anchor="end"))
    for index in _tick_indexes(len(prepared)):
        content.append(svg_text(xs[index], height - 16, prepared[index]["date"], anchor="middle"))

    for index, item in enumerate(prepared):
        x = xs[index]
        high_y = scale(domain, (price_bottom, top), item["high"])
        low_y = scale(domain, (price_bottom, top), item["low"])
        open_y = scale(domain, (price_bottom, top), item["open"])
        close_y = scale(domain, (price_bottom, top), item["close"])
        rising = item["close"] >= item["open"]
        css_color = up_color if rising else down_color
        y = min(open_y, close_y)
        body_height = max(1.0, abs(close_y - open_y))
        title = (f"{item['date']}  开 {_display(item['open'], digits)}  高 {_display(item['high'], digits)}  "
                 f"低 {_display(item['low'], digits)}  收 {_display(item['close'], digits)}")
        candle = empty_tag("line", x1=f"{x:.2f}", x2=f"{x:.2f}", y1=f"{high_y:.2f}",
                           y2=f"{low_y:.2f}", stroke=css_color, stroke_width=1.2,
                           class_="rc-candle-wick")
        candle += empty_tag("rect", x=f"{x - body_width / 2:.2f}", y=f"{y:.2f}",
                            width=f"{body_width:.2f}", height=f"{body_height:.2f}",
                            fill=css_color if rising else "var(--card)", stroke=css_color,
                            class_="rc-candle-body")
        candle += tag("title", esc(title))
        content.append(tag("g", candle, class_="rc-candle", data_date=item["date"],
                           data_open=_number_attr(item["open"]), data_high=_number_attr(item["high"]),
                           data_low=_number_attr(item["low"]), data_close=_number_attr(item["close"]),
                           data_direction="up" if rising else "down"))

    legend_items: list[tuple[str, str]] = []
    for ma_index, spec in enumerate(ma_specs):
        points = [
            None if value is None else (xs[index], scale(domain, (price_bottom, top), value))
            for index, value in enumerate(spec["values"])
        ]
        path = _path_segments(points)
        if path:
            content.append(empty_tag("path", d=path, fill="none", stroke=color(ma_index),
                                     stroke_width=1.5, class_="rc-ma-line",
                                     data_ma_period=spec["period"]))
            legend_items.append((spec["label"], color(ma_index)))

    if show_amount:
        amount_top = price_bottom + 20.0
        amounts = [item["amount"] for item in prepared if item["amount"] is not None]
        amount_domain = padded_domain(amounts, include_zero=True, positive=min(amounts) >= 0)
        zero_y = scale(amount_domain, (bottom, amount_top), 0.0)
        content.append(empty_tag("line", x1=left, x2=right, y1=f"{zero_y:.2f}", y2=f"{zero_y:.2f}",
                                 stroke="var(--line-1)"))
        amount_label = _text(options.get("amount_label") or ("成交额" if amount_field != "volume" else "成交量"))
        content.append(svg_text(left - 8, amount_top + 4, amount_label, anchor="end"))
        for index, item in enumerate(prepared):
            value = item["amount"]
            if value is None:
                continue
            value_y = scale(amount_domain, (bottom, amount_top), value)
            content.append(empty_tag(
                "rect", x=f"{xs[index] - body_width / 2:.2f}", y=f"{min(value_y, zero_y):.2f}",
                width=f"{body_width:.2f}", height=f"{max(1.0, abs(zero_y - value_y)):.2f}",
                fill="var(--cyan)", opacity=0.5, class_="rc-amount-bar",
                data_date=item["date"], data_amount=_number_attr(value),
            ))

    events = []
    if isinstance(data, Mapping):
        events.extend(values_for(data, "events"))
    events.extend(row for row in _list(options.get("events")) if isinstance(row, Mapping))
    event_date_field = _field(component, "event_date", "date")
    event_label_field = _field(component, "event_label", "label")
    for item in prepared:
        row = item["row"]
        embedded = row.get("events")
        if _is_sequence(embedded):
            for event in embedded:
                if isinstance(event, Mapping):
                    events.append({event_date_field: item["date"], **event})
                else:
                    events.append({event_date_field: item["date"], event_label_field: event})
        elif row.get("event") is not None:
            events.append({event_date_field: item["date"], event_label_field: row["event"]})
    x_by_date = {item["date"]: xs[index] for index, item in enumerate(prepared)}
    event_list = []
    for event_index, event in enumerate(events):
        date = _text(_get(event, event_date_field, "event_date", "value", "asof", "day"))
        label = _text(_get(event, event_label_field, "title", "name", "event"), "事件")
        event_list.append(tag("li", tag("time", esc(date), datetime=date) + tag("span", esc(label))))
        if date not in x_by_date:
            continue
        x = x_by_date[date]
        marker_y = top - 7 + (event_index % 3) * 7
        marker = empty_tag("line", x1=f"{x:.2f}", x2=f"{x:.2f}", y1=f"{top:.2f}",
                           y2=f"{price_bottom:.2f}", stroke="var(--orange)", stroke_dasharray="3 3")
        marker += empty_tag("path", d=(f"M{x:.2f} {marker_y:.2f} L{x - 4:.2f} {marker_y - 7:.2f} "
                                       f"L{x + 4:.2f} {marker_y - 7:.2f} Z"), fill="var(--orange)")
        marker += tag("title", esc(f"{date} {label}"))
        content.append(tag("g", marker, class_="rc-ohlcv-event", data_event_date=date,
                           data_overlay_id=_text(event.get("overlay_id")) or None))

    chart_title = _text(options.get("aria_label") or component.get("title") or "OHLCV 图表")
    svg = _svg("".join(content), width=width, height=height, title=chart_title,
               class_="rc-ohlcv-svg", data_amount_visible="true" if show_amount else "false")
    events_html = tag("ul", "".join(event_list), class_="rc-event-list") if event_list else ""
    details_html = ""
    if _flag(options.get("show_details")):
        body = [[item["date"], _display(item["open"], digits), _display(item["high"], digits),
                 _display(item["low"], digits), _display(item["close"], digits),
                 _display(item["amount"], _digits(options, "amount_digits", 0))]
                for item in prepared]
        details_html = tag("details", tag("summary", "OHLCV 数据") + _data_table(
            ["日期", "开", "高", "低", "收", amount_label if show_amount else "量/额"], body),
            class_="rc-ohlcv-details", open="open" if _flag(options.get("details_open"), True) else None)
    return _root("ohlcv_chart", component, svg + _legend(legend_items) + events_html + details_html)


# --------------------------------------------------------------------------- #
# Metric row board


def _metric_row_board(component: Mapping[str, Any], data: Any) -> str:
    options = options_of(component)
    source = _limited(values_for(data, "rows", "metrics", "items"), options)
    if not source:
        return _empty("metric_row_board", component)
    label_field = _field(component, "label", "label")
    value_field = _field(component, "value", "value")
    progress_field = _field(component, "progress", "progress")
    delta_field = _field(component, "delta", "delta")
    sparkline_field = _field(component, "sparkline", "sparkline")
    badges_field = _field(component, "badges", "badges")
    value_digits = _digits(options, "value_digits", _digits(options))
    delta_digits = _digits(options, "delta_digits", _digits(options))
    global_progress = options.get("progress") if isinstance(options.get("progress"), Mapping) else {}
    progress_values = [
        num(_get(row_value, "value", "current")) if isinstance(row_value, Mapping) else num(row_value)
        for row_value in (_get(row, progress_field, "completion") for row in source)
    ]
    configured_max = num(options.get("progress_max"))
    if configured_max is None:
        configured_max = num(_get(global_progress, "max", "maximum"))
    progress_max = configured_max if configured_max and configured_max > 0 else (
        100.0 if any(value is not None and abs(value) > 1 for value in progress_values) else 1.0
    )
    rendered = []
    for index, row in enumerate(source):
        label = _text(_get(row, label_field, "name", "title", "id"), f"指标 {index + 1}")
        raw_value = _get(row, value_field, "reading", "current")
        unit = _text(_get(row, _field(component, "unit", "unit"), "suffix")
                     or options.get("value_suffix") or "")
        value_html = tag("strong", esc(_display(raw_value, value_digits, unit)), class_="rc-metric-value")
        secondary = []
        raw_delta = _get(row, delta_field, "change")
        if _flag(options.get("show_delta"), True) and raw_delta is not None:
            delta_spec = raw_delta if isinstance(raw_delta, Mapping) else {}
            delta_value = _get(delta_spec, "value", "delta") if delta_spec else raw_delta
            delta_suffix = _text(_get(delta_spec, "unit", "suffix") if delta_spec else None) or _text(
                _get(row, "delta_unit") or options.get("delta_suffix") or ""
            )
            delta_number = num(delta_value)
            delta_class = "rc-delta-flat" if delta_number is None or delta_number == 0 else (
                "rc-delta-pos" if delta_number > 0 else "rc-delta-neg"
            )
            baseline = _get(delta_spec, "baseline_date", "date") if delta_spec else None
            secondary.append(tag("span", esc(_display(delta_value, delta_digits, delta_suffix, signed=True)),
                                 class_=f"rc-metric-delta {delta_class}",
                                 title=f"较 {baseline}" if baseline else None))
        raw_progress = _get(row, progress_field, "completion")
        row_progress_fill = ""
        if _flag(options.get("show_progress"), True):
            progress_spec = dict(global_progress)
            if isinstance(raw_progress, Mapping):
                progress_spec.update(raw_progress)
            progress_value = (
                _get(progress_spec, "value", "current")
                if isinstance(raw_progress, Mapping) or raw_progress is None else raw_progress
            )
            domain_values = _list(progress_spec.get("domain"))
            minimum = num(domain_values[0]) if len(domain_values) >= 2 else 0.0
            maximum = num(domain_values[-1]) if len(domain_values) >= 2 else progress_max
            if minimum is None:
                minimum = 0.0
            if maximum is None or maximum <= minimum:
                minimum, maximum = 0.0, progress_max
            progress_number = num(progress_value)
            fraction = None if progress_number is None else max(
                0.0, min(1.0, (progress_number - minimum) / (maximum - minimum))
            )
            row_color = _safe_css_color(_get(row, "color"), color(index))
            progress_html = ""
            ticks_html = ""
            if fraction is not None:
                percent = fraction * 100
                row_progress_fill = tag(
                    "span", "", class_="rc-metric-row-progress", aria_hidden="true",
                    data_progress=_number_attr(progress_number),
                    style=(f"position:absolute;inset:0 auto 0 0;width:{_number_attr(percent)}%;"
                           f"background:{row_color};opacity:.12;pointer-events:none;z-index:0"),
                )
                progress_html = _progress(percent, 100, "rc-metric-progress", row_color)
                raw_ticks = progress_spec.get("ticks", options.get("ticks"))
                tick_marks = []
                for tick in _list(raw_ticks):
                    tick_number = num(tick)
                    if tick_number is None or not minimum <= tick_number <= maximum:
                        continue
                    tick_percent = (tick_number - minimum) / (maximum - minimum) * 100
                    tick_marks.append(tag(
                        "span", esc(fmt(tick_number, _digits(options, "tick_digits", 0))),
                        class_="rc-metric-tick", data_tick=_number_attr(tick_number),
                        style=(f"position:absolute;left:{_number_attr(tick_percent)}%;"
                               "transform:translateX(-50%);font-size:9px;color:var(--ink-4)"),
                    ))
                if tick_marks:
                    ticks_html = tag(
                        "span", "".join(tick_marks), class_="rc-metric-ticks", aria_hidden="true",
                        style="position:absolute;left:0;right:0;top:10px;height:14px",
                    )
            if progress_html:
                secondary.append(tag(
                    "span", progress_html + ticks_html, class_="rc-metric-progress-scale",
                    style="position:relative;display:inline-block;min-width:120px;height:28px;flex:1 1 140px",
                ))
            elif progress_value is not None:
                secondary.append(tag("span", esc(progress_value), class_="rc-metric-progress-text"))
        if _flag(options.get("show_sparkline"), True):
            spark = _sparkline(_get(row, sparkline_field, "trend", "history"),
                               width=_dimension(options, "sparkline_width", 120, 40, 600),
                               height=_dimension(options, "sparkline_height", 34, 20, 300),
                               title=f"{label} 趋势", css_color=_safe_css_color(_get(row, "color"), color(index)))
            if spark:
                secondary.append(spark)
        if _flag(options.get("show_badges"), True):
            badges = _badges(_get(row, badges_field, "tags"))
            if badges:
                secondary.append(badges)
        rendered.append(tag(
            "article",
            row_progress_fill
            + tag("div", tag("span", esc(label), class_="rc-metric-label") + value_html,
                  class_="rc-metric-main", style="position:relative;z-index:1")
            + tag("div", "".join(secondary), class_="rc-metric-secondary",
                  style="position:relative;z-index:1"),
            class_="rc-metric-row" + (" is-active" if row.get("active") else ""),
            data_metric_id=safe_id(_get(row, "id") or label),
            style=(f"--row-color:{_safe_css_color(_get(row, 'color'), color(index))};"
                   "position:relative;overflow:hidden;isolation:isolate"),
        ))
    return _root("metric_row_board", component, tag("div", "".join(rendered), class_="rc-metric-board"))


# --------------------------------------------------------------------------- #
# Valuation bands


def _band_specs(component: Mapping[str, Any], source: Sequence[Mapping[str, Any]]) -> list[dict[str, str]]:
    options = options_of(component)
    encoding = encoding_of(component)
    raw = encoding.get("bands", options.get("bands", options.get("band_fields")))
    labels = options.get("band_labels") if isinstance(options.get("band_labels"), Mapping) else {}
    items: list[Any]
    if isinstance(raw, Mapping):
        if raw.get("field"):
            items = [raw]
        else:
            items = [{"field": key, "label": value} for key, value in raw.items()]
    elif isinstance(raw, str):
        items = [item.strip() for item in raw.split(",") if item.strip()]
    else:
        items = _list(raw)
    if not items and source:
        common = {"low", "high", "lower", "upper", "median"}
        items = [key for key in source[0] if key.lower().startswith("band") or key.lower() in common]
    specs = []
    for item in items:
        if isinstance(item, Mapping):
            field = _text(item.get("field") or item.get("name"))
            label = _text(item.get("label") or labels.get(field) or field)
        else:
            field = _text(item)
            label = _text(labels.get(field) or field)
        if field:
            specs.append({"field": field, "label": label})
    return specs


def _registry_valuation(component: Mapping[str, Any], data: Any) -> dict[str, Any] | None:
    """Normalize metric/series/windows without discarding the compact row form."""
    if not isinstance(data, Mapping) or "metric" not in data:
        return None
    options = options_of(component)
    raw_metric = data.get("metric")
    metric = raw_metric if isinstance(raw_metric, Mapping) else {}
    metric_key = _text(
        _get(metric, "key", "field", "metric", "id", "name")
        if metric else raw_metric, "value"
    )
    metric_label = _text(
        _get(metric, "label", "display_name", "name") if metric else None,
        metric_key,
    )
    date_field = _field(component, "date", "trade_date")
    value_field = _field(component, "value", metric_key)

    raw_windows = data.get("windows")
    if not isinstance(raw_windows, Mapping):
        raw_windows = metric.get("windows") if isinstance(metric.get("windows"), Mapping) else {}
    level_names = ("min", "p25", "median", "p75", "max")

    def has_levels(value: Any) -> bool:
        return isinstance(value, Mapping) and any(num(value.get(key)) is not None for key in level_names)

    if any(key in raw_windows for key in (*level_names, "current_percentile", "sample_size")):
        candidates = [(_text(data.get("window") or "history"), raw_windows)]
    else:
        candidates = [(_text(key), value) for key, value in raw_windows.items() if isinstance(value, Mapping)]
    window_label, stats = "", {}
    for preferred in ("5y", "3y", "1y"):
        match = next(((key, value) for key, value in candidates
                      if key.lower() == preferred and has_levels(value)), None)
        if match is not None:
            window_label, stats = match
            break
    if not stats:
        window_label, stats = next(
            ((key, value) for key, value in candidates if has_levels(value)), ("", {})
        )

    current_raw = _get(metric, "current", "value") if metric else None
    if current_raw is None:
        current_raw = data.get("current")
    current_option = options.get("current")
    if current_raw is None:
        current_raw = _get(current_option, "value", "current") if isinstance(current_option, Mapping) else current_option
    current = num(current_raw)
    current_date = _text(
        (_get(metric, "date", "asof", "trade_date") if metric else None)
        or (_get(current_option, "date", "asof") if isinstance(current_option, Mapping) else None)
        or data.get("latest_trade_date") or data.get("asof")
    )

    raw_series = data.get("series")
    if isinstance(raw_series, Mapping):
        nested = next((raw_series.get(key) for key in ("points", "rows", "items")
                       if _is_sequence(raw_series.get(key))), None)
        raw_series = nested if nested is not None else raw_series.get(metric_key)
    source = []
    for index, row in enumerate(rows(raw_series)):
        normalized = {
            "date": _text(_get(row, date_field, "date", "trade_date", "day", "asof", "x"), str(index + 1)),
            "value": num(_get(row, value_field, metric_key, "value", "price", "close", "y")),
        }
        for key in level_names:
            normalized[key] = num(stats.get(key))
        source.append(normalized)
    source = _limited(source, options, tail=True, alias="max_points")
    if current is None:
        current = next((item["value"] for item in reversed(source) if item["value"] is not None), None)
    if not source and current is not None:
        source = [{"date": current_date or "当前", "value": None,
                   **{key: num(stats.get(key)) for key in level_names}}]
    specs = [
        {"field": key, "label": label}
        for key, label in (("max", "上限"), ("p75", "P75"), ("median", "中位"),
                           ("p25", "P25"), ("min", "下限"))
        if num(stats.get(key)) is not None
    ]
    return {
        "source": source, "specs": specs, "stats": stats, "metric_key": metric_key,
        "metric_label": metric_label, "window_label": window_label, "current": current,
        "percentile": num(_get(stats, "current_percentile", "percentile")),
    }


def _valuation_band(component: Mapping[str, Any], data: Any) -> str:
    options = options_of(component)
    registry = _registry_valuation(component, data)
    registry_mode = registry is not None
    if registry_mode:
        source = registry["source"]
        specs = list(registry["specs"])
        if _flag(options.get("disavow_history")):
            specs = []
        if not specs and not _flag(options.get("allow_line_only")):
            return _empty("valuation_band", component, "历史估值分位带不可用")
    else:
        source = _limited(values_for(data, "rows", "items", "history", "data"), options,
                          tail=True, alias="max_points")
        specs = _band_specs(component, source)
    if not source or (not specs and not registry_mode):
        return _empty("valuation_band", component)
    date_field = "date" if registry_mode else _field(component, "date", "date")
    value_field = "value" if registry_mode else _field(component, "value", "value")
    prepared = []
    for index, row in enumerate(source):
        prepared.append({
            "date": _text(_get(row, date_field, "trade_date", "day", "asof"), str(index + 1)),
            "value": num(_get(row, value_field, "price", "close")),
            "bands": [num(_get(row, spec["field"])) for spec in specs],
        })
    price_values = [item["value"] for item in prepared if item["value"] is not None]
    numeric = list(price_values)
    numeric.extend(value for item in prepared for value in item["bands"] if value is not None)
    if registry_mode and registry["current"] is not None:
        numeric.append(registry["current"])
    has_bands = any(value is not None for item in prepared for value in item["bands"])
    if not numeric or (not registry_mode and not has_bands):
        return _empty("valuation_band", component)
    width = _dimension(options, "width", 900, 320)
    height = _dimension(options, "height", 360, 240)
    left, right, top, bottom = 64.0, width - (100.0 if registry_mode else 24.0), 26.0, height - 44.0
    domain = padded_domain(numeric, positive=_flag(options.get("positive"), False))
    digits = _digits(options)
    count = len(prepared)
    xs = [(left + right) / 2] if count == 1 else [scale((0, count - 1), (left, right), i) for i in range(count)]
    content = []
    for index in range(5):
        value = domain[0] + (domain[1] - domain[0]) * index / 4
        y = scale(domain, (bottom, top), value)
        content.append(empty_tag("line", x1=left, x2=right, y1=f"{y:.2f}", y2=f"{y:.2f}",
                                 stroke="var(--line-2)"))
        content.append(svg_text(left - 8, y + 4, fmt(value, digits), anchor="end"))
    for index in _tick_indexes(count):
        content.append(svg_text(xs[index], height - 16, prepared[index]["date"], anchor="middle"))

    if _flag(options.get("show_fill"), True):
        if registry_mode:
            lower, upper = num(registry["stats"].get("p25")), num(registry["stats"].get("p75"))
            if lower is not None and upper is not None:
                upper_y, lower_y = scale(domain, (bottom, top), upper), scale(domain, (bottom, top), lower)
                content.append(empty_tag(
                    "rect", x=f"{left:.2f}", y=f"{upper_y:.2f}", width=f"{right - left:.2f}",
                    height=f"{max(1.0, lower_y - upper_y):.2f}", fill="var(--accent)", opacity=0.1,
                    class_="rc-valuation-fill",
                ))
        elif len(specs) >= 2:
            pairs = [(index, item["bands"][0], item["bands"][-1])
                     for index, item in enumerate(prepared)
                     if item["bands"][0] is not None and item["bands"][-1] is not None]
            if pairs:
                forward = [(xs[index], scale(domain, (bottom, top), upper)) for index, _lower, upper in pairs]
                backward = [(xs[index], scale(domain, (bottom, top), lower)) for index, lower, _upper in reversed(pairs)]
                path = points_path(forward + backward) + " Z"
                content.append(empty_tag("path", d=path, fill="var(--accent)", opacity=0.1,
                                         class_="rc-valuation-fill"))
    legend_items = []
    for band_index, spec in enumerate(specs):
        if registry_mode:
            band_value = num(registry["stats"].get(spec["field"]))
            if band_value is None:
                continue
            y = scale(domain, (bottom, top), band_value)
            content.append(empty_tag(
                "line", x1=left, x2=right, y1=f"{y:.2f}", y2=f"{y:.2f}",
                stroke=color(band_index + 1), stroke_width=1.3, stroke_dasharray="5 3",
                class_="rc-valuation-band-line", data_band_field=spec["field"],
                data_window=registry["window_label"] or None,
            ))
            content.append(svg_text(right + 6, y + 4, f"{spec['label']} {fmt(band_value, digits)}",
                                    fill=color(band_index + 1), size=10))
        else:
            points = [None if item["bands"][band_index] is None else (
                xs[index], scale(domain, (bottom, top), item["bands"][band_index])
            ) for index, item in enumerate(prepared)]
            path = _path_segments(points)
            if not path:
                continue
            content.append(empty_tag("path", d=path, fill="none", stroke=color(band_index + 1),
                                     stroke_width=1.3, stroke_dasharray="5 3" if band_index else None,
                                     class_="rc-valuation-band-line", data_band_field=spec["field"]))
        legend_items.append((spec["label"], color(band_index + 1)))
    price_points = [None if item["value"] is None else (
        xs[index], scale(domain, (bottom, top), item["value"])
    ) for index, item in enumerate(prepared)]
    price_path = _path_segments(price_points)
    if price_path:
        content.append(empty_tag("path", d=price_path, fill="none", stroke="var(--accent)",
                                 stroke_width=2.2, class_="rc-valuation-price"))
        value_label = registry["metric_label"] if registry_mode else _text(options.get("value_label") or "价格")
        legend_items.insert(0, (value_label, "var(--accent)"))
    summary = ""
    if registry_mode and registry["current"] is not None:
        current = registry["current"]
        current_x = xs[-1]
        current_y = scale(domain, (bottom, top), current)
        percentile = registry["percentile"]
        current_title = f"当前 {registry['metric_label']} {_display(current, digits)}"
        summary_parts = [f"当前 {_display(current, digits)}"]
        if percentile is not None:
            percentile_text = f"{fmt(percentile, 1)}%"
            current_title += f"；历史分位 {percentile_text}"
            summary_parts.append(f"{registry['window_label'] + ' ' if registry['window_label'] else ''}历史分位 {percentile_text}")
        content.append(tag(
            "g", empty_tag("circle", cx=f"{current_x:.2f}", cy=f"{current_y:.2f}", r=4.5,
                           fill="var(--orange)", stroke="var(--surface)", stroke_width=1.5,
                           class_="rc-valuation-current", data_value=_number_attr(current), data_current="true")
            + tag("title", esc(current_title)), class_="rc-valuation-current-group",
        ))
        legend_items.append(("当前", "var(--orange)"))
        summary = tag("p", esc(" · ".join(summary_parts)), class_="rc-valuation-summary")
    svg = _svg("".join(content), width=width, height=height,
               title=_text(component.get("title") or "估值带"), class_="rc-valuation-svg",
               data_metric=registry["metric_key"] if registry_mode else None,
               data_window=registry["window_label"] if registry_mode else None)
    return _root("valuation_band", component, svg + summary + _legend(legend_items))


# --------------------------------------------------------------------------- #
# Credit curve and ladder


def _credit_curve(component: Mapping[str, Any], data: Any) -> str:
    options = options_of(component)
    term_field = _field(component, "term", "term")
    value_field = _field(component, "value", "value")
    series_field = _field(component, "series", "series")
    registry_mode = isinstance(data, Mapping) and "issuers" in data
    source: list[dict[str, Any]] = []
    if registry_mode:
        raw_issuers = data.get("issuers")
        if isinstance(raw_issuers, Mapping):
            issuer_rows = [( _text(key), value) for key, value in raw_issuers.items() if isinstance(value, Mapping)]
        else:
            issuer_rows = [
                (_text(_get(row, "issuer", "id", "name"), f"issuer-{index + 1}"), row)
                for index, row in enumerate(rows(raw_issuers))
            ]
        rung_map = data.get("rung_map") if isinstance(data.get("rung_map"), Mapping) else {}
        exclude_option = _flag(data.get("exclude_option"), True)
        for issuer_id, block in issuer_rows:
            assignment = rung_map.get(issuer_id)
            raw_rung = _get(block, "rung", "rung_id")
            if raw_rung is None and isinstance(assignment, Mapping):
                raw_rung = _get(assignment, "rung", "rung_id", "id")
            elif raw_rung is None and assignment is not None:
                raw_rung = assignment
            mapped = None
            if isinstance(raw_rung, (str, int, float)) and not isinstance(raw_rung, bool):
                mapped = rung_map.get(raw_rung)
            if mapped is None and raw_rung is not None:
                mapped = rung_map.get(str(raw_rung))
            if isinstance(mapped, Mapping):
                rung_meta = mapped
            elif mapped is not None:
                rung_meta = {"name": mapped}
            elif isinstance(assignment, Mapping):
                rung_meta = assignment
            else:
                rung_meta = {}
            series_name = _text(_get(block, "name", "label") or issuer_id)
            rung_label = _text(_get(rung_meta, "name", "label")
                               or _get(block, "rung_name", "rung_label"))
            anchor_raw = _get(block, "anchor_5_10y", "anchor")
            if anchor_raw is None:
                anchor_raw = _get(rung_meta, "anchor_5_10y", "anchor", "anchor_bp")
            for point in rows(block.get("points")):
                if exclude_option and _flag(_get(point, "has_embedded_option", "embedded_option", "has_option")):
                    continue
                merged = dict(point)
                merged.update({
                    "term": _get(point, term_field, "years", "tenor", "maturity", "x"),
                    "value": _get(point, value_field, "gspread_bp", "spread_bp", "yield", "rate", "y"),
                    series_field: series_name,
                    "issuer_id": issuer_id,
                    "rung": raw_rung,
                    "rung_label": rung_label,
                    "anchor_5_10y": anchor_raw,
                })
                source.append(merged)
    else:
        source = values_for(data, "rows", "points", "curve", "items")
        expanded = []
        nested = values_for(data, "curves") if isinstance(data, Mapping) else []
        if not nested and any(_is_sequence(row.get("points")) for row in source):
            nested, source = source, []
        for curve in nested:
            curve_name = _get(curve, "name", "label", "series")
            for point in rows(curve.get("points") or curve.get("rows")):
                merged = dict(point)
                if curve_name is not None and _get(merged, series_field) is None:
                    merged[series_field] = curve_name
                expanded.append(merged)
        source = source + expanded
    source = _limited(source, options, alias="max_points")
    prepared = []
    for row in source:
        term = num(_get(row, term_field, "tenor", "maturity", "x"))
        value = num(_get(row, value_field, "yield", "rate", "y"))
        if term is None or term <= 0 or value is None or (registry_mode and value <= 0):
            continue
        prepared.append({
            "term": term, "value": value,
            "series": _text(_get(row, series_field, "name", "rating") or options.get("series_label") or "收益率"),
            "term_label": _text(_get(row, "term_label") or ""),
            "rung": _get(row, "rung"),
            "rung_label": _text(_get(row, "rung_label")),
            "anchor": num(_get(row, "anchor_5_10y", "anchor")),
        })
    if not prepared:
        return _empty("credit_curve", component)
    width = _dimension(options, "width", 860, 320)
    height = _dimension(options, "height", 340, 240)
    left, right, top, bottom = 66.0, width - 28.0, 28.0, height - 52.0
    terms = sorted({item["term"] for item in prepared})
    log_terms = [math.log(term) for term in terms]
    x_domain = (min(log_terms), max(log_terms))
    if registry_mode:
        positive_values = [item["value"] for item in prepared]
        y_domain = (math.log10(min(positive_values) * 0.8), math.log10(max(positive_values) * 1.2))
    else:
        y_domain = padded_domain([item["value"] for item in prepared],
                                 include_zero=_flag(options.get("include_zero")),
                                 positive=_flag(options.get("positive"), False))
    digits = _digits(options)
    suffix = _text(options.get("value_suffix") or ("bp" if registry_mode else "%"))
    term_suffix = _text(options.get("term_suffix") or options.get("term_unit") or "Y")

    def y_for(value: float) -> float:
        return scale(y_domain, (bottom, top), math.log10(value) if registry_mode else value)

    def x_for(term: float) -> float:
        return scale(x_domain, (left, right), math.log(term))

    content = []
    for index in range(5):
        if registry_mode:
            value = 10 ** (y_domain[0] + (y_domain[1] - y_domain[0]) * index / 4)
        else:
            value = y_domain[0] + (y_domain[1] - y_domain[0]) * index / 4
        y = y_for(value)
        content.append(empty_tag("line", x1=left, x2=right, y1=f"{y:.2f}", y2=f"{y:.2f}",
                                 stroke="var(--line-2)"))
        content.append(svg_text(left - 8, y + 4, fmt(value, digits) + suffix, anchor="end"))
    label_by_term = {item["term"]: item["term_label"] for item in prepared if item["term_label"]}
    tick_terms = [terms[index] for index in _tick_indexes(len(terms), 8)]
    for term in tick_terms:
        x = x_for(term)
        content.append(empty_tag("line", x1=f"{x:.2f}", x2=f"{x:.2f}", y1=top, y2=bottom,
                                 stroke="var(--line-2)", stroke_dasharray="2 4"))
        content.append(svg_text(x, height - 20, label_by_term.get(term) or fmt(term, 2) + term_suffix,
                                anchor="middle"))
    series_names = list(dict.fromkeys(item["series"] for item in prepared))
    legend_items = []
    for series_index, name in enumerate(series_names):
        points_data = sorted((item for item in prepared if item["series"] == name),
                             key=lambda item: item["term"])
        points = [(x_for(item["term"]), y_for(item["value"])) for item in points_data]
        content.append(empty_tag("path", d=points_path(points), fill="none", stroke=color(series_index),
                                 stroke_width=2, class_="rc-credit-curve-line", data_series=name))
        for item, (x, y) in zip(points_data, points):
            point_title = f"{name} {fmt(item['term'], 2)}{term_suffix}: {fmt(item['value'], digits)}{suffix}"
            if item["rung_label"]:
                point_title += f" · {item['rung_label']}"
            circle = empty_tag("circle", cx=f"{x:.2f}", cy=f"{y:.2f}", r=3.5,
                               fill=color(series_index), class_="rc-credit-point",
                               data_term=_number_attr(item["term"]), data_value=_number_attr(item["value"]),
                               data_rung=_text(item["rung"]) or None)
            content.append(tag("g", circle + tag("title", esc(point_title)), class_="rc-credit-point-group"))
        legend_items.append((name + (f" · {points_data[0]['rung_label']}" if points_data[0]["rung_label"] else ""), color(series_index)))
    if registry_mode:
        seen_anchors = set()
        for item in prepared:
            anchor = item["anchor"]
            if anchor is None or anchor in seen_anchors:
                continue
            seen_anchors.add(anchor)
            y = y_for(anchor)
            content.append(empty_tag("line", x1=left, x2=right, y1=f"{y:.2f}", y2=f"{y:.2f}",
                                     stroke="var(--ink-4)", stroke_dasharray="4 3",
                                     class_="rc-credit-anchor", data_value=_number_attr(anchor)))
            content.append(svg_text(right - 4, y - 4, f"锚点 {fmt(anchor, digits)}bp", anchor="end",
                                    fill="var(--ink-3)", size=10))
    svg = _svg("".join(content), width=width, height=height,
               title=_text(component.get("title") or "信用期限曲线"), class_="rc-credit-curve-svg",
               data_x_scale="log", data_y_scale="log" if registry_mode else "linear")
    details = ""
    if _flag(options.get("show_details")):
        details = _data_table(["系列", "期限", "数值"], [
            [item["series"], fmt(item["term"], 2) + term_suffix, fmt(item["value"], digits) + suffix]
            for item in prepared
        ])
    return _root("credit_curve", component, svg + _legend(legend_items) + details)


def _credit_ladder_registry(component: Mapping[str, Any], data: Mapping[str, Any]) -> str:
    options = options_of(component)
    source = []
    for index, row in enumerate(rows(data.get("rungs"))):
        value = num(_get(row, "median_5_10y", "value", "spread_bp"))
        rung = _get(row, "rung", "id")
        if value is None or value <= 0 or rung is None:
            continue
        source.append({
            "rung": rung,
            "label": _text(_get(row, "name", "label"), f"档 {rung}"),
            "value": value,
            "anchor": num(_get(row, "anchor_5_10y", "anchor")),
            "members": _list(row.get("members")),
            "index": index,
        })
    if not source:
        return _empty("credit_ladder", component)
    source.sort(key=lambda item: (num(item["rung"]) if num(item["rung"]) is not None else 1e9, item["index"]))
    width = _dimension(options, "width", 960, 420)
    left, right, top, row_height = 190.0, width - 120.0, 28.0, 42.0
    height = top + row_height * len(source) + 50
    high = max(max(item["value"], item["anchor"] or 0) for item in source) * 1.15
    low = max(1.0, min(item["value"] for item in source) * 0.7)
    domain = (math.log10(low), math.log10(high))

    def x_for(value: float) -> float:
        return scale(domain, (left, right), math.log10(value))

    content = []
    tick_candidates = [1, 2, 5, 10, 25, 50, 100, 200, 400, 800, 1600, 3200]
    ticks = [value for value in tick_candidates if low <= value <= high]
    for value in ticks:
        x = x_for(value)
        content.append(empty_tag("line", x1=f"{x:.2f}", x2=f"{x:.2f}", y1=top - 8,
                                 y2=height - 36, stroke="var(--line-2)"))
        content.append(svg_text(x, height - 18, f"{value}bp", anchor="middle"))
    for index, item in enumerate(source):
        y = top + index * row_height
        value, anchor = item["value"], item["anchor"]
        label = f"档{item['rung']} {item['label']}"
        content.append(svg_text(left - 10, y + 20, label, anchor="end", fill="var(--ink-2)"))
        title = f"{label}: {fmt(item['value'], 0)}bp"
        if item["members"] and _flag(options.get("members")):
            title += "；成员 " + "、".join(_text(member) for member in item["members"])
        content.append(tag("g", empty_tag(
            "rect", x=f"{left:.2f}", y=f"{y + 6:.2f}", width=f"{max(1.0, x_for(value) - left):.2f}",
            height=18, rx=3, fill=color(index), opacity=0.82,
            class_="rc-ladder-reading", data_rung=_text(item["rung"]), data_value=_number_attr(value),
        ) + tag("title", esc(title))))
        content.append(svg_text(x_for(value) + 7, y + 20, fmt(value, 0), fill="var(--ink-1)", size=11))
        if anchor is not None and anchor > 0:
            x = x_for(anchor)
            content.append(empty_tag("line", x1=f"{x:.2f}", x2=f"{x:.2f}", y1=y + 2,
                                     y2=y + 29, stroke="var(--ink-1)", stroke_dasharray="3 2",
                                     class_="rc-ladder-anchor", data_value=_number_attr(anchor)))
    audit = data.get("rung_assignment")
    audit_html = ""
    if isinstance(audit, Mapping) and audit:
        entries = "、".join(f"{key}→档{_get(value, 'rung', 'id') if isinstance(value, Mapping) else value}"
                           for key, value in audit.items())
        audit_html = tag("aside", tag("strong", "成员配置仅作审计，不参与调档") + tag("p", esc(entries)),
                         class_="rc-rung-assignment", data_rung_assignment="audit-only")
    svg = _svg("".join(content), width=width, height=height,
               title=_text(component.get("title") or "信用梯级"), class_="rc-credit-ladder-svg")
    return _root("credit_ladder", component, svg + audit_html)


def _credit_ladder(component: Mapping[str, Any], data: Any) -> str:
    if isinstance(data, Mapping) and "rungs" in data:
        return _credit_ladder_registry(component, data)
    options = options_of(component)
    source = _limited(values_for(data, "rows", "items", "ladder", "maturities"), options)
    label_field = _field(component, "label", "label")
    value_field = _field(component, "value", "amount")
    prepared = []
    for index, row in enumerate(source):
        value = num(_get(row, value_field, "value", "balance", "exposure"))
        if value is None:
            continue
        prepared.append({
            "label": _text(_get(row, label_field, "term_label", "term", "bucket", "date"), str(index + 1)),
            "value": value,
            "detail": _get(row, _field(component, "detail", "detail"), "note", "rate"),
        })
    if not prepared:
        return _empty("credit_ladder", component)
    width = _dimension(options, "width", 860, 320)
    height = _dimension(options, "height", 340, 240)
    left, right, top, bottom = 70.0, width - 26.0, 34.0, height - 58.0
    domain = padded_domain([item["value"] for item in prepared], include_zero=True,
                           positive=min(item["value"] for item in prepared) >= 0)
    zero_y = scale(domain, (bottom, top), 0)
    slot = (right - left) / len(prepared)
    bar_width = max(3.0, min(72.0, slot * 0.6))
    digits = _digits(options)
    suffix = _text(options.get("value_suffix") or options.get("unit") or "")
    content = []
    for index in range(5):
        value = domain[0] + (domain[1] - domain[0]) * index / 4
        y = scale(domain, (bottom, top), value)
        content.append(empty_tag("line", x1=left, x2=right, y1=f"{y:.2f}", y2=f"{y:.2f}",
                                 stroke="var(--line-2)"))
        content.append(svg_text(left - 8, y + 4, fmt(value, digits), anchor="end"))
    table_rows = []
    for index, item in enumerate(prepared):
        x = left + slot * (index + 0.5)
        value_y = scale(domain, (bottom, top), item["value"])
        title = f"{item['label']}: {_display(item['value'], digits, suffix)}"
        if item["detail"] is not None:
            title += f"；{_plain(item['detail'])}"
        rect = empty_tag("rect", x=f"{x - bar_width / 2:.2f}", y=f"{min(zero_y, value_y):.2f}",
                         width=f"{bar_width:.2f}", height=f"{max(1.0, abs(zero_y - value_y)):.2f}",
                         fill=color(index), class_="rc-ladder-bar", data_label=item["label"],
                         data_value=_number_attr(item["value"]))
        content.append(tag("g", rect + tag("title", esc(title)), class_="rc-ladder-bar-group"))
        if _flag(options.get("show_values"), True):
            text_y = value_y - 7 if item["value"] >= 0 else value_y + 15
            content.append(svg_text(x, text_y, _display(item["value"], digits, suffix), anchor="middle"))
        content.append(svg_text(x, height - 24, item["label"], anchor="middle"))
        table_rows.append([item["label"], _display(item["value"], digits, suffix), _plain(item["detail"]) or "—"])
    svg = _svg("".join(content), width=width, height=height,
               title=_text(component.get("title") or "信用期限梯级"), class_="rc-credit-ladder-svg")
    details = _data_table(["期限", "金额/敞口", "补充"], table_rows) if _flag(options.get("show_details")) else ""
    return _root("credit_ladder", component, svg + details)


# --------------------------------------------------------------------------- #
# Ordinal position map


def _levels(value: Any) -> list[tuple[Any, str]]:
    if isinstance(value, Mapping):
        if "levels" in value:
            return _levels(value["levels"])
        return [(key, _text(label)) for key, label in value.items()]
    result = []
    for item in _list(value):
        if isinstance(item, Mapping):
            raw = item.get("value", item.get("id", item.get("key", item.get("label"))))
            label = _text(item.get("label") or item.get("name") or raw)
        else:
            raw, label = item, _text(item)
        if raw is not None:
            result.append((raw, label))
    return result


def _axis(component: Mapping[str, Any], data: Any, name: str) -> tuple[str, list[tuple[Any, str]]]:
    options = options_of(component)
    axis_data: Mapping[str, Any] = {}
    if isinstance(data, Mapping):
        axes = data.get("axes")
        if isinstance(axes, Mapping) and isinstance(axes.get(name), Mapping):
            axis_data = axes[name]
        elif isinstance(data.get(f"{name}_axis"), Mapping):
            axis_data = data[f"{name}_axis"]
    raw_levels = options.get(f"{name}_levels")
    if raw_levels is None:
        raw_levels = axis_data.get("levels")
    if raw_levels is None and isinstance(data, Mapping):
        raw_levels = data.get(f"{name}_levels")
    if raw_levels is None and isinstance(data, Mapping):
        raw_levels = data.get(f"{name}_stages")
    label = _text(options.get(f"{name}_label") or axis_data.get("label") or name.upper())
    return label, _levels(raw_levels)


def _level_index(value: Any, levels: Sequence[tuple[Any, str]], base: int) -> int | None:
    for index, (raw, label) in enumerate(levels):
        if value == raw or _text(value) == _text(raw) or _text(value) == label:
            return index
    number = num(value)
    if number is not None and number.is_integer():
        index = int(number) - base
        if 0 <= index < len(levels):
            return index
    return None


def _ordinal_position_map(component: Mapping[str, Any], data: Any) -> str:
    """Dispatch the richer stage/score contract without breaking the compact one."""
    if isinstance(data, Mapping) and any(
        key in data for key in ("items", "x_stages", "y_stages", "forms", "moves")
    ):
        return _ordinal_position_map_news(component, data)
    return _ordinal_position_map_basic(component, data)


def _ordinal_position_map_basic(component: Mapping[str, Any], data: Any) -> str:
    options = options_of(component)
    source = _limited(values_for(data, "objects", "items", "rows", "points"), options)
    x_title, x_levels = _axis(component, data, "x")
    y_title, y_levels = _axis(component, data, "y")
    if not source or not x_levels or not y_levels:
        return _empty("ordinal_position_map", component)
    label_field = _field(component, "label", "label")
    x_field = _field(component, "x", "x")
    y_field = _field(component, "y", "y")
    previous_x_field = _field(component, "previous_x", "previous_x")
    previous_y_field = _field(component, "previous_y", "previous_y")
    completion_field = _field(component, "completion", "completion")
    details_field = _field(component, "details", "details")
    base = int(num(options.get("index_base")) or 0)
    prepared = []
    for index, row in enumerate(source):
        raw_x = _get(row, x_field, "x_level", "stage")
        raw_y = _get(row, y_field, "y_level", "level")
        x_index, y_index = _level_index(raw_x, x_levels, base), _level_index(raw_y, y_levels, base)
        if x_index is None or y_index is None:
            continue
        previous = row.get("previous") if isinstance(row.get("previous"), Mapping) else {}
        if not previous and isinstance(row.get("from"), Mapping):
            previous = row["from"]
        raw_previous_x = _get(row, previous_x_field, "prev_x", "from_x")
        raw_previous_y = _get(row, previous_y_field, "prev_y", "from_y")
        if raw_previous_x is None:
            raw_previous_x = _get(previous, x_field, "x")
        if raw_previous_y is None:
            raw_previous_y = _get(previous, y_field, "y")
        prepared.append({
            "id": _text(_get(row, "id", "key") or f"object-{index + 1}"),
            "label": _text(_get(row, label_field, "name", "title", "id"), f"对象 {index + 1}"),
            "x": x_index, "y": y_index, "raw_x": raw_x, "raw_y": raw_y,
            "previous_x": _level_index(raw_previous_x, x_levels, base),
            "previous_y": _level_index(raw_previous_y, y_levels, base),
            "completion": _get(row, completion_field, "progress"),
            "details": _get(row, details_field, "detail", "note", "summary"),
        })
    if not prepared:
        return _empty("ordinal_position_map", component)
    completion_max = num(options.get("completion_max") or options.get("progress_max"))
    if not completion_max or completion_max <= 0:
        completion_max = 100.0 if any(
            num(item["completion"]) is not None and abs(num(item["completion"])) > 1 for item in prepared
        ) else 1.0
    width = _dimension(options, "width", 860, 360)
    height = _dimension(options, "height", 480, 300)
    left, right, top, bottom = 110.0, width - 42.0, 38.0, height - 82.0
    cell_width = (right - left) / len(x_levels)
    cell_height = (bottom - top) / len(y_levels)

    def x_pos(index: int) -> float:
        return left + (index + 0.5) * cell_width

    def y_pos(index: int) -> float:
        return bottom - (index + 0.5) * cell_height

    marker_id = safe_id(component.get("id") or f"ordinal-arrow-{width}-{height}-{len(prepared)}") + "-move"
    defs = tag("defs", tag("marker", empty_tag("path", d="M0 0 L8 4 L0 8 Z", fill="var(--orange)"),
                           id=marker_id, viewBox="0 0 8 8", refX=7, refY=4, markerWidth=7,
                           markerHeight=7, orient="auto-start-reverse", markerUnits="strokeWidth"))
    grid = []
    for index in range(len(x_levels) + 1):
        x = left + index * cell_width
        grid.append(empty_tag("line", x1=f"{x:.2f}", x2=f"{x:.2f}", y1=top, y2=bottom,
                              stroke="var(--line-2)"))
    for index in range(len(y_levels) + 1):
        y = top + index * cell_height
        grid.append(empty_tag("line", x1=left, x2=right, y1=f"{y:.2f}", y2=f"{y:.2f}",
                              stroke="var(--line-2)"))
    for index, (_raw, label) in enumerate(x_levels):
        grid.append(svg_text(x_pos(index), bottom + 26, label, anchor="middle", fill="var(--ink-2)"))
    for index, (_raw, label) in enumerate(y_levels):
        grid.append(svg_text(left - 12, y_pos(index) + 4, label, anchor="end", fill="var(--ink-2)"))
    grid.append(svg_text((left + right) / 2, height - 18, x_title, anchor="middle", fill="var(--ink-1)", size=12))
    grid.append(svg_text(24, (top + bottom) / 2, y_title, anchor="middle", fill="var(--ink-1)", size=12,
                         transform=f"rotate(-90 24 {(top + bottom) / 2:.2f})"))

    arrows = []
    objects = []
    object_cards = []
    for index, item in enumerate(prepared):
        x, y = x_pos(item["x"]), y_pos(item["y"])
        current_label = f"{x_levels[item['x']][1]} / {y_levels[item['y']][1]}"
        movement_label = ""
        if _flag(options.get("show_arrows"), True) and item["previous_x"] is not None and item["previous_y"] is not None:
            old_x, old_y = x_pos(item["previous_x"]), y_pos(item["previous_y"])
            dx, dy = x - old_x, y - old_y
            distance = math.hypot(dx, dy)
            if distance > 1:
                start_x, start_y = old_x + dx / distance * 16, old_y + dy / distance * 16
                end_x, end_y = x - dx / distance * 22, y - dy / distance * 22
                movement_label = f"{x_levels[item['previous_x']][1]} / {y_levels[item['previous_y']][1]} → {current_label}"
                arrows.append(tag("g", empty_tag(
                    "line", x1=f"{start_x:.2f}", y1=f"{start_y:.2f}", x2=f"{end_x:.2f}", y2=f"{end_y:.2f}",
                    stroke="var(--orange)", stroke_width=1.6, class_="rc-position-move",
                    marker_end=f"url(#{marker_id})", data_object=item["id"]
                ) + tag("title", esc(movement_label)), class_="rc-position-move-group"))
        fraction = _fraction(item["completion"], completion_max)
        completion = ""
        if fraction is not None:
            completion = empty_tag("circle", cx=f"{x:.2f}", cy=f"{y:.2f}", r=19, fill="none",
                                   stroke="var(--accent)", stroke_width=3, pathLength=100,
                                   stroke_dasharray=f"{_number_attr(fraction * 100)} 100",
                                   transform=f"rotate(-90 {x:.2f} {y:.2f})", class_="rc-object-completion")
        track = empty_tag("circle", cx=f"{x:.2f}", cy=f"{y:.2f}", r=19, fill="none",
                          stroke="var(--line-1)", stroke_width=3)
        circle = empty_tag("circle", cx=f"{x:.2f}", cy=f"{y:.2f}", r=13,
                           fill=color(index), class_="rc-position-object", data_object=item["id"])
        label = svg_text(x, y + 34, item["label"], anchor="middle", fill="var(--ink-1)", size=11)
        objects.append(tag("g", track + completion + circle + label
                           + tag("title", esc(f"{item['label']}：{current_label}")),
                           class_="rc-position-object-group"))
        progress_html = _progress(item["completion"], completion_max, "rc-object-progress")
        card = tag("strong", esc(item["label"])) + tag("span", esc(current_label), class_="rc-object-tier")
        if movement_label:
            card += tag("span", esc(movement_label), class_="rc-object-movement")
        if progress_html:
            card += progress_html
        if item["details"] is not None:
            card += tag("div", _detail_html(item["details"]), class_="rc-object-details")
        object_cards.append(tag("li", card, data_object=item["id"]))
    svg = _svg(defs + "".join(grid) + "".join(arrows) + "".join(objects),
               width=width, height=height, title=_text(component.get("title") or "双轴有序位置图"),
               class_="rc-ordinal-position-svg", data_x_axis="ordinal", data_y_axis="ordinal")
    cards = tag("ul", "".join(object_cards), class_="rc-position-list")
    return _root("ordinal_position_map", component, svg + cards)


def _grade_color(grade: Any, fallback: str = "var(--accent)") -> str:
    token = _text(grade).strip().lower()
    if token in {"a", "a级", "a 级"}:
        return "var(--violet)"
    if token in {"b", "b级", "b 级"}:
        return "var(--ink-4)"
    return fallback


def _grade_shape(grade: Any, x: float, y: float, css_color: str, object_id: str) -> str:
    """Project S/A/B and explicit star tokens without inferring a grade."""
    token = _text(grade).strip().lower()
    star_tokens = {"star", "★", "星", "星标", "*", "s+", "s?", "s_confirmed", "s_candidate", "s-confirmed", "s-candidate"}
    if token in star_tokens:
        points = []
        for index in range(10):
            angle = -math.pi / 2 + index * math.pi / 5
            radius = 13 if index % 2 == 0 else 5.5
            points.append((x + math.cos(angle) * radius, y + math.sin(angle) * radius))
        hollow = token in {"s?", "s_candidate", "s-candidate"}
        return empty_tag("path", d=points_path(points) + " Z",
                         fill="none" if hollow else css_color, stroke=css_color,
                         stroke_width=2 if hollow else 1, class_="rc-grade-star", data_object=object_id)
    return empty_tag("circle", cx=f"{x:.2f}", cy=f"{y:.2f}", r=8,
                     fill=css_color, class_="rc-grade-dot", data_object=object_id)


def _ordinal_position_map_news(component: Mapping[str, Any], data: Mapping[str, Any]) -> str:
    """Render the stage/score AI map, including forms, graded objects and moves."""
    options = options_of(component)
    x_title, x_levels = _axis(component, data, "x")
    y_title, y_levels = _axis(component, data, "y")
    raw_items = _limited(rows(data.get("items")), options)
    raw_objects = rows(data.get("objects"))
    raw_forms = rows(data.get("forms"))
    raw_moves = rows(data.get("moves"))
    if not raw_items and not raw_objects:
        return _empty("ordinal_position_map", component)
    if not x_levels or not y_levels:
        return _empty("ordinal_position_map", component, "缺少有序档位")

    completion_field = _field(component, "completion", "completion")
    completion_max = num(options.get("completion_max") or options.get("progress_max"))
    all_completion = [_get(row, completion_field, "progress", "grad") for row in raw_items + raw_objects]
    if not completion_max or completion_max <= 0:
        completion_max = 100.0 if any(
            num(value) is not None and abs(num(value)) > 1 for value in all_completion
        ) else 1.0
    base = int(num(options.get("index_base")) or 1)

    def score_fraction(value: Any, count: int) -> float | None:
        score = num(value)
        if score is None or score <= 0:
            return None
        return max(0.0, min(1.0, (score - 1.0) / count))

    def coordinate(row: Mapping[str, Any], axis: str,
                   levels: Sequence[tuple[Any, str]]) -> dict[str, Any] | None:
        count = len(levels)
        score_field = _field(component, f"{axis}_score", f"{axis}_score")
        raw_score = _get(row, score_field, f"{axis}_score")
        score = num(raw_score)
        if score is not None:
            fraction = score_fraction(score, count)
            if fraction is None:
                return None
        else:
            stage_field = _field(component, f"{axis}_stage", axis)
            raw_stage = _get(row, stage_field, f"{axis}_stage", f"{axis}_level",
                             "stage" if axis == "x" else "level", axis)
            if num(raw_stage) == 0 and raw_stage is not None:
                return None
            stage_index = _level_index(raw_stage, levels, base)
            if stage_index is None:
                return None
            completion = _fraction(_get(row, completion_field, "progress", "grad"), completion_max)
            if completion is None:
                completion = 0.5
            fraction = max(0.0, min(1.0, (stage_index + completion) / count))
            score = fraction * count + 1.0
        stage_index = max(0, min(count - 1, int(score) - 1))
        return {"fraction": fraction, "score": score, "stage_index": stage_index}

    def metadata(row: Mapping[str, Any]) -> str:
        parts = []
        grade_labels = {"S+": "S-confirmed", "S?": "S-candidate", "A": "A 级", "B": "B 级"}
        side_labels = {"both": "实验室 + 开源双侧证据", "lab": "仅实验室证据", "oss": "仅开源证据"}
        if row.get("grade") not in (None, ""):
            grade = _text(row.get("grade"))
            parts.append(("grade", f"评级 {grade_labels.get(grade, grade)}"))
        if row.get("grad") is not None:
            grad_number = num(row.get("grad"))
            graduation = f"{row['grad']}/3" if grad_number is not None and grad_number.is_integer() and 0 <= grad_number <= 3 else _text(row.get("grad"))
            parts.append(("graduation", f"毕业 {graduation}"))
        if row.get("asks") is not None:
            parts.append(("asks", f"五追问 {row['asks']}/5"))
        if _text(row.get("side")):
            side = _text(row.get("side")).lower()
            parts.append(("side", side_labels.get(side, side)))
        if _text(row.get("days_label")):
            parts.append(("days", f"同档停留 {row['days_label']}"))
        if _text(row.get("pain")):
            parts.append(("pain", f"卡点：{row['pain']}"))
        return tag("div", "".join(
            tag("span", esc(label), data_meta=key) for key, label in parts
        ), class_="rc-object-metadata") if parts else ""

    def details(row: Mapping[str, Any]) -> Any:
        return _get(row, _field(component, "details", "details"),
                    "detail", "note", "summary", "description")

    positioned_items: list[dict[str, Any]] = []
    unlinked: list[dict[str, Any]] = []
    for index, row in enumerate(raw_items):
        item_id = _text(row.get("id") or f"item-{index + 1}")
        record = {
            "id": item_id,
            "label": _text(_get(row, "name", "label", "title") or item_id),
            "raw": row,
            "kind": "item",
            "grade": None,
            "completion": _get(row, completion_field, "progress", "grad"),
        }
        x_coord, y_coord = coordinate(row, "x", x_levels), coordinate(row, "y", y_levels)
        if _flag(row.get("unlinked")) or x_coord is None or y_coord is None:
            unlinked.append(record)
            continue
        record.update({"x": x_coord, "y": y_coord})
        positioned_items.append(record)

    forms_by_id = {_text(row.get("id")): row for row in raw_forms if row.get("id") is not None}
    items_by_id = {item["id"]: item for item in positioned_items}
    positioned_objects: list[dict[str, Any]] = []
    for index, row in enumerate(raw_objects):
        object_id = _text(row.get("id") or f"object-{index + 1}")
        merged = dict(row)
        form = forms_by_id.get(_text(row.get("form_id")))
        vector = items_by_id.get(_text(row.get("vector_id")))
        if form is not None and num(_get(merged, "x_score")) is None:
            merged["x_score"] = form.get("score")
        if vector is not None:
            if num(_get(merged, "y_score")) is None:
                merged["y_score"] = vector["y"]["score"]
            if form is None and num(_get(merged, "x_score")) is None:
                merged["x_score"] = vector["x"]["score"]
        record = {
            "id": object_id,
            "label": _text(_get(row, "name", "label", "title") or object_id),
            "raw": row,
            "kind": "object",
            "grade": row.get("shape") or row.get("grade"),
            "completion": _get(row, completion_field, "progress", "grad"),
        }
        x_coord, y_coord = coordinate(merged, "x", x_levels), coordinate(merged, "y", y_levels)
        if _flag(row.get("unlinked")) or x_coord is None or y_coord is None:
            unlinked.append(record)
            continue
        record.update({"x": x_coord, "y": y_coord})
        positioned_objects.append(record)

    dense = len(positioned_items) + len(positioned_objects) >= 8 or len(raw_forms) >= 6
    width = _dimension(options, "width", 920, 360)
    height = _dimension(options, "height", 520, 320)
    left, right, top, bottom = 112.0, width - 44.0, 56.0, height - 86.0
    plot_width, plot_height = right - left, bottom - top
    cell_width, cell_height = plot_width / len(x_levels), plot_height / len(y_levels)
    marker_id = safe_id(component.get("id") or f"news-ordinal-{width}-{height}") + "-move"

    # Same-score vectors and objects occupy a deterministic mini-grid.  The
    # semantic scores remain untouched; only their pixel positions are nudged.
    collision_groups: dict[tuple[float, float], list[dict[str, Any]]] = {}
    for record in positioned_items + positioned_objects:
        key = (round(record["x"]["fraction"], 8), round(record["y"]["fraction"], 8))
        collision_groups.setdefault(key, []).append(record)
    for (x_fraction, y_fraction), group in collision_groups.items():
        ordered = sorted(group, key=lambda item: (0 if item["kind"] == "item" else 1, item["id"]))
        count = len(ordered)
        columns = max(1, math.ceil(math.sqrt(count)))
        rows_count = max(1, math.ceil(count / columns))
        max_dx = min(26.0, cell_width * 0.12)
        max_dy = min(22.0, cell_height * 0.12)
        base_x = left + x_fraction * plot_width
        base_y = bottom - y_fraction * plot_height
        center_x = min(max(base_x, left + max_dx + 10), right - max_dx - 10)
        center_y = min(max(base_y, top + max_dy + 10), bottom - max_dy - 10)
        for slot, record in enumerate(ordered):
            column, row_index = slot % columns, slot // columns
            grid_x = 0.0 if columns == 1 else (column / (columns - 1) - 0.5) * 2 * max_dx
            grid_y = 0.0 if rows_count == 1 else (row_index / (rows_count - 1) - 0.5) * 2 * max_dy
            record["layout_offset"] = (center_x - base_x + grid_x, center_y - base_y + grid_y)

    def pixel(record: Mapping[str, Any]) -> tuple[float, float]:
        dx, dy = record.get("layout_offset", (0.0, 0.0))
        return (left + record["x"]["fraction"] * plot_width + dx,
                bottom - record["y"]["fraction"] * plot_height + dy)

    defs = tag("defs", tag("marker", empty_tag("path", d="M0 0 L8 4 L0 8 Z", fill="var(--orange)"),
                           id=marker_id, viewBox="0 0 8 8", refX=7, refY=4, markerWidth=7,
                           markerHeight=7, orient="auto-start-reverse", markerUnits="strokeWidth"))
    grid = []
    for index in range(len(x_levels) + 1):
        x = left + index * cell_width
        grid.append(empty_tag("line", x1=f"{x:.2f}", x2=f"{x:.2f}", y1=top, y2=bottom,
                              stroke="var(--line-2)"))
    for index in range(len(y_levels) + 1):
        y = top + index * cell_height
        grid.append(empty_tag("line", x1=left, x2=right, y1=f"{y:.2f}", y2=f"{y:.2f}",
                              stroke="var(--line-2)"))
    for index, (_raw, label) in enumerate(x_levels):
        grid.append(svg_text(left + (index + 0.5) * cell_width, bottom + 27, label,
                             anchor="middle", fill="var(--ink-2)"))
    for index, (_raw, label) in enumerate(y_levels):
        grid.append(svg_text(left - 12, bottom - (index + 0.5) * cell_height + 4, label,
                             anchor="end", fill="var(--ink-2)"))
    grid.append(svg_text((left + right) / 2, height - 18, x_title, anchor="middle",
                         fill="var(--ink-1)", size=12))
    grid.append(svg_text(24, (top + bottom) / 2, y_title, anchor="middle", fill="var(--ink-1)", size=12,
                         transform=f"rotate(-90 24 {(top + bottom) / 2:.2f})"))

    form_groups: dict[float, list[dict[str, Any]]] = {}
    for form in raw_forms:
        fraction = score_fraction(form.get("score"), len(x_levels))
        if fraction is not None:
            form_groups.setdefault(round(fraction, 8), []).append(form)
    form_layout: dict[int, tuple[float, int]] = {}
    for fraction, group in form_groups.items():
        ordered = sorted(group, key=lambda form: _text(form.get("id") or form.get("name")))
        count = len(ordered)
        spacing = min(18.0, cell_width * 0.08)
        spread = spacing * (count - 1) / 2
        base_x = left + fraction * plot_width
        center_x = min(max(base_x, left + spread + 10), right - spread - 10)
        for slot, form in enumerate(ordered):
            dx = center_x - base_x + (slot - (count - 1) / 2) * spacing
            form_layout[id(form)] = (dx, slot % 3)

    form_markers = []
    form_cards = []
    for form_index, form in enumerate(raw_forms):
        form_id = _text(form.get("id") or f"form-{form_index + 1}")
        name = _text(form.get("name") or form_id)
        pen_index = _level_index(form.get("pen"), x_levels, base)
        tooltip = [name]
        if pen_index is not None:
            tooltip.append(f"渗透 {x_levels[pen_index][1]}")
        elif _text(form.get("pen")):
            tooltip.append(f"渗透 {form['pen']}（未映射）")
        tooltip.append(f"五追问 {form['asks']}/5" if form.get("asks") is not None else "五追问 —")
        if _text(form.get("segment")):
            tooltip.append(str(form["segment"]))
        if _text(form.get("signal")):
            tooltip.append(f"使用信号：{form['signal']}")
        fraction = score_fraction(form.get("score"), len(x_levels))
        if fraction is not None:
            layout_dx, label_row = form_layout.get(id(form), (0.0, 0))
            x = left + fraction * plot_width + layout_dx
            marker = empty_tag("line", x1=f"{x:.2f}", x2=f"{x:.2f}", y1=top, y2=bottom,
                               stroke=color(form_index + 2), stroke_dasharray="4 4")
            marker += svg_text(x, top - 12 - label_row * 13,
                               f"F{form_index + 1}" if dense else name,
                               anchor="middle", fill=color(form_index + 2), size=11,
                               class_="rc-form-label", data_form_id=form_id)
            marker += tag("title", esc("｜".join(tooltip)))
            form_markers.append(tag("g", marker, class_="rc-form-marker", data_form_id=form_id,
                                    data_score=_number_attr(form.get("score")),
                                    data_layout_offset=_number_attr(layout_dx)))
        card = tag("strong", esc(f"F{form_index + 1} {name}" if dense else name))
        if pen_index is not None:
            card += tag("span", esc(f"渗透：{x_levels[pen_index][1]}"), class_="rc-form-stage")
        elif _text(form.get("pen")):
            card += tag("span", esc(f"渗透：{form['pen']}（未映射）"), class_="rc-form-stage")
        card += metadata(form)
        for key, label in (("segment", "分段"), ("signal", "使用信号")):
            if _text(form.get(key)):
                card += tag("span", esc(f"{label}：{form[key]}"), class_="rc-form-summary")
        form_cards.append(tag("li", card, data_form_id=form_id))

    arrows = []
    move_cards = []
    targets = {item["id"]: item for item in positioned_items + positioned_objects}
    for move_index, move in enumerate(raw_moves):
        target = targets.get(_text(move.get("id")))
        name = _text(move.get("name") or (target["label"] if target else f"位移 {move_index + 1}"))
        date = _text(move.get("date"))
        raw_from_y = move.get("from_y_score", move.get("from_score"))
        from_y_number = num(raw_from_y)
        from_label = "—"
        if from_y_number is not None and from_y_number > 0:
            from_index = max(0, min(len(y_levels) - 1, int(from_y_number) - 1))
            from_label = y_levels[from_index][1]
        target_label = y_levels[target["y"]["stage_index"]][1] if target else "—"
        move_cards.append(tag("li", tag("strong", esc(name))
                              + tag("span", esc(f"{from_label} → {target_label}"))
                              + (tag("time", esc(date), datetime=date) if date else ""),
                              class_="rc-move-list-item"))
        if target is None:
            continue
        if from_y_number is None or from_y_number < 0:
            continue
        # from_score is capability maturity (y), never the horizontal score.
        from_y_fraction = 0.0 if from_y_number == 0 else score_fraction(from_y_number, len(y_levels))
        if from_y_fraction is None:
            continue
        current_x, current_y = pixel(target)
        from_x_fraction = score_fraction(move.get("from_x_score"), len(x_levels))
        old_x = current_x if from_x_fraction is None else left + from_x_fraction * plot_width
        old_y = bottom - from_y_fraction * plot_height
        dx, dy = current_x - old_x, current_y - old_y
        distance = math.hypot(dx, dy)
        if distance <= 1:
            continue
        start_pad, end_pad = min(16, distance * 0.2), min(22, distance * 0.25)
        start_x, start_y = old_x + dx / distance * start_pad, old_y + dy / distance * start_pad
        end_x, end_y = current_x - dx / distance * end_pad, current_y - dy / distance * end_pad
        title = f"{name} {date}：{from_label} → {target_label}".strip()
        arrows.append(tag("g", empty_tag(
            "line", x1=f"{start_x:.2f}", y1=f"{start_y:.2f}", x2=f"{end_x:.2f}", y2=f"{end_y:.2f}",
            stroke="var(--orange)", stroke_width=1.7, class_="rc-position-move",
            marker_end=f"url(#{marker_id})", data_object=target["id"], data_from_y_score=_number_attr(raw_from_y)
        ) + tag("title", esc(title)), class_="rc-position-move-group"))

    item_shapes = []
    cards = []
    for index, item in enumerate(positioned_items):
        x, y = pixel(item)
        fraction = _fraction(item["completion"], completion_max)
        completion = ""
        if fraction is not None:
            completion = empty_tag("circle", cx=f"{x:.2f}", cy=f"{y:.2f}", r=19, fill="none",
                                   stroke="var(--accent)", stroke_width=3, pathLength=100,
                                   stroke_dasharray=f"{_number_attr(fraction * 100)} 100",
                                   transform=f"rotate(-90 {x:.2f} {y:.2f})", class_="rc-object-completion")
        track = empty_tag("circle", cx=f"{x:.2f}", cy=f"{y:.2f}", r=19, fill="none",
                          stroke="var(--line-1)", stroke_width=3)
        circle = empty_tag("circle", cx=f"{x:.2f}", cy=f"{y:.2f}", r=12, fill=color(index),
                           class_="rc-position-object", data_object=item["id"], data_item_id=item["id"],
                           data_x_score=_number_attr(item["x"]["score"]),
                           data_y_score=_number_attr(item["y"]["score"]))
        side = _text(item["raw"].get("side")).lower()
        if dense:
            label = svg_text(x, y + 4, f"V{index + 1}", anchor="middle", fill="var(--card)", size=9)
        elif side == "left":
            label = svg_text(x - 25, y + 4, item["label"], anchor="end", fill="var(--ink-1)")
        elif side == "right":
            label = svg_text(x + 25, y + 4, item["label"], anchor="start", fill="var(--ink-1)")
        else:
            label = svg_text(x, y + 34, item["label"], anchor="middle", fill="var(--ink-1)")
        tier = f"{x_levels[item['x']['stage_index']][1]} / {y_levels[item['y']['stage_index']][1]}"
        item_shapes.append(tag("g", track + completion + circle + label
                               + tag("title", esc(f"{item['label']}：{tier}")),
                               class_="rc-position-object-group", data_side=side or None))
        card = tag("strong", esc(f"V{index + 1} {item['label']}" if dense else item["label"])) + tag("span", esc(tier), class_="rc-object-tier")
        card += _progress(item["completion"], completion_max, "rc-object-progress")
        card += metadata(item["raw"])
        if details(item["raw"]) is not None:
            card += tag("div", _detail_html(details(item["raw"])), class_="rc-object-details")
        cards.append(tag("li", card, data_object=item["id"]))
    for index, item in enumerate(positioned_objects):
        x, y = pixel(item)
        shape = _grade_shape(item["grade"], x, y, _grade_color(item["grade"], color(index + 3)), item["id"])
        shape += tag("title", esc(f"{item['label']} {_plain(item['grade'])}"))
        shape += svg_text(x, y + (23 if dense else 27),
                          f"O{index + 1}" if dense else item["label"],
                          anchor="middle", fill="var(--ink-1)", size=9 if dense else 11)
        item_shapes.append(tag("g", shape, class_="rc-grade-object", data_object=item["id"],
                               data_x_score=_number_attr(item["x"]["score"]),
                               data_y_score=_number_attr(item["y"]["score"])))
        card = tag("strong", esc(f"O{index + 1} {item['label']}" if dense else item["label"])) + metadata(item["raw"])
        if details(item["raw"]) is not None:
            card += tag("div", _detail_html(details(item["raw"])), class_="rc-object-details")
        cards.append(tag("li", card, data_object=item["id"]))

    lane_items = []
    for item in unlinked:
        content = ""
        if item["kind"] == "object":
            shape = _grade_shape(item["grade"], 12, 12, _grade_color(item["grade"], "var(--ink-3)"), item["id"])
            content += tag("svg", shape + tag("title", esc(item["label"])), viewBox="0 0 24 24",
                           width=24, height=24, class_="rc-unlinked-grade", aria_label=item["label"])
        content += tag("strong", esc(item["label"])) + metadata(item["raw"])
        if details(item["raw"]) is not None:
            content += tag("div", _detail_html(details(item["raw"])), class_="rc-object-details")
        lane_items.append(tag("li", content, data_object=item["id"]))
    lane = tag("aside", tag("h4", "未挂钩") + tag("ul", "".join(lane_items)),
               class_="rc-unlinked-lane", data_lane="unlinked") if lane_items else ""

    svg = _svg(defs + "".join(grid) + "".join(form_markers) + "".join(arrows) + "".join(item_shapes),
               width=width, height=height, title=_text(component.get("title") or "AI 双轴有序位置图"),
               class_="rc-ordinal-position-svg", data_x_axis="ordinal", data_y_axis="ordinal")
    forms_html = tag("section", tag("h4", "产品形态")
                     + tag("ul", "".join(form_cards), class_="rc-form-list"),
                     class_="rc-key-group") if form_cards else ""
    moves_html = tag("section", tag("h4", "窗口位移")
                     + tag("ul", "".join(move_cards), class_="rc-move-list"),
                     class_="rc-key-group") if move_cards else ""
    cards_html = tag("section", tag("h4", "矢量与今日对象")
                     + tag("ul", "".join(cards), class_="rc-position-list"),
                     class_="rc-key-group") if cards else ""
    return _root("ordinal_position_map", component, svg + forms_html + moves_html + cards_html + lane)


# --------------------------------------------------------------------------- #
# Tracking history


def _tracking_history(component: Mapping[str, Any], data: Any) -> str:
    options = options_of(component)
    history_field = _field(component, "history", "history")
    label_field = _field(component, "label", "label")
    field_id_field = _field(component, "field", "field_id")
    source = values_for(data, "fields", "rows", "history", "items")
    grouped: list[dict[str, Any]] = []
    if any(_is_sequence(_get(row, history_field, "entries", "points")) for row in source):
        for index, row in enumerate(source):
            entries = rows(_get(row, history_field, "entries", "points"))
            if entries:
                grouped.append({
                    "label": _text(_get(row, label_field, "name", "field_id", "field"), f"字段 {index + 1}"),
                    "unit": _get(row, "unit", "suffix"),
                    "entries": entries,
                })
    else:
        by_key: dict[str, dict[str, Any]] = {}
        for index, row in enumerate(source):
            key = _text(_get(row, field_id_field, "field", "label", "name"), f"field-{index + 1}")
            if key not in by_key:
                by_key[key] = {"label": _text(_get(row, label_field, "name") or key), "unit": None, "entries": []}
            by_key[key]["entries"].append(row)
        grouped = list(by_key.values())
    grouped = _limited(grouped, options, alias="max_fields")
    if not grouped:
        return _empty("tracking_history", component)
    date_field = _field(component, "date", "asof")
    value_field = _field(component, "value", "value")
    note_field = _field(component, "note", "note")
    source_field = _field(component, "source", "source")
    confidence_field = _field(component, "confidence", "confidence")
    details_field = _field(component, "details", "details")
    digits = _digits(options)
    articles = []
    for field_index, group in enumerate(grouped):
        entries = _limited(group["entries"], options, tail=True, alias="max_points")
        if not entries:
            continue
        label = group["label"]
        suffix = _text(group["unit"] or options.get("value_suffix") or "")
        numeric_values = [num(_get(row, value_field)) for row in entries]
        spark = ""
        if any(value is not None for value in numeric_values):
            spark = _sparkline(numeric_values, width=240, height=52, title=f"{label} 历史变化",
                               class_="rc-step-sparkline", step=True, css_color=color(field_index))
        latest = entries[-1]
        latest_value = _display(_get(latest, value_field), digits, suffix)
        header = tag("header", tag("h4", esc(label)) + tag("span", esc(latest_value), class_="rc-history-latest"),
                     class_="rc-history-header")
        body_rows = []
        has_details = any(_get(row, details_field, "detail") is not None for row in entries)
        for row in entries:
            line = [
                _text(_get(row, date_field, "date", "day", "ts"), "—"),
                _display(_get(row, value_field), digits, suffix),
                _plain(_get(row, note_field, "comment", "description")) or "—",
                _plain(_get(row, source_field)) or "—",
                _plain(_get(row, confidence_field)) or "—",
            ]
            if has_details:
                line.append(_plain(_get(row, details_field, "detail")) or "—")
            body_rows.append(line)
        headers = ["日期", "值", "说明", "来源", "置信度"] + (["详情"] if has_details else [])
        details_open = _flag(options.get("details_open", options.get("open_details")), False)
        details = tag("details", tag("summary", esc(f"历史明细（{len(entries)}）"))
                      + _data_table(headers, body_rows), class_="rc-tracking-details",
                      open="open" if details_open else None)
        articles.append(tag("article", header + spark + details, class_="rc-tracking-field"))
    if not articles:
        return _empty("tracking_history", component)
    return _root("tracking_history", component, tag("div", "".join(articles), class_="rc-tracking-history"))


# --------------------------------------------------------------------------- #
# Master/detail explorer


def _master_detail_explorer(component: Mapping[str, Any], data: Any) -> str:
    options = options_of(component)
    source = _limited(values_for(data, "items", "rows", "objects", "records"), options)
    if not source:
        return _empty("master_detail_explorer", component)
    id_field = _field(component, "id", "id")
    title_field = _field(component, "title", "title")
    summary_field = _field(component, "summary", "summary")
    details_field = _field(component, "details", "details")
    group_field = _field(component, "group", "group")
    tags_field = _field(component, "tags", "tags")
    prepared = []
    used_anchors: set[str] = set()
    for index, row in enumerate(source):
        raw_id = _text(_get(row, id_field, "key", "code") or f"item-{index + 1}")
        base_anchor = "rc-item-" + safe_id(raw_id)
        anchor = base_anchor
        suffix = 2
        while anchor in used_anchors:
            anchor = f"{base_anchor}-{suffix}"
            suffix += 1
        used_anchors.add(anchor)
        facets = dict(row.get("facets")) if isinstance(row.get("facets"), Mapping) else {}
        sort_values = dict(row.get("sort")) if isinstance(row.get("sort"), Mapping) else {}
        group = _text(_get(row, group_field, "category", "section"))
        tags = _get(row, tags_field, "badges")
        facets.setdefault("group", group)
        facets.setdefault("tags", tags)
        sort_values.setdefault("title", _text(_get(row, title_field, "label", "name", "title") or raw_id))
        sort_values.setdefault("input", index)
        prepared.append({
            "id": raw_id, "anchor": anchor,
            "title": _text(_get(row, title_field, "label", "name", "title") or raw_id),
            "summary": _text(_get(row, summary_field, "description", "subtitle")),
            "details": _get(row, details_field, "detail", "body", "content"),
            "group": group, "tags": tags, "facets": facets, "sort": sort_values,
            "index": index, "lazy_url": _text(row.get("lazy_url")),
        })

    def attr_value(value: Any) -> str:
        if isinstance(value, bool):
            return "true" if value else "false"
        if _is_sequence(value):
            return "|".join(_plain(item) for item in value)
        return _plain(value)

    nav_items = []
    detail_items = []
    details_open = _flag(options.get("details_open"), True)
    lazy_loader = options.get("lazy_loader") if isinstance(options.get("lazy_loader"), Mapping) else {}
    lazy_items = lazy_loader.get("items") if isinstance(lazy_loader.get("items"), Mapping) else {}
    lazy_base = _text(lazy_loader.get("base_url"))
    lazy_version = _text(lazy_loader.get("version") or lazy_loader.get("asset_version"))
    for item in prepared:
        data_attrs = {
            "data_item_id": item["id"], "data_group": item["group"] or None,
            "data_tags": attr_value(item["tags"]) or None, "data_index": item["index"],
        }
        for key, value in item["facets"].items():
            data_attrs[f"data_{safe_id(key)}"] = attr_value(value) or None
        for key, value in item["sort"].items():
            data_attrs[f"data_sort_{safe_id(key)}"] = attr_value(value) or None
        nav_content = tag("a", esc(item["title"]), href=f"#{item['anchor']}")
        if item["summary"]:
            nav_content += tag("p", esc(item["summary"]), class_="rc-master-summary")
        if item["group"]:
            nav_content += tag("span", esc(item["group"]), class_="rc-master-group")
        nav_items.append(tag("li", nav_content, class_="rc-master-list-item",
                             data_master_item=item["id"], **data_attrs))
        detail_head = tag("h4", esc(item["title"]))
        if item["group"]:
            detail_head += tag("span", esc(item["group"]), class_="rc-master-group")
        body = tag("p", esc(item["summary"]), class_="rc-master-detail-summary") if item["summary"] else ""
        lazy_url = _text(item.get("lazy_url") or lazy_items.get(item["id"]))
        if lazy_url and lazy_base and not lazy_url.startswith(("http://", "https://", "/")):
            lazy_url = lazy_base.rstrip("/") + "/" + lazy_url.lstrip("/")
        if lazy_url and not lazy_url.startswith(("http://", "https://")):
            if lazy_url.startswith("//") or re.match(r"^[A-Za-z][A-Za-z0-9+.-]*:", lazy_url):
                lazy_url = ""
        if lazy_url and lazy_version:
            lazy_url += ("&" if "?" in lazy_url else "?") + "v=" + lazy_version
        if lazy_url:
            body += tag("div", "选择后加载详细内容。", class_="rc-master-lazy", data_lazy_url=lazy_url)
            body += tag("a", "直接读取详细数据", href=lazy_url, class_="rc-master-lazy-fallback")
        detail_content = _detail_html(item["details"]) if item["details"] is not None else "暂无详细内容"
        body += tag("details", tag("summary", "详细内容")
                    + tag("div", detail_content, class_="rc-master-detail-body"),
                    class_="rc-master-detail", open="open" if details_open else None)
        detail_items.append(tag("article", detail_head + body, id=item["anchor"],
                                class_="rc-master-detail-card", data_detail_for=item["id"], **data_attrs))

    def choices(key: str, configured: Any) -> list[tuple[str, str]]:
        result = []
        if _is_sequence(configured):
            for value in configured:
                if isinstance(value, Mapping):
                    result.append((_text(value.get("value") or value.get("key")), _text(value.get("label") or value.get("value"))))
                else:
                    result.append((_text(value), _text(value)))
        else:
            seen = set()
            for item in prepared:
                raw = item["facets"].get(key, item["sort"].get(key))
                values = raw if _is_sequence(raw) else [raw]
                for value in values:
                    text = attr_value(value)
                    if text and text not in seen:
                        seen.add(text)
                        result.append((text, text))
            result.sort(key=lambda pair: pair[0])
        return [(value, label) for value, label in result if value]

    controls = []
    for spec in _list(options.get("filters")):
        if not isinstance(spec, Mapping):
            continue
        key = safe_id(spec.get("key") or spec.get("field") or spec.get("name"))
        if not key:
            continue
        kind = _text(spec.get("type") or "single")
        label = _text(spec.get("label") or key)
        if kind == "search":
            controls.append(tag("input", "", type="search", placeholder=label,
                                aria_label=label, data_filter_key=key))
            continue
        select_options = [tag("option", "全部", value="__all__")]
        if kind == "boolean":
            select_options += [tag("option", "是", value="true"), tag("option", "否", value="false")]
        else:
            select_options += [tag("option", esc(text), value=value) for value, text in choices(key, spec.get("options"))]
        controls.append(tag("label", esc(label) + tag("select", "".join(select_options),
                                                       multiple="multiple" if kind == "multi" else None,
                                                       data_filter_key=key), class_="rc-filter-field"))
    sort_modes = choices("title", options.get("sort_modes")) if _is_sequence(options.get("sort_modes")) else []
    if sort_modes:
        select_options = [tag("option", esc(label), value=safe_id(value)) for value, label in sort_modes]
        controls.append(tag("label", "排序" + tag("select", "".join(select_options), data_sort_mode="sort")))
    group_modes = choices("group", options.get("group_modes")) if _is_sequence(options.get("group_modes")) else []
    if group_modes:
        select_options = [tag("option", esc(label), value=safe_id(value)) for value, label in group_modes]
        controls.append(tag("label", "分组" + tag("select", "".join(select_options), data_group_mode="group")))
    page_size = max(1, int(num(options.get("page_size")) or 120))
    if len(prepared) > page_size:
        controls.append(tag("button", "再显示", type="button", data_more="true", class_="rc-master-more"))
    nav = tag("nav", tag("ol", "".join(nav_items)), class_="rc-master-list", aria_label="对象目录")
    details = tag("div", "".join(detail_items), class_="rc-master-details")
    filters = tag("div", "".join(controls)
                  + tag("div", "没有匹配对象", hidden="hidden", data_filter_empty="true"),
                  class_="rc-master-filters", data_filters="master-detail")
    layout = tag("div", nav + details, class_="rc-master-detail-layout")
    return _root("master_detail_explorer", component, filters + layout,
                 data_explorer="master-detail", data_page_size=page_size,
                 data_detail_layout=_text(options.get("detail_layout") or "sticky"),
                 data_initial_select=_text(options.get("initial_select") or "first"))


# --------------------------------------------------------------------------- #
# Dashboard deck and public dispatch


_DECK_SECTION_TYPES = frozenset({
    "ohlcv_chart", "metric_row_board", "valuation_band", "credit_curve",
    "credit_ladder", "ordinal_position_map", "tracking_history", "master_detail_explorer",
    "card_grid", "status_badge", "metric_grid", "data_table", "stacked_bar",
    "event_calendar", "callout",
})
_DECK_ALIASES = {
    "summary": "card_grid",
    "signals": "card_grid",
    "health": "status_badge",
    "kpi": "metric_grid",
    "table": "data_table",
    "composition": "stacked_bar",
    "calendar": "event_calendar",
}


def _dashboard_deck(component: Mapping[str, Any], data: Any) -> str:
    options = options_of(component)
    descriptors: list[Any] = []
    if isinstance(data, Mapping) and _is_sequence(data.get("sections")):
        descriptors = _list(data.get("sections"))
    elif _is_sequence(data) and all(isinstance(item, Mapping) for item in data):
        descriptors = _list(data)
    elif _is_sequence(options.get("sections")):
        descriptors = _list(options.get("sections"))
    if not descriptors:
        return _empty("dashboard_deck", component)

    order = options.get("section_order") or (data.get("section_order") if isinstance(data, Mapping) else None)
    indexed = list(enumerate(descriptors))
    if _is_sequence(order) and order:
        ordered = []
        used = set()
        for wanted in order:
            for index, descriptor in indexed:
                if index in used or not isinstance(descriptor, Mapping):
                    continue
                child = descriptor.get("component") if isinstance(descriptor.get("component"), Mapping) else {}
                semantic = _text(descriptor.get("type") or child.get("type"))
                keys = {semantic, _DECK_ALIASES.get(semantic, semantic),
                        _text(descriptor.get("id") or descriptor.get("key"))}
                if _text(wanted) in keys:
                    ordered.append((index, descriptor))
                    used.add(index)
                    break
        indexed = ordered

    rendered = []
    for index, descriptor in indexed:
        if not isinstance(descriptor, Mapping):
            continue
        child = dict(descriptor.get("component")) if isinstance(descriptor.get("component"), Mapping) else {}
        semantic = _text(descriptor.get("type") or child.get("type"))
        kind = _DECK_ALIASES.get(semantic, semantic)
        if kind not in _DECK_SECTION_TYPES:
            continue
        child["type"] = kind
        for key in ("title", "subtitle", "id"):
            if key in descriptor:
                child[key] = descriptor[key]
        for key in ("options", "encoding"):
            if isinstance(descriptor.get(key), Mapping):
                merged = dict(child.get(key)) if isinstance(child.get(key), Mapping) else {}
                merged.update(descriptor[key])
                child[key] = merged
        if semantic == "signals" and num(options.get("max_signals")) is not None:
            child_options = dict(child.get("options") or {})
            child_options["max_items"] = int(num(options["max_signals"]))
            child["options"] = child_options
        if "data" in descriptor:
            child_data = descriptor["data"]
        else:
            key = descriptor.get("data_key") or descriptor.get("key") or kind
            child_data = data.get(key, {}) if isinstance(data, Mapping) else {}
        from .component_renderer import render_component
        child_html = render_component(child, child_data)
        rendered.append(tag("div", child_html, class_="rc-deck-section",
                            data_section_type=semantic, data_section_index=index))
        if len(rendered) >= int(num(options.get("max_sections")) or 100):
            break
    if not rendered:
        return _empty("dashboard_deck", component, "暂无可组合的 section")
    density = safe_id(options.get("density") or options.get("layout") or "normal")
    deck = tag("div", "".join(rendered), class_=f"rc-deck-grid rc-deck-{density}", data_layout=density)
    return _root("dashboard_deck", component, deck,
                 data_source_transform=_plain(options.get("source_transform")) or None)


_RENDERERS: dict[str, Callable[[Mapping[str, Any], Any], str]] = {
    "ohlcv_chart": _ohlcv_chart,
    "metric_row_board": _metric_row_board,
    "valuation_band": _valuation_band,
    "credit_curve": _credit_curve,
    "credit_ladder": _credit_ladder,
    "ordinal_position_map": _ordinal_position_map,
    "tracking_history": _tracking_history,
    "master_detail_explorer": _master_detail_explorer,
    "dashboard_deck": _dashboard_deck,
}


def render(component: dict, data: Any) -> str:
    """Render one declared component as self-contained static HTML/SVG.

    ``type`` selects the renderer, ``encoding`` maps semantic roles to input
    fields, and ``options`` controls presentation.  Unknown types fail loudly;
    empty or unusable datasets produce a visible ``rc-empty`` state instead.
    """
    if not isinstance(component, Mapping):
        raise TypeError("component must be a dict-like mapping")
    kind = component.get("type")
    if not kind:
        raise ValueError("component.type is required")
    renderer = _RENDERERS.get(_text(kind))
    if renderer is None:
        raise ValueError(f"unsupported composite component type: {kind!r}")
    return renderer(component, data)


EXAMPLES: dict[str, dict] = {
    "ohlcv_chart": {
        "component": {"type": "ohlcv_chart", "title": "两日行情", "options": {"ma_periods": [2]}},
        "data": {
            "rows": [
                {"date": "2026-10-22", "open": 10, "high": 12, "low": 9, "close": 11, "amount": 120},
                {"date": "2026-10-23", "open": 11, "high": 13, "low": 10, "close": 12, "amount": 160},
            ],
            "events": [{"date": "2026-10-23", "label": "公告"}],
        },
    },
    "metric_row_board": {
        "component": {"type": "metric_row_board"},
        "data": [{"label": "完成率", "value": 80, "unit": "%", "progress": 0.8,
                  "delta": 5, "delta_unit": " pct", "sparkline": [60, 72, 80], "badges": ["本期"]}],
    },
    "valuation_band": {
        "component": {"type": "valuation_band", "options": {"bands": ["lower", "upper"]}},
        "data": [
            {"date": "2026-10-22", "close": 11, "lower": 9, "upper": 14},
            {"date": "2026-10-23", "close": 12, "lower": 10, "upper": 15},
        ],
    },
    "credit_curve": {
        "component": {"type": "credit_curve"},
        "data": [{"term": 1, "rate": 1.8}, {"term": 5, "rate": 2.5}],
    },
    "credit_ladder": {
        "component": {"type": "credit_ladder", "options": {"value_suffix": " 亿"}},
        "data": [{"label": "1年内", "amount": 3}, {"label": "1-3年", "amount": 5}],
    },
    "ordinal_position_map": {
        "component": {"type": "ordinal_position_map"},
        "data": {
            "x_stages": [{"id": 1, "label": "辅助"}, {"id": 2, "label": "代理"}],
            "y_stages": [{"id": 1, "label": "试点"}, {"id": 2, "label": "规模化"}],
            "items": [{"id": "assistant", "name": "研发助手", "x_stage": 2, "y_stage": 2,
                       "completion": 0.6}],
            "moves": [{"id": "assistant", "name": "研发助手", "from_score": 1,
                       "date": "2026-10-26"}],
        },
    },
    "tracking_history": {
        "component": {"type": "tracking_history"},
        "data": {"fields": [{"label": "毛利率", "unit": "%", "history": [
            {"asof": "2026-09-30", "value": 20, "note": "首次记录"},
            {"asof": "2026-10-31", "value": 22, "note": "定期复核"},
        ]}]},
    },
    "master_detail_explorer": {
        "component": {"type": "master_detail_explorer"},
        "data": {"items": [{"id": "one", "title": "跟踪对象", "summary": "当前摘要",
                            "details": {"依据": "原始记录", "下一步": "继续复核"}}]},
    },
    "dashboard_deck": {
        "component": {"type": "dashboard_deck", "title": "跟踪面板"},
        "data": {"section_order": ["metric_row_board"], "sections": [{
            "type": "metric_row_board", "title": "关键指标",
            "data": [{"label": "待复核", "value": 1, "unit": " 项"}],
        }]},
    },
}

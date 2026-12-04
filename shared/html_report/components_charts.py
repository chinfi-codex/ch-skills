"""Build-time SVG chart components.

The module deliberately keeps geometry in two small kernels (lines and bars).
The public contract is ``render(component, data)``; components contain an id,
a type, optional encoding/options, and data is normally a sequence of mappings
(or ``{"rows": [...]}``).  No browser code is needed to read the resulting
visual: paths, labels, legends, and even window-switching hooks are emitted as
ordinary SVG/HTML.
"""

from __future__ import annotations

import math
from collections import OrderedDict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Callable

from .component_registry import get_component_spec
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
    padded_domain,
    points_path,
    rows,
    safe_id,
    scale,
    svg_text,
    tag,
)


CHART_TYPES = (
    "line_chart", "normalized_line", "xy_line_chart", "log_line_chart",
    "line_area_combo", "sparkline", "bar_chart", "diverging_bar",
    "ranked_bar", "stacked_bar", "stacked_area", "progress_scale",
    "scatter_plot", "heat_wall", "range_band", "small_multiples",
    "reference_overlay",
)

# These are theme semantics, not a pass-through for CSS.  In particular, do
# not turn a user supplied ``red``/``url(...)``/``var(--anything)`` into SVG.
_SEMANTIC_COLORS = frozenset({
    "accent", "violet", "cyan", "orange", "pos", "neg", "warn", "ink-1",
    "ink-2", "ink-3", "ink-4", "blue", "green", "red", "purple", "yellow",
    "clay", "muted", "surface", "surface-2", "surface-3", "line-1", "line-2",
    "g-blue", "g-green", "g-red", "g-purple", "g-teal", "g-amber",
})
_SEMANTIC_VARS = frozenset(f"var(--{name})" for name in _SEMANTIC_COLORS)
# Bare names are deliberately limited to the shared categorical palette.  A
# generic CSS color such as ``red`` is only accepted in explicit var() form
# when the theme registers that semantic variable.
_PALETTE_NAMES = frozenset({"accent", "violet", "cyan", "orange", "pos", "neg", "warn", "ink-3"})


def _resolve_color(value: Any, index: int = 0) -> str:
    """Resolve a palette slot or an explicitly registered semantic variable."""
    if value is None:
        return color(index)
    if isinstance(value, int) and not isinstance(value, bool):
        return color(value)
    if isinstance(value, str):
        candidate = value.strip()
        if candidate in _PALETTE_NAMES:
            return f"var(--{candidate})"
        if candidate in _SEMANTIC_VARS:
            return candidate
    raise ValueError("color must be a palette name or registered semantic var")


def _signed_color(component: Mapping[str, Any], value: float, neutral: str) -> str:
    """Use market red/green only when the caller explicitly requests it."""
    semantics = str(component.get("color_semantics") or "semantic").lower()
    if semantics not in {"semantic", "cn_market", "us_market"}:
        raise ValueError("color_semantics must be semantic, cn_market or us_market")
    if semantics == "semantic" or value == 0:
        return neutral
    if semantics == "cn_market":
        return "var(--red)" if value > 0 else "var(--green)"
    return "var(--green)" if value > 0 else "var(--red)"


def _colors(component: Mapping[str, Any]) -> tuple[str, ...]:
    options = options_of(component)
    supplied = options.get("palette", options.get("colors"))
    if supplied is None and "color" in options:
        supplied = [options["color"]]
    if supplied is None:
        return tuple(PALETTE)
    if isinstance(supplied, str) or isinstance(supplied, int):
        supplied = [supplied]
    if not isinstance(supplied, Sequence) or isinstance(supplied, (bytes, bytearray)):
        raise ValueError("color palette must be a sequence of palette names")
    if not supplied:
        raise ValueError("color palette must not be empty")
    return tuple(_resolve_color(item, index) for index, item in enumerate(supplied))


def _dimension(component: Mapping[str, Any], name: str, default: float,
               minimum: float = 48, maximum: float = 2400) -> float:
    value = num(options_of(component).get(name))
    if value is None:
        return default
    return max(minimum, min(maximum, value))


def _namespace(component: Mapping[str, Any], suffix: str = "") -> str:
    base = safe_id(component.get("id") or component.get("name") or "chart")
    return base + (f"-{safe_id(suffix)}" if suffix else "")


def _data_rows(data: Any) -> list[dict[str, Any]]:
    if isinstance(data, Mapping):
        for key in ("rows", "data", "values", "points", "items"):
            if key in data:
                return rows(data[key])
        # Accept one row as a convenience, while special mappings such as
        # progress_scale and reference_overlay are handled by their renderers.
        if any(key in data for key in ("x", "y", "label", "value", "low", "high")):
            return [dict(data)]
        return []
    return rows(data)


def _is_sequence(value: Any) -> bool:
    return isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray))


def _series_descriptors(value: Any) -> list[Any]:
    if isinstance(value, Mapping):
        if any(key in value for key in ("points", "rows", "values", "data")):
            return [value]
        return [
            ({**item, "name": str(item.get("name", key))}
             if isinstance(item, Mapping) and any(field in item for field in ("points", "rows", "values", "data"))
             else {"name": str(key), "values": item})
            for key, item in value.items()
        ]
    if _is_sequence(value):
        items = list(value)
        if items and all(not isinstance(item, Mapping) for item in items):
            return [{"name": "value", "values": items}]
        return items
    return []


def _value_rows(values: Any, name: str, categories: Sequence[Any], *, bar: bool) -> list[dict[str, Any]]:
    """Expand a series descriptor into the long-form rows used by the kernels."""
    if isinstance(values, Mapping):
        if any(key in values for key in ("x", "y", "label", "date", "value", "low", "high")):
            items = [values]
        else:
            items = [
                ({"label": key, "value": item} if bar else {"x": key, "y": item})
                for key, item in values.items()
            ]
    elif _is_sequence(values):
        items = list(values)
    elif values is None:
        items = []
    else:
        items = [values]
    result = []
    for index, item in enumerate(items):
        category = categories[index] if index < len(categories) else index
        if isinstance(item, Mapping):
            row = dict(item)
            if not any(key in row for key in ("x", "label", "date", "category")) and index < len(categories):
                row["label" if bar else "x"] = category
        else:
            row = {"label": category, "value": item} if bar else {"x": category, "y": item}
        if name and not any(key in row for key in ("series", "group")):
            row["series"] = name
        result.append(row)
    return result


def _canonical_data(component: Mapping[str, Any], data: Any, kind: str) -> Any:
    """Accept the registry's compact series form as well as long-form rows.

    This is an input adapter only: every form ends up in the same line/bar
    kernels.  It also makes an EXAMPLES envelope safe to pass directly to the
    registry's generic conformance runner.
    """
    if isinstance(data, Mapping) and isinstance(data.get("component"), Mapping) and "data" in data:
        data = data["data"]
    if kind == "sparkline":
        values = data.get("values") if isinstance(data, Mapping) and "values" in data else data
        if _is_sequence(values) and all(not isinstance(item, Mapping) for item in values):
            return {"rows": [{"x": index, "y": item} for index, item in enumerate(values)]}
    if not isinstance(data, Mapping):
        return data
    if "data" in data and isinstance(data["data"], Mapping) and not any(
            key in data for key in ("rows", "points", "series", "categories", "panels", "groups")):
        nested = dict(data["data"])
        if "references" in data:
            nested["references"] = data["references"]
        return _canonical_data(component, nested, kind)
    if kind == "range_band" and "band" in data and "rows" not in data:
        band = data["band"]
        if isinstance(band, Mapping) and any(key in band for key in ("x", "low", "high", "min", "max")):
            band = [band]
        result = dict(data)
        result["rows"] = rows(band)
        return result
    if kind == "heat_wall" and "groups" in data and "rows" not in data:
        supplied = data["groups"]
        if isinstance(supplied, Mapping):
            supplied = [{"label": key, "cells": value} for key, value in supplied.items()]
        result = []
        for group in _series_descriptors(supplied):
            if not isinstance(group, Mapping):
                continue
            group_name = str(group.get("label", group.get("name", group.get("group", "group"))))
            cells = group.get("cells", group.get("rows", group.get("values", [])))
            if isinstance(cells, Mapping) and not any(key in cells for key in ("x", "y", "value")):
                cells = [{"x": key, "value": value} for key, value in cells.items()]
            if isinstance(cells, Mapping):
                cells = [cells]
            for cell in rows(cells):
                row = dict(cell)
                row.setdefault("y", group_name)
                result.append(row)
        output = dict(data)
        output["rows"] = result
        return output
    if kind == "small_multiples" and "panels" in data and "rows" not in data:
        supplied = data["panels"]
        if isinstance(supplied, Mapping):
            supplied = [{"name": key, "data": value} for key, value in supplied.items()]
        output = dict(data)
        all_rows: list[dict[str, Any]] = []
        panel_windows: list[str] = []
        default_chart = str(options_of(component).get("chart_type", options_of(component).get("chart", "line_chart")))
        for index, panel in enumerate(rows(supplied)):
            panel_name = str(panel.get("name", panel.get("label", panel.get("id", index + 1))))
            panel_data = panel.get("rows", panel.get("data", panel.get("points")))
            if panel_data is None and "series" in panel:
                panel_data = {"series": panel["series"]}
            panel_kind = str(panel.get("chart_type", default_chart))
            canonical = _canonical_data(component, panel_data, panel_kind)
            for row in _data_rows(canonical):
                row = dict(row)
                row.setdefault("series", panel_name)
                if panel.get("window") is not None:
                    row.setdefault("window", panel["window"])
                all_rows.append(row)
            if panel.get("window") is not None:
                panel_windows.append(str(panel["window"]))
        output["rows"] = all_rows
        if panel_windows and "windows" not in output:
            output["windows"] = list(dict.fromkeys(panel_windows))
        return output
    series_key = "segments" if kind == "stacked_bar" else "bands" if kind == "stacked_area" else "series"
    if series_key in data and "rows" not in data:
        supplied = data[series_key]
        if _is_sequence(supplied) and supplied and all(
                isinstance(item, Mapping) and not any(key in item for key in ("points", "rows", "values", "data"))
                and any(key in item for key in ("x", "label", "date", "category")) for item in supplied):
            result = dict(data)
            result["rows"] = rows(supplied)
            return result
        categories = data.get("categories", data.get("times", data.get("x", [])))
        categories = list(categories) if _is_sequence(categories) else []
        bar = kind in {"bar_chart", "stacked_bar", "diverging_bar", "ranked_bar"}
        expanded: list[dict[str, Any]] = []
        for descriptor in _series_descriptors(supplied):
            if isinstance(descriptor, Mapping):
                name = str(descriptor.get("name", descriptor.get("label", descriptor.get("series", "value"))))
                values = descriptor.get("points", descriptor.get("rows", descriptor.get("values", descriptor.get("data"))))
            else:
                name, values = "value", descriptor
            expanded.extend(_value_rows(values, name, categories, bar=bar))
        result = dict(data)
        result["rows"] = expanded
        return result
    return data


def _alias(row: Mapping[str, Any], key: str, *aliases: str) -> Any:
    if key in row:
        return row.get(key)
    for alias in aliases:
        if alias in row:
            return row.get(alias)
    return None


def _label(value: Any) -> str:
    if isinstance(value, float):
        return fmt(value, 4)
    return str(value)


def _nice_ticks(lo: float, hi: float, count: int = 5) -> list[float]:
    if not math.isfinite(lo) or not math.isfinite(hi):
        return []
    if hi <= lo:
        return [lo]
    rough = (hi - lo) / max(2, count - 1)
    magnitude = 10 ** math.floor(math.log10(rough))
    step = magnitude * 10
    for multiplier in (1, 2, 2.5, 5, 10):
        if rough <= magnitude * multiplier:
            step = magnitude * multiplier
            break
    first = math.ceil(lo / step - 1e-10) * step
    result = []
    value = first
    for _ in range(100):
        if value > hi + step * 1e-8:
            break
        result.append(0.0 if abs(value) < step * 1e-9 else value)
        value += step
    if not result:
        return [lo, hi]
    return result


def _category_indices(size: int, maximum: int = 6) -> list[int]:
    if size <= maximum:
        return list(range(size))
    step = math.ceil((size - 1) / (maximum - 1))
    result = list(range(0, size, step))
    if result[-1] != size - 1:
        result.append(size - 1)
    return result


@dataclass
class _LineSeries:
    name: str
    values: list[float | None]
    raw: list[float | None]
    lows: list[float | None] | None = None
    highs: list[float | None] | None = None
    lower: list[float | None] | None = None
    upper: list[float | None] | None = None


@dataclass
class _LineData:
    categories: list[Any]
    series: list[_LineSeries]
    numeric_x: bool


@dataclass(frozen=True)
class _Frame:
    width: float
    height: float
    left: float
    right: float
    top: float
    bottom: float

    @property
    def plot_width(self) -> float:
        return max(1.0, self.right - self.left)

    @property
    def plot_height(self) -> float:
        return max(1.0, self.bottom - self.top)


def _label_width(value: Any) -> float:
    return sum(11.5 if ord(character) > 0x2E7F else 6.4 for character in str(value))


def _frame(width: float, height: float, *, series_count: int = 1,
           spark: bool = False, horizontal: bool = False,
           panel_title: str | None = None) -> _Frame:
    top = 8 if spark else 18
    if series_count > 1 and not spark:
        top += 20
    if panel_title:
        top += 18
    left = 8 if spark else (90 if horizontal else 54)
    bottom = height - (9 if spark else 32)
    return _Frame(width, height, left, width - 12, top, max(top + 1, bottom))


def _svg(component: Mapping[str, Any], body: str, width: float, height: float,
         namespace: str, kind: str, *, y_scale: str = "linear",
         class_name: str = "", title: str | None = None,
         embedded: bool = False, x: float | None = None, y: float | None = None,
         window: str | None = None) -> str:
    title_text = title or str(component.get("title") or kind.replace("_", " "))
    title_id = f"{namespace}-title"
    desc_id = f"{namespace}-desc"
    values: dict[str, Any] = {
        "id": f"{namespace}-svg", "xmlns": "http://www.w3.org/2000/svg",
        "viewBox": f"0 0 {width:.2f} {height:.2f}",
        "width": f"{width:.2f}", "height": f"{height:.2f}",
        "role": "img", "aria_labelledby": f"{title_id} {desc_id}",
        "data_y_scale": y_scale,
        "class_": f"rc-chart-svg rc-{kind}-svg {class_name}".strip(),
    }
    if embedded:
        values.update(x=x, y=y)
    if window is not None:
        values["data_window_panel"] = window
    content = (
        tag("title", esc(title_text), id=title_id)
        + tag("desc", esc(f"Static {kind} chart rendered without JavaScript."), id=desc_id)
        + body
    )
    return tag("svg", content, **values)


def _figure(component: Mapping[str, Any], content: str, kind: str,
            namespace: str, *, controls: str = "") -> str:
    caption = ""
    title = component.get("title")
    note = component.get("caption") or options_of(component).get("caption")
    if title or note:
        caption = tag(
            "figcaption",
            (tag("strong", esc(title)) if title else "")
            + (tag("span", esc(note)) if note else ""),
            class_="rc-chart-caption",
        )
    return tag(
        "figure", controls + content + caption,
        id=f"{namespace}-figure", class_=f"rc-chart rc-chart-{kind}",
        data_chart_type=kind,
    )


def _empty(component: Mapping[str, Any], kind: str, namespace: str,
           reason: str = "暂无可绘制数据") -> str:
    return _figure(component, empty_state(reason), kind, namespace)


def _legend(series: Sequence[_LineSeries], colors: Sequence[str], frame: _Frame) -> str:
    if len(series) < 2:
        return ""
    parts = []
    x = frame.left
    for index, item in enumerate(series):
        parts.append(empty_tag("rect", x=x, y=3, width=9, height=9,
                               rx=2, fill=colors[index % len(colors)]))
        parts.append(svg_text(x + 13, 11, item.name, size=10, fill="var(--ink-2)"))
        x += max(48, 16 + len(item.name) * 6.2)
    return tag("g", "".join(parts), class_="rc-legend")


def _clip(namespace: str, frame: _Frame) -> str:
    return tag("clipPath", empty_tag(
        "rect", x=frame.left, y=frame.top, width=frame.plot_width,
        height=frame.plot_height,
    ), id=f"{namespace}-clip")


def _axis_markup(frame: _Frame, categories: Sequence[Any], xdomain: tuple[float, float],
                 numeric_x: bool, xpos: Callable[[Any], float],
                 ydomain: tuple[float, float], *, log_y: bool = False) -> str:
    parts: list[str] = []
    if log_y:
        first_exp = math.ceil(ydomain[0] - 1e-9)
        last_exp = math.floor(ydomain[1] + 1e-9)
        if 0 <= last_exp - first_exp <= 6:
            yticks = [(float(exp), fmt(10 ** exp, 3))
                      for exp in range(first_exp, last_exp + 1)]
        else:
            yticks = [(value, fmt(10 ** value, 3))
                      for value in _nice_ticks(ydomain[0], ydomain[1])]
    else:
        yticks = [(value, fmt(value, 2))
                  for value in _nice_ticks(ydomain[0], ydomain[1])]
    for value, label in yticks:
        yy = scale(ydomain, (frame.bottom, frame.top), value)
        parts.append(empty_tag("line", x1=frame.left, x2=frame.right, y1=yy, y2=yy,
                               stroke="var(--line-1)", stroke_width=0.7,
                               class_="rc-grid-line"))
        parts.append(svg_text(frame.left - 7, yy + 3, label, anchor="end",
                              class_="rc-axis-tick"))
    parts.append(empty_tag("line", x1=frame.left, x2=frame.right,
                           y1=frame.bottom, y2=frame.bottom,
                           stroke="var(--line-2)", stroke_width=0.9,
                           class_="rc-axis-line"))
    if numeric_x:
        xticks = [(value, fmt(value, 2)) for value in _nice_ticks(*xdomain)]
    else:
        xticks = [(categories[index], _label(categories[index]))
                  for index in _category_indices(len(categories))]
    for value, label in xticks:
        xx = xpos(value)
        parts.append(empty_tag("line", x1=xx, x2=xx, y1=frame.bottom,
                               y2=frame.bottom + 4, stroke="var(--line-2)",
                               stroke_width=0.8, class_="rc-axis-tick-mark"))
        parts.append(svg_text(xx, frame.bottom + 17, label, anchor="middle",
                              class_="rc-axis-tick"))
    return "".join(parts)


def _segments(values: Sequence[float | None]) -> list[list[int]]:
    result: list[list[int]] = []
    current: list[int] = []
    for index, value in enumerate(values):
        if value is None:
            if current:
                result.append(current)
                current = []
        else:
            current.append(index)
    if current:
        result.append(current)
    return result


def _normalized_window_data(component: Mapping[str, Any], data: Any) -> Any:
    """Apply an inclusive x window before normalization and base selection."""
    options = options_of(component)
    window = options.get("window", "all")
    if window is None or (isinstance(window, str) and window.strip().lower() in {"", "all", "*"}):
        return data
    start = end = None
    if isinstance(window, Mapping):
        start = _alias(window, "start", "from", "start_date", "min")
        end = _alias(window, "end", "to", "end_date", "max")
        if start is None and end is None and window.get("date") is not None:
            start = end = window.get("date")
    elif _is_sequence(window) and len(window) == 2:
        start, end = window
    else:
        raise ValueError("normalized_line window must be 'all', a start/end mapping, or a pair")
    if start is None and end is None:
        raise ValueError("normalized_line window requires a start or end boundary")

    def compare(left: Any, right: Any) -> int:
        left_number, right_number = num(left), num(right)
        if left_number is not None and right_number is not None:
            return (left_number > right_number) - (left_number < right_number)
        left_text, right_text = str(left), str(right)
        return (left_text > right_text) - (left_text < right_text)

    x_key = field_name(component, "x", "x")

    def inside(row: Mapping[str, Any]) -> bool:
        value = _alias(row, x_key, "x", "label", "date", "category")
        if value is None:
            return False
        return ((start is None or compare(value, start) >= 0)
                and (end is None or compare(value, end) <= 0))

    if isinstance(data, Mapping):
        for key in ("rows", "data", "values", "points", "items"):
            if key in data:
                result = dict(data)
                result[key] = [row for row in rows(data[key]) if inside(row)]
                return result
    return [row for row in _data_rows(data) if inside(row)]


def _prepare_line(component: Mapping[str, Any], data: Any, *, x_default: str = "x",
                  y_default: str = "y", numeric_x: bool = False,
                  normalize: bool = False, log_y: bool = False,
                  band: bool = False) -> _LineData:
    source = _data_rows(data)
    options = options_of(component)
    base_mode = "window_start"
    normalized_base = 100.0
    fixed_base: float | None = None
    base_date: Any = None
    if normalize:
        base_mode = str(options.get("base_mode", "window_start")).strip().lower()
        if base_mode not in {"window_start", "fixed", "date"}:
            raise ValueError("normalized_line base_mode must be window_start, fixed or date")
        if base_mode == "fixed":
            fixed_base = num(options.get("base"))
            if fixed_base is None or fixed_base <= 0:
                raise ValueError("normalized_line fixed base must be a positive number")
        elif base_mode == "date":
            base_date = options.get("base")
            if base_date is None:
                raise ValueError("normalized_line date base must identify an x value")
        else:
            normalized_base = num(options.get("base", 100.0))
            if normalized_base is None or normalized_base <= 0:
                raise ValueError("normalized_line base must be positive")
    x_key = field_name(component, "x", x_default)
    y_key = field_name(component, "y", y_default)
    series_key = field_name(component, "series", "series")
    if not any(x_key in row for row in source):
        for candidate in (x_default, "x", "label", "date", "category"):
            if any(candidate in row for row in source):
                x_key = candidate
                break
    if not any(y_key in row for row in source):
        for candidate in (y_default, "y", "value"):
            if any(candidate in row for row in source):
                y_key = candidate
                break
    low_key = field_name(component, "low", "low")
    high_key = field_name(component, "high", "high")
    has_x = any(x_key in row or "x" in row or "label" in row for row in source)
    categories: list[Any] = []
    grouped: OrderedDict[str, dict[Any, dict[str, Any]]] = OrderedDict()
    for index, row in enumerate(source):
        raw_x = _alias(row, x_key, "x", "label", "date", "category")
        if raw_x is None and not has_x:
            raw_x = index
        if raw_x is None:
            continue
        if numeric_x:
            x_value = num(raw_x)
            if x_value is None:
                raise ValueError("numeric x values are required for this chart")
            category: Any = x_value
        else:
            category = str(raw_x)
        if category not in categories:
            categories.append(category)
        raw_name = _alias(row, series_key, "series", "group")
        name = str(raw_name) if raw_name is not None else str(
            options_of(component).get("series_label") or y_key
        )
        value = num(_alias(row, y_key, "y", "value"))
        if log_y and value is not None and value <= 0:
            raise ValueError("log_line_chart requires positive y values")
        low = num(_alias(row, low_key, "min", "lower")) if band else None
        high = num(_alias(row, high_key, "max", "upper")) if band else None
        if low is not None and high is not None and low > high:
            raise ValueError("range_band low must not exceed high")
        cell = {
            "value": value, "low": low, "high": high,
            "center": y_key in row or "y" in row or "value" in row,
        }
        grouped.setdefault(name, {})[category] = cell
    if numeric_x:
        categories.sort()
    if normalize and grouped and options.get("shared_x", True):
        common_categories = set(next(iter(grouped.values())))
        for cells in grouped.values():
            common_categories.intersection_update(cells)
        categories = [category for category in categories if category in common_categories]
    shared_base_category: Any = None
    if normalize and grouped and base_mode == "date":
        if numeric_x:
            shared_base_category = num(base_date)
            if shared_base_category is None:
                raise ValueError("normalized_line date base must be numeric for a numeric x axis")
        else:
            shared_base_category = str(base_date)
        if shared_base_category not in categories:
            raise ValueError("normalized_line base date must be inside the filtered shared x axis")
    elif normalize and grouped and base_mode == "window_start":
        shared_base_category = next((
            category for category in categories
            if all(category in grouped[name] and grouped[name][category]["value"] is not None
                   for name in grouped)
        ), None)
        if shared_base_category is None:
            raise ValueError("normalized_line requires a common base date with values for every series")
    result: list[_LineSeries] = []
    for name, cells in grouped.items():
        values: list[float | None] = []
        lows: list[float | None] = []
        highs: list[float | None] = []
        for category in categories:
            cell = cells.get(category)
            if cell is None:
                values.append(None)
                lows.append(None)
                highs.append(None)
                continue
            value = cell["value"]
            if band and not cell["center"] and cell["low"] is not None and cell["high"] is not None:
                value = (cell["low"] + cell["high"]) / 2
            values.append(value)
            lows.append(cell["low"])
            highs.append(cell["high"])
        original = list(values)
        if normalize:
            if base_mode == "fixed":
                base = fixed_base
            else:
                base_cell = cells.get(shared_base_category)
                base = base_cell["value"] if base_cell is not None else None
            if base is None:
                raise ValueError("normalized_line requires a base value for every series")
            if base <= 0:
                raise ValueError("normalized_line requires a positive base value")
            values = [None if value is None else value / base * normalized_base
                      for value in values]
        result.append(_LineSeries(name, values, original,
                                  lows if band else None, highs if band else None))
    return _LineData(categories, result, numeric_x)


def _references(component: Mapping[str, Any], data: Any) -> list[dict[str, Any]]:
    options = options_of(component)
    if "references" in options:
        supplied = options["references"]
    elif "references" in component:
        supplied = component["references"]
    elif isinstance(data, Mapping):
        supplied = data.get("references", [])
    else:
        supplied = []
    if isinstance(supplied, Mapping):
        supplied = [supplied]
    if not isinstance(supplied, Sequence) or isinstance(supplied, (str, bytes, bytearray)):
        return []
    return [dict(item) for item in supplied if isinstance(item, Mapping)]


def _reference_axis(reference: Mapping[str, Any]) -> str:
    axis = str(reference.get("axis") or "").lower()
    if axis in ("x", "y"):
        return axis
    return "x" if "x" in reference and "y" not in reference else "y"


def _reference_value(reference: Mapping[str, Any], axis: str) -> Any:
    if "value" in reference:
        return reference.get("value")
    return reference.get(axis)


def _reference_marks(references: Sequence[Mapping[str, Any]], frame: _Frame,
                     namespace: str, xpos: Callable[[Any], float],
                     ypos: Callable[[float], float], *, numeric_x: bool,
                     categories: Sequence[Any], log_y: bool) -> str:
    parts: list[str] = []
    for index, reference in enumerate(references):
        axis = _reference_axis(reference)
        raw_value = _reference_value(reference, axis)
        if axis == "y":
            value = num(raw_value)
            if value is None:
                raise ValueError("reference y value must be numeric")
            if log_y and value <= 0:
                raise ValueError("log reference values must be positive")
            position = ypos(value)
            line = empty_tag(
                "line", x1=frame.left, x2=frame.right, y1=position, y2=position,
                stroke=_resolve_color(reference.get("color"), index + 2),
                stroke_width=1.1, stroke_dasharray="5 4", class_="rc-reference-line",
                data_axis="y", data_value=value, data_overlay_id=reference.get("overlay_id"),
            )
            label = reference.get("label")
            if label is not None:
                line += svg_text(frame.right - 4, position - 4, label, anchor="end",
                                 fill="var(--ink-2)", size=10, class_="rc-reference-label")
            parts.append(line)
        else:
            value = num(raw_value) if numeric_x else raw_value
            if numeric_x and value is None:
                raise ValueError("reference x value must be numeric")
            if not numeric_x and str(value) not in {str(item) for item in categories}:
                continue
            position = xpos(value)
            line = empty_tag(
                "line", x1=position, x2=position, y1=frame.top, y2=frame.bottom,
                stroke=_resolve_color(reference.get("color"), index + 2),
                stroke_width=1.1, stroke_dasharray="5 4", class_="rc-reference-line",
                data_axis="x", data_value=value, data_overlay_id=reference.get("overlay_id"),
            )
            label = reference.get("label")
            if label is not None:
                line += svg_text(position + 4, frame.top + 12, label,
                                 fill="var(--ink-2)", size=10, class_="rc-reference-label")
            parts.append(line)
    return "".join(parts)


def _line_kernel(component: Mapping[str, Any], data: Any, *, kind: str,
                 namespace: str, numeric_x: bool = False, normalize: bool = False,
                 log_y: bool = False, area: bool = False, stacked: bool = False,
                 band: bool = False, spark: bool = False,
                 references: Sequence[Mapping[str, Any]] = (),
                 fixed_y_domain: tuple[float, float] | None = None,
                 embedded: bool = False, x: float | None = None,
                 y: float | None = None, size: tuple[float, float] | None = None,
                 panel_title: str | None = None, window: str | None = None,
                 class_name: str = "") -> str:
    source = _data_rows(data)
    if not source and not references:
        return ""
    prepared = _prepare_line(component, data, numeric_x=numeric_x,
                             normalize=normalize, log_y=log_y, band=band)
    categories, series = prepared.categories, prepared.series
    if normalize and not series:
        return ""
    options = options_of(component)
    colors = _colors(component)
    width, height = size or (
        _dimension(component, "width", 240 if spark else 640),
        _dimension(component, "height", 64 if spark else 300),
    )
    frame = _frame(width, height, series_count=len(series), spark=spark,
                   panel_title=panel_title)
    x_references = [ref for ref in references if _reference_axis(ref) == "x"]
    if not categories and (numeric_x or x_references or references):
        numeric_x = True
    if numeric_x:
        x_values = [float(item) for item in categories]
        for reference in x_references:
            value = num(_reference_value(reference, "x"))
            if value is None:
                raise ValueError("reference x value must be numeric")
            x_values.append(value)
        xdomain = padded_domain(x_values) if x_values else (0.0, 1.0)
    else:
        xdomain = (0.0, 1.0)

    def xpos(value: Any) -> float:
        if numeric_x:
            return scale(xdomain, (frame.left, frame.right), float(value))
        text = str(value)
        try:
            index = [str(item) for item in categories].index(text)
        except ValueError:
            return frame.left
        if len(categories) == 1:
            return (frame.left + frame.right) / 2
        return frame.left + index / (len(categories) - 1) * frame.plot_width

    if stacked:
        positive = [0.0] * len(categories)
        negative = [0.0] * len(categories)
        for item in series:
            item.lower, item.upper = [], []
            for index, value in enumerate(item.values):
                if value is None:
                    item.lower.append(None)
                    item.upper.append(None)
                    continue
                start = positive[index] if value >= 0 else negative[index]
                end = start + value
                item.lower.append(start)
                item.upper.append(end)
                if value >= 0:
                    positive[index] = end
                else:
                    negative[index] = end
            item.values = item.upper

    values = [value for item in series for value in item.values if value is not None]
    if band:
        values.extend(value for item in series for value in (item.lows or []) if value is not None)
        values.extend(value for item in series for value in (item.highs or []) if value is not None)
    if stacked:
        values.extend(value for item in series for value in (item.lower or []) if value is not None)
    y_references = [ref for ref in references if _reference_axis(ref) == "y"]
    for reference in y_references:
        value = num(_reference_value(reference, "y"))
        if value is None:
            raise ValueError("reference y value must be numeric")
        if log_y and value <= 0:
            raise ValueError("log reference values must be positive")
        values.append(value)
    include_zero = area or stacked or bool(options.get("include_zero", False))
    if fixed_y_domain is not None:
        ydomain = fixed_y_domain
    elif log_y:
        if any(value <= 0 for value in values):
            raise ValueError("log_line_chart requires positive y values")
        ydomain = padded_domain([math.log10(value) for value in values]) if values else (0.0, 1.0)
    else:
        ydomain = padded_domain(values, include_zero=include_zero)

    def ypos(value: float) -> float:
        transformed = math.log10(value) if log_y else value
        return scale(ydomain, (frame.bottom, frame.top), transformed)

    axes = "" if spark else _axis_markup(
        frame, categories, xdomain, numeric_x, xpos, ydomain, log_y=log_y,
    )
    signed = any(value < 0 for value in values) and any(value > 0 for value in values)
    zero = ""
    if not spark and not log_y and ydomain[0] <= 0 <= ydomain[1] and (include_zero or signed):
        yy = ypos(0)
        zero = empty_tag("line", x1=frame.left, x2=frame.right, y1=yy, y2=yy,
                         stroke="var(--ink-3)", stroke_width=1.1, class_="rc-zero-axis")
    marks: list[str] = []
    for series_index, item in enumerate(series):
        stroke = colors[series_index % len(colors)]
        if band and item.lows is not None and item.highs is not None:
            band_values = [None if low is None or high is None else high
                           for low, high in zip(item.lows, item.highs)]
            for segment in _segments(band_values):
                upper = [(xpos(categories[i]), ypos(item.highs[i])) for i in segment]
                lower = [(xpos(categories[i]), ypos(item.lows[i])) for i in reversed(segment)]
                marks.append(empty_tag(
                    "path", d=points_path(upper + lower) + " Z", fill=stroke,
                    fill_opacity=0.18, stroke="none", class_="rc-range-band",
                    data_series=item.name,
                ))
        for segment in _segments(item.values):
            points = [(xpos(categories[i]), ypos(item.values[i])) for i in segment]
            if area or stacked:
                if stacked and item.lower is not None:
                    lower = [(xpos(categories[i]), ypos(item.lower[i]))
                             for i in reversed(segment)]
                else:
                    baseline = ypos(0) if not log_y and ydomain[0] <= 0 <= ydomain[1] else frame.bottom
                    lower = [(points[-1][0], baseline), (points[0][0], baseline)]
                area_class = "rc-stacked-area rc-area" if stacked else "rc-line-area rc-area"
                marks.append(empty_tag(
                    "path", d=points_path(points + lower) + " Z", fill=stroke,
                    fill_opacity=0.16 if not stacked else 0.68,
                    stroke="none", class_=area_class, data_series=item.name,
                ))
            if not (band and not options.get("show_line", True)):
                marks.append(empty_tag(
                    "path", d=points_path(points), fill="none", stroke=stroke,
                    stroke_width=2 if not spark else 1.7, stroke_linecap="round",
                    stroke_linejoin="round", class_="rc-line-segment",
                    data_series=item.name,
                ))
        show_points = not spark and not stacked and options.get("points", True)
        if show_points:
            for index, value in enumerate(item.values):
                if value is None:
                    continue
                original = item.raw[index]
                point_title = f"{item.name}: {_label(categories[index])}, {fmt(original)}"
                attrs = {
                    "cx": xpos(categories[index]), "cy": ypos(value), "r": 2.8,
                    "fill": stroke, "class_": "rc-line-point", "data_series": item.name,
                    "data_x": categories[index], "data_y": value,
                    "data_value": original,
                }
                if normalize:
                    attrs["data_normalized"] = value
                marks.append(tag("circle", tag("title", esc(point_title)), **attrs))
    body = _clip(namespace, frame) + axes + zero
    if panel_title:
        body += svg_text(8, 12, panel_title, size=11, fill="var(--ink-2)",
                         class_="rc-panel-title")
    body += _legend(series, colors, frame)
    body += tag("g", "".join(marks), clip_path=f"url(#{namespace}-clip)")
    body += _reference_marks(references, frame, namespace, xpos, ypos,
                             numeric_x=numeric_x, categories=categories, log_y=log_y)
    return _svg(component, body, width, height, namespace, kind,
                y_scale="log" if log_y else "linear", title=panel_title,
                embedded=embedded, x=x, y=y, window=window,
                class_name=f"{class_name} {'rc-sparkline' if spark else ''}".strip())


def _bar_axes(frame: _Frame, categories: Sequence[str], domain: tuple[float, float],
              horizontal: bool) -> str:
    parts: list[str] = []
    ticks = _nice_ticks(*domain)
    if horizontal:
        band = frame.plot_height / max(1, len(categories))
        for value in ticks:
            xx = scale(domain, (frame.left, frame.right), value)
            parts.append(empty_tag("line", x1=xx, x2=xx, y1=frame.top, y2=frame.bottom,
                                   stroke="var(--line-1)", stroke_width=0.7,
                                   class_="rc-grid-line"))
            parts.append(svg_text(xx, frame.bottom + 17, fmt(value), anchor="middle",
                                  class_="rc-axis-tick"))
        for index, category in enumerate(categories):
            yy = frame.top + (index + 0.5) * band
            parts.append(svg_text(frame.left - 8, yy + 3, category, anchor="end",
                                  class_="rc-axis-tick"))
    else:
        band = frame.plot_width / max(1, len(categories))
        for value in ticks:
            yy = scale(domain, (frame.bottom, frame.top), value)
            parts.append(empty_tag("line", x1=frame.left, x2=frame.right, y1=yy, y2=yy,
                                   stroke="var(--line-1)", stroke_width=0.7,
                                   class_="rc-grid-line"))
            parts.append(svg_text(frame.left - 7, yy + 3, fmt(value), anchor="end",
                                  class_="rc-axis-tick"))
        for index, category in enumerate(categories):
            xx = frame.left + (index + 0.5) * band
            parts.append(svg_text(xx, frame.bottom + 17, category, anchor="middle",
                                  class_="rc-axis-tick"))
    return "".join(parts)


def _bar_kernel(component: Mapping[str, Any], data: Any, *, kind: str,
                namespace: str, horizontal: bool = False, stacked: bool = False,
                ranked: bool = False, diverging: bool = False,
                fixed_y_domain: tuple[float, float] | None = None,
                embedded: bool = False, x: float | None = None,
                y: float | None = None, size: tuple[float, float] | None = None,
                panel_title: str | None = None, window: str | None = None,
                class_name: str = "") -> str:
    source = _data_rows(data)
    if not source:
        return ""
    options = options_of(component)
    prepared = _prepare_line(component, data, x_default="label", y_default="value")
    categories = [str(item) for item in prepared.categories]
    series = prepared.series
    if not categories or not series:
        return ""
    active_categories: set[str] = set()
    if ranked:
        active_key = options.get("active_key")
        x_key = field_name(component, "x", "label")
        for row in source:
            raw_label = _alias(row, x_key, "x", "label", "date", "category")
            if raw_label is None:
                continue
            category = str(raw_label)
            row_keys = {category}
            row_keys.update(str(row[key]) for key in ("id", "key", "name") if row.get(key) is not None)
            if row.get("active") or (active_key is not None and str(active_key) in row_keys):
                active_categories.add(category)
        if str(options.get("rank_by", "value")).strip().lower() != "input":
            reverse = str(options.get("order", "descending")).lower() != "ascending"
            order = sorted(range(len(categories)), key=lambda index: sum(
                item.values[index] or 0 for item in series), reverse=reverse)
            categories = [categories[index] for index in order]
            for item in series:
                item.values = [item.values[index] for index in order]
                item.raw = [item.raw[index] for index in order]
    colors = _colors(component)
    value_suffix = str(options.get("value_suffix") or "")
    default_height = max(180, 58 + len(categories) * (30 if horizontal else 20))
    width, height = size or (
        _dimension(component, "width", 640),
        _dimension(component, "height", default_height),
    )
    frame = _frame(width, height, series_count=len(series), horizontal=horizontal,
                   panel_title=panel_title)
    if horizontal:
        label_space = min(width * 0.44, max(_label_width(category) for category in categories) + 22)
        frame = _Frame(width, height, max(frame.left, label_space), frame.right, frame.top, frame.bottom)
    geometry: list[tuple[_LineSeries, list[float | None], list[float | None]]] = []
    positive = [0.0] * len(categories)
    negative = [0.0] * len(categories)
    for item in series:
        starts: list[float | None] = []
        ends: list[float | None] = []
        for index, value in enumerate(item.values):
            if value is None:
                starts.append(None)
                ends.append(None)
                continue
            if stacked:
                start = positive[index] if value >= 0 else negative[index]
                end = start + value
                if value >= 0:
                    positive[index] = end
                else:
                    negative[index] = end
            else:
                start, end = 0.0, value
            starts.append(start)
            ends.append(end)
        geometry.append((item, starts, ends))
    values = [value for _, starts, ends in geometry for pair in zip(starts, ends)
              for value in pair if value is not None]
    domain = fixed_y_domain or padded_domain(values, include_zero=True)
    axes = _bar_axes(frame, categories, domain, horizontal)
    zero_position = scale(domain, (frame.left, frame.right) if horizontal
                          else (frame.bottom, frame.top), 0)
    zero = empty_tag(
        "line", x1=zero_position if horizontal else frame.left,
        x2=zero_position if horizontal else frame.right,
        y1=frame.top if horizontal else zero_position,
        y2=frame.bottom if horizontal else zero_position,
        stroke="var(--ink-3)", stroke_width=1.1, class_="rc-zero-axis",
    )
    marks: list[str] = []
    category_band = (frame.plot_height if horizontal else frame.plot_width) / len(categories)
    group_band = category_band * (0.72 if stacked else 0.76)
    bar_band = group_band if stacked else group_band / len(series)
    for category_index, category in enumerate(categories):
        for series_index, (item, starts, ends) in enumerate(geometry):
            start, end = starts[category_index], ends[category_index]
            if start is None or end is None:
                continue
            raw_value = item.raw[category_index]
            offset = (category_band - group_band) / 2 + (0 if stacked else series_index * bar_band)
            if horizontal:
                yy = frame.top + category_index * category_band + offset
                xx1 = scale(domain, (frame.left, frame.right), start)
                xx2 = scale(domain, (frame.left, frame.right), end)
                rect_values = {"x": min(xx1, xx2), "y": yy, "width": abs(xx2 - xx1),
                               "height": bar_band}
            else:
                xx = frame.left + category_index * category_band + offset
                yy1 = scale(domain, (frame.bottom, frame.top), start)
                yy2 = scale(domain, (frame.bottom, frame.top), end)
                rect_values = {"x": xx, "y": min(yy1, yy2), "width": bar_band,
                               "height": abs(yy2 - yy1)}
            sign_class = "rc-bar-negative" if end < start else "rc-bar-positive"
            is_active = ranked and category in active_categories
            classes = f"rc-bar {sign_class}" + (" rc-bar-stacked" if stacked else "")
            if is_active:
                classes += " rc-bar-active is-active"
            fill = (_signed_color(component, end - start, colors[series_index % len(colors)])
                    if diverging else colors[series_index % len(colors)])
            title = f"{category} / {item.name}: {fmt(raw_value, suffix=value_suffix)}"
            marks.append(tag(
                "rect", tag("title", esc(title)), **rect_values, rx=1.5, fill=fill,
                fill_opacity=(1 if is_active else 0.35) if ranked and active_categories else None,
                class_=classes, data_series=item.name, data_category=category,
                data_value=raw_value, data_active="true" if is_active else None,
            ))
            if ranked or diverging or options.get("value_labels", False):
                if horizontal:
                    label_x = scale(domain, (frame.left, frame.right), end)
                    anchor = "start" if end >= start else "end"
                    label_x += 4 if end >= start else -4
                    label_y = yy + bar_band / 2 + 3
                else:
                    label_x = xx + bar_band / 2
                    label_y = min(yy1, yy2) - 4 if end >= start else max(yy1, yy2) + 12
                    anchor = "middle"
                marks.append(svg_text(label_x, label_y, fmt(raw_value, suffix=value_suffix), anchor=anchor,
                                      size=10, fill="var(--ink-2)", class_="rc-bar-value"))
    body = _clip(namespace, frame) + axes + zero
    if panel_title:
        body += svg_text(8, 12, panel_title, size=11, fill="var(--ink-2)",
                         class_="rc-panel-title")
    body += _legend(series, colors, frame)
    body += tag("g", "".join(marks), clip_path=f"url(#{namespace}-clip)")
    return _svg(component, body, width, height, namespace, kind,
                embedded=embedded, x=x, y=y, window=window, class_name=class_name)


def _scatter(component: Mapping[str, Any], data: Any, namespace: str, *,
             fixed_y_domain: tuple[float, float] | None = None,
             embedded: bool = False, x: float | None = None,
             y: float | None = None, size: tuple[float, float] | None = None,
             panel_title: str | None = None, window: str | None = None,
             class_name: str = "") -> str:
    source = _data_rows(data)
    x_key, y_key = field_name(component, "x", "x"), field_name(component, "y", "y")
    series_key = field_name(component, "series", "series")
    points: list[tuple[float, float, str]] = []
    names: list[str] = []
    for row in source:
        xx, yy = num(_alias(row, x_key, "x")), num(_alias(row, y_key, "y", "value"))
        if xx is None or yy is None:
            continue
        name = str(_alias(row, series_key, "series", "group") or y_key)
        if name not in names:
            names.append(name)
        points.append((xx, yy, name))
    if not points:
        return ""
    colors = _colors(component)
    width, height = size or (
        _dimension(component, "width", 640), _dimension(component, "height", 300),
    )
    frame = _frame(width, height, series_count=len(names), panel_title=panel_title)
    xdomain = padded_domain([point[0] for point in points])
    ydomain = fixed_y_domain or padded_domain([point[1] for point in points])
    xpos = lambda value: scale(xdomain, (frame.left, frame.right), value)
    ypos = lambda value: scale(ydomain, (frame.bottom, frame.top), value)
    body = _clip(namespace, frame) + _axis_markup(
        frame, [], xdomain, True, xpos, ydomain,
    )
    if xdomain[0] <= 0 <= xdomain[1] and min(p[0] for p in points) < 0 < max(p[0] for p in points):
        xx = xpos(0)
        body += empty_tag("line", x1=xx, x2=xx, y1=frame.top, y2=frame.bottom,
                          stroke="var(--ink-3)", class_="rc-zero-axis")
    if ydomain[0] <= 0 <= ydomain[1] and min(p[1] for p in points) < 0 < max(p[1] for p in points):
        yy = ypos(0)
        body += empty_tag("line", x1=frame.left, x2=frame.right, y1=yy, y2=yy,
                          stroke="var(--ink-3)", class_="rc-zero-axis")
    if panel_title:
        body += svg_text(8, 12, panel_title, size=11, fill="var(--ink-2)",
                         class_="rc-panel-title")
    legend_items = [_LineSeries(name, [], []) for name in names]
    body += _legend(legend_items, colors, frame)
    marks = []
    for xx, yy, name in points:
        index = names.index(name)
        marks.append(tag(
            "circle", tag("title", esc(f"{name}: ({fmt(xx)}, {fmt(yy)})")),
            cx=xpos(xx), cy=ypos(yy), r=4, fill=colors[index % len(colors)],
            fill_opacity=0.78, class_="rc-scatter-point", data_x=xx, data_y=yy,
            data_series=name,
        ))
    body += tag("g", "".join(marks), clip_path=f"url(#{namespace}-clip)")
    return _svg(component, body, width, height, namespace, "scatter_plot",
                title=panel_title, embedded=embedded, x=x, y=y, window=window,
                class_name=class_name)


def _heat_wall(component: Mapping[str, Any], data: Any, namespace: str) -> str:
    source = _data_rows(data)
    x_key, y_key = field_name(component, "x", "x"), field_name(component, "y", "y")
    value_key = field_name(component, "value", "value")
    xs: list[str] = []
    ys: list[str] = []
    cells: dict[tuple[str, str], float] = {}
    for row in source:
        xx, yy = _alias(row, x_key, "x", "label"), _alias(row, y_key, "y", "row")
        value = num(_alias(row, value_key, "value", "y"))
        if xx is None or yy is None or value is None:
            continue
        xx, yy = str(xx), str(yy)
        if xx not in xs:
            xs.append(xx)
        if yy not in ys:
            ys.append(yy)
        cells[(xx, yy)] = value
    if not cells:
        return ""
    width, height = _dimension(component, "width", 640), _dimension(
        component, "height", max(180, 70 + len(ys) * 42))
    frame = _Frame(width, height, 90, width - 16, 22, height - 42)
    colors = _colors(component)
    max_abs = max(abs(value) for value in cells.values()) or 1.0
    min_value, max_value = min(cells.values()), max(cells.values())
    body = []
    cell_width, cell_height = frame.plot_width / len(xs), frame.plot_height / len(ys)
    for yi, y_value in enumerate(ys):
        body.append(svg_text(frame.left - 8, frame.top + (yi + 0.5) * cell_height + 3,
                             y_value, anchor="end", class_="rc-axis-tick"))
        for xi, x_value in enumerate(xs):
            value = cells.get((x_value, y_value))
            if value is None:
                continue
            xx, yy = frame.left + xi * cell_width, frame.top + yi * cell_height
            if min_value < 0 < max_value:
                intensity = abs(value) / max_abs
                fill = _signed_color(component, value, colors[0])
            else:
                intensity = (value - min_value) / (max_value - min_value) if max_value != min_value else 0.7
                fill = colors[0]
            opacity = 0.14 + 0.72 * max(0, min(1, intensity))
            body.append(tag(
                "rect", tag("title", esc(f"{y_value} / {x_value}: {fmt(value)}")),
                x=xx + 1, y=yy + 1, width=max(0, cell_width - 2),
                height=max(0, cell_height - 2), rx=2, fill=fill, fill_opacity=opacity,
                class_="rc-heat-cell", data_value=value,
            ))
            body.append(svg_text(xx + cell_width / 2, yy + cell_height / 2 + 4,
                                 fmt(value), anchor="middle", fill="var(--ink-1)",
                                 class_="rc-heat-label"))
    for xi, x_value in enumerate(xs):
        body.append(svg_text(frame.left + (xi + 0.5) * cell_width, frame.bottom + 19,
                             x_value, anchor="middle", class_="rc-axis-tick"))
    body.append(svg_text(frame.left, 13, f"{fmt(min_value)} — {fmt(max_value)}",
                         size=10, fill="var(--ink-3)", class_="rc-heat-range"))
    return _svg(component, "".join(body), width, height, namespace, "heat_wall")


def _progress(component: Mapping[str, Any], data: Any, namespace: str) -> str:
    options = options_of(component)
    if isinstance(data, Mapping):
        source = dict(data)
    elif num(data) is not None:
        source = {"value": data}
    elif _is_sequence(data) and data and not isinstance(data[0], Mapping):
        source = {"value": data[0]}
    else:
        source = (_data_rows(data) or [{}])[0]
    def get(key: str, default: Any = None) -> Any:
        return source.get(key, options.get(key, default))
    value = num(get("value"))
    domain = get("domain")
    domain_min, domain_max = 0.0, 100.0
    if isinstance(domain, Mapping):
        domain_min = num(domain.get("min", domain.get("low"))) or 0.0
        domain_max = num(domain.get("max", domain.get("high")))
    elif _is_sequence(domain) and len(domain) >= 2:
        domain_min = num(domain[0]) or 0.0
        domain_max = num(domain[1])
    minimum = num(get("min", domain_min))
    maximum = num(get("max", domain_max))
    if minimum is None:
        minimum = 0.0
    if maximum is None:
        maximum = 100.0
    if value is None or maximum <= minimum:
        return ""
    target = num(get("target"))
    label = get("label", "")
    width, height = _dimension(component, "width", 640), _dimension(component, "height", 132)
    left, right, track_y = 26, width - 26, 53
    track_width = right - left
    value_for_position = max(minimum, min(maximum, value))
    start_value = 0 if minimum < 0 < maximum else minimum
    start_x = scale((minimum, maximum), (left, right), start_value)
    value_x = scale((minimum, maximum), (left, right), value_for_position)
    fill = _resolve_color(options.get("color"), 0)
    body = [svg_text(left, 24, label, size=12, fill="var(--ink-2)"),
            svg_text(right, 24, fmt(value) + str(get("suffix", "")), anchor="end",
                     size=13, fill="var(--ink-1)", class_="rc-progress-value"),
            empty_tag("rect", x=left, y=track_y, width=track_width, height=16, rx=8,
                      fill="var(--surface-2)", class_="rc-progress-track"),
            empty_tag("rect", x=min(start_x, value_x), y=track_y,
                      width=abs(value_x - start_x), height=16, rx=8, fill=fill,
                      class_="rc-progress-fill", data_value=value)]
    for index in range(5):
        tick = minimum + (maximum - minimum) * index / 4
        xx = scale((minimum, maximum), (left, right), tick)
        body.append(empty_tag("line", x1=xx, x2=xx, y1=track_y + 20, y2=track_y + 25,
                              stroke="var(--line-2)", class_="rc-progress-tick"))
        body.append(svg_text(xx, track_y + 39, fmt(tick), anchor="middle", size=10,
                             class_="rc-axis-tick"))
    if target is not None:
        target_x = scale((minimum, maximum), (left, right), max(minimum, min(maximum, target)))
        body.append(empty_tag("line", x1=target_x, x2=target_x, y1=track_y - 7,
                              y2=track_y + 23, stroke="var(--warn)", stroke_width=1.5,
                              class_="rc-progress-target", data_value=target))
        body.append(svg_text(target_x, track_y - 11, "target", anchor="middle", size=9,
                             fill="var(--warn)", class_="rc-progress-target-label"))
    return _svg(component, "".join(body), width, height, namespace, "progress_scale",
                title=str(component.get("title") or label or "progress scale"))


def _window_label(item: Any) -> tuple[str, str]:
    if isinstance(item, Mapping):
        identifier = item.get("id", item.get("value", item.get("window", item.get("label"))))
        return str(identifier), str(item.get("label", identifier))
    return str(item), str(item)


def _small_multiples(component: Mapping[str, Any], data: Any, namespace: str) -> tuple[str, str]:
    """Return controls and an outer SVG containing homogeneous nested panels."""
    options = options_of(component)
    requested_kind = str(options.get("chart_type", options.get("chart", options.get("mark", "line")))).lower()
    panel_kinds = {
        "line": "line_chart", "line_chart": "line_chart",
        "bar": "bar_chart", "bar_chart": "bar_chart", "column": "bar_chart",
        "scatter": "scatter_plot", "scatter_plot": "scatter_plot",
    }
    if requested_kind not in panel_kinds:
        raise ValueError(f"unsupported small_multiples chart_type: {requested_kind}")
    chart_kind = panel_kinds[requested_kind]
    series_key = field_name(component, "series", "series")
    window_key = field_name(component, "window", "window")
    raw_rows = _data_rows(data)
    panels: list[tuple[str, list[dict[str, Any]], str | None]] = []
    windows: list[tuple[str, str]] = []
    window_rows: OrderedDict[str, list[dict[str, Any]]] = OrderedDict()
    supplied_windows = options.get("windows", options.get("window_options"))
    if supplied_windows is None and isinstance(data, Mapping):
        supplied_windows = data.get("windows")
    if isinstance(supplied_windows, Mapping):
        for key, value in supplied_windows.items():
            window_rows[str(key)] = rows(value)
            windows.append((str(key), str(key)))
    elif isinstance(supplied_windows, Sequence) and not isinstance(supplied_windows, (str, bytes, bytearray)):
        for item in supplied_windows:
            identifier, label = _window_label(item)
            windows.append((identifier, label))
            if isinstance(item, Mapping) and ("rows" in item or "data" in item):
                window_rows[identifier] = rows(item.get("rows", item.get("data")))
    has_row_windows = any(window_key in row for row in raw_rows)
    if has_row_windows or windows or window_rows:
        for row in raw_rows:
            if window_key in row:
                key = str(row[window_key])
                window_rows.setdefault(key, []).append(row)
                if not any(key == item[0] for item in windows):
                    windows.append((key, key))
        if not windows:
            windows = [(key, key) for key in window_rows]
        for key, _ in windows:
            if key not in window_rows and raw_rows and not has_row_windows:
                window_rows[key] = raw_rows
        for key, _ in windows:
            grouped: OrderedDict[str, list[dict[str, Any]]] = OrderedDict()
            for row in window_rows.get(key, []):
                name = str(_alias(row, series_key, "series", "group") or "value")
                grouped.setdefault(name, []).append(row)
            for name, panel_rows in grouped.items():
                title = f"{key} / {name}" if len(windows) > 1 else name
                panels.append((title, panel_rows, key))
    else:
        grouped = OrderedDict()
        for row in raw_rows:
            name = str(_alias(row, series_key, "series", "group") or "value")
            grouped.setdefault(name, []).append(row)
        panels = [(name, panel_rows, None) for name, panel_rows in grouped.items()]
    if not panels:
        return "", ""
    is_bar = chart_kind == "bar_chart"
    all_values: list[float] = []
    for _, panel_rows, _ in panels:
        prepared = _prepare_line(component, panel_rows,
                                 x_default="label" if is_bar else "x",
                                 y_default="value" if is_bar else "y")
        all_values.extend(value for item in prepared.series for value in item.values
                          if value is not None)
    shared = options.get("shared_scale", options.get("shared_y", True))
    fixed_domain = padded_domain(all_values, include_zero=is_bar) if shared and all_values else None
    columns_value = num(options.get("columns"))
    columns = max(1, min(len(panels), int(columns_value) if columns_value else (2 if len(panels) > 1 else 1)))
    width = _dimension(component, "width", 640)
    panel_height = _dimension(component, "panel_height", 180, 90, 800)
    gap = 12.0
    panel_width = (width - gap * (columns - 1)) / columns
    row_count = math.ceil(len(panels) / columns)
    height = row_count * panel_height + (row_count - 1) * gap
    nested: list[str] = []
    for index, (title, panel_rows, window) in enumerate(panels):
        col, row = index % columns, index // columns
        panel_component = dict(component)
        panel_options = dict(options)
        panel_options["width"], panel_options["height"] = panel_width, panel_height
        panel_component["options"] = panel_options
        panel_namespace = f"{namespace}-panel-{index}"
        kwargs = dict(
            namespace=panel_namespace, fixed_y_domain=fixed_domain, embedded=True,
            x=col * (panel_width + gap), y=row * (panel_height + gap),
            size=(panel_width, panel_height), panel_title=title, window=window,
            class_name="rc-small-multiple-panel",
        )
        if chart_kind == "bar_chart":
            nested.append(_bar_kernel(panel_component, panel_rows, kind=chart_kind, **kwargs))
        elif chart_kind == "scatter_plot":
            nested.append(_scatter(panel_component, panel_rows, **kwargs))
        else:
            nested.append(_line_kernel(panel_component, panel_rows, kind=chart_kind, **kwargs))
    outer = _svg(component, "".join(nested), width, height, namespace,
                 "small_multiples", class_name="rc-small-multiples-svg")
    controls = ""
    if windows:
        buttons = []
        for key, label in windows:
            buttons.append(tag("button", esc(label), type="button",
                               class_="rc-window-select", data_window_select=key,
                               aria_pressed="true"))
        controls = tag("div", "".join(buttons), class_="rc-window-controls",
                       role="group", aria_label="Chart window")
    return controls, outer


def _validate_required_data(kind: str, data: Any) -> None:
    """Mirror registry requirements for direct renders as well as RenderPlan."""
    required = get_component_spec(kind).data_keys
    if not required:
        return
    if isinstance(data, Mapping):
        # Overlay composition wraps an already validated long-form row array.
        composed_rows = kind in {
            "line_chart", "normalized_line", "xy_line_chart", "log_line_chart",
            "line_area_combo", "range_band",
        } and "rows" in data and "references" in data
        if not composed_rows:
            for key in required:
                if key not in data:
                    raise ValueError(f"{kind}: required dataset field {key!r} is missing")
        return
    if not _is_sequence(data):
        raise ValueError(f"{kind}: data must be a mapping or row sequence")


def render(component: dict, data: Any) -> str:
    """Render one supported component as self-contained static HTML/SVG.

    ``data`` is normally a row sequence or ``{"rows": rows}``.  Special
    components additionally accept references, progress scalars, and windowed
    small-multiple rows as documented by ``EXAMPLES``.
    """
    if not isinstance(component, Mapping):
        raise TypeError("component must be a mapping")
    kind = str(component.get("type") or "")
    if kind not in CHART_TYPES:
        raise ValueError(f"unsupported chart type: {kind or '<missing>'}")
    data = _canonical_data(component, data, kind)
    _validate_required_data(kind, data)
    if kind == "normalized_line":
        data = _normalized_window_data(component, data)
    _colors(component)  # validate color configuration even for an empty dataset
    namespace = _namespace(component)
    if kind in {"line_chart", "normalized_line", "xy_line_chart", "log_line_chart",
                "line_area_combo", "sparkline", "stacked_area", "range_band",
                "reference_overlay"}:
        references = _references(component, data) if (
            kind in {"reference_overlay", "range_band"}
            or (isinstance(data, Mapping) and data.get("references"))
            or "references" in options_of(component)
            or "references" in component
        ) else []
        numeric_x = kind == "xy_line_chart" or str(options_of(component).get("x_scale", options_of(component).get("x_type", ""))).lower() in {"linear", "numeric", "number"}
        if kind in {"reference_overlay", "range_band"}:
            source = _data_rows(data)
            x_key = field_name(component, "x", "x")
            x_references = [ref for ref in references if _reference_axis(ref) == "x"]
            if source and not numeric_x:
                numeric_x = all(num(row.get(x_key)) is not None for row in source if x_key in row)
                if kind == "range_band" and x_references:
                    numeric_x = numeric_x and all(num(_reference_value(ref, "x")) is not None for ref in x_references)
            if not source and x_references:
                numeric_x = True
        svg = _line_kernel(
            component, data, kind=kind, namespace=namespace, numeric_x=numeric_x,
            normalize=kind == "normalized_line",
            log_y=kind == "log_line_chart" or str(options_of(component).get("y_scale", "")).lower() == "log",
            area=kind == "line_area_combo", stacked=kind == "stacked_area",
            band=kind == "range_band", spark=kind == "sparkline",
            references=references,
        )
        return _figure(component, svg, kind, namespace) if svg else _empty(component, kind, namespace)
    if kind in {"bar_chart", "diverging_bar", "ranked_bar", "stacked_bar"}:
        svg = _bar_kernel(
            component, data, kind=kind, namespace=namespace,
            horizontal=kind in {"diverging_bar", "ranked_bar"} or str(options_of(component).get("orientation", "")).lower() in {"horizontal", "h"},
            stacked=kind == "stacked_bar", ranked=kind == "ranked_bar",
            diverging=kind == "diverging_bar",
        )
        return _figure(component, svg, kind, namespace) if svg else _empty(component, kind, namespace)
    if kind == "scatter_plot":
        svg = _scatter(component, data, namespace)
    elif kind == "heat_wall":
        svg = _heat_wall(component, data, namespace)
    elif kind == "progress_scale":
        svg = _progress(component, data, namespace)
    else:
        controls, svg = _small_multiples(component, data, namespace)
        return _figure(component, svg, kind, namespace, controls=controls) if svg else _empty(component, kind, namespace)
    return _figure(component, svg, kind, namespace) if svg else _empty(component, kind, namespace)


def _example(kind: str, data: Any, **component: Any) -> dict[str, Any]:
    return {"component": {"id": f"example-{kind}", "type": kind, **component}, "data": data}


EXAMPLES: dict[str, dict] = {
    "line_chart": _example("line_chart", [{"x": "A", "y": 1}, {"x": "B", "y": 3}]),
    "normalized_line": _example("normalized_line", [{"x": "A", "y": 2}, {"x": "B", "y": 4}]),
    "xy_line_chart": _example("xy_line_chart", [{"x": 0, "y": 1}, {"x": 2, "y": 3}]),
    "log_line_chart": _example("log_line_chart", [{"x": "A", "y": 1}, {"x": "B", "y": 10}]),
    "line_area_combo": _example("line_area_combo", [{"x": "A", "y": 1}, {"x": "B", "y": 2}]),
    "sparkline": _example("sparkline", [{"x": "A", "y": 1}, {"x": "B", "y": 2}]),
    "bar_chart": _example("bar_chart", [{"label": "A", "value": 2}, {"label": "B", "value": 3}]),
    "diverging_bar": _example("diverging_bar", [{"label": "A", "value": -2}, {"label": "B", "value": 3}]),
    "ranked_bar": _example("ranked_bar", [{"label": "A", "value": 2}, {"label": "B", "value": 3}]),
    "stacked_bar": _example("stacked_bar", [
        {"label": "A", "series": "one", "value": 2},
        {"label": "A", "series": "two", "value": 3},
    ]),
    "stacked_area": _example("stacked_area", [
        {"x": "A", "series": "one", "y": 2}, {"x": "B", "series": "one", "y": 3},
        {"x": "A", "series": "two", "y": 1}, {"x": "B", "series": "two", "y": 2},
    ]),
    "progress_scale": _example("progress_scale", {"label": "Done", "value": 65, "min": 0, "max": 100}),
    "scatter_plot": _example("scatter_plot", [{"x": 1, "y": 2}, {"x": 2, "y": 3}]),
    "heat_wall": _example("heat_wall", [{"x": "A", "y": "row", "value": 1}, {"x": "B", "y": "row", "value": 2}]),
    "range_band": _example("range_band", [{"x": "A", "low": 1, "high": 3, "y": 2}, {"x": "B", "low": 2, "high": 5, "y": 3}]),
    "small_multiples": _example("small_multiples", [
        {"series": "one", "x": "A", "y": 1}, {"series": "one", "x": "B", "y": 2},
        {"series": "two", "x": "A", "y": 2}, {"series": "two", "x": "B", "y": 3},
    ]),
    "reference_overlay": _example("reference_overlay", {
        "rows": [{"x": 0, "y": 1}, {"x": 1, "y": 2}],
        "references": [{"axis": "y", "value": 1.5, "label": "target"}],
    }),
}


__all__ = ["CHART_TYPES", "EXAMPLES", "render"]

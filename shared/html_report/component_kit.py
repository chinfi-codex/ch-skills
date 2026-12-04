"""Small, escaped HTML/SVG primitives shared by component renderers.

Component modules consume normalized data; they never read domain evidence or
construct report prose.  All functions return build-time markup so the complete
visual remains readable with JavaScript disabled.
"""

from __future__ import annotations

import html
import math
import re
from typing import Any, Iterable, Mapping, Sequence


def esc(value: Any) -> str:
    return html.escape("" if value is None else str(value), quote=True)


def attrs(values: Mapping[str, Any]) -> str:
    return "".join(
        f' {key.rstrip("_").replace("_", "-")}="{esc(value)}"'
        for key, value in values.items()
        if value is not None and value is not False
    )


def tag(name: str, content: Any = "", **values: Any) -> str:
    return f"<{name}{attrs(values)}>{content}</{name}>"


def empty_tag(name: str, **values: Any) -> str:
    return f"<{name}{attrs(values)}/>"


def svg_text(x: float, y: float, value: Any, *, anchor: str = "start",
             fill: str = "var(--ink-3)", size: float = 11, **extra: Any) -> str:
    return tag("text", esc(value), x=f"{x:.2f}", y=f"{y:.2f}", text_anchor=anchor,
               fill=fill, font_size=size, **extra)


def num(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        result = float(value)
    except (TypeError, ValueError):
        return None
    return result if math.isfinite(result) else None


def fmt(value: Any, digits: int = 2, suffix: str = "") -> str:
    number = num(value)
    if number is None:
        return "—"
    return f"{number:,.{digits}f}".rstrip("0").rstrip(".") + suffix


def rows(value: Any) -> list[dict[str, Any]]:
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes, bytearray)):
        return []
    return [dict(item) for item in value if isinstance(item, Mapping)]


def field(row: Mapping[str, Any], name: str, default: Any = None) -> Any:
    value = row.get(name, default)
    return value


def options_of(component: Mapping[str, Any]) -> dict[str, Any]:
    value = component.get("options") or {}
    return dict(value) if isinstance(value, Mapping) else {}


def encoding_of(component: Mapping[str, Any]) -> dict[str, Any]:
    value = component.get("encoding") or {}
    return dict(value) if isinstance(value, Mapping) else {}


def field_name(component: Mapping[str, Any], role: str, default: str) -> str:
    value = encoding_of(component).get(role, default)
    return str(value or default)


def values_for(data: Any, *keys: str) -> list[dict[str, Any]]:
    if isinstance(data, Mapping):
        for key in keys:
            if key in data:
                return rows(data[key])
        return []
    return rows(data)


def scale(domain: tuple[float, float], range_: tuple[float, float], value: float) -> float:
    lo, hi = domain
    start, end = range_
    if hi == lo:
        return (start + end) / 2
    return start + (value - lo) / (hi - lo) * (end - start)


def padded_domain(values: Iterable[float], *, include_zero: bool = False,
                  positive: bool = False) -> tuple[float, float]:
    clean = [value for value in values if math.isfinite(value)]
    if not clean:
        return (0.0, 1.0)
    lo, hi = min(clean), max(clean)
    if include_zero:
        lo, hi = min(lo, 0.0), max(hi, 0.0)
    if hi == lo:
        delta = max(abs(hi) * 0.05, 1.0)
        lo, hi = lo - delta, hi + delta
    pad = (hi - lo) * 0.08
    lo, hi = lo - pad, hi + pad
    if positive and min(clean) >= 0:
        lo = max(0.0, lo)
    return lo, hi


def safe_id(value: Any) -> str:
    text = re.sub(r"[^A-Za-z0-9_-]+", "-", str(value or "component")).strip("-")
    return text or "component"


PALETTE = (
    "var(--accent)", "var(--violet)", "var(--cyan)", "var(--orange)",
    "var(--pos)", "var(--neg)", "var(--warn)", "var(--ink-3)",
)


def color(index: int) -> str:
    return PALETTE[index % len(PALETTE)]


def points_path(points: Sequence[tuple[float, float]]) -> str:
    return " ".join(("M" if index == 0 else "L") + f"{x:.2f} {y:.2f}"
                    for index, (x, y) in enumerate(points))


def empty_state(reason: str = "暂无可绘制数据") -> str:
    return tag("div", esc(reason), class_="rc-empty", role="status")


def table(headers: Sequence[str], body: Sequence[Sequence[Any]], *, class_: str = "") -> str:
    head = tag("tr", "".join(tag("th", esc(item)) for item in headers))
    body_html = "".join(
        tag("tr", "".join(tag("td", cell if isinstance(cell, str) and cell.startswith("<span ")
                          else esc(cell)) for cell in row))
        for row in body
    )
    return tag("div", tag("table", tag("thead", head) + tag("tbody", body_html),
                          class_=f"rc-table {class_}".strip()), class_="table-wrap rc-table-wrap")

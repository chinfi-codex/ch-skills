"""Static HTML renderers for report content components.

The module deliberately accepts normalized data rather than domain evidence.  It
only lays out the supplied words and values; it does not interpret them or add
business conclusions.  Every renderer is safe to use with JavaScript disabled.
"""

from __future__ import annotations

from typing import Any, Mapping, Sequence

from .component_kit import (
    empty_state,
    encoding_of,
    esc,
    field_name,
    num,
    options_of,
    tag,
    values_for,
)


_TONES = {
    "pos": ("var(--pos)", "var(--pos-soft)"),
    "neg": ("var(--neg)", "var(--neg-soft)"),
    "warn": ("var(--warn)", "var(--warn-soft)"),
    "accent": ("var(--accent)", "var(--accent-soft)"),
    "neutral": ("var(--ink-3)", "var(--surface-2)"),
}
_TONE_ALIASES = {
    "positive": "pos", "success": "pos", "succeeded": "pos", "ok": "pos",
    "done": "pos", "complete": "pos", "completed": "pos", "active": "pos",
    "ready": "pos", "pass": "pos", "passed": "pos", "healthy": "pos",
    "negative": "neg", "danger": "neg", "error": "neg", "failed": "neg",
    "failure": "neg", "critical": "neg", "blocked": "neg",
    "warning": "warn", "pending": "warn", "delayed": "warn", "caution": "warn",
    "info": "accent", "current": "accent", "running": "accent", "primary": "accent",
    "default": "neutral", "inactive": "neutral", "none": "neutral",
}


def _present(value: Any) -> bool:
    if value is None or isinstance(value, (Mapping, list, tuple, set)):
        return bool(value)
    return not isinstance(value, str) or bool(value.strip())


def _get(row: Mapping[str, Any], name: str, *aliases: str) -> Any:
    if name in row:
        return row[name]
    for alias in aliases:
        if alias in row:
            return row[alias]
    return None


def _tone(value: Any) -> str:
    key = str(value or "neutral").strip().lower().replace("_", "-")
    key = _TONE_ALIASES.get(key, key)
    return key if key in _TONES else "neutral"


def _colors(value: Any) -> tuple[str, str]:
    return _TONES[_tone(value)]


def _integer(value: Any, default: int, low: int, high: int) -> int:
    try:
        result = int(value)
    except (TypeError, ValueError, OverflowError):
        return default
    return max(low, min(high, result))


def _limited(items: list[Any], value: Any) -> list[Any]:
    limit = _integer(value, 0, 0, 10000)
    return items[:limit] if limit else items


def _format(value: Any, digits: Any = 2, suffix: Any = "") -> str:
    if not _present(value):
        return ""
    number = num(value)
    if number is None:
        return str(value)
    places = _integer(digits, 2, 0, 8)
    text = f"{number:,.{places}f}"
    if places:
        text = text.rstrip("0").rstrip(".")
    return text + str(suffix or "")


def _records(data: Any, *keys: str, single: bool = False) -> list[dict[str, Any]]:
    if isinstance(data, Mapping):
        if single and not any(key in data for key in keys):
            return [dict(data)] if data else []
        return values_for(data, *keys)
    return values_for(data)


def _paragraphs(value: Any, key: str, class_: str = "", linebreaks: bool = False) -> str:
    if isinstance(value, Mapping):
        value = _get(value, key, "text", "body", "content", "label")
    items = value if isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray)) else [value]
    parts = []
    for item in items:
        if isinstance(item, Mapping):
            item = _get(item, key, "text", "body", "content", "label")
        if _present(item):
            content = esc(item)
            if linebreaks:
                content = content.replace("\r\n", "\n").replace("\r", "\n").replace("\n", "<br/>")
            parts.append(tag("p", content, class_=class_ or None))
    return "".join(parts)


def _list(value: Any, key: str = "label") -> str:
    items = value if isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray)) else [value]
    result = []
    for item in items:
        if isinstance(item, Mapping):
            item = _get(item, key, "label", "text", "title", "value")
        if _present(item):
            result.append(tag("li", esc(item)))
    return tag("ul", "".join(result)) if result else ""


def _badge(label: Any, status: Any = None, *, show_dot: bool = True) -> str:
    if not _present(label):
        return ""
    color, soft = _colors(status)
    dot = tag("span", "", class_="rc-status-dot", aria_hidden="true",
              style=f"background-color:{color}") if show_dot else ""
    style = f"color:{color};background-color:{soft};border-color:{color}"
    return tag("span", dot + esc(label), class_=f"rc-status-badge rc-tone-{_tone(status)}",
               style=style)


def _columns(value: Any) -> list[dict[str, Any]]:
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes, bytearray)):
        return []
    result = []
    for item in value:
        if isinstance(item, str) and item:
            result.append({"key": item, "label": item})
        elif isinstance(item, Mapping):
            key = _get(item, "field", "key", "name", "id")
            if _present(key):
                result.append({**item, "key": key,
                               "label": _get(item, "label", "title") or key})
    return result


def _cell(value: Any) -> tuple[Any, Any]:
    if isinstance(value, Mapping):
        return _get(value, "value", "label", "text"), _get(value, "tone", "status")
    return value, None


def _prose(component: dict, data: Any) -> str:
    opts = options_of(component)
    text_key = field_name(component, "text", "text")
    title = opts.get("title")
    if isinstance(data, Mapping):
        title = _get(data, field_name(component, "title", "title")) or title
        raw = data.get("paragraphs", data.get("items"))
        if raw is None:
            raw = _get(data, text_key, "text", "content", "body")
    else:
        raw = data
    if opts.get("frontmatter") in (True, "strip", "remove") and isinstance(raw, str):
        lines = raw.splitlines()
        if lines and lines[0].strip() == "---":
            end = next((index for index, line in enumerate(lines[1:], 1)
                        if line.strip() in ("---", "...")), None)
            if end is not None:
                raw = "\n".join(lines[end + 1:])
    body = _paragraphs(raw, text_key, linebreaks=bool(opts.get("preserve_linebreaks")))
    if opts.get("split_lines") and isinstance(raw, str):
        body = _paragraphs(raw.splitlines(), text_key)
    if not body:
        return empty_state()
    heading = tag("h3", esc(title)) if _present(title) else ""
    return tag("section", heading + body, class_="rc-prose")


def _data_table(component: dict, data: Any) -> str:
    opts, enc = options_of(component), encoding_of(component)
    records = _records(data, "rows", "items", "data")
    source = opts.get("columns") or enc.get("columns")
    if source is None and isinstance(data, Mapping):
        source = data.get("columns")
    columns = _columns(source)
    if not columns:
        keys = list(dict.fromkeys(str(key) for row in records for key in row))
        columns = _columns(keys)
    if not columns:
        return empty_state()
    body = []
    for row in records:
        cells = [_cell(row.get(column["key"])) for column in columns]
        if not any(_present(value) for value, _ in cells):
            continue
        body.append((row, cells))
    body = _limited(body, opts.get("max_rows"))
    if not body:
        return empty_state()
    head = tag("tr", "".join(tag("th", esc(column["label"]), scope="col") for column in columns))
    rows_html = []
    for _, cells in body:
        rendered = []
        for column, (value, status) in zip(columns, cells):
            digits = column.get("digits", opts.get("digits", 2))
            suffix = column.get("suffix", opts.get("suffix", ""))
            text = _format(value, digits, suffix) if column.get("format") != "text" else ("" if value is None else str(value))
            style = f"color:{_colors(status)[0]}" if _present(status) else None
            rendered.append(tag("td", esc(text), style=style))
        rows_html.append(tag("tr", "".join(rendered)))
    caption = tag("caption", esc(opts["caption"])) if _present(opts.get("caption")) else ""
    table = tag("table", caption + tag("thead", head) + tag("tbody", "".join(rows_html)),
                class_="rc-table rc-data-table")
    return tag("div", table, class_="table-wrap rc-table-wrap")


def _matrix_table(component: dict, data: Any) -> str:
    opts = options_of(component)
    records = _records(data, "rows", "items")
    source = opts.get("columns") or encoding_of(component).get("columns")
    if source is None and isinstance(data, Mapping):
        source = data.get("columns")
    columns = _columns(source)
    if not records or not columns:
        return empty_state()
    label_key = field_name(component, "label", "label")
    values_key = field_name(component, "values", "values")
    body = []
    matrix_values = data.get("cells") if isinstance(data, Mapping) else None
    cell_lookup = {}
    if isinstance(matrix_values, Sequence) and not isinstance(matrix_values, (str, bytes, bytearray)):
        for cell in matrix_values:
            if isinstance(cell, Mapping):
                row_id = _get(cell, "row_id", "row", "entity_id")
                column_id = _get(cell, "column_id", "column", "col")
                if _present(row_id) and _present(column_id):
                    cell_lookup[(str(row_id), str(column_id))] = cell
    for row_index, row in enumerate(records):
        label = _get(row, label_key, "label", "name", "title")
        values = _get(row, values_key, "values", "cells")
        if values is None and cell_lookup:
            row_id = _get(row, "id", "key", "label", "name")
            values = {column["key"]: cell_lookup.get((str(row_id), str(column["key"])))
                      for column in columns}
        elif values is None and isinstance(matrix_values, Sequence) and not isinstance(matrix_values, (str, bytes, bytearray)):
            values = matrix_values[row_index] if row_index < len(matrix_values) else None
        cells = []
        for column in columns:
            key = column["key"]
            if isinstance(values, Mapping):
                value = values.get(key)
            elif isinstance(values, Sequence) and not isinstance(values, (str, bytes, bytearray)):
                value = values[len(cells)] if len(cells) < len(values) else None
            else:
                value = row.get(key)
            cells.append(_cell(value))
        if _present(label) or any(_present(value) for value, _ in cells):
            body.append((label, cells))
    body = _limited(body, opts.get("max_rows"))
    if not body:
        return empty_state()
    head = tag("tr", tag("th", esc(opts.get("row_header", "")), scope="col") +
               "".join(tag("th", esc(column["label"]), scope="col") for column in columns))
    rows_html = []
    for label, cells in body:
        html = [tag("th", esc(label), scope="row")]
        for value, status in cells:
            text = _format(value, opts.get("digits", 2), opts.get("suffix", ""))
            style = f"color:{_colors(status)[0]}" if _present(status) else None
            html.append(tag("td", esc(text), style=style))
        rows_html.append(tag("tr", "".join(html)))
    table = tag("table", tag("thead", head) + tag("tbody", "".join(rows_html)),
                class_="rc-table rc-matrix-table")
    return tag("div", table, class_="table-wrap rc-table-wrap")


def _status_badge(component: dict, data: Any) -> str:
    opts = options_of(component)
    label_key = field_name(component, "label", "label")
    status_key = field_name(component, "status", "status")
    if isinstance(data, Mapping) and any(key in data for key in ("badges", "items", "rows")):
        records = _records(data, "badges", "items", "rows")
    elif isinstance(data, Sequence) and not isinstance(data, (str, bytes, bytearray)):
        records = list(data)
    else:
        records = [data]
    badges = []
    for item in records:
        if isinstance(item, Mapping):
            status = _get(item, "tone") or _get(item, status_key, "status", "state")
            label = _get(item, label_key, "label", "text", "name", "value") or status
        else:
            label, status = item, None
        badge = _badge(label, opts.get("tone") or status, show_dot=opts.get("show_dot", True))
        if badge:
            badges.append(badge)
    badges = _limited(badges, opts.get("max"))
    if not badges:
        return empty_state()
    shape = opts.get("shape") if opts.get("shape") in ("pill", "dot", "square") else "pill"
    return tag("div", "".join(badges), class_=f"rc-status-badges is-{shape}")


def _callout(component: dict, data: Any) -> str:
    opts = options_of(component)
    text_key = field_name(component, "text", "text")
    if isinstance(data, Mapping):
        title = _get(data, field_name(component, "title", "title"), "title", "label") or opts.get("title")
        raw_text = _get(data, text_key, "text", "body", "content", "description")
        if raw_text is None:
            raw_text = opts.get("body")
        items, fields = data.get("items"), data.get("fields") or opts.get("fields")
        badges, status = data.get("badges") or opts.get("badges"), _get(data, "tone", "status", "kind")
    else:
        title, raw_text, items, fields, badges, status = opts.get("title"), data, None, None, None, None
    body = _paragraphs(raw_text, text_key)
    if items is not None:
        body += _list(items, text_key)
    if isinstance(fields, Mapping):
        body += tag("dl", "".join(tag("dt", esc(key)) + tag("dd", esc(value))
                                  for key, value in fields.items()), class_="rc-callout-fields")
    if isinstance(badges, Sequence) and not isinstance(badges, (str, bytes, bytearray)):
        body += "".join(_badge(_get(item, "label", "text") if isinstance(item, Mapping) else item,
                               _get(item, "status", "tone") if isinstance(item, Mapping) else None)
                        for item in badges)
    if not _present(title) and not body:
        return empty_state()
    color, soft = _colors(opts.get("tone") or status or "accent")
    heading = tag("h3", esc(title)) if _present(title) else ""
    aside = tag("aside", heading + body, class_="rc-callout", role="note",
                style=f"border-left:4px solid {color};background-color:{soft}")
    if opts.get("collapsible"):
        summary = tag("summary", esc(title or "Details"))
        aside = tag("details", summary + aside, class_="rc-callout-disclosure",
                    open="open" if opts.get("open") else None)
    return aside


def _summary_hero(component: dict, data: Any) -> str:
    opts = options_of(component)
    if not isinstance(data, Mapping):
        data = {"title": data} if _present(data) else {}
    data_title = _get(data, field_name(component, "title", "title"), "title", "label")
    title = data_title or opts.get("heading")
    value = _get(data, field_name(component, "value", "value"), "value")
    label = _get(data, field_name(component, "label", "label"), "label", "unit")
    description = _get(data, field_name(component, "description", "description"),
                       "description", "summary", "text")
    meta = data.get("meta")
    status = _get(data, "status", "state", "tone")
    if not any(_present(item) for item in (data_title, value, description, meta, status)):
        return empty_state()
    color, soft = _colors(opts.get("tone") or status or "accent")
    eyebrow_text = opts.get("eyebrow") or opts.get("heading_prefix")
    eyebrow = tag("div", esc(eyebrow_text), class_="rc-hero-eyebrow") if _present(eyebrow_text) else ""
    heading = tag("h2", esc(title)) if _present(title) else ""
    main = ""
    if _present(value):
        main = tag("div", esc(_format(value, opts.get("digits", 2), opts.get("suffix", ""))),
                   class_="rc-hero-value")
    if _present(label):
        main += tag("div", esc(label), class_="rc-hero-label")
    badge = _badge(status, status) if opts.get("show_status", True) else ""
    body = _paragraphs(description, field_name(component, "description", "description"))
    meta_html = tag("div", esc(meta), class_="rc-hero-meta") if _present(meta) and not isinstance(meta, (list, tuple, dict)) else _list(meta)
    return tag("section", eyebrow + badge + heading + main + body + meta_html,
               class_="rc-summary-hero", style=f"border-color:{color};background-color:{soft}")


def _metric_grid(component: dict, data: Any) -> str:
    opts = options_of(component)
    records = _records(data, "metrics", "items", "rows", single=True)
    label_key, value_key = field_name(component, "label", "label"), field_name(component, "value", "value")
    delta_key = field_name(component, "delta", "delta")
    value_format = opts.get("value_format")
    format_digits = value_format.get("digits", 2) if isinstance(value_format, Mapping) else opts.get("digits", 2)
    format_suffix = value_format.get("suffix", "") if isinstance(value_format, Mapping) else opts.get("suffix", "")
    if value_format == "integer":
        format_digits = 0
    elif value_format == "percent":
        format_suffix = "%"
    cards = []
    for row in records:
        label = _get(row, label_key, "label", "name", "title")
        value = _get(row, value_key, "value", "amount")
        if not _present(value):
            continue
        delta = _get(row, delta_key, "delta", "change")
        if isinstance(opts.get("sign_value"), str):
            delta = row.get(opts["sign_value"], delta)
        description = _get(row, field_name(component, "description", "description"), "description", "note")
        status = opts.get("tone") or _get(row, "tone", "status")
        color, _ = _colors(status)
        parts = [tag("div", esc(label), class_="rc-metric-label"),
                 tag("div", esc(_format(value, row.get("digits", format_digits),
                                                row.get("suffix", format_suffix))),
                     class_="rc-metric-value", style=f"color:{color}")]
        if _present(delta) and opts.get("show_delta", True):
            delta_text = delta if isinstance(delta, str) else _format(delta, opts.get("delta_digits", 2), opts.get("delta_suffix", ""))
            if opts.get("sign_value") is True and num(delta) is not None and num(delta) > 0:
                delta_text = "+" + str(delta_text)
            parts.append(tag("div", esc(delta_text), class_="rc-metric-delta"))
        parts.append(_paragraphs(description, "description"))
        cards.append(tag("article", "".join(parts), class_="rc-metric-card"))
    if not cards:
        return empty_state()
    columns = _integer(opts.get("columns"), 3, 1, 12)
    return tag("section", "".join(cards), class_="rc-metric-grid",
               style=f"display:grid;grid-template-columns:repeat({columns},minmax(0,1fr))")


def _card_grid(component: dict, data: Any) -> str:
    opts = options_of(component)
    records = _records(data, "cards", "items", "rows", single=True)
    title_key = field_name(component, "title", "title")
    body_key = field_name(component, "body", "body")
    cards = []
    for index, row in enumerate(_limited(records, opts.get("max_items")), 1):
        title = _get(row, title_key, "title", "name", "label")
        body = _paragraphs(_get(row, body_key, "body", "text", "description", "content"), body_key)
        items = _list(row.get("items"), body_key)
        meta, status = row.get("meta"), _get(row, "status", "state", "tone")
        if opts.get("severity_field"):
            status = row.get(str(opts["severity_field"]), status)
        if not _present(title) and not body and not items and not _present(meta) and not _present(status):
            continue
        heading = tag("h3", esc(title)) if _present(title) else ""
        if opts.get("numbered"):
            heading = tag("span", esc(index), class_="rc-card-number", aria_hidden="true") + heading
        badge = _badge(status, status) if opts.get("show_status", True) else ""
        footer = tag("footer", esc(meta)) if _present(meta) and not isinstance(meta, (dict, list, tuple)) else _list(meta)
        cards.append(tag("article", badge + heading + body + items + footer, class_="rc-card"))
    if not cards:
        return empty_state()
    columns = 1 if opts.get("layout") in ("list", "stack") else _integer(opts.get("columns"), 3, 1, 12)
    return tag("section", "".join(cards), class_="rc-card-grid",
               style=f"display:grid;grid-template-columns:repeat({columns},minmax(0,1fr))")


def _disclosure(component: dict, data: Any) -> str:
    opts = options_of(component)
    summary_key = field_name(component, "summary", "summary")
    text_key = field_name(component, "text", "text")
    if isinstance(data, Mapping):
        summary = _get(data, summary_key, "summary", "title", "label")
        raw_text = _get(data, text_key, "text", "body", "content", "description")
        items, opened = data.get("items"), data.get("open", False)
    else:
        summary, raw_text, items, opened = None, data, None, False
    body = _paragraphs(raw_text, text_key)
    if items is not None:
        body += _list(items, text_key)
    if not _present(summary) and not body:
        return empty_state()
    summary = opts.get("summary") or summary or "Details"
    if "open" in opts:
        opened = opts["open"]
    content = tag("summary", esc(summary)) + tag("div", body, class_="rc-disclosure-body")
    return tag("details", content, open="open" if bool(opened) else None, class_="rc-disclosure")


def _version_timeline(component: dict, data: Any) -> str:
    opts = options_of(component)
    records = _records(data, "entries", "versions", "items", "events", "rows")
    version_key = field_name(component, "version", "version")
    date_key, title_key = field_name(component, "date", "date"), field_name(component, "title", "title")
    entries = []
    for row in records:
        version = _get(row, version_key, "version", "name", "label")
        date = _get(row, date_key, "date", "time")
        title = _get(row, title_key, "title", "summary", "description")
        changes = row.get("changes")
        if any(_present(item) for item in (version, date, title, changes)):
            entries.append((version, date, title, changes, bool(row.get("current"))))
    if opts.get("reverse"):
        entries.reverse()
    if opts.get("sort") in ("date", "asc", "ascending"):
        entries.sort(key=lambda item: str(item[1] or ""))
    elif opts.get("sort") in ("desc", "descending"):
        entries.sort(key=lambda item: str(item[1] or ""), reverse=True)
    entries = _limited(entries, opts.get("max_items"))
    if len(entries) < 2:
        return empty_state("至少需要两个有效版本")
    items = []
    for version, date, title, changes, current in entries:
        color, _ = _colors("accent" if current else "neutral")
        head = tag("span", "", class_="rc-timeline-dot", aria_hidden="true",
                   style=f"border-color:{color};background-color:{color}")
        if _present(version):
            head += tag("strong", esc(version), class_="rc-version-name")
        if _present(date) and opts.get("show_dates", True):
            head += tag("time", esc(date), datetime=str(date))
        body = _paragraphs(title, title_key, "rc-version-summary")
        if opts.get("show_changes", True):
            body += _list(changes, title_key)
        items.append(tag("li", head + body, class_="rc-version-item" + (" is-current" if current else "")))
    heading = tag("h3", esc(opts["title"])) if _present(opts.get("title")) else ""
    return tag("section", heading + tag("ol", "".join(items), class_="rc-version-timeline"),
               class_="rc-version-timeline-wrap")


_RENDERERS = {
    "prose": _prose,
    "data_table": _data_table,
    "matrix_table": _matrix_table,
    "status_badge": _status_badge,
    "callout": _callout,
    "summary_hero": _summary_hero,
    "metric_grid": _metric_grid,
    "card_grid": _card_grid,
    "disclosure": _disclosure,
    "version_timeline": _version_timeline,
}


def render(component: dict, data: Any) -> str:
    """Render one normalized component dataset as an escaped static HTML fragment."""
    if not isinstance(component, Mapping):
        raise TypeError("component must be a mapping")
    kind = component.get("type")
    if not isinstance(kind, str) or kind not in _RENDERERS:
        raise ValueError(f"unsupported content component type: {kind!r}")
    return _RENDERERS[kind](component, data)


EXAMPLES: dict[str, dict] = {
    "prose": {"title": "Overview", "paragraphs": ["Plain text remains readable without JavaScript."]},
    "data_table": {"columns": ["name", "value"], "rows": [{"name": "Alpha", "value": 12.5}]},
    "matrix_table": {"columns": ["Q1"], "rows": [{"label": "Revenue"}], "cells": [[10]]},
    "status_badge": {"label": "Ready", "status": "success"},
    "callout": {"kind": "note", "title": "Note", "body": "A static callout."},
    "summary_hero": {"title": "Snapshot", "value": 128, "label": "reports", "description": "Summary text."},
    "metric_grid": {"items": [{"label": "Coverage", "value": 98.2, "suffix": "%"}]},
    "card_grid": {"items": [{"title": "Card", "body": "Supporting text.", "status": "active"}]},
    "disclosure": {"summary": "Details", "content": "Native disclosure content.", "open": True},
    "version_timeline": {"entries": [
        {"version": "1.0", "date": "2026-01-01", "title": "Initial version"},
        {"version": "1.1", "date": "2026-01-02", "title": "Update"},
    ]},
}


__all__ = ["render", "EXAMPLES"]

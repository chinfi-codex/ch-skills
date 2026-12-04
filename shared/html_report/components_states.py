"""Static HTML/SVG renderers for state and temporal report components.

Inputs are normalized component datasets, not domain evidence.  Status values
only select semantic theme colors; the renderer never adds domain judgments.
"""
from __future__ import annotations
import calendar
import datetime as dt
from typing import Any, Mapping, Sequence
from .component_kit import color as palette_color, empty_state, empty_tag, encoding_of, esc, field_name, num, options_of, scale, svg_text, tag, values_for
_TONES = {'pos': ('var(--pos)', 'var(--pos-soft)'), 'neg': ('var(--neg)', 'var(--neg-soft)'), 'warn': ('var(--warn)', 'var(--warn-soft)'), 'accent': ('var(--accent)', 'var(--accent-soft)'), 'neutral': ('var(--ink-3)', 'var(--surface-2)')}
_TONE_ALIASES = {'positive': 'pos', 'success': 'pos', 'succeeded': 'pos', 'ok': 'pos', 'done': 'pos', 'complete': 'pos', 'completed': 'pos', 'active': 'pos', 'ready': 'pos', 'pass': 'pos', 'passed': 'pos', 'healthy': 'pos', 'negative': 'neg', 'danger': 'neg', 'error': 'neg', 'failed': 'neg', 'failure': 'neg', 'critical': 'neg', 'blocked': 'neg', 'warning': 'warn', 'pending': 'warn', 'delayed': 'warn', 'caution': 'warn', 'info': 'accent', 'current': 'accent', 'running': 'accent', 'primary': 'accent', 'default': 'neutral', 'inactive': 'neutral', 'none': 'neutral'}
_SEMANTIC_COLORS = frozenset((f'var(--{name})' for name in ('accent', 'violet', 'purple', 'cyan', 'blue', 'orange', 'clay', 'pos', 'neg', 'warn', 'green', 'red', 'yellow', 'ink-1', 'ink-2', 'ink-3', 'ink-4')))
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
    key = str(value or 'neutral').strip().lower().replace('_', '-')
    key = _TONE_ALIASES.get(key, key)
    return key if key in _TONES else 'neutral'
def _colors(value: Any) -> tuple[str, str]:
    return _TONES[_tone(value)]
def _semantic_color(value: Any) -> str | None:
    text = str(value or '').strip()
    return text if text in _SEMANTIC_COLORS else None
def _integer(value: Any, default: int, low: int, high: int) -> int:
    try:
        result = int(value)
    except (TypeError, ValueError, OverflowError):
        return default
    return max(low, min(high, result))
def _limited(items: list[Any], value: Any) -> list[Any]:
    limit = _integer(value, 0, 0, 10000)
    return items[:limit] if limit else items
def _records(data: Any, *keys: str, single: bool=False) -> list[dict[str, Any]]:
    if isinstance(data, Mapping):
        if single and (not any((key in data for key in keys))):
            return [dict(data)] if data else []
        return values_for(data, *keys)
    return values_for(data)
def _items(value: Any) -> list[Any]:
    if isinstance(value, Sequence) and (not isinstance(value, (str, bytes, bytearray))):
        return list(value)
    if isinstance(value, Mapping):
        return values_for(value, 'items', 'steps', 'states', 'events')
    return []
def _paragraph(value: Any) -> str:
    return tag('p', esc(value)) if _present(value) else ''
def _badge(label: Any, status: Any=None, color_value: Any=None) -> str:
    if not _present(label):
        return ''
    tone_color, soft = _colors(status)
    color = _semantic_color(color_value) or tone_color
    dot = tag('span', '', class_='rc-status-dot', aria_hidden='true', style=f'background-color:{color}')
    return tag('span', dot + esc(label), class_=f'rc-status-badge rc-tone-{_tone(status)}', style=f'color:{color};background-color:{soft};border-color:{color}')
def _columns(value: Any) -> list[dict[str, Any]]:
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes, bytearray)):
        return []
    result = []
    for item in value:
        if isinstance(item, str) and item:
            result.append({'key': item, 'label': item})
        elif isinstance(item, Mapping):
            key = _get(item, 'field', 'key', 'name', 'id')
            if _present(key):
                result.append({'key': key, 'label': _get(item, 'label', 'title') or key})
    return result
def _state_ribbon(component: dict, data: Any) -> str:
    opts = options_of(component)
    records = _records(data, 'steps', 'states', 'items', 'rows')
    state_map = opts.get('state_map') or (data.get('state_map') if isinstance(data, Mapping) else None) or {}
    if opts.get('merge_runs'):
        merged = []
        for row in records:
            state = _get(row, field_name(component, 'status', 'status'), 'status', 'state')
            if merged and _get(merged[-1], field_name(component, 'status', 'status'), 'status', 'state') == state:
                merged[-1]['end'] = _get(row, 'end', 'date') or merged[-1].get('end')
            else:
                merged.append(dict(row))
        records = merged
    label_key = field_name(component, 'label', 'label')
    status_key = field_name(component, 'status', 'status')
    description_key = field_name(component, 'description', 'description')
    items = []
    for index, row in enumerate(records, 1):
        raw_state = _get(row, status_key, 'status', 'state') or opts.get('missing_state')
        spec = state_map.get(str(raw_state), {}) if isinstance(state_map, Mapping) else {}
        if not isinstance(spec, Mapping):
            spec = {'label': spec}
        status = _get(row, 'tone') or _get(spec, 'tone', 'status') or raw_state
        label = _get(row, label_key, 'label', 'name', 'title') or _get(spec, 'label', 'text') or raw_state
        description = _get(row, description_key, 'description', 'note', 'text')
        if not any((_present(value) for value in (label, status, description))):
            continue
        color, soft = _colors(status)
        color = _semantic_color(_get(row, 'color') or _get(spec, 'color')) or color
        marker = tag('span', esc(index) if opts.get('show_index', True) else '', class_='rc-ribbon-marker', aria_hidden='true', style=f'color:{color};background-color:{soft};border-color:{color}')
        body = tag('strong', esc(label))
        if opts.get('show_status', False) and _present(raw_state):
            body += tag('span', esc(raw_state), class_='rc-ribbon-status', style=f'color:{color}')
        if opts.get('date_axis'):
            start, end = (_get(row, 'start', 'date'), _get(row, 'end'))
            date_text = str(start or '') + (f' – {end}' if _present(end) else '')
            if start is not None:
                body += tag('time', esc(date_text), datetime=str(start))
        body += _paragraph(description)
        items.append(tag('li', marker + tag('div', body, class_='rc-ribbon-copy'), class_='rc-ribbon-step', style=f'border-color:{color}'))
    if not items:
        return empty_state()
    orientation = 'vertical' if opts.get('orientation') == 'vertical' else 'horizontal'
    style = 'display:grid'
    if orientation == 'horizontal':
        style += f';grid-template-columns:repeat({len(items)},minmax(0,1fr))'
    return tag('ol', ''.join(items), class_=f'rc-state-ribbon is-{orientation}', style=style)
def _long_state_matrix(component: dict, data: Mapping[str, Any]) -> str:
    opts = options_of(component)
    entities = values_for(data, 'entities')
    raw_dates = data.get('dates')
    if not isinstance(raw_dates, Sequence) or isinstance(raw_dates, (str, bytes, bytearray)):
        return empty_state()
    dates = []
    for item in raw_dates:
        key = _get(item, 'id', 'date', 'key', 'label') if isinstance(item, Mapping) else item
        label = _get(item, 'label', 'date') or key if isinstance(item, Mapping) else item
        if _present(key):
            dates.append((key, label))
    state_map = opts.get('state_map') or data.get('state_map') or {}
    entity_key = field_name(component, 'entity', 'entity_id')
    date_key = field_name(component, 'date', 'date')
    status_key = field_name(component, 'status', 'state')
    lookup = {}
    for cell in values_for(data, 'cells'):
        entity_id, date = (_get(cell, entity_key, 'entity_id', 'id'), _get(cell, date_key, 'date'))
        state = _get(cell, status_key, 'state', 'status')
        spec = state_map.get(str(state), {}) if isinstance(state_map, Mapping) else {}
        if not isinstance(spec, Mapping):
            spec = {'label': spec}
        label = _get(cell, 'label', 'value', 'text') or _get(spec, 'label', 'text') or state
        if _present(entity_id) and _present(date) and _present(label):
            lookup[str(entity_id), str(date)] = (label, _get(cell, 'tone') or _get(spec, 'tone', 'status') or state, _get(cell, 'color') or _get(spec, 'color'), state)
    if not lookup:
        return empty_state()
    body = []
    for entity in entities:
        entity_id = _get(entity, 'id', 'entity_id', 'key', 'label')
        label = _get(entity, field_name(component, 'label', 'label'), 'label', 'name') or entity_id
        cells = [lookup.get((str(entity_id), str(date))) for date, _ in dates]
        if not any(cells):
            continue
        transitions, previous = (0, None)
        for cell in cells:
            if cell is not None:
                transitions += int(previous is not None and cell[3] != previous)
                previous = cell[3]
        body.append((label, cells, transitions))
    if not body:
        return empty_state()
    head = tag('tr', tag('th', '', scope='col') + ''.join((tag('th', esc(label), scope='col') for _, label in dates)) + (tag('th', 'Δ', scope='col') if opts.get('show_transition_count') else ''))
    rows_html = []
    for label, cells, transitions in body:
        rendered = [tag('th', esc(label), scope='row')]
        rendered.extend((tag('td', _badge(cell[0], cell[1], cell[2]) if cell else '') for cell in cells))
        if opts.get('show_transition_count'):
            rendered.append(tag('td', esc(transitions), class_='rc-transition-count'))
        rows_html.append(tag('tr', ''.join(rendered)))
    table = tag('table', tag('thead', head) + tag('tbody', ''.join(rows_html)), class_='rc-table rc-state-matrix')
    return tag('div', table, class_='table-wrap rc-table-wrap')
def _state_matrix(component: dict, data: Any) -> str:
    if isinstance(data, Mapping) and all((key in data for key in ('entities', 'dates', 'cells'))):
        return _long_state_matrix(component, data)
    opts, enc = (options_of(component), encoding_of(component))
    records = _records(data, 'rows', 'items')
    source = opts.get('columns') or enc.get('columns')
    if source is None and isinstance(data, Mapping):
        source = data.get('columns', data.get('states'))
    columns = _columns(source)
    if not records or not columns:
        return empty_state()
    label_key = field_name(component, 'label', 'label')
    values_key = field_name(component, 'values', 'values')
    status_key = field_name(component, 'status', 'status')
    cell_label_key = field_name(component, 'value', 'label')
    body, legend = ([], {})
    for row in records:
        row_label = _get(row, label_key, 'label', 'name', 'title')
        values = _get(row, values_key, 'values', 'cells', 'states')
        cells = []
        for index, column in enumerate(columns):
            if isinstance(values, Mapping):
                value = values.get(column['key'])
            elif isinstance(values, Sequence) and (not isinstance(values, (str, bytes, bytearray))):
                value = values[index] if index < len(values) else None
            else:
                value = row.get(column['key'])
            if isinstance(value, Mapping):
                status = _get(value, status_key, 'status', 'state', 'tone')
                label = _get(value, cell_label_key, 'label', 'value', 'text') or status
            else:
                label, status = (value, value)
            cells.append((label, status))
            if _present(label):
                legend[str(label)] = status
        if _present(row_label) or any((_present(label) for label, _ in cells)):
            body.append((row_label, cells))
    body = _limited(body, opts.get('max_rows'))
    if not body:
        return empty_state()
    head = tag('tr', tag('th', esc(opts.get('row_header', '')), scope='col') + ''.join((tag('th', esc(column['label']), scope='col') for column in columns)))
    rows_html = []
    for row_label, cells in body:
        rendered = [tag('th', esc(row_label), scope='row')]
        rendered.extend((tag('td', _badge(label, status)) for label, status in cells))
        rows_html.append(tag('tr', ''.join(rendered)))
    table = tag('table', tag('thead', head) + tag('tbody', ''.join(rows_html)), class_='rc-table rc-state-matrix')
    result = tag('div', table, class_='table-wrap rc-table-wrap')
    if opts.get('show_legend') and legend:
        result += tag('div', ''.join((_badge(label, status) for label, status in legend.items())), class_='rc-state-matrix-legend')
    return result
def _event_timeline(component: dict, data: Any) -> str:
    opts = options_of(component)
    date_scale = str(opts.get('date_scale') or 'calendar').strip().lower()
    if date_scale != 'sequence':
        return _event_date_timeline(component, data)
    records = _records(data, 'events', 'items', 'rows')
    date_key = field_name(component, 'date', 'date')
    title_key = field_name(component, 'title', 'title')
    description_key = field_name(component, 'description', 'description')
    status_key = field_name(component, 'status', 'status')
    category_map = opts.get('category_map') or {}
    entries = []
    for row in records:
        date = _get(row, date_key, 'date', 'time', 'at')
        title = _get(row, title_key, 'title', 'name', 'label')
        description = _get(row, description_key, 'description', 'note', 'text')
        status = _get(row, status_key, 'status', 'state', 'tone')
        category = _get(row, 'category')
        spec = category_map.get(str(category), {}) if isinstance(category_map, Mapping) else {}
        if not isinstance(spec, Mapping):
            spec = {'color': spec}
        category_label = _get(spec, 'label', 'text') or category
        color = _get(row, 'color') or _get(spec, 'color')
        if any((_present(value) for value in (date, title, description, status, category))):
            entries.append((date, title, description, status or category, bool(row.get('current')), category_label, color))
    if opts.get('reverse'):
        entries.reverse()
    entries = _limited(entries, opts.get('max_items'))
    if not entries:
        return empty_state()
    items = []
    for date, title, description, status, current, category_label, color_value in entries:
        color, _ = _colors(status)
        color = _semantic_color(color_value) or color
        dot = tag('span', '', class_='rc-timeline-dot', aria_hidden='true', style=f'background-color:{color};border-color:{color}')
        head = ''
        if _present(date):
            head += tag('time', esc(date), datetime=str(date))
        if opts.get('show_status', True):
            head += _badge(category_label, status, color_value)
        heading = tag('strong', esc(title)) if _present(title) else ''
        body = _paragraph(description) if opts.get('show_description', True) else ''
        items.append(tag('li', dot + tag('div', head + heading + body, class_='rc-event-copy'), class_='rc-event-item' + (' is-current' if current else ''), aria_current='step' if current else None))
    heading = tag('h3', esc(opts['title'])) if _present(opts.get('title')) else ''
    return tag('section', heading + tag('ol', ''.join(items), class_='rc-event-timeline'), class_='rc-event-timeline-wrap')
def _date_value(value: Any) -> dt.date | None:
    if isinstance(value, dt.datetime):
        return value.date()
    if isinstance(value, dt.date):
        return value
    if not isinstance(value, str) or len(value.strip()) < 10:
        return None
    try:
        return dt.date.fromisoformat(value.strip()[:10])
    except ValueError:
        return None


def _event_text_width(value: Any) -> float:
    """Approximate the static SVG label footprint, including CJK glyphs."""
    return sum(11.5 if ord(char) > 0x2E7F else 6.4 for char in str(value or ''))


def _event_clip(value: Any, max_pixels: float) -> str:
    text = str(value or '')
    if _event_text_width(text) <= max_pixels:
        return text
    result = ''
    for char in text:
        if _event_text_width(result + char) > max_pixels - 12:
            return result + '…'
        result += char
    return result


def _event_date_timeline(component: dict, data: Any) -> str:
    """Render dated events on a proportional horizontal calendar axis."""
    opts = options_of(component)
    records = _records(data, 'events', 'items', 'rows')
    date_key = field_name(component, 'date', 'date')
    title_key = field_name(component, 'title', 'title')
    description_key = field_name(component, 'description', 'description')
    status_key = field_name(component, 'status', 'status')
    category_map = opts.get('category_map') or {}
    report_source = opts.get('report_date')
    if report_source is None and isinstance(data, Mapping):
        report_source = data.get('report_date')
    report_day = _date_value(report_source)
    entries = []
    for index, row in enumerate(records):
        date = _date_value(_get(row, date_key, 'date', 'time', 'at'))
        if date is None:
            continue
        title = _get(row, title_key, 'title', 'name', 'label')
        description = _get(row, description_key, 'description', 'note', 'text')
        status = _get(row, status_key, 'status', 'state', 'tone')
        category = _get(row, 'category')
        spec = category_map.get(str(category), {}) if isinstance(category_map, Mapping) else {}
        if not isinstance(spec, Mapping):
            spec = {'color': spec}
        category_label = _get(spec, 'label', 'text') or category
        row_color = _semantic_color(row.get('color'))
        category_color = _semantic_color(_get(spec, 'color'))
        color = row_color or category_color or _colors(status or _get(spec, 'tone', 'status') or category)[0]
        category_color = category_color or color
        label = title if _present(title) else (category_label or status or date.isoformat())
        raw_days = num(row.get('days'))
        days = int(raw_days) if raw_days is not None and raw_days.is_integer() else None
        if days is None and report_day is not None:
            days = (date - report_day).days
        date_line = row.get('date_line')
        if not _present(date_line):
            relative = '' if days is None else ('今日' if days == 0 else f'{days:+d}d')
            date_line = date.isoformat()[5:] + (f' · {relative}' if relative else '')
        current = bool(row.get('current'))
        is_today = ((report_day is not None and date == report_day) or
                    (report_day is None and days == 0))
        entries.append({
            'index': index, 'date': date, 'title': label, 'description': description,
            'category': category, 'category_label': category_label, 'color': color,
            'category_color': category_color, 'days': days, 'date_line': str(date_line),
            'current': current, 'is_today': is_today,
        })
    if opts.get('reverse'):
        entries.reverse()
    entries = _limited(entries, opts.get('max_items'))
    if not entries:
        return empty_state()
    entries.sort(key=lambda entry: (entry['date'], entry['index']))

    dated_domain = [entry['date'] for entry in entries]
    if report_day is not None:
        dated_domain.append(report_day)
    start, end = min(dated_domain), max(dated_domain)
    domain = (float(start.toordinal()), float(end.toordinal()))
    width = _integer(opts.get('width'), 960, 320, 2400)
    left = right = 46
    chart_range = (float(left), float(width - right))
    lane_height = 42

    def date_x(value: dt.date) -> float:
        return scale(domain, chart_range, float(value.toordinal()))

    collision = opts.get('lane_collision', 'stack')
    stack_labels = collision is not False and str(collision or 'stack').strip().lower() not in {
        'none', 'off', 'overlap',
    }
    lane_edges: dict[int, float] = {}
    max_above = max_below = 0
    for entry in entries:
        node_x = date_x(entry['date'])
        display_title = _event_clip(entry['title'], 172)
        display_date = _event_clip(entry['date_line'], 220)
        label_width = max(_event_text_width(display_title), _event_text_width(display_date)) + 10
        label_x = min(max(node_x, left - 8 + label_width / 2),
                      width - right + 8 - label_width / 2)
        lane = 1
        if stack_labels:
            placed = False
            level = 1
            while not placed:
                for candidate in (level, -level):
                    edge = lane_edges.get(candidate)
                    if edge is None or label_x - label_width / 2 > edge + 8:
                        lane = candidate
                        lane_edges[candidate] = label_x + label_width / 2
                        placed = True
                        break
                level += 1
        max_above = max(max_above, lane)
        max_below = max(max_below, -lane)
        entry.update(node_x=node_x, label_x=label_x, label_width=label_width,
                     lane=lane, display_title=display_title, display_date=display_date)

    axis_y = 36 + max_above * lane_height
    height = axis_y + max_below * lane_height + 62
    parts = [empty_tag('line', x1=f'{left - 8:.2f}', x2=f'{width - right + 8:.2f}',
                       y1=f'{axis_y:.2f}', y2=f'{axis_y:.2f}', stroke='var(--line-1)',
                       stroke_width=1.2, class_='rc-event-date-axis')]
    tick_dates = sorted({entry['date'] for entry in entries} |
                        ({report_day} if report_day is not None else set()))
    step = max(1, (len(tick_dates) + 7) // 8)
    visible_ticks = set(tick_dates[::step]) | {tick_dates[-1]}
    if report_day is not None:
        visible_ticks.add(report_day)
    for date in sorted(visible_ticks):
        x = date_x(date)
        parts.append(empty_tag('line', x1=f'{x:.2f}', x2=f'{x:.2f}',
                               y1=f'{axis_y - 4:.2f}', y2=f'{axis_y + 4:.2f}',
                               stroke='var(--line-2)', class_='rc-event-axis-tick',
                               data_date=date.isoformat()))
        parts.append(svg_text(x, height - 12, date.isoformat()[5:], anchor='middle',
                              fill='var(--ink-3)', size=9.5, class_='rc-event-axis-date',
                              data_date=date.isoformat()))
    if report_day is not None:
        report_x = date_x(report_day)
        parts.append(empty_tag('line', x1=f'{report_x:.2f}', x2=f'{report_x:.2f}',
                               y1='26.00', y2=f'{height - 34:.2f}', stroke='var(--accent)',
                               stroke_width=1, stroke_dasharray='3 4', opacity=0.6,
                               class_='rc-event-report-line', data_date=report_day.isoformat()))
        parts.append(svg_text(report_x, 16, f'今日 {report_day.isoformat()[5:]}', anchor='middle',
                              fill='var(--accent)', size=10, font_weight=600,
                              class_='rc-event-report-marker', data_date=report_day.isoformat()))

    for entry in entries:
        node_x, lane = entry['node_x'], entry['lane']
        is_today, current = entry['is_today'], entry['current']
        radius = 6 if is_today else 4.5
        if lane > 0:
            name_y = axis_y - 18 - (lane - 1) * lane_height
            date_y = name_y - 13
            lead_start, lead_end = axis_y - radius - 2, name_y + 4
        else:
            name_y = axis_y + 22 + (-lane - 1) * lane_height
            date_y = name_y + 13.5
            lead_start, lead_end = axis_y + radius + 2, name_y - 9
        tooltip = [entry['date'].isoformat(), str(entry['title'])]
        if _present(entry['category_label']):
            tooltip.append(str(entry['category_label']))
        if _present(entry['description']):
            tooltip.append(str(entry['description']))
        classes = 'rc-event-date-node' + (' is-today' if is_today else '') + (' is-current' if current else '')
        content = tag('title', esc('｜'.join(tooltip)))
        if is_today or current:
            content += empty_tag('circle', cx=f'{node_x:.2f}', cy=f'{axis_y:.2f}', r=f'{radius + 3:.2f}',
                                 fill='none', stroke=entry['color'], stroke_width=1, opacity=0.45,
                                 class_='rc-event-today-ring' if is_today else 'rc-event-current-ring')
        content += empty_tag('circle', cx=f'{node_x:.2f}', cy=f'{axis_y:.2f}', r=f'{radius:.2f}',
                             fill=entry['color'], stroke='var(--surface)', stroke_width=1.5,
                             class_='rc-event-date-dot')
        content += empty_tag('line', x1=f'{node_x:.2f}', x2=f'{node_x:.2f}',
                             y1=f'{lead_start:.2f}', y2=f'{lead_end:.2f}',
                             stroke='var(--line-2)', stroke_width=1, class_='rc-event-date-leader')
        label = svg_text(entry['label_x'], name_y, entry['display_title'], anchor='middle',
                         fill='var(--ink-1)', size=11.5, font_weight=600,
                         class_='rc-event-date-title')
        label += svg_text(entry['label_x'], date_y, entry['display_date'], anchor='middle',
                          fill=entry['color'], size=9.5, font_weight=600,
                          font_family='var(--font-mono)', class_='rc-event-date-line')
        content += tag('g', label, class_='rc-event-date-label', data_lane=lane,
                       data_date=entry['date'].isoformat())
        parts.append(tag('g', content, class_=classes, data_date=entry['date'].isoformat(),
                         data_category=str(entry['category']) if _present(entry['category']) else None,
                         data_days=entry['days'] if entry['days'] is not None else None,
                         data_lane=lane))

    heading = tag('h3', esc(opts['title'])) if _present(opts.get('title')) else ''
    title = opts.get('title') or 'Event timeline'
    svg = tag('svg', tag('title', esc(title)) + ''.join(parts), viewBox=f'0 0 {width} {height}',
              width='100%', height=height, role='img', aria_label=str(title),
              class_='rc-event-date-timeline', xmlns='http://www.w3.org/2000/svg')
    legend_items = []
    seen_categories = set()
    if opts.get('show_legend', True):
        for entry in entries:
            if not _present(entry['category_label']):
                continue
            key = str(entry['category'] if _present(entry['category']) else entry['category_label'])
            if key in seen_categories:
                continue
            seen_categories.add(key)
            dot = tag('span', '', class_='rc-status-dot', aria_hidden='true',
                      style=f"background-color:{entry['category_color']}")
            legend_items.append(tag('span', dot + esc(entry['category_label']),
                                    class_='rc-event-category', data_category=key,
                                    style=f"color:{entry['category_color']}"))
    legend = tag('div', ''.join(legend_items), class_='rc-event-date-legend') if legend_items else ''
    return tag('section', heading + svg + legend, class_='rc-event-timeline-wrap is-calendar')


def _week_start(value: Any) -> int:
    if isinstance(value, str):
        names = {name.lower(): index for index, name in enumerate(calendar.day_name)}
        names.update({name.lower(): index for index, name in enumerate(calendar.day_abbr)})
        if value.lower() in names:
            return names[value.lower()]
    return _integer(value, 0, 0, 6)
def _event_calendar(component: dict, data: Any) -> str:
    opts = options_of(component)
    records = _records(data, 'events', 'items', 'rows')
    date_key = field_name(component, 'date', 'date')
    title_key = field_name(component, 'title', 'title')
    description_key = field_name(component, 'description', 'description')
    status_key = field_name(component, 'status', 'status')
    events = []
    for row in records:
        date, title = (_date_value(_get(row, date_key, 'date', 'time', 'at')), _get(row, title_key, 'title', 'name', 'label'))
        description, status = (_get(row, description_key, 'description', 'note', 'text'), _get(row, status_key, 'status', 'state', 'tone'))
        title = title or description or status
        if date is not None and _present(title): events.append((date, title, description, status))
    if not events:
        return empty_state()
    first = events[0][0]
    data_year = data.get('year') if isinstance(data, Mapping) else None
    data_month = data.get('month') if isinstance(data, Mapping) else None
    year = _integer(opts.get('year', data_year), first.year, 1, 9999)
    month = _integer(opts.get('month', data_month), first.month, 1, 12)
    events = [event for event in events if event[0].year == year and event[0].month == month]
    sort = opts.get('sort')
    if sort in ('date', 'asc', 'ascending', 'desc', 'descending', 'reverse'):
        events.sort(key=lambda event: event[0], reverse=sort in ('desc', 'descending', 'reverse'))
    events = _limited(events, opts.get('max_items'))
    if not events:
        return empty_state('所选月份暂无事件')
    by_day: dict[int, list[tuple[Any, Any, Any]]] = {}
    for date, title, description, status in events: by_day.setdefault(date.day, []).append((title, description, status))
    firstweekday = _week_start(opts.get('week_start', opts.get('firstweekday')))
    weeks = calendar.Calendar(firstweekday=firstweekday).monthdayscalendar(year, month)
    labels = opts.get('weekday_labels')
    if not isinstance(labels, Sequence) or isinstance(labels, (str, bytes, bytearray)) or len(labels) != 7:
        labels = list(calendar.day_abbr)[firstweekday:] + list(calendar.day_abbr)[:firstweekday]
    head = tag('tr', ''.join((tag('th', esc(label), scope='col') for label in labels)))
    rows_html = []
    maximum = _integer(opts.get('max_events_per_day'), 0, 0, 100)
    for week in weeks:
        cells = []
        for day in week:
            if not day:
                cells.append(tag('td', '', class_='is-outside-month', aria_hidden='true'))
                continue
            date = dt.date(year, month, day)
            content = tag('time', esc(day), datetime=date.isoformat(), class_='rc-calendar-day')
            day_events = by_day.get(day, [])
            visible = day_events[:maximum] if maximum else day_events
            for title, description, status in visible:
                color, soft = _colors(status)
                text = tag('span', esc(title), class_='rc-calendar-event-title')
                if opts.get('show_description') and _present(description): text += tag('small', esc(description))
                content += tag('div', text, class_='rc-calendar-event', style=f'color:{color};background-color:{soft};border-color:{color}')
            if len(day_events) > len(visible): content += tag('span', esc(f'+{len(day_events) - len(visible)}'), class_='rc-calendar-more')
            cells.append(tag('td', content, class_='has-events' if day_events else None))
        rows_html.append(tag('tr', ''.join(cells)))
    caption = tag('caption', esc(opts.get('caption') or f'{year:04d}-{month:02d}'))
    table = tag('table', caption + tag('thead', head) + tag('tbody', ''.join(rows_html)), class_='rc-event-calendar')
    return tag('section', table, class_='rc-event-calendar-wrap')
def _lifecycle_lanes(component: dict, data: Mapping[str, Any]) -> dict[str, Any]:
    opts = options_of(component)
    dates = list(data.get('dates') or [])
    window = opts.get('window', 'all')
    if isinstance(window, Sequence) and (not isinstance(window, (str, bytes, bytearray))):
        allowed = {str(item) for item in window}
        dates = [item for item in dates if str(item) in allowed]
    elif num(window) is not None:
        count = max(0, int(num(window)))
        dates = dates[-count:] if count else []
    lookup = {}
    for cell in values_for(data, 'states'):
        key = (str(_get(cell, 'entity_id', 'id')), str(_get(cell, 'date')))
        lookup[key] = cell
    lanes = []
    for entity in values_for(data, 'entities'):
        entity_id = _get(entity, 'id', 'entity_id', 'key')
        steps = []
        for date in dates:
            cell = lookup.get((str(entity_id), str(date)))
            if not cell:
                continue
            policy = opts.get('currency_policy', 'error')
            if cell.get('stale') and policy == 'error':
                raise ValueError("stale lifecycle state rejected by currency_policy='error'")
            if cell.get('stale') and policy == 'skip':
                continue
            state = _get(cell, 'state', 'status')
            evidence = opts.get('evidence_fields') or []
            details = [f'{key}={cell[key]}' for key in evidence if key in cell]
            steps.append({'label': _get(cell, 'label', 'text') or state, 'status': state, 'description': ' · '.join([str(date), *details])})
        lanes.append({'label': _get(entity, 'label', 'name') or entity_id, 'steps': steps})
    return {'lanes': lanes}
def _lifecycle_swimlane(component: dict, data: Any) -> str:
    if isinstance(data, Mapping) and all((key in data for key in ('entities', 'dates', 'states'))):
        data = _lifecycle_lanes(component, data)
    opts = options_of(component)
    lanes = _records(data, 'lanes', 'items', 'rows')
    lane_key = field_name(component, 'lane', 'lane')
    steps_key = field_name(component, 'steps', 'steps')
    label_key = field_name(component, 'label', 'label')
    status_key = field_name(component, 'status', 'status')
    rendered = []
    for lane in lanes:
        lane_label = _get(lane, lane_key, 'lane', 'label', 'name', 'title', 'group')
        steps = _items(_get(lane, steps_key, 'steps', 'states', 'phases', 'items'))
        items = []
        for index, step in enumerate(steps, 1):
            if isinstance(step, Mapping):
                status = _get(step, status_key, 'status', 'state', 'tone')
                label = _get(step, label_key, 'label', 'name', 'title', 'state') or status
                description = _get(step, field_name(component, 'description', 'description'), 'description', 'note', 'text')
            else:
                label, status, description = (step, None, None)
            if not _present(label):
                continue
            color, soft = _colors(status)
            marker = tag('span', esc(index) if opts.get('show_index') else '', class_='rc-swimlane-marker', style=f'background-color:{soft};border-color:{color}')
            copy = tag('strong', esc(label))
            if opts.get('show_status', True) and _present(status):
                copy += tag('span', esc(status), style=f'color:{color}')
            copy += _paragraph(description)
            items.append(tag('li', marker + tag('div', copy), style=f'border-color:{color}'))
        if items:
            heading = tag('h3', esc(lane_label)) if _present(lane_label) else ''
            rendered.append(tag('div', heading + tag('ol', ''.join(items)), class_='rc-swimlane'))
    if not rendered:
        return empty_state()
    return tag('section', ''.join(rendered), class_='rc-lifecycle-swimlane')
def _time_number(value: Any) -> float | None:
    number = num(value)
    if number is not None:
        return number
    if isinstance(value, str):
        value = value.strip().replace('Z', '+00:00')
        try:
            value = dt.datetime.fromisoformat(value)
        except ValueError:
            return None
    if isinstance(value, dt.datetime):
        if value.tzinfo is not None:
            value = value.astimezone(dt.timezone.utc).replace(tzinfo=None)
        return float(value.toordinal() * 86400 + value.hour * 3600 + value.minute * 60 + value.second) + value.microsecond / 1000000.0
    if isinstance(value, dt.date):
        return float(value.toordinal() * 86400)
    return None
def _time_label(value: Any) -> str:
    number = num(value)
    if number is not None:
        return f'{number:,.2f}'.rstrip('0').rstrip('.')
    if isinstance(value, (dt.date, dt.datetime)):
        return value.isoformat()
    return '' if value is None else str(value)
def _timeline_records(data: Any, lane_key: str, steps_key: str) -> list[dict[str, Any]]:
    if not isinstance(data, Mapping) or 'lanes' not in data:
        return _records(data, 'segments', 'states', 'items', 'events', 'rows', single=True)
    result = []
    for lane in values_for(data, 'lanes'):
        lane_label = _get(lane, lane_key, 'lane', 'label', 'name', 'title')
        for state in _items(_get(lane, steps_key, 'states', 'segments', 'steps', 'items')):
            if isinstance(state, Mapping):
                record = dict(state)
                record.setdefault(lane_key, lane_label)
                result.append(record)
    return result
def _flag(value: Any) -> bool:
    if isinstance(value, str):
        return value.strip().lower() in {'1', 'true', 'yes', 'on', 'gate'}
    return bool(value)
def _day_key(value: Any) -> str:
    date = _date_value(value)
    if date is not None:
        return date.isoformat()
    return '' if value is None else str(value).strip()
def _details(value: Any) -> str:
    if isinstance(value, Mapping):
        return ' · '.join((f'{key}={item}' for key, item in value.items()))
    if isinstance(value, Sequence) and (not isinstance(value, (str, bytes, bytearray))):
        return ' · '.join((str(item) for item in value))
    return '' if value is None else str(value)
def _dated_values(source: Any, key: str) -> dict[str, Any]:
    if isinstance(source, Mapping):
        for wrapper in ('values', 'data', 'points', 'series', 'rows'):
            if wrapper in source and isinstance(source[wrapper], (Mapping, list, tuple)):
                return _dated_values(source[wrapper], key)
        return {day: _get(value, key, 'value', 'y') if isinstance(value, Mapping) else value
                for date, value in source.items() for day in [_day_key(date)] if day}
    return {day: _get(item, key, 'value', 'y') for item in _items(source) if isinstance(item, Mapping)
            for day in [_day_key(_get(item, 'date', 'x', 'at'))] if day}
def _panel_values(panel: Mapping[str, Any], data: Mapping[str, Any], states: list[dict[str, Any]]) -> tuple[str, dict[str, Any]]:
    key = str(_get(panel, 'key', 'id', 'name') or '')
    source = next((panel[name] for name in ('values', 'data', 'points', 'series', 'rows') if name in panel), None)
    values = _dated_values(source, key)
    if not values:
        values = _dated_values(data.get(key) or data.get('scores'), key)
    for row in states:
        day = _day_key(_get(row, 'date', 'x', 'at'))
        for container in (row, row.get('values'), row.get('panels')):
            if day and isinstance(container, Mapping) and (key in container):
                values[day] = container[key]
    return (key, values)
def _daily_state_timeline(component: dict, data: Mapping[str, Any]) -> str:
    opts = options_of(component)
    states = values_for(data, 'states')
    state_by = {day: (str(state), row) for row in states
                for day, state in [(_day_key(_get(row, 'date', 'x', 'at')), _get(row, 'state', 'label', 'name'))]
                if day and _present(state)}
    panels = []
    raw_panels = data.get('numeric_panels') or opts.get('numeric_panels') or []
    for index, panel in enumerate((item for item in _items(raw_panels) if isinstance(item, Mapping))):
        key, raw_values = _panel_values(panel, data, states)
        maximum = num(_get(panel, 'max', 'domain_max'))
        values = {day: value for day, raw in raw_values.items() if (value := num(raw)) is not None}
        if key and maximum is not None and (maximum > 0) and values:
            panels.append({'key': key, 'label': _get(panel, 'label', 'title') or key, 'max': maximum, 'threshold': num(panel.get('threshold')), 'values': values, 'color': _semantic_color(panel.get('color')) or palette_color(index + 1)})
    raw_events = data.get('binary_events') or opts.get('binary_events') or []
    events = {day: {'gate': _flag(row.get('gate')), 'details': row.get('details'),
                    'label': _get(row, 'label', 'title')}
              for row in (item for item in _items(raw_events) if isinstance(item, Mapping))
              for day in [_day_key(_get(row, 'date', 'x', 'at'))] if day}
    raw_bands = opts.get('event_bands', data.get('event_bands'))
    if raw_bands is True or raw_bands == 'gate':
        bands = [{'date': day, 'label': 'Gate'} for day, event in events.items() if event['gate']]
    elif isinstance(raw_bands, Mapping):
        bands = [raw_bands]
    else:
        bands = [item for item in _items(raw_bands) if isinstance(item, Mapping)]
    clean_bands = [(day, band) for band in bands
                   for day in [_day_key(_get(band, 'date', 'x', 'at'))] if day]
    configured = opts.get('align_dates')
    if isinstance(configured, Sequence) and (not isinstance(configured, (str, bytes, bytearray))):
        dates = list(dict.fromkeys(filter(None, (_day_key(item) for item in configured))))
    else:
        dates = set(state_by) | set(events) | {day for day, _ in clean_bands}
        dates.update((day for panel in panels for day in panel['values']))
        dates = list(dates)
    dates.sort(key=lambda day: (0, _time_number(day)) if _time_number(day) is not None else (1, day))
    if not dates or not (state_by or panels or events):
        return empty_state()
    width = _integer(opts.get('width'), 720, 240, 2400)
    label_width = _integer(opts.get('label_width'), 132, 60, 240)
    left, right, top, bottom, gap = (16, 16, 24, 28, 8)
    chart_x, chart_right = (left + label_width, width - right)
    cell = max(1, (chart_right - chart_x) / len(dates))
    positions = {day: chart_x + index * cell for index, day in enumerate(dates)}
    rows = [('state', None, 26)] if state_by else []
    rows += [('panel', panel, 30) for panel in panels]
    rows += [('gate', None, 30)] if events else []
    plot_height = sum((row[2] for row in rows)) + gap * (len(rows) - 1)
    height = top + plot_height + bottom
    parts = []
    for day, band in clean_bands:
        if day not in positions:
            continue
        color = _semantic_color(band.get('color')) or _colors(band.get('tone') or 'accent')[0]
        title = _get(band, 'label', 'title') or 'Event'
        details = _details(band.get('details'))
        content = tag('title', esc(f'{day} · {title}' + (f' · {details}' if details else '')))
        content += empty_tag('rect', x=positions[day], y=top - 4, width=cell, height=plot_height + 8, fill=color, fill_opacity=0.12)
        parts.append(tag('g', content, class_='rc-event-band', data_date=day))
    state_map = opts.get('state_map') or data.get('state_map') or {}
    state_colors = {}
    row_y = top
    for kind, payload, row_height in rows:
        bar_height = row_height - 4
        if kind == 'state':
            parts.append(svg_text(left, row_y + 17, opts.get('state_label') or 'State', fill='var(--ink-2)', size=11))
            index = 0
            while index < len(dates):
                day = dates[index]
                if day not in state_by:
                    parts.append(tag('g', tag('title', esc(f'{day} · Missing')), class_='rc-state-missing', data_date=day))
                    index += 1
                    continue
                state, row = state_by[day]
                end = index
                while end + 1 < len(dates) and dates[end + 1] in state_by and (state_by[dates[end + 1]][0] == state):
                    end += 1
                spec = state_map.get(str(state), {}) if isinstance(state_map, Mapping) else {}
                spec = spec if isinstance(spec, Mapping) else {'label': spec}
                if state not in state_colors:
                    tone = _get(row, 'tone', 'status') or _get(spec, 'tone', 'status')
                    state_colors[state] = _semantic_color(_get(row, 'color') or _get(spec, 'color')) or (_colors(tone)[0] if tone else palette_color(len(state_colors)))
                label = _get(spec, 'label', 'text') or state
                x, run_width = (positions[day], (end - index + 1) * cell)
                detail = ' · '.join((_details(row[key]) for key in ('phase', 'groups') if _present(row.get(key))))
                title = f'{day} – {dates[end]} · {label}' + (f' · {detail}' if detail else '')
                parts.append(tag('rect', tag('title', esc(title)), x=x + 0.5, y=row_y, width=max(1, run_width - 1), height=row_height, rx=3, fill=state_colors[state], fill_opacity=0.85, class_='rc-state-band', data_start=day, data_end=dates[end], data_state=str(state)))
                if run_width >= max(20, len(str(label)) * 7):
                    parts.append(svg_text(x + run_width / 2, row_y + 17, label, anchor='middle', fill='var(--surface)', size=10, class_='rc-state-label'))
                index = end + 1
        elif kind == 'panel':
            maximum, threshold = (payload['max'], payload['threshold'])
            parts.append(svg_text(left, row_y + 18, payload['label'], fill='var(--ink-2)', size=11))
            if threshold is not None and 0 <= threshold <= maximum:
                threshold_y = row_y + bar_height - threshold / maximum * bar_height
                parts.append(empty_tag('line', x1=chart_x, x2=chart_right, y1=threshold_y, y2=threshold_y, stroke='var(--ink-3)', stroke_dasharray='3 3', class_='rc-numeric-threshold', data_key=payload['key'], data_threshold=_time_label(threshold)))
            for day, value in ((day, payload['values'][day]) for day in dates if day in payload['values']):
                scaled = min(maximum, max(0, value))
                bar_h = max(1, scaled / maximum * bar_height)
                title = f"{day} · {payload['label']} · {_time_label(value)}/{_time_label(maximum)}"
                parts.append(tag('rect', tag('title', esc(title)), x=positions[day] + 2, y=row_y + bar_height - bar_h, width=max(1, cell - 4), height=f'{bar_h:.2f}', rx=1.5, fill=payload['color'], fill_opacity=0.9 if threshold is not None and value >= threshold else 0.45, class_='rc-numeric-bar', data_date=day, data_key=payload['key'], data_value=_time_label(value)))
        else:
            parts.append(svg_text(left, row_y + 18, opts.get('binary_label') or 'Gate', fill='var(--ink-2)', size=11))
            for day, event in ((day, events[day]) for day in dates if day in events):
                gate, bar_h = (event['gate'], row_height - 4 if event['gate'] else 6)
                details = _details(event['details'])
                title = str(event['label'] or 'Gate') + f" · {str(gate).lower()}" + (f' · {details}' if details else '')
                content = tag('title', esc(f'{day} · {title}'))
                content += empty_tag('rect', x=positions[day] + 2, y=row_y + bar_height - bar_h, width=max(1, cell - 4), height=f'{bar_h:.2f}', rx=1.5, fill='var(--violet)', fill_opacity=0.9 if gate else 0.28, class_='rc-gate-bar')
                parts.append(tag('g', content, class_='rc-binary-event' + (' is-gate' if gate else ' is-non-gate'), data_date=day, data_gate=str(gate).lower()))
        row_y += row_height + gap
    step = max(1, (len(dates) + 7) // 8)
    for index, day in enumerate(dates):
        if index % step == 0 or index == len(dates) - 1: parts.append(svg_text(positions[day] + cell / 2, height - 7, day[5:] if len(day) == 10 else day, anchor='middle', fill='var(--ink-3)', size=9, class_='rc-axis-date', data_date=day))
    title = opts.get('title') or 'State timeline'
    svg = tag('svg', tag('title', esc(title)) + ''.join(parts), viewBox=f'0 0 {width} {height}', width='100%', height=height, role='img', aria_label=str(title), class_='rc-state-timeline', xmlns='http://www.w3.org/2000/svg')
    caption = tag('div', esc(data['data_through']), class_='rc-state-timeline-caption') if data.get('data_through') else ''
    return tag('div', caption + svg, class_='rc-state-timeline-wrap')
def _interval_state_timeline(component: dict, data: Any) -> str:
    opts = options_of(component)
    lane_key = field_name(component, 'lane', 'lane')
    label_key = field_name(component, 'label', 'state')
    start_key, end_key = (field_name(component, 'start', 'start'), field_name(component, 'end', 'end'))
    status_key = field_name(component, 'status', 'status')
    records = _timeline_records(data, lane_key, field_name(component, 'steps', 'states'))
    segments = []
    for row in records:
        start_raw = _get(row, start_key, 'start', 'from', 'begin')
        end_raw = _get(row, end_key, 'end', 'to', 'stop')
        start = _time_number(start_raw)
        end = _time_number(end_raw) if _present(end_raw) else None
        status = _get(row, status_key, 'status', 'tone')
        label = _get(row, label_key, 'state', 'label', 'name', 'title') or status
        if start is None or not _present(label) or (_present(end_raw) and end is None):
            continue
        left, right = (start, start) if end is None else (min(start, end), max(start, end))
        lane = _get(row, lane_key, 'lane', 'group', 'category') or 'Timeline'
        segments.append({'lane': str(lane), 'label': label, 'status': status, 'start_raw': start_raw, 'end_raw': end_raw, 'start': start, 'left': left, 'right': right, 'point': end is None})
    segments = _limited(segments, opts.get('max_items'))
    if not segments:
        return empty_state()
    domain_min = _time_number(opts.get('min', opts.get('start')))
    domain_max = _time_number(opts.get('max', opts.get('end')))
    lo = domain_min if domain_min is not None else min((item['left'] for item in segments))
    hi = domain_max if domain_max is not None else max((item['right'] for item in segments))
    if lo > hi: lo, hi = (hi, lo)
    if lo == hi: hi = lo + max(abs(lo) * 1e-06, 1.0)
    min_raw = opts.get('min', opts.get('start'))
    max_raw = opts.get('max', opts.get('end'))
    if min_raw is None:
        min_raw = min(segments, key=lambda item: item['left'])['start_raw']
    last = max(segments, key=lambda item: item['right'])
    if max_raw is None:
        max_raw = last['end_raw'] if last['end_raw'] is not None else last['start_raw']
    width = _integer(opts.get('width'), 720, 240, 2000)
    row_height = _integer(opts.get('row_height'), 48, 28, 120)
    label_width = _integer(opts.get('label_width'), 132, 0, 300)
    bar_height = min(row_height - 12, _integer(opts.get('bar_height'), 24, 8, 60))
    show_axis = opts.get('show_axis', True)
    top, bottom, left, right = (24 if show_axis else 10, 10, 16, 16)
    chart_x = left + label_width
    chart_width = max(1, width - chart_x - right)
    lanes = list(dict.fromkeys((item['lane'] for item in segments)))
    height = top + len(lanes) * row_height + bottom
    parts = []
    if show_axis:
        parts.append(svg_text(chart_x, 13, _time_label(min_raw), fill='var(--ink-3)'))
        parts.append(svg_text(chart_x + chart_width, 13, _time_label(max_raw), anchor='end', fill='var(--ink-3)'))
    for lane_index, lane in enumerate(lanes):
        center_y = top + lane_index * row_height + row_height / 2
        if label_width: parts.append(svg_text(left, center_y + 4, lane, fill='var(--ink-2)', size=12))
        parts.append(empty_tag('line', x1=chart_x, x2=chart_x + chart_width, y1=center_y, y2=center_y, stroke='var(--line-2)'))
        for item in (entry for entry in segments if entry['lane'] == lane):
            color, soft = _colors(item['status'] or item['label'])
            x1 = scale((lo, hi), (chart_x, chart_x + chart_width), item['left'])
            x2 = scale((lo, hi), (chart_x, chart_x + chart_width), item['right'])
            x1 = max(chart_x, min(chart_x + chart_width, x1))
            x2 = max(chart_x, min(chart_x + chart_width, x2))
            title = f"{item['lane']} · {item['label']} · {_time_label(item['start_raw'])}"
            if item['end_raw'] is not None: title += f" – {_time_label(item['end_raw'])}"
            content = tag('title', esc(title))
            if item['point']:
                content += empty_tag('circle', cx=x1, cy=center_y, r=6, fill=color)
                if opts.get('show_labels', True):
                    content += svg_text(x1 + 10, center_y + 4, item['label'], fill=color)
            else:
                y = center_y - bar_height / 2
                content += empty_tag('rect', x=x1, y=y, width=max(2, x2 - x1), height=bar_height, rx=4, fill=soft, stroke=color)
                if opts.get('show_labels', True):
                    content += svg_text(x1 + 6, center_y + 4, item['label'], fill=color)
            parts.append(tag('g', content, class_='rc-state-segment'))
    title = opts.get('title') or 'State timeline'
    svg = tag('svg', tag('title', esc(title)) + ''.join(parts), viewBox=f'0 0 {width} {height}', width='100%', height=height, role='img', aria_label=str(title), class_='rc-state-timeline', xmlns='http://www.w3.org/2000/svg')
    return tag('div', svg, class_='rc-state-timeline-wrap')
def _state_timeline(component: dict, data: Any) -> str:
    if isinstance(data, Mapping):
        records = _timeline_records(data, field_name(component, 'lane', 'lane'), field_name(component, 'steps', 'states'))
        start_key = field_name(component, 'start', 'start')
        if not any((_present(_get(row, start_key, 'start', 'from', 'begin')) for row in records)):
            return _daily_state_timeline(component, data)
    return _interval_state_timeline(component, data)
_RENDERERS = {'state_ribbon': _state_ribbon, 'state_matrix': _state_matrix, 'event_timeline': _event_timeline, 'event_calendar': _event_calendar, 'lifecycle_swimlane': _lifecycle_swimlane, 'state_timeline': _state_timeline}
def render(component: dict, data: Any) -> str:
    """Render one normalized state dataset as escaped static HTML and/or SVG."""
    if not isinstance(component, Mapping):
        raise TypeError('component must be a mapping')
    kind = component.get('type')
    if not isinstance(kind, str) or kind not in _RENDERERS:
        raise ValueError(f'unsupported state component type: {kind!r}')
    return _RENDERERS[kind](component, data)
EXAMPLES: dict[str, dict] = {'state_ribbon': {'rows': [{'state': 'ready'}], 'state_map': {'ready': {'label': 'Ready', 'tone': 'success'}}}, 'state_matrix': {'entities': [{'id': 'item', 'label': 'Item'}], 'dates': ['2026-01-01'], 'cells': [{'entity_id': 'item', 'date': '2026-01-01', 'state': 'ready'}], 'state_map': {'ready': {'label': 'Ready', 'tone': 'success'}}}, 'event_timeline': {'events': [{'date': '2026-01-01', 'title': 'Started', 'status': 'active'}]}, 'event_calendar': {'year': 2026, 'month': 1, 'events': [{'date': '2026-01-05', 'title': 'Review'}]}, 'lifecycle_swimlane': {'entities': [{'id': 'service', 'label': 'Service'}], 'dates': ['2026-01-01'], 'states': [{'entity_id': 'service', 'date': '2026-01-01', 'state': 'active', 'label': 'Run'}]}, 'state_timeline': {'states': [{'lane': 'Worker', 'state': 'Active', 'start': 0, 'end': 5, 'status': 'active'}]}}
__all__ = ['render', 'EXAMPLES']

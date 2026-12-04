"""Build-time figures: pre-rendered HTML (typically inline SVG) spliced into the
report body before the page is written.

``ChartHook`` covers the other half of the chart story — charts that *draw
themselves at view time* via JS. That is the right tool when a chart needs the
DOM (tooltips, filtering, reading the rendered text). It is the wrong tool when
the chart must simply be visible: readers that block inline scripts (some
in-app viewers, WeChat/pushplus relays, print-to-PDF pipelines, plain email)
render the page with every hook silently skipped, leaving empty containers.

A ``StaticFigure`` has no such dependency: the markup is already in the file.
Use it for charts that carry the report's argument, and layer a ChartHook on
top only for optional interactivity.

Anchoring is by heading text, since that is the one stable landmark a Markdown
report offers:

- ``placement="before"``      insert immediately before the matched heading
- ``placement="after"``       insert immediately after the matched heading
- ``placement="section_end"`` insert at the end of the matched heading's
  section (just before the next heading of the same or higher level)

``match="last"`` picks the last heading matching an anchor instead of the
first. Anchor text is matched as a substring, so a section heading often
contains its own subsection's name ("待跟踪 & 本期变更" contains "本期变更");
``last`` is how a figure targets the inner one.

Figures are wrapped in ``<section class="report-figure">``. The tag matters:
``HeroDecoration`` walks forward from its summary heading and *removes* nodes
it does not collect, but stops at SECTION/ASIDE/BLOCKQUOTE — so a figure placed
inside a hero-managed section survives as a ``<section>`` and would be deleted
as a ``<div>``.
"""

from __future__ import annotations

import html
import re
from dataclasses import dataclass, field
from typing import List, Sequence, Tuple

_HEADING_RE = re.compile(r"<h([1-6])\b([^>]*)>(.*?)</h\1>", re.DOTALL | re.IGNORECASE)
_TAG_RE = re.compile(r"<[^>]+>")

PLACEMENTS = ("before", "after", "section_end")

FIGURE_CSS = """
.report-figure { margin: 26px 0; }
.report-figure .rf-card {
  background: var(--card);
  border: 1px solid var(--line-1);
  border-radius: 14px;
  padding: 16px 18px 12px;
}
.report-figure .rf-title { font-size: 15px; font-weight: 650; color: var(--ink-1); }
.report-figure .rf-sub { font-size: 12px; color: var(--ink-4); margin-top: 2px; }
.report-figure svg { display: block; width: 100%; height: auto; margin-top: 10px; }
.report-figure .rf-cap { font-size: 12px; color: var(--ink-3); margin-top: 8px; line-height: 1.7; }
.report-figure .rf-cap b { color: var(--neg); }
.report-figure .rf-legend {
  display: flex; flex-wrap: wrap; gap: 6px 16px;
  font-size: 11.5px; color: var(--ink-3);
  margin-top: 10px; padding-top: 9px; border-top: 1px solid var(--line-2);
}
.report-figure .rf-legend span { display: inline-flex; align-items: center; gap: 6px; }
.report-figure .rf-dot { width: 10px; height: 10px; border-radius: 50%; display: inline-block; }
.report-figure .rf-keys {
  display: grid; grid-template-columns: 1fr 1fr; gap: 0 22px;
  margin-top: 10px; padding-top: 9px; border-top: 1px solid var(--line-2); font-size: 12.5px;
}
.report-figure .rf-keys > div {
  display: flex; gap: 8px; align-items: baseline;
  padding: 3px 0; border-bottom: 1px dotted var(--line-2);
}
.report-figure .rf-no {
  flex: 0 0 19px; height: 19px; border-radius: 50%; color: #fff;
  font-size: 10.5px; font-weight: 650;
  display: inline-flex; align-items: center; justify-content: center;
}
.report-figure .rf-nm { flex: 1; color: var(--ink-1); }
.report-figure .rf-mt { color: var(--ink-4); font-size: 11px; white-space: nowrap; }
@media (max-width: 720px) { .report-figure .rf-keys { grid-template-columns: 1fr; } }
"""


@dataclass
class StaticFigure:
    """One block of pre-rendered HTML and where it belongs in the report."""

    html: str
    anchor: Sequence[str] = field(default_factory=tuple)
    placement: str = "section_end"
    match: str = "first"
    title: str = ""
    subtitle: str = ""
    caption: str = ""
    css: str = ""
    section_key: str = ""
    component_id: str = ""
    component_type: str = ""
    on_missing_anchor: str = "append"
    caption_is_html: bool = True

    def __post_init__(self) -> None:
        if self.placement not in PLACEMENTS:
            raise ValueError(f"unknown placement {self.placement!r}; use one of {PLACEMENTS}")
        if self.match not in ("first", "last"):
            raise ValueError(f"unknown match {self.match!r}; use 'first' or 'last'")
        if self.on_missing_anchor not in ("append", "omit", "error"):
            raise ValueError("on_missing_anchor must be append, omit or error")

    def block_html(self) -> str:
        head = ""
        if self.title:
            head += f'<div class="rf-title">{html.escape(self.title)}</div>'
        if self.subtitle:
            head += f'<div class="rf-sub">{html.escape(self.subtitle)}</div>'
        caption = self.caption if self.caption_is_html else html.escape(self.caption)
        cap = f'<div class="rf-cap">{caption}</div>' if caption else ""
        component_attrs = ""
        if self.component_id:
            component_attrs = (
                f' data-component-id="{html.escape(self.component_id, quote=True)}"'
                f' data-component-type="{html.escape(self.component_type, quote=True)}"'
                f' data-component-section="{html.escape(self.section_key, quote=True)}"'
            )
        return (
            f'<section class="report-figure"{component_attrs}>'
            f'<div class="rf-card">{head}{self.html}{cap}</div>'
            "</section>"
        )


def _heading_text(inner: str) -> str:
    return html.unescape(_TAG_RE.sub("", inner)).strip()


def _insert_at(body: str, index: int, markup: str) -> str:
    return body[:index] + markup + body[index:]


def _section_of(attributes: str) -> str:
    match = re.search(r"\bdata-sec\s*=\s*(['\"])(.*?)\1", attributes, re.IGNORECASE)
    return html.unescape(match.group(2)) if match else ""


_SECTION_TAG_RE = re.compile(r"</?section\b[^>]*>", re.IGNORECASE)


def _figure_ranges(body_html: str) -> List[Tuple[int, int]]:
    """Return outer figure spans so their internal headings are not report anchors."""
    ranges: List[Tuple[int, int]] = []
    start = None
    depth = 0
    for match in _SECTION_TAG_RE.finditer(body_html):
        token = match.group(0)
        closing = token.startswith("</")
        if start is None:
            if not closing and re.search(r"\bclass\s*=\s*(['\"])[^'\"]*\breport-figure\b", token):
                start = match.start()
                depth = 1
            continue
        if closing:
            depth -= 1
            if depth == 0:
                ranges.append((start, match.end()))
                start = None
        else:
            depth += 1
    return ranges


def insert_figures(body_html: str, figures: Sequence[StaticFigure]) -> str:
    """Splice figures into the body, preserving legacy and stable-key anchors.

    Legacy figures keep their append-on-miss behaviour.  Declarative components
    default to an explicit error so a chart can never silently move to the end.
    """
    out = body_html
    for fig in figures:
        markup = fig.block_html()
        figure_ranges = _figure_ranges(out)
        headings = [
            (m.start(), m.end(), int(m.group(1)), _heading_text(m.group(3)), m.group(2))
            for m in _HEADING_RE.finditer(out)
            if not any(start <= m.start() < end for start, end in figure_ranges)
        ]
        target = None
        if fig.section_key:
            hits = [i for i, heading in enumerate(headings) if _section_of(heading[4]) == fig.section_key]
            if len(hits) > 1:
                from .render_plan import RenderPlanError
                raise RenderPlanError(
                    f"{fig.component_id or 'figure'}.anchor: section {fig.section_key!r} is ambiguous"
                )
            if hits:
                target = hits[-1] if fig.match == "last" else hits[0]
            elif fig.anchor:
                for wanted in fig.anchor:
                    fallback_hits = [i for i, heading in enumerate(headings) if wanted in heading[3]]
                    if fallback_hits:
                        target = fallback_hits[-1] if fig.match == "last" else fallback_hits[0]
                        break
        else:
            for wanted in fig.anchor:
                hits = [i for i, heading in enumerate(headings) if wanted in heading[3]]
                if hits:
                    target = hits[-1] if fig.match == "last" else hits[0]
                    break
        if target is None:
            if fig.on_missing_anchor == "omit":
                continue
            if fig.on_missing_anchor == "error":
                from .render_plan import RenderPlanError
                raise RenderPlanError(
                    f"{fig.component_id or 'figure'}.anchor: section "
                    f"{fig.section_key or fig.anchor!r} was not found; refusing to append implicitly"
                )
            out += markup
            continue
        start, end, level, _txt, _attributes = headings[target]
        if fig.placement == "before":
            out = _insert_at(out, start, markup)
        elif fig.placement == "after":
            out = _insert_at(out, end, markup)
        else:  # section_end
            nxt = next(
                (s for s, _e, lvl, _t, _a in headings[target + 1:] if lvl <= level),
                None,
            )
            out = _insert_at(out, nxt, markup) if nxt is not None else out + markup
    return out


def collect_css(figures: Sequence[StaticFigure]) -> List[str]:
    """Base figure CSS plus any per-figure additions, de-duplicated in order."""
    if not figures:
        return []
    blocks = [FIGURE_CSS]
    for fig in figures:
        if fig.css.strip() and fig.css not in blocks:
            blocks.append(fig.css)
    return blocks

"""Project-wide HTML report renderer.

Skills produce a Markdown research note and an optional JSON evidence pack,
then call ``HtmlReportBuilder`` to wrap them in a self-contained HTML page
with a chosen style theme. Domain charts (valuation bands, K-lines, …) are
contributed by each skill as ``ChartHook`` payloads + JS bodies that draw
themselves using the shared chart kit (``window.CK``).

The thin per-skill entrypoint is built from three reusable pieces:
- ``render_report`` / ``RenderJob`` — the shared CLI orchestration.
- ``PillDecoration`` / ``HeroDecoration`` — data-driven UI decorations.
- ``ChartHook`` + ``window.CK`` (chart kit) — chart contributions.
"""

from .attestation import DEFAULT_UNMATCHED_REASONS, HookExpectation, RenderManifest
from .assets import verify_json_asset_bundle, write_json_asset_bundle
from .builder import HtmlReportBuilder, list_themes
from .chart_hook import ChartHook
from .chartkit import chartkit_js
from .cli import RenderJob, render_report
from .contract import ContractError, SectionContract, SectionSpec
from .decorations import (
    CollapsibleUpdatesDecoration,
    HeroDecoration,
    PillDecoration,
    TimelineDecoration,
)
from .figures import StaticFigure, insert_figures
from .markdown_engine import render_markdown
from .render_plan import RenderPlan, RenderPlanError
from .component_registry import component_catalog, get_component_spec
from .static_decorations import colorize_cell, decorate_static
from .text_validator import validate_text_preserved

__all__ = [
    "HtmlReportBuilder",
    "ChartHook",
    "SectionContract",
    "SectionSpec",
    "ContractError",
    "HookExpectation",
    "RenderManifest",
    "DEFAULT_UNMATCHED_REASONS",
    "write_json_asset_bundle",
    "verify_json_asset_bundle",
    "StaticFigure",
    "insert_figures",
    "RenderJob",
    "render_report",
    "PillDecoration",
    "HeroDecoration",
    "CollapsibleUpdatesDecoration",
    "TimelineDecoration",
    "chartkit_js",
    "list_themes",
    "render_markdown",
    "RenderPlan",
    "RenderPlanError",
    "component_catalog",
    "get_component_spec",
    "decorate_static",
    "colorize_cell",
    "validate_text_preserved",
]

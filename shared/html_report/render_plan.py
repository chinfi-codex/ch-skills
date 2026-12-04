"""Declarative component plans for HTML reports.

A plan selects and configures registered components; it never contains raw
HTML, JavaScript or a general-purpose expression language.  Domain adapters
own evidence interpretation and emit named, JSON-compatible datasets.
"""

from __future__ import annotations

import copy
import json
import math
import re
from dataclasses import dataclass, field
from typing import Any, Mapping, Sequence

from .component_registry import get_component_spec


class RenderPlanError(ValueError):
    """A plan cannot be rendered without losing or misplacing information."""


_ID = re.compile(r"^[A-Za-z][A-Za-z0-9_-]{0,63}$")
_COMPONENT_KEYS = {
    "id", "type", "purpose", "dataset", "encoding", "options", "anchor",
    "engine", "empty_policy", "on_missing_anchor", "title", "subtitle",
    "caption", "color_semantics",
}
_ANCHOR_KEYS = {"section", "placement", "match", "legacy_titles"}
_ENVELOPE_KEYS = {"plan_version", "components", "datasets", "metadata"}
_PLACEMENTS = {"before", "after", "section_end"}
_OVERLAY_HOSTS = {
    "line_chart", "normalized_line", "xy_line_chart", "log_line_chart",
    "line_area_combo", "sparkline", "range_band", "ohlcv_chart",
}


def _fail(path: str, message: str) -> None:
    raise RenderPlanError(f"{path}: {message}")


def _check_finite(value: Any, path: str) -> None:
    if isinstance(value, float) and not math.isfinite(value):
        _fail(path, "numbers must be finite JSON values")
    if isinstance(value, Mapping):
        for key, item in value.items():
            if not isinstance(key, str):
                _fail(path, "object keys must be strings")
            _check_finite(item, f"{path}.{key}")
    elif isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray)):
        for index, item in enumerate(value):
            _check_finite(item, f"{path}[{index}]")


def _empty(value: Any, component_type: str = "") -> bool:
    if value is None or value == "" or value == [] or value == {}:
        return True
    if not isinstance(value, Mapping):
        return False
    content_keys = (
        "rows", "items", "series", "panels", "events", "cells", "points",
        "records", "objects", "rungs", "issuers", "fields", "sections",
        "times", "dates", "entities", "bands", "segments", "categories",
        "x_stages", "y_stages", "windows", "states",
    )
    present = [key for key in content_keys if key in value]
    if present:
        # Containers such as axes/stage maps are content, not empty wrappers.
        if component_type == "ordinal_position_map" and any(key in value for key in ("items", "forms", "objects")):
            return not any(value.get(key) for key in ("items", "forms", "objects"))
        if any(key in value for key in ("items", "forms", "objects", "events", "cells", "series", "rows")):
            return all(not value.get(key) for key in ("items", "forms", "objects", "events", "cells", "series", "rows"))
        if "records" in value:
            return not value.get("records")
        if "rungs" in value:
            return not value.get("rungs")
        if "issuers" in value:
            return not value.get("issuers")
        if "fields" in value:
            return not value.get("fields")
        if "sections" in value:
            return not value.get("sections")
        if "points" in value:
            return not value.get("points")
        if "states" in value:
            return not value.get("states")
        if "bands" in value or "segments" in value:
            return not (value.get("bands") or value.get("segments"))
        if "times" in value or "dates" in value:
            return not (value.get("times") or value.get("dates"))
        if "categories" in value:
            return not value.get("categories")
        if "entities" in value:
            return not value.get("entities")
        if "panels" in value:
            return not value.get("panels")
    if "references" in value or "event_markers" in value:
        return not (value.get("references") or value.get("event_markers"))
    if "value" in value and len(value) <= 3:
        return value.get("value") is None
    return False


@dataclass
class RenderPlan:
    components: Sequence[Mapping[str, Any]]
    datasets: Mapping[str, Any] = field(default_factory=dict)
    plan_version: str = "html-report/1"
    metadata: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.components = [dict(item) for item in self.components]
        self.datasets = dict(self.datasets)
        self.metadata = dict(self.metadata)
        self.validate()

    @classmethod
    def from_dict(cls, payload: Mapping[str, Any]) -> "RenderPlan":
        if not isinstance(payload, Mapping):
            raise RenderPlanError("plan: expected an object")
        unknown = set(payload) - _ENVELOPE_KEYS
        if unknown:
            raise RenderPlanError(f"plan: unknown fields {sorted(unknown)}")
        version = payload.get("plan_version")
        if version != "html-report/1":
            raise RenderPlanError(f"plan_version: expected 'html-report/1', got {version!r}")
        components = payload.get("components")
        datasets = payload.get("datasets", {})
        if not isinstance(components, Sequence) or isinstance(components, (str, bytes, bytearray)):
            raise RenderPlanError("components: expected an array")
        if not isinstance(datasets, Mapping):
            raise RenderPlanError("datasets: expected an object")
        return cls(
            components=components,
            datasets=datasets,
            plan_version=version,
            metadata=payload.get("metadata") or {},
        )

    def validate(self) -> None:
        if self.plan_version != "html-report/1":
            _fail("plan_version", f"expected 'html-report/1', got {self.plan_version!r}")
        if not isinstance(self.components, list):
            _fail("components", "expected an array")
        _check_finite(self.datasets, "datasets")
        _check_finite(self.metadata, "metadata")
        seen: set[str] = set()
        available: dict[str, str] = {}
        available_anchors: dict[str, Mapping[str, Any]] = {}
        for index, raw in enumerate(self.components):
            path = f"components[{index}]"
            if not isinstance(raw, Mapping):
                _fail(path, "expected an object")
            unknown = set(raw) - _COMPONENT_KEYS
            if unknown:
                _fail(path, f"unknown fields {sorted(unknown)}")
            component_id = raw.get("id")
            component_type = raw.get("type")
            if not isinstance(component_id, str) or not _ID.fullmatch(component_id):
                _fail(f"{path}.id", "expected [A-Za-z][A-Za-z0-9_-]{0,63}")
            path = component_id
            if component_id in seen:
                _fail(f"{path}.id", "duplicate component id")
            seen.add(component_id)
            if not isinstance(component_type, str):
                _fail(f"{path}.type", "expected a registered component type")
            try:
                spec = get_component_spec(component_type)
            except ValueError as exc:
                raise RenderPlanError(f"{path}.type: {exc}") from exc
            purpose = raw.get("purpose")
            if not isinstance(purpose, str) or not purpose.strip():
                _fail(f"{path}.purpose", "state the judgement this component supports")
            dataset_name = raw.get("dataset")
            if not isinstance(dataset_name, str) or not dataset_name:
                _fail(f"{path}.dataset", "expected a named dataset")
            if dataset_name != "markdown" and dataset_name not in self.datasets:
                _fail(f"{path}.dataset", f"dataset {dataset_name!r} is not declared")
            encoding = raw.get("encoding", {})
            if not isinstance(encoding, Mapping) or any(
                not isinstance(key, str) or not isinstance(value, str)
                for key, value in encoding.items()
            ):
                _fail(f"{path}.encoding", "expected a string-to-string field mapping")
            options = raw.get("options", {})
            if not isinstance(options, Mapping):
                _fail(f"{path}.options", "expected an object")
            unknown_options = set(options) - set(spec.params)
            if unknown_options:
                _fail(f"{path}.options", f"unknown option(s) {sorted(unknown_options)} for {component_type}")
            for key in spec.required_params:
                if key not in options:
                    _fail(f"{path}.options.{key}", "required option is missing")
            _check_finite(options, f"{path}.options")
            anchor = raw.get("anchor")
            if not isinstance(anchor, Mapping):
                _fail(f"{path}.anchor", "expected a stable section anchor")
            unknown_anchor = set(anchor) - _ANCHOR_KEYS
            if unknown_anchor:
                _fail(f"{path}.anchor", f"unknown fields {sorted(unknown_anchor)}")
            if not isinstance(anchor.get("section"), str) or not anchor.get("section"):
                _fail(f"{path}.anchor.section", "expected a stable section key")
            placement = anchor.get("placement", "section_end")
            if placement not in _PLACEMENTS:
                _fail(f"{path}.anchor.placement", f"expected one of {sorted(_PLACEMENTS)}")
            if anchor.get("match", "first") not in ("first", "last"):
                _fail(f"{path}.anchor.match", "expected first or last")
            legacy_titles = anchor.get("legacy_titles", [])
            if (not isinstance(legacy_titles, Sequence) or isinstance(legacy_titles, (str, bytes, bytearray))
                    or any(not isinstance(item, str) or not item for item in legacy_titles)):
                _fail(f"{path}.anchor.legacy_titles", "expected an array of non-empty heading text")
            if raw.get("engine", "auto") not in ("auto", "static", "browser"):
                _fail(f"{path}.engine", "expected auto, static or browser")
            if raw.get("empty_policy", "error") not in ("error", "empty", "omit"):
                _fail(f"{path}.empty_policy", "expected error, empty or omit")
            if raw.get("on_missing_anchor", "error") not in ("error", "append", "omit"):
                _fail(f"{path}.on_missing_anchor", "expected error, append or omit")
            if raw.get("color_semantics", "semantic") not in ("cn_market", "us_market", "semantic"):
                _fail(f"{path}.color_semantics", "expected cn_market, us_market or semantic")

            if dataset_name != "markdown":
                data = self.datasets[dataset_name]
                if spec.shape == "mapping" and not isinstance(data, Mapping):
                    _fail(path, f"dataset for {component_type} must be an object")
                if spec.shape == "list" and (not isinstance(data, Sequence) or isinstance(data, (str, bytes, bytearray))):
                    _fail(path, f"dataset for {component_type} must be an array")
                if spec.shape == "mapping_or_rows" and (
                    not isinstance(data, Mapping)
                    and (not isinstance(data, Sequence) or isinstance(data, (str, bytes, bytearray)))
                ):
                    _fail(path, f"dataset for {component_type} must be an object or row array")
                if isinstance(data, Mapping):
                    if component_type == "reference_overlay":
                        if not any(key in data for key in ("references", "event_markers")) and not options.get("event_markers"):
                            _fail(f"{path}.dataset", "reference_overlay requires references or event_markers")
                    for key in spec.data_keys:
                        if key not in data:
                            _fail(f"{path}.{key}", f"required dataset field {key!r} is missing")
            if spec.kind == "overlay":
                host = options.get("host_id")
                if host not in available:
                    _fail(f"{path}.options.host_id", "overlay must reference a previously declared chart")
                elif available[host] not in _OVERLAY_HOSTS:
                    _fail(f"{path}.options.host_id", f"{available[host]} does not support reference overlays")
                elif available_anchors[host] != anchor:
                    _fail(f"{path}.anchor", "overlay and its host must use the same anchor")
            if spec.kind != "overlay":
                available[component_id] = component_type
                available_anchors[component_id] = anchor

    def to_dict(self) -> dict[str, Any]:
        return {
            "plan_version": self.plan_version,
            "metadata": dict(self.metadata),
            "datasets": dict(self.datasets),
            "components": [dict(item) for item in self.components],
        }

    def canonical_json(self) -> str:
        try:
            return json.dumps(self.to_dict(), ensure_ascii=False, sort_keys=True,
                              separators=(",", ":"), allow_nan=False)
        except (TypeError, ValueError) as exc:
            raise RenderPlanError(f"plan: datasets must be JSON compatible: {exc}") from exc

    def apply(self, builder: Any) -> dict[str, Any]:
        """Compile this plan into an :class:`HtmlReportBuilder`."""
        from .component_kit import empty_state
        from .component_renderer import render_component
        from .decorations import (
            CollapsibleUpdatesDecoration,
            HeroDecoration,
            PillDecoration,
            TimelineDecoration,
        )
        from .component_decorations import OrderedListCardsDecoration
        from .figures import StaticFigure

        self.validate()
        known_sections = {spec.key for spec in builder.contract.sections} if builder.contract else set()
        rendered: list[str] = []
        omitted: list[dict[str, str]] = []
        decorations: list[str] = []
        composed: list[dict[str, str]] = []
        overlays: dict[str, list[Mapping[str, Any]]] = {}
        for candidate in self.components:
            if candidate["type"] == "reference_overlay":
                overlays.setdefault(candidate["options"]["host_id"], []).append(candidate)
        for component in self.components:
            component_id = component["id"]
            component_type = component["type"]
            dataset_name = component["dataset"]
            options = component.get("options") or {}
            anchor = component["anchor"]
            section = anchor["section"]
            if known_sections and section not in known_sections:
                _fail(f"{component_id}.anchor.section", f"section {section!r} is not in the report contract")

            if component_type == "reference_overlay":
                if _empty(self.datasets[dataset_name], component_type):
                    policy = component.get("empty_policy", "error")
                    if policy == "error":
                        _fail(f"{component_id}.dataset", "empty overlay dataset is not allowed")
                    omitted.append({"id": component_id, "reason": "empty_overlay" if policy == "empty" else "empty_dataset"})
                    overlays[options["host_id"]] = [
                        item for item in overlays[options["host_id"]] if item["id"] != component_id
                    ]
                continue

            if dataset_name == "markdown":
                decoration = self._markdown_decoration(
                    component, HeroDecoration, PillDecoration, TimelineDecoration,
                    CollapsibleUpdatesDecoration, OrderedListCardsDecoration,
                )
                required_sections = set(builder.contract.required_keys) if builder.contract else set()
                required = section in required_sections and component_type in {"summary_hero", "card_grid"}
                builder.add_component_decoration(
                    decoration,
                    component_id=component_id,
                    component_type=component_type,
                    section=section,
                    required=required,
                    count="one" if component_type != "status_badge" else "any",
                    legacy_titles=anchor.get("legacy_titles") or (),
                )
                decorations.append(component_id)
                continue

            data = self.datasets[dataset_name]
            if _empty(data, component_type):
                policy = component.get("empty_policy", "error")
                if policy == "omit":
                    omitted.append({"id": component_id, "reason": "empty_dataset"})
                    continue
                if policy == "error":
                    _fail(f"{component_id}.dataset", "empty dataset is not allowed")
                markup = empty_state("数据集为空")
            else:
                render_data = data
                render_type = component_type
                attached = overlays.get(component_id, [])
                if attached:
                    render_data, render_type, composed_ids = self._compose_overlays(
                        component, attached, data
                    )
                    composed.extend(composed_ids)
                try:
                    render_input = dict(component)
                    render_input["type"] = render_type
                    # StaticFigure owns the card header and caption; the inner renderer owns only its visual.
                    render_input["title"] = ""
                    render_input["subtitle"] = ""
                    render_input["caption"] = ""
                    markup = render_component(render_input, render_data)
                except RenderPlanError:
                    raise
                except (TypeError, ValueError, KeyError) as exc:
                    raise RenderPlanError(f"{component_id}: cannot render {component_type}: {exc}") from exc
            figure = StaticFigure(
                html=markup,
                anchor=tuple(anchor.get("legacy_titles") or ()),
                section_key=section,
                placement=anchor.get("placement", "section_end"),
                match=anchor.get("match", "first"),
                title=str(component.get("title") or ""),
                subtitle=str(component.get("subtitle") or ""),
                caption=str(component.get("caption") or ""),
                component_id=component_id,
                component_type=component_type,
                on_missing_anchor=component.get("on_missing_anchor", "error"),
                caption_is_html=False,
            )
            builder.add_figure(figure)
            rendered.append(component_id)
        return {
            "rendered": rendered,
            "omitted": omitted,
            "decorations": decorations,
            "composed": composed,
            "plan_version": self.plan_version,
        }

    def _compose_overlays(self, host: Mapping[str, Any], overlays: Sequence[Mapping[str, Any]],
                          data: Any) -> tuple[Any, str, list[dict[str, str]]]:
        merged = copy.deepcopy(data) if isinstance(data, Mapping) else {"rows": copy.deepcopy(data)}
        references = list(merged.get("references") or [])
        events = list(merged.get("events") or [])
        composed = []
        host_type = host["type"]

        def items(value: Any) -> list[Any]:
            if value is None:
                return []
            if isinstance(value, Mapping):
                return [value]
            if not isinstance(value, Sequence) or isinstance(value, (str, bytes, bytearray)):
                raise RenderPlanError(f"{host['id']}: overlay references/events must be arrays")
            return list(value)

        for overlay in overlays:
            overlay_data = self.datasets[overlay["dataset"]]
            options = overlay.get("options") or {}
            refs = items(overlay_data.get("references") if isinstance(overlay_data, Mapping) else overlay_data)
            markers = items(
                overlay_data.get("event_markers") if isinstance(overlay_data, Mapping) else None
            ) + items(options.get("event_markers"))
            if host_type == "ohlcv_chart":
                if refs:
                    raise RenderPlanError(f"{host['id']}: OHLCV overlays accept event_markers, not references")
                for marker in markers:
                    if not isinstance(marker, Mapping):
                        raise RenderPlanError(f"{overlay['id']}: event marker must be an object")
                    event = dict(marker)
                    event["date"] = next((event.get(key) for key in ("date", "value", "event_date") if event.get(key) is not None), None)
                    if event["date"] is None:
                        raise RenderPlanError(f"{overlay['id']}: event marker date is required")
                    event["overlay_id"] = overlay["id"]
                    events.append(event)
            else:
                for ref in refs:
                    if not isinstance(ref, Mapping):
                        raise RenderPlanError(f"{overlay['id']}: reference must be an object")
                    reference = dict(ref)
                    reference["overlay_id"] = overlay["id"]
                    references.append(reference)
                for marker in markers:
                    if not isinstance(marker, Mapping):
                        raise RenderPlanError(f"{overlay['id']}: event marker must be an object")
                    value = next((marker.get(key) for key in ("value", "date", "event_date") if marker.get(key) is not None), None)
                    if value is None:
                        raise RenderPlanError(f"{overlay['id']}: event marker value/date is required")
                    references.append({
                        "axis": marker.get("axis") or "x",
                        "value": value,
                        "label": marker.get("label") or marker.get("date") or value,
                        "color": marker.get("color"),
                        "overlay_id": overlay["id"],
                    })
            if refs or markers:
                composed.append({"overlay": overlay["id"], "host": host["id"]})
        if host_type == "ohlcv_chart":
            merged["events"] = events
            return merged, host_type, composed
        merged["references"] = references
        return merged, host_type, composed

    @staticmethod
    def _markdown_decoration(component: Mapping[str, Any], hero: Any, pills: Any,
                             timeline: Any, updates: Any, cards: Any) -> Any:
        component_type = component["type"]
        options = component.get("options") or {}
        if component_type == "summary_hero":
            return hero(
                heading_prefix=str(options.get("heading_prefix") or options.get("heading") or "一句话结论"),
                collect_tags=tuple(options.get("collect_tags") or ("P", "UL")),
                max_blocks=options.get("max_blocks"),
                stop_mode=str(options.get("stop_mode") or "section"),
                keyword_pattern=options.get("keyword_pattern"),
            )
        if component_type == "status_badge":
            rules = options.get("rules")
            if not isinstance(rules, Sequence) or isinstance(rules, (str, bytes, bytearray)):
                raise RenderPlanError(f"{component['id']}.options.rules: Markdown badges need pattern/class pairs")
            normalized = []
            for rule in rules:
                if not isinstance(rule, Sequence) or isinstance(rule, (str, bytes, bytearray)) or len(rule) != 2:
                    raise RenderPlanError(f"{component['id']}.options.rules: expected [pattern, css_class]")
                normalized.append((str(rule[0]), str(rule[1])))
            return pills(normalized)
        if component_type == "card_grid":
            if options.get("source") != "ordered_list":
                raise RenderPlanError(f"{component['id']}.options.source: Markdown cards require ordered_list")
            return cards(
                component_id=component["id"],
                section=str(options.get("section") or component["anchor"]["section"]),
                heading_prefix=str(options.get("heading_prefix") or ""),
            )
        if component_type == "version_timeline":
            return timeline(changelog_heading=str(options.get("changelog_heading") or "版本变更记录"))
        if component_type == "disclosure":
            return updates(
                heading_pattern=str(options.get("heading_pattern") or r"^更新\s*(\d{4}-\d{2}-\d{2})\s*[：:]?\s*(.*)$"),
                open_latest=int(options.get("open_latest", 1)),
            )
        raise RenderPlanError(f"{component['id']}: {component_type} does not accept the markdown dataset")

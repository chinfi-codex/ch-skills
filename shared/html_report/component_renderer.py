"""Dispatch normalized component data to its static renderer."""

from __future__ import annotations

from importlib import import_module
from typing import Any, Mapping

from .component_registry import get_component_spec


_MODULES = {
    "foundation": "components_content",
    "state": "components_states",
    "composite": "components_composite",
}


def render_component(component: Mapping[str, Any], data: Any) -> str:
    """Render one component without JavaScript.

    Domain adapters have already chosen the component and normalized its data.
    Errors are fatal to the current build; they are never replaced by an empty
    chart that looks like a successful render.
    """
    component_type = str(component.get("type") or "")
    spec = get_component_spec(component_type)
    module = import_module(f"html_report.{_MODULES.get(spec.family, 'components_charts')}")
    markup = module.render(dict(component), data)
    if not isinstance(markup, str) or not markup.strip():
        raise ValueError(f"component {component.get('id')!r} ({component_type}) returned no markup")
    if "<script" in markup.lower():
        raise ValueError(f"component {component.get('id')!r} emitted a script; use the shared runtime instead")
    return markup

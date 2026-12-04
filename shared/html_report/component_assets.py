"""Load the shared component stylesheet and non-destructive browser runtime."""

from __future__ import annotations

from functools import lru_cache
from importlib import resources


@lru_cache(maxsize=1)
def component_css() -> str:
    return (resources.files(__package__) / "themes" / "_components.css").read_text(encoding="utf-8")


@lru_cache(maxsize=1)
def component_runtime_js() -> str:
    return (resources.files(__package__) / "components.js").read_text(encoding="utf-8")

"""Encode a Python object as JSON safe to embed inside a ``<script>`` tag.

Escapes characters HTML5 disallows inside script content (``<``, ``&``, ``>``)
plus the line/paragraph separators that break JavaScript string parsing.
"""

from __future__ import annotations

import json
import math
from typing import Any


def _finite_values(value: Any) -> Any:
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, dict):
        return {key: _finite_values(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_finite_values(item) for item in value]
    return value


def safe_json_for_script(payload: Any) -> str:
    return (
        json.dumps(_finite_values(payload), ensure_ascii=False, allow_nan=False)
        .replace("&", "\\u0026")
        .replace("<", "\\u003c")
        .replace(">", "\\u003e")
        .replace(" ", "\\u2028")
        .replace(" ", "\\u2029")
    )

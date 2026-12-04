"""Shared stdlib helpers for the standalone US inflation/Fed skill."""

from __future__ import annotations

import json
import os
import re
import subprocess
import tempfile
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def parse_month(value: str) -> tuple[int, int]:
    match = re.fullmatch(r"(\d{4})-(\d{2})", value)
    if not match:
        raise ValueError(f"invalid YYYY-MM month: {value!r}")
    year, month = int(match.group(1)), int(match.group(2))
    if not 1 <= month <= 12:
        raise ValueError(f"invalid month: {value!r}")
    return year, month


def shift_month(value: str, offset: int) -> str:
    year, month = parse_month(value)
    total = year * 12 + month - 1 + offset
    return f"{total // 12}-{total % 12 + 1:02d}"


def month_range(start: str, end: str) -> list[str]:
    parse_month(start)
    parse_month(end)
    if start > end:
        return []
    result = []
    current = start
    while current <= end:
        result.append(current)
        current = shift_month(current, 1)
    return result


def latest_month(values: dict[str, Any]) -> str | None:
    months = [key for key in values if re.fullmatch(r"\d{4}-\d{2}", key) and values[key] is not None]
    return max(months) if months else None


def safe_float(value: Any) -> float | None:
    if value in (None, "", "."):
        return None
    try:
        return float(str(value).replace("%", "").strip())
    except (TypeError, ValueError):
        return None


def fetch_bytes(url: str, *, data: bytes | None = None, headers: dict[str, str] | None = None,
                timeout: int = 40, attempts: int = 2) -> bytes:
    """GET/POST bytes with a curl fallback for hosts with fragile TLS/CDN behaviour."""
    request_headers = {"User-Agent": "us-inflation-fed/1.0 (public macro research)"}
    request_headers.update(headers or {})
    errors = []
    for _ in range(max(1, attempts)):
        try:
            request = urllib.request.Request(url, data=data, headers=request_headers)
            with urllib.request.urlopen(request, timeout=timeout) as response:
                return response.read()
        except Exception as exc:  # noqa: BLE001 - transport fallback boundary
            errors.append(f"urllib: {exc}")
        command = ["curl", "-sS", "--fail", "--max-time", str(timeout), "-A", request_headers["User-Agent"]]
        for key, value in request_headers.items():
            if key.lower() != "user-agent":
                command.extend(["-H", f"{key}: {value}"])
        if data is not None:
            command.extend(["-X", "POST", "--data-binary", "@-"])
        command.append(url)
        try:
            return subprocess.run(command, input=data, capture_output=True, check=True).stdout
        except (OSError, subprocess.CalledProcessError) as exc:  # noqa: BLE001
            errors.append(f"curl: {exc}")
    raise RuntimeError(f"request failed for {url}: {'; '.join(errors)}")


def fetch_text(url: str, **kwargs: Any) -> str:
    return fetch_bytes(url, **kwargs).decode("utf-8-sig", errors="replace")


def read_json(path: str | Path) -> Any:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def write_json(path: str | Path, payload: Any) -> None:
    """Atomically write JSON so a failed collection never looks like a complete update."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(prefix=target.name + ".", dir=str(target.parent))
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=2, allow_nan=False)
            handle.write("\n")
        os.replace(temporary, target)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)

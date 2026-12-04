#!/usr/bin/env python3
"""Collect Cleveland Fed CPI/PCE nowcasts as estimates, never as official releases."""

from __future__ import annotations

import argparse
import json
from datetime import datetime
from html.parser import HTMLParser
from pathlib import Path
from typing import Any

from common import fetch_text, read_json, safe_float, utc_now_iso, write_json

SKILL_ROOT = Path(__file__).resolve().parents[1]


class TableParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.tables: list[dict[str, Any]] = []
        self._table: dict[str, Any] | None = None
        self._row: list[str] | None = None
        self._cell: list[str] | None = None
        self._caption: list[str] | None = None

    def handle_starttag(self, tag: str, attrs) -> None:  # noqa: ANN001
        if tag == "table":
            self._table = {"caption": "", "rows": []}
        elif tag == "caption" and self._table is not None:
            self._caption = []
        elif tag == "tr" and self._table is not None:
            self._row = []
        elif tag in {"td", "th"} and self._row is not None:
            self._cell = []

    def handle_data(self, data: str) -> None:
        for target in (self._cell, self._caption):
            if target is not None:
                target.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag in {"td", "th"} and self._cell is not None and self._row is not None:
            self._row.append(" ".join("".join(self._cell).split()))
            self._cell = None
        elif tag == "tr" and self._row is not None and self._table is not None:
            self._table["rows"].append(self._row)
            self._row = None
        elif tag == "caption" and self._caption is not None and self._table is not None:
            self._table["caption"] = " ".join("".join(self._caption).split())
            self._caption = None
        elif tag == "table" and self._table is not None:
            self.tables.append(self._table)
            self._table = None


def parse_nowcast_html(text: str) -> dict[str, Any]:
    parser = TableParser()
    parser.feed(text)
    monthly: dict[str, Any] = {}
    quarterly = []
    metric_names = {"CPI": "cpi", "Core CPI": "core_cpi", "PCE": "pce", "Core PCE": "core_pce"}
    for table in parser.tables:
        caption = table["caption"].lower()
        if not table["rows"]:
            continue
        header = table["rows"][0]
        for row in table["rows"][1:]:
            if not row:
                continue
            padded = row + [""] * max(0, len(header) - len(row))
            values = dict(zip(header, padded))
            period = values.get("Month", "")
            if "quarterly annualized" in caption:
                period = row[0]
                item = {"quarter": period, "updated": values.get("Updated")}
                for label, key in metric_names.items():
                    number = safe_float(values.get(label))
                    if number is not None:
                        item[key] = {"annualized": number}
                if len(item) > 2:
                    quarterly.append(item)
                continue
            try:
                month = datetime.strptime(period, "%B %Y").strftime("%Y-%m")
            except ValueError:
                continue
            item = monthly.setdefault(month, {"month": month, "status": "nowcast", "updated": values.get("Updated")})
            field = "mom" if "month-over-month" in caption else "yoy" if "year-over-year" in caption else None
            if field is None:
                continue
            for label, key in metric_names.items():
                number = safe_float(values.get(label))
                if number is not None:
                    item.setdefault(key, {})[field] = number
    return {"monthly": monthly, "quarterly": quarterly}


def collect_nowcast() -> dict[str, Any]:
    sources = read_json(SKILL_ROOT / "config" / "sources.json")
    url = sources["cleveland_nowcast"]
    try:
        text = fetch_text(url, headers={"User-Agent": "Mozilla/5.0"}, timeout=45)
        parsed = parse_nowcast_html(text)
        status = "OK" if parsed["monthly"] else "EMPTY"
        error = None
    except Exception as exc:  # noqa: BLE001
        parsed, status, error = {"monthly": {}, "quarterly": []}, "ERROR", str(exc)
    return {
        "schema_version": "us-inflation-fed/nowcast/1.0",
        "collected_at": utc_now_iso(), "source": url, "status": status, "error": error,
        **parsed,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True)
    args = parser.parse_args()
    payload = collect_nowcast()
    write_json(args.output, payload)
    print(json.dumps({
        "output": args.output, "status": payload["status"],
        "months": sorted(payload["monthly"]), "quarterly": payload["quarterly"],
    }, ensure_ascii=False, indent=2))
    return 0 if payload["status"] == "OK" else 1


if __name__ == "__main__":
    raise SystemExit(main())

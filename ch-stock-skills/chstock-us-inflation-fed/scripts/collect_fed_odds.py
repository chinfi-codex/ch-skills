#!/usr/bin/env python3
"""Collect Fed meeting probabilities with sibling-market normalization."""

from __future__ import annotations

import argparse
import json
from collections import defaultdict
from pathlib import Path
from typing import Any

from common import fetch_text, read_json, safe_float, utc_now_iso, write_json

SKILL_ROOT = Path(__file__).resolve().parents[1]


def json_field(value: Any) -> Any:
    if isinstance(value, str):
        try:
            return json.loads(value)
        except json.JSONDecodeError:
            return value
    return value


def action_class(question: str) -> str | None:
    lowered = question.lower()
    if "no change" in lowered or "unchanged" in lowered or "maintain" in lowered:
        return "hold"
    if any(word in lowered for word in ("decrease", "cut", "lower")):
        return "cut"
    if any(word in lowered for word in ("increase", "hike", "raise")):
        return "hike"
    return None


def yes_price(market: dict[str, Any]) -> float | None:
    outcomes = json_field(market.get("outcomes")) or []
    prices = json_field(market.get("outcomePrices")) or []
    if not isinstance(outcomes, list) or not isinstance(prices, list):
        return None
    for index, outcome in enumerate(outcomes):
        if str(outcome).lower() == "yes" and index < len(prices):
            return safe_float(prices[index])
    return None


def normalize_polymarket(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    meetings = []
    for event in events:
        title = str(event.get("title") or "")
        if not title.lower().startswith("fed decision in"):
            continue
        buckets = defaultdict(float)
        raw_buckets = defaultdict(float)
        count = 0
        volume = 0.0
        end_date = None
        for market in event.get("markets") or []:
            action = action_class(str(market.get("question") or ""))
            price = yes_price(market)
            if action is None or price is None:
                continue
            raw_buckets[action] += price
            buckets[action] += price
            count += 1
            volume += safe_float(market.get("volume24hr")) or 0.0
            end_date = end_date or market.get("endDate")
        total = sum(buckets.values())
        if not count or total <= 0:
            continue
        meetings.append({
            "label": title, "event_slug": event.get("slug"), "source": "polymarket",
            "hike": round(buckets["hike"] / total * 100, 2),
            "hold": round(buckets["hold"] / total * 100, 2),
            "cut": round(buckets["cut"] / total * 100, 2),
            "raw_probabilities": dict(raw_buckets), "sibling_markets": count,
            "normalization_total": round(total, 6), "volume24hr": round(volume, 2),
            "end_date": end_date,
        })
    return sorted(meetings, key=lambda row: row.get("end_date") or "")


def normalize_kalshi(markets: list[dict[str, Any]]) -> list[dict[str, Any]]:
    grouped: dict[str, dict[str, Any]] = {}
    for market in markets:
        action = action_class(str(market.get("title") or ""))
        if action is None:
            continue
        bid, ask = safe_float(market.get("yes_bid")), safe_float(market.get("yes_ask"))
        last = safe_float(market.get("last_price"))
        price = ((bid + ask) / 2 if bid is not None and ask is not None else last)
        if price is None:
            continue
        ticker = str(market.get("ticker") or "")
        event = str(market.get("event_ticker") or ticker.rsplit("-", 1)[0])
        item = grouped.setdefault(event, {"label": event, "event_slug": event, "source": "kalshi", "buckets": defaultdict(float), "raw": defaultdict(float), "count": 0, "end_date": market.get("close_time")})
        item["buckets"][action] += price / 100
        item["raw"][action] += price / 100
        item["count"] += 1
    result = []
    for item in grouped.values():
        total = sum(item["buckets"].values())
        if not total:
            continue
        result.append({
            "label": item["label"], "event_slug": item["event_slug"], "source": "kalshi",
            **{key: round(item["buckets"][key] / total * 100, 2) for key in ("hike", "hold", "cut")},
            "raw_probabilities": dict(item["raw"]), "sibling_markets": item["count"],
            "normalization_total": round(total, 6), "end_date": item["end_date"],
        })
    return sorted(result, key=lambda row: row.get("end_date") or "")


def collect_odds() -> dict[str, Any]:
    sources = read_json(SKILL_ROOT / "config" / "sources.json")
    errors = []
    meetings = []
    try:
        events = json.loads(fetch_text(sources["polymarket_events"], headers={"User-Agent": "Mozilla/5.0"}, timeout=45))
        meetings = normalize_polymarket(events)
    except Exception as exc:  # noqa: BLE001
        errors.append(f"polymarket: {exc}")
    source = "polymarket" if meetings else None
    if not meetings:
        try:
            url = sources["kalshi_api"] + "/markets?series_ticker=KXFEDDECISION&status=open&limit=200"
            payload = json.loads(fetch_text(url, timeout=40))
            meetings = normalize_kalshi(payload.get("markets") or [])
            source = "kalshi" if meetings else None
            if not meetings:
                errors.append("kalshi: no public non-empty quotes")
        except Exception as exc:  # noqa: BLE001
            errors.append(f"kalshi: {exc}")
    return {
        "schema_version": "us-inflation-fed/fed-odds/1.0",
        "collected_at": utc_now_iso(), "source": source,
        "status": "OK" if meetings else "EMPTY", "errors": errors, "meetings": meetings,
        "method": "all priced sibling outcomes within each meeting event; normalized to 100%",
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True)
    args = parser.parse_args()
    payload = collect_odds()
    write_json(args.output, payload)
    print(json.dumps({
        "output": args.output, "status": payload["status"], "source": payload["source"],
        "meetings": payload["meetings"], "errors": payload["errors"],
    }, ensure_ascii=False, indent=2))
    return 0 if payload["status"] == "OK" else 1


if __name__ == "__main__":
    raise SystemExit(main())

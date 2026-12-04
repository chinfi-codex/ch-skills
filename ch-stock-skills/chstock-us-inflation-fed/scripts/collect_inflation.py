#!/usr/bin/env python3
"""Collect dynamic-window CPI/PCE history without hard-coded end months."""

from __future__ import annotations

import argparse
import csv
import io
import json
from datetime import date
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

from common import fetch_bytes, fetch_text, latest_month, read_json, safe_float, shift_month, utc_now_iso, write_json

SKILL_ROOT = Path(__file__).resolve().parents[1]


def parse_bls_payload(payload: dict[str, Any]) -> tuple[dict[str, dict[str, float]], list[str]]:
    result: dict[str, dict[str, float]] = {}
    messages = list(payload.get("message") or [])
    if payload.get("status") and payload.get("status") != "REQUEST_SUCCEEDED":
        messages.append(str(payload.get("status")))
    for series in (payload.get("Results") or {}).get("series") or []:
        values = {}
        for row in series.get("data") or []:
            period = str(row.get("period") or "")
            if not period.startswith("M") or period == "M13":
                continue
            value = safe_float(row.get("value"))
            if value is not None:
                values[f"{row['year']}-{period[1:]}"] = value
        result[str(series.get("seriesID"))] = values
    return result, messages


def parse_fred_csv(text: str, series_id: str) -> dict[str, float]:
    result = {}
    for row in csv.DictReader(io.StringIO(text)):
        value = safe_float(row.get(series_id))
        if value is not None:
            result[row["observation_date"][:7]] = value
    return result


def merge_preferred(primary: dict[str, float], mirror: dict[str, float]) -> tuple[dict[str, float], str, dict[str, str]]:
    """Use the newer source, fill only explicit mirror observations, never forward-fill."""
    if not primary and not mirror:
        return {}, "missing", {}
    primary_latest = latest_month(primary) or ""
    mirror_latest = latest_month(mirror) or ""
    mirror_first = mirror_latest > primary_latest
    base = dict(primary if mirror_first else mirror)
    overlay = mirror if mirror_first else primary
    base.update(overlay)
    sources = {month: "fred" for month in mirror}
    sources.update({month: "bls" for month in primary})
    if mirror_first:
        sources.update({month: "fred" for month in mirror})
    kinds = set(sources.values())
    source = "mixed" if len(kinds) > 1 else (next(iter(kinds)) if kinds else "missing")
    return dict(sorted(base.items())), source, sources


def critical_latest(series: dict[str, Any]) -> tuple[str | None, str, dict[str, str | None]]:
    required = {
        "headline_sa": latest_month(series["headline"]["sa"]),
        "core_sa": latest_month(series["core"]["sa"]),
        "headline_nsa": latest_month(series["headline"]["nsa"]),
        "core_nsa": latest_month(series["core"]["nsa"]),
    }
    present = {key: value for key, value in required.items() if value}
    if not present:
        return None, "missing", required
    common = None
    sets = []
    for key, seasonal in (("headline", "sa"), ("core", "sa"), ("headline", "nsa"), ("core", "nsa")):
        months = set(series[key][seasonal])
        if months:
            sets.append(months)
    if len(sets) == 4:
        common = max(set.intersection(*sets))
    latest = max(present.values())
    status = "complete" if common == latest and len(set(present.values())) == 1 else "partial"
    return common if status == "complete" else common, status, required


def apply_previous_cache(normalized: dict[str, Any], pce: dict[str, Any], previous: dict[str, Any] | None) -> list[str]:
    """Fill only missing series from a prior run and expose every cache use."""
    used = []
    if not previous:
        return used
    for key, item in normalized.items():
        old = (previous.get("series") or {}).get(key) or {}
        for field in ("sa", "nsa"):
            if not item[field] and old.get(field):
                item[field] = dict(old[field])
                item[f"{field}_source"] = "cache"
                item[f"{field}_provenance"] = {month: "cache" for month in old[field]}
                used.append(f"cpi:{key}:{field}")
    for key, item in pce.items():
        old = (previous.get("pce") or {}).get(key) or {}
        if not item["index"] and old.get("index"):
            item["index"] = dict(old["index"])
            used.append(f"pce:{key}")
    return used


def collect_inflation(months: int = 12, as_of: date | None = None,
                      previous: dict[str, Any] | None = None) -> dict[str, Any]:
    as_of = as_of or date.today()
    if not 3 <= months <= 120:
        raise ValueError("--months must be between 3 and 120")
    series_config = read_json(SKILL_ROOT / "config" / "series.json")
    sources = read_json(SKILL_ROOT / "config" / "sources.json")
    start_year = as_of.year - 3
    bls_values: dict[str, dict[str, float]] = {}
    health: dict[str, Any] = {
        "bls": {"status": "OK", "errors": [], "messages": []},
        "fred": {"status": "OK", "errors": [], "fetched": []},
    }

    ids = [item["bls_sa"] for item in series_config["cpi"]] + [item["bls_nsa"] for item in series_config["cpi"]]
    for index in range(0, len(ids), 25):
        batch = ids[index:index + 25]
        payload = json.dumps({"seriesid": batch, "startyear": str(start_year), "endyear": str(as_of.year)}).encode()
        try:
            raw = fetch_bytes(
                sources["bls_api"], data=payload,
                headers={"Content-Type": "application/json"}, timeout=50,
            )
            parsed, messages = parse_bls_payload(json.loads(raw.decode()))
            bls_values.update(parsed)
            health["bls"]["messages"].extend(messages)
        except Exception as exc:  # noqa: BLE001 - source isolation
            health["bls"]["errors"].append(str(exc))
            health["bls"]["status"] = "ERROR"

    critical_fred = {
        series_config["cpi"][0]["fred_sa"], series_config["cpi"][0]["fred_nsa"],
        series_config["cpi"][1]["fred_sa"], series_config["cpi"][1]["fred_nsa"],
    }
    fred_ids = set(critical_fred)
    if health["bls"]["status"] == "ERROR":
        fred_ids.update(item[key] for item in series_config["cpi"] for key in ("fred_sa", "fred_nsa") if item.get(key))
    else:
        for item in series_config["cpi"]:
            for key in ("bls_sa", "bls_nsa"):
                fred_key = "fred_sa" if key == "bls_sa" else "fred_nsa"
                if not bls_values.get(item[key]) and item.get(fred_key):
                    fred_ids.add(item[fred_key])
    for key, item in series_config["pce"].items():
        fred_ids.add(item["fred"])

    fred_values: dict[str, dict[str, float]] = {}
    source_down = False
    for series_id in sorted(fred_ids):
        if source_down:
            health["fred"]["errors"].append(f"{series_id}: skipped after FRED transport failure")
            continue
        query = urlencode({"id": series_id, "cosd": f"{start_year}-01-01"})
        try:
            text = fetch_text(f"{sources['fred_csv']}?{query}", timeout=45)
            fred_values[series_id] = parse_fred_csv(text, series_id)
            health["fred"]["fetched"].append(series_id)
        except Exception as exc:  # noqa: BLE001
            health["fred"]["errors"].append(f"{series_id}: {exc}")
            if "404" not in str(exc):
                source_down = True
    if health["fred"]["errors"] and not fred_values:
        health["fred"]["status"] = "ERROR"
    elif health["fred"]["errors"]:
        health["fred"]["status"] = "PARTIAL"

    normalized: dict[str, Any] = {}
    for item in series_config["cpi"]:
        sa, sa_source, sa_provenance = merge_preferred(
            bls_values.get(item["bls_sa"], {}), fred_values.get(item["fred_sa"], {}),
        )
        nsa, nsa_source, nsa_provenance = merge_preferred(
            bls_values.get(item["bls_nsa"], {}), fred_values.get(item["fred_nsa"], {}),
        )
        normalized[item["key"]] = {
            "label": item["label"], "group": item["group"],
            "bls_sa": item["bls_sa"], "bls_nsa": item["bls_nsa"],
            "sa": sa, "nsa": nsa, "sa_source": sa_source, "nsa_source": nsa_source,
            "sa_provenance": sa_provenance, "nsa_provenance": nsa_provenance,
        }

    pce = {}
    for key, item in series_config["pce"].items():
        pce[key] = {
            "label": item["label"], "fred": item["fred"],
            "index": fred_values.get(item["fred"], {}),
        }

    cache_used = apply_previous_cache(normalized, pce, previous)

    latest, release_status, required_latest = critical_latest(normalized)
    bls_critical = [
        latest_month(bls_values.get(series_config["cpi"][0][key], {})) for key in ("bls_sa", "bls_nsa")
    ] + [
        latest_month(bls_values.get(series_config["cpi"][1][key], {})) for key in ("bls_sa", "bls_nsa")
    ]
    fred_critical = [latest_month(fred_values.get(key, {})) for key in critical_fred]
    bls_latest = max((value for value in bls_critical if value), default=None)
    fred_latest = max((value for value in fred_critical if value), default=None)
    health["bls"]["latest_critical_month"] = bls_latest
    health["fred"]["latest_critical_month"] = fred_latest
    if bls_latest and fred_latest:
        if fred_latest < bls_latest:
            health["fred"]["status"] = "STALE"
        elif fred_latest > bls_latest:
            health["bls"]["status"] = "STALE"
    if health["bls"]["status"] == "ERROR" and latest:
        health["bls"]["status"] = "DEGRADED"

    health["cache"] = {"used": bool(cache_used), "series": cache_used, "previous_latest_month": previous.get("latest_official_month") if previous else None}

    return {
        "schema_version": "us-inflation-fed/inflation/1.0",
        "collected_at": utc_now_iso(),
        "as_of_date": as_of.isoformat(),
        "requested_months": months,
        "latest_official_month": latest,
        "release_status": release_status,
        "critical_latest_months": required_latest,
        "window_start": shift_month(latest, -(months - 1)) if latest else None,
        "degraded": health["bls"]["status"] in {"ERROR", "DEGRADED", "STALE"} or bool(cache_used),
        "source_health": health,
        "series": normalized,
        "pce": pce,
        "pce_latest_month": latest_month(pce["core"]["index"]),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--months", type=int, default=12)
    parser.add_argument("--as-of", default=None, help="Collection date override for reproducible audits (YYYY-MM-DD).")
    parser.add_argument("--output", required=True)
    parser.add_argument("--previous", default=None, help="Previous inflation JSON for explicit, audited cache fallback.")
    args = parser.parse_args()
    as_of = date.fromisoformat(args.as_of) if args.as_of else None
    previous = read_json(args.previous) if args.previous else None
    payload = collect_inflation(args.months, as_of, previous)
    write_json(args.output, payload)
    print(json.dumps({
        "output": args.output, "latest_official_month": payload["latest_official_month"],
        "pce_latest_month": payload["pce_latest_month"], "release_status": payload["release_status"],
        "degraded": payload["degraded"], "source_health": payload["source_health"],
    }, ensure_ascii=False, indent=2))
    return 0 if payload["latest_official_month"] and payload["pce_latest_month"] else 1


if __name__ == "__main__":
    raise SystemExit(main())

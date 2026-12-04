#!/usr/bin/env python3
"""从 Wayback 回填 DataCrunch instance-types 的稀疏历史快照。

官方 price-history 已返回 410，Wayback 保存的是同一公开接口的历史原始响应。
只导入真实存档，不插值、不前值填充；同日多份取最后一份，已有实时观测不覆盖。

用法：
    python scripts/backfill_datacrunch_archive.py --days 92 --date 2026-10-29
    python scripts/backfill_datacrunch_archive.py --days 92 --dry-run
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

import yaml

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

import db_adapter  # noqa: E402
from collector_base import RAW_ROOT, CollectorError, request_json  # noqa: E402
from collector_datacrunch import SOURCE, normalize_instances  # noqa: E402
from gpu_catalog import load_catalog  # noqa: E402

CDX_URL = "https://web.archive.org/cdx/search/cdx"
ARCHIVE_ROOT = RAW_ROOT / "archive" / SOURCE
PRICE_KEY = ("obs_date", "source", "gpu_model", "price_type", "market_segment", "region")


def _key(row: Dict[str, Any]) -> Tuple[Any, ...]:
    return tuple(str(row.get(k)) if k == "obs_date" else row.get(k) for k in PRICE_KEY)


def _archive_time(timestamp: str) -> datetime:
    return datetime.strptime(timestamp, "%Y%m%d%H%M%S").replace(tzinfo=timezone.utc)


def merge_daily_latest(candidates: Iterable[Dict[str, Any]],
                       existing: Iterable[Dict[str, Any]]) -> Tuple[List[Dict[str, Any]], int]:
    """同日取最后存档；任何非 archived 的既有观测优先，不被回填覆盖。"""
    live_keys = {_key(row) for row in existing
                 if row.get("source") == SOURCE and row.get("quality_flag") != "archived"}
    selected: Dict[Tuple[Any, ...], Dict[str, Any]] = {}
    skipped_live = 0
    for row in sorted(candidates, key=lambda r: str(r.get("observed_at") or "")):
        key = _key(row)
        if key in live_keys:
            skipped_live += 1
            continue
        selected[key] = row
    return list(selected.values()), skipped_live


def run(obs_date: str, days: int, dry_run: bool = False) -> Dict[str, Any]:
    end = date.fromisoformat(obs_date)
    start = end - timedelta(days=days)
    cfg_all = yaml.safe_load((SCRIPT_DIR.parent / "config" / "sources.yaml").read_text(
        encoding="utf-8"))
    cfg = (cfg_all.get("sources") or {})[SOURCE]
    defaults = cfg_all.get("defaults") or {}
    req = dict(timeout=60, retries=3,
               backoff_base=defaults.get("backoff_base_seconds", 2),
               user_agent=defaults.get("user_agent", "ch-gpu-compute-monitor/1.0"))

    ARCHIVE_ROOT.mkdir(parents=True, exist_ok=True)
    cdx_cache = ARCHIVE_ROOT / f"cdx-{start}-{end}.json"
    cdx_from_cache = False
    try:
        cdx = request_json(CDX_URL, params={
            "url": "api.datacrunch.io/v1/instance-types", "output": "json",
            "filter": "statuscode:200",
            "fl": "timestamp,original,statuscode,mimetype,digest",
            "from": start.strftime("%Y%m%d"), "to": end.strftime("%Y%m%d"),
        }, **req)
    except CollectorError:
        if not cdx_cache.exists():
            raise
        cdx = json.loads(cdx_cache.read_text(encoding="utf-8"))
        cdx_from_cache = True
    if not isinstance(cdx, list) or not cdx or cdx[0][:2] != ["timestamp", "original"]:
        raise CollectorError(f"Wayback CDX 返回结构异常: {str(cdx)[:300]}")

    cdx_cache.write_text(
        json.dumps(cdx, ensure_ascii=False, indent=2), encoding="utf-8")
    catalog = load_catalog()
    candidates: List[Dict[str, Any]] = []
    fetched: List[Dict[str, Any]] = []
    failed: List[Dict[str, str]] = []

    for record in cdx[1:]:
        item = dict(zip(cdx[0], record))
        timestamp = str(item["timestamp"])
        archive_url = f"https://web.archive.org/web/{timestamp}id_/{item['original']}"
        try:
            raw_cache = ARCHIVE_ROOT / f"{timestamp}.json"
            from_cache = False
            try:
                payload = request_json(archive_url, **req)
            except CollectorError:
                if not raw_cache.exists():
                    raise
                payload = json.loads(raw_cache.read_text(encoding="utf-8"))
                from_cache = True
            if not isinstance(payload, list):
                raise CollectorError("存档响应不是 instance-types 数组")
            stamp = _archive_time(timestamp)
            result = normalize_instances(
                payload, cfg, catalog, stamp.date().isoformat(),
                observed_at=stamp.isoformat(), raw_ref=archive_url,
                quality_flag="archived")
            candidates.extend(result.prices)
            (ARCHIVE_ROOT / f"{timestamp}.json").write_text(
                json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
            fetched.append({"timestamp": timestamp, "date": stamp.date().isoformat(),
                            "price_rows": len(result.prices), "raw_ref": archive_url,
                            "from_cache": from_cache,
                            "unmapped": sorted(set(result.unmapped))})
        except Exception as exc:
            failed.append({"timestamp": timestamp, "raw_ref": archive_url,
                           "error": f"{type(exc).__name__}: {exc}"[:500]})

    existing = db_adapter.read_prices(start.isoformat(), end.isoformat())
    selected, skipped_live = merge_daily_latest(candidates, existing)
    selected.sort(key=lambda row: (row["obs_date"], row["gpu_model"],
                                   row["price_type"], row["market_segment"]))
    if selected and not dry_run:
        db_adapter.save_prices(selected)

    coverage: Dict[str, Dict[str, Any]] = {}
    for row in selected:
        if row["market_segment"] != "1gpu" or row["price_type"] not in ("on_demand", "spot"):
            continue
        block = coverage.setdefault(row["gpu_model"], {"dates": set(), "price_rows": 0})
        block["dates"].add(row["obs_date"])
        block["price_rows"] += 1
    coverage_out = {model: {"first": min(block["dates"]), "last": max(block["dates"]),
                            "days": len(block["dates"]), "price_rows": block["price_rows"]}
                    for model, block in sorted(coverage.items())}
    return {
        "source": SOURCE, "archive_provider": "wayback", "obs_date": obs_date,
        "range": {"start": start.isoformat(), "end": end.isoformat(), "days": days},
        "snapshots_found": len(cdx) - 1, "snapshots_fetched": len(fetched),
        "snapshot_days": len({item["date"] for item in fetched}),
        "cdx_from_cache": cdx_from_cache,
        "snapshots_from_cache": sum(bool(item["from_cache"]) for item in fetched),
        "candidate_rows": len(candidates), "selected_rows": len(selected),
        "skipped_existing_live_rows": skipped_live,
        "persisted_rows": 0 if dry_run else len(selected),
        "dry_run": dry_run, "coverage": coverage_out,
        "fetched": fetched, "failed": failed,
        "raw_dir": str(ARCHIVE_ROOT),
        "note": "稀疏真实存档；不插值、不前值填充、不覆盖实时观测",
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="回填 DataCrunch/Wayback 稀疏历史报价")
    parser.add_argument("--date", default=date.today().isoformat(), help="回填截止日")
    parser.add_argument("--days", type=int, default=92, help="向前回看天数，默认 92")
    parser.add_argument("--dry-run", action="store_true", help="只取数和审计，不写数据库")
    parser.add_argument("--output", default=None, help="回填摘要 JSON 输出路径")
    args = parser.parse_args()
    if args.days < 1:
        parser.error("--days 必须为正数")
    summary = run(args.date, args.days, dry_run=args.dry_run)
    if args.output:
        path = Path(args.output)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0 if summary["snapshots_fetched"] or not summary["failed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())

#!/usr/bin/env python3
"""按来源补充历史。Ornn 只允许显式指定本地日结存档，绝不联网。

python3 scripts/backfill.py --source silicondata --days 30 --dry-run
python3 scripts/backfill.py --ornn-archive <path> --date 2026-12-16 --days 90 --dry-run
python3 scripts/backfill.py --report-only
"""

from __future__ import annotations

import argparse
import json
import sys
import time
import uuid
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List

import yaml

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

import db_adapter  # noqa: E402
import validate  # noqa: E402
import collector_openrouter as openrouter  # noqa: E402
import collector_ornn as ornn  # noqa: E402
import collector_silicondata  # noqa: E402
from collector_base import CollectorError, utc_now_iso  # noqa: E402
from gpu_catalog import load_catalog  # noqa: E402

CONFIG_DIR = SCRIPT_DIR.parent / "config"


def _d(value: Any) -> str:
    return value.isoformat() if isinstance(value, date) else str(value)


def coverage(start: str, end: str) -> Dict[str, Any]:
    """按来源、型号、价格类型和市场分开报告，避免两路指数互相掩盖缺口。"""
    rows = db_adapter.read_prices(start, end)
    buckets: Dict[tuple, List[str]] = defaultdict(list)
    for row in rows:
        if row.get("price_usd_gpu_hour") is None:
            continue
        buckets[(row["source"], row["gpu_model"], row["price_type"],
                 row["market_segment"], row["region"])].append(_d(row["obs_date"]))

    out = []
    for (source, model, ptype, segment, region), days in sorted(buckets.items()):
        uniq = sorted(set(days))
        first, last = uniq[0], uniq[-1]
        span = (date.fromisoformat(last) - date.fromisoformat(first)).days + 1
        missing = span - len(uniq)
        # 只统计首末点间未覆盖的平日，不假定官方在节假日也发布。
        calendar_gaps = missing
        if source == "silicondata":
            days_present = set(uniq)
            missing = sum(1 for d in (date.fromisoformat(first) + timedelta(days=n)
                                      for n in range(span))
                          if d.weekday() < 5 and d.isoformat() not in days_present)
        out.append({
            "source": source, "gpu_model": model, "price_type": ptype,
            "market_segment": segment, "region": region,
            "first_date": first, "last_date": last,
            "points": len(uniq), "span_days": span,
            "calendar_gap_days": calendar_gaps,
            "gap_basis": "weekdays" if source == "silicondata" else "calendar",
            "gap_days": missing,
            "contiguous": missing == 0,
        })
    return {"window": {"start": start, "end": end}, "series": out}


def token_history_coverage() -> Dict[str, Any]:
    """厂商级周度历史的覆盖情况。单独报，不和日度价格序列混在一张表里。"""
    rows = db_adapter.read_token_history("2000-01-01", date.today().isoformat())
    if not rows:
        return {"weeks": 0, "reason": "库里还没有周度历史（跑一次 backfill 再看）"}
    weeks = sorted({_d(r["week_start"]) for r in rows})
    expected = ((date.fromisoformat(weeks[-1])
                 - date.fromisoformat(weeks[0])).days // 7) + 1
    authors = sorted({r["author"] for r in rows})
    return {
        "first_week": weeks[0], "last_week": weeks[-1],
        "weeks": len(weeks), "expected_weeks": expected,
        "gap_weeks": expected - len(weeks),
        "contiguous": expected == len(weeks),
        "authors": authors,
        "rows": len(rows),
        "unit_basis": sorted({r.get("unit_basis") for r in rows}),
        "note": ("厂商级周度，口径与日度模型级序列不同：只能看份额与增速，"
                 "不能读绝对水平，也不能与日度序列相减"),
    }


def import_prices(result, run, start, end, dry_run=False):
    """同键已有记录原样保留。重跑时只报差异，不修订旧值。"""
    def key(row):
        return tuple(str(row[c]) for c in db_adapter.PRICE_KEY)

    old = {key(r): r for r in db_adapter.read_prices(start, end)
           if r["source"] == result.source}
    new, seen, counts = [], set(), defaultdict(int)
    different = 0
    for row in result.prices:
        k = key(row)
        if k in seen or not start <= row["obs_date"] <= end:
            raise CollectorError(f"重复或越界的历史观测 {k}")
        seen.add(k)
        if k in old:
            previous = old[k]["price_usd_gpu_hour"]
            if previous is None or float(previous) != row["price_usd_gpu_hour"]:
                different += 1
            continue
        new.append(row)
        counts[f"{row['gpu_model']}@{row['market_segment']}"] += 1

    cfg = yaml.safe_load((CONFIG_DIR / "thresholds.yaml").read_text(encoding="utf-8"))
    validation = cfg.get("validation") or {}
    since = date.fromisoformat(start) - timedelta(days=validation.get("lookback_days", 30))
    hits = validate.flag_outliers(new, validation,
                                  history=validate.trailing_history(since.isoformat(), end))
    inserted = 0
    if new and not dry_run:
        inserted = db_adapter.insert_price_history(new, run)
    return {"observations": len(seen), "existing": len(seen) - len(new),
            "existing_price_differences": different, "missing_by_model": dict(counts),
            "candidates": len(new), "price_rows": inserted, "suspicious": len(hits)}


def main() -> int:
    parser = argparse.ArgumentParser(description="按来源补齐历史空缺，使用 UTC 日历日")
    parser.add_argument("--days", type=int, default=90)
    parser.add_argument("--date", help="含当日，默认 UTC 昨日")
    which = parser.add_mutually_exclusive_group()
    which.add_argument("--source", choices=["silicondata", "openrouter"])
    which.add_argument("--ornn-archive", type=Path, help="只离线导入指定 OCPI 存档")
    which.add_argument("--report-only", action="store_true", help="仅检查库内覆盖")
    parser.add_argument("--dry-run", action="store_true", help="只试算，不写入数据库")
    parser.add_argument("--login", action="store_true", help="仅 Silicon Data，打开浏览器做一次只读授权")
    parser.add_argument("--output")
    args = parser.parse_args()
    if args.login and args.source != "silicondata":
        parser.error("--login 只适用于 --source silicondata")
    if args.days < 1:
        parser.error("--days 必须为正数")
    end = args.date or (datetime.now(timezone.utc).date() - timedelta(days=1)).isoformat()
    cfg_all = yaml.safe_load((CONFIG_DIR / "sources.yaml").read_text(encoding="utf-8"))
    defaults = cfg_all.get("defaults") or {}
    sources = cfg_all["sources"]
    names = [k for k, cfg in sources.items() if cfg.get("enabled")]
    if args.source:
        if not sources.get(args.source, {}).get("enabled"):
            parser.error("指定来源未启用")
        names = [args.source]
        if args.source == "silicondata":
            args.days = min(args.days, int(sources[args.source]["history_days"]), 30)
    start = (date.fromisoformat(end) - timedelta(days=args.days - 1)).isoformat()
    if args.ornn_archive:
        names = ["ornn"]
    summary = {"window": {"start": start, "end": end, "days": args.days},
               "started_at": utc_now_iso(), "dry_run": args.dry_run,
               "backfilled": {}, "no_history_api": []}
    if not args.report_only:
        if not args.dry_run and not args.ornn_archive:
            db_adapter.init_schema()
        run_id = f"backfill-{end}-{uuid.uuid4().hex[:8]}"
        for name in names:
            cfg = sources.get(name, {})
            if not args.ornn_archive and not cfg.get("has_history_api"):
                summary["no_history_api"].append({"source": name, "reason": "无历史接口"})
                continue
            started, stamp = time.monotonic(), utc_now_iso()
            try:
                if args.ornn_archive:
                    result = ornn.read_archive(args.ornn_archive, load_catalog(), start, end)
                elif name == "openrouter":
                    result = openrouter.collect_history(cfg, defaults=defaults)
                elif name == "silicondata":
                    token = None
                    if args.login:
                        from silicondata_login import login
                        token = login()
                    result = collector_silicondata.collect(
                        cfg, load_catalog(), end, history_days=args.days, defaults=defaults,
                        persist=not args.dry_run, token=token)
                else:
                    raise CollectorError(f"未注册历史采集器 {name}")
                run = {"run_id": run_id, "source": name, "obs_date": end,
                       "started_at": stamp, "finished_at": utc_now_iso(),
                       "status": "ok", "attempts": 1,
                       "latency_ms": int((time.monotonic() - started) * 1000),
                       "supply_rows": 0, "token_rows": 0, "app_rows": 0,
                       "token_history_rows": len(result.history),
                       "raw_path": result.raw_path}
                if name == "silicondata":
                    run["obs_date"] = max(r["obs_date"] for r in result.prices)
                    if result.notes:
                        run.update(status="partial", error=" / ".join(result.notes)[:500])
                if name == "openrouter":
                    if not args.dry_run:
                        db_adapter.save_token_history(result.history)
                        db_adapter.save_run(dict(run, price_rows=0))
                    stats = {"token_history_rows": len(result.history)}
                else:
                    stats = import_prices(result, run, start, end, args.dry_run)
                summary["backfilled"][name] = {
                    "status": run["status"], **stats,
                    "notes": result.notes, "raw_path": result.raw_path}
            except Exception as exc:
                summary["backfilled"][name] = {
                    "status": "failed", "error": f"{type(exc).__name__}: {exc}"[:500]}
    summary["coverage"] = coverage(start, end)
    if args.source or args.ornn_archive:
        summary["coverage"]["series"] = [
            row for row in summary["coverage"]["series"] if row["source"] in names
            and (not args.ornn_archive or row["price_type"] == "transaction_index")]
    if args.report_only or "openrouter" in names:
        summary["token_history_coverage"] = token_history_coverage()
    summary["finished_at"] = utc_now_iso()

    text = json.dumps(summary, ensure_ascii=False, indent=2, default=str)
    if args.output:
        Path(args.output).parent.mkdir(parents=True, exist_ok=True)
        Path(args.output).write_text(text, encoding="utf-8")
    print(text)
    failed = [s for s, v in summary["backfilled"].items() if v.get("status") != "ok"]
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())

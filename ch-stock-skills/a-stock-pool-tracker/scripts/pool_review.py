#!/usr/bin/env python3
"""Export one day's structured signal reviews; --strict rejects pending rows."""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import pool_data  # noqa: E402
import pool_rules  # noqa: E402
import pool_store  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--date")
    ap.add_argument("--output")
    ap.add_argument("--strict", action="store_true")
    args = ap.parse_args()
    pool_store.ensure_schema()
    day = pool_data.latest_trade_date(args.date)
    rows = pool_store.list_signals(day)
    max_stale = int(pool_rules.load_rules()["recommendation"]["theme_max_stale_days"])
    errors = []
    for row in rows:
        if row["recommendation_status"] in ("pending", "unrecorded"):
            errors.append(f"{row['ts_code']} {row['signal_type']} 尚未最终裁决")
        if row["recommendation_status"] == "recommended" and row["member_status"] not in ("active", "watch"):
            errors.append(f"{row['ts_code']} 已非正式池成员，不得保留 recommended")
        if row["quality"] == "高" and (row.get("theme_stale_days") is None or row["theme_stale_days"] > max_stale):
            errors.append(f"{row['ts_code']} 主题缺失/过期，不得评高质量")
    payload = {
        "asof": day,
        "count": len(rows),
        "status_counts": dict(Counter(r["recommendation_status"] for r in rows)),
        "quality_counts": dict(Counter(r.get("quality") or "未评级" for r in rows)),
        "signals": rows,
        "errors": errors,
    }
    text = json.dumps(payload, ensure_ascii=False, indent=2, default=str)
    if args.output:
        Path(args.output).parent.mkdir(parents=True, exist_ok=True)
        Path(args.output).write_text(text, encoding="utf-8")
    print(text)
    return 1 if args.strict and errors else 0


if __name__ == "__main__":
    raise SystemExit(main())

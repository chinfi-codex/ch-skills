#!/usr/bin/env python3
"""Migrate pool schema, backfill entry facts and preserve historical raw signals."""

from __future__ import annotations

import argparse
import json
import math
import sys
from datetime import date, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import pool_data  # noqa: E402
import pool_rules  # noqa: E402
import pool_store  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--rules")
    args = ap.parse_args()
    rules = pool_rules.load_rules(args.rules)
    pool_store.ensure_schema()
    members = pool_store.list_members(())
    sentiments = {}
    facts_updated = 0
    for member in members:
        gain = member.get("entry_gain_5d")
        sentiment = member.get("entry_sentiment")
        if gain is None:
            start = (date.fromisoformat(member["entry_date"]) - timedelta(days=30)).isoformat()
            rows = pool_data.bars(member["ts_code"], start, member["entry_date"])["rows"]
            pcts = [r.get("pct_chg") for r in rows[-5:]]
            if len(pcts) == 5 and all(p is not None for p in pcts):
                gain = (math.prod(1 + float(p) / 100 for p in pcts) - 1) * 100
        if sentiment is None:
            if member["entry_date"] not in sentiments:
                sentiments[member["entry_date"]] = pool_data.market_sentiment(member["entry_date"])
            sentiment = sentiments[member["entry_date"]]
        if member.get("entry_gain_5d") is None or member.get("entry_sentiment") is None:
            pool_store.backfill_member_facts(member["ts_code"], member["entry_date"], gain, sentiment)
            facts_updated += 1

    theme_cache = {}
    signals_seen = 0
    for member in members:
        for row in pool_store.daily_history(member["ts_code"], member["entry_date"], 1000):
            signals = row.get("signals") or []
            if not signals:
                continue
            day = row["trade_date"]
            if day not in theme_cache:
                ctx = pool_store.theme_context(day)
                theme_cache[day] = ({t["theme_id"]: t for t in ctx.get("themes", [])}
                                    if ctx.get("available") else {})
            theme = theme_cache[day].get(member.get("theme_id") or "")
            for signal in signals:
                policy = pool_rules.review_signal_policy(signal, row["metrics"], member, theme, rules)
                pool_store.upsert_signal(member, day, signal, policy, theme, historical=True)
                signals_seen += 1
    print(json.dumps({"ok": True, "members": len(members), "entry_facts_updated": facts_updated,
                      "historical_signals_upserted": signals_seen}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

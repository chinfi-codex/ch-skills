#!/usr/bin/env python3
"""Capacity gate: score members, activate candidates, rotate and enforce ≤30.

Run after scan/annotation and the first pool_track pass.  A second pool_track
pass after --apply refreshes track.json to the final active/watch membership.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Optional

sys.path.insert(0, str(Path(__file__).resolve().parent))

import pool_data  # noqa: E402
import pool_rules  # noqa: E402
import pool_store  # noqa: E402
import pool_track  # noqa: E402


def _theme_key(member: dict) -> str:
    return member.get("theme_id") or member.get("theme_name") or f"未归属:{member['ts_code']}"


def _sort_key(record: dict) -> tuple:
    member = record["member"]
    return (-record["score"], float(member.get("entry_gain_5d") or 9999),
            -float(member.get("entry_amount") or 0), member["ts_code"])


def _score_record(record: dict, rules: dict) -> None:
    scored = pool_rules.capacity_score(record["member"], record.get("metrics"), record.get("theme"),
                                      record.get("events") or [], record.get("signals") or [], rules)
    record["score"] = scored["score"]
    record["score_parts"] = scored["parts"]


def plan_capacity(records: list[dict], rules: dict, sentiment: Optional[float]) -> dict:
    """Pure capacity planner.  Records contain member/metrics/theme/events/signals."""
    cfg = rules["capacity"]
    maximum = int(cfg["max_members"])
    theme_limit = int(cfg["max_per_theme"])
    records = [dict(r) for r in records]
    for record in records:
        _score_record(record, rules)

    existing = [r for r in records if r["member"]["status"] in ("active", "watch")]
    candidates = [r for r in records if r["member"]["status"] == "candidate"]
    existing.sort(key=_sort_key)
    for rank, record in enumerate(existing, 1):
        record["initial_rank"] = rank
        previous = int(record.get("previous_bottom_days") or 0)
        record["bottom_rank_days"] = previous + 1 if rank > maximum else 0

    rotated: list[dict] = []
    kept: list[dict] = []
    for record in existing:
        member = record["member"]
        has_setup = bool(record.get("signals"))
        reason = pool_rules.capacity_rotation_reason(
            member, record.get("metrics"), record["bottom_rank_days"], has_setup, rules)
        if reason:
            record.update(action="rotate", action_reason=reason)
            rotated.append(record)
        else:
            kept.append(record)

    # Manual members are never auto-removed.  Current production is all-auto;
    # if a future manual set exceeds capacity, surface it instead of hiding it.
    manual = [r for r in kept if r["member"].get("source") == "manual"]
    automatic = [r for r in kept if r["member"].get("source") != "manual"]
    errors = []
    if len(manual) > maximum:
        errors.append(f"手动成员 {len(manual)} 只已超过容量 {maximum}，需用户裁决")
    selected = list(manual)
    theme_counts: dict[str, int] = {}
    for record in manual:
        key = _theme_key(record["member"])
        theme_counts[key] = theme_counts.get(key, 0) + 1

    # Legacy over-cap pools and per-theme excess are trimmed by the same score.
    for record in automatic:
        if len(selected) >= maximum:
            reason = f"容量轮换：评分 {record['score']}，超过 {maximum} 只上限"
        elif theme_counts.get(_theme_key(record["member"]), 0) >= theme_limit:
            reason = f"容量轮换：单一主题超过 {theme_limit} 只上限"
        else:
            selected.append(record)
            key = _theme_key(record["member"])
            theme_counts[key] = theme_counts.get(key, 0) + 1
            continue
        record.update(action="rotate", action_reason=reason)
        rotated.append(record)

    quota = (int(cfg["max_new_strong"]) if sentiment is not None
             and sentiment >= float(cfg["strong_sentiment_min"])
             else int(cfg["max_new_other"]))
    activated: list[dict] = []
    rejected: list[dict] = []
    replacements = 0
    for record in sorted(candidates, key=_sort_key):
        member = record["member"]
        if len(activated) >= quota:
            reason = f"候选未激活：超过当日新增配额 {quota}"
        elif theme_counts.get(_theme_key(member), 0) >= theme_limit:
            reason = f"候选未激活：单一主题超过 {theme_limit} 只上限"
        elif len(selected) < maximum:
            reason = None
        else:
            replaceable = [r for r in selected if r["member"].get("source") != "manual"]
            lowest = min(replaceable, key=lambda r: r["score"]) if replaceable else None
            if (lowest is not None and replacements < int(cfg["max_replacements_per_day"])
                    and record["score"] >= lowest["score"] + float(cfg["replacement_score_margin"])):
                selected.remove(lowest)
                lowest.update(action="rotate",
                              action_reason=f"容量替换：候选 {member['ts_code']} 评分 {record['score']}，"
                                            f"高于末位评分 {lowest['score']} + {cfg['replacement_score_margin']}")
                rotated.append(lowest)
                key = _theme_key(lowest["member"])
                theme_counts[key] = max(0, theme_counts.get(key, 0) - 1)
                replacements += 1
                reason = None
            else:
                reason = (f"候选未激活：满池且评分优势不足 {cfg['replacement_score_margin']} 分"
                          if replacements < int(cfg["max_replacements_per_day"])
                          else "候选未激活：当日替换额度已用完")
        if reason:
            record.update(action="reject", action_reason=reason)
            rejected.append(record)
            continue
        record.update(action="activate", action_reason="容量裁决通过")
        activated.append(record)
        selected.append(record)
        key = _theme_key(member)
        theme_counts[key] = theme_counts.get(key, 0) + 1

    selected.sort(key=_sort_key)
    for rank, record in enumerate(selected, 1):
        record["final_rank"] = rank
    for record in rotated + rejected:
        record["final_rank"] = None
    return {
        "quota": quota,
        "activated": activated,
        "rejected": rejected,
        "rotated": rotated,
        "kept": selected,
        "scores": records,
        "errors": errors,
    }


def _previous_bottom_days(rows: list[dict], asof: str, maximum: int) -> int:
    count = 0
    for row in reversed(rows):
        if row["trade_date"] >= asof:
            continue
        rank = row.get("capacity_rank")
        if rank is None or int(rank) <= maximum:
            break
        count += 1
    return count


def load_records(asof: str, rules: dict) -> tuple[list[dict], dict]:
    members = [m for m in pool_store.list_members(("active", "watch", "candidate"))
               if m["entry_date"] <= asof]
    ctx = pool_store.theme_context(asof)
    themes = {t["theme_id"]: t for t in ctx.get("themes", [])} if ctx.get("available") else {}
    maximum = int(rules["capacity"]["max_members"])
    records = []
    for member in members:
        theme = themes.get(member.get("theme_id") or "")
        events = pool_store.events(member["ts_code"], member["entry_date"],
                                   since=(date.fromisoformat(asof) - timedelta(days=14)).isoformat())
        history = pool_store.daily_history(member["ts_code"], member["entry_date"], 400)
        current = next((r for r in history if r["trade_date"] == asof), None)
        signals = current.get("signals") or [] if current else []
        if current:
            metrics = current["metrics"]
            member = dict(member, verdict=current.get("verdict"))
        else:
            tracked = pool_track.track_member(member, asof, rules, False, themes)
            metrics = tracked.get("metrics")
            signals = tracked.get("signals") or []
        records.append({
            "member": member,
            "metrics": metrics,
            "theme": theme,
            "events": events,
            "signals": signals,
            "previous_bottom_days": _previous_bottom_days(history, asof, maximum),
        })
    return records, ctx


def _public_record(record: dict) -> dict:
    member = record["member"]
    return {
        "ts_code": member["ts_code"], "entry_date": member["entry_date"], "name": member.get("name"),
        "status": member.get("status"), "theme_id": member.get("theme_id"),
        "theme_name": member.get("theme_name"), "score": record.get("score"),
        "score_parts": record.get("score_parts"), "initial_rank": record.get("initial_rank"),
        "final_rank": record.get("final_rank"), "bottom_rank_days": record.get("bottom_rank_days"),
        "action": record.get("action"), "action_reason": record.get("action_reason"),
    }


def apply_plan(plan: dict, asof: str, rules: dict, themes: dict) -> None:
    for record in plan["rotated"]:
        member = record["member"]
        pool_store.update_member(member["ts_code"], member["entry_date"], status="removed",
                                 removed_date=asof, removed_reason=record["action_reason"], watch_since=None)
        pool_store.add_event(member["ts_code"], member["entry_date"], asof, "status",
                             f"{member['status']} → removed（容量）", detail=record["action_reason"])
    for record in plan["rejected"]:
        member = record["member"]
        pool_store.update_member(member["ts_code"], member["entry_date"], status="rejected",
                                 removed_date=asof, removed_reason=record["action_reason"])
        pool_store.add_event(member["ts_code"], member["entry_date"], asof, "status",
                             "candidate → rejected（容量）", detail=record["action_reason"])
    for record in plan["activated"]:
        member = record["member"]
        pool_store.update_member(member["ts_code"], member["entry_date"], status="active",
                                 removed_date=None, removed_reason=None, watch_since=None)
        pool_store.add_event(member["ts_code"], member["entry_date"], asof, "status",
                             "candidate → active（容量）", detail=record["action_reason"])
        activated = pool_store.open_member(member["ts_code"])
        pool_track.track_member(activated, asof, rules, True, themes)

    # Persist scores wherever a same-day daily snapshot exists.  Rejected
    # candidates intentionally remain only in capacity.json, not pool_daily.
    for record in plan["scores"]:
        rank = record.get("final_rank") or record.get("initial_rank")
        if rank is None:
            continue
        member = record["member"]
        status = "removed" if record.get("action") == "rotate" else None
        pool_store.set_daily_capacity(member["ts_code"], member["entry_date"], asof,
                                      record["score"], rank, status)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--date", help="交易日 YYYY-MM-DD，默认最近交易日")
    ap.add_argument("--rules", help="规则文件")
    ap.add_argument("--apply", action="store_true", help="执行激活/轮换；默认只预览")
    ap.add_argument("--output", help="另存 JSON")
    args = ap.parse_args()

    rules = pool_rules.load_rules(args.rules)
    asof = pool_data.latest_trade_date(args.date)
    pool_store.ensure_schema()
    records, ctx = load_records(asof, rules)
    sentiment = pool_data.market_sentiment(asof)
    plan = plan_capacity(records, rules, sentiment)
    if args.apply and not plan["errors"]:
        themes = {t["theme_id"]: t for t in ctx.get("themes", [])} if ctx.get("available") else {}
        apply_plan(plan, asof, rules, themes)
    after = pool_store.list_members(("active", "watch")) if args.apply and not plan["errors"] else plan["kept"]
    applied = bool(args.apply and not plan["errors"])
    payload = {
        "asof": asof,
        "dry_run": not applied,
        "applied": applied,
        "market_sentiment": sentiment,
        "quota": plan["quota"],
        "before": {"active_watch": sum(r["member"]["status"] in ("active", "watch") for r in records),
                   "candidate": sum(r["member"]["status"] == "candidate" for r in records)},
        "after": {"active_watch": len(after)},
        "activated": [_public_record(r) for r in plan["activated"]],
        "rejected": [_public_record(r) for r in plan["rejected"]],
        "rotated": [_public_record(r) for r in plan["rotated"]],
        "kept": [_public_record(r) for r in plan["kept"]],
        "errors": plan["errors"],
        "theme_context_asof": ctx.get("asof") if ctx.get("available") else None,
    }
    text = json.dumps(payload, ensure_ascii=False, indent=2, default=str)
    if args.output:
        Path(args.output).parent.mkdir(parents=True, exist_ok=True)
        Path(args.output).write_text(text, encoding="utf-8")
    print(text)
    return 1 if plan["errors"] else 0


if __name__ == "__main__":
    raise SystemExit(main())

"""Tests for signal policy and deterministic capacity planning."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import pool_capacity  # noqa: E402
import pool_rules  # noqa: E402

RULES = pool_rules.load_rules()


def _member(i: int, status: str = "active", **kw) -> dict:
    base = dict(ts_code=f"{i:06d}.SZ", entry_date="2026-11-01", name=f"样本{i}",
                status=status, source="auto", theme_id=f"TH-{i}", theme_name=f"主题{i}",
                entry_gain_5d=5.0, entry_amount=400000)
    return dict(base, **kw)


def _record(member: dict, **kw) -> dict:
    metrics = dict(above_ma20=True, above_ma10=True, drawdown_from_peak_pct=-1,
                   days_since_peak=1, ret_since_entry_pct=3, days_in_pool=2)
    base = dict(member=member, metrics=metrics, theme=None, events=[], signals=[])
    return dict(base, **kw)


def test_shadow_entry_is_separate_from_formal_rule():
    review = pool_rules.shadow_entry_review({"gain_5d_pct": 17.9, "amount_yi": 30}, RULES)
    assert review["shadow_eligible"]
    assert not pool_rules.shadow_entry_review({"gain_5d_pct": 18, "amount_yi": 30}, RULES)["shadow_eligible"]
    assert not pool_rules.shadow_entry_review({"gain_5d_pct": 10, "amount_yi": 30.1}, RULES)["shadow_eligible"]


def test_breakout_strict_shadow_pass_but_formal_paused():
    member = _member(1)
    signal = {"type": "breakout", "invalidation_price": 11.45, "fact": "x"}
    metrics = {"close": 12.0, "high": 12.2, "low": 11.4, "platform_high": 11.8}
    theme = {"state": "主线确认", "stale_days": 0}
    policy = pool_rules.review_signal_policy(signal, metrics, member, theme, RULES)
    assert policy["shadow_eligible"] is True
    assert policy["formal_eligible"] is False
    assert "breakout_formal_paused" in policy["policy_reasons"]
    assert not pool_rules.review_signal_policy(signal, metrics, member, None, RULES)["shadow_eligible"]


def test_pullback_shadow_requires_ma20_and_risk_distance():
    member = _member(1)
    signal = {"type": "pullback", "support": "ma10", "invalidation_price": 10.0, "fact": "x"}
    good = {"close": 10.4, "above_ma20": True, "high": 10.6, "low": 10.1}
    assert pool_rules.review_signal_policy(signal, good, member, None, RULES)["shadow_eligible"]
    assert not pool_rules.review_signal_policy(signal, dict(good, above_ma20=False), member, None, RULES)["shadow_eligible"]
    assert not pool_rules.review_signal_policy(signal, dict(good, close=10.6), member, None, RULES)["shadow_eligible"]


def test_capacity_hard_limit_30():
    records = [_record(_member(i)) for i in range(35)]
    plan = pool_capacity.plan_capacity(records, RULES, 70)
    assert len(plan["kept"]) == 30
    assert len(plan["rotated"]) == 5
    assert not plan["activated"]


def test_capacity_theme_limit_four():
    records = [_record(_member(i, theme_id="TH-机器人", theme_name="机器人")) for i in range(6)]
    plan = pool_capacity.plan_capacity(records, RULES, 50)
    assert len(plan["kept"]) == 4
    assert len(plan["rotated"]) == 2
    assert all("单一主题" in r["action_reason"] for r in plan["rotated"])


def test_capacity_candidate_replaces_only_with_margin():
    records = [_record(_member(i), metrics={}) for i in range(30)]
    candidate = _record(_member(100, "candidate"),
                        theme={"state": "主线确认", "stale_days": 0},
                        events=[{"kind": "news", "category": "新催化"}])
    records.append(candidate)
    plan = pool_capacity.plan_capacity(records, RULES, 70)
    assert len(plan["activated"]) == 1
    assert len(plan["rotated"]) == 1
    assert len(plan["kept"]) == 30
    assert "容量替换" in plan["rotated"][0]["action_reason"]


def test_capacity_time_rotation_and_manual_protection():
    old = _record(_member(1), metrics={"days_in_pool": 5, "days_since_peak": 5, "above_ma10": False})
    manual = _record(_member(2, source="manual"),
                     metrics={"days_in_pool": 8, "days_since_peak": 8, "above_ma10": False})
    plan = pool_capacity.plan_capacity([old, manual], RULES, 40)
    assert [r["member"]["ts_code"] for r in plan["rotated"]] == ["000001.SZ"]
    assert [r["member"]["ts_code"] for r in plan["kept"]] == ["000002.SZ"]

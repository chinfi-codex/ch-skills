#!/usr/bin/env python3
"""Offline regression tests for the deterministic vault and macro extractors."""

from __future__ import annotations

import argparse
import tempfile
from pathlib import Path

import macro_snapshot as macro
import vault_delta as vault


def test_conclusion_rows_keep_the_source_text() -> None:
    with tempfile.TemporaryDirectory() as raw:
        root = Path(raw)
        page = root / "wiki" / "03-产业链图谱" / "AI基建-存储.md"
        page.parent.mkdir(parents=True)
        page.write_text(
            "# AI基建-存储\n\n"
            "## 可产出结论\n"
            "- **C-存储-01 ｜ HBM 供给约束**（🟢 高置信｜已上修｜2026-08-07，GS）："
            "2027 年供给仍紧，合约价格锚上移。\n\n"
            "## 其他章节\n正文\n",
            encoding="utf-8",
        )

        result = vault.extract_conclusions(root, "2026-08-01", "2026-08-10")

        assert result["count"] == 1
        row = result["rows"][0]
        assert row["chain"] == "AI基建-存储"
        assert "2027 年供给仍紧" in row["text"]
        assert row["chars"] == len(row["text"])


def test_vault_default_window_starts_on_monday() -> None:
    args = argparse.Namespace(until="2026-08-13", since=None, days=None, week=False)
    assert vault.resolve_window(args) == ("2026-08-10", "2026-08-13")


def test_macro_default_window_starts_on_monday() -> None:
    args = argparse.Namespace(end="2026-08-13", start=None, days=None)
    assert macro.resolve_window(args) == ("2026-08-10", "2026-08-13")


def test_explicit_start_must_not_exceed_end() -> None:
    args = argparse.Namespace(end="2026-08-10", start="2026-08-11", days=None)
    try:
        macro.resolve_window(args)
    except ValueError:
        pass
    else:
        raise AssertionError("reversed macro window must fail")


def test_panels_window_days() -> None:
    import site_panels as panels
    args = argparse.Namespace(start=None, end="2026-10-22", days=2)
    assert panels.resolve_window(args) == ("2026-10-21", "2026-10-22")


def test_panels_expected_fresh_cadences() -> None:
    import site_panels as panels
    from datetime import date, timedelta
    trade_days = {date(2026, 10, 19), date(2026, 10, 20), date(2026, 10, 21), date(2026, 10, 22)}
    today = date.today()
    yesterday = today - timedelta(days=1)
    # --- 历史窗口（end < today）：end 当天排期产物必须存在 ---
    assert panels.expected_fresh("daily", date(2026, 10, 20), date(2026, 10, 21), trade_days) is False
    assert panels.expected_fresh("daily", date(2026, 10, 21), date(2026, 10, 21), trade_days) is True
    # cn_trade：周五产物到历史周一（交易日）→ 周一产物应已存在
    assert panels.expected_fresh("cn_trade", date(2026, 10, 16), date(2026, 10, 19), trade_days) is False
    assert panels.expected_fresh("cn_trade", date(2026, 10, 19), date(2026, 10, 19), trade_days) is True
    # tue_fri_sun：周日产物到历史周二 → 周二产物应已存在；到历史周一 → 无排期日
    assert panels.expected_fresh("tue_fri_sun", date(2026, 10, 18), date(2026, 10, 20), trade_days) is False
    assert panels.expected_fresh("tue_fri_sun", date(2026, 10, 18), date(2026, 10, 19), trade_days) is True
    # --- 实时窗口（end == today）：当天产物未到发布时点，不算滞后 ---
    assert panels.expected_fresh("cn_trade", yesterday, today, trade_days) is True
    assert panels.expected_fresh("daily", yesterday, today, trade_days) is True
    # 但前天及更早的排期日仍必须覆盖
    assert panels.expected_fresh("daily", today - timedelta(days=2), today, trade_days) is False


def test_panels_journals_probe_tmp_vault() -> None:
    import site_panels as panels
    with tempfile.TemporaryDirectory() as raw:
        root = Path(raw)
        geo = root / "journal" / "地缘宏观"
        geo.mkdir(parents=True)
        (geo / "geopolitical_daily_2026-10-22.md").write_text("x", encoding="utf-8")
        window = {"start": "2026-10-21", "end": "2026-10-22"}
        result = panels.probe_journals(root, window, None)
        products = {p["key"]: p for p in result["products"]}
        assert products["geo_daily"]["latest_date"] == "2026-10-22"
        assert products["geo_daily"]["fresh"] is True
        # 目录缺失的产物应报 JOURNAL_MISSING 低级信号
        missing = [s for s in result["signals"] if s["rule_id"] == "JOURNAL_MISSING"]
        assert missing, "missing-product signal expected"


def run() -> int:
    tests = [value for name, value in sorted(globals().items()) if name.startswith("test_")]
    failed = 0
    for test in tests:
        try:
            test()
            print(f"  ok  {test.__name__}")
        except Exception as exc:  # noqa: BLE001
            failed += 1
            print(f"FAIL  {test.__name__}: {exc}")
    print(f"\n{len(tests) - failed}/{len(tests)} passed")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(run())

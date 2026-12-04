"""Offline regression tests for pool_backtest; no external DB is touched."""

from __future__ import annotations

import io
import json
import sqlite3
import sys
import tempfile
import unittest
from contextlib import contextmanager, redirect_stdout
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import pool_backtest as pb  # noqa: E402

DAYS = ["2026-01-05", "2026-01-06", "2026-01-07", "2026-01-08", "2026-01-09"]


def create_pool_signal(conn: sqlite3.Connection) -> None:
    conn.execute("""
        CREATE TABLE pool_signal (
            ts_code TEXT, entry_date TEXT, trade_date TEXT, signal_type TEXT,
            support_key TEXT, trigger_price REAL, invalidation_price REAL,
            fact TEXT, setup_id TEXT, formal_eligible INTEGER,
            shadow_eligible INTEGER, policy_status TEXT, quality REAL,
            recommendation_status TEXT, review_reason TEXT, theme_id TEXT,
            theme_state TEXT, theme_asof TEXT, theme_stale_days INTEGER,
            created_at TEXT, reviewed_at TEXT
        )
    """)


def make_db(with_pool_signal: bool = True) -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript("""
        CREATE TABLE stock_daily (
            ts_code TEXT, trade_date TEXT, open REAL, high REAL, low REAL, close REAL,
            PRIMARY KEY (ts_code, trade_date)
        );
        CREATE TABLE stock_adj_factor (
            ts_code TEXT, trade_date TEXT, adj_factor REAL,
            PRIMARY KEY (ts_code, trade_date)
        );
        CREATE TABLE stock_index_daily (
            ts_code TEXT, trade_date TEXT, open REAL, high REAL, low REAL, close REAL,
            PRIMARY KEY (ts_code, trade_date)
        );
        CREATE TABLE pool_member (
            ts_code TEXT, entry_date TEXT, name TEXT,
            PRIMARY KEY (ts_code, entry_date)
        );
        CREATE TABLE pool_daily (
            ts_code TEXT, entry_date TEXT, trade_date TEXT, signals TEXT, created_at TEXT,
            PRIMARY KEY (ts_code, entry_date, trade_date)
        );
    """)
    if with_pool_signal:
        create_pool_signal(conn)
    return conn


def add_stock(conn: sqlite3.Connection, code: str = "000001.SZ",
              closes=(10, 11, 12, 13), factors=None, dates=None, overrides=None) -> None:
    dates = dates or DAYS[:len(closes)]
    factors = factors or [1] * len(closes)
    overrides = overrides or {}
    for index, (day, close, factor) in enumerate(zip(dates, closes, factors)):
        bar = {
            "open": close,
            "high": close * 1.01,
            "low": close * 0.99,
            "close": close,
        }
        bar.update(overrides.get(index, {}))
        conn.execute(
            "INSERT INTO stock_daily (ts_code, trade_date, open, high, low, close) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (code, day, bar["open"], bar["high"], bar["low"], bar["close"]),
        )
        conn.execute(
            "INSERT INTO stock_adj_factor (ts_code, trade_date, adj_factor) VALUES (?, ?, ?)",
            (code, day, factor),
        )


def add_benchmark(conn: sqlite3.Connection, closes=(100, 100, 100, 100), dates=None) -> None:
    dates = dates or DAYS[:len(closes)]
    for day, close in zip(dates, closes):
        conn.execute(
            "INSERT INTO stock_index_daily (ts_code, trade_date, open, high, low, close) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (pb.BENCHMARK_CODE, day, close, close, close, close),
        )


def add_signal(conn: sqlite3.Connection, code: str = "000001.SZ", **changes) -> None:
    signal = {
        "ts_code": code,
        "entry_date": "2025-12-31",
        "trade_date": DAYS[0],
        "signal_type": "breakout",
        "support_key": None,
        "trigger_price": 10.0,
        "invalidation_price": 9.7,
        "fact": "test signal",
        "setup_id": f"setup-{code}",
        "formal_eligible": 1,
        "shadow_eligible": 0,
        "policy_status": "active",
        "quality": None,
        "recommendation_status": "unrecorded",
        "review_reason": None,
        "theme_id": None,
        "theme_state": None,
        "theme_asof": None,
        "theme_stale_days": None,
        "created_at": "2026-01-05T15:00:00",
        "reviewed_at": None,
    }
    signal.update(changes)
    conn.execute(
        f"INSERT INTO pool_signal ({', '.join(pb.SIGNAL_COLUMNS)}) "
        f"VALUES ({', '.join(['?'] * len(pb.SIGNAL_COLUMNS))})",
        tuple(signal[key] for key in pb.SIGNAL_COLUMNS),
    )
    conn.execute(
        "INSERT OR IGNORE INTO pool_member (ts_code, entry_date, name) VALUES (?, ?, ?)",
        (code, signal["entry_date"], "测试股"),
    )


class PoolBacktestTest(unittest.TestCase):
    def test_incomplete_three_days_is_pending_and_excluded_from_statistics(self):
        conn = make_db()
        add_stock(conn, "000001.SZ", closes=(10, 11, 12, 13))
        add_stock(conn, "000002.SZ", closes=(10, 20, 5), dates=DAYS[:3])
        add_benchmark(conn)
        add_signal(conn, "000001.SZ")
        add_signal(conn, "000002.SZ")

        result = pb.run_backtest(conn)

        self.assertEqual(result["summary"]["mature_count"], 1)
        self.assertEqual(result["summary"]["pending_count"], 1)
        self.assertEqual(result["pending"][0]["available_days"], 2)
        self.assertEqual(result["summary"]["mean_returns"]["close_to_t3_return"], 0.3)
        self.assertEqual(result["summary"]["win_rate"], 1.0)

    def test_win_rate_is_strictly_positive_and_rounded(self):
        conn = make_db()
        add_benchmark(conn)
        for index, closes in enumerate(((10, 11, 12, 13), (10, 10, 10, 10), (10, 10, 10, 9))):
            code = f"00000{index + 1}.SZ"
            add_stock(conn, code, closes=closes)
            add_signal(conn, code)

        result = pb.run_backtest(conn)

        self.assertEqual(result["summary"]["mature_count"], 3)
        self.assertEqual(result["summary"]["win_rate"], 0.3333)
        self.assertEqual(result["summary"]["mean_returns"]["close_to_t3_return"], 0.0667)

    def test_adjustment_factor_is_applied_to_all_return_paths(self):
        conn = make_db()
        add_stock(
            conn,
            "000001.SZ",
            closes=(10, 5, 5.5, 6),
            factors=(1, 2, 2, 2),
            overrides={
                0: {"open": 10, "high": 10, "low": 10},
                1: {"open": 5, "high": 5.5, "low": 4.5},
                2: {"open": 5.5, "high": 6, "low": 5},
                3: {"open": 6, "high": 6.5, "low": 5.8},
            },
        )
        add_benchmark(conn, closes=(100, 100, 100, 110))
        add_signal(conn)

        row = pb.run_backtest(conn)["mature"][0]

        self.assertEqual(row["close_to_t1_return"], 0.0)
        self.assertEqual(row["close_to_t2_return"], 0.1)
        self.assertEqual(row["close_to_t3_return"], 0.2)
        self.assertEqual(row["open_t1_to_t3_return"], 0.2)
        self.assertEqual(row["mfe_3d"], 0.3)
        self.assertEqual(row["mae_3d"], -0.1)
        self.assertEqual(row["benchmark_t3_return"], 0.1)
        self.assertEqual(row["excess_t3_return"], 0.1)

    def test_benchmark_excess_uses_identical_signal_and_t3_dates(self):
        conn = make_db()
        add_stock(conn, "000001.SZ", closes=(10, 10, 10, 12))
        add_stock(conn, "000002.SZ", closes=(10, 10, 10, 14))
        add_benchmark(conn, closes=(100, 105, 110, 130))
        add_signal(conn, "000001.SZ")
        add_signal(conn, "000002.SZ")

        result = pb.run_backtest(conn)

        self.assertEqual([row["excess_t3_return"] for row in result["mature"]], [-0.1, 0.1])
        self.assertEqual(result["summary"]["excess_win_rate"], 0.5)
        self.assertEqual(result["summary"]["excess_sample_count"], 2)

    def test_recommended_shadow_and_type_filters(self):
        conn = make_db()
        add_stock(conn)
        add_benchmark(conn)
        add_signal(conn, setup_id="recommended", recommendation_status="recommended", quality="高")
        add_signal(conn, setup_id="shadow", shadow_eligible=1)
        add_signal(conn, setup_id="other", signal_type="breakout_near",
                   recommendation_status="reviewed")

        self.assertEqual(pb.run_backtest(conn, scope="raw")["summary"]["sample_count"], 3)
        recommended = pb.run_backtest(conn, scope="recommended")
        self.assertEqual(recommended["summary"]["sample_count"], 1)
        self.assertEqual(recommended["mature"][0]["quality"], "高")
        shadow = pb.run_backtest(conn, scope="shadow")
        self.assertEqual(shadow["summary"]["sample_count"], 1)
        self.assertEqual(shadow["mature"][0]["setup_id"], "shadow")
        near = pb.run_backtest(conn, signal_type="breakout_near")
        self.assertEqual(near["summary"]["sample_count"], 1)
        self.assertEqual(near["mature"][0]["signal_type"], "breakout_near")

    def test_missing_factor_invalidates_sample_instead_of_shifting_t3(self):
        conn = make_db()
        add_stock(conn, closes=(10, 11, 12, 13, 14))
        add_benchmark(conn, closes=(100, 100, 100, 100, 100))
        add_signal(conn)
        conn.execute(
            "DELETE FROM stock_adj_factor WHERE ts_code = ? AND trade_date = ?",
            ("000001.SZ", DAYS[2]),
        )

        result = pb.run_backtest(conn)

        self.assertEqual(result["summary"]["mature_count"], 0)
        self.assertEqual(result["summary"]["pending_count"], 0)
        self.assertEqual(result["summary"]["excluded_count"], 1)
        self.assertEqual(result["excluded"][0]["reason"], "missing_adj_factor")
        self.assertEqual(result["excluded"][0]["missing_factor_dates"], [DAYS[2]])

    def test_pool_daily_fallback_and_pool_signal_precedence(self):
        conn = make_db(with_pool_signal=False)
        add_stock(conn)
        add_benchmark(conn)
        payload = [{"type": "pullback", "support": "ma10", "fact": "legacy"}]
        conn.execute(
            "INSERT INTO pool_daily (ts_code, entry_date, trade_date, signals, created_at) "
            "VALUES (?, ?, ?, ?, ?)",
            ("000001.SZ", "2025-12-31", DAYS[0], json.dumps(payload), "2026-01-05T15:00:00"),
        )

        legacy = pb.run_backtest(conn)
        self.assertEqual(legacy["signal_source"], "pool_daily")
        self.assertEqual(legacy["summary"]["mature_count"], 1)
        self.assertEqual(legacy["mature"][0]["support_key"], "ma10")
        self.assertEqual(pb.run_backtest(conn, scope="recommended")["summary"]["sample_count"], 0)

        create_pool_signal(conn)
        preferred = pb.run_backtest(conn)
        self.assertEqual(preferred["signal_source"], "pool_signal")
        self.assertEqual(preferred["summary"]["sample_count"], 0)

    def test_no_tables_returns_legal_empty_statistics(self):
        conn = sqlite3.connect(":memory:")
        result = pb.run_backtest(conn)
        self.assertIsNone(result["asof"])
        self.assertEqual(result["summary"]["sample_count"], 0)
        self.assertIsNone(result["summary"]["win_rate"])
        self.assertFalse(result["promotion_gate"]["breakout"]["ready"])
        json.dumps(result, allow_nan=False)


class PromotionGateTest(unittest.TestCase):
    @staticmethod
    def make_gate_db(episodes: int, duplicate_first: bool = False) -> sqlite3.Connection:
        conn = make_db()
        add_benchmark(conn)
        for index in range(episodes):
            code = f"{index + 1:06d}.SZ"
            add_stock(conn, code)
            add_signal(conn, code)
        if duplicate_first:
            add_signal(conn, "000001.SZ", setup_id="duplicate-same-episode")
        return conn

    def test_nineteen_is_not_ready_and_twenty_is_ready(self):
        for count, expected in ((19, False), (20, True)):
            with self.subTest(count=count):
                conn = self.make_gate_db(count)
                gate = pb.run_backtest(conn)["promotion_gate"]["breakout"]
                self.assertEqual(gate["mature_count"], count)
                self.assertEqual(gate["mature_episode_count"], count)
                self.assertIs(gate["ready"], expected)

    def test_twenty_samples_in_nineteen_episodes_are_not_ready(self):
        conn = self.make_gate_db(19, duplicate_first=True)
        gate = pb.run_backtest(conn)["promotion_gate"]["breakout"]
        self.assertEqual(gate["mature_count"], 20)
        self.assertEqual(gate["mature_episode_count"], 19)
        self.assertFalse(gate["ready"])


class CommandTest(unittest.TestCase):
    def test_output_file_and_stdout_contain_the_same_json(self):
        conn = make_db()
        add_stock(conn)
        add_benchmark(conn)
        add_signal(conn)

        @contextmanager
        def fake_connection():
            yield conn

        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "nested" / "backtest.json"
            argv = ["pool_backtest.py", "--asof", DAYS[3], "--output", str(output)]
            stdout = io.StringIO()
            with mock.patch.object(pb, "get_connection", fake_connection), \
                    mock.patch.object(sys, "argv", argv), redirect_stdout(stdout):
                self.assertEqual(pb.main(), 0)
            self.assertEqual(output.read_text(encoding="utf-8"), stdout.getvalue())
            self.assertEqual(json.loads(stdout.getvalue())["summary"]["mature_count"], 1)


if __name__ == "__main__":
    unittest.main()

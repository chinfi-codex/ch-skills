#!/usr/bin/env python3
"""Offline three-session backtest for stock-pool entry signals.

The script only reads the shared database and performs deterministic
calculations.  It does not fetch external data, write database rows, or make
promotion / investment decisions.

Usage:
    python3 scripts/pool_backtest.py [--asof YYYY-MM-DD]
        [--scope raw|recommended|shadow]
        [--type breakout|pullback|breakout_near] [--output path]
"""

from __future__ import annotations

import argparse
import json
import math
import sqlite3
import sys
from collections import defaultdict
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any, Iterable, Optional

SCRIPT_DIR = Path(__file__).resolve().parent
_BUNDLED_SHARED = SCRIPT_DIR / "_shared"
_DEV_SHARED = SCRIPT_DIR.parents[2] / "shared" / "data"
sys.path.insert(0, str(_BUNDLED_SHARED if _BUNDLED_SHARED.exists() else _DEV_SHARED))

from db_core import get_connection, placeholder  # noqa: E402

BENCHMARK_CODE = "000852.SH"
SIGNAL_TYPES = ("breakout", "pullback", "breakout_near")
SCOPES = ("raw", "recommended", "shadow")
GATE_TYPES = ("breakout", "pullback")
GATE_MIN_MATURE = 20
GATE_MIN_EPISODES = 20
RETURN_KEYS = (
    "close_to_t1_return",
    "close_to_t2_return",
    "close_to_t3_return",
    "open_t1_to_t3_return",
    "excess_t3_return",
)
SIGNAL_COLUMNS = (
    "ts_code", "entry_date", "trade_date", "signal_type", "support_key",
    "trigger_price", "invalidation_price", "fact", "setup_id",
    "formal_eligible", "shadow_eligible", "policy_status", "quality",
    "recommendation_status", "review_reason", "theme_id", "theme_state",
    "theme_asof", "theme_stale_days", "created_at", "reviewed_at",
)


def _iso_date(value: Any) -> Optional[str]:
    if value is None:
        return None
    if isinstance(value, (date, datetime)):
        return value.isoformat()[:10]
    raw = str(value)
    if len(raw) == 8 and raw.isdigit():
        return f"{raw[:4]}-{raw[4:6]}-{raw[6:]}"
    return raw[:10]


def _timestamp(value: Any) -> Optional[str]:
    if value is None:
        return None
    return value.isoformat() if hasattr(value, "isoformat") else str(value)


def _number(value: Any) -> Optional[float]:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _positive(value: Any) -> Optional[float]:
    number = _number(value)
    return number if number is not None and number > 0 else None


def _one(value: Any) -> bool:
    return value is True or value == 1 or (isinstance(value, str) and value.strip() == "1")


def _is_sqlite(conn: Any) -> bool:
    return isinstance(conn, sqlite3.Connection)


def _placeholder(conn: Any) -> str:
    return "?" if _is_sqlite(conn) else placeholder()


def _rows(conn: Any, sql: str, params: tuple = ()) -> list[dict]:
    cur = conn.cursor()
    cur.execute(sql, params)
    columns = [item[0] for item in cur.description]
    return [dict(zip(columns, row)) for row in cur.fetchall()]


def _table_exists(conn: Any, table_name: str) -> bool:
    if _is_sqlite(conn):
        rows = _rows(
            conn,
            "SELECT 1 AS present FROM sqlite_master WHERE type = 'table' AND name = ?",
            (table_name,),
        )
    else:
        rows = _rows(
            conn,
            "SELECT 1 AS present FROM information_schema.tables "
            "WHERE table_schema = 'public' AND table_name = %s",
            (table_name,),
        )
    return bool(rows)


def _chunks(values: list[str], size: int = 500) -> Iterable[list[str]]:
    for start in range(0, len(values), size):
        yield values[start:start + size]


def _normalise_signal(row: dict, source: str) -> dict:
    signal = {key: row.get(key) for key in SIGNAL_COLUMNS}
    signal["entry_date"] = _iso_date(signal["entry_date"])
    signal["trade_date"] = _iso_date(signal["trade_date"])
    signal["theme_asof"] = _iso_date(signal["theme_asof"])
    signal["created_at"] = _timestamp(signal["created_at"])
    signal["reviewed_at"] = _timestamp(signal["reviewed_at"])
    signal["support_key"] = signal["support_key"] or ""
    for key in ("trigger_price", "invalidation_price"):
        signal[key] = _number(signal[key])
    signal["signal_source"] = source
    return signal


def _fallback_signals(row: dict) -> list[dict]:
    payload = row.get("signals")
    if isinstance(payload, str):
        try:
            payload = json.loads(payload)
        except (TypeError, ValueError):
            return []
    if isinstance(payload, dict):
        payload = [payload]
    if not isinstance(payload, list):
        return []

    out = []
    for item in payload:
        if not isinstance(item, dict) or not item.get("type"):
            continue
        raw = {
            "ts_code": row.get("ts_code"),
            "entry_date": row.get("entry_date"),
            "trade_date": row.get("trade_date"),
            "signal_type": item.get("type"),
            "support_key": item.get("support_key", item.get("support")),
            "trigger_price": item.get("trigger_price"),
            "invalidation_price": item.get("invalidation_price"),
            "fact": item.get("fact"),
            "setup_id": item.get("setup_id"),
            "formal_eligible": item.get("formal_eligible"),
            "shadow_eligible": item.get("shadow_eligible", 0),
            "policy_status": item.get("policy_status"),
            "quality": item.get("quality"),
            "recommendation_status": item.get("recommendation_status", "unrecorded"),
            "review_reason": item.get("review_reason"),
            "theme_id": item.get("theme_id"),
            "theme_state": item.get("theme_state"),
            "theme_asof": item.get("theme_asof"),
            "theme_stale_days": item.get("theme_stale_days"),
            "created_at": item.get("created_at", row.get("created_at")),
            "reviewed_at": item.get("reviewed_at"),
        }
        out.append(_normalise_signal(raw, "pool_daily"))
    return out


def load_signals(conn: Any, asof: str) -> tuple[str, list[dict]]:
    """Load pool_signal when the table exists; only otherwise use pool_daily."""
    ph = _placeholder(conn)
    if _table_exists(conn, "pool_signal"):
        rows = _rows(
            conn,
            f"SELECT {', '.join(SIGNAL_COLUMNS)} FROM pool_signal "
            f"WHERE trade_date <= {ph} ORDER BY trade_date, ts_code, entry_date, signal_type, support_key",
            (asof,),
        )
        return "pool_signal", [_normalise_signal(row, "pool_signal") for row in rows]
    if not _table_exists(conn, "pool_daily"):
        return "none", []
    rows = _rows(
        conn,
        "SELECT ts_code, entry_date, trade_date, signals, created_at FROM pool_daily "
        f"WHERE trade_date <= {ph} ORDER BY trade_date, ts_code, entry_date",
        (asof,),
    )
    return "pool_daily", [signal for row in rows for signal in _fallback_signals(row)]


def filter_signals(signals: Iterable[dict], scope: str = "raw",
                   signal_type: Optional[str] = None) -> list[dict]:
    if scope not in SCOPES:
        raise ValueError(f"scope must be one of {SCOPES}")
    if signal_type is not None and signal_type not in SIGNAL_TYPES:
        raise ValueError(f"signal_type must be one of {SIGNAL_TYPES}")
    out = []
    for signal in signals:
        if signal_type is not None and signal.get("signal_type") != signal_type:
            continue
        if scope == "recommended" and signal.get("recommendation_status") != "recommended":
            continue
        if scope == "shadow" and not _one(signal.get("shadow_eligible")):
            continue
        out.append(signal)
    return out


def _member_names(conn: Any) -> dict[tuple[str, str], Optional[str]]:
    if not _table_exists(conn, "pool_member"):
        return {}
    rows = _rows(conn, "SELECT ts_code, entry_date, name FROM pool_member")
    return {(row["ts_code"], _iso_date(row["entry_date"])): row.get("name") for row in rows}


def _load_market_data(conn: Any, codes: list[str], start: str, asof: str) -> tuple[dict, dict, dict]:
    bars: dict[str, list[dict]] = defaultdict(list)
    factors: dict[str, dict[str, Any]] = defaultdict(dict)
    benchmark: dict[str, Any] = {}
    ph = _placeholder(conn)

    if _table_exists(conn, "stock_daily"):
        for chunk in _chunks(codes):
            marks = ", ".join([ph] * len(chunk))
            rows = _rows(
                conn,
                "SELECT ts_code, trade_date, open, high, low, close FROM stock_daily "
                f"WHERE ts_code IN ({marks}) AND trade_date >= {ph} AND trade_date <= {ph} "
                "ORDER BY ts_code, trade_date",
                tuple(chunk) + (start, asof),
            )
            for row in rows:
                row["trade_date"] = _iso_date(row["trade_date"])
                bars[row["ts_code"]].append(row)

    if _table_exists(conn, "stock_adj_factor"):
        for chunk in _chunks(codes):
            marks = ", ".join([ph] * len(chunk))
            rows = _rows(
                conn,
                "SELECT ts_code, trade_date, adj_factor FROM stock_adj_factor "
                f"WHERE ts_code IN ({marks}) AND trade_date >= {ph} AND trade_date <= {ph}",
                tuple(chunk) + (start, asof),
            )
            for row in rows:
                factors[row["ts_code"]][_iso_date(row["trade_date"])] = row["adj_factor"]

    if _table_exists(conn, "stock_index_daily"):
        rows = _rows(
            conn,
            "SELECT trade_date, close FROM stock_index_daily "
            f"WHERE ts_code = {ph} AND trade_date >= {ph} AND trade_date <= {ph}",
            (BENCHMARK_CODE, start, asof),
        )
        benchmark = {_iso_date(row["trade_date"]): row["close"] for row in rows}
    return bars, factors, benchmark


def _detail(signal: dict, name: Optional[str]) -> dict:
    return dict(signal, name=name)


def evaluate_signal(signal: dict, name: Optional[str], bars: dict,
                    factors: dict, benchmark: dict) -> tuple[str, dict]:
    """Return (mature|pending|excluded, detail) without using future asof rows."""
    code = signal["ts_code"]
    signal_date = signal["trade_date"]
    stock_rows = bars.get(code, [])
    by_date = {row["trade_date"]: row for row in stock_rows}
    base = by_date.get(signal_date)
    if base is None:
        return "excluded", dict(_detail(signal, name), reason="missing_signal_daily")

    signal_close = _positive(base.get("close"))
    if signal_close is None:
        return "excluded", dict(_detail(signal, name), reason="invalid_signal_close")
    signal_factor = _positive(factors.get(code, {}).get(signal_date))
    if signal_factor is None:
        return "excluded", dict(_detail(signal, name), reason="missing_signal_adj_factor")

    # Actual stock sessions are selected before applying the factor inner join.
    # Thus a missing factor invalidates the sample instead of shifting T1-T3.
    future = [row for row in stock_rows if row["trade_date"] > signal_date][:3]
    required = [base] + future
    missing_factors = [row["trade_date"] for row in required
                       if _positive(factors.get(code, {}).get(row["trade_date"])) is None]
    if missing_factors:
        return "excluded", dict(_detail(signal, name), reason="missing_adj_factor",
                                missing_factor_dates=missing_factors)
    invalid_prices = [row["trade_date"] for row in required
                      if any(_positive(row.get(field)) is None for field in ("open", "high", "low", "close"))]
    if invalid_prices:
        return "excluded", dict(_detail(signal, name), reason="invalid_ohlc",
                                invalid_price_dates=invalid_prices)

    if len(future) < 3:
        return "pending", dict(
            _detail(signal, name), signal_close=signal_close,
            available_days=len(future),
            available_trade_dates=[row["trade_date"] for row in future],
            reason="fewer_than_three_stock_trading_days",
        )

    def adjusted(row: dict, field: str) -> float:
        factor = _positive(factors[code][row["trade_date"]])
        return float(row[field]) * factor / signal_factor

    closes = [adjusted(row, "close") for row in future]
    highs = [adjusted(row, "high") for row in future]
    lows = [adjusted(row, "low") for row in future]
    t1_open = adjusted(future[0], "open")
    returns = [close / signal_close - 1 for close in closes]
    stock_t3_return = returns[2]

    benchmark_start = _positive(benchmark.get(signal_date))
    benchmark_end = _positive(benchmark.get(future[2]["trade_date"]))
    if benchmark_start is not None and benchmark_end is not None:
        benchmark_return = benchmark_end / benchmark_start - 1
        excess_return = stock_t3_return - benchmark_return
    else:
        benchmark_return = None
        excess_return = None

    return "mature", dict(
        _detail(signal, name),
        signal_close=signal_close,
        t1_date=future[0]["trade_date"],
        t2_date=future[1]["trade_date"],
        t3_date=future[2]["trade_date"],
        close_to_t1_return=returns[0],
        close_to_t2_return=returns[1],
        close_to_t3_return=stock_t3_return,
        open_t1_to_t3_return=closes[2] / t1_open - 1,
        mfe_3d=max(highs) / signal_close - 1,
        mae_3d=min(lows) / signal_close - 1,
        benchmark_t3_return=benchmark_return,
        excess_t3_return=excess_return,
    )


def _mean(values: Iterable[Optional[float]]) -> Optional[float]:
    valid = [value for value in values if value is not None]
    return sum(valid) / len(valid) if valid else None


def _win_rate(values: Iterable[Optional[float]]) -> Optional[float]:
    valid = [value for value in values if value is not None]
    return sum(value > 0 for value in valid) / len(valid) if valid else None


def summarize(selected: list[dict], mature: list[dict], pending: list[dict],
              excluded: list[dict]) -> dict:
    episodes = {(row["ts_code"], row["entry_date"]) for row in selected}
    mature_episodes = {(row["ts_code"], row["entry_date"]) for row in mature}
    mean_returns = {key: _mean(row.get(key) for row in mature) for key in RETURN_KEYS}
    win_rates = {key: _win_rate(row.get(key) for row in mature) for key in RETURN_KEYS}
    return {
        "sample_count": len(selected),
        "episode_count": len(episodes),
        "mature_count": len(mature),
        "mature_episode_count": len(mature_episodes),
        "pending_count": len(pending),
        "excluded_count": len(excluded),
        "mean_returns": mean_returns,
        "win_rates": win_rates,
        "win_rate": win_rates["close_to_t3_return"],
        "excess_win_rate": win_rates["excess_t3_return"],
        "excess_sample_count": sum(row.get("excess_t3_return") is not None for row in mature),
        "mean_benchmark_t3_return": _mean(row.get("benchmark_t3_return") for row in mature),
        "mean_mfe_3d": _mean(row.get("mfe_3d") for row in mature),
        "mean_mae_3d": _mean(row.get("mae_3d") for row in mature),
    }


def build_promotion_gate(mature: list[dict]) -> dict:
    """Expose readiness facts only; this function never promotes a signal."""
    gate = {
        "min_mature": GATE_MIN_MATURE,
        "min_episodes": GATE_MIN_EPISODES,
    }
    for signal_type in GATE_TYPES:
        rows = [row for row in mature if row.get("signal_type") == signal_type]
        episodes = {(row["ts_code"], row["entry_date"]) for row in rows}
        mature_count = len(rows)
        episode_count = len(episodes)
        gate[signal_type] = {
            "mature_count": mature_count,
            "mature_episode_count": episode_count,
            "ready": mature_count >= GATE_MIN_MATURE and episode_count >= GATE_MIN_EPISODES,
        }
    return gate


def _round_numbers(value: Any) -> Any:
    if isinstance(value, bool) or value is None or isinstance(value, int):
        return value
    if isinstance(value, (float, Decimal)):
        number = float(value)
        if not math.isfinite(number):
            return None
        rounded = round(number, 4)
        return 0.0 if rounded == 0 else rounded
    if isinstance(value, dict):
        return {key: _round_numbers(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_round_numbers(item) for item in value]
    return value


def empty_stats() -> dict:
    return summarize([], [], [], [])


def run_backtest(conn: Any, asof: Optional[str] = None, scope: str = "raw",
                 signal_type: Optional[str] = None) -> dict:
    if scope not in SCOPES:
        raise ValueError(f"scope must be one of {SCOPES}")
    if signal_type is not None and signal_type not in SIGNAL_TYPES:
        raise ValueError(f"signal_type must be one of {SIGNAL_TYPES}")
    if asof is not None:
        asof = _iso_date(asof)
        date.fromisoformat(asof)
    elif _table_exists(conn, "stock_daily"):
        latest = _rows(conn, "SELECT MAX(trade_date) AS asof FROM stock_daily")
        asof = _iso_date(latest[0]["asof"]) if latest else None

    source = "none"
    signals: list[dict] = []
    if asof is not None:
        source, loaded = load_signals(conn, asof)
        signals = filter_signals(loaded, scope, signal_type)

    names = _member_names(conn) if signals else {}
    mature: list[dict] = []
    pending: list[dict] = []
    excluded: list[dict] = []
    if signals:
        start = min(row["trade_date"] for row in signals)
        codes = sorted({row["ts_code"] for row in signals})
        bars, factors, benchmark = _load_market_data(conn, codes, start, asof)
        destinations = {"mature": mature, "pending": pending, "excluded": excluded}
        for signal in signals:
            status, detail = evaluate_signal(
                signal,
                names.get((signal["ts_code"], signal["entry_date"])),
                bars,
                factors,
                benchmark,
            )
            destinations[status].append(detail)

    by_type = {}
    for key in sorted({row.get("signal_type") for row in signals}):
        selected = [row for row in signals if row.get("signal_type") == key]
        by_type[key] = summarize(
            selected,
            [row for row in mature if row.get("signal_type") == key],
            [row for row in pending if row.get("signal_type") == key],
            [row for row in excluded if row.get("signal_type") == key],
        )

    by_support = {}
    for key in sorted({row.get("support_key") for row in signals}, key=lambda item: str(item)):
        selected = [row for row in signals if row.get("support_key") == key]
        by_support["null" if key is None else str(key)] = summarize(
            selected,
            [row for row in mature if row.get("support_key") == key],
            [row for row in pending if row.get("support_key") == key],
            [row for row in excluded if row.get("support_key") == key],
        )

    payload = {
        "asof": asof,
        "scope": scope,
        "signal_type": signal_type,
        "signal_source": source,
        "benchmark": BENCHMARK_CODE,
        "methodology": {
            "horizon": "T1/T2/T3 are the first three stock_daily sessions after the signal date, capped by asof",
            "price_adjustment": "OHLC * adj_factor / signal_day_adj_factor; every required day must have a factor",
            "return_unit": "decimal ratio; 0.01 means 1 percent",
            "primary_win_rate": "share of mature close_to_t3_return values strictly greater than zero",
            "excess": "excess_t3_return = close_to_t3_return - CSI1000 close return over the same dates",
            "maturity": "only complete three-session samples enter means and win rates; pending and excluded do not",
            "episode": "unique (ts_code, entry_date)",
            "support_group": "the empty string denotes no support_key",
            "promotion_gate": "ready is only the fact that both mature count and independent episode count are at least 20",
        },
        "summary": summarize(signals, mature, pending, excluded),
        "by_signal_type": by_type,
        "by_support_key": by_support,
        "mature": mature,
        "pending": pending,
        "excluded": excluded,
        "promotion_gate": build_promotion_gate(mature),
    }
    return _round_numbers(payload)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--asof", help="cutoff date YYYY-MM-DD; default stock_daily.max(trade_date)")
    parser.add_argument("--scope", choices=SCOPES, default="raw")
    parser.add_argument("--type", dest="signal_type", choices=SIGNAL_TYPES)
    parser.add_argument("--output", help="also write the JSON payload to this path")
    args = parser.parse_args()
    if args.asof:
        date.fromisoformat(args.asof)

    with get_connection() as conn:
        payload = run_backtest(conn, args.asof, args.scope, args.signal_type)
    text = json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
    if args.output:
        output = Path(args.output)
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(text, encoding="utf-8")
    sys.stdout.write(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

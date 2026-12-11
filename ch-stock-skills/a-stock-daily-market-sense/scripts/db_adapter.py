"""
Stock data adapter for a-stock-daily-market-sense.

Replaces parquet file I/O with unified DB access (SQLite or PostgreSQL).
Provides the same *shape* of data (pandas DataFrame) so market_panel.py
needs minimal changes.

Environment:
    ALPHA_DB_BACKEND=sqlite|postgresql
    ALPHA_PG_URL=postgresql://...
"""

from __future__ import annotations

import math
import re
import threading
import sys

import numpy as np
from pathlib import Path
from typing import Any, Optional

try:
    import pandas as pd
except ImportError:
    pd = None

_SCRIPT_DIR = Path(__file__).resolve().parent
_BUNDLED_SHARED = _SCRIPT_DIR / "_shared"
_DEV_SHARED = _SCRIPT_DIR.parents[2] / "shared" / "data"
sys.path.insert(0, str(_BUNDLED_SHARED if _BUNDLED_SHARED.exists() else _DEV_SHARED))
from db_core import (
    BACKEND,
    Backend,
    adapt_sql,
    get_connection,
    placeholder,
    close_pool,
)

DATE_COLUMNS = {"trade_date", "cal_date", "list_date", "date", "margin_data_date"}


# ---------------------------------------------------------------------------
# Table mapping: endpoint name → DB table name
# ---------------------------------------------------------------------------
ENDPOINT_TABLE = {
    "daily": "stock_daily",
    "daily_basic": "stock_daily_basic",
    "index_daily": "stock_index_daily",
    "index_dailybasic": "stock_index_daily_basic",
    "trade_cal": "stock_trade_cal",
    "stock_basic": "stock_basic",
    "margin": "stock_margin",
    "adj_factor": "stock_adj_factor",
}

# 按 ts_code 键控读写的数据集端点（read/write_dataset 的 key 参数生效）。
_KEYED_DATASET_ENDPOINTS = ("index_daily", "index_dailybasic")


# ---------------------------------------------------------------------------
# Frame-level I/O (replaces read/write_cached_frame)
# ---------------------------------------------------------------------------
def read_frame(
    endpoint: str,
    trade_date: str,
    fields: Optional[str] = None,
) -> Optional["pd.DataFrame"]:
    """Read a single trade-date frame from the DB."""
    if pd is None:
        raise RuntimeError("pandas is required")

    table = ENDPOINT_TABLE.get(endpoint)
    if table is None:
        raise ValueError(f"Unknown endpoint: {endpoint}")

    select_fields = fields or "*"
    ph = placeholder()
    sql = f"SELECT {select_fields} FROM {table} WHERE trade_date = {ph}"

    if BACKEND == Backend.SQLITE:
        # SQLite path: read from local parquet fallback (not implemented)
        return None

    with get_connection() as conn:
        df = pd.read_sql(sql, conn, params=(trade_date,))
        if df.empty:
            return None
        df = _normalize_date_columns(df, inplace=True)
        # Validate field presence
        if fields:
            missing = [f for f in _split_fields(fields) if f not in df.columns]
            if missing:
                print(f"[warn] DB frame missing fields: {','.join(missing)}", file=sys.stderr)
                return None
        return df


def write_frame(
    endpoint: str,
    trade_date: str,
    df: "pd.DataFrame",
) -> None:
    """Write a single trade-date frame to the DB (upsert)."""
    if pd is None or df is None or df.empty:
        return

    table = ENDPOINT_TABLE.get(endpoint)
    if table is None:
        raise ValueError(f"Unknown endpoint: {endpoint}")

    if BACKEND == Backend.SQLITE:
        # SQLite path not supported (parquet removed)
        return

    with get_connection() as conn, conn.cursor() as cur:
        _upsert(cur, table, df)


# ---------------------------------------------------------------------------
# Dataset-level I/O (replaces read/write_cached_dataset)
# ---------------------------------------------------------------------------
def read_dataset(
    endpoint: str,
    key: str,
    fields: Optional[str] = None,
    date_column: Optional[str] = None,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
) -> Optional["pd.DataFrame"]:
    """Read a dataset (e.g. trade_cal, stock_basic) or date-range frame."""
    if pd is None:
        raise RuntimeError("pandas is required")

    table = ENDPOINT_TABLE.get(endpoint)
    if table is None:
        raise ValueError(f"Unknown endpoint: {endpoint}")

    select_fields = fields or "*"
    conditions: list[str] = []
    params: list[Any] = []

    if date_column and start_date and end_date:
        conditions.append(f"{date_column} BETWEEN %s AND %s")
        params.extend([start_date, end_date])
    if endpoint in _KEYED_DATASET_ENDPOINTS and key:
        conditions.append("ts_code = %s")
        params.append(key)

    where_clause = " AND ".join(conditions) if conditions else "1=1"
    sql = f"SELECT {select_fields} FROM {table} WHERE {where_clause}"

    if BACKEND == Backend.SQLITE:
        return None

    with get_connection() as conn:
        df = pd.read_sql(sql, conn, params=params)
        if df.empty:
            return None
        df = _normalize_date_columns(df, inplace=True)
        if fields:
            missing = [f for f in _split_fields(fields) if f not in df.columns]
            if missing:
                print(f"[warn] DB dataset missing fields: {','.join(missing)}", file=sys.stderr)
                return None
        return df


def write_dataset(
    endpoint: str,
    key: str,
    df: "pd.DataFrame",
) -> None:
    """Update the supplied primary keys in a cached dataset."""
    if endpoint in _KEYED_DATASET_ENDPOINTS and not key:
        raise ValueError(f"{endpoint} requires a cache key")
    write_frame(endpoint, key, df)


_PRIMARY_KEYS = {
    **{table: ("ts_code", "trade_date") for table in ENDPOINT_TABLE.values()},
    "stock_trade_cal": ("cal_date",),
    "stock_basic": ("ts_code",),
    "stock_margin": ("trade_date", "exchange_id"),
    "market_history": ("date",),
}
_IDENTIFIER = re.compile(r"[a-z_][a-z0-9_]*")
_history_schema_ready = False
_schema_lock = threading.Lock()


def _null_out_non_finite(records: list) -> list:
    def sanitize(value):
        if pd.isna(value) or isinstance(value, str) and not value.strip():
            return None
        if isinstance(value, (float, np.floating)) and not math.isfinite(value):
            return None
        return value.item() if isinstance(value, np.generic) else value

    return [tuple(sanitize(value) for value in row) for row in records]


def _upsert(cur, table, df):
    from psycopg2.extras import execute_values

    keys = _PRIMARY_KEYS[table]
    if not all(_IDENTIFIER.fullmatch(col) for col in df.columns):
        raise ValueError("Invalid database column")
    date_keys = DATE_COLUMNS.intersection(keys)
    if date_keys:
        df = df.assign(**{col: _normalize_date_series(df[col]) for col in date_keys})
    df = df.drop_duplicates(subset=list(keys), keep="last")
    updates = [f"{col}=EXCLUDED.{col}" for col in df.columns if col not in keys]
    action = "DO UPDATE SET " + ", ".join(updates) if updates else "DO NOTHING"
    sql = (f"INSERT INTO {table} ({','.join(df.columns)}) VALUES %s "
           f"ON CONFLICT ({', '.join(keys)}) {action}")
    execute_values(cur, sql, _null_out_non_finite(df.itertuples(index=False, name=None)), page_size=1000)


def read_market_history() -> Optional["pd.DataFrame"]:
    """Read market_history table as DataFrame."""
    if pd is None:
        raise RuntimeError("pandas is required")

    if BACKEND == Backend.SQLITE:
        return None

    with get_connection() as conn:
        return _normalize_date_columns(pd.read_sql("SELECT * FROM market_history ORDER BY date", conn), inplace=True)


def write_market_history(df: "pd.DataFrame") -> None:
    global _history_schema_ready
    if df is None or df.empty or BACKEND == Backend.SQLITE:
        return
    if not _history_schema_ready:
        with _schema_lock:
            if not _history_schema_ready:
                with get_connection() as conn, conn.cursor() as cur:
                    cur.execute("SELECT column_name FROM information_schema.columns "
                                "WHERE table_schema=current_schema() AND table_name='market_history'")
                    present = {row[0] for row in cur.fetchall()}
                    for name, typ in (("margin_data_date", "DATE"), ("margin_balance", "DECIMAL(18,4)"),
                                      ("circ_mv_total", "DECIMAL(20,4)")):
                        if name not in present:
                            cur.execute(f"ALTER TABLE market_history ADD COLUMN IF NOT EXISTS {name} {typ}")
                _history_schema_ready = True
    with get_connection() as conn, conn.cursor() as cur:
        _upsert(cur, "market_history", df)


def get_date_range(
    table: str,
    date_column: str = "trade_date",
) -> tuple[Optional[str], Optional[str]]:
    """Return (min_date, max_date) for a table."""
    if table not in _PRIMARY_KEYS or not _IDENTIFIER.fullmatch(date_column):
        raise ValueError("Invalid date range identifier")
    if BACKEND == Backend.SQLITE:
        return None, None

    with get_connection() as conn, conn.cursor() as cur:
        cur.execute(f"SELECT MIN({date_column}), MAX({date_column}) FROM {table}")
        row = cur.fetchone()
        return tuple(_normalize_date_series(pd.Series(row))) if row else (None, None)


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------
def _split_fields(fields: str) -> list[str]:
    return [f.strip() for f in fields.split(",") if f.strip()]


def _normalize_date_series(series: "pd.Series") -> "pd.Series":
    """Vectorised date normalisation to YYYYMMDD strings.

    Semantics per value: None/NaN/"" unchanged, 8-digit strings pass through,
    parseable dates become YYYYMMDD, unparseable strings stay as-is.
    """
    codes, unique = pd.factorize(series)
    def normalize(value):
        text = str(value).strip()
        if not text:
            return value
        if len(text) == 8 and text.isdigit():
            return text
        parsed = pd.to_datetime(text, errors="coerce")
        return text if pd.isna(parsed) else parsed.strftime("%Y%m%d")

    result = series.astype(object).copy()
    valid = codes >= 0
    result.iloc[valid] = np.array([normalize(v) for v in unique], dtype=object)[codes[valid]]
    return result


def _normalize_date_columns(df: "pd.DataFrame", inplace: bool = False) -> "pd.DataFrame":
    if df is None or df.empty:
        return df
    out = df if inplace else df.copy()
    for column in DATE_COLUMNS.intersection(out.columns):
        out[column] = _normalize_date_series(out[column])
    return out

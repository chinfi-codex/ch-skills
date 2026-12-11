# -*- coding: utf-8 -*-
"""前向相对收益度量层（skill 本地公共能力）。

这是回测引擎（factor_backtest.py）使用的度量原子：规模/板块匹配基准、
后复权前向收益与 6 格相对收益。

为什么放 skill 本地 scripts/ 而不是 _shared/：`matched_benchmark` 编码了
「板块→基准、主板内按市值档」这类**领域判断**，按本仓库 shared-vs-skill 边界
原则（通用能力放 _shared、领域判断留 skill），它属于 skill 域。DB 连接仍走
_shared/db_core。

口径（与 references/methodology/factor_mining.md §二 一致）：
  - 信号日 T：个股入选当天。
  - 进场 T+1 开盘 / T+1 尾盘；持有到 T+3 / T+5 / T+10 收盘 → 6 格。
  - 价格后复权（adj_factor），相对收益 = 个股收益 − 匹配基准同窗口收益。
  - 沪深300 另作宽基对照列（relo_k_w / relc_k_w）。
"""
from __future__ import annotations

import math
import sys
import warnings
from pathlib import Path
from typing import Any, Dict, List, Optional

import numpy as np
import pandas as pd

warnings.filterwarnings("ignore", message="pandas only supports SQLAlchemy")

HERE = Path(__file__).resolve().parent
_BUNDLED_SHARED = HERE / "_shared"
_DEV_SHARED = HERE.parents[2] / "shared" / "data"
sys.path.insert(0, str(_BUNDLED_SHARED if _BUNDLED_SHARED.exists() else _DEV_SHARED))

from db_core import get_connection, placeholder, table_exists  # noqa: E402

# 规模/板块匹配基准（用户决策：先按板块、主板内再按市值档）。沪深300 另作宽基对照。
WIDE_BASE = "sh.000300"  # 沪深300，宽基对照列
BENCHMARK_CODES = ["000688.SH", "399006.SZ", "sh.000300", "sh.000905", "sh.000852"]
HORIZONS = [3, 5, 10]


def matched_benchmark(ts_code: str, total_mv_wan: Optional[float]) -> str:
    """逐观测按板块 + 市值档分配基准代码。"""
    prefix = str(ts_code)[:3]
    if prefix in ("688", "689"):
        return "000688.SH"  # 科创50
    if prefix in ("300", "301"):
        return "399006.SZ"  # 创业板指
    mv_yi = (total_mv_wan or 0) / 1e4
    if mv_yi >= 300:
        return "sh.000300"  # 沪深300
    if mv_yi >= 80:
        return "sh.000905"  # 中证500
    return "sh.000852"      # 中证1000


def board_of(ts_code: str) -> str:
    p = str(ts_code)[:3]
    if p in ("688", "689"):
        return "科创板"
    if p in ("300", "301"):
        return "创业板"
    if str(ts_code).endswith(".BJ") or p.startswith(("8", "4", "920")):
        return "北交所"
    if p in ("600", "601", "603", "605"):
        return "沪主板"
    return "深主板"


def _f(x: Any) -> Optional[float]:
    try:
        v = float(x)
        return v if np.isfinite(v) else None
    except (TypeError, ValueError):
        return None


def _r(x: Any, n: int = 2) -> Optional[float]:
    v = _f(x)
    return round(v, n) if v is not None else None


def _ymd(s: "pd.Series") -> "pd.Series":
    """统一交易日为 YYYYMMDD 字符串。

    DB 的 trade_date 是 DATE 列，原生读出是日期对象/带横杠字符串；而生产函数
    （月线解析用 format='%Y%m%d'）、Tushare API 都要 YYYYMMDD。所有 DB 读取后必须
    过这一层，否则月线趋势过滤会整列判 None。
    """
    return pd.to_datetime(s).dt.strftime("%Y%m%d")


# ----------------------------------------------------------------------------
# 数据加载（价格 / 复权因子 / 指数 / 日历）
# ----------------------------------------------------------------------------
def load_calendar() -> List[str]:
    with get_connection() as conn:
        if table_exists(conn, "stock_trade_cal"):
            df = pd.read_sql(
                "SELECT cal_date AS trade_date FROM stock_trade_cal WHERE is_open = 1 "
                "AND cal_date BETWEEN (SELECT MIN(trade_date) FROM stock_daily) "
                "AND (SELECT MAX(trade_date) FROM stock_daily) ORDER BY cal_date", conn)
            if not df.empty:
                return _ymd(df["trade_date"]).tolist()
        df = pd.read_sql("SELECT DISTINCT trade_date FROM stock_daily ORDER BY trade_date", conn)
    return _ymd(df["trade_date"]).tolist()


def _load(table, fields, codes, start_date, end_date, cols):
    columns = list(fields if cols is None else cols)
    if not columns or set(columns) - set(fields):
        raise ValueError(f"Invalid columns for {table}: {columns}")
    if codes is not None and not len(codes):
        return pd.DataFrame({c: pd.Series(dtype="object" if c in ("ts_code", "trade_date")
                                          else "float64") for c in columns})
    ph = placeholder()
    where, params = [], []
    if codes is not None:
        where.append("ts_code IN (" + ", ".join([ph] * len(codes)) + ")")
        params.extend(codes)
    for op, bound in ((">=", start_date), ("<=", end_date)):
        if bound is not None:
            where.append(f"trade_date {op} {ph}")
            params.append(bound)
    sql = f"SELECT {', '.join(columns)} FROM {table}"
    if where:
        sql += " WHERE " + " AND ".join(where)
    with get_connection() as conn:
        df = pd.read_sql(sql, conn, params=params)
    if "trade_date" in df:
        df["trade_date"] = _ymd(df["trade_date"])
    return df


def load_daily(ts_codes=None, start_date=None, end_date=None, cols=None):
    fields = "ts_code trade_date open high low close pre_close pct_chg vol amount".split()
    return _load("stock_daily", fields, ts_codes, start_date, end_date, cols)


def load_adj(ts_codes, start_date=None, end_date=None, cols=None):
    return _load("stock_adj_factor", ["ts_code", "trade_date", "adj_factor"], ts_codes, start_date, end_date, cols)


def load_index(codes, start_date=None, end_date=None, cols=None):
    return _load("stock_index_daily", ["ts_code", "trade_date", "open", "close"], codes, start_date, end_date, cols)


def _pos(value):
    if isinstance(value, (bool, np.bool_)):
        return False
    return isinstance(value, (int, float, np.number)) and math.isfinite(float(value)) and value > 0


# ----------------------------------------------------------------------------
# 6 格前向相对收益（匹配基准 + 宽基对照）
# ----------------------------------------------------------------------------
def compute_forward_returns(sig_df: pd.DataFrame, calendar: List[str], px: Optional[pd.DataFrame] = None) -> pd.DataFrame:
    """对每个 (个股, 信号日 T) 算 6 格前向收益，并入相对匹配基准/宽基对照。

    入参 sig_df 至少含 ts_code、signal_date；若含 total_mv_100m_yuan 则用于匹配基准，
    否则按缺省（市值未知）落入小盘基准。返回原 df + 各格列：
      ro_k/rc_k（绝对，open/close 进场）、relo_k/relc_k（相对匹配基准）、
      relo_k_w/relc_k_w（相对沪深300 宽基）、t1_gap、benchmark、board。
    """
    if sig_df.empty:
        return sig_df
    codes = sorted(sig_df["ts_code"].unique().tolist())
    cal_idx = {d: i for i, d in enumerate(calendar)}
    positions = [cal_idx[d] for d in sig_df["signal_date"].unique()
                 if d in cal_idx and cal_idx[d] + 1 < len(calendar)]
    if not positions:
        return sig_df.copy()
    start = calendar[min(positions) + 1]
    end = calendar[min(max(positions) + max(HORIZONS), len(calendar) - 1)]
    if px is None:
        px = load_daily(codes, start, end, ["ts_code", "trade_date", "open", "close", "pre_close"])
    price_cols = ["ts_code", "trade_date", "open", "close", "pre_close"]
    px = px.loc[:, price_cols + (["adj_factor"] if "adj_factor" in px else [])]
    if "adj_factor" not in px:
        px = px.merge(load_adj(codes, start, end), on=["ts_code", "trade_date"], how="left")
    px = px.sort_values(["ts_code", "trade_date"])
    px["adj_factor"] = pd.to_numeric(px["adj_factor"], errors="coerce")
    px["adj_factor"] = px.groupby("ts_code")["adj_factor"].ffill()
    px = px.loc[px["trade_date"].between(start, end)].copy()
    for col in ("open", "close", "pre_close"):
        px[col] = pd.to_numeric(px[col], errors="coerce")
    px["adj_open"] = px["open"] * px["adj_factor"]
    px["adj_close"] = px["close"] * px["adj_factor"]

    idx = load_index(BENCHMARK_CODES, start, end)
    for col in ("open", "close"):
        idx[col] = pd.to_numeric(idx[col], errors="coerce")
    indices = {(r.ts_code, r.trade_date): r for r in idx.itertuples(index=False)}
    prices = {(r.ts_code, r.trade_date): r for r in px.itertuples(index=False)}

    def offset(d: str, k: int) -> Optional[str]:
        i = cal_idx.get(d)
        if i is None or i + k >= len(calendar):
            return None
        return calendar[i + k]

    def idx_ret(code: str, d_from: str, d_to: str, use_open: bool) -> Optional[float]:
        entry = indices.get((code, d_from))
        base = getattr(entry, "open" if use_open else "close", None)
        end = getattr(indices.get((code, d_to)), "close", None)
        if _pos(base) and _pos(end):
            return (end / base - 1.0) * 100.0
        return None

    rows = []
    for r in sig_df.itertuples():
        tc, T = r.ts_code, r.signal_date
        t1 = offset(T, 1)
        rec: Dict[str, Any] = {"ts_code": tc, "signal_date": T}
        if t1 is None:
            rows.append(rec)
            continue
        entry = prices.get((tc, t1))
        rec["t1_date"] = t1
        if entry is None:
            rows.append(rec)
            continue
        e_open, e_close, pc1, ro1 = entry.adj_open, entry.adj_close, entry.pre_close, entry.open
        rec["t1_gap"] = (ro1 / pc1 - 1.0) * 100.0 if _pos(ro1) and _pos(pc1) else None
        rec["t1_open"] = e_open if _pos(e_open) else None
        rec["t1_close"] = e_close if _pos(e_close) else None
        total_mv_wan = getattr(r, "total_mv_100m_yuan", None)
        total_mv_wan = total_mv_wan * 1e4 if total_mv_wan else None
        bench = getattr(r, "benchmark", None) or matched_benchmark(tc, total_mv_wan)
        rec["benchmark"] = bench
        rec["board"] = board_of(tc)
        for k in HORIZONS:
            tk = offset(T, k)
            rec[f"t{k}_date"] = tk
            xc = getattr(prices.get((tc, tk)), "adj_close", None)
            if not _pos(xc):
                continue
            rec[f"t{k}_close"] = _f(xc)
            ro = (xc / e_open - 1.0) * 100.0 if _pos(e_open) else None
            rc = (xc / e_close - 1.0) * 100.0 if _pos(e_close) else None
            rec[f"ro_{k}"] = ro
            rec[f"rc_{k}"] = rc
            bo = idx_ret(bench, t1, tk, True)
            bc = idx_ret(bench, t1, tk, False)
            rec[f"relo_{k}"] = (ro - bo) if ro is not None and bo is not None else None
            rec[f"relc_{k}"] = (rc - bc) if rc is not None and bc is not None else None
            wo = idx_ret(WIDE_BASE, t1, tk, True)
            wc = idx_ret(WIDE_BASE, t1, tk, False)
            rec[f"relo_{k}_w"] = (ro - wo) if ro is not None and wo is not None else None
            rec[f"relc_{k}_w"] = (rc - wc) if rc is not None and wc is not None else None
        rows.append(rec)

    fwd = pd.DataFrame(rows, index=sig_df.index).drop(columns=["ts_code", "signal_date"])
    fwd = fwd.rename(columns={col: col + "_fwd" for col in fwd if col in sig_df})
    return pd.concat([sig_df, fwd], axis=1)

#!/usr/bin/env python3
"""把 market_history 往前补齐，并把融资列统一到 Tushare 的 T-1 口径。

**为什么需要它。** 两张状态卡的阈值都要 250~500 个交易日的滚动分位才启用，
而 `market_history` 常常只有几个月，阈值只能退回固定水平。另外历史上这张表
换过融资数据源：2026Q2 之前存的是另一个源的**当日**读数（比 Tushare 恒定少
约 14.2 亿），之后才切到 Tushare 的 T-1，同一列里混着三种口径——趋势卡为
"融资是滞后量"设计的相位配平与升档守卫因此作用在了错误的前提上。

本脚本做两件事：

  1. **补历史行**：按 Tushare `daily` 聚合涨跌家数与成交额，涨跌停用 `stk_limit`
     的当日涨跌停价逐股比对收盘价判定（point-in-time，不依赖当前 ST 名单），
     情绪值走 `market_panel.calc_market_sentiment` 同一套公式。默认只补空缺日期，
     已存在的行**不动这些字段**；`--recount` 会连已有行一起重算，用于口径修正后
     回补历史（合并层只在新旧值不同时才落笔，没变的行不会被动到）。
  2. **统一融资列**：所有行（含已存在的）的 `margin_net_buy` 一律重取为
     `margin(前一交易日)` 的 Tushare 值，并把 `margin_data_date` 显式写上；
     同批取数的 `rzye` 合计落 `融资余额` 列（同一 T-1 口径日）。
     顺带把同期 margin 明细写入 `stock_margin`，好让两张卡能算 bp 归一。

未补的字段：`turnover_rate` 需要 `daily_basic` 的市值口径，历史段留空（它只
进情绪表展示，不参与任何状态判定）。`流通市值`（全A流通市值合计，元）同为
daily_basic 口径，默认不补；图表只需近端窗口，用 `--circ-mv-last N` 回填最近
N 个交易日即可（它会喂「融资余额 ÷ 流通市值」副轴）。

接口限速 200 次/分，分日结果缓存在 `--cache-dir`，可断点续跑；把之前跑过的
缓存目录传进来就不会重复取数。

用法：
  python scripts/backfill_market_history.py --start 20200601 --end 20260807 --dry-run
  python scripts/backfill_market_history.py --start 20200601 --end 20260807
  # 分桶口径修正后回补历史（重算已有行的涨跌平/涨跌停/情绪值）
  python scripts/backfill_market_history.py --start 20200601 --end 20260828 --recount
  # 顺带回填最近 130 个交易日的全A流通市值（喂融资余额占比副轴）
  python scripts/backfill_market_history.py --start 20200601 --end 20260828 --circ-mv-last 130
"""

from __future__ import annotations

import argparse
import os
import sys
import tempfile
import threading
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import pandas as pd

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))
_BUNDLED_SHARED = SCRIPT_DIR / "_shared"
_DEV_SHARED = SCRIPT_DIR.parents[2] / "shared" / "data"
sys.path.insert(0, str(_BUNDLED_SHARED if _BUNDLED_SHARED.exists() else _DEV_SHARED))

import market_panel  # noqa: E402
from db_core import BACKEND, Backend, get_connection  # noqa: E402

DEFAULT_CACHE = SCRIPT_DIR.parent / "reports" / ".backfill_cache"
MARGIN_FIELDS = "trade_date,exchange_id,rzye,rzmre,rzche"


class RateLimiter:
    """每端点独立令牌桶：最多 n 次 / 60 秒（接口限速 200/min，留余量）。"""

    def __init__(self, n: int = 170):
        self.n, self.calls, self.lock = n, deque(), threading.Lock()

    def acquire(self) -> None:
        while True:
            with self.lock:
                now = time.monotonic()
                while self.calls and now - self.calls[0] > 60:
                    self.calls.popleft()
                if len(self.calls) < self.n:
                    self.calls.append(now)
                    return
                wait = 60 - (now - self.calls[0]) + 0.05
            time.sleep(wait)


LIMITERS = {
    "daily": RateLimiter(),
    "limit": RateLimiter(),
    # --circ-mv-last 的 daily_basic 分日取数也走 cached_frame -> call
    "daily_basic": RateLimiter(150),
}


def call(endpoint: str, fn, tries: int = 6):
    limiter = LIMITERS.setdefault(endpoint, RateLimiter())
    for i in range(tries):
        limiter.acquire()
        try:
            return fn()
        except Exception:  # noqa: BLE001
            if i == tries - 1:
                raise
            time.sleep(3.0 * (i + 1))
    return None


def cached_frame(cache_dir: Path, kind: str, day: str, fetch) -> pd.DataFrame:
    path = cache_dir / kind / f"{day}.parquet"
    if path.exists():
        return pd.read_parquet(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    df = call(kind, fetch)
    df = df if df is not None else pd.DataFrame()
    if not df.empty:
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
            tmp_path = Path(tmp.name)
        try:
            df.to_parquet(tmp_path, index=False)
            os.replace(tmp_path, path)
        finally:
            tmp_path.unlink(missing_ok=True)
    return df


def build_day_row(
    daily: pd.DataFrame, limits: pd.DataFrame, day: str
) -> Optional[Tuple[Dict, int]]:
    """一天的盘面聚合，返回 (行, 涨跌幅取不到的家数)。

    涨跌停用当日涨跌停价精确比对，取不到才退回 ±9.8% 近似；涨/跌/平三桶走
    `market_panel.count_breadth_buckets`，平盘显式按 ``== 0`` 数，涨跌幅为空的
    行（新股首日没有 pre_close）单列一档，既不算平盘也不写进这张表。
    """
    if daily is None or daily.empty:
        return None
    df = daily.copy()
    for col in ("close", "pre_close", "pct_chg", "amount"):
        df[col] = pd.to_numeric(df[col], errors="coerce")
    if limits is not None and not limits.empty:
        lim = limits[["ts_code", "up_limit", "down_limit"]].copy()
        for col in ("up_limit", "down_limit"):
            lim[col] = pd.to_numeric(lim[col], errors="coerce")
        merged = df.merge(lim, on="ts_code", how="left")
        limit_up = int(((merged["close"] - merged["up_limit"]).abs() < 0.001).sum())
        limit_down = int(((merged["close"] - merged["down_limit"]).abs() < 0.001).sum())
    else:
        limit_up = int((df["pct_chg"] >= 9.8).sum())
        limit_down = int((df["pct_chg"] <= -9.8).sum())
    up, down, flat, unknown = market_panel.count_breadth_buckets(df["pct_chg"])
    sentiment = market_panel.calc_market_sentiment(up, down, flat, limit_up, limit_down)
    return {
        "日期": market_panel.format_history_date(day),
        "上涨": up, "涨停": limit_up, "下跌": down, "跌停": limit_down, "平盘": flat,
        "活跃度": round(sentiment, 2), "情绪值": round(sentiment, 2),
        # tushare daily.amount 单位千元，与 market_history.amount 口径一致
        "成交额": round(float(df["amount"].sum(skipna=True)), 3),
    }, unknown


def fetch_margin(pro, start: str, end: str) -> pd.DataFrame:
    """按年分段拉两融明细（单次有行数上限），返回原始分交易所数据。"""
    frames = []
    for year in range(int(start[:4]), int(end[:4]) + 1):
        df = call("margin", lambda: pro.margin(start_date=max(start, f"{year}0101"),
                                                end_date=min(end, f"{year}1231"), fields=MARGIN_FIELDS))
        if df is not None and not df.empty:
            frames.append(df)
        time.sleep(0.3)
    if not frames:
        return pd.DataFrame(columns=MARGIN_FIELDS.split(","))
    out = pd.concat(frames, ignore_index=True)
    out["trade_date"] = out["trade_date"].astype(str)
    for col in ("rzye", "rzmre", "rzche"):
        out[col] = pd.to_numeric(out[col], errors="coerce")
    out = out.drop_duplicates(["trade_date", "exchange_id"], keep="last")
    return out.loc[(out["trade_date"] >= start) & (out["trade_date"] <= end)]


def complete_margin_days(margin: pd.DataFrame) -> set:
    """口径齐全的交易日集合：和此前 20 个交易日出现过的交易所数对齐。

    "全"不能用全样本众数判：北交所 2023-02 才进这个接口，五年跨度里应有的
    交易所数本身是变的，用全局众数会把 2023 年之前只有两所的日子全判成缺数
    （实测 1502 天里只剩 846 天）。改成和**此前** 20 个交易日比：那之前最多
    出现过几个所，当天就得有几个。

    用向后看而不是居中窗口，是因为居中窗口会在新交易所刚接入的那段回头把
    之前只有两所的日子也判成缺数——实测这会在 2023-01 挖出 21 天的缺口，而
    趋势卡遇到内部缺口要截断到最后一个缺口之后，可用连续窗口直接从 6 年缩到
    3.5 年。向后看的规则对"新增交易所"只向前抬高门槛，同时照样挡得住最新一天
    分批发布只到一个所的情况。
    """
    if margin.empty:
        return set()
    counts = margin.groupby("trade_date")["exchange_id"].nunique().sort_index()
    expected = counts.rolling(21, min_periods=1).max()
    valid = margin[["rzmre", "rzche", "rzye"]].notna().all(axis=1).groupby(margin["trade_date"]).all()
    return set(counts.index[(counts >= expected) & valid])


def daily_net_buy(margin: pd.DataFrame, keep=None) -> Dict[str, float]:
    """按交易日汇总净买入（元），剔除口径不全的日子（规则见 complete_margin_days）。"""
    if margin.empty:
        return {}
    keep = complete_margin_days(margin) if keep is None else keep
    sub = margin.loc[margin["trade_date"].isin(keep)]
    grouped = sub.groupby("trade_date")[["rzmre", "rzche"]].sum(min_count=1)
    return {d: float(r.rzmre - r.rzche) for d, r in grouped.iterrows()}


def daily_balance(margin: pd.DataFrame, keep=None) -> Dict[str, float]:
    """按交易日汇总融资余额 rzye（元），与 daily_net_buy 同一套口径齐全集合。"""
    if margin.empty:
        return {}
    keep = complete_margin_days(margin) if keep is None else keep
    sub = margin.loc[margin["trade_date"].isin(keep)]
    grouped = sub.groupby("trade_date")["rzye"].sum(min_count=1)
    return {d: float(v) for d, v in grouped.items()}


def write_stock_margin(margin: pd.DataFrame) -> int:
    """把 margin 明细写进 stock_margin，好让两张卡能按余额做 bp 归一。"""
    if margin.empty:
        return 0
    market_panel.write_dataset("margin", "", margin)
    return margin["trade_date"].nunique()


def main() -> int:
    ap = argparse.ArgumentParser(description="补齐 market_history 并把融资列统一到 Tushare T-1 口径")
    ap.add_argument("--start", required=True, help="起始交易日 YYYYMMDD")
    ap.add_argument("--end", required=True, help="结束交易日 YYYYMMDD")
    ap.add_argument("--cache-dir", default=str(DEFAULT_CACHE), help="分日取数缓存目录，可断点续跑")
    ap.add_argument("--recount", action="store_true",
                    help="连已有行的涨跌平/涨跌停/情绪值一起重算（修分桶口径后回补历史用）")
    ap.add_argument("--circ-mv-last", type=int, default=0, metavar="N",
                    help="回填区间内最近 N 个交易日的全A流通市值（daily_basic.circ_mv 合计，元），"
                         "供「融资余额 ÷ 流通市值」副轴使用；0 表示不补")
    ap.add_argument("--dry-run", action="store_true", help="只报告将要发生什么，不写库")
    args = ap.parse_args()

    if BACKEND != Backend.POSTGRESQL:
        print("error: 需要 PostgreSQL 后端", file=sys.stderr)
        return 1
    cache_dir = Path(args.cache_dir)
    pro = market_panel.get_pro()

    args.start = market_panel.normalize_date(args.start)
    args.end = market_panel.normalize_date(args.end)
    warm_start = (datetime.strptime(args.start, "%Y%m%d") - timedelta(days=35)).strftime("%Y%m%d")
    cal = pro.trade_cal(exchange="SSE", start_date=warm_start, end_date=args.end, is_open="1")
    all_days = sorted(set(cal["cal_date"].astype(str))) if cal is not None and not cal.empty else []
    prev_of = dict(zip(all_days[1:], all_days))
    days = [d for d in all_days if args.start <= d <= args.end]
    if not days:
        print("[cal] 区间内没有交易日")
        return 0
    print(f"[cal] {len(days)} 个交易日 {days[0]}..{days[-1]}", flush=True)

    existing = market_panel.load_market_history_df()
    existing_dates = {
        market_panel.history_date_to_trade_date(v)
        for v in (existing["日期"].tolist() if not existing.empty else [])
    }
    missing = [d for d in days if d not in existing_dates]
    # --recount 把已有行也重新聚合一遍。合并层的 should_update_count /
    # should_update_numeric 只在新旧值不同时才落笔，所以没变的行不会被动到。
    targets = list(days) if args.recount else missing
    print(f"[plan] 已有 {len(existing_dates)} 行；需要新增 {len(missing)} 行；"
          f"本轮聚合 {len(targets)} 天"
          f"{'（含已有行重算）' if args.recount else ''}；"
          f"全部 {len(days)} 行的融资列都会按 Tushare T-1 重写", flush=True)

    margin = fetch_margin(pro, warm_start, args.end)
    complete = complete_margin_days(margin)
    net_by_date = daily_net_buy(margin, complete)
    balance_by_date = daily_balance(margin, complete)
    print(f"[margin] 取到 {len(net_by_date)} 个交易日的净买入、"
          f"{len(balance_by_date)} 个交易日的融资余额", flush=True)

    if args.dry_run:
        sample = [d for d in days if d in existing_dates][:3]
        for d in sample:
            prev = prev_of.get(d)
            print(f"  {d}  margin_net_buy <- margin({prev}) = "
                  f"{net_by_date.get(prev, float('nan')) / 1e8:.1f} 亿；"
                  f"rzye = {balance_by_date.get(prev, float('nan')) / 1e12:.2f} 万亿")
        if args.circ_mv_last:
            print(f"  [circ-mv] 将回填最近 {args.circ_mv_last} 个交易日的流通市值")
        print("[dry-run] 未写库")
        return 0

    # 1) margin 明细落 stock_margin
    print(f"[stock_margin] 写入 {write_stock_margin(margin)} 天明细", flush=True)

    # 2) 补历史行
    def fetch_one(day: str) -> Optional[Dict]:
        daily = cached_frame(cache_dir, "daily", day, lambda: pro.daily(
            trade_date=day, fields="ts_code,trade_date,close,pre_close,pct_chg,amount"))
        limits = cached_frame(cache_dir, "limit", day, lambda: pro.stk_limit(
            trade_date=day, fields="trade_date,ts_code,up_limit,down_limit"))
        return build_day_row(daily, limits, day)

    new_rows: List[Dict] = []
    unknown_days: List[Tuple[str, int]] = []
    if targets:
        t0 = time.time()
        with ThreadPoolExecutor(max_workers=8) as pool:
            for i, (day, built) in enumerate(zip(targets, pool.map(fetch_one, targets))):
                if built:
                    row, unknown = built
                    new_rows.append(row)
                    if unknown:
                        unknown_days.append((day, unknown))
                if (i + 1) % 100 == 0:
                    print(f"[daily] {i + 1}/{len(targets)} {round(time.time() - t0)}s", flush=True)
        print(f"[daily] 聚合出 {len(new_rows)} 行", flush=True)
        if unknown_days:
            total_unknown = sum(n for _, n in unknown_days)
            print(f"[daily] {len(unknown_days)} 天存在涨跌幅取不到的股票（共 {total_unknown} 只，"
                  f"多为新股首日无 pre_close），已排除出涨跌平三桶："
                  f"{', '.join(f'{d}×{n}' for d, n in unknown_days[:8])}"
                  f"{' …' if len(unknown_days) > 8 else ''}", flush=True)

    # 3) 合并 + 统一融资列
    frame = market_panel.merge_market_history_rows(existing, [(r, list(r)) for r in new_rows])
    if frame.empty:
        return 0
    keys = frame["日期"].map(market_panel.history_date_to_trade_date)
    in_window = keys.isin(days)
    prior = keys[in_window].map(prev_of)
    net = prior.map(net_by_date)
    balance = prior.map(balance_by_date)
    frame.loc[in_window, "融资净买入"] = net.round(2)
    frame.loc[in_window, "融资余额"] = balance.round(2)
    frame.loc[in_window, "融资数据日"] = prior.where(net.notna() | balance.notna()).map(
        market_panel.format_history_date, na_action="ignore")
    # 4) 可选：回填最近 N 天的全A流通市值（元）。daily_basic 单日一次全量调用，
    #    只取 circ_mv 三列，走同一个分日缓存目录，可断点续跑。
    if args.circ_mv_last > 0:
        circ_days = days[-args.circ_mv_last:]
        circ_by_date: Dict[str, float] = {}

        def fetch_circ(day: str):
            basic = cached_frame(cache_dir, "daily_basic", day, lambda: pro.daily_basic(
                trade_date=day, fields="ts_code,trade_date,circ_mv"))
            return day, market_panel.calculate_market_circ_mv(basic, day)

        t0 = time.time()
        with ThreadPoolExecutor(max_workers=8) as pool:
            for i, (day, (circ_mv, reason)) in enumerate(pool.map(fetch_circ, circ_days)):
                if circ_mv is not None:
                    circ_by_date[day] = circ_mv
                else:
                    print(f"[circ-mv] {day} 跳过：{reason}", flush=True)
                if (i + 1) % 50 == 0:
                    print(f"[circ-mv] {i + 1}/{len(circ_days)} {round(time.time() - t0)}s", flush=True)

        # 按位置整列构建（frame 的 index 在合并后不保证连续唯一，at[] 会错位）；
        # 窗口外的行保留已有值，不因为一次回填被抹掉
        existing_circ = (
            frame["流通市值"].tolist() if "流通市值" in frame.columns else [None] * len(frame)
        )
        circ_col = [
            circ_by_date.get(market_panel.history_date_to_trade_date(value), prev)
            for value, prev in zip(frame["日期"].tolist(), existing_circ)
        ]
        frame["流通市值"] = circ_col
        filled = sum(1 for v in circ_col if pd.notna(v) and v != "")
        print(f"[circ-mv] 回填后 {filled}/{len(frame)} 行有流通市值（窗口 {len(circ_days)} 天）", flush=True)

    output = frame.loc[in_window] if market_panel.BACKEND == market_panel.Backend.POSTGRESQL else frame
    market_panel.write_market_history_df(output, end_date=args.end)
    print(f"[done] market_history 现有 {len(frame)} 行", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())

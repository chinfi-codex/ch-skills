"""Extreme-card replays. Pass --postgres-dsn for the temporary-table integration fixture."""
import argparse
from contextlib import nullcontext
from datetime import date, timedelta
import json
from pathlib import Path
import sys
from unittest.mock import patch

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent / "scripts"))
import extreme_state_card as e


def test_timeline_matches_independent_daily_scores():
    rng = np.random.default_rng(8)
    n = e.ROLL_WINDOW + e.HISTORY_DAYS - 1
    h = pd.DataFrame({col: rng.normal(size=n) for col in e.METRIC_COLUMNS})
    h["trade_date"] = pd.bdate_range("2020-01-01", periods=n).date
    h["index_high20"] = rng.choice([True, False, None], n)
    h[e.SOURCE_COLUMN] = np.where(np.arange(n) % 11, "a", "b")
    h.loc[::7, "limit_up_share"] = np.nan
    for i, day in enumerate(e.recent_scores(h, e.HISTORY_DAYS), n-e.HISTORY_DAYS):
        s = e.score(h.iloc[:i+1], h.iloc[i].to_dict())
        assert day == {"date": str(h.at[i, "trade_date"]), "washout": s["washout"]["score"],
                       "top": s["top"]["score"]}


def test_missing_high_and_nonfinite_legs():
    h = pd.DataFrame({"trade_date": range(21), "index_high20": [True] + [np.nan]*20,
                      "breadth_ma60": [99.] + [10.]*20, "limit_up_share": range(21, 0, -1)})
    result = e.score(h, {"margin_bp": np.inf, "breadth_ma20": pd.NA})
    assert not e.breadth_divergence(h)["hit"]
    assert result["top"]["legs"][1]["hit"] is None
    assert e.score(h, {"limit_up_share": 1})["top"]["legs"][1]["hit"] is False
    assert result["washout"]["legs"][3]["hit"] is None
    values = e.jsonable([pd.NA, np.float32(np.inf), np.nan])
    assert json.dumps(values, allow_nan=False) == "[null, null, null]"


def test_compute_day_anchors_auxiliary_data_and_drops_mismatched_dates():
    day = date(2024, 2, 2)
    previous = day - timedelta(days=1)
    with patch.object(e, "trading_days", return_value=[day]), \
         patch.object(e, "stock_aggregates", return_value={"available": True, "universe": 50}), \
         patch.object(e, "market_row", return_value={"available": True, "trade_date": previous,
                                                      "limit_down_share": 100}) as market, \
         patch.object(e, "margin_metrics", return_value={}) as margin, \
         patch.object(e, "index_metrics", return_value={"available": True, "index_data_date": previous,
                                                         "index_close": 2, "index_source": "x"}) as index:
        result = e.compute_day(None, day + timedelta(days=2))
    for loader in (market, margin, index):
        loader.assert_called_once_with(None, day)
    assert result["metrics"] == {"universe": 50}
    assert not result["sub_blocks"]["market_row"]["available"]


def test_drawdown_needs_200_observations():
    dates = list(range(201))
    stocks = e._rolling_stocks(pd.DataFrame({"x": [201-d for d in dates]}))
    assert stocks["median_dd250"].iloc[:199].isna().all()
    assert stocks["median_dd250"].iloc[199] < 0
    for n in (199, 200):
        idx = e._index_metrics([(("x",), [(d, 201-d) for d in dates[:n]])], lambda _: 0)
        assert (idx["index_dd250"] is None) == (n == 199)


def postgres_replay(dsn):
    """Exercise actual PostgreSQL aggregation, SQL date boundaries, replay and upserts."""
    import psycopg2
    import forward_odds as fo
    import trend_state_card as trend
    import turnover_concentration as tc

    conn = psycopg2.connect(dsn)
    try:
        with conn.cursor() as cur:
            cur.execute("""
                SET search_path TO pg_temp;
                CREATE TEMP TABLE stock_trade_cal AS
                    SELECT d::date AS cal_date, 1 AS is_open
                    FROM generate_series(date '2022-02-01', date '2023-02-20', interval '1 day') d
                    WHERE extract(isodow FROM d) < 6;
                CREATE TEMP TABLE stock_daily AS
                    SELECT cal_date AS trade_date, i::text AS ts_code,
                           CASE WHEN cal_date < date '2023-02-13' THEN 100 ELSE 50 END::numeric AS close,
                           i::numeric * 100000 AS amount
                    FROM stock_trade_cal CROSS JOIN generate_series(1, 101) i;
                CREATE TEMP TABLE stock_adj_factor AS
                    SELECT trade_date, ts_code, 2::numeric AS adj_factor FROM stock_daily
                    WHERE trade_date >= date '2023-02-13';
                CREATE TEMP TABLE market_history AS
                    SELECT cal_date AS date, 60 AS rise, 40 AS fall, 1 AS flat, 2 AS limit_up,
                           1 AS limit_down, 10 AS amount, 1e8 AS margin_net_buy,
                           cal_date - 1 AS margin_data_date FROM stock_trade_cal;
                CREATE TEMP TABLE stock_index_daily AS
                    SELECT cal_date AS trade_date, code AS ts_code, 100::numeric AS close, 0 AS pct_chg
                    FROM stock_trade_cal CROSS JOIN unnest(%s::text[]) code;
                CREATE TEMP TABLE stock_margin AS
                    SELECT cal_date AS trade_date, exchange_id, 1e8 AS rzye, 5 AS rzmre,
                           CASE WHEN cal_date = date '2023-02-14' AND exchange_id = 'BSE'
                                THEN NULL ELSE 3 END AS rzche
                    FROM stock_trade_cal CROSS JOIN unnest(ARRAY['SSE','SZSE','BSE']) exchange_id
                    WHERE exchange_id <> 'BSE' OR cal_date >= date '2023-02-14';
            """, (list(set(trend.INDEXES) | {fo.BENCH_PRIMARY, fo.BENCH_REF, "000985.CSI"}),))
        mon, tue, wed = (date(2023, 2, d) for d in (13, 14, 15))
        fri = date(2023, 2, 10)
        with conn.cursor() as cur:
            cur.execute("""INSERT INTO stock_daily VALUES (%s, 'bad', 'NaN'::numeric, 'NaN'::numeric);
                           UPDATE stock_daily SET close = 200 WHERE trade_date = %s AND ts_code = '1';
                           UPDATE stock_adj_factor SET adj_factor = 'NaN'::numeric
                           WHERE trade_date = %s AND ts_code = '1'""", (fri, wed, wed))
        balances = trend.fetch_margin_balance(conn, tue, wed)
        assert balances[fri] == 2 and balances[tue] == 3 and mon not in balances and wed not in balances
        assert e.margin_metrics(conn, tue)["trade_date"] == fri
        margin = e.margin_metrics(conn, wed)
        assert margin["trade_date"] == tue and margin["margin_bp"] is None
        market = fo.load_market_frame(conn, wed).set_index("date")
        assert len(market.loc[str(wed):]) == 1 and market.loc[str(mon), "rzye"] == 2e8
        assert pd.isna(market.loc[str(tue), "rzye"]) and market.loc[str(wed), "rzye"] == 3e8
        e.ensure_table(conn)
        conn.commit()
        today = e._backfill(conn, wed, 6)
        for day in e.trading_days(conn, wed, 6):
            single = e.compute_day(conn, day)
            history = e.load_history(conn, day)
            stored = history.iloc[-1].to_dict()
            for c in e.METRIC_COLUMNS + [e.SOURCE_COLUMN]:
                actual, expected = stored[c], single["metrics"].get(c)
                assert (pd.isna(actual) and expected is None) or actual == expected, (day, c, actual, expected)
        assert today["metrics"]["median_dd250"] == 0
        assert today["metrics"]["breadth_ma20"] == round(100 / 101, 2)
        assert e.compute_day(conn, fri)["metrics"]["universe"] == 101
        with conn.cursor() as cur:
            cur.execute("""INSERT INTO dms_extreme_daily (trade_date) SELECT date '2018-01-01' + i
                           FROM generate_series(0, 610) i""")
        assert len(e.load_history(conn, wed)) == e.ROLL_WINDOW + e.HISTORY_DAYS - 1
        e.upsert_metrics(conn, wed, {"universe": 1})
        assert pd.isna(e.load_history(conn, wed).iloc[-1]["index_close"])

        with conn.cursor() as cur:
            cur.execute("UPDATE stock_index_daily SET close = 'NaN'::numeric WHERE trade_date = %s", (mon,))
            cur.execute("UPDATE market_history SET margin_data_date = %s WHERE date = %s", (fri, tue))
        benchmark = fo._index_series(conn, [fo.BENCH_PRIMARY], wed)
        assert pd.Timestamp(mon) not in set(benchmark["trade_date"])
        days, gaps = trend.fetch(conn, wed + timedelta(days=1))
        assert mon in gaps and days[0].d == tue and days[0].margin_bp == 5000
        assert all(v is None for v in days[-1].idx_ma20.values())
        tc.ensure_table(conn)
        frame = tc.compute_day_rows(conn, fri, 3)
        assert frame.iloc[-1]["k_1pct"] == 2 and frame.iloc[-1]["head_amt_1pct"] == 201
        assert frame.iloc[-1]["universe"] == 101 and frame.iloc[-1]["total_amt"] == 5151
        assert frame.iloc[-1]["head_amt_5pct"] == 591
        tc.upsert_frame(conn, frame)
        with patch.object(tc, "get_connection", lambda: nullcontext(conn)), \
             patch.object(tc, "BACKEND", object()):
            block = tc.build_block(str(wed))
            assert block["history_days"] == 6, block
            friday = tc.build_block("20230217")
            with patch.object(tc, "daily_concentration", side_effect=AssertionError("weekend recompute")):
                weekend = tc.build_block("20230219")
                assert weekend["data_through"] == friday["data_through"] == "2023-02-17"
        with conn.cursor() as cur:
            cur.execute("""INSERT INTO dms_concentration_daily (trade_date) SELECT date '2018-01-01' + i
                           FROM generate_series(0, 610) i""")
        assert len(tc.load_history(conn, wed)) == tc.ROLL_WINDOW + tc.RECENT_DAYS
        with conn.cursor() as cur:
            cur.execute("DELETE FROM dms_concentration_daily WHERE trade_date > DATE '2018-01-01'")
        with patch.object(tc, "get_connection", lambda: nullcontext(conn)), patch.object(tc, "BACKEND", object()):
            assert tc.build_block(str(wed))["history_days"] == 1 + tc.MAX_INCREMENTAL_SESSIONS
            assert tc.build_block(str(wed), backfill=80)["history_days"] == 81
    finally:
        conn.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--postgres-dsn", required=True)
    postgres_replay(parser.parse_args().postgres_dsn)
    print("PostgreSQL temporary-table replay passed.")

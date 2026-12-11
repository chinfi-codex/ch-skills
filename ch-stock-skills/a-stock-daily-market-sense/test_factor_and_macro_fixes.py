"""Offline regressions for factor replay, valuation caches and degraded market inputs."""
import json
import re
import sqlite3
import subprocess
import sys
from contextlib import contextmanager, nullcontext
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import MagicMock, patch

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parent
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT)]

import factor_backtest as fb
import db_core
import factor_experiment as fx
import factor_providers as fp
import liquidity_scan as ls
import macro_risk_scorecard as macro
import returns_core as rc
import theme_lifecycle as lifecycle
import valuation_anchor as va
import test_theme_group_stats as theme_fixture

raises = TestCase().assertRaises


def test_forward_returns_missing_decimal_zero_and_duplicates():
    assert not rc._pos(True) and not rc._pos(np.bool_(True)) and rc._pos(1)
    days = pd.bdate_range("2026-01-05", periods=15).strftime("%Y%m%d").tolist()
    prices = pd.DataFrame(dict(ts_code="920001.BJ", trade_date=days, open=10., close=11.,
                               pre_close=10., adj_factor=[None, None] + [Decimal("12")] * 13))
    prices.loc[3, ["open", "pre_close"]] = 0
    signals = pd.DataFrame(dict(ts_code="920001.BJ", signal_date=[days[i] for i in [0, 1, 1, 2]]))
    index = pd.DataFrame(dict(ts_code=rc.WIDE_BASE, trade_date=days, open=0., close=np.inf))
    with patch.object(rc, "load_index", return_value=index) as load:
        out = rc.compute_forward_returns(signals, days, prices)
    assert load.call_args.args[1:] == (days[1], days[12])
    assert len(out) == 4 and out.board.eq("北交所").all()
    assert pd.isna(out.ro_3.iloc[0]) and pd.isna(out.ro_3.iloc[3])
    assert pd.isna(out.t1_gap.iloc[3]) and pd.isna(out.relo_3_w).all()
    assert out.t1_open.iloc[1] == 120 and out.t1_close.iloc[1] == 132
    assert np.isclose(out.ro_3.iloc[1], 10) and out.rc_3.iloc[3] == 0
    assert rc.board_of("") and list(rc.load_adj([])) == ["ts_code", "trade_date", "adj_factor"]


def test_custom_replay_uses_adjusted_features_and_bounded_reads():
    days = pd.bdate_range("2026-01-01", periods=45).strftime("%Y%m%d").tolist()
    raw = np.r_[np.full(26, 20.), np.full(19, 10.)]
    px = pd.DataFrame(dict(ts_code="A", trade_date=days, open=raw, close=raw, high=raw+1,
                           low=raw-1, amount=1e6, vol=100, pct_chg=0, pre_close=raw))
    adj = px[["ts_code", "trade_date"]].assign(adj_factor=20 / raw)
    basic = px[["ts_code", "trade_date"]].assign(total_mv=2e6, circ_mv=1e6, turnover_rate=1., volume_ratio=1.)
    def daily(codes=None, start_date=None, end_date=None, cols=None):
        return px.loc[px.trade_date.between(start_date, end_date), cols or px.columns].copy()

    with TemporaryDirectory() as tmp:
        spec = Path(tmp) / "spec.json"
        spec.write_text(json.dumps({"warmup": 25, "conditions": [["ret_5d", ">=", 0]]}))
        args = SimpleNamespace(group="custom", spec=spec, warmup=25, skip_backfill=True,
                               start="2026-02-09", end=None, asof="2026-02-11", min_n=2,
                               entry="close", horizon=3)
        with patch.object(fb, "load_daily", side_effect=daily) as loads, patch.object(fb, "load_adj", return_value=adj), patch.object(
            fb, "load_basic_names", return_value=pd.DataFrame([dict(ts_code="A", name="a", market="SH")])
        ), patch.object(fb, "load_calendar", return_value=days) as cal, patch.object(
            fb, "load_daily_basic", return_value=basic
        ), patch.object(rc, "load_index", return_value=px.assign(ts_code="sh.000905")), patch.object(
            fp, "_load_forecast", return_value={}
        ), patch.object(fp, "_load_theme", return_value=({}, None, None)):
            result = fb.run_mining(args)
    assert cal.call_count == 1 and loads.call_count == 2
    assert loads.call_args_list[0].kwargs["start_date"] == args.start == "20260209"
    assert loads.call_args_list[1].args[1:] == (days[2], days[39])
    assert result["asof"] == "20260211" and len(result["sig_df"]) == 3
    assert result["sig_df"].ret_5d.eq(0).all() and result["sig_df"].t1_open.eq(20).all()


def test_bins_overlay_sort_split_and_unrounded_base():
    days = pd.bdate_range("2026-01-05", periods=16).strftime("%Y%m%d").tolist()
    df = pd.DataFrame(dict(signal_date=days, turnover_rate=[1, 6] * 8, ts_code="A",
                           close_position_120d=0., days_since_forecast_ann=0, amount_vs_prev5_ratio=2.,
                           relc_5=1.004, rc_5=1.004))
    meta = {"signal_day_window": [days[0], days[-1]]}
    args = SimpleNamespace(group="custom", end=days[-1], entry="close", horizon=5, min_n=2)
    def replay(args, cal, history):
        history["px"] = pd.DataFrame()
        return df, meta
    with patch.object(fb, "load_calendar", return_value=days), patch.object(fb, "replay", replay), patch.object(
        fb, "compute_forward_returns", return_value=df
    ), patch.object(fp, "compute_providers", return_value=(df, {})):
        ev = fb.run_mining(args)["evidence"]
    for key in ("close_position_120d", "days_since_forecast_ann", "amount_vs_prev5_ratio"):
        assert ev["factor_layers"][key]["layers"][0]["n"] == 16
    assert all(not c["passes_guardrails"] for c in ev["overlay_singles"])
    df["relc_5"] = np.where(df.turnover_rate == 1, -1., 0.)
    singles, split = fb.overlay_singles(df, "relc_5", "rc_5", 2, 0.)
    assert split == days[7]
    assert singles[0]["delta_vs_base"] == 0 and singles[-1]["delta_vs_base"] == -1


def test_experiment_identity_and_rollback():
    hashes = [fx.build_spec(SimpleNamespace(), {"signal_day_window": [d, "end"]})[1] for d in ("a", "b")]
    assert hashes[0] != hashes[1]
    with patch.object(fx, "get_connection") as connection:
        for prefix in ("12345_", "%aaaaa", "a" * 41):
            with raises(ValueError):
                fx.set_verdict("group@end@" + prefix, None)
        connection.assert_not_called()
    conn = sqlite3.connect(":memory:")
    with patch.object(fx, "get_connection", return_value=conn), patch.object(fx, "placeholder", return_value="?"), patch.object(
        fx, "BACKEND", fx.Backend.SQLITE
    ), patch.object(fx, "table_exists", return_value=False):
        assert fx.list_experiments() == []
        assert not conn.execute("SELECT name FROM sqlite_master").fetchall()
        with raises(ValueError):
            fx.set_verdict("group@end@ABCDEF", None)
    conn.close()


def test_valuation_short_transactions_and_listed_cache():
    codes = ["A", "B", "C", "D"]
    fields = va.STOCK_FIELDS.split(",")
    cached = pd.DataFrame([(code, day, 10., 1., 2., 3.) for code in codes[:3]
                           for day in ("20261104", "20261210" if code != "A" else "20261211")], columns=fields)
    checked_out = []
    @contextmanager
    def connection():
        assert not checked_out
        checked_out.append(True)
        conn = MagicMock()
        conn.cursor.return_value.__enter__.return_value.fetchall.return_value = [(c, "2026-11-01") for c in codes[:3]]
        try:
            yield conn
        finally:
            checked_out.pop()
    def fetch(**kwargs):
        assert not checked_out
        requested = [kwargs["ts_code"]] if "ts_code" in kwargs else codes
        return pd.DataFrame([(code, "20261211", pe, 1., 2., 3.) for code in requested for pe in (10., 11.)], columns=fields)
    pro = MagicMock()
    pro.daily_basic.side_effect = fetch
    with patch.object(va, "ensure_table"), patch.object(va, "read_cached_stock", return_value=cached) as read, patch.object(
        va, "write_cached_stock"
    ) as write, patch.object(va, "fetch_index_history", return_value=pd.DataFrame()):
        anchor = va.build_anchor("20261211", [{"ts_code": c} for c in codes], pro, connection, 600)
    assert anchor["large_cap_min_100m_yuan"] == 600 and read.call_count == write.call_count == 1
    assert pro.daily_basic.call_count == 2
    assert {call.kwargs.get("ts_code") for call in pro.daily_basic.call_args_list} == {None, "D"}
    fresh = write.call_args.args[1]
    assert sorted(fresh.ts_code) == ["B", "C", "D"] and fresh.pe_ttm.eq(11).all()
    assert [r["pe_ttm"] for r in anchor["stocks"]] == [10., 11., 11., 11.]
    assert va.percentile_of_last([1, np.inf], 4)["latest"] is None


def test_liquidity_outage_mapping_and_numeric_parity():
    with TemporaryDirectory() as tmp:
        path = Path(tmp) / "mapping.json"
        path.write_text('{"themes":[{"stars":null}]}')
        with raises(SystemExit):
            ls.main(["--asof", "20261211", "--mapping", str(path)])
    conn = MagicMock()
    cur = conn.cursor.return_value
    cur.fetchall.return_value = [(pd.Timestamp("2026-12-11").date(),)]
    with patch.object(pd, "read_sql", side_effect=[pd.DataFrame({"trade_date": ["20261211"]}),
              pd.DataFrame({"trade_date": ["20261210"]}), pd.DataFrame(columns=["ts_code", "name"])]):
        with TestCase().assertRaisesRegex(RuntimeError, "stock_daily_basic has no rows on 20261211"):
            ls.load_frames(conn, "20261211")
    rng = np.random.default_rng(9)
    days = pd.bdate_range("2026-01-05", periods=26).strftime("%Y%m%d")
    daily = pd.DataFrame(dict(ts_code=np.repeat(["A", "B"], 26), trade_date=list(days)*2,
                              amount=rng.uniform(1, 10, 52), pct_chg=rng.normal(size=52))).drop(index=[2, 31])
    basic = daily.assign(turnover_rate=lambda x: x.amount+1, total_mv=1e6)
    daily.loc[daily.trade_date == days[-1], "trade_date"] = pd.Timestamp(days[-1]).date()
    today = ls.compute_liquidity(daily, basic, days[-1]).set_index("ts_code")
    for code, group in daily.groupby("ts_code"):
        row = today.loc[code]
        ratios = group.amount / group.amount.shift().rolling(20, min_periods=15).mean()
        assert np.isclose(row.amount_ratio_20d, ratios.iloc[-1])
        assert row.heavy_days_5 == ratios.tail(5).gt(1.5).sum()
        assert np.isclose(row.ret_5d, ((1+group.pct_chg.tail(5)/100).prod()-1)*100)


def test_macro_outages_and_flat_file():
    with TemporaryDirectory() as tmp:
        path = Path(tmp) / "macro.json"
        for value in ('[]', '42', 'null', '"text"', '{"data":[],"sources":12}', '{"data":null}', '{"WTI":true,"BRENT":NaN,"USD_CNY":Infinity}', '{'):
            path.write_text(value)
            card = macro.build_scorecard("20261211", str(path))
            assert isinstance(card["data_sources"], dict)
            assert not card["available"] and card["risk_level"] == "未知"
            json.dumps(card, allow_nan=False)
        path.write_text('{"BRENT":101}')
        assert macro.build_scorecard("20261211", str(path))["fired_keys"] == ["brent_level"]
    with patch.object(macro, "_resolve_macro_monitor", return_value=Path("monitor")), patch.object(
        subprocess, "run", side_effect=subprocess.TimeoutExpired("monitor", 180)
    ):
        assert macro.build_scorecard("20261211", None)["risk_level"] == "未知"


def test_lifecycle_record_rejects_non_integer_and_exits_transaction():
    with TemporaryDirectory() as tmp:
        path = Path(tmp) / "records.json"
        for stars in (True, 1.0):
            path.write_text(json.dumps(dict(asof="20261211", records=[dict(new_theme=dict(theme_id="TH-X"),
                                 state="低位启动", stars=stars)])))
            transaction = MagicMock()
            with patch.object(lifecycle, "get_connection", return_value=transaction), patch.object(
                lifecycle, "fetch_registry", return_value={}
            ), patch.object(lifecycle, "_fetch_all", return_value=[]), raises(ValueError):
                lifecycle.cmd_record(SimpleNamespace(input=str(path), asof=None))
            assert transaction.__exit__.call_args.args[0] is ValueError
        with raises(ValueError):
            lifecycle.norm_date("20260230")


def test_legacy_inject_runs_with_no_render_helpers():
    with TemporaryDirectory() as tmp:
        path = Path(tmp) / "report20261211.html"
        path.write_text("<body><h2>主线判定</h2></body>")
        day = "2026-12-11"
        payload = dict(asof=day, dates=[day], themes=[dict(name="A", cells={})])
        with patch.object(lifecycle, "get_connection", return_value=nullcontext(None)), patch.object(
            lifecycle, "build_window_payload", return_value=payload
        ) as build:
            assert lifecycle.cmd_inject(SimpleNamespace(html=str(path), asof=None, days=1, dry_run=False)) == 0
        assert build.call_args.args[1] == day
        script = re.search(r"<script>(.*?)</script>", path.read_text(), re.S)[1]
        dom = """
        let inserted;
        const heading = {textContent:'主线判定', tagName:'H2', after(el){inserted = el.id}};
        const root = {querySelectorAll(){return [heading]}};
        const window = {}, document = {body:root,getElementById(){return null},
            createElement(){return {style:{},appendChild(){},addEventListener(){}}}};
        """
        subprocess.run(["node", "-e", dom + script + "if(inserted !== 'theme-lifecycle-block') process.exit(1)"],
                       check=True)


def test_parent_amount_preserves_fractional_precision():
    ctx, mapping = theme_fixture._context(), theme_fixture._mapping()
    records = ctx["money_effect"]["theme_grouping_aid"]["records"]
    records[0]["amount_100m_yuan"] = 0
    records[1]["amount_100m_yuan"] = 1.004
    group = theme_fixture.tgs.build_theme_group_stats(ctx, mapping)["themes"][0]
    assert group["sublines"][0]["share_of_parent_theme_pct"] == 100


def test_sql_calendar_bounds_and_requested_columns():
    conn = sqlite3.connect(":memory:")
    try:
        conn.executescript("""
            CREATE TABLE stock_trade_cal(cal_date TEXT, is_open INTEGER);
            INSERT INTO stock_trade_cal VALUES ('20260101',1),('20260102',1),('20260103',0),
                ('20260105',1),('20260106',1);
            CREATE TABLE stock_daily(ts_code,trade_date,close);
            INSERT INTO stock_daily VALUES ('A','20260102',10),('A','20260105',11),('B','20260105',20);
        """)
        with patch.object(rc, "get_connection", lambda: nullcontext(conn)), patch.object(
            rc, "table_exists", return_value=True
        ), patch.object(rc, "placeholder", return_value="?"):
            assert rc.load_calendar() == ["20260102", "20260105"]
            frame = rc.load_daily(["A"], "20260105", "20260105", ["trade_date", "close"])
            assert frame.to_dict("records") == [dict(trade_date="20260105", close=11)]
        with patch.object(rc, "get_connection", lambda: nullcontext(conn)), patch.object(rc, "table_exists", return_value=False):
            assert rc.load_calendar() == ["20260102", "20260105"]
    finally:
        conn.close()


def test_discount_replay_uses_hfq_and_no_future_prices():
    days = pd.bdate_range("2026-01-01", periods=280).strftime("%Y%m%d").tolist()
    prices = pd.DataFrame(dict(ts_code="A", trade_date=days, open=10., close=10., high=11., low=9.,
                               pre_close=10., amount=1e6, pct_chg=8., vol=1e5))
    adj = prices[["ts_code", "trade_date"]].assign(adj_factor=Decimal("2"))
    basic = prices[["ts_code", "trade_date"]].assign(total_mv=2e6, circ_mv=1e6, turnover_rate=1., volume_ratio=1.)
    args = SimpleNamespace(start=days[264], end=days[265], lookback=20, skip_backfill=True,
                           market_cap=80, amount=5, pct=7, discount_min=.6, discount_max=.85,
                           contraction_max=.9, expansion_min=2, low_recency=5)
    def daily(codes=None, start_date=None, end_date=None, cols=None):
        return prices.loc[prices.trade_date.between(start_date, end_date), cols or prices.columns].copy()
    def discount(frame, day, lookback):
        assert frame.trade_date.max() == day and frame.close.eq(20).all() and frame.low.eq(18).all()
        assert frame.trade_date.nunique() >= 251 and lookback == 20
        return {"A": {"discount_after_high": .8}}
    def samples(frame, **thresholds):
        assert frame.close.eq(20).all() and frame.discount_after_high.eq(.8).all()
        assert frame.name.eq("a").all() and frame.total_mv.eq(2e6).all()
        return {"candidates": [{"ts_code": "A"}]}
    history = {}
    with patch.object(fb, "load_daily", daily), patch.object(fb, "load_adj", return_value=adj), patch.object(
        fb, "load_basic_names", return_value=pd.DataFrame([dict(ts_code="A", name="a", market="SH")])
    ), patch.object(fb, "load_daily_basic", return_value=basic), patch.object(
        fb, "attach_discount_after_high", discount
    ), patch.object(fb, "build_discount_relaunch_samples", samples):
        signals, meta = fb.replay_discount_relaunch(args, days, history)
        assert signals.signal_date.tolist() == days[264:266] and meta["n_signals"] == 2
        assert history["px"].trade_date.max() == days[275] and history["px"].close.eq(10).all()
        args.pct = 9
        signals, meta = fb.replay_discount_relaunch(args, days, history)
        assert signals.empty and meta["n_signals"] == meta["n_unique_stocks"] == 0


def test_valuation_multiple_sublines_and_invalid_metrics():
    context = theme_fixture._context()
    context["money_effect"]["theme_grouping_aid"]["records"][0]["total_mv_100m_yuan"] = 500
    mapping = {"themes": [dict(name="T", members=["A.SZ"], stars=2,
                               sublines=[dict(name=n, members=["A.SZ"]) for n in ("S1", "S2")])]}
    assert va.select_large_cap_members(context, mapping)[0]["subline"] == "S1 / S2"
    row = va.stock_reading(pd.DataFrame([dict(pe_ttm=np.inf, pb=-1, trade_date="20261211")]), "20261211")
    assert not row["pe_valid"] and "pe:" in row["reason"] and "pb:" in row["reason"]


def test_direct_valuation_upsert_keeps_last_and_export_rejects_nan():
    rows = pd.DataFrame([("A", "20261211", pe, 1., 2., 3.) for pe in (5., 10.)],
                        columns=va.STOCK_FIELDS.split(","))
    with patch("psycopg2.extras.execute_values") as upsert:
        va.write_cached_stock(MagicMock(), rows)
    records = upsert.call_args.args[2]
    assert len(records) == 1 and records[0][2] == 10.
    with patch("market_panel.get_pro"), patch.object(va, "build_anchor", return_value={"value": np.nan}), raises(ValueError):
        va.main(["--asof", "20261211", "--codes", "A", "--no-cache"])


def test_liquidity_missing_and_empty_calendar_fall_back_to_daily():
    conn = sqlite3.connect(":memory:")
    try:
        conn.executescript("""
            CREATE TABLE stock_daily(ts_code, trade_date, pct_chg, amount);
            INSERT INTO stock_daily VALUES ('A','2026-12-11',1,2), ('B','2026-12-11',1,2),
                                          ('A','2026-12-10',1,2), ('A','2026-12-14',1,2);
            CREATE TABLE stock_daily_basic(ts_code, trade_date, turnover_rate, total_mv);
            INSERT INTO stock_daily_basic VALUES ('A','2026-12-11',1,2);
            CREATE TABLE stock_basic(ts_code, name);
        """)
        with patch.object(db_core, "BACKEND", db_core.Backend.SQLITE):
            for create_calendar in (False, True):
                if create_calendar:
                    conn.execute("CREATE TABLE stock_trade_cal(cal_date, is_open)")
                daily, basic, names, n_days = ls.load_frames(conn, "20261211")
                assert n_days == 2 and daily.trade_date.max() == "20261211"
    finally:
        conn.close()


def test_legacy_theme_window_distinguishes_absent_members_from_ledger_gaps():
    window = ({}, "20261209", "20261211")
    signals = pd.DataFrame([{"ts_code": "A", "name": "甲", "signal_date": "20261210"}])
    with patch.object(fp, "_load_forecast", return_value={}):
        with patch.object(fp, "_load_theme", return_value=window):
            out, _ = fp.compute_providers(signals, ["20261210"])
            assert out.in_active_theme.iloc[0] == 0
        with patch.object(fp, "_load_theme", return_value=(*window, {"20261209", "20261211"})):
            out, _ = fp.compute_providers(signals, ["20261210"])
            assert pd.isna(out.in_active_theme.iloc[0])

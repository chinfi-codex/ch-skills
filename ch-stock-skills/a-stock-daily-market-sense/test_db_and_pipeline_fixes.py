"""Offline integration regressions for the daily panel and its storage boundary."""
import contextlib
import io
import json
import sys
import tempfile
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from unittest.mock import MagicMock, patch

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "scripts"))

import backfill_market_history as backfill
import db_adapter as adapter
import db_core
import market_panel as panel
import run_daily_panel as runner
import web_search


def test_qfq_uses_official_change_even_across_missing_days():
    bars = pd.DataFrame({"ts_code": ["A"] * 4, "trade_date": ["1", "3", "4", "5"],
                         "close": [10, 11, 8, 9], "pre_close": [8, 10, 7, 8],
                         "pct_chg": [25., 9.99, np.nan, 12.5]})
    factors = bars[["ts_code", "trade_date"]].assign(adj_factor=[1, 2, -1, np.inf])
    result, meta = panel.apply_qfq_adjustment(bars, factors, "5")
    assert meta["adjusted_rows"] == 2
    assert result["pre_close"].tolist() == [4, 10, 7, 8]
    assert result["change"].tolist() == [1, 1, 1, 1]
    assert np.allclose(result["pct_chg"], [25, 9.99, 100 / 7, 12.5])
    assert bars.iloc[0]["pre_close"] == 8


def test_cache_hits_skip_writes_and_new_rows_only_are_cached():
    cached = pd.DataFrame({"trade_date": ["20260601", "20260603"], "ts_code": ["A", "A"]})
    pro = MagicMock()
    with patch.object(panel, "write_cached_dataset") as write, patch.object(panel, "read_cached_dataset", return_value=cached):
        for fetch in (panel.fetch_index_daily, panel.fetch_index_daily_basic):
            assert len(fetch(pro, "A", "20260601", "20260603")) == 2
        with patch.object(panel, "read_cached_style_index", return_value=cached):
            assert len(panel.fetch_baostock_index_close("A", "20260601", "20260603")) == 2
        write.assert_not_called()
        pro.index_daily.return_value = pd.DataFrame({"ts_code": ["A"], "trade_date": [20260604]})
        result = panel.fetch_index_daily(pro, "A", "20260601", "20260604")
        assert result["trade_date"].tolist() == ["20260601", "20260603", "20260604"]
        assert len(write.call_args.args[-1]) == 1


def test_calendar_chunks_and_cached_stock_fallback():
    pro = MagicMock()
    def calendar(start_date, end_date, **kwargs):
        dates = pd.date_range(start_date, end_date)
        assert len(dates) <= 2000
        return pd.DataFrame({"cal_date": dates.strftime("%Y%m%d"), "is_open": 1})
    pro.trade_cal.side_effect = calendar
    cal = panel.fetch_trade_cal(pro, "20020101", "20261210", cache_enabled=False)
    assert len(cal) == len(pd.date_range("20020101", "20261210"))
    pro.trade_cal.reset_mock()
    with patch.object(panel, "read_cached_dataset", return_value=cal), patch.object(panel, "write_cached_dataset") as write:
        assert len(panel.fetch_trade_cal(pro, "20020101", "20261210")) == len(cal)
        pro.trade_cal.assert_not_called()
        write.assert_not_called()
        pro.stock_basic.side_effect = RuntimeError("offline")
        assert panel.fetch_stock_basic(pro, refresh_cache=True) is cal


def test_upsert_deduplicates_and_sanitizes_scalars_across_pages():
    frame = pd.DataFrame({"trade_date": ["20260101"] * 3, "ts_code": ["A", "B", "A"],
                          "close": [1., np.inf, float("nan")]})
    conn = MagicMock()
    with patch.object(adapter, "BACKEND", adapter.Backend.POSTGRESQL), patch.object(
            adapter, "get_connection", return_value=contextlib.nullcontext(conn)), patch(
            "psycopg2.extras.execute_values") as execute:
        adapter.write_frame("daily", "20260101", frame)
        _, sql, rows = execute.call_args.args
        assert "ON CONFLICT (ts_code, trade_date) DO UPDATE SET close=EXCLUDED.close" in sql
        assert rows == [("20260101", "B", None), ("20260101", "A", None)]
        assert execute.call_args.kwargs == {"page_size": 1000}
        assert adapter._null_out_non_finite([(np.float32(np.inf), pd.NA, "", 0)]) == [(None, None, None, 0)]
        try:
            adapter.write_dataset("index_daily", "", frame)
        except ValueError:
            pass
        else:
            raise AssertionError("missing key accepted")


def test_history_schema_checked_once_and_pk_only_upserts():
    conn = MagicMock()
    cur = conn.cursor.return_value.__enter__.return_value
    cur.fetchall.return_value = [("margin_balance",), ("margin_data_date",), ("circ_mv_total",)]
    with patch.object(adapter, "_history_schema_ready", False), patch.object(adapter, "BACKEND", adapter.Backend.POSTGRESQL), patch.object(
            adapter, "get_connection", side_effect=lambda: contextlib.nullcontext(conn)), patch("psycopg2.extras.execute_values") as bulk:
        for date in ["20260101", "20260102"]:
            adapter.write_market_history(pd.DataFrame({"date": [date]}))
        assert cur.execute.call_count == 1
        assert "information_schema.columns" in cur.execute.call_args.args[0]
        assert bulk.call_count == 2 and "DO NOTHING" in bulk.call_args.args[1]


def test_pool_waits_rolls_back_interrupt_and_discards_closed_connection():
    pool = MagicMock()
    conn = pool.getconn.return_value
    conn.closed = 0
    attempted = threading.Event()
    entered = threading.Event()

    def borrow():
        attempted.set()
        with db_core.get_connection():
            entered.set()
            conn.closed = 1

    with patch.object(db_core, "_get_pool", return_value=pool), patch.object(
            db_core, "_pool_slots", threading.BoundedSemaphore(1)), patch.object(db_core, "BACKEND", db_core.Backend.POSTGRESQL):
        with ThreadPoolExecutor(max_workers=1) as executor:
            try:
                with db_core.get_connection():
                    future = executor.submit(borrow)
                    assert attempted.wait(1) and not entered.wait(.05)
                    raise KeyboardInterrupt
            except KeyboardInterrupt:
                pass
            future.result(timeout=2)
        conn.rollback.assert_called_once()
        assert [call.kwargs["close"] for call in pool.putconn.call_args_list] == [False, True]


def test_partial_backfill_preserves_other_dates_and_batches_margin():
    existing = pd.DataFrame({"日期": ["2026/06/01", "2026/06/02", "2026/06/03"],
                             "融资净买入": [11., 22., 33.], "融资余额": [110., 220., 330.],
                             "融资数据日": ["old1", "old2", "old3"]})
    margin = pd.DataFrame({"trade_date": ["20260601"] * 2, "exchange_id": ["SSE", "SZSE"],
                           "rzye": [100., 200.], "rzmre": [8., 5.], "rzche": [1., 2.]})
    pro = MagicMock()
    pro.trade_cal.return_value = pd.DataFrame({"cal_date": ["20260601", "20260602"]})
    with patch.object(sys, "argv", ["backfill", "--start", "2026-06-02", "--end", "2026-06-02"]), patch.object(
            backfill, "BACKEND", adapter.Backend.POSTGRESQL), patch.object(panel, "BACKEND", panel.Backend.POSTGRESQL), patch.object(panel, "get_pro", return_value=pro), patch.object(
            panel, "load_market_history_df", return_value=existing), patch.object(backfill, "fetch_margin", return_value=margin) as fetch, patch.object(
            panel, "write_dataset") as detail, patch.object(panel, "write_market_history_df") as save:
        assert backfill.main() == 0
        assert pro.trade_cal.call_args.kwargs["start_date"] == fetch.call_args.args[1] == "20260428"
        detail.assert_called_once()
        saved = save.call_args.args[0]
        assert saved["日期"].tolist() == ["2026/06/02"]
        assert saved.iloc[0]["融资净买入"] == 10 and saved.iloc[0]["融资余额"] == 300
        assert saved.iloc[0]["融资数据日"] == "2026/06/01"
        assert existing["融资净买入"].tolist() == [11., 22., 33.]
        with patch.object(panel, "BACKEND", adapter.Backend.SQLITE):
            assert backfill.main() == 0
            csv_frame = save.call_args.args[0]
            assert csv_frame["融资净买入"].tolist() == [11., 10., 33.]
            assert csv_frame["融资数据日"].tolist() == ["old1", "2026/06/01", "old3"]
    margin.loc[0, "rzche"] = None
    assert not backfill.complete_margin_days(margin)


def test_parquet_cache_only_publishes_complete_nonempty_data():
    with tempfile.TemporaryDirectory() as tmp:
        directory = Path(tmp)
        def cache(df):
            return backfill.cached_frame(directory, "daily", "20260101", lambda: df)
        cache(pd.DataFrame())
        folder = directory / "daily"
        assert list(folder.iterdir()) == []
        with patch.object(pd.DataFrame, "to_parquet", side_effect=OSError("disk full")):
            try:
                cache(pd.DataFrame({"x": [1]}))
            except OSError:
                pass
        assert list(folder.iterdir()) == []
        cache(pd.DataFrame({"x": [123]}))
        assert cache(None).iloc[0, 0] == 123


def test_batch_merge_sorts_once_and_preserves_original():
    history = pd.DataFrame({"日期": ["2026/01/01"], "上涨": [1]})
    rows = [({"日期": date, "上涨": 2}, ["日期", "上涨"]) for date in pd.date_range("20260101", periods=200).strftime("%Y/%m/%d")]
    with patch.object(panel, "sort_market_history_df", wraps=panel.sort_market_history_df) as sort:
        merged = panel.merge_market_history_rows(history, rows)
        sort.assert_called_once()
    assert len(merged) == 200 and merged["上涨"].eq(2).all() and history.iloc[0]["上涨"] == 1


def test_recent_leader_overlap_and_numeric_guards():
    evidence = {"recent_money_effect_leaders": [{"ts_code": "A", "pct_chg": 8}],
                "money_effect_samples": {"candidates": [{"ts_code": "B"}]},
                "volume_decline_samples": {"candidates": [{"ts_code": "A", "pct_chg": -5}]}}
    assert panel.build_assembled_checks(evidence)["m3_m4_overlap"]["records"][0]["money_pct_chg"] == 8
    bars = pd.DataFrame({"ts_code": ["A"] * 119, "trade_date": pd.date_range("20260101", periods=119).strftime("%Y%m%d"),
                         "amount": [0] * 118 + [100], "close": [0] * 118 + [100], "pct_chg": 9, "low": 0, "high": 0})
    features = panel.add_screening_features(bars)
    assert features.iloc[-1]["history_days"] == 119
    with patch.object(panel, "fetch_stock_monthly") as fetch:
        result = panel.build_monthly_base_breakout_samples(features, bars.iloc[-1]["trade_date"], 5, pro=object())
        assert result["available"] and not result["candidates"]
        fetch.assert_not_called()
    for df in (features, panel.add_numeric_features(bars)):
        assert not np.isinf(df.select_dtypes("number")).any().any()
    for value in ["", "bad", "NaN", np.inf]:
        assert panel.safe_float(value) is None and panel.parse_market_history_number(value) is None


def test_sentiment_zero_breadth_and_incomplete_margin():
    raw = pd.DataFrame({"date": ["20260601"] * 2, "rise": [1, 0], "fall": [2, 0], "flat": 0,
                        "limit_up": 0, "limit_down": 0, "activity": 50, "sentiment": 50, "amount": 0})
    with patch.object(panel, "read_market_history", return_value=raw), patch.object(panel, "BACKEND", adapter.Backend.POSTGRESQL):
        trend = panel.build_sentiment_trend("20260601", 10)
        assert trend["available"]
    pro = MagicMock()
    pro.margin.return_value = pd.DataFrame({"exchange_id": ["SSE", "SZSE"]})
    with patch.object(panel, "read_cached_frame", return_value=None), patch.object(panel, "write_cached_frame") as write:
        assert panel.fetch_margin_summary(pro, "20260601")[0] is None
        write.assert_not_called()


def test_jrj_null_times_and_sohu_year_rollover():
    with patch.object(panel, "requests") as http:
        http.post.return_value.json.return_value = {"code": 20000, "data": {"list": [{"zdttm": None}, {"zdttm": 93000}, {"zdttm": 0}]}}
        assert [r["zdttm"] for r in panel.fetch_jrj_limit_up_records("20260102")[0]] == [0, 93000, None]
        http.post.return_value.json.return_value = {"code": 20000, "data": None}
        assert panel.fetch_jrj_limit_up_records("20260102") == ([], None)
        cells = ["12/31"] + ["1"] * 13
        table = "<table><tr>" + "".join(f"<td>{v}</td>" for v in cells) + "</tr></table>"
        http.get.return_value.content = table.encode()
        with patch.object(panel, "datetime", wraps=datetime) as clock:
            clock.now.return_value = datetime(2026, 1, 2)
            rows, _ = panel.fetch_sohu_market_history_rows("2026")
            assert list(rows) == ["20251231"]
            assert not panel.fetch_sohu_market_history_row("20250101")[0]


def test_runner_context_switch_cleanup_custom_paths_and_safe_json():
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp)
        evidence = folder / "nested" / "evidence.json"
        log = folder / "logs" / "run.log"
        def trend(date):
            print("trend diagnostic", file=sys.stderr)
            return {"state": "test", "available": True}
        with patch.object(panel, "build_panel", return_value={"metadata": {"resolved_trade_date": "20260102"},
                "risk": np.inf, "stock_kline_records": {}}), patch.object(runner, "build_trend_state_card", side_effect=trend), patch.object(
                runner, "refresh_and_verify_market_chart_data", return_value=folder / "chart.json"), contextlib.redirect_stdout(io.StringIO()):
            assert runner.main(["--asof", "20260103", "--reports-dir", tmp, "--no-module-context", "--no-extreme-state",
                                "--no-concentration", "--no-forward-odds", "--evidence-out", str(evidence), "--stderr-out", str(log)]) == 0
            result = json.loads(evidence.read_text())
            assert result["trend_state_card"]["available"] and result["risk"] is None
            assert (evidence.parent / "kline_20260102.json").exists() and "trend diagnostic" in log.read_text()
            disposable = folder / "evidence_20260102_utf8.json"
            disposable.touch()
            assert runner.main(["--reports-dir", tmp, "--cleanup", "--asof", "20260102"]) == 0
            assert not disposable.exists()
    assert runner._concentration_summary({"available": True, "readings": {"1pct": {"available": True, "cr_pct": None}}})


def test_web_search_prefers_bundled_file_and_skips_directories():
    assert web_search._CANDIDATES[0] == web_search.SCRIPT_ROOT / "_shared" / "web_search" / "tavily_search.py"
    with tempfile.TemporaryDirectory() as tmp:
        file = Path(tmp) / "target.py"
        file.touch()
        with patch.object(web_search, "_CANDIDATES", [Path(tmp), file]):
            assert web_search._resolve_target() == file


def test_parquet_refresh_preserves_older_index_rows_and_normalizes_keys():
    with tempfile.TemporaryDirectory() as tmp, patch.object(panel, "CACHE_ROOT", Path(tmp)), patch.object(
            panel, "BACKEND", adapter.Backend.SQLITE):
        data = pd.DataFrame({"ts_code": ["A", "A"], "trade_date": ["20100101", "20260101"], "close": [1, 2]})
        panel.write_cached_dataset("index_daily", "A", data)
        panel.write_cached_dataset("index_daily", "A", data.tail(1).assign(trade_date=20260101, close=3))
        result = panel.read_cached_dataset("index_daily", "A")
        assert result["close"].tolist() == [1, 3]


def test_gap_history_uses_unadjusted_bars_and_fetches_missing_basics():
    days = ["20260601", "20260602", "20260603"]
    bars = pd.DataFrame({"ts_code": "A", "trade_date": days, "close": [2, 3, 4]})
    pro = MagicMock()
    pro.daily_basic.return_value = pd.DataFrame({"trade_date": [days[1]], "circ_mv": [123]})
    with patch.object(panel, "update_market_history", return_value={}) as update, patch.object(
            panel, "fetch_margin_summary", return_value=(None, None, "missing")), patch.object(panel, "upsert_market_history_rows"):
        panel.update_market_history_window(days[-1], days, bars, bars.tail(1), pro=pro,
                                          existing_dates={days[0]}, cache_enabled=False)
        assert update.call_count == 2
        day, unadjusted, basic = update.call_args_list[0].args
        assert day == days[1] and unadjusted["close"].tolist() == [3] and basic["circ_mv"].tolist() == [123]
        pro.daily_basic.assert_called_once()


def test_fetch_retry_and_cache_failure_keep_rows():
    pro = MagicMock()
    data = pd.DataFrame({"ts_code": ["A"], "trade_date": ["20260105"]})
    pro.daily.side_effect = [OSError("busy"), data]
    with patch.object(panel, "write_cached_frame", side_effect=OSError("disk full")), patch.object(panel.time, "sleep") as sleep:
        result = panel.fetch_by_trade_dates(pro, "daily", ["20260105"], "ts_code,trade_date", 0, True, True)
        assert result.equals(data)
        sleep.assert_called_once()


def test_get_date_range_validates_identifiers_and_normalizes_driver_values():
    conn = MagicMock()
    conn.cursor.return_value.__enter__.return_value.fetchone.return_value = (datetime(2020, 1, 2).date(), None)
    with patch.object(adapter, "BACKEND", adapter.Backend.POSTGRESQL), patch.object(
            adapter, "get_connection", return_value=contextlib.nullcontext(conn)):
        assert adapter.get_date_range("market_history", "date") == ("20200102", None)
        for table, col in [("other", "date"), ("stock_daily", "trade-date")]:
            try:
                adapter.get_date_range(table, col)
            except ValueError:
                continue
            raise AssertionError("invalid identifier accepted")


def test_build_panel_updates_history_before_adjustment_and_joins_trend_on_failure():
    dates = ["20260601", "20260602"]
    bars = pd.DataFrame({"ts_code": ["A", "A"], "trade_date": dates, "close": [1., 2.], "pre_close": [1., 1.]})
    adj = bars[["ts_code", "trade_date"]].assign(adj_factor=[1., 2.])
    args = panel.build_arg_parser().parse_args(["panel", "--asof", dates[-1], "--no-cache"])
    finished = threading.Event()
    def trend(*args):
        finished.set()
        return {}
    with contextlib.ExitStack() as stack:
        def stub(name, **options):
            return stack.enter_context(patch.object(panel, name, **options))
        stub("get_pro", return_value=object())
        stub("fetch_trade_dates", return_value=(dates[-1], dates))
        stub("fetch_by_trade_dates", side_effect=lambda pro, endpoint, *args: bars if endpoint == "daily" else pd.DataFrame())
        stub("fetch_adj_factors_by_trade_dates", return_value=adj)
        stub("fetch_stock_basic", return_value=pd.DataFrame())
        stub("fetch_index_daily", return_value=pd.DataFrame())
        stub("fetch_margin_summary", return_value=(None, None, None))
        stub("read_market_history_trade_dates", return_value=set())
        history = stub("update_market_history_window", return_value={})
        stub("build_market_trend", side_effect=trend)
        screen = stub("add_screening_features", side_effect=ValueError("screen failed"))
        try:
            panel.build_panel(args)
        except ValueError as exc:
            assert str(exc) == "screen failed"
        else:
            raise AssertionError("screening failure was swallowed")
        assert finished.is_set()
        assert history.call_args.args[2]["close"].tolist() == [1, 2]
        assert screen.call_args.args[0]["close"].tolist() == [.5, 2]


def test_runner_parallel_cards_wait_for_chart_and_reuse_context():
    barrier = threading.Barrier(4)
    ready = threading.Event()
    def chart(date):
        ready.set()
        return Path("chart.json")
    def card(date, *options):
        assert ready.is_set()
        barrier.wait(timeout=3)
        return {"available": False, "reason": "fixture"}
    with tempfile.TemporaryDirectory() as tmp, contextlib.ExitStack() as stack:
        folder = Path(tmp)
        stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
        stack.enter_context(patch.object(panel, "build_panel", return_value={"metadata": {"resolved_trade_date": "20260601"}}))
        stack.enter_context(patch.object(runner, "refresh_and_verify_market_chart_data", side_effect=chart))
        for name in ("build_trend_state_card", "build_extreme_state_card", "build_forward_odds_card", "build_concentration_card"):
            stack.enter_context(patch.object(runner, name, side_effect=card))
        report = stack.enter_context(patch.object(panel, "build_report_context", wraps=panel.build_report_context))
        assert runner.main(["--asof", "20260602", "--reports-dir", tmp, "--money-context-limit", "7",
                            "--context-out", str(folder / "custom" / "context.json")]) == 0
        report.assert_called_once()
        assert report.call_args.kwargs["money_limit"] == 7
        assert (folder / "module_context_20260601" / "module1_market_trend.json").exists()
        assert len(list(folder.glob("*.stderr.log"))) == 1


def test_monthly_pivot_only_uses_declared_lookback_and_reports_failed_fetches():
    bars = pd.DataFrame({"trade_date": ["20260529", "20260601", "20260601"], "ts_code": ["A", "A", "B"],
                         "close": [9., 11., 12.], "open": 9., "high": 12., "low": 8., "amount": 1000.,
                         "history_days": 200, "pct_chg": 10., "vol": 10.})
    monthly = pd.DataFrame({"trade_date": ["20250131", "20260227", "20260331", "20260430", "20260529"],
                            "high": [100., 10., 9., 9., 9.], "close": 9., "open": 9., "low": 8., "vol": 20.})
    with patch.object(panel, "fetch_stock_monthly", return_value={"A": monthly}) as fetch:
        result = panel.build_monthly_base_breakout_samples(bars, "20260601", 1, pro=object(), monthly_lookback_months=5,
                                                           fetch_workers=2, sleep=.25)
        assert fetch.call_args.args[-2:] == (2, .25)
        assert result["summary"]["survivors_failed"] == 1
        assert result["candidates"][0]["base_top_pivot"] == 10
        assert len(result["monthly_series_by_ts_code"]["A"]["records"]) == 5


def test_pool_shutdown_under_contention_leaves_mutex_free_and_slots_reusable():
    ready = threading.Barrier(3)
    release = threading.Event()
    waiting = threading.Event()
    draining = threading.Event()

    class ObservedSlots(threading.BoundedSemaphore):
        def acquire(self, *args, **kwargs):
            if threading.current_thread().name == "borrower":
                waiting.set()
            if threading.current_thread().name == "closer":
                draining.set()
            return super().acquire(*args, **kwargs)

    slots = ObservedSlots(2)
    pools = MagicMock()
    def create_pool(**kwargs):
        pool = MagicMock()
        pool.getconn.side_effect = lambda: MagicMock(closed=0)
        return pool
    pools.ThreadedConnectionPool.side_effect = create_pool

    def hold():
        with db_core.get_connection():
            ready.wait(timeout=3)
            assert release.wait(5)

    def borrow():
        threading.current_thread().name = "borrower"
        with db_core.get_connection():
            pass

    def close():
        threading.current_thread().name = "closer"
        db_core.close_pool()

    with patch.multiple(db_core, BACKEND=db_core.Backend.POSTGRESQL, PG_POOL_MAX=2,
                        _pg_pool=None, _pg_pool_mod=pools, _pool_slots=slots), ThreadPoolExecutor(4) as executor:
        holders = [executor.submit(hold) for _ in range(2)]
        ready.wait(timeout=3)
        old_pool = db_core._pg_pool
        try:
            borrower = executor.submit(borrow)
            assert waiting.wait(2)
            closer = executor.submit(close)
            assert draining.wait(2)
            assert db_core._pool_lock.acquire(timeout=1)
            db_core._pool_lock.release()
            old_pool.closeall.assert_not_called()
        finally:
            release.set()
        for future in [*holders, borrower, closer]:
            future.result(timeout=3)
        old_pool.closeall.assert_called_once()
        assert db_core._pool_slots is slots
        with db_core.get_connection():
            assert db_core._pg_pool is not old_pool


def test_date_normalization_preserves_frame_unless_inplace_requested():
    df = pd.DataFrame({"trade_date": ["2026-03-09"]})
    result = adapter._normalize_date_columns(df)
    assert result.iloc[0, 0] == "20260309" and df.iloc[0, 0] == "2026-03-09"
    assert adapter._normalize_date_columns(df, inplace=True) is df
    assert df.iloc[0, 0] == "20260309"


def test_nested_numpy_json_scalars():
    data = {"items": (np.float32(np.inf), np.float64(np.nan), np.float32(1.5), np.int32(8), np.bool_(True))}
    assert json.loads(runner._json_dumps(data)) == {"items": [None, None, 1.5, 8, True]}


def test_explicit_empty_recent_leaders_and_monthly_panel_without_history():
    evidence = {"money_effect_samples": {"candidates": [{"ts_code": "A"}]},
                "volume_decline_samples": {"candidates": [{"ts_code": "A"}]}}
    assert panel.build_assembled_checks(evidence)["m3_m4_overlap"]["count"] == 1
    evidence["recent_money_effect_leaders"] = []
    assert panel.build_assembled_checks(evidence)["m3_m4_overlap"]["count"] == 0
    target = pd.DataFrame({"ts_code": [None, "", "MISSING"], "trade_date": "20260601", "pct_chg": 10.,
                           "close": 10., "amount": 1000., "history_days": 200})
    history = target.tail(1).assign(ts_code="OTHER")
    monthly = pd.DataFrame({"trade_date": ["20260131", "20260228", "20260331"], "close": 8., "high": 9.})
    with patch.object(panel, "fetch_stock_monthly", return_value={"MISSING": monthly}) as fetch:
        result = panel.build_monthly_base_breakout_samples(history, "20260601", 3, pro=object(), target_panel=target)
        assert fetch.call_args.args[1] == ["MISSING"]
        assert result["candidates"] == []

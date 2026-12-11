# -*- coding: utf-8 -*-
"""前瞻轴的纯函数回归：不连库，用构造帧覆盖脉冲门槛、去重、发布门槛与措辞纪律。"""
from __future__ import annotations

import sys
import unittest
from contextlib import contextmanager
from unittest.mock import MagicMock, patch
from datetime import date, timedelta
from pathlib import Path

import numpy as np
import pandas as pd

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "scripts"))

import forward_odds as fo  # noqa: E402


def _frame(n: int = 900, seed: int = 7) -> pd.DataFrame:
    """造一段行为温和的市场帧，再由各用例往里打洞。"""
    rng = np.random.default_rng(seed)
    d0 = date(2021, 1, 4)
    dates = [d0 + timedelta(days=i) for i in range(n)]
    total = 5000
    rise = rng.integers(1800, 3200, n)
    return pd.DataFrame({
        "date": pd.to_datetime(dates),
        "rise": rise,
        "fall": total - rise - 100,
        "flat": np.full(n, 100),
        "limit_up": rng.integers(30, 90, n),
        "limit_down": rng.integers(3, 20, n),
        "amount": rng.normal(2.0e9, 4e7, n),
        "bench": 6000 + np.cumsum(rng.normal(0.0, 8.0, n)),
        "ref": 3500 + np.cumsum(rng.normal(0.0, 4.0, n)),
        "rzye": 2.0e12 + np.cumsum(rng.normal(0.0, 1e9, n)),
    })


class PulseGateTest(unittest.TestCase):
    def test_gate_requires_all_four_legs(self):
        raw = _frame()
        # 只把「上涨占比 + 跌停占比」打到极值，另两条腿不给：门槛必须不开
        for i in (700, 701):
            raw.loc[i, "rise"] = 300
            raw.loc[i, "fall"] = 4600
            raw.loc[i, "limit_down"] = 200
            raw.loc[i, "limit_up"] = 3000       # 涨跌停比远高于低位分位 → s3 不中
            raw.loc[i, "amount"] = 1.0e9        # 缩量 → s4 不中
        df = fo.add_features(raw)
        self.assertTrue(bool(df.at[700, "s1"]))
        self.assertTrue(bool(df.at[700, "s2"]))
        self.assertFalse(bool(df.at[700, "s3"]))
        self.assertFalse(bool(df.at[700, "s4"]))
        self.assertFalse(bool(df.at[700, "pulse_gate"]),
                         "四腿缺两条时门槛不得开——pulse 是合取，不是打分")

    def test_gate_opens_when_all_four_hit(self):
        raw = _frame()
        i = 700
        raw.loc[i, "rise"] = 300
        raw.loc[i, "fall"] = 4600
        raw.loc[i, "limit_down"] = 200
        raw.loc[i, "limit_up"] = 2
        raw.loc[i, "amount"] = 3.0e9
        df = fo.add_features(raw)
        for leg in ("s1", "s2", "s3", "s4"):
            self.assertTrue(bool(df.at[i, leg]), f"{leg} 应命中")
        self.assertTrue(bool(df.at[i, "pulse_gate"]))
        self.assertEqual(int(df.at[i, "pulse_legs"]), 4)

    def test_pulse_not_ready_before_rolling_window(self):
        df = fo.add_features(_frame())
        self.assertFalse(bool(df.at[10, "pulse_ready"]),
                         "滚动分位没攒满时不得给出脉冲读数")

    def test_rolling_percentile_excludes_today(self):
        """分位必须只用信号日之前的历史——含当日就是前视。"""
        s = pd.Series(list(range(fo.ROLL_MIN + 1)), dtype=float)
        pct = fo._rolling_pct_rank(s)
        # 末位是历史最大值，排除当日后分位应为 1.0（严格大于此前所有值）
        self.assertEqual(pct.iloc[-1], 1.0)

    def test_limit_down_zero_does_not_poison_window(self):
        raw = _frame()
        raw.loc[100:400, "limit_down"] = 0
        df = fo.add_features(raw)
        self.assertTrue(df["lu_ld_ratio"].notna().all(), "跌停为 0 不得产生 NaN 比值")
        self.assertTrue(bool(df.at[700, "pulse_ready"]))

    def test_historical_asof_discards_future_rows_before_labeling(self):
        raw = _frame(310)
        asof = raw.at[300, "date"].date()
        df = fo._features_through_asof(raw, asof)
        self.assertEqual(df.at[len(df) - 1, "date"].date(), asof)
        self.assertTrue(pd.isna(df.at[len(df) - 1, "fwd1"]))
        self.assertTrue(pd.isna(df.at[len(df) - 1, "fwd5"]))
        self.assertTrue(pd.isna(df.at[len(df) - 1, "max3"]))

    def test_incomplete_forward_windows_remain_missing(self):
        df = fo.add_features(_frame(310))
        last = len(df) - 1
        for i in range(last - fo.PATH_WINDOW + 1, last + 1):
            self.assertTrue(pd.isna(df.at[i, f"max{fo.PATH_WINDOW}"]))
            self.assertTrue(pd.isna(df.at[i, f"min{fo.PATH_WINDOW}"]))
        self.assertTrue(pd.notna(df.at[last - fo.PATH_WINDOW, f"max{fo.PATH_WINDOW}"]))
        self.assertTrue(pd.isna(df.at[last, "next_breadth_up"]),
                        "没有次日行情时不得把广度伪造成 0")


class DedupTest(unittest.TestCase):
    def test_cluster_collapses_to_first_day(self):
        self.assertEqual(fo.dedup_events([10, 11, 12, 30, 31]), [10, 30])

    def test_gap_boundary_is_inclusive(self):
        self.assertEqual(fo.dedup_events([0, fo.DEDUP_GAP]), [0, fo.DEDUP_GAP])
        self.assertEqual(fo.dedup_events([0, fo.DEDUP_GAP - 1]), [0])


class PublishGateTest(unittest.TestCase):
    @staticmethod
    def _entry(events: int, p_mean: float, means: tuple,
               completed: dict = None) -> dict:
        completed = completed or {}
        return {
            "sample": {"events": events},
            "horizons": [
                {"horizon_days": n, "n": completed.get(n, events),
                 "permutation": {"p_mean": p_mean}}
                for n in fo.HORIZONS
            ],
            "subsample": [
                {"label": lbl, "events": 5,
                 "horizons": [{"horizon_days": n, "n": 5, "mean_pct": m}
                              for n, m in zip(fo.HORIZONS, group)]}
                for lbl, group in zip(("~2023", "2024~"), means)
            ],
        }

    def test_all_three_gates_pass(self):
        ok, detail = fo._publish_gate(
            self._entry(14, 0.001, ((1.0, 2.0, 3.0, 2.5), (1.2, 1.9, 3.5, 2.3))))
        self.assertTrue(ok)
        self.assertTrue(detail["min_events"]["pass"])

    def test_thin_sample_blocks_publication(self):
        ok, detail = fo._publish_gate(
            self._entry(5, 0.001, ((1.0, 2.0, 3.0, 2.5), (1.2, 1.9, 3.5, 2.3))))
        self.assertFalse(ok)
        self.assertFalse(detail["min_events"]["pass"])

    def test_subsample_disagreement_blocks_publication(self):
        ok, detail = fo._publish_gate(
            self._entry(14, 0.001, ((-1.0, -2.0, -3.0, -2.5), (1.2, 1.9, 3.5, 2.3))))
        self.assertFalse(ok)
        self.assertEqual(detail["subsample_consistent"]["horizons"], [])

    def test_weak_permutation_blocks_publication(self):
        ok, detail = fo._publish_gate(
            self._entry(14, 0.42, ((1.0, 2.0, 3.0, 2.5), (1.2, 1.9, 3.5, 2.3))))
        self.assertFalse(ok)
        self.assertFalse(detail["permutation"]["pass"])

    def test_only_consistent_horizons_are_quotable(self):
        """+1 日在子样本里翻负时不得进可引用视窗清单。"""
        ok, detail = fo._publish_gate(
            self._entry(14, 0.001, ((-0.1, 2.0, 3.0, 2.5), (1.4, 1.9, 3.5, 2.3))))
        self.assertTrue(ok)
        self.assertNotIn(1, detail["subsample_consistent"]["horizons"])
        self.assertEqual(detail["subsample_consistent"]["horizons"], [2, 3, 5])
        self.assertEqual(detail["publishable_horizons"], [2, 3, 5])

    def test_incomplete_horizon_below_minimum_is_not_quotable(self):
        ok, detail = fo._publish_gate(self._entry(
            14, 0.001,
            ((-0.1, 2.0, 3.0, 2.5), (1.4, 1.9, 3.5, 2.3)),
            completed={1: 14, 2: 14, 3: 11, 5: 11},
        ))
        self.assertTrue(ok, "+2 日仍满足完整发布门槛")
        self.assertEqual(detail["publishable_horizons"], [2])
        self.assertNotIn(3, detail["min_events"]["horizons"])

    def test_different_horizons_cannot_jointly_satisfy_the_gate(self):
        entry = self._entry(
            14, 0.42,
            ((-0.1, 2.0, 3.0, 2.5), (1.4, 1.9, 3.5, 2.3)),
        )
        # +1 日只有置换显著、但子样本方向不一致；其余视窗只有子样本一致。
        entry["horizons"][0]["permutation"]["p_mean"] = 0.001
        ok, detail = fo._publish_gate(entry)
        self.assertFalse(ok)
        self.assertEqual(detail["publishable_horizons"], [])


class TopSideTest(unittest.TestCase):
    def test_top_signals_are_never_publishable(self):
        raw = _frame()
        df = fo.add_features(raw)
        valid = df["pulse_ready"]
        rng = np.random.default_rng(1)
        specs = [s for s in fo._signal_masks(df) if s["side"] == "top"]
        self.assertTrue(specs, "顶部侧信号不得为空")
        for spec in specs:
            entry = fo.evaluate_signal(df, spec, valid, rng, full=False)
            if not entry.get("available"):
                continue
            self.assertFalse(entry["publishable"],
                             f"{spec['key']} 顶部侧一律不可发布")
            self.assertNotIn("horizons", entry, "顶部侧不得输出方向分布")
            self.assertIn("drawdown", entry, "顶部侧必须输出回撤风险分布")
            self.assertIn("direction_note", entry)


# ---------------------------------------------------------------------------
# 契约层：前瞻轴的三条硬纪律必须被机器拦住，靠 review 抓不稳
# ---------------------------------------------------------------------------
sys.path.insert(0, str(HERE.parents[1] / "shared"))

import dms_output_contract as doc  # noqa: E402


def _sections(sentiment_body: str) -> dict:
    return {"sentiment_trend": doc.MarkdownSection(
        level=3, title="情绪趋势", stripped="情绪趋势", body=sentiment_body)}


def _evidence(gate: bool, publishable: bool, events: int = 14,
              horizon_n: int = 13, publishable_horizons=(3,)) -> dict:
    return {
        "forward_odds": {
            "available": True,
            "pulse": {"available": True, "gate": gate, "legs_hit": 4 if gate else 2},
            "signals": [{
                "key": "pulse_gate",
                "publishable": publishable,
                "sample": {"events": events},
                "horizons": [{"horizon_days": 3, "n": horizon_n}],
                "gate_detail": {
                    "publishable_horizons": list(publishable_horizons) if publishable else [],
                },
            }],
        }
    }


class ForwardAxisContractTest(unittest.TestCase):
    def test_missing_axis_line_is_caught(self):
        problems: list = []
        doc._validate_forward_axis(_sections("今日缩量下跌。"), _evidence(False, False), problems)
        self.assertTrue(any("情绪脉冲 line is missing" in p for p in problems))

    def test_unsupported_trigger_claim_is_caught(self):
        problems: list = []
        body = "- **前瞻轴**：情绪脉冲 未全中 2/4\n\n==趋势判断：情绪脉冲触发。=="
        doc._validate_forward_axis(_sections(body), _evidence(False, False), problems)
        self.assertTrue(any("情绪脉冲触发" in p for p in problems),
                        "门槛没开却写了判断词，必须拦住")

    def test_probability_without_sample_size_is_caught(self):
        problems: list = []
        body = "- **前瞻轴**：情绪脉冲 四腿全中\n\n==趋势判断：情绪脉冲触发，+3 日 84.6% 收涨。=="
        doc._validate_forward_axis(_sections(body), _evidence(True, True, events=14), problems)
        self.assertTrue(any("sample size" in p for p in problems),
                        "概率不带样本量就是断言不是证据")

    def test_well_formed_reading_passes(self):
        problems: list = []
        body = ("- **前瞻轴**：情绪脉冲 四腿全中\n\n"
                "==趋势判断：情绪脉冲触发——历史上 13 次同类日之后，+3 日 84.6% 收涨、"
                "均值 +3.40%，全样本基准 52.5% / +0.06%。==")
        detail = doc._validate_forward_axis(_sections(body), _evidence(True, True, 14), problems)
        self.assertEqual(problems, [])
        self.assertTrue(detail["sample_size_cited"])

    def test_compact_chinese_sample_size_passes(self):
        problems: list = []
        body = "情绪脉冲四腿全中；历史上13次同类日之后，+3 日有 84.6% 收涨。"
        detail = doc._validate_forward_axis(_sections(body), _evidence(True, True, 14), problems)
        self.assertEqual(problems, [])
        self.assertTrue(detail["sample_size_cited"])

    def test_effective_horizon_sample_phrasing_passes(self):
        problems: list = []
        body = "情绪脉冲四腿全中；历史上 13 次已完成 +3 日观察的同类日中，84.6% 收涨。"
        detail = doc._validate_forward_axis(_sections(body), _evidence(True, True, 14), problems)
        self.assertEqual(problems, [])
        self.assertTrue(detail["sample_size_cited"])

    def test_unrelated_standalone_number_is_not_a_sample_size(self):
        problems: list = []
        body = "情绪脉冲四腿全中；当日另有 14 家跌停，+3 日历史上涨率为 84.6%。"
        detail = doc._validate_forward_axis(_sections(body), _evidence(True, True, 14), problems)
        self.assertFalse(detail["sample_size_cited"])
        self.assertTrue(any("sample size" in p for p in problems))

    def test_total_event_count_cannot_replace_horizon_sample_size(self):
        problems: list = []
        body = "情绪脉冲四腿全中；历史上14次同类日之后，+3 日有 84.6% 收涨。"
        detail = doc._validate_forward_axis(
            _sections(body), _evidence(True, True, events=14, horizon_n=13), problems
        )
        self.assertFalse(detail["sample_size_cited"])
        self.assertEqual(detail["required_sample_sizes"], {"+3": 13})

    def test_non_publishable_horizon_is_caught(self):
        problems: list = []
        body = "情绪脉冲四腿全中；历史上13次同类日之后，+3 日有 84.6% 收涨。"
        detail = doc._validate_forward_axis(
            _sections(body),
            _evidence(True, True, horizon_n=13, publishable_horizons=(2,)),
            problems,
        )
        self.assertEqual(detail["unsupported_horizons"], [3])
        self.assertTrue(any("non-publishable horizons" in p for p in problems))

    def test_horizon_absent_from_evidence_is_caught(self):
        problems: list = []
        body = "情绪脉冲四腿全中；历史上13次同类日之后，+10 日有 84.6% 收涨。"
        detail = doc._validate_forward_axis(_sections(body), _evidence(True, True), problems)
        self.assertEqual(detail["unknown_horizons"], [10])
        self.assertTrue(any("absent from evidence" in p for p in problems))

    def test_legacy_evidence_uses_subsample_horizon_fallback(self):
        problems: list = []
        evidence = _evidence(True, True, horizon_n=13)
        signal = evidence["forward_odds"]["signals"][0]
        signal["gate_detail"] = {"subsample_consistent": {"horizons": [3]}}
        body = "情绪脉冲四腿全中；历史上13次同类日之后，+3 日有 84.6% 收涨。"
        detail = doc._validate_forward_axis(_sections(body), evidence, problems)
        self.assertEqual(problems, [])
        self.assertEqual(detail["publishable_horizons_source"], "legacy_subsample_fallback")

    def test_card_absent_skips_check(self):
        problems: list = []
        detail = doc._validate_forward_axis(_sections("今日缩量下跌。"), {}, problems)
        self.assertEqual(problems, [], "没有前瞻轴读数的旧报告不得因此失败")
        self.assertFalse(detail["checked"])


class ForecastPhrasingTest(unittest.TestCase):
    def test_bare_probability_claims_are_forbidden(self):
        for text in ("后市大概率反弹", "多半会上涨", "基本上要走强"):
            self.assertTrue(
                doc._FORBIDDEN_FORECAST_PATTERNS["bare_probability_claim"].search(text),
                f"{text!r} 应被拦截")

    def test_imminent_move_claims_are_forbidden(self):
        for text in ("反弹在即", "见底确认", "拐点已至"):
            self.assertTrue(
                doc._FORBIDDEN_FORECAST_PATTERNS["imminent_move_claim"].search(text),
                f"{text!r} 应被拦截")

    def test_conditional_distribution_phrasing_passes(self):
        text = "历史上 13 次已完成 +3 日观察的同类日中，84.6% 收涨、均值 +3.40%（全样本基准 52.5%）。"
        for pattern in doc._FORBIDDEN_FORECAST_PATTERNS.values():
            self.assertIsNone(pattern.search(text), "合规的条件分布写法不得被误伤")


# ---------------------------------------------------------------------------
# 图表层：三根轴合并到一条日期轴，缺轴要能少画一行而不是整张图塌掉
# ---------------------------------------------------------------------------
sys.path.insert(0, str(HERE.parents[0] / "scripts"))

import render_report_html as rr  # noqa: E402


def _timeline_evidence(with_pulse: bool = True) -> dict:
    ev = {
        "trend_state_card": {
            "available": True, "data_through": "2026-08-21",
            "history": [{"date": f"2026-08-{d:02d}", "state": "谨慎"} for d in (19, 20, 21)],
        },
        "extreme_state": {
            "available": True, "washout": {"max_score": 6}, "top": {"max_score": 5},
            "recent": [{"date": f"2026-08-{d:02d}", "washout": 2, "top": 0} for d in (19, 20, 21)],
        },
    }
    if with_pulse:
        ev["forward_odds"] = {
            "available": True, "max_legs": 4, "data_through": "2026-08-21",
            "pulse_history": [
                {"date": "2026-08-19", "legs": 4, "gate": True},
                {"date": "2026-08-20", "legs": 0, "gate": False},
                {"date": "2026-08-21", "legs": 0, "gate": False},
            ],
        }
    return ev


class StateTimelinePayloadTest(unittest.TestCase):
    def test_pulse_axis_joins_the_shared_date_axis(self):
        p = rr.extract_state_timeline_payload(_timeline_evidence())
        self.assertEqual(len(p["pulse"]), 3)
        self.assertEqual(p["pulse_max"], 4)
        self.assertEqual([x["date"] for x in p["pulse"] if x["gate"]], ["2026-08-19"])

    def test_payload_is_capped_at_the_shared_100_day_chart_window(self):
        ev = _timeline_evidence()
        for key, field in (("trend_state_card", "history"), ("extreme_state", "recent"),
                           ("forward_odds", "pulse_history")):
            template = ev[key][field][-1]
            ev[key][field] = [
                {**template, "date": str(date(2025, 1, 1) + timedelta(days=i))}
                for i in range(250)
            ]
        p = rr.extract_state_timeline_payload(ev)
        self.assertEqual(p["display_days"], rr.CARD_TIMELINE_DISPLAY_DAYS)
        self.assertEqual(len(p["states"]), rr.CARD_TIMELINE_DISPLAY_DAYS)
        self.assertEqual(len(p["scores"]), rr.CARD_TIMELINE_DISPLAY_DAYS)
        self.assertEqual(len(p["pulse"]), rr.CARD_TIMELINE_DISPLAY_DAYS)
        self.assertEqual(p["states"][0]["date"], str(date(2025, 1, 1) + timedelta(days=150)))

    def test_missing_forward_axis_degrades_to_two_axes(self):
        p = rr.extract_state_timeline_payload(_timeline_evidence(with_pulse=False))
        self.assertEqual(p["pulse"], [], "没有前瞻轴时只少画一行，不得整张图返回 None")
        self.assertTrue(p["states"] and p["scores"])

    def test_pulse_only_evidence_still_charts(self):
        ev = {"forward_odds": _timeline_evidence()["forward_odds"]}
        p = rr.extract_state_timeline_payload(ev)
        self.assertIsNotNone(p)
        self.assertEqual(len(p["pulse"]), 3)
        self.assertEqual(p["states"], [])

    def test_all_axes_absent_returns_none(self):
        self.assertIsNone(rr.extract_state_timeline_payload({}))

    def test_unavailable_forward_card_is_ignored(self):
        ev = _timeline_evidence()
        ev["forward_odds"]["available"] = False
        p = rr.extract_state_timeline_payload(ev)
        self.assertEqual(p["pulse"], [])

    def test_non_gate_pulse_height_is_not_scaled_by_leg_count(self):
        self.assertNotIn("p.legs / pulseMax", rr.STATE_TIMELINE_JS)
        self.assertIn("const h = full ? barH", rr.STATE_TIMELINE_JS)


class ExtremeStateSchemaTest(unittest.TestCase):
    def test_existing_table_gets_index_source_migration(self):
        import extreme_state_card as esc

        statements = []

        class Cursor:
            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

            def execute(self, sql, *_args):
                statements.append(sql)

            def fetchone(self):
                return None

        class Connection:
            @staticmethod
            def cursor():
                return Cursor()

        esc.ensure_table(Connection())
        self.assertTrue(any(
            "ADD COLUMN IF NOT EXISTS index_source" in sql for sql in statements
        ))


class HistoryWindowTest(unittest.TestCase):
    def test_all_four_card_charts_share_the_same_window_length(self):
        """四张机判卡的轨迹图统一为 100 个交易日，否则同轴图会左右错位。"""
        import extreme_state_card as esc
        import trend_state_card as tsc
        import turnover_concentration as tc
        self.assertEqual(fo.HISTORY_DAYS, 100)
        self.assertEqual(esc.HISTORY_DAYS, fo.HISTORY_DAYS)
        self.assertEqual(tsc.HISTORY_DAYS, fo.HISTORY_DAYS)
        self.assertEqual(tc.RECENT_DAYS, fo.HISTORY_DAYS)


class WindowAndSamplingTest(unittest.TestCase):
    def test_rank_and_quantile_use_same_finite_prior_window(self):
        s = pd.Series(np.tile(np.arange(17), 35), dtype=float)
        s.iloc[::53] = np.nan
        s.iloc[420] = np.inf
        ranks, quantiles = fo._rolling_pct_rank(s), fo._rolling_quantile(s, .05)
        for i in range(len(s)):
            prior = s.iloc[max(0, i - fo.ROLL_WINDOW):i]
            prior = prior[np.isfinite(prior)]
            if len(prior) < fo.ROLL_MIN:
                self.assertTrue(np.isnan(ranks[i]) and np.isnan(quantiles[i]))
                continue
            self.assertAlmostEqual(quantiles[i], prior.quantile(.05))
            if np.isfinite(s[i]):
                self.assertAlmostEqual(ranks[i], (prior < s[i]).mean())
            else:
                self.assertTrue(np.isnan(ranks[i]))

    def test_pulse_requires_all_readings(self):
        raw = _frame(600)
        raw.loc[300:319, "amount"] = 0
        raw.loc[450, ["rise", "fall", "flat"]] = 0
        raw.loc[460, "limit_down"] = np.nan
        raw.loc[470, "amount"] = np.inf
        df = fo.add_features(raw)
        self.assertFalse(df.loc[[320, 450, 460, 470], "pulse_ready"].any())
        self.assertFalse(df["bench_high20_10d"].iloc[:9].any())

    def test_raw_events_at_tail_do_not_count_as_mature_drawdowns(self):
        df = fo.add_features(_frame(600))
        valid = df["pulse_ready"]
        mask = pd.Series(False, index=df.index)
        mask.iloc[-1] = True
        spec = {"key": "x", "label": "x", "side": "top", "note": "", "mask": mask}
        entry = fo.evaluate_signal(df, spec, valid, np.random.default_rng(1), False)
        self.assertEqual(entry["sample"]["events"], 1)
        self.assertEqual(entry["gate_detail"]["min_events"]["actual"], 0)

    def test_compute_runs_between_read_and_write_connections(self):
        events = []
        @contextmanager
        def connection():
            events.append("open")
            yield object()
            events.append("close")
        def compute(*_):
            events.append("compute")
            return {"available": True}
        with patch.object(fo, "get_connection", connection), patch.object(fo, "BACKEND", object()), \
             patch.object(fo, "load_market_frame", return_value=_frame(1)), \
             patch.object(fo, "_compute", compute), patch.object(fo, "_persist"):
            self.assertTrue(fo.build_block("20230101")["available"])
        self.assertEqual(events, ["open", "close", "compute", "open", "close"])
        conn = MagicMock()
        conn.cursor.side_effect = RuntimeError("fixture write error")
        with patch("builtins.print"):
            fo._persist(conn, {"available": True})
        conn.rollback.assert_called_once_with()

    def test_sampling_no_replacement_and_plus_one_floor(self):
        pool = np.arange(100.)
        for k in (3, 75):
            observed = np.full(k, pool[-1])
            stats = fo.permutation_p(observed, pool, np.random.default_rng(1))
            self.assertEqual(stats["p_mean"], round(1 / (fo.PERM_DRAWS + 1), 6))
            self.assertEqual(stats, fo.permutation_p(observed, pool, np.random.default_rng(1)))


if __name__ == "__main__":
    unittest.main()

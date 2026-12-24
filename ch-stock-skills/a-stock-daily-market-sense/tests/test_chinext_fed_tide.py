"""Offline regression: day alignment, flow reconciliation, rolling windows and HTML."""
from __future__ import annotations

import csv
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import chinext_fed_tide as t
import render_report_html as render
from dms_output_contract import _evidence_number_forms
from html_report import HtmlReportBuilder, SectionContract, SectionSpec
from html_report.render_check import _browser_launch_options


def seed_events():
    with (t.REF / "fed_target_history.csv").open() as f:
        return {r["effective"]: [r["announced_et"],int(r["delta_bp"]),float(r["upper"])]
                for r in csv.DictReader(f)}


def fixture():
    flows = pd.read_csv(t.REF / "chinext_flow_history.csv", dtype={"trade_date": str})
    days = flows.trade_date
    ix = pd.DataFrame(dict(ts_code=t.INDEX, trade_date=days, amount=flows.amount,
                           open=1000., high=1100., low=990., close=1040.))
    cal = pd.DataFrame(dict(cal_date=days, is_open=1))
    return ix, cal


def evidence(block):
    return {"market_trend": {"indices": {"chinext": {"fed_tide": block, "trade_date": block["as_of"]}}}}


def sample(through="20261223"):
    prices = t.price_window(*fixture(), through)
    return t.compute(prices, t.load_flows(None, prices, None), seed_events())


class TideTest(unittest.TestCase):
    def test_verified_history_and_unverified_day(self):
        with patch.object(t, "_get", side_effect=TimeoutError):
            b = t.load_policy("20261203", None)
            self.assertEqual(max(b), "20260917")
            with self.assertRaises(TimeoutError):
                t.load_policy("20261224", None)
            with self.assertRaises(TimeoutError):
                t.load_policy("20261223", None, refresh=True)

    def test_sessions_and_cutoff(self):
        b = sample()
        self.assertEqual((b["data_quality"]["start"], len(b["daily_series"])), ("20211224",1211))
        self.assertEqual([p["count"] for p in b["tide_periods"]], [0,11,6,2])
        self.assertEqual(b["rate_events"][-1]["trade_date"], "20261210")
        self.assertEqual(b["latest"]["upper"], 4.25)
        early = sample("20261203")
        self.assertEqual(early["latest"]["upper"], 4.0)
        self.assertEqual(len(early["rate_events"]),18)
        self.assertTrue(all(row["trade_date"] <= early["as_of"] for row in early["daily_series"]))

    def test_ohlc_weight_and_missing(self):
        prices = t.price_window(*fixture(), "20261223").iloc[:21].copy()
        prices.iloc[0] = [1100,1200,1100,1200,10]
        flows = pd.Series([1.,-2.]+[0.]*19,index=prices.index)
        block = t.compute(prices,flows,seed_events())
        first,last=block["daily_series"]
        self.assertAlmostEqual(first["center"], (1150+2*1032.5)/3,places=5)
        self.assertAlmostEqual(last["center"],1032.5)
        self.assertAlmostEqual(last["deviation_pct"],100*(1040/1032.5-1),places=5)
        for bad in (flows*0, flows.replace(-2.,np.nan),flows.iloc[1:]):
            with self.assertRaises(t.DataGap):
                t.compute(prices,bad,seed_events())

    def test_holiday_and_first_display_session(self):
        ix,cal=fixture()
        prices=t.price_window(ix,cal,"20261223")
        # US Sep 30 14:00 EDT is Oct 1 02:00 in Shanghai, during Golden Week.
        policy={"20200316":["202003151700",-100,.25],"20241001":["202409301400",25,.5]}
        start=prices.index.get_loc("20241008")
        for offset,n in [(0,1),(1,0)]:
            frame=prices.iloc[start-19+offset:start+4]
            b=t.compute(frame,pd.Series(1.,index=frame.index),policy)
            self.assertEqual(len(b["rate_events"]),n)
            self.assertEqual(b["daily_series"][0]["upper"],.5)
            self.assertEqual(b["tide_periods"][0]["count"],n)
            if n:
                self.assertEqual(b["rate_events"][0]["announced_cn"],"2024-10-01T02:00+08:00")
        self.assertEqual(t.policy_states(seed_events())[-1]["clock"].hour,3)

    def test_day_flow_suspension_and_signed_sum(self):
        codes=[f"30{i:04d}.SZ" for i in range(100)]
        pro=Mock()
        date="20261223"
        pro.daily.return_value=pd.DataFrame(dict(trade_date=date,ts_code=codes[:-1],amount=10.))
        pro.suspend_d.return_value=pd.DataFrame([dict(trade_date=date,ts_code=codes[-1],suspend_type="S")])
        mf=pd.DataFrame(dict(trade_date=date,ts_code=codes[:-1],net_mf_amount=[5,-8]+[0]*97))
        pro.moneyflow.return_value=mf
        self.assertEqual(t.day_flow(pro,date,set(codes),990.)["net_mf_amount"],-3)
        with self.assertRaisesRegex(t.DataGap,"成交额"):
            t.day_flow(pro,date,set(codes),1000.)
        pro.moneyflow.return_value=mf.iloc[1:]
        with self.assertRaisesRegex(t.DataGap,"净流入"):
            t.day_flow(pro,date,set(codes),990.)
        pro.suspend_d.return_value=pro.suspend_d.return_value.iloc[:0]
        with self.assertRaisesRegex(t.DataGap,"停牌"):
            t.day_flow(pro,date,set(codes),990.)

    def test_latest_members_are_not_backfilled(self):
        snapshot=("20261223",{"future"})
        groups=[("20240812","20241213",{"replacement"}),("20240617","20241213",{"old"})]
        self.assertEqual(t._universe(None,"20240812",snapshot,groups),{"replacement"})
        self.assertEqual(t._universe(None,"20240809",snapshot,groups),{"old"})
        self.assertEqual(t._universe(None,"20261222",snapshot,groups,{"prior"}),{"prior"})

    def test_incremental_cache_and_refresh(self):
        prices=pd.DataFrame({"amount":[100.]},index=["20270201"])
        with TemporaryDirectory() as tmp, patch.object(t,"_latest_roster",return_value=("20270201",{"test"})), \
                patch.object(t,"day_flow",return_value={"amount":100.,"net_mf_amount":-42.,"traded":100}) as fetch:
            for refresh in [False,False,True]:
                self.assertEqual(t.load_flows(None, prices, Path(tmp), refresh).iloc[0],-42.)
            self.assertEqual(fetch.call_count,2)

    def test_feed_changes(self):
        page="""<h4>2027</h4><tbody>
        <tr><td>March 11</td><td>0</td><td>25</td><td>3.75-4.00</td></tr>
        <tr><td>May 13</td><td>0</td><td>25</td><td>3.50-3.75</td></tr></tbody>"""
        self.assertEqual(t.parse_targets(page,"20270311"),{"20270311":(-25,4.)})
        with patch.object(t,"_get") as get:
            get.return_value.text="Federal Reserve issues FOMC statement. For release at 2:00 p.m. EST"
            self.assertEqual(t._new_release("20270311","/newsevents/pressreleases/monetary20270310a.htm"),
                             "202703101400")
        with self.assertRaises(t.DataGap):
            t.policy_states({"20260917":["202609161400",25,4.],"20261210":["202612091400",-25,4.25]})

    def test_failure_is_isolated_and_observations_are_display_only(self):
        ix,cal=fixture()
        with patch.object(t,"load_policy",side_effect=TimeoutError("do not expose provider details")):
            b=t.build(None,"20261223",lambda *a,**k:ix,lambda *a,**k:cal,False)
        self.assertFalse(b["available"])
        self.assertIn("联储利率",b["reason"])
        self.assertNotIn("expose",b["reason"])
        self.assertIsNone(render.extract_fed_tide({},None))
        data=evidence(sample())
        self.assertFalse(render.extract_fed_tide(data,"20261203")["available"])
        self.assertFalse(_evidence_number_forms(data))
        ix=ix.iloc[:-1]
        with self.assertRaises(t.DataGap):
            t.price_window(ix,cal,"20261223")

    def test_real_browser(self):
        from playwright.sync_api import sync_playwright
        with sync_playwright() as pw:
            browser=pw.chromium.launch(**_browser_launch_options())
            page=browser.new_page(viewport={"width":390,"height":844})
            for block in (sample(),dict(available=False,as_of="20261223",reason="资金流缺失")):
                builder=HtmlReportBuilder(title="测试",font_links=False,extra_css=render.MARKET_SENSE_EXTRA_CSS,
                    contract=SectionContract(version="test/1",sections=[SectionSpec("index_trend",["指数趋势"],level=3)]))
                render.register_fed_tide(builder,evidence(block),"20261223")
                page.set_content(builder.render("## 2.2 指数趋势\n\n| 指数 | 点位 |\n|---|---|\n| 创业板指 | 1040 |\n"))
                self.assertEqual(page.locator("html").get_attribute("data-render-status"),"ok")
                self.assertEqual(page.locator(".fed-tide").count(),1)
                if block["available"]:
                    self.assertEqual(page.locator(".tide-change").count(),19)
                    self.assertEqual(page.locator(".tide-phase").count(),4)
                    self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= innerWidth"))
                    scroll=page.locator(".tide-scroll")
                    scroll.press("ArrowLeft")
                    self.assertIn("2026-12-22",page.locator(".tide-tip").text_content())
                    scroll.press("Home")
                    self.assertIn("2021-12-24",page.locator(".tide-tip").text_content())
                else:
                    self.assertEqual(page.locator(".fed-tide svg").count(),0)
                    self.assertIn("资金流缺失",page.locator(".fed-tide").inner_text())
            browser.close()

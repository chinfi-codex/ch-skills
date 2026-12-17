"""GPU 指数迁移回归测试。只用合成数据、内存数据库和模拟 MCP。"""
from __future__ import annotations

import io
import json
import os
import sqlite3
import sys
import tempfile
import unittest
from urllib.parse import parse_qs, urlsplit
from contextlib import redirect_stderr
from pathlib import Path
from unittest.mock import MagicMock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import backfill
import collect
import collector_ornn as archive
import collector_silicondata as sd
import db_adapter as db
import metrics
import silicondata_login as oauth
from collector_base import CollectorError, price_row
from gpu_catalog import load_catalog
from render_report_html import render_price_panel


class SiliconDataTest(unittest.TestCase):
    def setUp(self):
        self.cfg = collect.load_sources()["sources"]["silicondata"]
        self.args = {"gpu": "h100", "index_version": "neo",
                     "starting_date": "2026-12-11", "ending_date": "2026-12-14"}
        self.data = {"gpu": "H100", "index_version": "neo",
                     "indexes": {"2026-12-11": 2, "2026-12-14": "2.50"}}

    def test_no_old_live_api_and_auth_failure_no_fallback(self):
        self.assertNotIn("ornn", collect.API_COLLECTORS)
        self.assertNotIn("ornn", collect.load_sources()["sources"])
        with patch.object(sys, "argv", ["collect", "--sources", "ornn"]), \
                redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            collect.main()
        with patch.dict(os.environ, {"SILICONDATA_MCP_TOKEN": ""}), \
                patch.object(sd.requests, "post") as post, self.assertRaises(sd.AuthError):
            sd.collect(self.cfg, None, "2026-12-14")
        post.assert_not_called()

    def test_client_denied_never_logs_secret(self):
        for status in (401, 403):
            with patch.object(sd.requests, "post") as post, self.assertRaises(sd.AuthError) as err:
                post.return_value.__enter__.return_value.status_code = status
                sd.IndexClient("private-test-token", 1).connect()
            self.assertNotIn("private-test-token", str(err.exception))
            self.assertFalse(post.call_args.kwargs["allow_redirects"])

    def test_browser_login_is_explicit_scoped_and_uses_pkce(self):
        def callback(state, launch):
            launch("http://localhost:34567/callback")
            params = parse_qs(urlsplit(browser.call_args.args[0]).query)
            self.assertEqual(params["resource"], [sd.URL])
            self.assertEqual(params["state"], [state])
            self.assertEqual(params["scope"], ["gpu_index:read"])
            self.assertEqual(params["code_challenge_method"], ["S256"])
            self.assertNotIn("client_secret", params)
            self.assertNotIn("code_verifier", params)
            return "synthetic-code"

        with patch.object(oauth.webbrowser, "open", return_value=True) as browser, \
                patch.object(oauth, "_post") as post, patch.object(oauth, "_code", side_effect=callback):
            post.side_effect = [{"client_id": "id", "client_secret": "unit-test"},
                                {"access_token": "example", "token_type": "Bearer"}]
            self.assertEqual(oauth.login(), "example")
            self.assertEqual(post.call_args.args[0], "/token")
            self.assertEqual(post.call_args.kwargs["data"]["code"], "synthetic-code")
            self.assertIn("code_verifier", post.call_args.kwargs["data"])
        with patch.object(sys, "argv", ["backfill", "--login"]), \
                redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            backfill.main()

    def test_mcp_rejects_unsupported_family_before_request(self):
        client = sd.IndexClient("test-token", 1)
        client.gpus = {"H100": "h100"}
        with patch.object(client, "rpc") as rpc, self.assertRaises(CollectorError):
            client.get_index(dict(self.args, gpu="B300"))
        rpc.assert_not_called()

    def test_json_rpc_discovery_sse_and_markets(self):
        calls = []

        def server(url, **kwargs):
            self.assertEqual(url, sd.URL)
            msg = kwargs["json"]
            method = msg["method"]
            response = MagicMock()
            response.__enter__.return_value = response
            response.status_code = 200
            response.headers = {}
            if method == "initialize":
                result = {"protocolVersion": sd.PROTOCOL}
                response.headers["Mcp-Session-Id"] = "session"
            elif method == "notifications/initialized":
                self.assertNotIn("id", msg)
                self.assertEqual(kwargs["headers"]["Mcp-Session-Id"], "session")
                response.status_code = 202
                return response
            elif method == "tools/list":
                result = {"tools": [{"name": "get_gpu_index", "inputSchema": {
                    "properties": {k: {} for k in self.args}, "required": ["gpu"]}}]}
            else:
                self.assertEqual(method, "tools/call")
                self.assertEqual(msg["params"]["name"], sd.TOOL)
                args = msg["params"]["arguments"]
                calls.append(args)
                data = dict(self.data, gpu=args["gpu"], index_version=args["index_version"])
                payload = {"meta": {"code": 0}, "data": data}
                if args["index_version"] == "hs":
                    result = {"content": [{"type": "text", "text": json.dumps(payload)}]}
                else:
                    result = {"structuredContent": payload}
            reply = {"id": msg["id"], "jsonrpc": "2.0", "result": result}
            if method == "tools/call":
                response.headers["Content-Type"] = "text/event-stream"
                response.iter_lines.return_value = [b"event: message",
                                                    b"data: " + json.dumps(reply).encode(), b""]
            else:
                response.json.return_value = reply
            return response

        with patch.dict(os.environ, {"SILICONDATA_MCP_TOKEN": "test-token"}), \
                patch.object(sd.requests, "post", side_effect=server), patch.object(sd, "save_raw") as raw:
            result = sd.collect(self.cfg, None, "2026-12-14", history_days=4)
        self.assertFalse(result.notes)  # 周五和周一有价，周末不计缺口
        self.assertEqual(len(calls), 8)
        self.assertEqual(len(result.prices), 16)
        self.assertEqual({r["market_segment"] for r in result.prices}, set(sd.MARKETS.values()))
        self.assertTrue(all(r["price_type"] == "rental_index" for r in result.prices))
        self.assertNotIn("H100 SXM", {r["gpu_model"] for r in result.prices})
        self.assertNotIn("test-token", str(result))
        raw.assert_not_called()

    def test_window_cap_and_partial_series(self):
        cfg = dict(self.cfg, segments={"neo": ["H100", "B300"]})
        with patch.dict(os.environ, {"SILICONDATA_MCP_TOKEN": "unused"}), \
                patch.object(sd, "IndexClient") as client:
            read = client.return_value.get_index
            read.side_effect = [self.data, CollectorError("subscription")]
            result = sd.collect(cfg, None, "2026-12-14", history_days=90)
        self.assertEqual(read.call_args.args[0]["starting_date"], "2026-11-15")
        self.assertEqual(len(result.prices), 2)
        self.assertIn("B300@neo", str(result.notes))

    def test_reject_mismatches_and_unpublished_values(self):
        for invalid in (dict(self.data, gpu="b200"), dict(self.data, index_version="hs"),
                        dict(self.data, index_version=None), dict(self.data, indexes={"2026-12-15": 1}),
                        *(dict(self.data, indexes={"2026-12-11": x})
                          for x in (0, True, "nan", "inf", "oops", -1, None))):
            with self.assertRaises(CollectorError):
                sd.normalize(invalid, self.args)
        data = dict(self.data, indexes={"2026-12-11": 2.5, "2026-12-14": -1})
        self.assertEqual([r["obs_date"] for r in sd.normalize(data, self.args)], ["2026-12-11"])


class StorageTest(unittest.TestCase):
    def setUp(self):
        con = sqlite3.connect(":memory:")
        self.addCleanup(con.close)
        patches = patch.multiple(db, get_connection=lambda: con, _IS_PG=False, adapt_sql=lambda sql: sql)
        patches.start()
        self.addCleanup(patches.stop)
        db.init_schema()
        self.batch = {"run_id": "test", "source": "ornn", "status": "ok", "obs_date": "2026-12-16"}
        self.row = price_row(source="ornn", obs_date="2026-12-16", gpu_model="B300",
                             price_type="transaction_index", price=3.5, raw_ref="original")

    def test_archive_only_validated_and_deduplicated(self):
        day = "2026-12-16"
        series = {"B300": {"url": "https://api.ornnai.com/api/gpu/B300/index-history",
                  "response": {"success": True, "gpu_type": "B300", "access": "public-3mo",
                               "data": [{"timestamp": day + "T00:00:00Z", "index_value": 4.0}]}}}
        pack = {"source": "ornn", "start": day, "end": day, "series": series}
        with tempfile.TemporaryDirectory() as path, patch.object(sd.requests, "request") as network:
            src = Path(path) / "archive.json"
            src.write_text(json.dumps(pack))
            result = archive.read_archive(src, load_catalog(), day, day)
            trial = backfill.import_prices(result, self.batch, day, day, dry_run=True)
            self.assertEqual(trial["candidates"], 1)
            self.assertFalse(db.read_prices(day, day))
            self.assertEqual(backfill.import_prices(result, self.batch, day, day)["price_rows"], 1)
            self.assertEqual(backfill.import_prices(result, self.batch, day, day)["candidates"], 0)
            series["B300"]["response"]["data"] *= 2
            src.write_text(json.dumps(pack))
            with self.assertRaises(CollectorError):
                archive.read_archive(src, load_catalog(), day, day)
            network.assert_not_called()

    def test_atomic_insert_preserves_old_and_rolls_back_conflicting_run(self):
        db.save_prices([dict(self.row, quality_flag="suspicious")])
        other = dict(self.row, obs_date="2026-12-15")
        changed = dict(self.row, price_usd_gpu_hour=4.5, raw_ref="replacement")
        self.assertEqual(db.insert_price_history([changed, other], self.batch), 1)
        with self.assertRaises(sqlite3.IntegrityError):
            db.insert_price_history([dict(self.row, obs_date="2026-12-14")], self.batch)
        rows = db.read_prices("2026-12-14", "2026-12-16")
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[-1]["price_usd_gpu_hour"], 3.5)
        self.assertEqual(rows[-1]["quality_flag"], "suspicious")
        self.assertEqual(rows[-1]["raw_ref"], "original")

    def test_report_no_splice_or_scoring(self):
        db.save_prices([self.row, dict(self.row, price_type="transaction_live"),
                        dict(self.row, source="silicondata", price_type="rental_index",
                             market_segment="neocloud", price_usd_gpu_hour=4),
                        dict(self.row, source="datacrunch", price_type="on_demand",
                             market_segment="1gpu", price_usd_gpu_hour=7, obs_date="2026-12-03")])
        ev = metrics.Evidence("2026-12-16", 90)
        self.assertEqual(len(ev.index_trends()), 2)
        median = ev.cross_platform_median("B300")
        self.assertEqual(median["anchor_date"], "2026-12-03")
        self.assertEqual(median["latest"]["value"], 7)
        self.assertIn("挂牌价可比日期已过期或无观测",
                      ev.score("B300", median, ev.supply_view("B300"), [])["blockers"])
        markup = render_price_panel({"index_trends": ev.index_trends()}, {})
        self.assertIn("Ornn OCPI 历史存档", markup)
        self.assertIn("Silicon Data · 专业 GPU 云", markup)
        self.assertNotIn("ornn", [r["source"] for r in ev.freshness()])


if __name__ == "__main__":
    unittest.main()

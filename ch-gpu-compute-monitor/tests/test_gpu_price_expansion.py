from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import collector_datacrunch as datacrunch  # noqa: E402
import collector_runpod as runpod  # noqa: E402
import collector_vast as vast  # noqa: E402
from backfill_datacrunch_archive import merge_daily_latest  # noqa: E402
from collector_base import CollectorError, price_row, supply_row  # noqa: E402
from gpu_catalog import load_catalog  # noqa: E402
from metrics import Evidence  # noqa: E402
from render_report_html import render_price_panel, render_reference_matrix  # noqa: E402


class GpuCatalogExpansionTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.catalog = load_catalog()

    def test_new_skus_resolve_without_mixing_form_factors(self):
        cases = [
            ("runpod", "NVIDIA B300 SXM6 AC", "B300"),
            ("vast", "B300", "B300"),
            ("datacrunch", "B300 CC", "B300"),
            ("datacrunch", "GB300", "GB300"),
            ("ornn", "RTX PRO 6000 WS", "RTX PRO 6000 WS"),
            ("ornn", "B300", "B300"),
            ("runpod", "NVIDIA RTX PRO 6000 Blackwell Server Edition",
             "RTX PRO 6000 Server"),
            ("runpod", "AMD Instinct MI300X OAM", "MI300X OAM"),
            ("vast", "RTX 4090", "RTX 4090"),
            ("datacrunch", "L40S", "L40S"),
        ]
        for source, raw_id, expected in cases:
            with self.subTest(source=source, raw_id=raw_id):
                self.assertEqual(self.catalog.resolve(source, raw_id), expected)
        self.assertIsNone(self.catalog.resolve("ornn", "GB300"))
        self.assertEqual(self.catalog.resolve("vast", "A100 SXM4", gpu_ram_gb=39),
                         "A100 SXM4 40GB")
        self.assertEqual(self.catalog.resolve("vast", "A100 SXM4", gpu_ram_gb=80),
                         "A100 SXM4")
        self.assertIsNone(self.catalog.resolve("vast", "A100 SXM4", gpu_ram_gb=20))
        self.assertGreaterEqual(len(self.catalog.all_models), 20)
        self.assertEqual(self.catalog.label("B300"), "B300 SXM6 288GB")


def _dc_row(model, gpu_count, price, spot, instance_type, currency="usd"):
    return {
        "model": model,
        "name": model,
        "instance_type": instance_type,
        "currency": currency,
        "gpu": {"number_of_gpus": gpu_count},
        "price_per_hour": str(price),
        "spot_price": str(spot),
    }


class DataCrunchCollectorTest(unittest.TestCase):
    def test_normalizes_node_prices_and_separates_service_segments(self):
        payload = [
            _dc_row("B300", 1, "11.13", "5.565", "1B300.test"),
            _dc_row("B300", 8, "89.04", "89.04", "8B300.test"),
            _dc_row("B300 CC", 8, "90.82", "45.41", "8B300CC.test"),
            _dc_row("B300 CC", 8, "90.82", "45.41", "8B300CC.duplicate"),
            _dc_row("GB300", 1, "12.80", "6.400", "1GB300.test"),
            _dc_row("Tesla V100", 1, "0.236", "0.118", "1V100.test"),
            _dc_row("CPU Node", 0, "0.1", "0.1", "CPU.test"),
        ]
        cfg = {"base_url": "https://api.datacrunch.io/v1",
               "endpoints": {"instance_types": "/instance-types"},
               "include_spot": True, "include_confidential_compute": True}
        with patch.object(datacrunch, "request_json", return_value=payload), \
                patch.object(datacrunch, "save_raw", return_value="raw/test.json"):
            result = datacrunch.collect(cfg, load_catalog(), "2026-10-29")

        b300 = {(r["market_segment"], r["price_type"]): r
                for r in result.prices if r["gpu_model"] == "B300"}
        self.assertEqual(len(b300), 6)
        self.assertEqual(b300[("1gpu", "on_demand")]["price_usd_gpu_hour"], 11.13)
        self.assertEqual(b300[("1gpu", "spot")]["price_usd_gpu_hour"], 5.565)
        self.assertEqual(b300[("8gpu", "on_demand")]["price_usd_gpu_hour"], 11.13)
        self.assertEqual(b300[("confidential_8gpu", "spot")]["price_usd_gpu_hour"], 5.67625)
        self.assertTrue(all(r["node_gpu_count"] in (1, 8) for r in b300.values()))
        self.assertEqual(result.supply, [])
        self.assertEqual(result.unmapped, ["Tesla V100"])

    def test_archive_merge_takes_daily_latest_and_preserves_live_rows(self):
        base = dict(source="datacrunch", gpu_model="B300", price_type="on_demand",
                    market_segment="1gpu", region="global")
        early = dict(base, obs_date="2026-09-26", observed_at="2026-09-26T02:00:00+00:00",
                     price_usd_gpu_hour=8.0, quality_flag="archived")
        late = dict(base, obs_date="2026-09-26", observed_at="2026-09-26T03:00:00+00:00",
                    price_usd_gpu_hour=8.285, quality_flag="archived")
        live = dict(base, obs_date="2026-10-29", observed_at="2026-10-29T03:00:00+00:00",
                    price_usd_gpu_hour=11.13, quality_flag="ok")
        archived_live_day = dict(live, price_usd_gpu_hour=11.0, quality_flag="archived")
        merged, skipped = merge_daily_latest([early, late, archived_live_day], [live])
        self.assertEqual(skipped, 1)
        self.assertEqual(len(merged), 1)
        self.assertEqual(merged[0]["price_usd_gpu_hour"], 8.285)
        self.assertEqual(merged[0]["observed_at"], "2026-09-26T03:00:00+00:00")


class _SmallCatalog:
    _models = {"B200": "B200", "B300": "B300"}

    def source_aliases(self, source):
        return ["B200", "B300"]

    def resolve(self, source, raw_id, gpu_ram_gb=None):
        return self._models.get(raw_id)


def _vast_offer(offer_id, gpu_name, price):
    return {
        "id": offer_id,
        "gpu_name": gpu_name,
        "num_gpus": 1,
        "reliability2": 0.99,
        "verification": "verified",
        "is_bid": False,
        "geolocation": "US",
        "search": {"gpuCostPerHour": price},
    }


class VastPerGpuQueryTest(unittest.TestCase):
    def setUp(self):
        self.cfg = {
            "base_url": "https://console.vast.ai/api/v0",
            "query_mode": "per_gpu",
            "query": {"rentable": True, "limit": 1000, "include_interruptible": True},
            "filters": {"min_reliability": 0.90, "exclude_deverified": True},
            "price_scope": "gpu_only",
            "min_sample_for_quantiles": 8,
        }

    @staticmethod
    def _response(url, params, **kwargs):
        query = json.loads(params["q"])
        name = query["gpu_name"]["in"][0]
        count = 8 if name == "B200" else 2
        return {"offers": [_vast_offer(f"{name}-{i}", name, i + 1)
                           for i in range(count)]}

    def test_queries_each_sku_and_keeps_thin_sample_guard(self):
        with patch.object(vast, "request_json", side_effect=self._response) as request, \
                patch.object(vast, "save_raw", return_value="raw/test.json"):
            result = vast.collect(self.cfg, _SmallCatalog(), "2026-10-29")
        self.assertEqual(request.call_count, 2)
        b200 = [r for r in result.prices if r["gpu_model"] == "B200"]
        b300 = [r for r in result.prices if r["gpu_model"] == "B300"]
        self.assertIn("offer_median", {r["price_type"] for r in b200})
        self.assertEqual(next(r for r in b200 if r["price_type"] == "offer_median")
                         ["sample_count"], 8)
        self.assertEqual({r["price_type"] for r in b300}, {"offer_min"})
        self.assertEqual(len(result.supply), 2)

    def test_partial_query_failure_changes_fingerprint(self):
        def partial(url, params, **kwargs):
            query = json.loads(params["q"])
            if query["gpu_name"]["in"] == ["B300"]:
                raise CollectorError("test outage")
            return self._response(url, params, **kwargs)

        with patch.object(vast, "save_raw", return_value="raw/test.json"):
            with patch.object(vast, "request_json", side_effect=self._response):
                full = vast.collect(self.cfg, _SmallCatalog(), "2026-10-29")
            with patch.object(vast, "request_json", side_effect=partial):
                degraded = vast.collect(self.cfg, _SmallCatalog(), "2026-10-29")
        self.assertTrue(any("B300 查询失败" in note for note in degraded.notes))
        self.assertNotEqual(full.prices[0]["query_fingerprint"],
                            degraded.prices[0]["query_fingerprint"])


class RunpodZeroPriceGuardTest(unittest.TestCase):
    def test_zero_segment_price_is_not_collected_as_free_compute(self):
        payload = {"data": {"gpuTypes": [{
            "id": "NVIDIA A100-SXM4-40GB",
            "displayName": "A100 SXM 40GB",
            "memoryInGb": 40,
            "maxGpuCount": None,
            "securePrice": 0,
            "communityPrice": 1,
            "oneMonthPrice": None,
            "threeMonthPrice": None,
            "lowestPrice": {"minimumBidPrice": None,
                            "uninterruptablePrice": 1, "stockStatus": "Low"},
        }]}}
        with patch.object(runpod, "request_json", return_value=payload), \
                patch.object(runpod, "save_raw", return_value="raw/test.json"):
            result = runpod.collect({"base_url": "https://api.runpod.io/graphql"},
                                    load_catalog(), "2026-10-29")
        self.assertEqual(len(result.prices), 2)
        self.assertEqual({r["market_segment"] for r in result.prices}, {"community", "lowest"})
        self.assertTrue(all(r["price_usd_gpu_hour"] > 0 for r in result.prices))


class ReferenceModelEvidenceTest(unittest.TestCase):
    def test_b300_quotes_and_supply_reach_evidence_without_ornn_history(self):
        evidence = Evidence.__new__(Evidence)
        evidence.catalog = load_catalog()
        evidence.asof = "2026-10-29"
        evidence.window = 90
        evidence.prices = [
            price_row(obs_date="2026-10-29", source="runpod", gpu_model="B300",
                      price_type="on_demand", price=6.94, market_segment="community"),
            price_row(obs_date="2026-10-29", source="vast", gpu_model="B300",
                      price_type="offer_min", price=8.5, sample_count=6),
        ]
        evidence.supply = [supply_row(
            obs_date="2026-10-29", source="vast", gpu_model="B300",
            market_segment="on_demand", offer_count=6, available_gpu_count=6,
            quality_flag="thin_sample")]
        refs = evidence.reference_models()
        self.assertIn("B300", refs)
        self.assertEqual(len(refs["B300"]["quotes"]), 2)
        self.assertEqual(refs["B300"]["quotes"][1]["sample_count"], 6)
        self.assertEqual(refs["B300"]["supply"][0]["offer_count"], 6)
        self.assertNotIn("series", refs["B300"])

    def test_reference_matrix_renders_b300_and_gb300_from_evidence(self):
        evidence = Evidence.__new__(Evidence)
        evidence.catalog = load_catalog()
        evidence.asof = "2026-10-29"
        evidence.window = 90
        evidence.prices = [
            price_row(obs_date="2026-10-29", source="runpod", gpu_model="B300",
                      price_type="on_demand", price=6.94, market_segment="community"),
            price_row(obs_date="2026-10-29", source="vast", gpu_model="B300",
                      price_type="offer_min", price=8.5, market_segment="on_demand",
                      sample_count=6),
            price_row(obs_date="2026-10-29", source="datacrunch", gpu_model="B300",
                      price_type="on_demand", price=11.13, market_segment="1gpu"),
            price_row(obs_date="2026-10-29", source="datacrunch", gpu_model="GB300",
                      price_type="on_demand", price=12.8, market_segment="1gpu"),
        ]
        evidence.supply = [supply_row(
            obs_date="2026-10-29", source="vast", gpu_model="B300",
            market_segment="on_demand", offer_count=6, available_gpu_count=18,
            quality_flag="thin_sample")]
        html = render_reference_matrix({"reference_models": evidence.reference_models()})
        self.assertIn("扩展 GPU 观察", html)
        self.assertIn("B300", html)
        self.assertIn("Runpod 社区 $6.94", html)
        self.assertIn("Vast 最低 $8.50", html)
        self.assertIn("OD $11.13", html)
        self.assertIn("Vast 6 offers / 18 GPU", html)
        self.assertIn("GB300", html)
        self.assertIn("OD $12.80", html)

    def test_reference_trends_keep_archive_and_fingerprint_segments(self):
        evidence = Evidence.__new__(Evidence)
        evidence.catalog = load_catalog()
        evidence.asof = "2026-10-29"
        evidence.window = 92
        evidence.supply = []
        evidence.prices = [
            price_row(obs_date="2026-08-31", source="datacrunch", gpu_model="B300",
                      price_type="on_demand", price=7.5, market_segment="1gpu",
                      observed_at="2026-08-31T07:25:19+00:00", quality_flag="archived"),
            price_row(obs_date="2026-09-26", source="datacrunch", gpu_model="B300",
                      price_type="on_demand", price=8.285, market_segment="1gpu",
                      observed_at="2026-09-26T02:51:11+00:00", quality_flag="archived"),
            price_row(obs_date="2026-10-29", source="datacrunch", gpu_model="B300",
                      price_type="on_demand", price=11.13, market_segment="1gpu"),
            price_row(obs_date="2026-08-31", source="ornn", gpu_model="B300",
                      price_type="transaction_index", price=5.0),
            price_row(obs_date="2026-09-26", source="ornn", gpu_model="B300",
                      price_type="transaction_index", price=9.0),
            price_row(obs_date="2026-08-25", source="runpod", gpu_model="B300",
                      price_type="on_demand", price=6.5, market_segment="community"),
            price_row(obs_date="2026-10-29", source="runpod", gpu_model="B300",
                      price_type="on_demand", price=6.94, market_segment="community"),
            price_row(obs_date="2026-08-25", source="vast", gpu_model="B300",
                      price_type="offer_min", price=7.0, market_segment="on_demand",
                      query_fingerprint_="old"),
            price_row(obs_date="2026-10-29", source="vast", gpu_model="B300",
                      price_type="offer_min", price=8.5, market_segment="on_demand",
                      query_fingerprint_="new"),
        ]
        refs = evidence.reference_models()
        trends = refs["B300"]["trends"]
        dc = next(t for t in trends if t["source"] == "datacrunch")
        self.assertEqual(len(dc["points"]), 3)
        self.assertEqual(dc["archived_points"], 2)
        self.assertEqual(dc["first_date"], "2026-08-31")
        self.assertEqual(len([t for t in trends if t["source"] == "vast"]), 2)
        summary = refs["B300"]["display_trend"]
        self.assertEqual(summary[0]["value"], 7.5)
        self.assertEqual(summary[0]["sources"], ["datacrunch"])
        self.assertTrue(all(p["source_count"] == 1 for p in summary))
        self.assertEqual(summary[-1]["value"], 11.13)
        self.assertEqual(summary[-1]["source_count"], 1)
        html = render_price_panel({"reference_models": refs, "models": {}}, {})
        self.assertIn("租金指数与挂牌价趋势", html)
        self.assertIn("Silicon Data 暂无可核验指数", html)
        self.assertIn("B300", html)
        self.assertNotIn("B300 DC", html)
        self.assertNotIn("Runpod 社区 OD", html)
        self.assertNotIn("Vast 最低 口径", html)
        self.assertNotIn("扩展 GPU", html)
        self.assertNotIn("stroke-dasharray", html)


if __name__ == "__main__":
    unittest.main()

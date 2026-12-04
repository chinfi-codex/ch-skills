import json
import sys
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import collect_inflation as collector
from collect_inflation import apply_previous_cache, critical_latest, merge_preferred, parse_bls_payload


class InflationFreshnessTests(unittest.TestCase):
    def test_bls_parser_excludes_annual_average(self):
        payload = json.loads((ROOT / "tests/fixtures/bls_m11.json").read_text())
        parsed, _ = parse_bls_payload(payload)
        self.assertEqual(parsed["CUSR0000SA0"]["2026-11"], 338.0)
        self.assertNotIn("2026-M13", parsed["CUSR0000SA0"])

    def test_newer_bls_month_wins_over_stale_fred(self):
        values, source, _ = merge_preferred({"2026-11": 338.0, "2026-10": 337.5}, {"2026-10": 337.476, "2026-09": 336.298})
        self.assertEqual(max(values), "2026-11")
        self.assertEqual(values["2026-11"], 338.0)
        self.assertEqual(source, "mixed")

    def test_dynamic_collection_has_no_end_month_cap_and_flags_stale_mirror(self):
        requested_urls = []

        def fake_bls(url, data=None, **kwargs):
            request = json.loads(data)
            series = []
            for series_id in request["seriesid"]:
                series.append({"seriesID": series_id, "data": [
                    {"year": "2026", "period": "M11", "value": "338.0"},
                    {"year": "2026", "period": "M10", "value": "337.5"},
                    {"year": "2025", "period": "M11", "value": "325.0"},
                    {"year": "2025", "period": "M10", "value": "324.0"},
                ]})
            return json.dumps({"status": "REQUEST_SUCCEEDED", "message": [], "Results": {"series": series}}).encode()

        def fake_fred(url, **kwargs):
            requested_urls.append(url)
            series_id = parse_qs(urlsplit(url).query)["id"][0]
            rows = "observation_date," + series_id + "\n"
            if series_id in {"PCEPI", "PCEPILFE"}:
                rows += f"2026-08-01,130\n2026-09-01,131\n2025-09-01,127\n2025-08-01,126\n"
            else:
                rows += f"2026-09-01,336\n2026-10-01,337\n"
            return rows

        with patch.object(collector, "fetch_bytes", side_effect=fake_bls), patch.object(collector, "fetch_text", side_effect=fake_fred):
            payload = collector.collect_inflation(12, date(2026, 12, 20))
        self.assertEqual(payload["latest_official_month"], "2026-11")
        self.assertEqual(payload["window_start"], "2025-12")
        self.assertEqual(payload["source_health"]["fred"]["status"], "STALE")
        self.assertFalse(payload["degraded"])
        self.assertTrue(requested_urls)
        self.assertTrue(all("coed=" not in url for url in requested_urls))

    def test_mismatched_core_release_is_partial(self):
        series = {
            "headline": {"sa": {"2026-11": 1, "2026-10": 1}, "nsa": {"2026-11": 1, "2026-10": 1}},
            "core": {"sa": {"2026-10": 1}, "nsa": {"2026-10": 1}},
        }
        latest, status, _ = critical_latest(series)
        self.assertEqual(latest, "2026-10")
        self.assertEqual(status, "partial")

    def test_cache_fallback_is_explicit(self):
        normalized = {"headline": {"sa": {}, "nsa": {}}}
        pce = {"core": {"index": {}}}
        previous = {
            "series": {"headline": {"sa": {"2026-10": 337.5}, "nsa": {"2026-10": 337.5}}},
            "pce": {"core": {"index": {"2026-09": 130.9}}},
        }
        used = apply_previous_cache(normalized, pce, previous)
        self.assertEqual(normalized["headline"]["sa_source"], "cache")
        self.assertEqual(pce["core"]["index"]["2026-09"], 130.9)
        self.assertIn("pce:core", used)


if __name__ == "__main__":
    unittest.main()

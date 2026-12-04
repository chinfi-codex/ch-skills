import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from build_evidence import annualized, build_evidence, filter_nowcasts, pct, project_pce


class EvidenceTests(unittest.TestCase):
    def test_actual_data_wins_per_release_calendar(self):
        nowcast = {"monthly": {"2026-11": {"cpi": {"mom": 0.07}, "core_cpi": {"mom": 0.21}, "pce": {"mom": 0.17}, "core_pce": {"mom": 0.26}}}}
        clean, dropped = filter_nowcasts(nowcast, "2026-11", "2026-09")
        self.assertNotIn("cpi", clean["2026-11"])
        self.assertNotIn("core_cpi", clean["2026-11"])
        self.assertEqual(clean["2026-11"]["core_pce"]["mom"], 0.26)
        self.assertEqual(dropped, ["2026-11:core_cpi", "2026-11:cpi"])

    def test_missing_base_is_not_forward_filled(self):
        self.assertIsNone(pct(101.0, None))
        self.assertIsNone(annualized({"2026-10": 101.0}, "2026-10", 6))
        self.assertAlmostEqual((1.02 ** (1 / 12) - 1) * 100, 0.16515813, places=6)

    def test_pce_projection_uses_explicit_scenarios(self):
        inflation = {
            "pce_latest_month": "2026-09",
            "pce": {
                "headline": {"index": {"2025-10": 127.79, "2025-11": 128.045, "2025-12": 128.455, "2026-01": 128.845, "2026-09": 132.257}},
                "core": {"index": {"2025-10": 127.165, "2025-11": 127.363, "2025-12": 127.765, "2026-01": 128.27, "2026-09": 130.902}},
            },
        }
        actual = [{"month": "2026-09", "label": "9月", "status": "actual", "headline_yoy": 3.65, "core_yoy": 3.12, "headline_mom": 0.49, "core_mom": 0.32}]
        nowcast = {
            "2026-10": {"pce": {"mom": 0.31}, "core_pce": {"mom": 0.27}},
            "2026-11": {"pce": {"mom": 0.17}, "core_pce": {"mom": 0.26}},
        }
        analysis = {
            "baseline_scenario": "baseline",
            "pce_scenarios": [
                {"id": "baseline", "label": "基准", "monthly": [{"month": "2026-12", "headline_mom": 0.16, "core_mom": 0.24}, {"month": "2027-01", "headline_mom": 0.18, "core_mom": 0.22}]},
                {"id": "fast", "label": "较快降温", "monthly": [{"month": "2026-12", "headline_mom": 0.08, "core_mom": 0.17}, {"month": "2027-01", "headline_mom": 0.08, "core_mom": 0.16}]},
            ],
        }
        history, forecast = project_pce(inflation, actual, nowcast, analysis)
        january = history[-1]
        self.assertEqual(january["month"], "2027-01")
        self.assertAlmostEqual(january["core_yoy"], 3.066, places=2)
        self.assertEqual(january["status"], "model_scenario")
        january_bands = [row for row in forecast["rows"] if row["x"] == "1月F" and row["series"] == "核心 PCE"]
        self.assertLess(january_bands[0]["low"], january_bands[0]["y"])

    def test_stale_analysis_is_rejected(self):
        inflation = {"latest_official_month": "2026-11", "pce_latest_month": "2026-09"}
        analysis = {"data_expectations": {"cpi_actual_through": "2026-10"}}
        with self.assertRaisesRegex(ValueError, "stale analysis"):
            build_evidence(inflation, {}, {}, {}, analysis)


if __name__ == "__main__":
    unittest.main()

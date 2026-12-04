from __future__ import annotations

import copy
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from html_report.component_registry import (
    COMPONENTS,
    component_catalog,
    example_dataset,
    example_options,
)
from html_report.component_renderer import render_component
from html_report import HtmlReportBuilder, RenderPlan


EXPECTED = {
    "prose", "data_table", "matrix_table", "status_badge", "callout",
    "summary_hero", "metric_grid", "card_grid", "disclosure", "version_timeline",
    "line_chart", "normalized_line", "xy_line_chart", "log_line_chart",
    "line_area_combo", "sparkline", "bar_chart", "diverging_bar", "ranked_bar",
    "stacked_bar", "stacked_area", "progress_scale", "scatter_plot", "heat_wall",
    "range_band", "reference_overlay", "small_multiples", "state_ribbon",
    "state_matrix", "event_timeline", "event_calendar", "lifecycle_swimlane",
    "state_timeline", "ohlcv_chart", "metric_row_board", "valuation_band",
    "credit_curve", "credit_ladder", "ordinal_position_map", "tracking_history",
    "master_detail_explorer", "dashboard_deck",
}


class ComponentCatalogTests(unittest.TestCase):
    def test_all_confirmed_components_are_discoverable(self) -> None:
        self.assertEqual(set(COMPONENTS), EXPECTED)
        self.assertEqual(len(component_catalog()), 42)
        for spec in component_catalog():
            with self.subTest(type=spec["type"]):
                self.assertEqual(spec["schema_version"], "component/1")
                self.assertTrue(spec["purpose"])
                self.assertEqual(spec["engines"], ["static", "browser"])

    def test_every_component_has_a_real_static_example(self) -> None:
        for name in EXPECTED:
            with self.subTest(type=name):
                dataset = copy.deepcopy(example_dataset(name))
                markup = render_component(
                    {"id": "example", "type": name, "options": {}, "encoding": {}},
                    dataset,
                )
                self.assertTrue(markup.strip())
                self.assertNotIn("<script", markup)
                self.assertNotIn("rc-empty", markup)
                self.assertNotIn("NotImplemented", markup)
    def test_every_example_is_a_valid_executable_render_plan(self) -> None:
        for name in sorted(EXPECTED):
            with self.subTest(type=name):
                components = []
                datasets = {"payload": copy.deepcopy(example_dataset(name))}
                if name == "reference_overlay":
                    components.append({
                        "id": "host-chart", "type": "line_chart", "purpose": "宿主趋势",
                        "dataset": "host-data", "options": {}, "encoding": {},
                        "anchor": {"section": "hero"},
                    })
                    datasets["host-data"] = copy.deepcopy(example_dataset("line_chart"))
                components.append({
                    "id": f"example-{name}", "type": name, "purpose": "验证最小样例",
                    "dataset": "payload", "options": example_options(name), "encoding": {},
                    "anchor": {"section": "hero"},
                })
                plan = RenderPlan(components=components, datasets=datasets)
                summary = plan.apply(HtmlReportBuilder(title="契约测试"))
                self.assertTrue(summary["rendered"])


if __name__ == "__main__":
    unittest.main()

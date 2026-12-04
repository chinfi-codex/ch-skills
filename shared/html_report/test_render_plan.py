from __future__ import annotations

import copy
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from html_report import (
    HtmlReportBuilder,
    RenderPlan,
    RenderPlanError,
    SectionContract,
    SectionSpec,
)


def component(**changes):
    value = {
        "id": "main-table",
        "type": "data_table",
        "purpose": "精确对照名称",
        "dataset": "table",
        "encoding": {},
        "options": {},
        "anchor": {"section": "hero", "placement": "section_end"},
        "engine": "static",
        "empty_policy": "error",
        "on_missing_anchor": "error",
        "title": "数据表",
    }
    value.update(changes)
    return value


def dataset():
    return {
        "columns": [{"key": "name", "label": "名称"}],
        "rows": [{"name": "示例"}],
    }


class RenderPlanValidationTests(unittest.TestCase):
    def test_unknown_type_option_and_duplicate_ids_fail_before_render(self) -> None:
        with self.assertRaisesRegex(RenderPlanError, "unknown component type"):
            RenderPlan(components=[component(type="invented")], datasets={"table": dataset()})
        with self.assertRaisesRegex(RenderPlanError, "unknown option"):
            RenderPlan(components=[component(options={"surprise": True})], datasets={"table": dataset()})
        with self.assertRaisesRegex(RenderPlanError, "duplicate component id"):
            RenderPlan(components=[component(), component()], datasets={"table": dataset()})

    def test_missing_dataset_and_required_data_fail_with_component_path(self) -> None:
        with self.assertRaisesRegex(RenderPlanError, "main-table.dataset"):
            RenderPlan(components=[component()], datasets={})
        broken = dataset()
        del broken["rows"]
        with self.assertRaisesRegex(RenderPlanError, "main-table.rows"):
            RenderPlan(components=[component()], datasets={"table": broken})

    def test_reference_overlay_must_attach_to_an_existing_chart(self) -> None:
        overlay = component(
            id="event-line", type="reference_overlay", dataset="marks",
            options={"host_id": "not-there"},
        )
        with self.assertRaisesRegex(RenderPlanError, "host_id"):
            RenderPlan(components=[overlay], datasets={"marks": {"references": []}})

    def test_non_finite_values_and_unknown_plan_fields_are_rejected(self) -> None:
        with self.assertRaisesRegex(RenderPlanError, "plan_version"):
            RenderPlan.from_dict({"plan_version": "wrong", "components": []})
        with self.assertRaisesRegex(RenderPlanError, "finite"):
            RenderPlan(components=[component(options={"align": float("nan")})], datasets={"table": dataset()})

    def test_valid_plan_renders_at_stable_section_key(self) -> None:
        contract = SectionContract(version="test/1", sections=[
            SectionSpec(key="hero", patterns=["^结论$"]),
            SectionSpec(key="next", patterns=["^下一节$"]),
        ])
        builder = HtmlReportBuilder(title="测试", contract=contract)
        plan = RenderPlan(components=[component(caption="<b>说明</b>")], datasets={"table": dataset()})
        summary = plan.apply(builder)
        self.assertEqual(summary["rendered"], ["main-table"])
        html = builder.render("# 测试\n\n## 结论\n\n正文\n\n## 下一节\n\n后文\n")
        self.assertIn('data-component-id="main-table"', html)
        self.assertIn('data-component-type="data_table"', html)
        self.assertLess(html.index("正文"), html.index("main-table"))
        self.assertLess(html.index("main-table"), html.index("下一节"))
        self.assertIn('id="component-manifest"', html)
        self.assertIn("&lt;b&gt;说明&lt;/b&gt;", html)
        self.assertNotIn("<b>说明</b>", html)

    def test_overlay_is_merged_into_host_instead_of_appended_as_another_figure(self) -> None:
        contract = SectionContract(version="test/1", sections=[SectionSpec(key="hero", patterns=["^结论$"])])
        builder = HtmlReportBuilder(title="测试", contract=contract)
        host = component(id="main-line", type="line_chart", dataset="trend")
        overlay = component(
            id="threshold", type="reference_overlay", dataset="marks",
            options={"host_id": "main-line"},
        )
        datasets = {
            "trend": [{"x": "A", "y": 1}, {"x": "B", "y": 3}],
            "marks": {"references": [{"axis": "y", "value": 2, "label": "阈值"}]},
        }
        summary = RenderPlan(components=[host, overlay], datasets=datasets).apply(builder)
        self.assertEqual(summary["rendered"], ["main-line"])
        self.assertEqual(summary["composed"], [{"overlay": "threshold", "host": "main-line"}])
        html = builder.render("# 测试\n\n## 结论\n\n正文\n")
        self.assertIn('data-component-id="main-line"', html)
        self.assertNotIn('data-component-id="threshold"', html)
        self.assertIn('class="rc-reference-line"', html)
        self.assertIn("阈值", html)

    def test_overlay_rejects_an_unsupported_host(self) -> None:
        host = component(id="points", type="scatter_plot", dataset="points")
        overlay = component(id="threshold", type="reference_overlay", dataset="marks", options={"host_id": "points"})
        with self.assertRaisesRegex(RenderPlanError, "does not support reference overlays"):
            RenderPlan(components=[host, overlay], datasets={
                "points": {"points": []}, "marks": {"references": []},
            })

    def test_overlay_preserves_normalized_host_semantics(self) -> None:
        contract = SectionContract(version="test/1", sections=[SectionSpec(key="hero", patterns=["^结论$"])])
        builder = HtmlReportBuilder(title="测试", contract=contract)
        host = component(
            id="normalized", type="normalized_line", dataset="trend",
            options={"base_mode": "window_start", "window": "all"},
        )
        overlay = component(id="threshold", type="reference_overlay", dataset="marks", options={"host_id": "normalized"})
        RenderPlan(components=[host, overlay], datasets={
            "trend": [{"x": "A", "y": 2}, {"x": "B", "y": 4}],
            "marks": {"references": [{"axis": "y", "value": 50, "label": "中线"}]},
        }).apply(builder)
        html = builder.render("# 测试\n\n## 结论\n\n正文\n")
        self.assertIn('data-component-type="normalized_line"', html)
        self.assertIn('data-normalized="100.0"', html)
        self.assertIn('data-normalized="200.0"', html)
        self.assertIn('class="rc-reference-line"', html)
        self.assertNotIn('data-component-type="reference_overlay"', html)

    def test_wrapped_empty_rows_follow_error_and_omit_policies(self) -> None:
        empty = {"columns": [{"key": "name", "label": "名称"}], "rows": []}
        with self.assertRaisesRegex(RenderPlanError, "empty dataset"):
            RenderPlan(components=[component(empty_policy="error")], datasets={"table": empty}).apply(HtmlReportBuilder(title="x"))
        builder = HtmlReportBuilder(title="x")
        summary = RenderPlan(components=[component(empty_policy="omit")], datasets={"table": empty}).apply(builder)
        self.assertEqual(summary["rendered"], [])
        self.assertEqual(summary["omitted"], [{"id": "main-table", "reason": "empty_dataset"}])

    def test_ohlcv_overlay_accepts_zero_valued_event_without_references(self) -> None:
        contract = SectionContract(version="test/1", sections=[SectionSpec(key="hero", patterns=["^结论$"])])
        builder = HtmlReportBuilder(title="测试", contract=contract)
        host = component(
            id="price", type="ohlcv_chart", dataset="price",
            options={"price_adjustment": "前复权"},
        )
        overlay = component(
            id="event-zero", type="reference_overlay", dataset="events",
            options={"host_id": "price"},
        )
        RenderPlan(components=[host, overlay], datasets={
            "price": {"rows": [{"day": 0, "open": 1, "high": 3, "low": 0.5, "close": 2}]},
            "events": {"event_markers": [{"value": 0, "label": "零值事件"}]},
        }).apply(builder)
        html = builder.render("# 测试\n\n## 结论\n\n正文\n")
        self.assertIn('data-event-date="0"', html)
        self.assertIn('data-overlay-id="event-zero"', html)
        self.assertNotIn('class="rc-empty"', html)

    def test_consecutive_components_never_nest_inside_an_earlier_figure(self) -> None:
        contract = SectionContract(version="test/1", sections=[
            SectionSpec(key="hero", patterns=["^结论$"]),
            SectionSpec(key="next", patterns=["^下一节$"]),
        ])
        builder = HtmlReportBuilder(title="测试", contract=contract)
        second = component(id="second-table", title="第二张表")
        RenderPlan(components=[component(), second], datasets={"table": dataset()}).apply(builder)
        html = builder.render("# 测试\n\n## 结论\n\n正文\n\n## 下一节\n\n后文\n")
        self.assertLess(html.index('data-component-id="main-table"'), html.index('data-component-id="second-table"'))
        self.assertLess(html.index('data-component-id="second-table"'), html.index('data-sec="next"'))
        first_start = html.index('<section class="report-figure" data-component-id="main-table"')
        first_end = html.index('</section>', first_start)
        self.assertNotIn('data-component-id="second-table"', html[first_start:first_end])

    def test_missing_anchor_is_not_silently_appended(self) -> None:
        builder = HtmlReportBuilder(title="测试")
        RenderPlan(components=[component()], datasets={"table": dataset()}).apply(builder)
        with self.assertRaisesRegex(RenderPlanError, "anchor"):
            builder.render("# 测试\n\n## 没有目标\n")


if __name__ == "__main__":
    unittest.main()

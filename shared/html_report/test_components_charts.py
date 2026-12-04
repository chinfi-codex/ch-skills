from __future__ import annotations

import re
import sys
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path


sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from html_report.component_registry import COMPONENTS  # noqa: E402
from html_report.components_charts import EXAMPLES, render  # noqa: E402


CHART_TYPES = {
    "line_chart", "normalized_line", "xy_line_chart", "log_line_chart",
    "line_area_combo", "sparkline", "bar_chart", "diverging_bar",
    "ranked_bar", "stacked_bar", "stacked_area", "progress_scale",
    "scatter_plot", "heat_wall", "range_band", "small_multiples",
    "reference_overlay",
}


def component(kind: str, **extra):
    base = {"id": f"test-{kind}", "type": kind}
    base.update(extra)
    return base


def svg_root(markup: str) -> ET.Element:
    start = markup.index("<svg")
    end = markup.rindex("</svg>") + len("</svg>")
    return ET.fromstring(markup[start:end])


def by_class(root: ET.Element, class_name: str) -> list[ET.Element]:
    return [
        element for element in root.iter()
        if class_name in element.attrib.get("class", "").split()
    ]


class ChartExampleTests(unittest.TestCase):
    def test_examples_cover_exactly_all_supported_types(self) -> None:
        self.assertEqual(CHART_TYPES, set(EXAMPLES))
        for kind, example in EXAMPLES.items():
            with self.subTest(kind=kind):
                self.assertEqual(kind, example["component"]["type"])
                self.assertIn("data", example)
                self.assertIn("id", example["component"])

    def test_every_example_is_complete_static_svg(self) -> None:
        for kind, example in EXAMPLES.items():
            with self.subTest(kind=kind):
                markup = render(example["component"], example["data"])
                self.assertIn("<figure", markup)
                self.assertIn("<svg", markup)
                self.assertIn("</svg>", markup)
                self.assertNotIn("<script", markup.lower())
                self.assertNotIn("javascript:", markup.lower())
                self.assertNotRegex(markup, r"\son[a-z]+\s*=")
                svg_root(markup)  # the SVG itself must be well-formed XML

    def test_every_svg_id_is_namespaced_and_unique(self) -> None:
        for kind, example in EXAMPLES.items():
            with self.subTest(kind=kind):
                markup = render(example["component"], example["data"])
                ids = re.findall(r'(?<![\w-])id="([^"]+)"', markup)
                self.assertTrue(ids)
                self.assertEqual(len(ids), len(set(ids)))
                prefix = example["component"]["id"] + "-"
                self.assertTrue(all(item.startswith(prefix) for item in ids), ids)


class LineChartTests(unittest.TestCase):
    def test_missing_values_break_the_line_into_segments(self) -> None:
        markup = render(component("line_chart"), [
            {"x": "A", "y": 1}, {"x": "B", "y": None},
            {"x": "C", "y": 3}, {"x": "D", "y": 4},
        ])
        root = svg_root(markup)
        self.assertEqual(2, len(by_class(root, "rc-line-segment")))
        self.assertIn("A", markup)
        self.assertIn("D", markup)

    def test_xy_line_sorts_and_uses_numeric_distances(self) -> None:
        markup = render(component("xy_line_chart"), [
            {"x": 9, "y": 3}, {"x": 0, "y": 1}, {"x": 1, "y": 2},
        ])
        points = by_class(svg_root(markup), "rc-line-point")
        self.assertEqual([0.0, 1.0, 9.0], [float(p.attrib["data-x"]) for p in points])
        xs = [float(p.attrib["cx"]) for p in points]
        self.assertLess(xs[1] - xs[0], xs[2] - xs[1])

    def test_log_line_uses_log_scale_and_rejects_non_positive_values(self) -> None:
        markup = render(component("log_line_chart"), [
            {"x": "A", "y": 1}, {"x": "B", "y": 10}, {"x": "C", "y": 100},
        ])
        root = svg_root(markup)
        self.assertEqual("log", root.attrib["data-y-scale"])
        points = by_class(root, "rc-line-point")
        ys = [float(point.attrib["cy"]) for point in points]
        self.assertAlmostEqual(ys[0] - ys[1], ys[1] - ys[2], places=2)
        for bad in (0, -1):
            with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, "positive"):
                render(component("log_line_chart"), [{"x": "A", "y": bad}])

    def test_normalized_line_uses_first_valid_value_as_base(self) -> None:
        markup = render(component("normalized_line"), [
            {"x": "A", "y": None}, {"x": "B", "y": 4},
            {"x": "C", "y": 6}, {"x": "D", "y": 8},
        ])
        points = by_class(svg_root(markup), "rc-line-point")
        self.assertEqual(
            [100.0, 150.0, 200.0],
            [float(point.attrib["data-normalized"]) for point in points],
        )

    def test_normalized_line_filters_window_before_choosing_window_start(self) -> None:
        rows = [
            {"x": "2024-01-01", "series": "a", "y": 5},
            {"x": "2024-01-02", "series": "a", "y": 10},
            {"x": "2024-01-03", "series": "a", "y": 20},
            {"x": "2024-01-04", "series": "a", "y": 40},
            {"x": "2024-01-01", "series": "b", "y": 50},
            {"x": "2024-01-02", "series": "b", "y": 100},
            {"x": "2024-01-03", "series": "b", "y": 200},
            {"x": "2024-01-04", "series": "b", "y": 400},
        ]
        markup = render(component("normalized_line", options={
            "base_mode": "window_start", "shared_x": True,
            "window": {"start": "2024-01-02", "end": "2024-01-03"},
        }), rows)
        points = by_class(svg_root(markup), "rc-line-point")
        for name in ("a", "b"):
            selected = [point for point in points if point.attrib["data-series"] == name]
            self.assertEqual(
                ["2024-01-02", "2024-01-03"],
                [point.attrib["data-x"] for point in selected],
            )
            self.assertEqual(
                [100.0, 200.0],
                [float(point.attrib["data-normalized"]) for point in selected],
            )

    def test_normalized_line_shared_x_uses_one_common_base_date(self) -> None:
        rows = [
            {"x": "2024-01-01", "series": "a", "y": 5},
            {"x": "2024-01-02", "series": "a", "y": 10},
            {"x": "2024-01-03", "series": "a", "y": 20},
            {"x": "2024-01-02", "series": "b", "y": 40},
            {"x": "2024-01-03", "series": "b", "y": 80},
        ]
        for shared_x, expected_a_x, expected_a_values in (
            (True, ["2024-01-02", "2024-01-03"], [100.0, 200.0]),
            (False, ["2024-01-01", "2024-01-02", "2024-01-03"], [50.0, 100.0, 200.0]),
        ):
            with self.subTest(shared_x=shared_x):
                markup = render(component("normalized_line", options={
                    "base_mode": "window_start", "window": "all", "shared_x": shared_x,
                }), rows)
                points = by_class(svg_root(markup), "rc-line-point")
                a_points = [point for point in points if point.attrib["data-series"] == "a"]
                b_points = [point for point in points if point.attrib["data-series"] == "b"]
                self.assertEqual(expected_a_x, [point.attrib["data-x"] for point in a_points])
                self.assertEqual(
                    expected_a_values,
                    [float(point.attrib["data-normalized"]) for point in a_points],
                )
                self.assertEqual(
                    [100.0, 200.0],
                    [float(point.attrib["data-normalized"]) for point in b_points],
                )

    def test_normalized_line_supports_fixed_value_and_explicit_date_bases(self) -> None:
        rows = [
            {"x": "2024-01-01", "y": 5},
            {"x": "2024-01-02", "y": 10},
            {"x": "2024-01-03", "y": 20},
        ]
        for base_mode, base in (("fixed", 10), ("date", "2024-01-02")):
            with self.subTest(base_mode=base_mode):
                markup = render(component("normalized_line", options={
                    "base_mode": base_mode, "base": base, "window": "all",
                }), rows)
                points = by_class(svg_root(markup), "rc-line-point")
                self.assertEqual(
                    [50.0, 100.0, 200.0],
                    [float(point.attrib["data-normalized"]) for point in points],
                )

    def test_normalized_line_rejects_non_positive_or_unknown_bases(self) -> None:
        cases = [
            ({"base_mode": "window_start", "window": "all"}, -5),
            ({"base_mode": "window_start", "window": "all"}, 0),
            ({"base_mode": "fixed", "base": 0, "window": "all"}, 5),
            ({"base_mode": "date", "base": "A", "window": "all"}, -5),
        ]
        for options, first_value in cases:
            with self.subTest(options=options, first_value=first_value):
                with self.assertRaisesRegex(ValueError, "positive"):
                    render(component("normalized_line", options=options), [
                        {"x": "A", "y": first_value}, {"x": "B", "y": 10},
                    ])
        with self.assertRaisesRegex(ValueError, "base_mode"):
            render(component("normalized_line", options={
                "base_mode": "invented", "window": "all",
            }), [{"x": "A", "y": 5}])
        with self.assertRaisesRegex(ValueError, "window"):
            render(component("normalized_line", options={
                "base_mode": "window_start", "window": "invented",
            }), [{"x": "A", "y": 5}])

    def test_area_sparkline_and_stacked_area_reuse_line_geometry(self) -> None:
        rows = [
            {"x": "A", "series": "one", "y": 1},
            {"x": "B", "series": "one", "y": 2},
            {"x": "A", "series": "two", "y": 3},
            {"x": "B", "series": "two", "y": 4},
        ]
        combo = svg_root(render(component("line_area_combo"), rows[:2]))
        self.assertTrue(by_class(combo, "rc-line-area"))
        spark = svg_root(render(component("sparkline"), rows[:2]))
        self.assertTrue(by_class(spark, "rc-line-segment"))
        self.assertFalse(by_class(spark, "rc-axis-tick"))
        stacked = svg_root(render(component("stacked_area"), rows))
        self.assertEqual(2, len(by_class(stacked, "rc-stacked-area")))

    def test_range_band_draws_area_and_validates_bounds(self) -> None:
        markup = render(component("range_band"), [
            {"x": "A", "low": 2, "high": 5, "y": 3},
            {"x": "B", "low": 3, "high": 8, "y": 4},
        ])
        root = svg_root(markup)
        band = by_class(root, "rc-range-band")
        self.assertEqual(1, len(band))
        self.assertIn("Z", band[0].attrib["d"])
        self.assertTrue(by_class(root, "rc-line-segment"))
        with self.assertRaisesRegex(ValueError, "low"):
            render(component("range_band"), [{"x": "A", "low": 9, "high": 2}])


class BarAndOtherChartTests(unittest.TestCase):
    def test_zero_axis_and_signed_bars_are_real_geometry(self) -> None:
        rows = [{"label": "loss", "value": -2}, {"label": "gain", "value": 3}]
        for kind in ("line_chart", "bar_chart", "diverging_bar"):
            with self.subTest(kind=kind):
                data = [{"x": row["label"], "y": row["value"]} for row in rows] if kind == "line_chart" else rows
                root = svg_root(render(component(kind), data))
                self.assertTrue(by_class(root, "rc-zero-axis"))
        diverging = svg_root(render(component("diverging_bar"), rows))
        self.assertTrue(by_class(diverging, "rc-bar-negative"))
        self.assertTrue(by_class(diverging, "rc-bar-positive"))

    def test_ranked_bar_sorts_and_stacked_bar_draws_each_series(self) -> None:
        ranked = render(component("ranked_bar"), [
            {"label": "low", "value": 1}, {"label": "high", "value": 5},
        ])
        self.assertLess(ranked.index(">high<"), ranked.index(">low<"))
        stacked = svg_root(render(component("stacked_bar"), [
            {"label": "A", "series": "one", "value": 2},
            {"label": "A", "series": "two", "value": 3},
            {"label": "B", "series": "one", "value": -1},
            {"label": "B", "series": "two", "value": 4},
        ]))
        self.assertEqual(4, len(by_class(stacked, "rc-bar-stacked")))
        self.assertTrue(by_class(stacked, "rc-zero-axis"))

    def test_ranked_bar_input_order_active_rows_and_value_suffix(self) -> None:
        markup = render(component("ranked_bar", options={
            "rank_by": "input", "active_key": "W1", "value_suffix": "%",
        }), [
            {"id": "W1", "label": "first", "value": 30},
            {"id": "W2", "label": "current", "value": 60, "active": True},
            {"id": "De", "label": "tail", "value": 10},
        ])
        root = svg_root(markup)
        bars = by_class(root, "rc-bar")
        self.assertEqual(["first", "current", "tail"], [bar.attrib["data-category"] for bar in bars])
        active = [bar for bar in bars if "is-active" in bar.attrib.get("class", "").split()]
        self.assertEqual({"first", "current"}, {bar.attrib["data-category"] for bar in active})
        self.assertTrue(all(bar.attrib.get("data-active") == "true" for bar in active))
        inactive = next(bar for bar in bars if bar.attrib["data-category"] == "tail")
        self.assertNotIn("data-active", inactive.attrib)
        self.assertLess(float(inactive.attrib["fill-opacity"]), 1.0)
        self.assertEqual(
            ["30%", "60%", "10%"],
            [label.text for label in by_class(root, "rc-bar-value")],
        )

    def test_signed_colors_follow_market_convention_only_when_requested(self) -> None:
        rows = [{"label": "loss", "value": -2}, {"label": "gain", "value": 3}]
        expectations = {
            None: ("var(--accent)", "var(--accent)"),
            "semantic": ("var(--accent)", "var(--accent)"),
            "cn_market": ("var(--green)", "var(--red)"),
            "us_market": ("var(--red)", "var(--green)"),
        }
        for semantics, (negative, positive) in expectations.items():
            with self.subTest(chart="diverging_bar", semantics=semantics):
                extra = {} if semantics is None else {"color_semantics": semantics}
                root = svg_root(render(component("diverging_bar", **extra), rows))
                negative_bar = by_class(root, "rc-bar-negative")[0]
                positive_bar = by_class(root, "rc-bar-positive")[0]
                self.assertEqual(negative, negative_bar.attrib["fill"])
                self.assertEqual(positive, positive_bar.attrib["fill"])
                if semantics in (None, "semantic"):
                    self.assertNotIn(negative_bar.attrib["fill"], {"var(--neg)", "var(--pos)"})
                    self.assertNotIn(positive_bar.attrib["fill"], {"var(--neg)", "var(--pos)"})
        for semantics, negative, positive in (
            ("cn_market", "var(--green)", "var(--red)"),
            ("us_market", "var(--red)", "var(--green)"),
        ):
            with self.subTest(chart="heat_wall", semantics=semantics):
                root = svg_root(render(component("heat_wall", color_semantics=semantics), [
                    {"x": "A", "y": "row", "value": -1},
                    {"x": "B", "y": "row", "value": 2},
                ]))
                cells = by_class(root, "rc-heat-cell")
                self.assertEqual(negative, cells[0].attrib["fill"])
                self.assertEqual(positive, cells[1].attrib["fill"])

    def test_scatter_heat_and_progress_have_readable_marks(self) -> None:
        scatter = svg_root(render(component("scatter_plot"), [
            {"x": 1, "y": 2, "series": "a"}, {"x": 3, "y": 4, "series": "a"},
        ]))
        self.assertEqual(2, len(by_class(scatter, "rc-scatter-point")))
        heat = svg_root(render(component("heat_wall"), [
            {"x": "A", "y": "row 1", "value": -1},
            {"x": "B", "y": "row 1", "value": 2},
        ]))
        self.assertEqual(2, len(by_class(heat, "rc-heat-cell")))
        self.assertIn(">2<", ET.tostring(heat, encoding="unicode"))
        progress = svg_root(render(component("progress_scale"), {
            "label": "Done", "value": 65, "min": 0, "max": 100, "target": 80,
        }))
        self.assertTrue(by_class(progress, "rc-progress-fill"))
        self.assertTrue(by_class(progress, "rc-progress-target"))
        self.assertIn("65", ET.tostring(progress, encoding="unicode"))

    def test_reference_overlay_supports_base_and_standalone_previews(self) -> None:
        base = svg_root(render(component(
            "reference_overlay",
            options={"references": [
                {"axis": "y", "value": 3, "label": "target", "overlay_id": "threshold-overlay"},
                {"axis": "x", "value": 1, "label": "event", "overlay_id": "threshold-overlay"},
            ]},
            encoding={"x": "x", "y": "y"},
        ), [{"x": 0, "y": 1}, {"x": 2, "y": 4}]))
        self.assertTrue(by_class(base, "rc-line-segment"))
        reference_lines = by_class(base, "rc-reference-line")
        self.assertEqual(2, len(reference_lines))
        self.assertEqual(
            {"x", "y"}, {line.attrib["data-axis"] for line in reference_lines},
        )
        self.assertTrue(all(
            line.attrib.get("data-overlay-id") == "threshold-overlay"
            for line in reference_lines
        ))
        standalone = svg_root(render(component("reference_overlay"), {
            "rows": [], "references": [{"value": 10, "label": "floor"}],
        }))
        self.assertEqual(1, len(by_class(standalone, "rc-reference-line")))
        self.assertIn("floor", ET.tostring(standalone, encoding="unicode"))

    def test_small_multiples_embed_homogeneous_svg_panels(self) -> None:
        markup = render(component("small_multiples"), [
            {"series": "one", "x": "A", "y": 1},
            {"series": "one", "x": "B", "y": 2},
            {"series": "two", "x": "A", "y": 3},
            {"series": "two", "x": "B", "y": 4},
        ])
        root = svg_root(markup)
        panels = by_class(root, "rc-small-multiple-panel")
        self.assertEqual(2, len(panels))
        self.assertTrue(all(panel.tag.endswith("svg") for panel in panels))
        self.assertTrue(all(by_class(panel, "rc-line-segment") for panel in panels))

    def test_small_multiples_dispatches_real_scatter_panels(self) -> None:
        markup = render(component("small_multiples", options={
            "chart_type": "scatter_plot", "shared_y": True,
        }), [
            {"series": "one", "x": 1, "y": 2}, {"series": "one", "x": 2, "y": 4},
            {"series": "two", "x": 1, "y": 3}, {"series": "two", "x": 3, "y": 6},
        ])
        root = svg_root(markup)
        panels = by_class(root, "rc-small-multiple-panel")
        self.assertEqual(2, len(panels))
        self.assertTrue(all("x" in panel.attrib and "y" in panel.attrib for panel in panels))
        self.assertEqual([2, 2], [len(by_class(panel, "rc-scatter-point")) for panel in panels])
        self.assertFalse(by_class(root, "rc-line-segment"))

    def test_small_multiples_rejects_unsupported_panel_chart_types(self) -> None:
        with self.assertRaisesRegex(ValueError, "chart_type"):
            render(component("small_multiples", options={"chart_type": "heat_wall"}), [
                {"series": "one", "x": "A", "y": 1},
            ])

    def test_small_multiples_window_hooks_keep_all_windows_statically_readable(self) -> None:
        markup = render(component("small_multiples", options={
            "chart_type": "line_chart", "window_options": ["1m", "3m"],
        }), [
            {"window": "1m", "series": "one", "x": "A", "y": 1},
            {"window": "1m", "series": "one", "x": "B", "y": 2},
            {"window": "3m", "series": "one", "x": "A", "y": 2},
            {"window": "3m", "series": "one", "x": "B", "y": 3},
        ])
        self.assertEqual(2, len(re.findall(r'data-window-select="', markup)))
        self.assertEqual(2, len(re.findall(r'data-window-panel="', markup)))
        self.assertNotIn(" hidden", markup.lower())
        root = svg_root(markup)
        self.assertEqual(2, len(by_class(root, "rc-small-multiple-panel")))

    def test_normalized_mapping_datasets_use_the_same_kernels(self) -> None:
        cases = [
            ("line_chart", {"series": [{"name": "one", "points": [
                {"x": "A", "y": 1}, {"x": "B", "y": 2},
            ]}]}),
            ("bar_chart", {"categories": ["A", "B"], "series": [{"name": "one", "values": [1, 2]}]}),
            ("range_band", {"band": [{"x": "A", "low": 1, "high": 3}]}),
            ("heat_wall", {"groups": [{"label": "group", "cells": [{"x": "A", "value": 2}]}]}),
        ]
        for kind, data in cases:
            with self.subTest(kind=kind):
                root = svg_root(render(component(kind), data))
                self.assertTrue(list(root.iter()))
        panels = svg_root(render(component("small_multiples", options={"chart_type": "line_chart"}), {
            "panels": [{"name": "one", "data": [{"x": "A", "y": 1}, {"x": "B", "y": 2}]}],
        }))
        self.assertEqual(1, len(by_class(panels, "rc-small-multiple-panel")))


class ChartSafetyTests(unittest.TestCase):
    def test_all_user_text_is_escaped(self) -> None:
        markup = render(component(
            "reference_overlay", id='chart"><script>alert(1)</script>',
            title='<Growth & "Risk">',
            options={"references": [{"value": 2, "label": "<target & safe>"}]},
        ), [{"x": "<Jan & Co>", "y": 1}, {"x": "Feb", "y": 3}])
        self.assertNotIn("<Growth", markup)
        self.assertNotIn("<Jan", markup)
        self.assertNotIn("<target", markup)
        self.assertIn("&lt;Growth &amp;", markup)
        self.assertIn("&lt;Jan &amp; Co&gt;", markup)
        self.assertIn("&lt;target &amp; safe&gt;", markup)
        self.assertNotIn("<script", markup.lower())

    def test_only_named_palette_and_explicit_semantic_vars_are_accepted(self) -> None:
        rows = [{"x": "A", "y": 1}, {"x": "B", "y": 2}]
        for palette in (["accent"], ["var(--pos)"]):
            with self.subTest(palette=palette):
                markup = render(component("line_chart", options={"palette": palette}), rows)
                expected = "var(--accent)" if palette == ["accent"] else "var(--pos)"
                self.assertIn(expected, markup)
        for bad in (["red"], ["#ff0000"], ["url(https://example.test)"], ["var(--not-registered)"]):
            with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, "color"):
                render(component("line_chart", options={"palette": bad}), rows)

    def test_registry_required_data_is_enforced_instead_of_empty_success(self) -> None:
        for kind in sorted(CHART_TYPES):
            required = COMPONENTS[kind].data_keys
            if not required:
                continue
            with self.subTest(kind=kind, required=required):
                with self.assertRaisesRegex(ValueError, f"required dataset field.*{required[0]}"):
                    render(component(kind), {})
        with self.assertRaisesRegex(ValueError, "data"):
            render(component("ranked_bar"), None)

    def test_unknown_type_and_non_mapping_component_are_rejected(self) -> None:
        with self.assertRaisesRegex(ValueError, "type"):
            render({"id": "x", "type": "not-a-chart"}, [])
        with self.assertRaises(TypeError):
            render(None, [])


if __name__ == "__main__":
    unittest.main()

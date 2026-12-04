"""Tests for static state and temporal report components."""

import unittest
import xml.etree.ElementTree as ET

from shared.html_report import components_states as states


TYPES = {
    "state_ribbon", "state_matrix", "event_timeline", "event_calendar",
    "lifecycle_swimlane", "state_timeline",
}


def _elements(markup, class_name):
    root = ET.fromstring(markup)
    return [element for element in root.iter()
            if class_name in element.attrib.get("class", "").split()]


def _only_child(element, class_name):
    return next(item for item in element.iter()
                if item is not element and class_name in item.attrib.get("class", "").split())


class StateComponentTests(unittest.TestCase):
    def test_examples_are_minimal_renderable_datasets(self):
        self.assertEqual(set(states.EXAMPLES), TYPES)
        for kind, dataset in states.EXAMPLES.items():
            with self.subTest(kind=kind):
                result = states.render({"type": kind}, dataset)
                self.assertTrue(result)
                self.assertNotIn("rc-empty", result)
                self.assertNotIn("<script", result.lower())
                self.assertNotIn("javascript:", result.lower())

    def test_empty_data_and_unknown_type(self):
        for kind in TYPES:
            for dataset in (None, [], {}):
                with self.subTest(kind=kind, dataset=dataset):
                    self.assertIn("rc-empty", states.render({"type": kind}, dataset))
        with self.assertRaises(ValueError):
            states.render({"type": "not_registered"}, {})
        with self.assertRaises(ValueError):
            states.render({}, {})

    def test_state_ribbon_encoding_and_escaping(self):
        result = states.render({
            "type": "state_ribbon",
            "options": {"show_status": True},
            "encoding": {"label": "name", "status": "phase", "description": "note"},
        }, {"steps": [{"name": "<Build>", "phase": "done", "note": "A & B"}]})
        self.assertIn("&lt;Build&gt;", result)
        self.assertIn("done", result)
        self.assertIn("A &amp; B", result)
        self.assertIn("var(--pos)", result)

    def test_state_matrix_renders_badges_without_raw_markup(self):
        result = states.render({
            "type": "state_matrix",
            "encoding": {"label": "name", "values": "cells"},
        }, {
            "columns": [{"key": "s1", "label": "Stage <1>"}],
            "rows": [{"name": "A & B", "cells": {
                "s1": {"label": "<Ready>", "status": "success"},
            }}],
        })
        self.assertIn("Stage &lt;1&gt;", result)
        self.assertIn("A &amp; B", result)
        self.assertIn("&lt;Ready&gt;", result)
        self.assertIn("var(--pos)", result)

    def test_event_timeline_sequence_order_limit_and_escaping(self):
        result = states.render({
            "type": "event_timeline",
            "options": {"date_scale": "sequence", "reverse": True, "max_items": 2},
            "encoding": {"date": "at", "title": "name", "description": "note"},
        }, [
            {"at": "2026-01-01", "name": "One"},
            {"at": "2026-02-01", "name": "Two"},
            {"at": "2026-03-01", "name": "<Three>", "note": "A & B"},
        ])
        self.assertIn("&lt;Three&gt;", result)
        self.assertIn("Two", result)
        self.assertNotIn("One", result)
        self.assertIn("A &amp; B", result)
        self.assertIn('class="rc-event-timeline"', result)
        self.assertNotIn("<svg", result)

    def test_event_timeline_calendar_positions_dates_and_stacks_same_day_labels(self):
        dataset = {"events": [
            {"date": "2026-01-01", "title": "Before"},
            {"date": "2026-01-03", "title": "Same day <A>", "description": "Path <A>"},
            {"date": "2026-01-03", "title": "Same day & B", "description": "Path & B"},
            {"date": "2026-01-07", "title": "After"},
        ]}
        for options in ({}, {"date_scale": "calendar", "lane_collision": "stack"}):
            with self.subTest(options=options):
                result = states.render({"type": "event_timeline", "options": options}, dataset)
                svg = _only_child(ET.fromstring(result), "rc-event-date-timeline")
                nodes = _elements(result, "rc-event-date-node")
                self.assertEqual([node.attrib["data-date"] for node in nodes],
                                 ["2026-01-01", "2026-01-03", "2026-01-03", "2026-01-07"])
                dots = [_only_child(node, "rc-event-date-dot") for node in nodes]
                xs = [float(dot.attrib["cx"]) for dot in dots]
                self.assertEqual(xs[1], xs[2])
                self.assertAlmostEqual((xs[1] - xs[0]) / (xs[3] - xs[1]), 0.5, places=4)
                labels = [_only_child(node, "rc-event-date-label") for node in nodes]
                first_lane = int(labels[1].attrib["data-lane"])
                second_lane = int(labels[2].attrib["data-lane"])
                self.assertNotEqual(first_lane, second_lane)
                self.assertEqual(first_lane * second_lane, -abs(first_lane * second_lane))
                self.assertEqual(svg.tag, "{http://www.w3.org/2000/svg}svg")
                self.assertFalse(_elements(result, "rc-event-timeline"))
                self.assertIn("Same day &lt;A&gt;", result)
                self.assertIn("Same day &amp; B", result)
                self.assertIn("Path &lt;A&gt;", result)
                self.assertIn("Path &amp; B", result)
                self.assertNotIn("<script", result.lower())

    def test_event_timeline_calendar_marks_report_date_category_and_relative_days(self):
        result = states.render({
            "type": "event_timeline",
            "options": {
                "date_scale": "calendar",
                "report_date": "2026-01-02",
                "category_map": {
                    "macro": {"label": "Macro & policy", "color": "var(--accent)"},
                    "risk": "var(--neg)",
                },
            },
        }, {"events": [
            {"date": "2026-01-01", "title": "Past", "category": "risk", "color": "var(--violet)"},
            {"date": "2026-01-02", "title": "Today", "category": "macro", "description": "Current <path>"},
            {"date": "2026-01-04", "title": "Future", "category": "risk", "days": 2,
             "date_line": "Day 01-04 · +2d"},
        ]})
        report_line = _only_child(ET.fromstring(result), "rc-event-report-line")
        self.assertEqual(report_line.attrib["data-date"], "2026-01-02")
        self.assertEqual(report_line.attrib["x1"], report_line.attrib["x2"])
        report_label = _only_child(ET.fromstring(result), "rc-event-report-marker")
        self.assertIn("今日", "".join(report_label.itertext()))
        nodes = _elements(result, "rc-event-date-node")
        by_date = {node.attrib["data-date"]: node for node in nodes}
        today = by_date["2026-01-02"]
        self.assertIn("is-today", today.attrib["class"].split())
        self.assertEqual(today.attrib["data-category"], "macro")
        self.assertEqual(_only_child(today, "rc-event-date-dot").attrib["fill"], "var(--accent)")
        self.assertEqual(_only_child(today, "rc-event-date-dot").attrib["cx"], report_line.attrib["x1"])
        self.assertTrue(_elements(ET.tostring(today, encoding="unicode"), "rc-event-today-ring"))
        future = by_date["2026-01-04"]
        self.assertEqual(future.attrib["data-days"], "2")
        self.assertEqual(_only_child(future, "rc-event-date-dot").attrib["fill"], "var(--neg)")
        date_line = _only_child(future, "rc-event-date-line")
        self.assertEqual("".join(date_line.itertext()), "Day 01-04 · +2d")
        past = by_date["2026-01-01"]
        self.assertEqual(_only_child(past, "rc-event-date-dot").attrib["fill"], "var(--violet)")
        self.assertIn("Current &lt;path&gt;", result)
        self.assertIn("Macro &amp; policy", result)

    def test_event_calendar_builds_requested_static_month(self):
        result = states.render({
            "type": "event_calendar",
            "options": {"year": 2026, "month": 2, "week_start": "sunday"},
            "encoding": {"date": "at", "title": "name"},
        }, {"events": [
            {"at": "2026-02-01", "name": "<Launch>", "status": "active"},
            {"at": "2026-02-01T10:00:00", "name": "Review & QA"},
            {"at": "2026-03-01", "name": "Outside"},
        ]})
        self.assertIn("2026-02", result)
        self.assertIn("&lt;Launch&gt;", result)
        self.assertIn("Review &amp; QA", result)
        self.assertNotIn("Outside", result)
        self.assertEqual(result.count("<table"), 1)
        self.assertNotIn("<script", result)

    def test_lifecycle_swimlane_uses_lane_and_step_encodings(self):
        result = states.render({
            "type": "lifecycle_swimlane",
            "encoding": {"lane": "group", "steps": "phases", "label": "name"},
        }, {"lanes": [{"group": "<Team>", "phases": [
            {"name": "Plan & build", "status": "warning"},
        ]}]})
        self.assertIn("&lt;Team&gt;", result)
        self.assertIn("Plan &amp; build", result)
        self.assertIn("var(--warn)", result)

    def test_state_timeline_svg_supports_numeric_and_date_scales(self):
        component = {
            "type": "state_timeline",
            "options": {"width": 500, "row_height": 40},
            "encoding": {"lane": "group", "label": "name", "start": "from", "end": "to"},
        }
        result = states.render(component, [
            {"group": "<Worker>", "name": "Idle & wait", "from": 0, "to": 2, "status": "warning"},
            {"group": "<Worker>", "name": "Run", "from": 2, "to": 6, "status": "success"},
            {"group": "Worker", "name": "Checkpoint", "from": 6},
        ])
        self.assertIn("<svg", result)
        self.assertIn('viewBox="0 0 500', result)
        self.assertIn("&lt;Worker&gt;", result)
        self.assertIn("Idle &amp; wait", result)
        self.assertIn("<rect", result)
        self.assertIn("<circle", result)
        self.assertIn("var(--warn)", result)

        dated = states.render({"type": "state_timeline"}, [{
            "state": "Active", "start": "2026-01-01", "end": "2026-01-03", "status": "active",
        }])
        self.assertIn("<svg", dated)
        self.assertIn("2026-01-01", dated)

    def test_long_state_matrix_counts_only_recorded_transitions(self):
        result = states.render({
            "type": "state_matrix",
            "options": {"align_by": "id", "show_transition_count": True},
        }, {
            "entities": [{"id": "e1", "label": "<Entity>"}],
            "dates": ["d1", "d2", "d3"],
            "cells": [
                {"entity_id": "e1", "date": "d1", "state": "one"},
                {"entity_id": "e1", "date": "d3", "state": "two", "color": "var(--blue)"},
            ],
            "state_map": {"one": {"label": "One"}, "two": {"label": "Two"}},
        })
        self.assertIn("&lt;Entity&gt;", result)
        self.assertIn("One", result)
        self.assertIn("Two", result)
        self.assertIn("var(--blue)", result)
        self.assertIn('class="rc-transition-count">1</td>', result)

    def test_ribbon_merge_and_lifecycle_window_policies(self):
        ribbon = states.render({
            "type": "state_ribbon",
            "options": {"merge_runs": True, "date_axis": True},
        }, {
            "rows": [{"date": "d1", "state": "a"}, {"date": "d2", "state": "a"},
                     {"date": "d3", "state": "b"}],
            "state_map": {"a": {"label": "A"}, "b": {"label": "B"}},
        })
        self.assertEqual(ribbon.count('class="rc-ribbon-step"'), 2)
        self.assertIn("d1 – d2", ribbon)

        dataset = {
            "entities": [{"id": "e", "label": "Entity"}],
            "dates": ["d1", "d2"],
            "states": [
                {"entity_id": "e", "date": "d1", "state": "active", "label": "Old"},
                {"entity_id": "e", "date": "d2", "state": "pending", "label": "New",
                 "stale": True, "note": "<evidence>"},
            ],
        }
        skipped = states.render({"type": "lifecycle_swimlane",
                                 "options": {"window": "all", "currency_policy": "skip"}}, dataset)
        self.assertIn("Old", skipped)
        self.assertNotIn("New", skipped)
        current = states.render({"type": "lifecycle_swimlane",
                                 "options": {"window": 1, "currency_policy": "allow",
                                             "evidence_fields": ["note"]}}, dataset)
        self.assertIn("New", current)
        self.assertNotIn("Old", current)
        self.assertIn("&lt;evidence&gt;", current)
        with self.assertRaises(ValueError):
            states.render({"type": "lifecycle_swimlane",
                           "options": {"window": "all", "currency_policy": "error"}}, dataset)

    def test_daily_state_timeline_aligns_axes_and_preserves_gaps(self):
        dates = ["2026-01-01", "2026-01-02", "2026-01-03", "2026-01-04"]
        result = states.render({
            "type": "state_timeline",
            "options": {
                "align_dates": dates,
                "event_bands": [{"date": "2026-01-02", "label": "Gate <window>", "tone": "accent"}],
            },
        }, {
            "states": [
                {"date": dates[0], "state": "<A>"},
                {"date": dates[2], "state": "<A>"},
                {"date": dates[3], "state": "B"},
            ],
            "numeric_panels": [{
                "key": "washout", "label": "Wash & <out>", "max": 6, "threshold": 2,
                "values": [{"date": dates[0], "value": 1}, {"date": dates[1], "value": 4},
                           {"date": dates[2], "value": None}, {"date": dates[3], "value": "bad"}],
            }],
            "binary_events": [{"date": dates[2], "gate": False, "details": {"note": "<unsafe>"}},
                              {"date": dates[3], "gate": True, "details": {}}],
        })
        self.assertEqual([item.attrib["data-date"] for item in _elements(result, "rc-axis-date")], dates)
        runs = _elements(result, "rc-state-band")
        self.assertEqual([(item.attrib["data-start"], item.attrib["data-end"]) for item in runs],
                         [(dates[0], dates[0]), (dates[2], dates[2]), (dates[3], dates[3])])
        missing = _elements(result, "rc-state-missing")
        self.assertEqual([item.attrib["data-date"] for item in missing], [dates[1]])
        self.assertFalse(any(item.tag.endswith("rect") for item in missing[0].iter()))
        bars = _elements(result, "rc-numeric-bar")
        self.assertEqual([(item.attrib["data-date"], item.attrib["data-value"]) for item in bars],
                         [(dates[0], "1"), (dates[1], "4")])
        self.assertEqual(len(_elements(result, "rc-numeric-threshold")), 1)
        self.assertEqual([item.attrib["data-date"] for item in _elements(result, "rc-binary-event")],
                         [dates[2], dates[3]])
        bands = _elements(result, "rc-event-band")
        self.assertEqual([item.attrib["data-date"] for item in bands], [dates[1]])
        self.assertIn("Gate &lt;window&gt;", result)
        self.assertIn("Wash &amp; &lt;out&gt;", result)
        self.assertIn("&lt;unsafe&gt;", result)
        self.assertNotIn("<A>", result)

    def test_binary_gate_height_does_not_scale_with_leg_count(self):
        result = states.render({"type": "state_timeline", "options": {"event_bands": True}}, {
            "binary_events": [
                {"date": "2026-01-01", "gate": False, "details": {"legs": 1}},
                {"date": "2026-01-02", "gate": False, "details": {"legs": 3}},
                {"date": "2026-01-03", "gate": True, "details": {"legs": 4}},
            ],
        })
        events = _elements(result, "rc-binary-event")
        self.assertEqual(len(events), 3)
        bars = {item.attrib["data-date"]: _only_child(item, "rc-gate-bar") for item in events}
        first, third = bars["2026-01-01"], bars["2026-01-02"]
        gate = bars["2026-01-03"]
        self.assertEqual(first.attrib["height"], third.attrib["height"])
        self.assertEqual(first.attrib["fill-opacity"], third.attrib["fill-opacity"])
        self.assertGreater(float(gate.attrib["height"]), float(first.attrib["height"]))
        self.assertEqual([item.attrib["data-date"] for item in _elements(result, "rc-event-band")],
                         ["2026-01-03"])
        self.assertFalse(_elements(result, "rc-state-band"))

    def test_numeric_panel_options_read_values_from_daily_state_rows(self):
        result = states.render({
            "type": "state_timeline",
            "options": {"numeric_panels": [{"key": "score", "label": "Score", "max": 5, "threshold": 2}]},
        }, {"states": [{"date": "2026-01-01", "state": "A", "score": 1},
                       {"date": "2026-01-02", "state": "A", "score": 3}]})
        self.assertEqual([item.attrib["data-value"] for item in _elements(result, "rc-numeric-bar")],
                         ["1", "3"])
        self.assertEqual(len(_elements(result, "rc-numeric-threshold")), 1)


if __name__ == "__main__":
    unittest.main()

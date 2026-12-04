"""Tests for static, data-only content report components."""

import unittest

from shared.html_report import components_content as content


TYPES = {
    "prose", "data_table", "matrix_table", "status_badge", "callout",
    "summary_hero", "metric_grid", "card_grid", "disclosure", "version_timeline",
}


class ContentComponentTests(unittest.TestCase):
    def test_examples_are_minimal_renderable_datasets(self):
        self.assertEqual(set(content.EXAMPLES), TYPES)
        for kind, dataset in content.EXAMPLES.items():
            with self.subTest(kind=kind):
                result = content.render({"type": kind}, dataset)
                self.assertTrue(result)
                self.assertNotIn("rc-empty", result)
                self.assertNotIn("<script", result.lower())
                self.assertNotIn("javascript:", result.lower())

    def test_empty_data_and_unknown_type(self):
        for kind in TYPES:
            for dataset in (None, [], {}):
                with self.subTest(kind=kind, dataset=dataset):
                    self.assertIn("rc-empty", content.render({"type": kind}, dataset))
        with self.assertRaises(ValueError):
            content.render({"type": "not_registered"}, {})
        with self.assertRaises(ValueError):
            content.render({}, {})

    def test_prose_and_callout_escape_all_text(self):
        result = content.render(
            {"type": "prose"},
            {"paragraphs": ["<b>not markup</b>", "A & B"]},
        )
        self.assertEqual(result.count("<p"), 2)
        self.assertIn("&lt;b&gt;not markup&lt;/b&gt;", result)
        self.assertIn("A &amp; B", result)

        result = content.render(
            {"type": "callout", "options": {"tone": "negative"}},
            {"title": "<img src=x onerror=alert(1)>", "text": "Use <tags> & text"},
        )
        self.assertNotIn("<img", result)
        self.assertIn("&lt;img src=x onerror=alert(1)&gt;", result)
        self.assertIn("Use &lt;tags&gt; &amp; text", result)
        self.assertIn("var(--neg)", result)

    def test_data_table_supports_encoding_columns_and_row_limit(self):
        component = {
            "type": "data_table",
            "options": {"max_rows": 1},
            "encoding": {"columns": [
                {"field": "n", "label": "Name"},
                {"field": "v", "label": "Value", "digits": 1, "suffix": "%"},
            ]},
        }
        result = content.render(component, {"rows": [
            {"n": "<Alpha>", "v": 2}, {"n": "Beta", "v": 3},
        ]})
        self.assertIn("Name", result)
        self.assertIn("2%", result)
        self.assertIn("&lt;Alpha&gt;", result)
        self.assertNotIn("Beta", result)

    def test_matrix_table_supports_wide_and_status_cells(self):
        component = {
            "type": "matrix_table",
            "encoding": {"label": "name", "values": "cells"},
        }
        result = content.render(component, {
            "columns": [{"key": "q1", "label": "Q1"}],
            "rows": [{"name": "<A>", "cells": {"q1": {"value": 3, "tone": "positive"}}}],
        })
        self.assertIn("Q1", result)
        self.assertIn("&lt;A&gt;", result)
        self.assertIn(">3</", result)
        self.assertIn("var(--pos)", result)

    def test_badges_hero_metric_and_card_grids(self):
        result = content.render({"type": "status_badge"}, [
            {"label": "<Ready>", "status": "success"},
            {"label": "Delayed", "status": "warning"},
        ])
        self.assertIn("&lt;Ready&gt;", result)
        self.assertIn("var(--pos)", result)
        self.assertIn("var(--warn)", result)

        result = content.render({
            "type": "summary_hero",
            "options": {"eyebrow": "Overview"},
            "encoding": {"title": "headline", "value": "amount", "description": "details"},
        }, {"headline": "A < B", "amount": 12, "details": "Plain & safe"})
        self.assertIn("A &lt; B", result)
        self.assertIn("Plain &amp; safe", result)
        self.assertIn("Overview", result)

        result = content.render({
            "type": "metric_grid",
            "options": {"columns": 2, "digits": 1, "suffix": " USD"},
            "encoding": {"label": "name", "value": "amount", "delta": "change"},
        }, {"metrics": [{"name": "Revenue", "amount": 12.5, "change": "+2"}]})
        self.assertIn("repeat(2", result)
        self.assertIn("12.5 USD", result)
        self.assertIn("+2", result)

        result = content.render({
            "type": "card_grid",
            "options": {"columns": 2},
            "encoding": {"title": "name", "body": "copy"},
        }, {"items": [{"name": "<Card>", "copy": "Body & more", "status": "active"}]})
        self.assertIn("repeat(2", result)
        self.assertIn("&lt;Card&gt;", result)
        self.assertIn("Body &amp; more", result)

    def test_disclosure_and_version_timeline_options(self):
        result = content.render({
            "type": "disclosure",
            "options": {"open": True},
            "encoding": {"summary": "heading", "text": "body"},
        }, {"heading": "Show <details>", "body": "Static & readable"})
        self.assertIn("<details open", result)
        self.assertIn("Show &lt;details&gt;", result)
        self.assertIn("Static &amp; readable", result)

        result = content.render({
            "type": "version_timeline",
            "options": {"reverse": True, "max_items": 2},
            "encoding": {"version": "name", "title": "summary"},
        }, {"versions": [
            {"name": "v1", "date": "2026-01-01", "summary": "One"},
            {"name": "v2", "date": "2026-02-01", "summary": "Two"},
            {"name": "v3", "date": "2026-03-01", "summary": "<Three>"},
        ]})
        self.assertIn("v3", result)
        self.assertIn("v2", result)
        self.assertNotIn("v1", result)
        self.assertIn("&lt;Three&gt;", result)

    def test_registry_matrix_and_callout_options(self):
        matrix = content.render({"type": "matrix_table"}, {
            "columns": [{"id": "c1", "label": "Column"}],
            "rows": [{"id": "r1", "label": "Row"}],
            "cells": [{"row_id": "r1", "column_id": "c1", "value": 0, "tone": "positive"}],
        })
        self.assertIn(">0</", matrix)
        self.assertIn("var(--pos)", matrix)

        result = content.render({
            "type": "callout",
            "options": {
                "title": "<Note>", "body": "Body & text", "collapsible": True,
                "fields": {"Source": "<A>"}, "badges": ["<Ready>"],
            },
        }, {"kind": "warning"})
        self.assertIn("<details", result)
        self.assertIn("&lt;Note&gt;", result)
        self.assertIn("Body &amp; text", result)
        self.assertIn("&lt;A&gt;", result)
        self.assertIn("&lt;Ready&gt;", result)
        self.assertIn("var(--warn)", result)

    def test_prose_and_metric_registry_options(self):
        result = content.render({
            "type": "prose",
            "options": {"frontmatter": "strip", "preserve_linebreaks": True, "allow_raw_html": True},
        }, "---\ntitle: hidden\n---\nA <b>bold</b>\nnext")
        self.assertNotIn("title: hidden", result)
        self.assertIn("A &lt;b&gt;bold&lt;/b&gt;<br/>next", result)
        self.assertNotIn("<b>", result)

        result = content.render({
            "type": "metric_grid",
            "options": {"value_format": {"digits": 1, "suffix": "%"}, "sign_value": True},
        }, {"items": [{"label": "Coverage", "value": 98.26, "delta": 1}]})
        self.assertIn("98.3%", result)
        self.assertIn("+1", result)


if __name__ == "__main__":
    unittest.main()

from __future__ import annotations

import json
import re
import sys
import tempfile
import unittest
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from html_report import (
    HtmlReportBuilder,
    RenderPlan,
    SectionContract,
    SectionSpec,
)
from html_report.attestation import FINALIZE_RUNTIME_JS
from html_report.component_decorations import OrderedListCardsDecoration
from html_report.decorations import HeroDecoration
from html_report.render_check import check_browser


CHROME = Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")


def component_plan(*, lazy: bool = False) -> RenderPlan:
    components = [
        {
            "id": "summary", "type": "summary_hero", "purpose": "摘要",
            "dataset": "markdown", "anchor": {"section": "hero", "legacy_titles": ["结论"]},
            "options": {"heading_prefix": "结论", "stop_mode": "section"},
        },
        {
            "id": "events", "type": "card_grid", "purpose": "事件卡",
            "dataset": "markdown", "anchor": {"section": "events", "legacy_titles": ["今日边际变化"]},
            "options": {"source": "ordered_list", "section": "events", "heading_prefix": "今日边际变化"},
        },
        {
            "id": "line", "type": "line_chart", "purpose": "趋势",
            "dataset": "line", "anchor": {"section": "hero"},
            "options": {}, "encoding": {},
        },
        {
            "id": "threshold", "type": "reference_overlay", "purpose": "阈值",
            "dataset": "marks", "anchor": {"section": "hero"},
            "options": {"host_id": "line"}, "encoding": {},
        },
    ]
    datasets = {
        "line": [{"x": "A", "y": 1}, {"x": "B", "y": 2}],
        "marks": {"references": [{"axis": "y", "value": 1.5, "label": "阈值"}]},
    }
    if lazy:
        components = [{
            "id": "explorer", "type": "master_detail_explorer", "purpose": "懒加载",
            "dataset": "items", "anchor": {"section": "hero"},
            "options": {
                "initial_select": "one",
                "lazy_loader": {"base_url": "missing/", "version": "v1", "items": {"one": "404.json"}},
            },
        }]
        datasets = {"items": {"items": [{"id": "one", "title": "对象", "details": {}}]}}
    return RenderPlan(components=components, datasets=datasets)


def page_html(*, lazy: bool = False) -> str:
    builder = HtmlReportBuilder(
        title="测试",
        build_id="runtime-test",
        contract=SectionContract(version="runtime-test/1", sections=[
            SectionSpec(key="hero", patterns=["^结论$"]),
            SectionSpec(key="events", patterns=["^今日边际变化$"]),
        ]),
    )
    builder.add_render_plan(component_plan(lazy=lazy))
    return builder.render("# 测试\n\n## 结论\n\n摘要正文。\n\n## 今日边际变化\n\n1. **事件** 内容\n")


class BrowserRuntimeTests(unittest.TestCase):
    def setUp(self) -> None:
        if not CHROME.exists():
            self.skipTest("Chrome is not installed")
        try:
            from playwright.sync_api import sync_playwright  # noqa: F401
        except ModuleNotFoundError:
            self.skipTest("Playwright is not installed")

    def check(self, html: str):
        with tempfile.TemporaryDirectory() as raw:
            path = Path(raw) / "page.html"
            path.write_text(html, encoding="utf-8")
            return check_browser(str(path), 8000)

    def test_normal_component_and_decoration_manifest_passes(self) -> None:
        result = self.check(page_html())
        self.assertEqual(result["status"], "ok", result["problems"])
        self.assertIn("events", result["detail"]["components"])
        self.assertIn("summary", result["detail"]["components"])

    def test_missing_finalizer_cannot_be_replaced_by_component_report(self) -> None:
        html = page_html().replace(f"<script>{FINALIZE_RUNTIME_JS}</script>", "")
        result = self.check(html)
        self.assertEqual(result["status"], "error")
        self.assertTrue(any("finalizer" in item["message"] for item in result["problems"]), result["problems"])

    def test_mismatched_component_build_id_fails(self) -> None:
        html = page_html().replace("runtime-test-", "different-", 1)
        # Replace only the component manifest's build ID, not the section manifest.
        marker = '<script id="component-manifest" type="application/json">'
        payload = html.split(marker, 1)[1].split("</script>", 1)[0]
        parsed = json.loads(payload)
        parsed["build_id"] = "component-only-build"
        html = html.replace(payload, json.dumps(parsed, ensure_ascii=False), 1)
        result = self.check(html)
        self.assertEqual(result["status"], "error")
        self.assertTrue(any(item["scope"] == "build" for item in result["problems"]), result["problems"])

    def test_missing_decoration_root_and_overlay_mark_fail(self) -> None:
        decoration = OrderedListCardsDecoration(
            component_id="events", section="events", heading_prefix="今日边际变化"
        )
        html = page_html().replace(decoration.js, "")
        result = self.check(html)
        self.assertEqual(result["status"], "error", result["problems"])
        html = page_html().replace('data-overlay-id="threshold"', "")
        result = self.check(html)
        self.assertEqual(result["status"], "error", result["problems"])

    def test_lazy_404_is_a_failed_component_not_a_late_success(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            (root / "master.html").write_text(page_html(lazy=True), encoding="utf-8")

            class QuietHandler(SimpleHTTPRequestHandler):
                def log_message(self, *args):
                    pass

            server = ThreadingHTTPServer(("127.0.0.1", 0), partial(QuietHandler, directory=str(root)))
            Thread(target=server.serve_forever, daemon=True).start()
            try:
                result = check_browser(f"http://127.0.0.1:{server.server_port}/master.html", 8000)
            finally:
                server.shutdown()
                server.server_close()
            self.assertEqual(result["status"], "error")
            self.assertTrue(any("lazy" in item["scope"] or "lazy" in item["message"] for item in result["problems"]), result["problems"])


class DecorationSerializationTests(unittest.TestCase):
    def test_script_close_and_unicode_separators_cannot_escape_configuration(self) -> None:
        hostile = "</script><script>alert(1)</script>\u2028\u2029"
        decoration = OrderedListCardsDecoration(
            component_id="events", section='x" ]', heading_prefix=hostile,
        )
        script = decoration.js
        self.assertNotIn("</script><script>alert(1)</script>", script)
        self.assertIn("\\u003c/script\\u003e", script)
        self.assertIn("\\u2028", script)
        self.assertIn("\\u2029", script)
    def test_hero_regex_literals_cannot_close_script_or_break_regex(self) -> None:
        decoration = HeroDecoration(
            heading_prefix="结论",
            keyword_pattern=r"</script><script>alert(1)</script>|A/B|A\/B",
            number_units=r"%|</script>|A/B",
        )
        script = decoration.js
        self.assertNotIn("</script>", script)
        self.assertIn("\\u003c", script)
        self.assertIn("\\u002f", script)
        self.assertIn("A\\/B", script)


if __name__ == "__main__":
    unittest.main()

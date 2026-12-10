from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))

import collect_news  # noqa: E402
import prepare_report_data  # noqa: E402


ANTHROPIC_SOURCE = {
    "name": "Anthropic Engineering",
    "url": "https://www.anthropic.com/engineering",
    "article_pattern": r"https://www\.anthropic\.com/research/[^/?#]+/?",
    "category": "ai",
    "max_articles": 30,
}


class OfficialWebTests(unittest.TestCase):
    def test_anthropic_links_are_deduped_and_article_dates_are_authoritative(self):
        listing = """
            <a href="/research">Research</a>
            <a href="/research/rust-agents"></a>
            <a href="/research/rust-agents">Duplicate</a>
            <a href="/research/agent-memory">Agent memory</a>
        """
        bodies = {
            ANTHROPIC_SOURCE["url"]: listing,
            "https://www.anthropic.com/research/rust-agents": """
                <html><head><meta property="og:title" content="Migrating our API to Rust">
                <meta property="article:published_time" content="2026-12-10T00:00:00Z">
                <meta name="description" content="Official engineering details"></head></html>
            """,
            "https://www.anthropic.com/research/agent-memory": """
                <html><head><meta property="og:title" content="The components of agent memory">
                <script type="application/ld+json">{"datePublished":"2026-12-09T00:00:00Z"}</script>
                </head></html>
            """,
        }
        with patch.object(collect_news.http_utils, "fetch_text", side_effect=lambda url, **kwargs: bodies[url]):
            items = collect_news.collect_official_web_source(
                ANTHROPIC_SOURCE, timeout=5, limit=None, date_key="2026-12-10"
            )
        articles = [item for item in items if item.source_type == "official_web"]
        self.assertEqual(len(articles), 2)
        self.assertEqual(articles[0].title, "Migrating our API to Rust")
        self.assertEqual(articles[0].published_at, "2026-12-10T08:00:00+08:00")
        self.assertEqual(articles[0].content, "Official engineering details")
        self.assertEqual(articles[1].published_at, "2026-12-09T08:00:00+08:00")
        self.assertEqual((articles[0].metadata or {})["category"], "ai")

    def test_listing_date_is_fallback_for_seed_articles(self):
        source = {
            "name": "ByteDance Seed Blog",
            "url": "https://seed.bytedance.com/zh/",
            "article_pattern": r"https://seed\.bytedance\.com/zh/blog/[^/?#]+/?",
            "category": "ai",
        }
        bodies = {
            source["url"]: '<a href="/zh/blog/seed-audio">Seed Audio 1.5 发布 2026.11.30</a>',
            "https://seed.bytedance.com/zh/blog/seed-audio": """
                <meta property="og:title" content="Seed Audio 1.5">
                <meta name="description" content="Official release">
            """,
        }
        with patch.object(collect_news.http_utils, "fetch_text", side_effect=lambda url, **kwargs: bodies[url]):
            items = collect_news.collect_official_web_source(
                source, timeout=5, limit=None, date_key="2026-11-30"
            )
        articles = [item for item in items if item.source_type == "official_web"]
        self.assertEqual(len(articles), 1)
        self.assertEqual(articles[0].published_at, "2026-11-30T00:00:00+08:00")
        self.assertEqual((articles[0].metadata or {})["published_hint"], "2026-11-30")

    def test_kimi_modified_date_is_explicitly_labelled(self):
        html = """
            <meta property="og:title" content="Kimi K3.1 Pro">
            <script type="application/ld+json">{"dateModified":"2026-10-24"}</script>
        """
        source = {"name": "Kimi Research Blog", "url": "https://www.kimi.com/blog/", "date_fallback": "dateModified"}
        item = collect_news.parse_official_article(
            html, {"url": "https://www.kimi.com/en/blog/kimi-k3-1-pro"}, source
        )
        self.assertIsNotNone(item)
        self.assertEqual(item.published_at, "2026-10-24T00:00:00+08:00")
        self.assertEqual((item.metadata or {})["date_field"], "dateModified")

    def test_missing_publication_date_is_visible_as_diagnostic(self):
        source = dict(ANTHROPIC_SOURCE)
        bodies = {
            source["url"]: '<a href="/research/no-date">No date</a>',
            "https://www.anthropic.com/research/no-date": "<title>No date</title>",
        }
        with patch.object(collect_news.http_utils, "fetch_text", side_effect=lambda url, **kwargs: bodies[url]):
            items = collect_news.collect_official_web_source(
                source, timeout=5, limit=None, date_key="2026-12-10"
            )
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0].source_type, "error")
        self.assertEqual((items[0].metadata or {})["error_type"], "missing_article_fields")

    def test_official_articles_enter_enrichment_candidates(self):
        item = {
            "id": "official-1",
            "source_type": "official_web",
            "title": "Anthropic engineering",
            "url": "https://www.anthropic.com/research/rust-agents",
        }
        candidates = prepare_report_data.build_enrichment_candidates([item])
        self.assertEqual(len(candidates), 1)
        self.assertEqual(candidates[0]["target_type"], "article_url")
        self.assertEqual(candidates[0]["target_url"], item["url"])


if __name__ == "__main__":
    unittest.main()

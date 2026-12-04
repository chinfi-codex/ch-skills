import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from collect_fed_odds import normalize_kalshi, normalize_polymarket
from collect_fed_text import discover_regional_links, extract_text, parse_rss
from collect_nowcast import parse_nowcast_html


class CollectorTests(unittest.TestCase):
    def test_nowcast_tables_and_blank_actual_cells(self):
        parsed = parse_nowcast_html((ROOT / "tests/fixtures/nowcast.html").read_text())
        november = parsed["monthly"]["2026-11"]
        self.assertEqual(november["cpi"]["mom"], 0.07)
        self.assertEqual(november["core_pce"]["yoy"], 3.32)
        october = parsed["monthly"]["2026-10"]
        self.assertNotIn("cpi", october)
        self.assertEqual(october["pce"]["mom"], 0.31)

    def test_polymarket_uses_all_hike_siblings(self):
        events = json.loads((ROOT / "tests/fixtures/polymarket.json").read_text())
        meetings = normalize_polymarket(events)
        self.assertEqual(len(meetings), 1)
        self.assertEqual(meetings[0]["hike"], 70.0)
        self.assertEqual(meetings[0]["hold"], 20.0)
        self.assertEqual(meetings[0]["cut"], 10.0)
        self.assertEqual(meetings[0]["sibling_markets"], 4)

    def test_kalshi_empty_quotes_are_not_zero_probability(self):
        empty = [{"title": "Will the Fed Hike rates by 25bps?", "ticker": "KX-26DEC-H25", "yes_bid": None, "yes_ask": None, "last_price": None}]
        self.assertEqual(normalize_kalshi(empty), [])
        valid = [{"title": "Will the Fed Hike rates by 25bps?", "ticker": "KX-26DEC-H25", "yes_bid": 60, "yes_ask": 62, "last_price": None}]
        self.assertEqual(normalize_kalshi(valid)[0]["hike"], 100.0)

    def test_fed_text_is_source_text_only(self):
        entries = parse_rss((ROOT / "tests/fixtures/fed_rss.xml").read_text(), "speech")
        self.assertEqual(entries[0]["speaker"], "Waller")
        title, paragraphs, relevant = extract_text(
            (ROOT / "tests/fixtures/fed_speech.html").read_text(),
            ["inflation", "2 percent", "federal funds", "price pressures"],
        )
        self.assertEqual(title, "Speech")
        self.assertEqual(len(paragraphs), 2)
        self.assertEqual(len(relevant), 2)
        self.assertNotIn("ignore", " ".join(paragraphs))

    def test_regional_discovery_prefers_dated_speech_over_speaker_home(self):
        source = {"url": "https://www.richmondfed.org/press_room/speeches", "link_pattern": "/press_room/speeches/[A-Za-z0-9_/-]+"}
        html = '<a href="/press_room/speeches/thomas_i_barkin">Speaker</a><a href="/press_room/speeches/thomas_i_barkin/2026/barkin_speech_20261109">Dated</a>'
        links = discover_regional_links(html, source, 1)
        self.assertEqual(links, ["https://www.richmondfed.org/press_room/speeches/thomas_i_barkin/2026/barkin_speech_20261109"])


if __name__ == "__main__":
    unittest.main()

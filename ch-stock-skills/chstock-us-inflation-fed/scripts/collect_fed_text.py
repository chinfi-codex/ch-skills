#!/usr/bin/env python3
"""Collect official Fed speeches/releases; extraction only, no intent inference."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import xml.etree.ElementTree as ET
from email.utils import parsedate_to_datetime
from html import unescape
from html.parser import HTMLParser
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlparse

from common import fetch_text, read_json, utc_now_iso, write_json

SKILL_ROOT = Path(__file__).resolve().parents[1]


class TextParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.article_paragraphs: list[str] = []
        self.all_paragraphs: list[str] = []
        self.title = ""
        self._article = 0
        self._ignore = 0
        self._paragraph: list[str] | None = None
        self._paragraph_article = False
        self._title: list[str] | None = None

    def handle_starttag(self, tag: str, attrs) -> None:  # noqa: ANN001
        if tag in {"script", "style", "nav", "footer"}:
            self._ignore += 1
        elif tag == "article":
            self._article += 1
        elif tag == "p" and not self._ignore:
            self._paragraph = []
            self._paragraph_article = self._article > 0
        elif tag == "title":
            self._title = []

    def handle_data(self, data: str) -> None:
        if self._paragraph is not None and not self._ignore:
            self._paragraph.append(data)
        if self._title is not None:
            self._title.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag in {"script", "style", "nav", "footer"} and self._ignore:
            self._ignore -= 1
        elif tag == "article" and self._article:
            self._article -= 1
        elif tag == "p" and self._paragraph is not None:
            text = " ".join("".join(self._paragraph).split())
            if text:
                self.all_paragraphs.append(text)
                if self._paragraph_article:
                    self.article_paragraphs.append(text)
            self._paragraph = None
        elif tag == "title" and self._title is not None:
            self.title = " ".join("".join(self._title).split())
            self._title = None


def extract_text(text: str, keywords: list[str]) -> tuple[str, list[str], list[str]]:
    parser = TextParser()
    parser.feed(text)
    paragraphs = parser.article_paragraphs or parser.all_paragraphs
    pattern = re.compile("|".join(re.escape(keyword) for keyword in keywords), re.I)
    relevant = [paragraph for paragraph in paragraphs if pattern.search(paragraph)]
    return parser.title, paragraphs, relevant


def parse_rss(text: str, kind: str) -> list[dict[str, Any]]:
    root = ET.fromstring(text.lstrip("\ufeff"))
    items = []
    for entry in root.iter("item"):
        title = (entry.findtext("title") or "").strip()
        link = (entry.findtext("link") or "").strip()
        published = (entry.findtext("pubDate") or "").strip()
        if not title or not link:
            continue
        try:
            day = parsedate_to_datetime(published).date().isoformat()
        except (TypeError, ValueError):
            day = None
        items.append({
            "kind": kind, "title": title, "url": link, "published": published,
            "date": day, "speaker": title.split(",", 1)[0] if kind == "speech" else None,
            "source": "Federal Reserve Board RSS",
        })
    return items


def discover_regional_links(index_html: str, source: dict[str, str], limit: int) -> list[str]:
    pattern = re.compile(source["link_pattern"])
    candidates = []
    for position, raw in enumerate(re.findall(r'(?:href=["\']|"url"\s*:\s*")([^"\']+)', index_html)):
        path = unescape(raw).split("#", 1)[0]
        normalized_path = urlparse(path).path
        if not pattern.fullmatch(normalized_path):
            continue
        if normalized_path.rstrip("/").split("/")[-1] in {"speeches", "2026", "2025"}:
            continue
        url = urljoin(source["url"], path)
        if any(item[2] == url for item in candidates):
            continue
        dated = bool(re.search(r"/20\d{2}/|20\d{6}", normalized_path))
        candidates.append((0 if dated else 1, position, url))
    return [item[2] for item in sorted(candidates)[:limit]]


def collect_fed_text(max_items: int = 12, regional_limit: int = 2,
                     include_regional: bool = True, text_dir: Path | None = None) -> dict[str, Any]:
    sources = read_json(SKILL_ROOT / "config" / "sources.json")
    keywords = sources["policy_keywords"]
    entries: list[dict[str, Any]] = []
    errors = []
    for kind, feed_key in (("speech", "speeches"), ("monetary", "monetary")):
        try:
            parsed = parse_rss(fetch_text(sources["fed_feeds"][feed_key], timeout=40), kind)
            allowance = max_items if kind == "speech" else max(4, max_items // 2)
            entries.extend(parsed[:allowance])
        except Exception as exc:  # noqa: BLE001
            errors.append(f"{feed_key}: {exc}")
    if include_regional:
        for source in sources["regional_speech_indexes"]:
            try:
                index = fetch_text(source["url"], headers={"User-Agent": "Mozilla/5.0"}, timeout=35)
                for url in discover_regional_links(index, source, regional_limit):
                    entries.append({
                        "kind": "regional_speech", "title": "Regional Fed speech", "url": url,
                        "published": None, "date": None, "speaker": None, "source": source["name"],
                    })
            except Exception as exc:  # noqa: BLE001
                errors.append(f"{source['name']}: {exc}")

    text_dir = text_dir or Path("fed_text")
    text_dir.mkdir(parents=True, exist_ok=True)
    output_items = []
    seen = set()
    for entry in entries:
        url = entry["url"]
        if url in seen:
            continue
        seen.add(url)
        try:
            raw = fetch_text(url, headers={"User-Agent": "Mozilla/5.0"}, timeout=40)
            html_title, paragraphs, relevant = extract_text(raw, keywords)
            title = entry["title"] if entry["kind"] != "regional_speech" else (html_title or entry["title"])
            slug = re.sub(r"[^A-Za-z0-9_-]+", "-", urlparse(url).path).strip("-")[-80:]
            digest = hashlib.sha256(url.encode()).hexdigest()[:12]
            path = text_dir / f"{digest}-{slug}.txt"
            path.write_text("\n\n".join(paragraphs), encoding="utf-8")
            output_items.append({
                **entry, "title": title, "text_path": str(path),
                "paragraph_count": len(paragraphs), "policy_paragraphs": relevant,
                "extraction_status": "OK",
                "inference": None,
            })
        except Exception as exc:  # noqa: BLE001
            output_items.append({**entry, "extraction_status": "ERROR", "error": str(exc), "inference": None})
    return {
        "schema_version": "us-inflation-fed/fed-text/1.0",
        "collected_at": utc_now_iso(), "items": output_items, "errors": errors,
        "status": "OK" if any(item["extraction_status"] == "OK" for item in output_items) else "ERROR",
        "judgment_boundary": "policy_paragraphs are keyword-selected source text; inference is intentionally unset",
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--max-items", type=int, default=12)
    parser.add_argument("--regional-limit", type=int, default=2)
    parser.add_argument("--no-regional", action="store_true")
    parser.add_argument("--text-dir", default=None)
    parser.add_argument("--output", required=True)
    args = parser.parse_args()
    output = Path(args.output)
    text_dir = Path(args.text_dir) if args.text_dir else output.parent / "fed_text"
    payload = collect_fed_text(args.max_items, args.regional_limit, not args.no_regional, text_dir)
    write_json(output, payload)
    print(json.dumps({
        "output": str(output), "status": payload["status"], "items": len(payload["items"]),
        "extracted": sum(item["extraction_status"] == "OK" for item in payload["items"]),
        "errors": payload["errors"],
    }, ensure_ascii=False, indent=2))
    return 0 if payload["status"] == "OK" else 1


if __name__ == "__main__":
    raise SystemExit(main())

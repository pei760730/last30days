"""Fork-only: dated news keeps the daily brief's Web lane alive.

From 2026-11-11 to 2026-12-25 the brief shipped almost no items while every run
was green. Two things had to be true at once: Reddit stopped answering keyless
search, and the Web lane's results were undated, so an LLM plan (which wants
recent evidence) discarded every one of them. These tests pin the second half:
what this lane returns must survive the strictest plan.
"""

from __future__ import annotations

from unittest import mock
from urllib.parse import parse_qs, urlparse
from xml.sax.saxutils import escape

import pytest

from lib import grounding, keyless_news, normalize, web_search_keyless

WINDOW = ("2026-11-25", "2026-12-25")


@pytest.fixture(autouse=True)
def _no_keyless_news_network():
    """Override conftest's stub: these tests feed the real parser."""
    yield


def _bing_item(title, day="24", url="https://pub.example/a", desc="A summary."):
    link = f"http://www.bing.com/news/apiclick.aspx?ref=FexRss&tid=1&url={url.replace(':', '%3a').replace('/', '%2f')}&c=9"
    return (
        f"<item><title>{escape(title)}</title><link>{escape(link)}</link>"
        f"<description>{escape(desc)}</description>"
        f"<pubDate>Thu, {day} Dec 2026 04:37:00 GMT</pubDate></item>"
    )


def _google_item(title, day="23"):
    return (
        f"<item><title>{escape(title)} - Barron's</title>"
        "<link>https://news.google.com/rss/articles/CBMi?oc=5</link>"
        f"<pubDate>Wed, {day} Dec 2026 14:29:29 GMT</pubDate>"
        "<source url=\"https://www.barrons.com\">Barron's</source></item>"
    )


def _run(bing=(), google=(), query="MP Materials rare earth"):
    """Run the real search against canned feeds; returns (items, artifact, urls)."""
    urls = []

    def fake_get_text(url, **_kwargs):
        urls.append(url)
        rows = bing if "bing.com" in url else google
        return rows if rows is None or isinstance(rows, str) else f"<rss><channel>{''.join(rows)}</channel></rss>"

    with mock.patch.object(keyless_news.http, "get_text", side_effect=fake_get_text):
        items, artifact = keyless_news.search(query, WINDOW)
    return items, artifact, urls


ENOUGH = [_bing_item(f"MP Materials story number {n}", url=f"https://pub.example/{n}") for n in range(5)]


def test_bing_story_is_dated_direct_and_summarized() -> None:
    items, artifact, urls = _run(bing=ENOUGH)
    assert items[0] == {
        "id": "WN1",
        "title": "MP Materials story number 0",
        "url": "https://pub.example/0",
        "source_domain": "pub.example",
        "snippet": "A summary.",
        "date": "2026-12-24",
        "relevance": keyless_news._RELEVANCE,
        "why_relevant": "Bing News",
    }
    assert artifact["resultCount"] == 5
    assert len(urls) == 1, "five direct links are enough; do not add Google redirects"


@pytest.mark.parametrize("bing", [ENOUGH[:4], [], None, "<html>blocked"], ids=["thin", "empty", "down", "not-xml"])
def test_google_fills_in_when_bing_is_thin_or_down(bing) -> None:
    items, _, _ = _run(bing=bing, google=[_google_item("MP Materials surges on export ban")])
    last = items[-1]
    assert last["title"] == "MP Materials surges on export ban - Barron's"
    assert last["source_domain"] == "www.barrons.com"
    assert last["date"] == "2026-12-23"
    assert len({item["id"] for item in items}) == len(items)


def test_both_feeds_down_returns_nothing_without_raising() -> None:
    assert _run(bing=None, google="<rss>")[0] == []


def test_unusable_rows_are_dropped() -> None:
    rows = [
        _bing_item("MP Materials story from last year").replace("2026", "2025"),
        _bing_item("MP Materials story without date").replace("Thu, 24 Dec 2026 04:37:00 GMT", "soon"),
        _bing_item("$Palantir (PLTR.US)$"),
        _bing_item("MP Materials story bad link", url="javascript:alert(1)"),
    ]
    assert _run(bing=rows)[0] == []


def test_window_edges_are_inclusive() -> None:
    rows = [
        _bing_item("Published on the last day", day="25"),
        _bing_item("Published on the first day").replace("24 Dec", "25 Nov"),
        _bing_item("Published the day before").replace("24 Dec", "24 Nov"),
    ]
    assert [item["date"] for item in _run(bing=rows)[0]] == ["2026-12-25", "2026-11-25"]


def test_queries_match_what_each_feed_understands() -> None:
    _, _, urls = _run(query="PLTR stock analysis OR Palantir valuation")
    asked = {urlparse(url).netloc: parse_qs(urlparse(url).query)["q"][0] for url in urls}
    assert asked["www.bing.com"] == "PLTR stock analysis"  # Bing answers OR with zero items
    assert asked["news.google.com"] == (
        "(PLTR stock analysis OR Palantir valuation) after:2026-11-25 before:2026-12-26"
    )


@pytest.mark.parametrize("mode", ["strict_recent", "balanced_recent", "evergreen_ok"])
def test_news_survives_every_freshness_mode(mode) -> None:
    """The regression itself: strict plans must not empty the Web lane."""
    items, _, _ = _run(bing=ENOUGH)
    kept = normalize.normalize_source_items("grounding", items, *WINDOW, freshness_mode=mode)
    assert len(kept) == 5
    assert {item.date_confidence for item in kept} == {"high"}


def test_grounding_uses_news_and_leaves_scraping_as_the_fallback() -> None:
    news = [{"title": "t", "url": "https://pub.example/a", "date": "2026-12-24"}]
    scraped = [{"title": "s", "url": "https://pub.example/b", "date": None}]
    with mock.patch.object(keyless_news, "search", return_value=(news, {"keyless_backend": "news-rss"})), \
         mock.patch.object(web_search_keyless, "keyless_search", return_value=(scraped, {})) as scrape:
        assert grounding.web_search("q", WINDOW, {}, backend="keyless")[0] == news
        scrape.assert_not_called()
    with mock.patch.object(keyless_news, "search", return_value=([], {})), \
         mock.patch.object(web_search_keyless, "keyless_search", return_value=(scraped, {})):
        assert grounding.web_search("q", WINDOW, {}, backend="keyless")[0] == scraped

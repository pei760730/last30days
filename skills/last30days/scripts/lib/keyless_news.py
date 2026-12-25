"""Dated news for the keyless web lane: Bing News RSS + Google News RSS.

Fork-only module (upstream has no such file), so an upstream sync never
conflicts here; the hook is the ``prefer_news`` flag of ``grounding.web_search``, set
only by the pipeline's Web lane.

Why it exists: the scraped search pages behind ``web_search_keyless`` never
carry a publish date, and normalization drops undated web items unless the plan
is ``evergreen_ok``. An LLM plan is practically never that: 257 of 257 LLM-planned
daily-brief jobs up to 2026-12-25 ended with ``Web: 0 results``. By December
DuckDuckGo and Startpage refused GitHub-hosted runners as well. Both news feeds
answer a runner, need no key and date every story.

Bing goes first because its items link straight to the publisher and carry a
summary. Google links are ~250-character redirects without one, so Google only
fills in when Bing is thin (or down).
"""

from __future__ import annotations

import html
import re
import xml.etree.ElementTree as ET
from datetime import date, timedelta, timezone
from email.utils import parsedate_to_datetime
from http.client import HTTPException
from urllib.parse import parse_qs, urlencode, urlparse

from . import http

NEWS_BACKEND = "news-rss"

_GOOGLE_URL = "https://news.google.com/rss/search"
_BING_URL = "https://www.bing.com/news/search"
_TIMEOUT = 15
_SNIPPET_CHARS = 500
# Below this many in-window Bing stories, ask Google too.
_ENOUGH = 5
# "$Palantir (PLTR.US)$" is a forum page, not a headline (Google appends
# " - Publisher", so there it can slip through). ASCII titles only:
# Chinese and Japanese headlines have no spaces to count words by.
_MIN_TITLE_WORDS = 3
# Same floor tier as web_search_keyless: paid and native results stay preferred.
_RELEVANCE = 0.6

_TAG_RE = re.compile(r"<[^>]+>")


def search(query: str, date_range: tuple[str, str]) -> tuple[list[dict], dict]:
    """Return (items, artifact) for stories published inside ``date_range``.

    Never raises; a malformed row is skipped. Returns every in-window
    story; the pipeline ranks them and applies its own per-stream limit.
    """
    items = _in_window(_bing(query), date_range)
    if len(items) < _ENOUGH:
        items += _in_window(_google(query, date_range), date_range)
    for index, item in enumerate(items, 1):
        item["id"] = f"WN{index}"
    return items, {
        "label": "keyless",
        "webSearchQueries": [query],
        "resultCount": len(items),
        "keyless_backend": NEWS_BACKEND,
    }


def _in_window(items: list[dict], date_range: tuple[str, str]) -> list[dict]:
    return [item for item in items if date_range[0] <= item["date"] <= date_range[1]]


def _google(query: str, date_range: tuple[str, str]) -> list[dict]:
    # `before:` excludes the day it names, so ask for the day after the window.
    end = date.fromisoformat(date_range[1]) + timedelta(days=1)
    bounded = f"({query}) after:{date_range[0]} before:{end.isoformat()}"
    params = {"q": bounded, "hl": "en-US", "gl": "US", "ceid": "US:en"}
    items = []
    for node in _feed(f"{_GOOGLE_URL}?{urlencode(params)}"):
        # The link is a news.google.com redirect, so take the publisher from
        # <source> and leave the " - Publisher" title suffix for the reader.
        source = node.find("source")
        site = source.get("url", "") if source is not None else ""
        # Google's description only repeats the headline, so there is no snippet.
        _append(items, node, _text(node.findtext("link")), site, "", "Google News")
    return items


def _bing(query: str) -> list[dict]:
    # The feed answers "A OR B" (how LLM plans phrase queries) with zero items.
    phrase = query.split(" OR ")[0]
    params = {"q": phrase, "format": "rss", "mkt": "en-US", "setlang": "en-US", "cc": "US"}
    items = []
    for node in _feed(f"{_BING_URL}?{urlencode(params)}"):
        link = _text(node.findtext("link"))
        # .../news/apiclick.aspx?...&url=<publisher link>
        try:
            url = parse_qs(urlparse(link).query).get("url", [link])[0]
        except ValueError:
            continue
        snippet = _text(node.findtext("description"))
        _append(items, node, url, url, snippet, "Bing News")
    return items


def _append(
    items: list[dict], node: ET.Element, url: str, site: str, snippet: str, feed: str,
) -> None:
    title = _text(node.findtext("title"))
    published = _date(node.findtext("pubDate"))
    if not title or not published:
        return
    if title.isascii() and len(title.split()) < _MIN_TITLE_WORDS:
        return
    if not url.startswith(("http://", "https://")):
        return
    try:
        domain = urlparse(url).netloc
        if site:
            domain = urlparse(site).netloc
    except ValueError:  # e.g. "http://[bad/x"
        return
    items.append({
        "title": title,
        "url": url,
        "source_domain": domain.lower(),
        "snippet": snippet[:_SNIPPET_CHARS],
        "date": published,
        "relevance": _RELEVANCE,
        "why_relevant": feed,
    })


def _feed(url: str) -> list[ET.Element]:
    try:
        text = http.get_text(url, accept="application/rss+xml", timeout=_TIMEOUT, retries=2)
        return list(ET.fromstring(text).iter("item")) if text else []
    except (ET.ParseError, UnicodeDecodeError, HTTPException):  # garbled or cut-off body
        return []


def _text(value: str | None) -> str:
    return re.sub(r"\s+", " ", html.unescape(_TAG_RE.sub(" ", value or ""))).strip()


def _date(value: str | None) -> str | None:
    try:
        parsed = parsedate_to_datetime(value or "")
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone.utc).date().isoformat()
    except (TypeError, ValueError, OverflowError):
        return None

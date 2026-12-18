"""RSS / Atom connector with conditional GET and resumable cursor."""

from __future__ import annotations

import calendar
import re
from typing import Any

import feedparser

from ..models import Endpoint
from ..utils import normalize_text, parse_dt, to_iso
from .base import Connector, FetchedItem, FetchResult, register_connector
from .http import HttpFetcher

_TAG_RE = re.compile(r"<[^>]+>")


def _entry_published(entry: Any) -> str | None:
    for key in ("published_parsed", "updated_parsed", "created_parsed"):
        parsed = entry.get(key)
        if parsed:
            try:
                return to_iso(parse_dt(calendar.timegm(parsed)))
            except Exception:
                pass
    for key in ("published", "updated", "created"):
        if entry.get(key):
            dt = parse_dt(entry.get(key))
            if dt:
                return to_iso(dt)
    return None


def _entry_text(entry: Any) -> str:
    for key in ("content", "summary", "description"):
        value = entry.get(key)
        if isinstance(value, list) and value:
            value = value[0].get("value") if isinstance(value[0], dict) else value[0]
        if value:
            return str(value)
    return ""


def parse_feed_items(text: str, seen_ids: list[str] | None = None) -> list[FetchedItem]:
    """Parse RSS/Atom text into unified items, skipping already seen entry ids."""
    parsed = feedparser.parse(text)
    feed_meta = parsed.get("feed") or {}
    feed_lang = None
    if feed_meta.get("language"):
        feed_lang = str(feed_meta["language"]).split("-")[0].lower()
    seen_set = set(seen_ids or [])
    items: list[FetchedItem] = []
    for entry in parsed.get("entries") or []:
        link = str(entry.get("link") or "").strip()
        entry_id = str(entry.get("id") or link).strip()
        if not (link or entry_id):
            continue
        if entry_id in seen_set:
            continue
        seen_set.add(entry_id)
        author = entry.get("author") or ""
        if not author and isinstance(entry.get("authors"), list) and entry["authors"]:
            author = entry["authors"][0].get("name") or ""
        content = _entry_text(entry)
        items.append(
            FetchedItem(
                external_id=entry_id,
                url=link,
                title=normalize_text(str(entry.get("title") or "")),
                text=content,
                author={"display_name": str(author)} if author else {},
                published_at=_entry_published(entry),
                language=str(entry.get("language") or feed_lang or "").split("-")[0].lower() or None,
                raw={"id": entry_id, "link": link},
                metadata={
                    "content_type": "text/html" if _TAG_RE.search(content) else "text/plain",
                    "feed_title": str(feed_meta.get("title") or ""),
                },
            )
        )
    return items


@register_connector("rss_atom")
class RSSAtomConnector(Connector):
    display_name = "RSS / Atom feed"

    async def fetch(self, endpoint: Endpoint, cursor: dict[str, Any] | None = None) -> FetchResult:
        cursor = cursor or {}
        fetcher: HttpFetcher = self.http or HttpFetcher()
        headers: dict[str, str] = {"Accept": "application/rss+xml, application/atom+xml, application/xml, text/xml, */*"}
        if cursor.get("etag"):
            headers["If-None-Match"] = str(cursor["etag"])
        if cursor.get("modified"):
            headers["If-Modified-Since"] = str(cursor["modified"])
        resp = await fetcher.get(endpoint.url, headers=headers)
        if resp.status_code == 304:
            return FetchResult(items=[], next_cursor=cursor, not_modified=True)
        resp.raise_for_status()

        parsed = feedparser.parse(resp.text)
        feed_meta = parsed.get("feed") or {}
        seen_ids: list[str] = list(cursor.get("seen_ids") or [])
        new_items = parse_feed_items(resp.text, seen_ids)
        seen_ids = list(seen_ids) + [item.external_id for item in new_items if item.external_id not in set(seen_ids)]
        next_cursor = {
            "etag": resp.headers.get("ETag") or cursor.get("etag"),
            "modified": resp.headers.get("Last-Modified") or cursor.get("modified"),
            "seen_ids": seen_ids[-500:],
            "last_fetched_at": to_iso(parse_dt(resp.headers.get("Date"))),
        }
        next_cursor = {k: v for k, v in next_cursor.items() if v}
        return FetchResult(items=new_items, next_cursor=next_cursor, metadata={"feed_title": str(feed_meta.get("title") or ""), "status": resp.status_code})

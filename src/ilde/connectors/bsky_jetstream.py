"""Bluesky connector: live Jetstream WebSocket + AppView search backfill."""

from __future__ import annotations

import asyncio
import json
import logging
import time
from typing import Any
from urllib.parse import urlencode

from ..models import Endpoint
from ..utils import normalize_text, parse_dt, to_iso
from .base import Connector, FetchedItem, FetchResult, register_connector
from .http import HttpFetcher

log = logging.getLogger("ilde.connectors.bsky")

DEFAULT_JETSTREAM = "wss://jetstream2.us-east.bsky.network/subscribe"
DEFAULT_APPVIEW = "https://public.api.bsky.app"


@register_connector("bsky_jetstream")
class BlueskyJetstreamConnector(Connector):
    display_name = "Bluesky Jetstream"

    @staticmethod
    def _post_url(handle: str, rkey: str) -> str:
        if not handle or not rkey:
            return ""
        return f"https://bsky.app/profile/{handle}/post/{rkey}"

    @classmethod
    def normalize_jetstream_message(cls, message: dict[str, Any]) -> FetchedItem | None:
        """Convert one Jetstream commit message into a unified item."""
        if message.get("kind") != "commit":
            return None
        commit = message.get("commit") or {}
        if commit.get("operation") != "create":
            return None
        if commit.get("collection") != "app.bsky.feed.post":
            return None
        record = commit.get("record") or {}
        text = str(record.get("text") or "")
        if not text.strip():
            return None
        account = message.get("account") or {}
        did = str(message.get("did") or account.get("did") or "")
        handle = str(account.get("handle") or did)
        rkey = str(commit.get("rkey") or "")
        uri = f"at://{did}/app.bsky.feed.post/{rkey}" if did and rkey else ""
        langs = record.get("langs") or []
        published = parse_dt(record.get("createdAt")) or parse_dt(int(message.get("time_us", 0)) / 1_000_000 if message.get("time_us") else None)
        return FetchedItem(
            external_id=uri or f"{handle}/{rkey}",
            url=cls._post_url(handle, rkey),
            title="",
            text=normalize_text(text),
            author={"handle": handle, "did": did, "profile_url": f"https://bsky.app/profile/{handle}" if handle else ""},
            published_at=to_iso(published),
            language=str(langs[0]).split("-")[0].lower() if langs else None,
            raw={"uri": uri, "cid": commit.get("cid"), "time_us": message.get("time_us")},
            metadata={"content_type": "text/plain", "bsky_collection": "app.bsky.feed.post", "reply": bool(record.get("reply"))},
        )

    @staticmethod
    def normalize_search_post(post: dict[str, Any]) -> FetchedItem | None:
        record = post.get("record") or {}
        text = str(record.get("text") or "")
        if not text.strip():
            return None
        author = post.get("author") or {}
        handle = str(author.get("handle") or "")
        uri = str(post.get("uri") or "")
        rkey = uri.rsplit("/", 1)[-1] if uri else ""
        langs = record.get("langs") or []
        return FetchedItem(
            external_id=uri,
            url=BlueskyJetstreamConnector._post_url(handle, rkey),
            title="",
            text=normalize_text(text),
            author={
                "handle": handle,
                "display_name": author.get("displayName") or "",
                "did": author.get("did") or "",
                "profile_url": f"https://bsky.app/profile/{handle}" if handle else "",
            },
            published_at=to_iso(parse_dt(record.get("createdAt"))),
            language=str(langs[0]).split("-")[0].lower() if langs else None,
            raw={"uri": uri, "cid": post.get("cid"), "indexedAt": post.get("indexedAt"), "likeCount": post.get("likeCount", 0)},
            metadata={"content_type": "text/plain", "bsky_collection": "app.bsky.feed.post"},
        )

    async def fetch(self, endpoint: Endpoint, cursor: dict[str, Any] | None = None) -> FetchResult:
        cursor = cursor or {}
        params = endpoint.params or {}
        mode = str(params.get("mode") or ("jetstream" if params.get("live") else "backfill"))
        if mode == "jetstream":
            return await self._fetch_jetstream(endpoint, cursor)
        return await self._fetch_backfill(endpoint, cursor)

    async def _fetch_jetstream(self, endpoint: Endpoint, cursor: dict[str, Any]) -> FetchResult:
        params = endpoint.params or {}
        base = str(params.get("ws_url") or DEFAULT_JETSTREAM)
        query: dict[str, Any] = {"wantedCollections": params.get("collection", "app.bsky.feed.post")}
        if cursor.get("time_us"):
            query["cursor"] = str(cursor["time_us"])
        if params.get("wantedDids"):
            query["wantedDids"] = ",".join(params["wantedDids"]) if isinstance(params["wantedDids"], list) else str(params["wantedDids"])
        url = f"{base}?{urlencode(query)}"
        max_items = int(params.get("max_items", 100))
        max_wait = float(params.get("max_wait_seconds", 15))
        items: list[FetchedItem] = []
        last_time_us = cursor.get("time_us")
        deadline = time.monotonic() + max_wait

        try:
            import websockets
        except ImportError as exc:  # pragma: no cover - dependency is declared
            raise RuntimeError("websockets is required for Jetstream live mode") from exc

        async with websockets.connect(url, additional_headers={"User-Agent": "ILDE-Jetstream/1.0"}, open_timeout=10, close_timeout=2) as ws:
            while len(items) < max_items and time.monotonic() < deadline:
                remaining = max(0.1, deadline - time.monotonic())
                try:
                    raw = await asyncio.wait_for(ws.recv(), timeout=remaining)
                except asyncio.TimeoutError:
                    break
                try:
                    message = json.loads(raw)
                except (ValueError, TypeError):
                    continue
                if message.get("time_us"):
                    last_time_us = message["time_us"]
                item = self.normalize_jetstream_message(message)
                if item is not None:
                    items.append(item)

        next_cursor = {"time_us": last_time_us, "mode": "jetstream", "last_fetched_at": to_iso(parse_dt(time.time()))}
        next_cursor = {k: v for k, v in next_cursor.items() if v is not None}
        return FetchResult(items=items, next_cursor=next_cursor, metadata={"mode": "jetstream", "count": len(items)})

    async def _fetch_backfill(self, endpoint: Endpoint, cursor: dict[str, Any]) -> FetchResult:
        params = endpoint.params or {}
        query_text = str(params.get("search_query") or params.get("q") or "").strip()
        if not query_text:
            return FetchResult(items=[], next_cursor=cursor, metadata={"mode": "backfill", "skipped": "no search_query"})
        base = str(params.get("appview_url") or DEFAULT_APPVIEW).rstrip("/")
        url = f"{base}/xrpc/app.bsky.feed.searchPosts"
        query: dict[str, Any] = {
            "q": query_text,
            "sort": params.get("sort", "latest"),
            "limit": min(int(params.get("limit", 50)), 100),
        }
        if params.get("lang"):
            query["lang"] = params["lang"]
        since = cursor.get("since") or params.get("since")
        if since:
            query["since"] = since
        if params.get("until"):
            query["until"] = params["until"]
        fetcher: HttpFetcher = self.http or HttpFetcher()
        resp = await fetcher.get(url, params=query)
        resp.raise_for_status()
        payload = resp.json()
        posts = payload.get("posts") or []
        seen_ids = set(cursor.get("seen_ids") or [])
        items: list[FetchedItem] = []
        for post in posts:
            item = self.normalize_search_post(post)
            if item is None or item.external_id in seen_ids:
                continue
            items.append(item)
            seen_ids.add(item.external_id)
        newest = max((i.published_at for i in items if i.published_at), default=cursor.get("since"))
        next_cursor = {"since": newest, "seen_ids": list(seen_ids)[-500:], "last_fetched_at": to_iso(parse_dt(time.time()))}
        next_cursor = {k: v for k, v in next_cursor.items() if v}
        return FetchResult(items=items, next_cursor=next_cursor, metadata={"mode": "backfill", "count": len(items), "cursor_param": payload.get("cursor")})

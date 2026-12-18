"""WebSub connector: hub discovery, subscription, signature verification, feed fallback."""

from __future__ import annotations

import hashlib
import hmac
import re
from typing import Any

from ..models import Endpoint
from ..utils import to_iso, utcnow
from .base import Connector, FetchResult, register_connector
from .http import HttpFetcher
from .rss_atom import RSSAtomConnector

_LINK_TAG_RE = re.compile(r"<link\b[^>]*>", re.IGNORECASE)
_ATTR_RE = re.compile(r'([a-zA-Z-]+)\s*=\s*["\']([^"\']*)["\']')
_LINK_HEADER_RE = re.compile(r"<([^>]+)>\s*;\s*rel\s*=\s*\"?([a-zA-Z]+)\"?", re.IGNORECASE)


def discover_hub(topic_url: str, html: str = "", link_header: str = "") -> dict[str, str]:
    """Find WebSub hub/topic URLs from HTTP Link headers or HTML <link> tags."""
    hubs: list[str] = []
    self_links: list[str] = []
    for href, rel in _LINK_HEADER_RE.findall(link_header or ""):
        rel_l = rel.lower()
        if rel_l == "hub":
            hubs.append(href.strip())
        elif rel_l in ("self", "alternate"):
            self_links.append(href.strip())
    for tag in _LINK_TAG_RE.findall(html or ""):
        attrs = {k.lower(): v for k, v in _ATTR_RE.findall(tag)}
        rel = attrs.get("rel", "").lower()
        href = attrs.get("href", "").strip()
        if rel == "hub" and href:
            hubs.append(href)
        elif rel == "self" and href:
            self_links.append(href)
    hub = hubs[0] if hubs else ""
    topic = next((x for x in self_links if x.startswith("http")), "") or self_links[0] if self_links else topic_url
    return {"hub": hub, "topic": topic, "hubs": hubs}


def verify_signature(secret: str, raw_body: bytes, signature_header: str) -> bool:
    """Verify X-Hub-Signature (sha1= or sha256=) using constant-time compare."""
    if not secret or not signature_header:
        return False
    algo, _, expected = signature_header.partition("=")
    if not expected or algo not in ("sha1", "sha256"):
        return False
    if algo == "sha1":
        digest = hmac.new(secret.encode(), raw_body, hashlib.sha1).hexdigest()
    else:
        digest = hmac.new(secret.encode(), raw_body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(digest, expected.strip())


@register_connector("websub")
class WebSubConnector(Connector):
    display_name = "WebSub"

    async def subscribe(self, hub: str, topic: str, callback: str, secret: str = "", lease_seconds: int = 86400) -> dict[str, Any]:
        fetcher: HttpFetcher = self.http or HttpFetcher()
        form = {
            "hub.mode": "subscribe",
            "hub.topic": topic,
            "hub.callback": callback,
            "hub.lease_seconds": str(lease_seconds),
        }
        if secret:
            form["hub.secret"] = secret
        resp = await fetcher.post(hub, data=form, headers={"Content-Type": "application/x-www-form-urlencoded"})
        if resp.status_code >= 400:
            raise RuntimeError(f"WebSub subscribe failed: HTTP {resp.status_code} {resp.text[:200]}")
        return {"hub": hub, "topic": topic, "callback": callback, "lease_seconds": lease_seconds, "status": resp.status_code}

    async def fetch(self, endpoint: Endpoint, cursor: dict[str, Any] | None = None) -> FetchResult:
        cursor = cursor or {}
        params = endpoint.params or {}
        next_cursor = dict(cursor)
        hub = str(params.get("hub") or cursor.get("hub") or "")
        topic = str(params.get("topic") or cursor.get("topic") or endpoint.url)
        callback = str(params.get("callback") or cursor.get("callback") or "")
        secret = str(params.get("secret") or "")
        if hub and callback and not cursor.get("subscribed"):
            info = await self.subscribe(hub, topic, callback, secret=secret, lease_seconds=int(params.get("lease_seconds", 86400)))
            next_cursor.update({"subscribed": True, "hub": hub, "topic": topic, "callback": callback, "subscribed_at": to_iso(utcnow()), "subscribe_status": info["status"]})
        # WebSub push is delivered to the callback service; polling the topic feed
        # is the deterministic fallback when no callback is configured.
        rss = RSSAtomConnector(config=self.config, http_client=self.http)
        feed_ep = Endpoint(
            id=endpoint.id, branch_id=endpoint.branch_id, connector="rss_atom", url=topic, method="GET",
            params={}, cursor=endpoint.cursor, metadata=endpoint.metadata,
        )
        result = await rss.fetch(feed_ep, {k: v for k, v in cursor.items() if k in ("etag", "modified", "seen_ids")})
        next_cursor.update(result.next_cursor)
        result.next_cursor = next_cursor
        result.metadata = {**result.metadata, "websub": {"hub": hub, "subscribed": bool(next_cursor.get("subscribed"))}}
        return result

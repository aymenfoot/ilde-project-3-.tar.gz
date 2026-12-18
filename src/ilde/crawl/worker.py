"""Frontier page crawler: leases URLs, respects robots.txt, turns pages into items.

URLFrontier/StormCrawler manage the crawl frontier. This worker consumes the same
durable queue from the Python side so discovered sitemap/Common Crawl/CDX URLs
become captures in the unified pipeline (extraction → intelligence → qualification).
"""

from __future__ import annotations

import logging
import re
from typing import Any
from urllib.parse import urlsplit

from ..connectors.base import FetchedItem
from ..connectors.http import HttpFetcher

log = logging.getLogger("ilde.crawl.worker")

_TEXT_TYPES = ("text/html", "application/xhtml", "application/xml", "text/xml", "text/plain")
_SKIP_EXTENSIONS = (
    ".jpg", ".jpeg", ".png", ".gif", ".svg", ".webp", ".ico", ".css", ".js",
    ".woff", ".woff2", ".ttf", ".mp4", ".mp3", ".zip", ".exe", ".dmg",
)


def _rule_matches(path: str, pattern: str) -> bool:
    """Match a robots.txt path pattern (supports * and a trailing $)."""
    if not pattern:
        return False
    anchored = pattern.endswith("$")
    core = pattern[:-1] if anchored else pattern
    regex = "^" + ".*".join(re.escape(part) for part in core.split("*"))
    if anchored:
        regex += "$"
    return re.match(regex, path) is not None


def robots_allows(robots_txt: str, path: str, agent: str = "ILDE-Crawler") -> bool:
    """Evaluate robots.txt for one path. Specific agent groups win over '*'."""
    text = robots_txt or ""
    if not text.strip():
        return True
    groups: list[dict[str, Any]] = []
    current: dict[str, Any] | None = None
    for raw in text.splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line or ":" not in line:
            continue
        key, _, value = line.partition(":")
        key = key.strip().lower()
        value = value.strip()
        if key == "user-agent":
            if current is None or current["rules"]:
                if current is not None:
                    groups.append(current)
                current = {"agents": [], "rules": []}
            current["agents"].append(value.lower())
        elif key in ("allow", "disallow") and current is not None:
            current["rules"].append((key, value))
    if current is not None:
        groups.append(current)

    agent_l = (agent or "").lower()
    specific = [g for g in groups if any(a and a != "*" and agent_l.startswith(a.rstrip("*")) for a in g["agents"])]
    selected = specific or [g for g in groups if "*" in g["agents"]]
    best_len = -1
    best_allow = True
    for group in selected:
        for kind, pattern in group["rules"]:
            if not pattern:
                continue
            if _rule_matches(path, pattern) and len(pattern) > best_len:
                best_len = len(pattern)
                best_allow = kind == "allow"
    return best_allow


class PageCrawler:
    """Fetch one page from a crawl queue lease and return a FetchedItem."""

    def __init__(self, policies: Any, settings: Any, *, http_client: Any = None):
        self.policies = policies
        self.settings = settings
        self.http = HttpFetcher(
            user_agent=settings.crawl_user_agent,
            timeout=settings.http_timeout,
            client=http_client,
        )
        self._owns = http_client is None
        crawl_cfg = policies.discovery.get("crawl", {}) or {}
        self.respect_robots = bool(crawl_cfg.get("respect_robots_txt", True))
        self.max_bytes = int(crawl_cfg.get("max_page_bytes", 2_000_000))
        self._robots: dict[str, str] = {}

    async def _robots_for(self, url: str) -> str:
        parts = urlsplit(url)
        base = f"{parts.scheme}://{parts.netloc}"
        if base not in self._robots:
            text = ""
            try:
                resp = await self.http.get(f"{base}/robots.txt", headers={"Accept": "text/plain, */*"})
                if resp.status_code == 200:
                    text = resp.text[:200_000]
            except Exception as exc:  # noqa: BLE001 - robots unreachable: crawl politely anyway
                log.debug("robots.txt fetch failed for %s: %s", base, exc)
            self._robots[base] = text
        return self._robots[base]

    async def allowed(self, url: str) -> bool:
        if not self.respect_robots:
            return True
        robots = await self._robots_for(url)
        if not robots:
            return True
        parts = urlsplit(url)
        path = parts.path or "/"
        if parts.query:
            path = f"{path}?{parts.query}"
        return robots_allows(robots, path)

    async def fetch(self, url: str) -> FetchedItem | None:
        """Return a FetchedItem, or None when the URL is disallowed or not text."""
        path = urlsplit(url).path.lower()
        if path.endswith(_SKIP_EXTENSIONS):
            return None
        if not await self.allowed(url):
            log.info("robots.txt disallows %s; skipping", url)
            return None
        headers = {"Accept": "text/html, application/xhtml+xml, application/xml;q=0.9, text/plain;q=0.5, */*;q=0.1"}
        resp = await self.http.get(url, headers=headers)
        if resp.status_code == 304:
            return None
        resp.raise_for_status()
        content_type = (resp.headers.get("content-type") or "").lower()
        if content_type and not any(content_type.startswith(t) for t in _TEXT_TYPES):
            return None
        body = resp.text
        if len(body) > self.max_bytes:
            body = body[: self.max_bytes]
        return FetchedItem(
            external_id=url,
            url=str(resp.url),
            title="",
            text=body,
            author={},
            published_at=None,
            language=None,
            raw={},
            metadata={"content_type": content_type or "text/html", "crawler": "frontier"},
        )

    async def close(self) -> None:
        if self._owns:
            await self.http.close()

"""Crawl frontier: durable local queue backed by PostgreSQL/SQLite, bridged to URLFrontier."""

from __future__ import annotations

import logging
from datetime import timedelta
from typing import Any

from ..storage.repository import Repository
from ..utils import utcnow
from .urlfrontier_client import FrontierURL, URLFrontierClient

log = logging.getLogger("ilde.crawl.frontier")


class LocalFrontier:
    """Durable DB-backed frontier used in local mode and as URLFrontier fallback."""

    def __init__(self, repo: Repository):
        self.repo = repo

    async def enqueue(self, url: str, *, origin_id: str = "", branch_id: str = "", endpoint_id: str = "", kind: str = "web_page", priority: float = 0.5, next_run_at: Any = None) -> bool:
        return await self.repo.enqueue_url(
            url, origin_id=origin_id, branch_id=branch_id, endpoint_id=endpoint_id, kind=kind, priority=priority, next_run_at=next_run_at
        )

    async def lease(self, limit: int = 20, lease_seconds: int = 300) -> list[dict[str, Any]]:
        rows = await self.repo.lease_urls(limit=limit, lease_seconds=lease_seconds)
        for row in rows:
            row["frontier"] = "local"
        return rows

    async def complete(self, queue_id: str | None, *, success: bool, next_run_at: Any = None, url: str | None = None) -> None:
        if queue_id:
            await self.repo.complete_url(queue_id, success=success, next_run_at=next_run_at)


class URLFrontierBridge:
    """Frontier combining URLFrontier gRPC (primary) and the local durable queue.

    If the URLFrontier service is unreachable, URLs stay in the local queue so
    nothing is lost and capture resumes when the service returns.
    """

    def __init__(self, repo: Repository, client: URLFrontierClient, *, crawl_id: str = "ilde"):
        self.repo = repo
        self.local = LocalFrontier(repo)
        self.client = client
        self.crawl_id = crawl_id
        self._degraded = False

    async def enqueue(self, url: str, *, origin_id: str = "", branch_id: str = "", endpoint_id: str = "", kind: str = "web_page", priority: float = 0.5, next_run_at: Any = None) -> bool:
        # Always persist locally first: resume after crash is guaranteed.
        is_new = await self.local.enqueue(url, origin_id=origin_id, branch_id=branch_id, endpoint_id=endpoint_id, kind=kind, priority=priority, next_run_at=next_run_at)
        if not is_new and not self._degraded:
            return False
        if self._degraded:
            return is_new
        try:
            from urllib.parse import urlsplit

            host = urlsplit(url).hostname or ""
            await self.client.put_urls([FrontierURL(url=url, key=host, crawl_id=self.crawl_id, metadata={"origin_id": origin_id, "branch_id": branch_id, "kind": kind})])
        except Exception as exc:  # noqa: BLE001
            log.warning("URLFrontier unavailable (%s); using local durable queue", exc)
            self._degraded = True
        return is_new

    async def lease(self, limit: int = 20, lease_seconds: int = 300) -> list[dict[str, Any]]:
        # The local queue is the authoritative lease store for ILDE workers.
        # URLFrontier items are also pulled when enabled so StormCrawler seeds
        # and ILDE share the same crawl frontier.
        rows = await self.local.lease(limit=limit, lease_seconds=lease_seconds)
        if not self._degraded and len(rows) < limit:
            try:
                remote = await self.client.get_urls(crawl_id=self.crawl_id, max_urls=limit - len(rows), max_queues=10)
                known = {r["url"] for r in rows}
                for item in remote:
                    if item.url in known:
                        continue
                    rows.append({"id": None, "url": item.url, "origin_id": "", "branch_id": "", "endpoint_id": "", "kind": "web_page", "attempts": 1, "frontier": "urlfrontier", "key": item.key})
            except Exception as exc:  # noqa: BLE001
                log.warning("URLFrontier GetURLs failed (%s); local queue only", exc)
                self._degraded = True
        return rows

    async def complete(self, queue_id: str | None, *, success: bool, next_run_at: Any = None, url: str | None = None) -> None:
        if queue_id:
            await self.local.complete(queue_id, success=success, next_run_at=next_run_at)
        # Remote URLFrontier leases have no local row: mark them known so the
        # frontier updates status/next refetch date and does not hand them out again.
        if url and not self._degraded:
            try:
                from urllib.parse import urlsplit

                key = urlsplit(url).hostname or ""
                refetch_at = int(next_run_at.timestamp()) if next_run_at is not None and success else 0
                await self.client.update_known(url, key=key, crawl_id=self.crawl_id, refetch_at=refetch_at)
            except Exception as exc:  # noqa: BLE001
                log.warning("URLFrontier update_known failed (%s); continuing", exc)
                self._degraded = True

    async def close(self) -> None:
        await self.client.close()


def create_frontier(repo: Repository, settings: Any) -> LocalFrontier | URLFrontierBridge:
    if getattr(settings, "use_urlfrontier", False):
        return URLFrontierBridge(repo, URLFrontierClient(settings.urlfrontier_target))
    return LocalFrontier(repo)

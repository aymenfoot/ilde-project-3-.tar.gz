"""Common Crawl discovery: latest collection + historical/wide CDX queries."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any

import httpx

from ..models import DiscoveryCandidate
from ..utils import host_of, normalize_url
from .cdx import CdxClient

log = logging.getLogger("ilde.discovery.commoncrawl")


@dataclass
class Collection:
    id: str
    name: str
    cdx_api: str
    timegate: str = ""


class CommonCrawlIndex:
    def __init__(self, index_server: str = "https://index.commoncrawl.org", *, cdx: CdxClient | None = None, timeout: float = 30.0, client: httpx.AsyncClient | None = None):
        self.index_server = index_server.rstrip("/")
        self.cdx = cdx or CdxClient(timeout=timeout, client=client)
        self._owns_client = client is None
        self.client = client or self.cdx.client

    async def latest_collection(self) -> Collection | None:
        resp = await self.client.get(f"{self.index_server}/collinfo.json")
        resp.raise_for_status()
        data = resp.json()
        if not isinstance(data, list) or not data:
            return None
        # collinfo is ordered newest first, but sort by id defensively.
        data = sorted(data, key=lambda c: str(c.get("id", "")), reverse=True)
        top = data[0]
        return Collection(id=str(top.get("id", "")), name=str(top.get("name", "")), cdx_api=str(top.get("cdx-api", "")), timegate=str(top.get("timegate", "")))

    async def search(
        self,
        url: str,
        *,
        collection: str | None = None,
        match_type: str = "domain",
        limit: int = 200,
        from_ts: str | None = None,
        to_ts: str | None = None,
    ) -> list[Citation]:
        """Query a Common Crawl collection index. Returns candidate records."""
        if not collection:
            latest = await self.latest_collection()
            if latest is None:
                return []
            collection = latest.id
            cdx_url = latest.cdx_api
        else:
            cdx_url = f"{self.index_server}/{collection}-index"
        records = await self.cdx.query(
            cdx_url,
            url,
            match_type=match_type,
            from_ts=from_ts,
            to_ts=to_ts,
            limit=limit,
            collapse="urlkey",
            collection=collection,
        )
        return [
            Citation(
                url=r.url,
                timestamp=r.timestamp,
                status=r.status,
                mime=r.mime,
                collection=collection,
                metadata={"source": "common_crawl", **r.metadata},
            )
            for r in records
            if r.url
        ]

    async def candidates(self, url: str, **kwargs: Any) -> list[DiscoveryCandidate]:
        rows = await self.search(url, **kwargs)
        out: list[DiscoveryCandidate] = []
        seen: set[str] = set()
        for row in rows:
            norm = normalize_url(row.url)
            host = host_of(norm)
            # Keep every distinct URL path: paths become crawl seeds, not only domains.
            if not norm or not host or norm in seen:
                continue
            seen.add(norm)
            out.append(
                DiscoveryCandidate(
                    url=norm,
                    domain=host,
                    source="common_crawl",
                    timestamp=row.timestamp,
                    title=row.mime,
                    metadata={"collection": row.collection, "status": row.status, "mime": row.mime},
                )
            )
        return out

    async def close(self) -> None:
        if self._owns_client and self.client is not self.cdx.client:
            await self.client.aclose()
        await self.cdx.close()


@dataclass
class Citation:
    url: str
    timestamp: str = ""
    status: str = ""
    mime: str = ""
    collection: str = ""
    metadata: dict[str, Any] | None = None

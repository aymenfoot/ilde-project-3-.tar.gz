"""URLFrontier 2.6 gRPC client (generated from the official proto)."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any, Iterable

import grpc

from . import urlfrontier_pb2 as pb
from . import urlfrontier_pb2_grpc as pb_grpc

log = logging.getLogger("ilde.crawl.urlfrontier")


@dataclass
class FrontierURL:
    url: str
    key: str = ""
    crawl_id: str = "ilde"
    metadata: dict[str, list[str]] | None = None


def _metadata_map(metadata: dict[str, Any] | None) -> dict[str, pb.StringList]:
    out: dict[str, pb.StringList] = {}
    for k, v in (metadata or {}).items():
        if isinstance(v, (list, tuple)):
            out[str(k)] = pb.StringList(values=[str(x) for x in v])
        elif v is not None:
            out[str(k)] = pb.StringList(values=[str(v)])
    return out


class URLFrontierClient:
    """Async gRPC client for URLFrontier service (v2.6 API)."""

    def __init__(self, target: str = "localhost:7071", *, timeout: float = 10.0):
        self.target = target
        self.timeout = timeout
        self.channel = grpc.aio.insecure_channel(target)
        self.stub = pb_grpc.URLFrontierStub(self.channel)

    def _url_info(self, url: str, key: str = "", crawl_id: str = "ilde", metadata: dict[str, Any] | None = None) -> pb.URLInfo:
        return pb.URLInfo(url=url, key=key, crawlID=crawl_id, metadata=_metadata_map(metadata))

    async def put_urls(self, urls: Iterable[FrontierURL]) -> list[int]:
        items = list(urls)
        if not items:
            return []

        async def gen():
            for u in items:
                info = self._url_info(u.url, u.key, u.crawl_id, u.metadata)
                yield pb.URLItem(ID=f"ilde-{abs(hash(u.url))}", discovered=pb.DiscoveredURLItem(info=info))

        acks = [int(a.status) for a in [ack async for ack in self.stub.PutURLs(gen(), timeout=self.timeout)]]
        return acks

    async def put_discovered_batch(self, urls: Iterable[FrontierURL], *, batch_id: str = "batch", crawl_id: str = "ilde") -> list[int]:
        infos = [self._url_info(u.url, u.key, u.crawl_id or crawl_id, u.metadata) for u in urls]
        if not infos:
            return []

        async def gen():
            yield pb.DiscoveredBatch(ID=batch_id, items=infos)

        statuses: list[int] = []
        async for ack in self.stub.PutDiscovered(gen(), timeout=self.timeout):
            statuses.extend(int(s) for s in ack.statuses)
        return statuses

    async def get_urls(self, *, crawl_id: str = "ilde", max_urls: int = 50, max_queues: int = 20, delay_requestable: int = 0) -> list[FrontierURL]:
        params = pb.GetParams(max_urls_per_queue=max_urls, max_queues=max_queues, crawlID=crawl_id)
        if delay_requestable:
            params.delay_requestable = delay_requestable
        out: list[FrontierURL] = []
        async for info in self.stub.GetURLs(params, timeout=self.timeout):
            out.append(
                FrontierURL(
                    url=info.url,
                    key=info.key,
                    crawl_id=info.crawlID,
                    metadata={k: list(v.values) for k, v in info.metadata.items()},
                )
            )
        return out

    async def update_known(self, url: str, *, key: str = "", crawl_id: str = "ilde", refetch_at: int = 0, metadata: dict[str, Any] | None = None) -> int:
        info = self._url_info(url, key, crawl_id, metadata)
        item = pb.URLItem(known=pb.KnownURLItem(info=info, refetchable_from_date=refetch_at))
        async def gen():
            yield item
        acks = [ack async for ack in self.stub.PutURLs(gen(), timeout=self.timeout)]
        return int(acks[0].status) if acks else -1

    async def stats(self, *, crawl_id: str = "ilde", key: str = "") -> dict[str, Any]:
        stats = await self.stub.GetStats(pb.QueueWithinCrawlParams(key=key, crawlID=crawl_id), timeout=self.timeout)
        return {
            "size": int(stats.size),
            "in_process": int(stats.inProcess),
            "counts": dict(stats.counts),
            "queues": int(stats.numberOfQueues),
            "crawl_id": stats.crawlID,
        }

    async def set_active(self, active: bool) -> None:
        await self.stub.SetActive(pb.Active(active=active, local=False), timeout=self.timeout)

    async def close(self) -> None:
        await self.channel.close()

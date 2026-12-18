"""URLFrontier 2.6 gRPC integration tested against an in-process gRPC server."""

import grpc
import pytest

from ilde.crawl import URLFrontierBridge, URLFrontierClient
from ilde.crawl import urlfrontier_pb2 as pb
from ilde.crawl import urlfrontier_pb2_grpc as pb_grpc
from ilde.crawl.urlfrontier_client import FrontierURL
from ilde.storage import Repository


class FakeFrontierServicer(pb_grpc.URLFrontierServicer):
    def __init__(self):
        self.urls: dict[str, pb.URLInfo] = {}
        self.known_updates = []

    async def PutURLs(self, request_iterator, context):
        async for item in request_iterator:
            if item.HasField("discovered"):
                info = item.discovered.info
                self.urls[info.url] = info
                yield pb.AckMessage(ID=item.ID, status=pb.AckMessage.OK)
            elif item.HasField("known"):
                info = item.known.info
                self.urls.setdefault(info.url, info)
                self.known_updates.append((info.url, item.known.refetchable_from_date))
                yield pb.AckMessage(ID=item.ID, status=pb.AckMessage.OK)

    async def PutDiscovered(self, request_iterator, context):
        async for batch in request_iterator:
            statuses = []
            for info in batch.items:
                self.urls[info.url] = info
                statuses.append(pb.AckMessage.OK)
            yield pb.BatchAck(ID=batch.ID, statuses=statuses)

    async def GetURLs(self, request, context):
        for info in list(self.urls.values()):
            yield info

    async def GetStats(self, request, context):
        return pb.Stats(size=len(self.urls), inProcess=0, counts={"completed": 0}, numberOfQueues=1, crawlID=request.crawlID)


@pytest.mark.asyncio
async def test_urlfrontier_grpc_client_roundtrip():
    servicer = FakeFrontierServicer()
    server = grpc.aio.server()
    pb_grpc.add_URLFrontierServicer_to_server(servicer, server)
    port = server.add_insecure_port("127.0.0.1:0")
    await server.start()
    client = URLFrontierClient(f"127.0.0.1:{port}")
    try:
        acks = await client.put_urls(
            [
                FrontierURL(url="https://cafe-x.us/news/1", key="cafe-x.us", metadata={"origin_id": "org_1", "kind": "feed"}),
                FrontierURL(url="https://cafe-x.us/news/2", key="cafe-x.us"),
            ]
        )
        assert acks == [0, 0]
        assert set(servicer.urls) == {"https://cafe-x.us/news/1", "https://cafe-x.us/news/2"}

        got = await client.get_urls(crawl_id="ilde", max_urls=10)
        assert len(got) == 2
        first = next(u for u in got if u.url.endswith("/1"))
        assert first.metadata["origin_id"] == ["org_1"]

        batch_statuses = await client.put_discovered_batch([FrontierURL(url="https://cafe-x.us/news/3", key="cafe-x.us")], batch_id="b1")
        assert batch_statuses == [0]
        assert len(servicer.urls) == 3

        status = await client.update_known("https://cafe-x.us/news/1", key="cafe-x.us", refetch_at=1765880000)
        assert status == 0
        assert ("https://cafe-x.us/news/1", 1765880000) in servicer.known_updates

        stats = await client.stats(crawl_id="ilde")
        assert stats["size"] == 3 and stats["crawl_id"] == "ilde"
    finally:
        await client.close()
        await server.stop(None)


@pytest.mark.asyncio
async def test_frontier_bridge_local_queue_and_degraded_fallback(repo):
    # Closed port: URLFrontier unavailable → local durable queue must still work.
    bridge = URLFrontierBridge(repo, URLFrontierClient("127.0.0.1:1", timeout=0.5))
    assert await bridge.enqueue("https://a.us/1", origin_id="org1", priority=0.8, next_run_at=None) is True
    assert await bridge.enqueue("https://a.us/1", origin_id="org1") is False
    leased = await bridge.lease(limit=10, lease_seconds=60)
    assert len(leased) == 1 and leased[0]["url"] == "https://a.us/1" and leased[0]["frontier"] == "local"
    await bridge.complete(leased[0]["id"], success=True)
    stats = await repo.stats()
    assert stats["queued_urls"] == 1
    await bridge.close()

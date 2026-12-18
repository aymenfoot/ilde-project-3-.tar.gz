import json

import httpx
import pytest

from ilde.config import Settings
from ilde.discovery import CommonCrawlIndex, DiscoveryService, SearXNGClient, extract_feed_links, extract_links
from ilde.discovery.expander import expansion_candidates
from ilde.hierarchy import AssetRegistry


@pytest.mark.asyncio
async def test_searxng_client_and_discovery_scope(repo, policies, settings):
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        assert request.url.path == "/search"
        assert request.url.params["format"] == "json"
        return httpx.Response(
            200,
            json={
                "results": [
                    {"url": "https://www.fiverr.com/gig/build-website", "title": "Fiverr", "content": "hire"},
                    {"url": "https://restaurant.de/ueber-uns", "title": "Restaurant", "content": "Speisekarte", "engine": "google"},
                    {"url": "https://cafe-x.us/news", "title": "Cafe X", "content": "News"},
                    {"url": "https://shop.sa/", "title": "Saudi shop", "content": "x"},
                    {"url": "https://www.upwork.com/jobs/1", "title": "Upwork", "content": "job"},
                    {"url": "https://restaurant.de/ueber-uns", "title": "dup", "content": "dup"},
                ]
            },
        )

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    searx = SearXNGClient("http://searxng:8080", client=client)
    results = await searx.search("test query", language="de", categories=["general"], time_range="month")
    assert len(results) == 6 and results[1].title == "Restaurant"

    settings.searxng_url = "http://searxng:8080"
    registry = AssetRegistry(repo)
    svc = DiscoveryService(policies, registry, settings, searxng=searx, http_client=client)
    stats = await svc.discover_from_search(queries=[("de", "test query")])
    assert stats.queries_run == 1 and stats.results == 6
    assert stats.registered == 2
    domains = {o.domain for o in stats.origins}
    assert domains == {"restaurant.de", "cafe-x.us"}
    assert stats.skip_reasons.get("excluded_source:freelance_marketplaces", 0) >= 2
    assert stats.skip_reasons.get("excluded_market_tld") == 1
    origins = await repo.list_origins()
    assert len(origins) == 2
    assert next(o for o in origins if o.domain == "restaurant.de").market == "DE"
    await client.aclose()


def test_link_and_feed_extraction():
    html = """
    <a href="/menu">Menu</a>
    <a href="https://other-shop.fr/products/1">Shop</a>
    <a href="https://fiverr.com/x">Fiverr</a>
    <a href="javascript:void(0)">x</a>
    <a href="https://cdn.example.com/logo.png">logo</a>
    <a href="#top">top</a>
    <link rel="alternate" type="application/rss+xml" href="/feed.xml">
    <link rel="hub" href="https://hub.example/">
    """
    links = extract_links(html, "https://cafe-x.us/")
    assert "https://cafe-x.us/menu" in links
    assert "https://other-shop.fr/products/1" in links
    assert all(not l.endswith(".png") for l in links)
    feeds = extract_feed_links(html, "https://cafe-x.us/")
    assert any(f["rel"] == "alternate" and f["href"] == "https://cafe-x.us/feed.xml" for f in feeds)
    assert any(f["rel"] == "hub" for f in feeds)


@pytest.mark.asyncio
async def test_common_crawl_latest_collection_and_search(repo, policies, settings):
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("collinfo.json"):
            return httpx.Response(200, json=[{"id": "CC-MAIN-2026-50", "name": "latest", "cdx-api": "https://index.commoncrawl.org/CC-MAIN-2026-50-index"}])
        if "CC-MAIN-2026-50-index" in str(request.url):
            lines = "\n".join(
                [
                    json.dumps({"url": "https://restaurant.fr/menu", "timestamp": "20261101000000", "status": "200", "mime": "text/html", "digest": "d1"}),
                    json.dumps({"url": "https://restaurant.fr/about", "timestamp": "20261101000000", "status": "200", "mime": "text/html", "digest": "d2"}),
                    json.dumps({"url": "https://bad.example.sa/", "timestamp": "20261101000000", "status": "200", "mime": "text/html"}),
                ]
            )
            return httpx.Response(200, text=lines)
        if "web.archive.org" in str(request.url):
            return httpx.Response(200, text="")
        return httpx.Response(404)

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    cc = CommonCrawlIndex("https://index.commoncrawl.org", client=client)
    latest = await cc.latest_collection()
    assert latest is not None and latest.id == "CC-MAIN-2026-50" and latest.cdx_api.endswith("CC-MAIN-2026-50-index")
    registry = AssetRegistry(repo)
    svc = DiscoveryService(policies, registry, settings, commoncrawl=cc, http_client=client)
    stats = await svc.discover_from_common_crawl(seeds=["restaurant.fr"])
    assert stats.registered == 1
    assert stats.origins[0].domain == "restaurant.fr"
    assert stats.skip_reasons.get("excluded_market_tld") == 1
    await client.aclose()


def test_referral_expansion_respects_policy(policies):
    html = '<a href="https://partner-shop.de/">Partner</a><a href="https://fiverr.com/a">x</a><a href="https://x.sa/">sa</a>'
    cands = expansion_candidates(html, "https://cafe-x.us/post", policies)
    assert [c.domain for c in cands] == ["partner-shop.de"]
    assert cands[0].source == "referral" and cands[0].market == "DE"

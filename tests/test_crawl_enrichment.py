"""Crawl queue integration, sitemap/contact enrichment, and policy enforcement."""

from pathlib import Path
from urllib.parse import urljoin

import httpx
import pytest
import yaml

from ilde.config import PolicyError, load_policies
from ilde.crawl import PageCrawler, robots_allows
from ilde.discovery import DiscoveryService, extract_sitemap_locs, is_sitemap_index
from ilde.hierarchy import AssetRegistry
from ilde.inspection import InspectionService, SiteProbe
from ilde.messaging import InMemoryBus
from ilde.orchestrator import build_pipeline
from ilde.utils import utcnow

ROOT = Path(__file__).resolve().parents[1]

HOME_HTML = """<!doctype html><html lang="en"><head><title>Cafe X</title>
<link rel="alternate" type="application/rss+xml" href="/feed/">
<script type="application/ld+json">{"@type":"Restaurant","name":"Cafe X","address":{"addressCountry":"US"}}</script>
</head><body>
<a href="/contact">Contact us</a>
<a href="mailto:hello@cafe-x.us">Email</a>
</body></html>"""

CONTACT_HTML = """<html><body><h1>Contact</h1>
<p>Book a table: <a href="mailto:bookings@cafe-x.us">bookings@cafe-x.us</a></p>
<a href="tel:+16175550199">Call us</a></body></html>"""

SITEMAP_XML = """<?xml version="1.0" encoding="UTF-8"?>
<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
<url><loc>https://cafe-x.us/news/a</loc></url>
<url><loc>https://cafe-x.us/news/b?ref=1&amp;x=2</loc></url>
<url><loc>https://other-shop.fr/news/c</loc></url>
<url><loc>https://fiverr.com/gigs/x</loc></url>
</urlset>"""


def test_robots_txt_rules():
    robots = "User-agent: *\nDisallow: /private\nAllow: /private/public\n"
    assert robots_allows(robots, "/private/x") is False
    assert robots_allows(robots, "/private/public/page") is True
    assert robots_allows(robots, "/news") is True
    assert robots_allows("", "/anything") is True
    specific = "User-agent: ILDE-Crawler\nDisallow: /\n\nUser-agent: *\nAllow: /\n"
    assert robots_allows(specific, "/x", agent="ILDE-Crawler") is False
    assert robots_allows(specific, "/x", agent="OtherBot") is True


def test_sitemap_extraction_index_and_entities():
    xml = (
        '<urlset><url><loc>https://cafe-x.us/news/1?x=1&amp;y=2</loc></url>'
        "<url><loc>/news/2</loc></url>"
        "<url><loc>https://cafe-x.us/news/1?x=1&amp;y=2</loc></url></urlset>"
    )
    assert extract_sitemap_locs(xml, "https://cafe-x.us") == [
        "https://cafe-x.us/news/1?x=1&y=2",
        "https://cafe-x.us/news/2",
    ]
    assert is_sitemap_index("<sitemapindex><sitemap><loc>https://cafe-x.us/s1.xml</loc></sitemap></sitemapindex>") is True
    assert is_sitemap_index(xml) is False
    index = "<sitemapindex><sitemap><loc>/s1.xml</loc></sitemap></sitemapindex>"
    assert extract_sitemap_locs(index, "https://cafe-x.us") == ["https://cafe-x.us/s1.xml"]


def test_build_queries_merges_language_and_sector_templates(repo, policies, settings):
    svc = DiscoveryService(policies, AssetRegistry(repo), settings)
    queries = svc.build_queries()
    assert queries and len(queries) <= int(policies.discovery["search"]["max_queries_per_run"])
    langs = {lang for lang, _ in queries}
    assert {"en", "de", "fr", "nl", "es", "it"} <= langs
    assert "ar" not in langs
    de_sector = [q for lang, q in queries if lang == "de" and '"restaurant"' in q]
    assert de_sector and any("suche" in q for q in de_sector)


@pytest.mark.asyncio
async def test_inspection_enriches_contacts_and_seeds_sitemap(repo, policies, settings):
    routes = {
        "https://cafe-x.us": (200, HOME_HTML, {"content-type": "text/html"}),
        "https://cafe-x.us/robots.txt": (200, "User-agent: *\nSitemap: https://cafe-x.us/sitemap.xml\n", {"content-type": "text/plain"}),
        "https://cafe-x.us/contact": (200, CONTACT_HTML, {"content-type": "text/html"}),
        "https://cafe-x.us/sitemap.xml": (200, SITEMAP_XML, {"content-type": "application/xml"}),
    }

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url).rstrip("/")
        for key, (status, body, headers) in routes.items():
            if url == key.rstrip("/"):
                return httpx.Response(status, text=body, headers=headers)
        return httpx.Response(404, text="not found")

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler), follow_redirects=True)
    registry = AssetRegistry(repo)
    probe = SiteProbe(client=client, use_httpx_cli=False)
    svc = InspectionService(policies, registry, settings, probe=probe)
    origin = await registry.register_origin("cafe-x.us", discovered_via="searxng", policies=policies)
    outcome = await svc.inspect_origin(origin)
    assert outcome.skipped_reason is None and outcome.instance is not None

    # Contact details published on the linked contact page are captured with that page as source.
    by_value = {c["value"]: c for c in outcome.instance.metadata["contacts"]}
    assert "bookings@cafe-x.us" in by_value
    assert by_value["bookings@cafe-x.us"]["source_url"] == "https://cafe-x.us/contact"
    assert any(c["type"] == "business_phone" for c in outcome.instance.metadata["contacts"])

    # Sitemap URLs on the same origin become web_page branches and crawl queue entries.
    web_pages = {b.url for b in outcome.branches if b.kind == "web_page"}
    assert "https://cafe-x.us/news/a" in web_pages
    assert "https://cafe-x.us/news/b?x=2" in web_pages  # tracking param 'ref' stripped
    assert all("other-shop.fr" not in u and "fiverr.com" not in u for u in web_pages)
    assert (await repo.stats())["queued_urls"] == 2
    await client.aclose()


@pytest.mark.asyncio
async def test_crawl_cycle_processes_queue_and_skips_robots_disallowed(repo, policies, settings):
    page_html = (
        '<!doctype html><html><head><title>Cafe news</title>'
        '<meta property="article:published_time" content="2026-12-16T10:00:00Z"></head><body><article>'
        "<h1>New website needed</h1><p>We need a new website for our restaurant in Boston. Our old site is broken and "
        "customers cannot book a table online. Email hello@cafe-x.us.</p></article></body></html>"
    )

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url).rstrip("/")
        if url.endswith("/robots.txt"):
            return httpx.Response(200, text="User-agent: *\nDisallow: /private\n", headers={"content-type": "text/plain"})
        if url == "https://cafe-x.us/news/crawl-1":
            return httpx.Response(200, text=page_html, headers={"content-type": "text/html"})
        if url == "https://cafe-x.us/private/secret":
            return httpx.Response(200, text="<html><body>secret</body></html>", headers={"content-type": "text/html"})
        return httpx.Response(404, text="not found")

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler), follow_redirects=True)
    registry = AssetRegistry(repo)
    origin = await registry.register_origin("cafe-x.us", discovered_via="searxng", policies=policies)
    inst = await registry.register_instance(origin, base_url="https://cafe-x.us", kind="business", platform="wordpress", title="Cafe X", language="en", market="US",
                                            metadata={"business_name": "Cafe X", "structured": {"organization_type": ["LocalBusiness"], "name": "Cafe X", "country_code": "US"}, "contacts": []})
    branch = await registry.register_branch(inst, kind="web_page", url="https://cafe-x.us/news/crawl-1")

    bus = InMemoryBus()
    await bus.start()
    pipeline = build_pipeline(policies, settings, repo, bus=bus, http_client=client)
    assert await pipeline.frontier.enqueue("https://cafe-x.us/news/crawl-1", origin_id=origin.id, branch_id=branch.id, priority=0.8)

    stats = await pipeline.run_crawl_cycle(limit=5)
    assert stats["leased"] == 1 and stats["fetched"] == 1 and stats["processed"] == 1, stats
    assert (await repo.stats())["captures"] == 1
    opps = await repo.list_opportunities()
    assert len(opps) == 1
    assert opps[0].source_url == "https://cafe-x.us/news/crawl-1"
    assert opps[0].status in ("qualified", "needs_review")
    assert opps[0].service_id == "web_ecommerce"
    assert await pipeline.frontier.lease(limit=10) == []  # completed, not re-leased

    # robots.txt disallowed URL is skipped and produces no capture.
    assert await pipeline.frontier.enqueue("https://cafe-x.us/private/secret", origin_id=origin.id, branch_id=branch.id)
    stats2 = await pipeline.run_crawl_cycle(limit=5)
    assert stats2["skipped"] == 1 and stats2["fetched"] == 0, stats2
    assert (await repo.stats())["captures"] == 1
    await pipeline.close()
    await bus.close()
    await client.aclose()


@pytest.mark.asyncio
async def test_common_crawl_seeds_paths_into_crawl_queue(repo, policies, settings, tmp_path):
    # Direct discovery test: known origin, CDX returns two paths → both queued for crawling.
    from ilde.discovery import CommonCrawlIndex

    def handler(request: httpx.Request) -> httpx.Response:
        if "CC-MAIN-2026-50-index" in str(request.url):
            lines = "\n".join(
                [
                    '{"url":"https://restaurant.fr/menu","timestamp":"20261101000000","status":"200","mime":"text/html"}',
                    '{"url":"https://restaurant.fr/about","timestamp":"20261101000000","status":"200","mime":"text/html"}',
                ]
            )
            return httpx.Response(200, text=lines)
        if request.url.host == "index.commoncrawl.org" and "collinfo" in str(request.url):
            return httpx.Response(200, json=[{"id": "CC-MAIN-2026-50", "name": "latest", "cdx-api": "https://index.commoncrawl.org/CC-MAIN-2026-50-index"}])
        return httpx.Response(404)

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    registry = AssetRegistry(repo)
    await registry.register_origin("restaurant.fr", discovered_via="manual", policies=policies)
    cc = CommonCrawlIndex("https://index.commoncrawl.org", client=client)
    svc = DiscoveryService(policies, registry, settings, commoncrawl=cc, http_client=client)
    stats = await svc.discover_from_common_crawl(seeds=["restaurant.fr"], collection="CC-MAIN-2026-50")
    assert stats.queued == 2, stats.to_dict()
    assert (await repo.stats())["queued_urls"] == 2
    await client.aclose()


def test_fourth_service_is_rejected(tmp_path):
    import shutil

    dst = tmp_path / "policies"
    shutil.copytree(ROOT / "policies", dst)
    data = yaml.safe_load((dst / "services.yaml").read_text(encoding="utf-8"))
    data["services"].append({"id": "seo", "name": "SEO", "description": "A fourth service is not allowed", "keywords": {"en": ["seo"]}})
    (dst / "services.yaml").write_text(yaml.safe_dump(data, allow_unicode=True), encoding="utf-8")
    # A fourth service is rejected by the loader.
    with pytest.raises(PolicyError):
        load_policies(dst)
    # The original three-service policy loads fine.
    assert len(load_policies(ROOT / "policies").service_list) == 3

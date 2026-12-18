import json

import httpx
import pytest

from ilde.hierarchy import AssetRegistry
from ilde.inspection import InspectionService, SiteProbe, detect_profile, extract_contacts
from ilde.inspection.tech import detect_platform

WP_HTML = """<!doctype html><html lang="en-US"><head>
<title>Cafe X | Boston</title>
<meta name="generator" content="WordPress 6.5">
<link rel="alternate" type="application/rss+xml" href="/feed/">
<link rel="hub" href="https://pubsubhubbub.example/">
<script type="application/ld+json">{"@context":"https://schema.org","@type":"Restaurant","name":"Cafe X","telephone":"+1 617-555-0100","email":"hello@cafe-x.us","address":{"addressCountry":"US","addressLocality":"Boston"},"sameAs":["https://facebook.com/cafex"]}</script>
</head><body>
<a href="/contact">Contact us</a>
<a href="mailto:hello@cafe-x.us">Email</a>
<a href="tel:+16175550100">Call</a>
<a href="https://www.instagram.com/cafex">Instagram</a>
<form><input type="email" name="email"><textarea name="message"></textarea></form>
<a href="/brochure.pdf">Menu PDF</a>
</body></html>"""


def test_detect_wordpress_profile_branches_contacts():
    profile = detect_profile("https://cafe-x.us", headers={"content-type": "text/html"}, html=WP_HTML, robots_txt="User-agent: *\nSitemap: https://cafe-x.us/sitemap_index.xml")
    assert profile.platform == "wordpress"
    assert profile.kind in ("blog", "ecommerce", "business")
    assert "WordPress" in profile.technologies
    assert profile.country_code == "US"
    assert profile.business_name == "Cafe X"
    assert profile.language_hint == "en"
    kinds = {b.kind for b in profile.branches}
    assert {"feed", "api", "sitemap", "websub"} <= kinds
    feed_urls = [b.url for b in profile.branches if b.kind == "feed"]
    assert "https://cafe-x.us/feed" in feed_urls
    assert any(b.url == "https://cafe-x.us/wp-json/wp/v2/posts" and b.connector == "rest_json" for b in profile.branches)
    assert any(b.url == "https://cafe-x.us/sitemap_index.xml" and b.connector is None for b in profile.branches)
    contact_types = {c.type for c in profile.contacts}
    assert {"public_email", "business_phone", "contact_page", "public_social_profile", "contact_form"} <= contact_types
    email = next(c for c in profile.contacts if c.type == "public_email")
    assert email.verified is True and email.source_url == "https://cafe-x.us"


def test_detect_discourse_and_shopify():
    discourse_html = '<html><head><title>Forum</title></head><body><div id="discourse">x</div></body></html>'
    platform, tech, kind = detect_platform("https://community.de", {"x-discourse-route": "latest"}, discourse_html)
    assert platform == "discourse" and kind == "forum"
    profile = detect_profile("https://community.de", html=discourse_html)
    urls = {b.url for b in profile.branches}
    assert "https://community.de/latest.json" in urls and "https://community.de/posts.json" in urls and "https://community.de/search.json" in urls
    assert all(b.connector == "rest_json" for b in profile.branches if b.kind == "api")

    shop_html = '<html><head><title>Shop</title></head><body><script src="https://cdn.shopify.com/s/files/theme.js"></script><a href="/products/x">Buy</a></body></html>'
    profile2 = detect_profile("https://shop.de", html=shop_html)
    assert profile2.platform == "shopify" and profile2.kind == "ecommerce"
    assert any(b.url == "https://shop.de/products.json" and b.connector == "rest_json" for b in profile2.branches)


def test_contacts_never_invented_and_unverified_marked():
    html = '<html><body><p>Write to info@my-bakery.fr for orders.</p><a href="/kontakt">Kontakt</a></body></html>'
    contacts = extract_contacts(html, "https://my-bakery.fr/")
    email = next(c for c in contacts if c.value == "info@my-bakery.fr")
    assert email.verified is False and email.source_url == "https://my-bakery.fr/"
    assert any(c.type == "contact_page" and c.value == "https://my-bakery.fr/kontakt" for c in contacts)
    empty = extract_contacts("<html><body><p>No contact info here.</p></body></html>", "https://nosite.de/")
    assert empty == []


@pytest.mark.asyncio
async def test_inspection_service_end_to_end(repo, policies, settings):
    routes = {
        "https://cafe-x.us": (200, WP_HTML, {"content-type": "text/html"}),
        "https://cafe-x.us/robots.txt": (200, "User-agent: *\nSitemap: https://cafe-x.us/wp-sitemap.xml", {"content-type": "text/plain"}),
    }

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url).rstrip("/")
        for key, (status, body, headers) in routes.items():
            if url == key.rstrip("/"):
                return httpx.Response(status, text=body, headers=headers)
        return httpx.Response(404, text="not found")

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler), follow_redirects=True)
    probe = SiteProbe(client=client, use_httpx_cli=False)
    registry = AssetRegistry(repo)
    svc = InspectionService(policies, registry, settings, probe=probe)
    origin = await registry.register_origin("cafe-x.us", discovered_via="searxng", policies=policies)
    outcome = await svc.inspect_origin(origin)
    assert outcome.skipped_reason is None
    assert outcome.instance is not None and outcome.instance.platform == "wordpress"
    assert outcome.instance.market == "US"
    assert len(outcome.endpoints) >= 2
    connector_names = {e.connector for e in outcome.endpoints}
    assert "rss_atom" in connector_names and "rest_json" in connector_names
    stored_endpoints = await repo.list_endpoints(active_only=True)
    assert len(stored_endpoints) == len(outcome.endpoints)

    # Excluded market origin is skipped and registers no instance
    excluded = await registry.register_origin("shop.sa", discovered_via="manual", policies=policies)
    excluded.market = "SA"
    excluded.country_code = "SA"
    outcome2 = await svc.inspect_origin(excluded)
    assert outcome2.skipped_reason == "excluded_market"
    assert outcome2.instance is None
    await client.aclose()

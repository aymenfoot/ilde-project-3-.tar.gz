import hashlib
import hmac

import httpx
import pytest

from ilde.api import create_app
from ilde.hierarchy import AssetRegistry


@pytest.mark.asyncio
async def test_api_endpoints(repo, policies, settings):
    app = create_app(settings, policies, repo)
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            r = await client.get("/healthz")
            assert r.status_code == 200 and r.json()["status"] == "ok"

            r = await client.get("/readyz")
            assert r.status_code == 200 and r.json()["postgres"] is True

            r = await client.get("/api/policies")
            body = r.json()
            assert body["services"] == [
                "ai_agents",
                "business_automation",
                "web_ecommerce",
            ]
            assert "upwork.com" in body["excluded_source_domains"]
            assert "SA" in body["excluded_countries"]

            r = await client.get("/api/connectors")
            names = r.json()["connectors"]
            assert {"rss_atom", "rest_json", "bsky_jetstream", "websub", "rsshub"} <= set(names)

            r = await client.get("/api/stats")
            assert r.json()["opportunities"] == 0

            r = await client.get("/api/opportunities")
            assert r.json() == {"count": 0, "items": []}

            r = await client.get("/api/opportunities/does-not-exist")
            assert r.status_code == 404

            r = await client.get("/api/sources")
            assert "origins" in r.json() and "yield" in r.json()

            r = await client.get("/api/branches")
            assert r.status_code == 200 and r.json()["count"] == 0

            r = await client.get("/api/search", params={"q": "restaurant"})
            assert r.status_code == 200
            assert r.json() == {"query": "restaurant", "count": 0, "items": []}

            r = await client.get("/api/runs")
            assert "items" in r.json()


@pytest.mark.asyncio
async def test_websub_hook_verification_and_push(repo, policies, settings):
    registry = AssetRegistry(repo)
    origin = await registry.register_origin("cafe-x.us", policies=policies, market="US")
    inst = await registry.register_instance(origin, base_url="https://cafe-x.us", kind="business")
    branch = await registry.register_branch(inst, kind="websub", url="https://cafe-x.us/feed")
    secret = "websub-test-secret"
    ep = await registry.register_endpoint(
        branch,
        connector="websub",
        url="https://cafe-x.us/feed",
        params={"hub": "https://hub.example/", "secret": secret, "callback": "http://test/hooks/websub"},
    )
    app = create_app(settings, policies, repo)
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            r = await client.get(
                "/hooks/websub",
                params={"hub.mode": "subscribe", "hub.topic": ep.url, "hub.challenge": "challenge-123"},
            )
            assert r.status_code == 200 and r.text == "challenge-123"

            r = await client.get("/hooks/websub", params={"hub.topic": "https://unknown.example/feed", "hub.challenge": "x"})
            assert r.status_code == 404

            feed = (
                '<?xml version="1.0"?><rss version="2.0"><channel><title>Cafe X</title>'
                "<link>https://cafe-x.us</link><description>news</description><item>"
                "<title>New site</title><link>https://cafe-x.us/news/1</link>"
                "<guid>https://cafe-x.us/news/1</guid>"
                "<description>We need a new website for our cafe, please get in touch.</description>"
                "<pubDate>Mon, 15 Dec 2026 10:00:00 GMT</pubDate></item></channel></rss>"
            )
            body = feed.encode("utf-8")
            topic_params = {"hub.topic": ep.url}

            r = await client.post("/hooks/websub", params=topic_params, content=body, headers={"X-Hub-Signature": "sha256=deadbeef"})
            assert r.status_code == 403

            sig = "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
            r = await client.post("/hooks/websub", params=topic_params, content=body, headers={"X-Hub-Signature": sig})
            assert r.status_code == 200
            data = r.json()
            assert data["accepted"] == 1
            assert data["outcomes"][0]["status"] == "processed"

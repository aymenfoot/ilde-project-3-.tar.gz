import hashlib
import hmac
import json

import httpx
import pytest

from ilde.connectors import (
    BlueskyJetstreamConnector,
    HttpFetcher,
    RestJsonConnector,
    RSSAtomConnector,
    RSSHubConnector,
    WebSubConnector,
    discover_hub,
    get_connector,
    register_connector,
    registered_connectors,
    verify_signature,
)
from ilde.connectors.base import Connector, FetchResult, FetchedItem
from ilde.models import Endpoint

FEED = """<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0"><channel><title>Cafe X News</title><link>https://cafe-x.us</link><language>en-us</language>
<item><title>We need a new website</title><link>https://cafe-x.us/news/1</link><guid>post-1</guid>
<description><![CDATA[<p>We need a new website for our cafe in Boston. Email hello@cafe-x.us.</p>]]></description>
<pubDate>Wed, 16 Dec 2026 10:00:00 GMT</pubDate></item>
<item><title>Old post</title><link>https://cafe-x.us/news/2</link><guid>post-2</guid>
<description>Nothing here.</description><pubDate>Mon, 15 Dec 2026 09:00:00 GMT</pubDate></item>
</channel></rss>"""


def _ep(url="https://cafe-x.us/feed", connector="rss_atom", params=None) -> Endpoint:
    return Endpoint(id="ep_1", branch_id="br_1", connector=connector, url=url, params=params or {})


@pytest.mark.asyncio
async def test_rss_connector_cursor_and_conditional_get():
    seen_headers = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_headers.append(dict(request.headers))
        if request.headers.get("If-None-Match") == '"etag-1"':
            return httpx.Response(304)
        return httpx.Response(200, text=FEED, headers={"ETag": '"etag-1"', "Last-Modified": "Wed, 16 Dec 2026 10:05:00 GMT", "content-type": "application/rss+xml"})

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    connector = RSSAtomConnector(http_client=HttpFetcher(client=client))
    res = await connector.fetch(_ep())
    assert len(res.items) == 2
    first = res.items[0]
    assert first.external_id == "post-1" and first.url == "https://cafe-x.us/news/1"
    assert "We need a new website" in first.text
    assert first.published_at == "2026-12-16T10:00:00Z"
    assert res.next_cursor["etag"] == '"etag-1"'
    assert set(res.next_cursor["seen_ids"]) == {"post-1", "post-2"}

    event = connector.build_event(first, _ep(), origin_id="org_1", instance_id="ins_1", branch_id="br_1")
    assert event.connector == "rss_atom" and event.origin_id == "org_1"
    assert event.idempotency_key and event.event_id.startswith("evt_")
    assert event.captured_at
    event_again = connector.build_event(first, _ep(), origin_id="org_1", instance_id="ins_1", branch_id="br_1")
    assert event_again.idempotency_key == event.idempotency_key  # idempotent

    res2 = await connector.fetch(_ep(), res.next_cursor)
    assert res2.not_modified is True and res2.items == []
    assert seen_headers[-1].get("if-none-match") == '"etag-1"'
    await client.aclose()


@pytest.mark.asyncio
async def test_rest_json_connector_mapping_and_pagination():
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        token = request.url.params.get("page_token")
        if token == "p2":
            return httpx.Response(200, json={"data": {"items": [{"id": "2", "attrs": {"url": "/posts/2", "body": "second", "created": "2026-12-16T11:00:00Z"}}], "next": None}})
        return httpx.Response(200, json={"data": {"items": [{"id": "1", "attrs": {"url": "/posts/1", "body": "We need a website", "created": "2026-12-16T10:00:00Z", "author": "owner"}}], "next": "p2"}})

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler), headers={"Authorization": "Bearer test"})
    ep = _ep(
        url="https://api.example.de/posts",
        connector="rest_json",
        params={
            "items_path": "data.items",
            "query": {"limit": 10},
            "headers": {"X-Api-Key": "${ENV:ILDE_TEST_KEY}"},
            "pagination": {"param": "page_token", "next_path": "data.next"},
            "mapping": {"id": "id", "url": "attrs.url", "text": "attrs.body", "published_at": "attrs.created", "author": "attrs.author"},
        },
    )
    connector = RestJsonConnector(http_client=HttpFetcher(client=client))
    res = await connector.fetch(ep, {})
    assert len(res.items) == 1
    assert res.items[0].url == "https://api.example.de/posts/1"
    assert res.items[0].text == "We need a website"
    assert res.next_cursor["next_token"] == "p2"
    assert calls[0].url.params["limit"] == "10"

    res2 = await connector.fetch(ep, res.next_cursor)
    assert len(res2.items) == 1 and res2.items[0].external_id == "2"
    assert calls[1].url.params["page_token"] == "p2"
    assert res2.next_cursor == {}
    await client.aclose()


@pytest.mark.asyncio
async def test_rsshub_connector_builds_route(monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        assert str(request.url) == "http://rsshub:1200/telegram/channel/cafex"
        return httpx.Response(200, text=FEED, headers={"content-type": "application/rss+xml"})

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    connector = RSSHubConnector(config={"rsshub_base": "http://rsshub:1200"}, http_client=client)
    ep = _ep(url="", connector="rsshub", params={"route": "/telegram/channel/cafex"})
    assert connector.build_url(ep) == "http://rsshub:1200/telegram/channel/cafex"
    res = await connector.fetch(ep)
    assert len(res.items) == 2 and res.metadata["rsshub_url"].endswith("/telegram/channel/cafex")
    await client.aclose()


def test_connector_registry_is_extensible_without_core_changes():
    @register_connector("unit_custom_feed")
    class CustomConnector(Connector):
        display_name = "Unit test custom feed"

        async def fetch(self, endpoint, cursor=None):
            return FetchResult(items=[FetchedItem(external_id="custom-1", url="https://custom.fr/1", text="We need a booking system", published_at="2026-12-16T10:00:00Z")], next_cursor={"last": "custom-1"})

    assert "unit_custom_feed" in registered_connectors()
    inst = get_connector("unit_custom_feed")
    assert isinstance(inst, CustomConnector)
    with pytest.raises(KeyError):
        get_connector("missing_family")


def test_bluesky_jetstream_and_search_normalisation():
    msg = {
        "did": "did:plc:abc",
        "time_us": 1765880000000000,
        "kind": "commit",
        "commit": {"operation": "create", "collection": "app.bsky.feed.post", "rkey": "3kabc", "cid": "cid1", "record": {"text": "We need a new website for our cafe in Toronto", "createdAt": "2026-12-16T10:00:00Z", "langs": ["en"]}},
        "account": {"did": "did:plc:abc", "handle": "cafex.bsky.social"},
    }
    item = BlueskyJetstreamConnector.normalize_jetstream_message(msg)
    assert item is not None
    assert item.url == "https://bsky.app/profile/cafex.bsky.social/post/3kabc"
    assert item.author["handle"] == "cafex.bsky.social"
    assert item.language == "en" and item.published_at == "2026-12-16T10:00:00Z"
    assert BlueskyJetstreamConnector.normalize_jetstream_message({**msg, "kind": "identity"}) is None
    assert BlueskyJetstreamConnector.normalize_jetstream_message({**msg, "commit": {**msg["commit"], "operation": "delete"}}) is None

    post = {"uri": "at://did:plc:abc/app.bsky.feed.post/3kxyz", "cid": "c2", "author": {"handle": "shop.de", "displayName": "Shop"}, "record": {"text": "Suche neue Webseite für mein Geschäft", "createdAt": "2026-12-16T09:00:00Z", "langs": ["de"]}}
    item2 = BlueskyJetstreamConnector.normalize_search_post(post)
    assert item2.external_id.endswith("3kxyz") and item2.language == "de"


@pytest.mark.asyncio
async def test_bluesky_search_backfill():
    def handler(request: httpx.Request) -> httpx.Response:
        assert "/xrpc/app.bsky.feed.searchPosts" in str(request.url)
        assert request.url.params["q"] == "need website"
        if request.url.params.get("since"):
            return httpx.Response(200, json={"posts": [{"uri": "at://did:plc:abc/app.bsky.feed.post/new", "author": {"handle": "cafex.bsky.social"}, "record": {"text": "We need a website for our new cafe", "createdAt": "2026-12-16T12:00:00Z", "langs": ["en"]}}]})
        return httpx.Response(200, json={"posts": [
            {"uri": "at://did:plc:abc/app.bsky.feed.post/1", "author": {"handle": "a.bsky.social"}, "record": {"text": "We need a new website", "createdAt": "2026-12-16T10:00:00Z", "langs": ["en"]}},
            {"uri": "at://did:plc:abc/app.bsky.feed.post/old", "author": {"handle": "b.bsky.social"}, "record": {"text": "Old", "createdAt": "2026-12-15T10:00:00Z", "langs": ["en"]}},
        ]})

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    connector = BlueskyJetstreamConnector(http_client=HttpFetcher(client=client))
    ep = _ep(connector="bsky_jetstream", params={"mode": "backfill", "search_query": "need website", "lang": "en"})
    res = await connector.fetch(ep, {})
    assert len(res.items) == 2
    assert res.next_cursor["since"] == "2026-12-16T10:00:00Z"
    res2 = await connector.fetch(ep, {"since": "2026-12-16T10:00:00Z", "seen_ids": [i.external_id for i in res.items]})
    assert [i.external_id for i in res2.items] == ["at://did:plc:abc/app.bsky.feed.post/new"]
    await client.aclose()


@pytest.mark.asyncio
async def test_websub_discovery_signature_and_subscription():
    hub_info = discover_hub("https://cafe-x.us/feed", html='<link rel="hub" href="https://hub.example/"><link rel="self" href="https://cafe-x.us/feed">')
    assert hub_info["hub"] == "https://hub.example/" and hub_info["topic"] == "https://cafe-x.us/feed"
    header_info = discover_hub("https://cafe-x.us/feed", link_header='<https://hub.example/>; rel="hub", <https://cafe-x.us/feed>; rel="self"')
    assert header_info["hub"] == "https://hub.example/"

    secret = "s3cret"
    body = b'<feed>update</feed>'
    sig = "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    assert verify_signature(secret, body, sig) is True
    assert verify_signature(secret, body + b"x", sig) is False
    assert verify_signature(secret, body, "sha1=deadbeef") is False

    posted = {}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST" and str(request.url) == "https://hub.example/":
            posted["body"] = request.content.decode()
            return httpx.Response(202)
        if str(request.url).startswith("https://cafe-x.us/feed"):
            return httpx.Response(200, text=FEED, headers={"content-type": "application/rss+xml"})
        return httpx.Response(404)

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    connector = WebSubConnector(http_client=HttpFetcher(client=client))
    ep = _ep(url="https://cafe-x.us/feed", connector="websub", params={"hub": "https://hub.example/", "callback": "https://ilde.example/hooks/websub", "secret": secret})
    res = await connector.fetch(ep, {})
    assert "hub.mode=subscribe" in posted["body"] and "hub.topic=https%3A%2F%2Fcafe-x.us%2Ffeed" in posted["body"]
    assert res.next_cursor["subscribed"] is True and res.next_cursor["hub"] == "https://hub.example/"
    assert len(res.items) == 2
    await client.aclose()

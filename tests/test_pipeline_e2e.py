"""End-to-end flow: asset registry → endpoint capture → extraction → NATS/in-memory
bus → search index → intelligence → qualification → opportunity → feedback → resume."""

import pytest

from ilde.connectors import register_connector
from ilde.connectors.base import Connector, FetchResult, FetchedItem
from ilde.messaging import InMemoryBus, Subjects
from ilde.orchestrator import build_pipeline
from ilde.storage import Repository
from ilde.storage.opensearch_store import InMemorySearchIndex
from ilde.utils import to_iso, utcnow


@register_connector("fake_news_feed")
class FakeNewsConnector(Connector):
    """Custom connector registered from outside the core, used by the engine as-is."""

    display_name = "Fake news feed (test)"
    items: list[FetchedItem] = []

    async def fetch(self, endpoint, cursor=None):
        cursor = cursor or {}
        seen = set(cursor.get("seen", []))
        fresh = [item for item in self.__class__.items if item.external_id not in seen]
        next_cursor = {"seen": sorted(seen | {item.external_id for item in fresh}), "last_endpoint": endpoint.id}
        return FetchResult(items=fresh, next_cursor=next_cursor)


def _item(ext_id: str, url: str, text: str, *, hours_ago: float = 2) -> FetchedItem:
    from datetime import timedelta

    return FetchedItem(
        external_id=ext_id,
        url=url,
        title="",
        text=text,
        published_at=to_iso(utcnow() - timedelta(hours=hours_ago)),
        metadata={"content_type": "text/plain"},
    )


async def _register_chain(repo, policies):
    from ilde.hierarchy import AssetRegistry

    reg = AssetRegistry(repo)
    origin = await reg.register_origin("cafe-x.us", discovered_via="searxng", discovered_from="test", policies=policies)
    instance = await reg.register_instance(
        origin,
        base_url="https://cafe-x.us",
        kind="business",
        platform="wordpress",
        title="Cafe X",
        language="en",
        market="US",
        metadata={
            "business_name": "Cafe X",
            "structured": {"organization_type": ["LocalBusiness"], "name": "Cafe X", "country_code": "US"},
            "contacts": [
                {"type": "public_email", "value": "hello@cafe-x.us", "source_url": "https://cafe-x.us/contact", "verified": True, "label": "mailto"},
                {"type": "contact_page", "value": "https://cafe-x.us/contact", "source_url": "https://cafe-x.us/contact", "verified": True, "label": "contact page"},
            ],
        },
    )
    branch = await reg.register_branch(instance, kind="feed", url="https://cafe-x.us/feed", priority=0.6)
    endpoint = await reg.register_endpoint(
        branch, connector="fake_news_feed", url="https://cafe-x.us/feed", priority=0.6,
        revisit_seconds=900, next_fetch_at=utcnow() - __import__("datetime").timedelta(seconds=5),
    )
    return origin, instance, branch, endpoint


@pytest.mark.asyncio
async def test_full_flow_opportunity_idempotency_and_restart_resume(repo, policies, settings):
    FakeNewsConnector.items = [
        FetchedItem(
            external_id="post-1",
            url="https://cafe-x.us/news/1",
            text="We need a new website for our restaurant in Boston. Our old site is broken and customers cannot book a table online. Contact us at hello@cafe-x.us.",
            published_at=to_iso(utcnow()),
            metadata={"content_type": "text/plain"},
        ),
        FetchedItem(
            external_id="post-2",
            url="https://cafe-x.us/news/2",
            text="We need an AI assistant for our restaurant in Boston to answer customer questions and take reservations. Reach us at hello@cafe-x.us.",
            published_at=to_iso(utcnow()),
            metadata={"content_type": "text/plain"},
        ),
    ]
    origin, instance, branch, endpoint = await _register_chain(repo, policies)
    bus = InMemoryBus()
    await bus.start()
    index = InMemorySearchIndex()
    received: list[str] = []
    await bus.subscribe("ilde.>", lambda ev: _remember(ev, received), durable="observer")
    pipeline = build_pipeline(policies, settings, repo, bus=bus, search_index=index)

    stats = await pipeline.run_capture_cycle(limit=10)
    assert stats["endpoints"] == 1
    assert stats["items"] == 2
    assert stats["processed"] == 2
    assert stats["qualified"] == 2, stats

    opps = await repo.list_opportunities()
    assert len(opps) == 2
    assert {o.status for o in opps} == {"qualified"}
    assert {o.service_id for o in opps} == {"web_ecommerce", "ai_agents"}
    source_texts = {
        "web_ecommerce": "We need a new website for our restaurant in Boston. Our old site is broken and customers cannot book a table online. Contact us at hello@cafe-x.us.",
        "ai_agents": "We need an AI assistant for our restaurant in Boston to answer customer questions and take reservations. Reach us at hello@cafe-x.us.",
    }
    for opp in opps:
        assert opp.evidence_quote and opp.evidence_quote in source_texts[opp.service_id]
        assert opp.source_url.startswith("https://cafe-x.us/news/")
        assert opp.origin_id == origin.id and opp.country_code == "US"
        assert opp.contacts and all(c["source_url"] for c in opp.contacts)
        assert opp.published_at and opp.discovered_at
    assert "ilde.opportunity" in received and "ilde.capture" in received and "ilde.document" in received

    # Search index received the extracted documents
    hits = await index.search("restaurant Boston")
    assert len(hits) == 2

    # Feedback loop 3: source yield and priority moved up by qualified leads
    yields = await repo.list_source_yields()
    row = next(y for y in yields if y["origin_id"] == origin.id)
    assert row["qualified_leads"] == 2 and row["unique_leads"] == 2 and row["valid_contacts"] == 2
    updated_origin = await repo.get_origin(origin.id)
    assert updated_origin.priority > 0.5

    # Endpoint cursor persisted and revisit scheduled adaptively
    ep_after = await repo.get_endpoint(endpoint.id)
    assert set(ep_after.cursor["seen"]) == {"post-1", "post-2"}
    assert ep_after.next_fetch_at is not None
    assert ep_after.revisit_seconds < 900  # active branch → faster revisit than default 900s

    # Idempotency: re-processing the same source item is a duplicate
    dup = await pipeline.process_capture(
        await _make_capture(pipeline, endpoint, FakeNewsConnector.items[0])
    )
    assert dup["status"] == "duplicate"
    assert len(await repo.list_opportunities()) == 2

    # ── Restart: new repo + new pipeline, same database file ──
    await pipeline.close()
    repo2 = Repository(settings.database_url)
    await repo2.create_all()
    fresh = Repository(settings.database_url)
    await fresh.create_all()
    FakeNewsConnector.items.append(
        FetchedItem(
            external_id="post-3",
            url="https://cafe-x.us/news/3",
            text="Our restaurant needs a booking and order automation system in Boston. We still enter every reservation in a spreadsheet. Email hello@cafe-x.us.",
            published_at=to_iso(utcnow()),
            metadata={"content_type": "text/plain"},
        )
    )
    # Make the endpoint due again after restart
    await repo2.update_endpoint_after_fetch(endpoint.id, success=True, cursor=ep_after.cursor, next_fetch_at=utcnow() - __import__("datetime").timedelta(seconds=1), revisit_seconds=900, failure_count=0)
    bus2 = InMemoryBus()
    await bus2.start()
    pipeline2 = build_pipeline(policies, settings, repo2, bus=bus2, search_index=InMemorySearchIndex())
    stats2 = await pipeline2.run_capture_cycle(limit=10)
    assert stats2["items"] == 1, stats2  # only the new item; cursor skipped post-1 and post-2
    assert stats2["duplicates"] == 0
    opps2 = await repo2.list_opportunities()
    assert len(opps2) == 3
    assert any(o.service_id == "business_automation" for o in opps2)
    await pipeline2.close()
    await bus2.close()
    await fresh.close()
    await repo2.close()


async def _make_capture(pipeline, endpoint, item):
    chain = await pipeline.registry.chain_for_branch(endpoint.branch_id)
    connector = pipeline._connector_for(endpoint)
    return connector.build_event(
        item, endpoint,
        origin_id=chain.origin.id if chain.origin else "",
        instance_id=chain.instance.id if chain.instance else "",
        branch_id=endpoint.branch_id,
    )


async def _remember(event, store: list[str]) -> None:
    store.append(event.subject)


@pytest.mark.asyncio
async def test_referral_expansion_creates_new_origins(repo, policies, settings):
    origin, instance, branch, endpoint = await _register_chain(repo, policies)
    pipeline = build_pipeline(policies, settings, repo, bus=InMemoryBus(), search_index=InMemorySearchIndex())
    html = '<p>We need a new website for our restaurant in Boston. See our partner <a href="https://partner-shop.de/">Partner Shop</a> and <a href="https://fiverr.com/x">x</a>.</p>'
    capture = await _capture_from_html(pipeline, endpoint, html)
    result = await pipeline.process_capture(capture)
    assert result["status"] == "processed"
    assert result.get("new_origins") == 1
    partner = await repo.get_origin_by_domain("partner-shop.de")
    assert partner is not None and partner.market == "DE" and partner.discovered_via == "referral"
    fiverr = await repo.get_origin_by_domain("fiverr.com")
    assert fiverr is None
    # HTML extraction path was used
    assert result["extractor"] in ("trafilatura", "builtin")
    await pipeline.close()


async def _capture_from_html(pipeline, endpoint, html):
    chain = await pipeline.registry.chain_for_branch(endpoint.branch_id)
    return pipeline._capture_from_payload(
        {
            "event_id": "evt_html_expand",
            "endpoint_id": endpoint.id,
            "origin_id": chain.origin.id,
            "instance_id": chain.instance.id,
            "branch_id": endpoint.branch_id,
            "connector": "test_html",
            "source_url": "https://cafe-x.us/news/html-1",
            "external_id": "html-1",
            "title": "Website needed",
            "text": html,
            "published_at": to_iso(utcnow()),
            "idempotency_key": "idem_html_expand",
            "metadata": {"content_type": "text/html"},
        }
    )

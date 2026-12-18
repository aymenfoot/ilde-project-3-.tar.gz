from datetime import timedelta
from pathlib import Path

import pytest

from ilde.hierarchy import AssetRegistry
from ilde.models import CaptureEvent, Opportunity
from ilde.storage import Repository
from ilde.utils import utcnow


@pytest.mark.asyncio
async def test_hierarchy_registration_is_idempotent(repo, policies):
    reg = AssetRegistry(repo)
    o1 = await reg.register_origin("https://www.cafe-x.us/", discovered_via="searxng", discovered_from="q", policies=policies)
    o2 = await reg.register_origin("cafe-x.us", discovered_via="manual", policies=policies)
    assert o1.id == o2.id
    assert o1.domain == "cafe-x.us"
    assert o1.market == "US"

    inst = await reg.register_instance(o1, base_url="https://cafe-x.us", kind="business", platform="wordpress", title="Cafe X")
    inst2 = await reg.register_instance(o1, base_url="https://cafe-x.us", kind="business", platform="wordpress", technologies=["WordPress"])
    assert inst.id == inst2.id

    br = await reg.register_branch(inst, kind="feed", url="https://cafe-x.us/feed/")
    br2 = await reg.register_branch(inst, kind="feed", url="https://cafe-x.us/feed/")
    assert br.id == br2.id

    ep = await reg.register_endpoint(br, connector="rss_atom", url="https://cafe-x.us/feed/")
    ep2 = await reg.register_endpoint(br, connector="rss_atom", url="https://cafe-x.us/feed/")
    assert ep.id == ep2.id

    chain = await reg.chain_for_branch(br.id)
    assert chain.origin.id == o1.id and chain.instance.id == inst.id and chain.branch.id == br.id

    stats = await repo.stats()
    assert stats["origins"] == 1 and stats["instances"] == 1 and stats["branches"] == 1 and stats["endpoints"] == 1


@pytest.mark.asyncio
async def test_capture_dedupe_and_persistence(tmp_path: Path):
    url = f"sqlite+aiosqlite:///{tmp_path}/persist.db"
    r = Repository(url)
    await r.create_all()
    ev = CaptureEvent(event_id="evt_dup", endpoint_id="ep_1", source_url="https://x.us/a", title="t", text="hello", idempotency_key="idem_1")
    assert await r.save_capture(ev) is True
    assert await r.save_capture(ev) is False
    ev2 = CaptureEvent(event_id="evt_other", endpoint_id="ep_1", source_url="https://x.us/a", text="hello", idempotency_key="idem_1")
    assert await r.save_capture(ev2) is False  # duplicate idempotency key
    await r.close()

    # Resume after restart: new engine, same data
    r2 = Repository(url)
    await r2.create_all()
    assert await r2.count_captures() == 1
    assert await r2.capture_exists("idem_1")
    await r2.close()


@pytest.mark.asyncio
async def test_queue_lease_resume_and_yield(repo):
    now = utcnow()
    assert await repo.enqueue_url("https://a.us/1", origin_id="org1", priority=0.9, next_run_at=now - timedelta(seconds=5))
    assert not await repo.enqueue_url("https://a.us/1")  # unique url
    leased = await repo.lease_urls(limit=10, lease_seconds=60, now=now)
    assert len(leased) == 1 and leased[0]["url"] == "https://a.us/1" and leased[0]["attempts"] == 1
    # Lease not due again while leased
    assert await repo.lease_urls(limit=10, lease_seconds=60, now=now + timedelta(seconds=10)) == []
    # Lease expires → reclaimed with attempts incremented (crash recovery)
    reclaimed = await repo.lease_urls(limit=10, lease_seconds=60, now=now + timedelta(seconds=61))
    assert len(reclaimed) == 1 and reclaimed[0]["attempts"] == 2
    await repo.complete_url(reclaimed[0]["id"], success=True)
    assert await repo.lease_urls(limit=10, now=now + timedelta(seconds=400)) == []

    await repo.record_yield("org1", "br1", pages=2, signals=1, unique_leads=1, qualified=1, valid_contacts=1, signal_at=now)
    y = (await repo.list_source_yields())[0]
    assert y["qualified_leads"] == 1 and y["pages_fetched"] == 2
    await repo.update_endpoint_after_fetch("ep_x", success=True, next_fetch_at=now)
    await repo.record_run("once", "ok", {"pages": 1}, now, now)
    assert len(await repo.list_runs()) == 1
    await repo.purge_test_data()
    assert (await repo.stats())["captures"] == 0

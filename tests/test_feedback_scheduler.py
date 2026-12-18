from datetime import timedelta

import pytest

from ilde.crawl import AdaptiveScheduler, compute_revisit_seconds
from ilde.feedback import FeedbackLoops
from ilde.models import Endpoint
from ilde.utils import to_iso, utcnow


def test_adaptive_revisit_rules(policies):
    base = 900
    active = compute_revisit_seconds(default_seconds=base, new_items=8, failures=0, priority=0.5, policies=policies)
    one = compute_revisit_seconds(default_seconds=base, new_items=1, failures=0, priority=0.5, policies=policies)
    idle = compute_revisit_seconds(default_seconds=base, new_items=0, failures=0, priority=0.5, policies=policies)
    fail = compute_revisit_seconds(default_seconds=base, new_items=0, failures=5, priority=0.5, policies=policies)
    assert active < one < base < idle < fail
    low_priority = compute_revisit_seconds(default_seconds=base, new_items=1, failures=0, priority=0.1, policies=policies)
    high_priority = compute_revisit_seconds(default_seconds=base, new_items=1, failures=0, priority=1.0, policies=policies)
    assert high_priority < low_priority
    assert compute_revisit_seconds(default_seconds=10, new_items=100, failures=0, priority=1.0, policies=policies) >= policies.discovery["crawl"]["min_revisit_seconds"]
    assert compute_revisit_seconds(default_seconds=10**9, new_items=0, failures=0, priority=0.0, policies=policies) <= policies.discovery["crawl"]["max_revisit_seconds"]


def test_scheduler_plan_and_failure_backoff(policies):
    sched = AdaptiveScheduler(policies)
    ep = Endpoint(id="ep", branch_id="br", connector="rss_atom", url="https://cafe-x.us/feed", revisit_seconds=900, priority=0.6, failure_count=1)
    ok = sched.plan_after_fetch(ep, new_items=4, success=True)
    assert ok["success"] is True and ok["failure_count"] == 0 and ok["revisit_seconds"] < 900
    bad = sched.plan_after_fetch(ep, new_items=0, success=False)
    assert bad["success"] is False and bad["failure_count"] == 2
    assert bad["next_fetch_at"] > ok["next_fetch_at"]


@pytest.mark.asyncio
async def test_yield_priority_and_decay(repo, policies):
    loops = FeedbackLoops(repo, policies)
    p_zero = loops.compute_priority(unique_leads=0, qualified=0, valid_contacts=0, pages=100, last_signal_at=None)
    p_one = loops.compute_priority(unique_leads=1, qualified=1, valid_contacts=1, pages=5, last_signal_at=utcnow())
    p_many = loops.compute_priority(unique_leads=10, qualified=8, valid_contacts=6, pages=200, last_signal_at=utcnow())
    assert p_zero < p_one < p_many <= 1.0
    old = loops.compute_priority(unique_leads=10, qualified=8, valid_contacts=6, pages=200, last_signal_at=utcnow() - timedelta(days=400))
    assert old < p_many

    await repo.record_yield("org1", "br1", pages=1, signals=1, unique_leads=1, qualified=1, valid_contacts=1, signal_at=utcnow())
    priority = await loops.refresh_source_priority("org1", "br1")
    assert priority is not None and priority > 0.5
    origin_priority = (await repo.get_origin("org1"))
    assert origin_priority is None  # origin must exist to be updated; update is a no-op otherwise
    await loops.record_capture(origin_id="org1", branch_id="br1", unique_lead=True, qualified=True, valid_contact=True)
    y = next(y for y in await repo.list_source_yields() if y["origin_id"] == "org1")
    assert y["pages_fetched"] == 2 and y["qualified_leads"] == 2

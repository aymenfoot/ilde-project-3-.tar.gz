"""Adaptive crawl scheduling: revisit intervals follow source activity and failures."""

from __future__ import annotations

import logging
from datetime import datetime, timedelta
from typing import Any

from ..config import Policies
from ..models import Endpoint
from ..utils import utcnow

log = logging.getLogger("ilde.crawl.scheduler")


def compute_revisit_seconds(
    *,
    default_seconds: int,
    new_items: int,
    failures: int,
    priority: float,
    policies: Policies,
) -> int:
    """Feedback loop 2: faster for active branches, slower for idle or failing ones."""
    crawl_cfg = policies.discovery.get("crawl", {}) or {}
    minimum = int(crawl_cfg.get("min_revisit_seconds", 120))
    maximum = int(crawl_cfg.get("max_revisit_seconds", 604800))
    backoff_base = int(crawl_cfg.get("failure_backoff_base_seconds", 300))
    backoff_max = int(crawl_cfg.get("failure_backoff_max_seconds", 86400))

    default_seconds = max(1, int(default_seconds))
    if failures > 0:
        backoff = min(backoff_max, backoff_base * (2 ** min(failures - 1, 10)))
        return int(max(minimum, min(maximum, max(backoff, default_seconds))))

    if new_items >= 5:
        revisit = default_seconds / 4
    elif new_items >= 1:
        revisit = default_seconds / 2
    else:
        # Idle branch: slow down to avoid wasted requests.
        revisit = default_seconds * 1.5

    # Higher commercial yield → more frequent visits.
    priority = max(0.0, min(1.0, float(priority)))
    revisit *= 1.25 - 0.5 * priority  # priority 1.0 → ×0.75, priority 0.0 → ×1.25
    return int(max(minimum, min(maximum, revisit)))


class AdaptiveScheduler:
    def __init__(self, policies: Policies):
        self.policies = policies

    def next_fetch_at(self, now: datetime | None = None, revisit_seconds: int = 900) -> datetime:
        return (now or utcnow()) + timedelta(seconds=max(1, int(revisit_seconds)))

    def plan_after_fetch(
        self,
        endpoint: Endpoint,
        *,
        new_items: int,
        success: bool,
        failure_count: int | None = None,
        now: datetime | None = None,
    ) -> dict[str, Any]:
        now = now or utcnow()
        failures = (failure_count if failure_count is not None else endpoint.failure_count) + (0 if success else 1)
        if success:
            failures = 0
        revisit = compute_revisit_seconds(
            default_seconds=endpoint.revisit_seconds or 900,
            new_items=new_items if success else 0,
            failures=failures,
            priority=endpoint.priority,
            policies=self.policies,
        )
        return {"revisit_seconds": revisit, "failure_count": failures, "next_fetch_at": now + timedelta(seconds=revisit), "success": success}

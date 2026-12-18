"""Three feedback loops that make discovery, capture and qualification learn.

Loop 1 (discovery expansion): new origins come from search, Common Crawl, CDX,
and from links/referrals on already captured pages.

Loop 2 (adaptive capture): revisit intervals follow source activity and failures.

Loop 3 (commercial yield): source priority grows with unique leads, qualified
opportunities, and valid contacts — not with page counts.
"""

from __future__ import annotations

import logging
import math
from datetime import timedelta
from typing import Any

from .config import Policies
from .models import Endpoint, ExtractedDocument, SignalAnalysis
from .storage.repository import Repository
from .utils import parse_dt, utcnow

log = logging.getLogger("ilde.feedback")


class FeedbackLoops:
    def __init__(self, repo: Repository, policies: Policies):
        self.repo = repo
        self.policies = policies
        ranking = policies.discovery.get("ranking", {}) or {}
        self.ranking = ranking

    # Loop 3: priority from commercial yield
    def compute_priority(self, *, unique_leads: int, qualified: int, valid_contacts: int, pages: int, last_signal_at: Any = None) -> float:
        r = self.ranking
        score = (
            float(r.get("page_weight", 0.02)) * math.log1p(max(0, pages))
            + float(r.get("unique_lead_weight", 4.0)) * math.log1p(max(0, unique_leads))
            + float(r.get("qualified_weight", 20.0)) * math.log1p(max(0, qualified))
            + float(r.get("valid_contact_weight", 10.0)) * math.log1p(max(0, valid_contacts))
        )
        # Normalise into the priority band [floor, ceiling]
        floor = float(r.get("priority_floor", 0.05))
        ceiling = float(r.get("priority_ceiling", 1.0))
        priority = floor + (ceiling - floor) * (score / (score + 10.0))
        # Decay stale sources
        decay_days = int((self.policies.scoring.get("priority_from_yield", {}) or {}).get("decay_days", 30))
        last = parse_dt(last_signal_at)
        if last is not None and decay_days > 0:
            idle_days = (utcnow() - last).total_seconds() / 86400.0
            if idle_days > decay_days:
                priority *= max(0.25, 1.0 - (idle_days - decay_days) / (decay_days * 4))
        return round(max(floor, min(ceiling, priority)), 4)

    async def refresh_source_priority(self, origin_id: str, branch_id: str | None = None) -> float | None:
        yields = await self.repo.list_source_yields(limit=1000)
        relevant = [y for y in yields if y["origin_id"] == origin_id and (branch_id is None or y["branch_id"] in (branch_id, None))]
        if not relevant:
            return None
        unique_leads = sum(y["unique_leads"] for y in relevant)
        qualified = sum(y["qualified_leads"] for y in relevant)
        contacts = sum(y["valid_contacts"] for y in relevant)
        pages = sum(y["pages_fetched"] for y in relevant)
        last_signal = max((y["last_signal_at"] for y in relevant if y["last_signal_at"]), default=None)
        priority = self.compute_priority(unique_leads=unique_leads, qualified=qualified, valid_contacts=contacts, pages=pages, last_signal_at=last_signal)
        await self.repo.update_origin_priority(origin_id, priority)
        return priority

    async def record_capture(
        self,
        *,
        origin_id: str,
        branch_id: str | None,
        signal: SignalAnalysis | None = None,
        unique_lead: bool = False,
        qualified: bool = False,
        valid_contact: bool = False,
    ) -> None:
        if not origin_id:
            return
        signal_at = utcnow() if signal is not None and signal.prescreen_pass else None
        await self.repo.record_yield(
            origin_id,
            branch_id,
            pages=1,
            signals=1 if signal is not None and signal.prescreen_pass else 0,
            unique_leads=1 if unique_lead else 0,
            qualified=1 if qualified else 0,
            valid_contacts=1 if valid_contact else 0,
            signal_at=signal_at,
        )
        await self.refresh_source_priority(origin_id, branch_id)


def plan_queue_revisit(queue_attempts: int, policies: Policies) -> timedelta:
    b = int((policies.discovery.get("crawl", {}) or {}).get("failure_backoff_base_seconds", 300))
    return timedelta(seconds=min(86400, b * (2 ** min(max(0, queue_attempts - 1), 10))))

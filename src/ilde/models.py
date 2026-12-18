"""Domain models shared across ILDE services.

The asset hierarchy is:
    Origin → Instance → Branch → Endpoint
A capture event becomes a document, then a signal, then (only with evidence)
an opportunity.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime
from typing import Any

from .utils import to_iso


def _clean(value: Any) -> Any:
    if isinstance(value, datetime):
        return to_iso(value)
    if isinstance(value, dict):
        return {k: _clean(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_clean(v) for v in value]
    return value


class DictMixin:
    def to_dict(self) -> dict[str, Any]:
        return _clean(asdict(self))  # type: ignore[arg-type]


# ── Asset hierarchy ─────────────────────────────────────────


@dataclass
class Origin(DictMixin):
    """A registrable publishing domain discovered on the open web."""

    id: str
    domain: str
    registered_domain: str = ""
    scheme: str = "https"
    tld: str = ""
    market: str | None = None
    country_code: str | None = None
    discovered_via: str = "manual"
    discovered_from: str | None = None
    priority: float = 0.5
    created_at: datetime | None = None
    updated_at: datetime | None = None
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass
class Instance(DictMixin):
    """A website/community running on an origin (WordPress blog, Discourse forum…)."""

    id: str
    origin_id: str
    base_url: str
    kind: str = "other"  # forum, blog, ecommerce, business, qa, directory, community, social, other
    platform: str = "unknown"
    technologies: list[str] = field(default_factory=list)
    title: str = ""
    language: str | None = None
    market: str | None = None
    priority: float = 0.5
    metadata: dict[str, Any] = field(default_factory=dict)
    created_at: datetime | None = None
    updated_at: datetime | None = None


@dataclass
class Branch(DictMixin):
    """An internal section/branch of an instance (feed, forum board, API...)."""

    id: str
    instance_id: str
    kind: str  # feed, sitemap, forum_board, qa_search, blog_index, product_catalog, api, channel, web_page, websub
    url: str
    discovered_via: str = "inspection"
    active: bool = True
    priority: float = 0.5
    metadata: dict[str, Any] = field(default_factory=dict)
    created_at: datetime | None = None
    updated_at: datetime | None = None


@dataclass
class Endpoint(DictMixin):
    """A concrete capture point with a connector, cursor and revisit state."""

    id: str
    branch_id: str
    connector: str  # connector family name, e.g. rss_atom, rest_json, bsky_jetstream, websub, rsshub
    url: str
    method: str = "GET"
    params: dict[str, Any] = field(default_factory=dict)
    cursor: dict[str, Any] = field(default_factory=dict)
    active: bool = True
    priority: float = 0.5
    revisit_seconds: int = 900
    failure_count: int = 0
    last_checked_at: datetime | None = None
    last_success_at: datetime | None = None
    next_fetch_at: datetime | None = None
    metadata: dict[str, Any] = field(default_factory=dict)
    created_at: datetime | None = None
    updated_at: datetime | None = None


# ── Discovery / capture events ──────────────────────────────


@dataclass
class DiscoveryCandidate(DictMixin):
    url: str
    domain: str
    source: str  # searxng, common_crawl, cdx, referral, outlink, manual, sector
    query: str | None = None
    title: str = ""
    snippet: str = ""
    timestamp: str | None = None
    market: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass
class CaptureEvent(DictMixin):
    """Unified event produced by every connector."""

    event_id: str
    endpoint_id: str
    origin_id: str = ""
    instance_id: str = ""
    branch_id: str = ""
    connector: str = ""
    source_url: str = ""
    external_id: str = ""
    author: dict[str, Any] = field(default_factory=dict)
    title: str = ""
    text: str = ""
    published_at: str | None = None
    captured_at: str | None = None
    language: str | None = None
    idempotency_key: str = ""
    raw: dict[str, Any] = field(default_factory=dict)
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass
class ExtractedDocument(DictMixin):
    document_id: str
    event_id: str
    source_url: str
    title: str = ""
    text: str = ""
    author: dict[str, Any] = field(default_factory=dict)
    published_at: str | None = None
    captured_at: str | None = None
    language: str | None = None
    structured: dict[str, Any] = field(default_factory=dict)
    attachments: list[dict[str, Any]] = field(default_factory=list)
    extractor: str = "builtin"
    extractor_chain: list[str] = field(default_factory=list)
    content_hash: str = ""
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass
class SignalAnalysis(DictMixin):
    signal_id: str
    event_id: str
    language: str | None = None
    keywords: list[str] = field(default_factory=list)
    service_scores: dict[str, float] = field(default_factory=dict)
    prescreen_pass: bool = False
    prescreen_score: float = 0.0
    negated: bool = False
    embedding_score: float | None = None
    rerank_score: float | None = None
    llm_verdict: dict[str, Any] | None = None
    tier_reached: str = "none"
    tier_trace: list[str] = field(default_factory=list)
    status: str = "rejected"


@dataclass
class Contact(DictMixin):
    type: str  # public_email, business_phone, contact_form, contact_page, public_social_profile, public_business_profile
    value: str
    source_url: str
    verified: bool = False
    label: str = ""


@dataclass
class Opportunity(DictMixin):
    id: str
    capture_id: str
    origin_id: str
    owner_name: str | None = None
    business_name: str | None = None
    business_type: str | None = None
    country_code: str | None = None
    language: str | None = None
    need_summary: str = ""
    service_id: str = ""
    evidence_quote: str = ""
    source_url: str = ""
    published_at: str | None = None
    discovered_at: str | None = None
    relation_evidence: str = ""
    contacts: list[dict[str, Any]] = field(default_factory=list)
    quality_score: float = 0.0
    confidence: float = 0.0
    reasons: list[str] = field(default_factory=list)
    gaps: list[str] = field(default_factory=list)
    status: str = "needs_review"  # qualified, needs_review
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass
class SourceYield(DictMixin):
    origin_id: str
    branch_id: str | None = None
    pages_fetched: int = 0
    signals_count: int = 0
    unique_leads: int = 0
    qualified_leads: int = 0
    valid_contacts: int = 0
    last_signal_at: str | None = None
    updated_at: str | None = None

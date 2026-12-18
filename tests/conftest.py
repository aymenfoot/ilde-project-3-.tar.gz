from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
import pytest_asyncio

from ilde.config import Policies, Settings, load_policies
from ilde.models import CaptureEvent, ExtractedDocument, SignalAnalysis
from ilde.storage import Repository
from ilde.utils import to_iso, utcnow

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="session")
def policies() -> Policies:
    return load_policies(ROOT / "policies")


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return Settings(
        mode="local",
        database_url=f"sqlite+aiosqlite:///{tmp_path}/ilde_test.db",
        bus_mode="memory",
        ai_enabled=False,
        opensearch_url="",
        searxng_url="",
        tika_url="",
        rsshub_url="",
        llm_base_url="",
        reranker_base_url="",
        crawl_user_agent="ILDE-Test/1.0",
    )


@pytest_asyncio.fixture
async def repo(settings: Settings):
    r = Repository(settings.database_url)
    await r.create_all()
    yield r
    await r.close()


def make_doc(
    text: str,
    *,
    title: str = "",
    source_url: str = "https://cafe-x.us/news/1",
    published_at: datetime | None = None,
    author: dict[str, Any] | None = None,
    event_id: str = "evt_1",
    language: str | None = None,
) -> ExtractedDocument:
    dt = published_at or utcnow() - timedelta(hours=2)
    return ExtractedDocument(
        document_id="doc_" + event_id,
        event_id=event_id,
        source_url=source_url,
        title=title,
        text=text,
        author=author or {},
        published_at=to_iso(dt),
        captured_at=to_iso(utcnow()),
        language=language,
        extractor="plain",
        extractor_chain=["plain"],
    )


def make_opportunity_context(**overrides: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "origin_id": "org_cafex",
        "origin_domain": "cafe-x.us",
        "source_url": "https://cafe-x.us/news/1",
        "site_owned": True,
        "instance_kind": "business",
        "business_name": "Cafe X",
        "structured": {"organization_type": ["LocalBusiness"], "name": "Cafe X", "country_code": "US"},
        "country_code": "US",
        "market": "US",
        "contacts": [
            {
                "type": "public_email",
                "value": "hello@cafe-x.us",
                "source_url": "https://cafe-x.us/contact",
                "verified": True,
                "label": "mailto link on page",
            }
        ],
        "contacts_public": True,
    }
    base.update(overrides)
    return base


def make_signal(text: str, *, status: str = "needs_review", service_scores: dict[str, float] | None = None, llm_verdict: dict[str, Any] | None = None, rerank_score: float | None = None, language: str = "en", negated: bool = False) -> SignalAnalysis:
    return SignalAnalysis(
        signal_id="sig_test",
        event_id="evt_1",
        language=language,
        keywords=["website"] if service_scores is None else list(service_scores),
        service_scores=service_scores or {"web_ecommerce": 0.7, "ai_agents": 0.0, "business_automation": 0.0},
        prescreen_pass=status != "rejected",
        prescreen_score=0.7,
        negated=negated,
        rerank_score=rerank_score,
        llm_verdict=llm_verdict,
        tier_reached="qwen4_35b_a3b" if llm_verdict else "flashtext",
        tier_trace=["lingua", "flashtext"],
        status=status,
    )


class MockTransportFactory:
    """Helper to build httpx clients backed by a request handler."""

    @staticmethod
    def client(handler) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.MockTransport(handler), follow_redirects=True)

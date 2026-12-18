from datetime import timedelta

import pytest

from conftest import make_doc, make_opportunity_context, make_signal
from ilde.config import Settings
from ilde.intelligence import (
    IntelligencePipeline,
    KeywordMatcher,
    LanguageDetector,
    LLMAnalyzer,
    QualificationEngine,
    Reranker,
    quote_in_text,
)
from ilde.utils import to_iso, utcnow


def test_language_detector_and_keyword_matcher(policies):
    det = LanguageDetector()
    assert det.detect("Wir brauchen eine neue Webseite für unser Restaurant in Berlin und suchen jemanden.") == "de"
    assert det.detect("We need a new website for our restaurant in Boston, can anyone recommend a developer?") == "en"
    assert det.detect("x") is None

    matcher = KeywordMatcher(policies.service_keys_by_id())
    found = matcher.match("Our restaurant needs a new website and an online booking system, maybe a chatbot.")
    assert "web_ecommerce" in found and any("website" in w for w in found["web_ecommerce"])
    assert "business_automation" in found
    assert "ai_agents" in found


@pytest.mark.asyncio
async def test_tiered_intelligence_prescreen_and_negation(policies):
    pipeline = IntelligencePipeline(policies, Settings(ai_enabled=False))
    doc = make_doc("We need a new website for our restaurant in Boston. Can anyone recommend a developer? We also want online booking.")
    signal = await pipeline.analyze(doc)
    assert signal.prescreen_pass is True
    assert signal.status == "needs_review"  # no local AI server configured
    assert signal.tier_reached == "flashtext"
    assert signal.service_scores["web_ecommerce"] > 0
    assert "qwen4_35b_a3b:unavailable" in signal.tier_trace

    negated = make_doc("I don't need a website, just curious about prices.", event_id="e2")
    signal2 = await pipeline.analyze(negated)
    assert signal2.prescreen_pass is False and signal2.status == "rejected" and signal2.negated is True

    unrelated = make_doc("Beautiful sunset photos from our trip to Italy.", event_id="e3")
    signal3 = await pipeline.analyze(unrelated)
    assert signal3.status == "rejected" and signal3.prescreen_pass is False


class FakeReranker:
    available = True

    def __init__(self, score):
        self.score = score

    async def score_single(self, query, document):
        return self.score


class FakeLLM:
    available = True

    def __init__(self, verdict):
        self.verdict = verdict
        self.calls = 0

    async def analyze(self, *, text, metadata, services):
        self.calls += 1
        return dict(self.verdict)


@pytest.mark.asyncio
async def test_reranker_rejects_low_score_and_llm_quote_verified(policies):
    doc = make_doc("We need a new website for our cafe in Boston. Our customers cannot book a table online and our site is broken.")
    low = IntelligencePipeline(policies, Settings(ai_enabled=True), reranker=FakeReranker(0.05), llm=FakeLLM({}))
    sig_low = await low.analyze(doc)
    assert sig_low.status == "rejected" and sig_low.tier_reached == "qwen3_reranker_8b"
    assert sig_low.rerank_score == 0.05

    good_verdict = {
        "is_owner": True, "is_real_need": True, "owner_name": "Maria Lopez", "business_name": "Cafe X",
        "business_type": "restaurant", "country_code": "US", "language": "en", "service_id": "web_ecommerce",
        "need_summary": "Cafe owner needs a new website with online booking.",
        "evidence_quote": "We need a new website for our cafe in Boston.",
        "relation_evidence": "Owner says 'our cafe'", "confidence": 0.9, "gaps": [],
        "contacts": [{"type": "public_email", "value": "hello@cafe-x.us"}],
    }
    llm = FakeLLM(good_verdict)
    high = IntelligencePipeline(policies, Settings(ai_enabled=True), reranker=FakeReranker(0.92), llm=llm)
    sig = await high.analyze(doc)
    assert llm.calls == 1
    assert sig.status == "candidate" and sig.tier_reached == "qwen4_35b_a3b"
    assert sig.llm_verdict["quote_verified"] is True
    assert "qwen3_reranker_8b" in sig.tier_trace and "qwen4_35b_a3b" in sig.tier_trace

    # Hallucinated quote must not be accepted.
    bad_verdict = {**good_verdict, "evidence_quote": "I want to pay 5000 dollars for a new website today."}
    bad_llm = FakeLLM(bad_verdict)
    p3 = IntelligencePipeline(policies, Settings(ai_enabled=True), reranker=FakeReranker(0.9), llm=bad_llm)
    sig_bad = await p3.analyze(doc)
    assert sig_bad.llm_verdict["quote_verified"] is False
    assert sig_bad.llm_verdict["evidence_quote"] is None
    assert sig_bad.status != "candidate"

    # False service id from LLM is dropped.
    bad_sid = {**good_verdict, "service_id": "seo_services"}
    sig_sid = await IntelligencePipeline(policies, Settings(ai_enabled=True), reranker=FakeReranker(0.9), llm=FakeLLM(bad_sid)).analyze(doc)
    assert sig_sid.llm_verdict["service_id"] is None


def test_quote_verification():
    text = "We need a new website for our cafe in Boston. Contact us."
    assert quote_in_text("We need a new website for our cafe", text)
    assert not quote_in_text("We need a new website for our hotel in Paris", text)
    assert not quote_in_text("", text)


def test_qualification_qualified_case(policies):
    engine = QualificationEngine(policies)
    text = "We need a new website for our restaurant in Boston. Our old site is broken and customers cannot book a table online. Contact us at hello@cafe-x.us."
    doc = make_doc(text, published_at=utcnow() - timedelta(hours=3))
    sig = make_signal(text)
    result = engine.qualify(doc, sig, make_opportunity_context())
    assert result.accepted and result.status == "qualified", result
    opp = result.opportunity
    assert opp.service_id == "web_ecommerce"
    assert opp.country_code == "US" and opp.language == "en"
    assert opp.evidence_quote and opp.evidence_quote in text
    assert opp.source_url == "https://cafe-x.us/news/1"
    assert opp.published_at and opp.discovered_at
    assert opp.contacts and opp.contacts[0]["source_url"] == "https://cafe-x.us/contact"
    assert opp.quality_score >= policies.thresholds["qualified_min_quality"]
    assert opp.confidence >= policies.thresholds["qualified_min_confidence"]
    assert "explicit_need_evidence" in opp.reasons
    assert "ai_verdict_supported_by_quote" not in opp.reasons  # no LLM used, deterministic evidence only
    assert "quote_verified_in_source" in opp.reasons


def test_qualification_rejections(policies):
    engine = QualificationEngine(policies)
    base_ctx = make_opportunity_context()

    # 1. Job / hiring
    job_text = "We are hiring a web developer for our restaurant in Boston. Full-time position, send your resume."
    r = engine.qualify(make_doc(job_text, event_id="job"), make_signal(job_text), base_ctx)
    assert not r.accepted and r.status == "rejected" and r.rejection_reason.startswith("excluded:")

    # 2. Freelance marketplace source (hard exclusion even with perfect text)
    good_text = "We need a new website for our restaurant in Boston. Contact us today."
    r = engine.qualify(make_doc(good_text, event_id="mk", source_url="https://www.upwork.com/jobs/123"), make_signal(good_text), {**base_ctx, "source_url": "https://www.upwork.com/jobs/123"})
    assert not r.accepted and r.rejection_reason == "excluded_source"

    # 3. Excluded market
    r = engine.qualify(make_doc(good_text, event_id="sa"), make_signal(good_text), {**base_ctx, "country_code": "SA", "market": "SA", "structured": {}})
    assert not r.accepted and r.rejection_reason == "excluded_market"

    # 4. Stale signal
    old = make_doc(good_text, event_id="old", published_at=utcnow() - timedelta(days=90))
    r = engine.qualify(old, make_signal(good_text), base_ctx)
    assert not r.accepted and r.rejection_reason == "stale_signal"

    # 5. Negated request
    neg_text = "We don't need a website, we are not looking for a developer."
    r = engine.qualify(make_doc(neg_text, event_id="neg"), make_signal(neg_text, negated=True), base_ctx)
    assert not r.accepted and r.rejection_reason == "negated"

    # 6. Service not allowed
    r = engine.qualify(make_doc(good_text, event_id="svc"), make_signal(good_text, service_scores={"seo": 1.0}), base_ctx)
    assert not r.accepted and r.rejection_reason == "service_not_allowed"

    # 7. Signal rejected without LLM
    r = engine.qualify(make_doc(good_text, event_id="sig"), make_signal(good_text, status="rejected"), base_ctx)
    assert not r.accepted and r.rejection_reason


def test_qualification_needs_review_cases(policies):
    engine = QualificationEngine(policies)
    good_text = "We need a new website for our restaurant in Boston. Contact us today."
    base_ctx = make_opportunity_context()

    # Unknown market on a .com with no country evidence → needs_review
    ctx_unknown = {**base_ctx, "origin_domain": "cafe-x.com", "source_url": "https://cafe-x.com/news", "country_code": None, "market": None, "structured": {"organization_type": ["LocalBusiness"], "name": "Cafe X"}}
    r = engine.qualify(make_doc(good_text, source_url="https://cafe-x.com/news"), make_signal(good_text), ctx_unknown)
    assert r.status == "needs_review" and "market_unconfirmed" in r.gaps

    # No published date → needs_review
    doc = make_doc(good_text, event_id="nodate")
    doc.published_at = None
    r = engine.qualify(doc, make_signal(good_text), base_ctx)
    assert r.status == "needs_review" and "published_at_missing" in r.gaps

    # Keyword only, no explicit request → needs_review
    kw_only = "Our restaurant menu features a website and online store branding for customers."
    r = engine.qualify(make_doc(kw_only, event_id="kw"), make_signal(kw_only), base_ctx)
    assert r.status == "needs_review" and "need_not_explicit" in r.gaps

    # Community author without owner evidence → needs_review
    forum_text = "We need a new website for our restaurant in Boston. Any recommendation?"
    forum_ctx = {**base_ctx, "origin_domain": "forum.de", "source_url": "https://forum.de/t/123", "site_owned": False, "business_name": None, "structured": {}, "country_code": "DE", "market": "DE"}
    doc_forum = make_doc(forum_text, source_url="https://forum.de/t/123", author={"handle": "max", "display_name": "Max"})
    r = engine.qualify(doc_forum, make_signal(forum_text, language="en"), forum_ctx)
    assert r.status == "needs_review" and "owner_relationship_unconfirmed" in r.gaps


def test_qualification_llm_quote_must_be_verified(policies):
    engine = QualificationEngine(policies)
    text = "We need a new website for our restaurant in Boston. Contact us today."
    doc = make_doc(text, event_id="llm_bad")
    fabricated = "We want to spend $10,000 on a new website immediately."
    verdict = {"is_owner": True, "is_real_need": True, "service_id": "web_ecommerce", "evidence_quote": fabricated, "quote_verified": False, "confidence": 0.9, "country_code": "US", "business_name": "Cafe X", "need_summary": "needs website"}
    sig = make_signal(text, status="needs_review", llm_verdict=verdict)
    r = engine.qualify(doc, sig, make_opportunity_context())
    # The AI quote is never used. If an opportunity is produced, its quote comes from the source text.
    if r.accepted and r.opportunity:
        assert r.opportunity.evidence_quote != fabricated
        assert r.opportunity.evidence_quote in text
        assert r.opportunity.owner_name is None  # unverified AI identity is not carried over
    else:
        assert r.status == "rejected"


def test_qualification_llm_verified_quote_and_contacts(policies):
    engine = QualificationEngine(policies)
    text = "I'm Maria Lopez, owner of Cafe X in Boston. We need a new website for our restaurant. Email hello@cafe-x.us. Our old site is broken."
    doc = make_doc(text, event_id="llm_ok")
    verdict = {
        "is_owner": True, "is_real_need": True, "owner_name": "Maria Lopez", "business_name": "Cafe X",
        "business_type": "restaurant", "country_code": "US", "language": "en", "service_id": "web_ecommerce",
        "need_summary": "Restaurant owner needs a new website.", "evidence_quote": "We need a new website for our restaurant.",
        "relation_evidence": "Owner says our restaurant", "confidence": 0.92, "gaps": [], "quote_verified": True,
        "contacts": [{"type": "public_email", "value": "hello@cafe-x.us"}, {"type": "public_email", "value": "invented@cafe-x.us"}],
    }
    sig = make_signal(text, status="candidate", llm_verdict=verdict, service_scores={"web_ecommerce": 0.8, "ai_agents": 0.0, "business_automation": 0.0})
    r = engine.qualify(doc, sig, make_opportunity_context())
    assert r.accepted and r.opportunity is not None
    opp = r.opportunity
    assert opp.owner_name == "Maria Lopez" and opp.business_name == "Cafe X"
    assert opp.evidence_quote == "We need a new website for our restaurant."
    assert any(c["value"] == "hello@cafe-x.us" for c in opp.contacts)
    assert all(c["value"] != "invented@cafe-x.us" for c in opp.contacts)  # not in text → dropped
    assert "ai_verdict_supported_by_quote" in opp.reasons

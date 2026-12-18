"""Deterministic, evidence-based qualification gate.

The gate never invents data and never lets AI override a hard exclusion.
A record is "qualified" only when: service is one of the allowed services, source is not
excluded, market is confirmed and allowed, source is recent, an owner/business
identity is evidenced, the need is explicit, and the quote exists in the source.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from ..config import Policies
from ..models import Contact, ExtractedDocument, Opportunity, SignalAnalysis
from ..scope import (
    detect_country,
    is_excluded_country,
    is_excluded_domain,
    is_language_allowed,
    is_market_allowed,
)
from ..utils import age_days, normalize_text, parse_dt, stable_id, to_iso, truncate, utcnow
from .intent import IntentMatcher, normalize_for_quote_check, quote_in_text

log = logging.getLogger("ilde.qualification")

_SELF_ID_PATTERNS = (
    "i own", "i run", "i manage", "we run", "we own", "our restaurant", "our cafe", "our shop", "our store",
    "our business", "my restaurant", "my cafe", "my shop", "my store", "my business", "my company", "my website",
    "mein restaurant", "mein laden", "mein geschäft", "unser restaurant", "unser laden", "notre restaurant",
    "notre boutique", "mijn restaurant", "mijn winkel", "mi restaurante", "mi tienda", "mi negocio",
    "il mio ristorante", "il mio negozio", "la mia azienda",
)

_BIZ_TYPES = {
    "restaurant": "restaurant", "cafe": "cafe", "café": "cafe", "hotel": "hotel", "shop": "retail shop",
    "store": "retail store", "salon": "salon", "studio": "studio", "clinic": "clinic", "agency": "agency",
    "rental": "rental", "real estate": "real estate", "bakery": "bakery", "bar": "bar",
    "restaurante": "restaurant", "ristorante": "restaurant", "geschäft": "shop", "laden": "shop",
    "winkel": "shop", "tienda": "shop", "negozio": "shop", "boutique": "shop", "magasin": "shop",
    "hotel": "hotel", "gîte": "holiday rental", "ferienwohnung": "holiday rental",
}


@dataclass
class QualificationResult:
    accepted: bool
    status: str  # qualified, needs_review, rejected
    opportunity: Opportunity | None = None
    reasons: list[str] = field(default_factory=list)
    gaps: list[str] = field(default_factory=list)
    rejection_reason: str | None = None
    scores: dict[str, float] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "accepted": self.accepted,
            "status": self.status,
            "rejection_reason": self.rejection_reason,
            "reasons": self.reasons,
            "gaps": self.gaps,
            "scores": self.scores,
            "opportunity": self.opportunity.to_dict() if self.opportunity else None,
        }


def _get(obj: Any, name: str, default: Any = None) -> Any:
    if isinstance(obj, dict):
        return obj.get(name, default)
    return getattr(obj, name, default)


def _clamp(value: float, low: float = 0.0, high: float = 1.0) -> float:
    return max(low, min(high, float(value)))


class QualificationEngine:
    def __init__(self, policies: Policies):
        self.policies = policies
        self.intent = IntentMatcher(policies)
        self.thresholds = policies.thresholds
        self.weights = (policies.scoring.get("weights") or {})
        self.max_age_days = int(policies.freshness.get("max_age_days", 30))
        self.ideal_hours = float(policies.freshness.get("ideal_hours", 24))

    def qualify(
        self,
        doc: ExtractedDocument | dict[str, Any],
        signal: SignalAnalysis | dict[str, Any],
        context: dict[str, Any] | None = None,
        *,
        now: datetime | None = None,
    ) -> QualificationResult:
        now = now or utcnow()
        context = context or {}
        text = str(_get(doc, "text", "") or "")
        title = str(_get(doc, "title", "") or "")
        full_text = f"{title}\n{text}".strip() if title and title not in text[:200] else text
        source_url = str(_get(doc, "source_url", "") or context.get("source_url") or "")
        origin_domain = str(context.get("origin_domain") or "")
        event_id = str(_get(doc, "event_id", "") or "")
        doc_id = str(_get(doc, "document_id", "") or event_id)
        signal_status = str(_get(signal, "status", "needs_review"))
        llm = _get(signal, "llm_verdict", None) or None
        quote_verified = bool((llm or {}).get("quote_verified"))
        reasons: list[str] = []
        gaps: list[str] = []
        blocking_gaps: list[str] = []

        def reject(reason: str) -> QualificationResult:
            return QualificationResult(accepted=False, status="rejected", rejection_reason=reason, reasons=[reason])

        # ── Gate 0: signal state ─────────────────────────────
        if signal_status == "rejected":
            tier = str(_get(signal, "tier_reached", "") or "unknown")
            if llm and llm.get("is_real_need") is False:
                return reject("llm_not_a_real_need")
            if llm and llm.get("is_real_need") is True and not llm.get("quote_verified"):
                return reject("llm_quote_not_verified")
            if _get(signal, "negated", False):
                return reject("negated")
            if _get(signal, "rerank_score", None) is not None and float(_get(signal, "rerank_score")) < float(self.thresholds.get("rerank_min_score", 0.35)):
                return reject("low_rerank_score")
            if not _get(signal, "prescreen_pass", False):
                return reject("no_service_keywords")
            return reject(f"signal_rejected:{tier}")

        # ── Gate 1: only the services declared in services.yaml ──
        service_id = None
        if llm and quote_verified and llm.get("service_id"):
            service_id = str(llm["service_id"])
        if not service_id:
            scores = _get(signal, "service_scores", {}) or {}
            if scores:
                service_id = max(scores, key=scores.get)
        if not service_id or service_id not in self.policies.service_ids:
            return reject("service_not_allowed")
        service = self.policies.service_by_id(service_id) or {}

        # ── Gate 2: excluded sources ─────────────────────────
        if not source_url:
            return reject("missing_source_url")
        if is_excluded_domain(source_url, self.policies) or (origin_domain and is_excluded_domain(origin_domain, self.policies)):
            return reject("excluded_source")

        # ── Gate 3: language policy ──────────────────────────
        lang = (_get(signal, "language", None) or _get(doc, "language", None) or (llm or {}).get("language"))
        if isinstance(lang, str):
            lang = lang.split("-")[0].lower()
        if lang and lang in self.policies.excluded_languages:
            return reject("excluded_language")
        if lang and lang not in self.policies.allowed_languages:
            gaps.append("language_not_in_policy")
            blocking_gaps.append("language_not_in_policy")
        if not lang:
            reasons.append("language_unknown")

        # ── Gate 4: strict exclusions (hard) ─────────────────
        haystack = f"{title}\n{text}"
        hit = self.intent.exclusion_hit(haystack)
        if hit:
            return reject(f"excluded:{hit[0]}")

        # ── Gate 5: negation ─────────────────────────────────
        if self.intent.is_negated(haystack):
            return reject("negated")

        # ── Gate 6: freshness ────────────────────────────────
        published_at = _get(doc, "published_at", None)
        age_d = age_days(published_at, now)
        recency_score = 0.0
        if age_d is None:
            gaps.append("published_at_missing")
            blocking_gaps.append("published_at_missing")
        elif age_d > self.max_age_days:
            return reject("stale_signal")
        elif age_d < -1:
            gaps.append("published_at_in_future")
            blocking_gaps.append("published_at_in_future")
        else:
            age_h = max(0.0, age_d * 24.0)
            if age_h <= self.ideal_hours:
                recency_score = 1.0
            else:
                span = max(1.0, self.max_age_days * 24.0 - self.ideal_hours)
                recency_score = _clamp(1.0 - 0.6 * ((age_h - self.ideal_hours) / span), 0.4, 1.0)
            reasons.append(f"published_within_{self.max_age_days}d")

        # ── Gate 7: market confirmation ──────────────────────
        context_country = context.get("country_code") or context.get("market")
        llm_country = (llm or {}).get("country_code") if llm else None
        country = context_country or None
        if not country and llm_country:
            candidate = str(llm_country).upper()[:2]
            # Accept AI country only when the same country is evidenced by TLD/JSON-LD/text detection.
            detected = detect_country(None, full_text)
            if detected == candidate:
                country = candidate
        if not country and origin_domain:
            country = detect_country(origin_domain, full_text) or context.get("market")
        country = str(country).upper() if country else None
        if country and is_excluded_country(country, self.policies):
            return reject("excluded_market")
        market_ok = bool(country) and is_market_allowed(country, self.policies)
        if not market_ok:
            gaps.append("market_unconfirmed")
            blocking_gaps.append("market_unconfirmed")
        else:
            reasons.append(f"market_confirmed:{country}")

        # ── Gate 8: owner / business identity ────────────────
        author = _get(doc, "author", {}) or {}
        author_handle = str(author.get("handle") or "") if isinstance(author, dict) else ""
        author_name = str(author.get("display_name") or "") if isinstance(author, dict) else ""
        author_profile = str(author.get("profile_url") or "") if isinstance(author, dict) else ""
        site_owned = bool(context.get("site_owned", False))
        structured = context.get("structured") or {}
        ctx_business = context.get("business_name") or None
        llm_business = (llm or {}).get("business_name") if llm and quote_verified else None
        if llm_business and normalize_for_quote_check(str(llm_business)) not in normalize_for_quote_check(full_text):
            llm_business = None  # AI name must appear in the source text
        business_name = ctx_business or llm_business or None
        llm_owner = (llm or {}).get("owner_name") if llm and quote_verified else None
        if llm_owner and normalize_for_quote_check(str(llm_owner)) not in normalize_for_quote_check(f"{full_text} {author_name}"):
            llm_owner = None
        owner_name = llm_owner or (author_name or None)
        self_identified = any(p in haystack.lower() for p in _SELF_ID_PATTERNS)
        has_org = bool(structured.get("organization_type") or structured.get("name"))

        relation = ""
        llm_owner_ok = bool(llm and quote_verified and llm.get("is_owner") is True)
        if site_owned and (business_name or has_org or title):
            identity_score = 1.0 if (business_name or has_org) else 0.7
            relation = f"Owner-published website {origin_domain or source_url} ({business_name or truncate(title, 80) or 'business site'})"
            if not business_name and not has_org:
                relation += "; business name not explicitly published"
        elif not site_owned and business_name and (self_identified or llm_owner_ok):
            # Community post where the author explicitly ties themselves to a named business.
            identity_score = 0.8 if self_identified else 0.65
            relation = "Author states ownership/operation of the business in the source text"
            if author_handle or author_name:
                relation += f" (author: {author_name or author_handle})"
        elif author_handle or author_name or self_identified:
            identity_score = 0.6 if self_identified else 0.4
            gaps.append("owner_relationship_unconfirmed")
            blocking_gaps.append("owner_relationship_unconfirmed")
            relation = f"Public author account {author_name or author_handle or 'unknown'} on {origin_domain or 'source'}"
        else:
            identity_score = 0.0
            gaps.append("owner_identity_missing")
            blocking_gaps.append("owner_identity_missing")
        if not business_name and not site_owned:
            gaps.append("business_identity_unconfirmed")
        business_type = None
        if llm and quote_verified and llm.get("business_type"):
            business_type = str(llm["business_type"])
        if not business_type:
            lowered = full_text.lower()
            for word, mapped in _BIZ_TYPES.items():
                if word in lowered and (site_owned or self_identified):
                    business_type = mapped
                    break

        # ── Gate 9: need evidence + quote ────────────────────
        intent_matches = self.intent.matches(full_text, lang)
        explicit_intent = bool(intent_matches)
        keywords_hit = list(_get(signal, "keywords", []) or [])
        quote = ""
        source_for_quote = quote_verified and llm and llm.get("evidence_quote")
        if source_for_quote:
            quote = str(llm["evidence_quote"])
        elif intent_matches:
            best = max(intent_matches, key=lambda m: (m.end() - m.start()))
            quote = self.intent.extract_quote(full_text, best)
        if not quote:
            quote = self.intent.fallback_quote(full_text, keywords_hit)
        quote_ok = bool(quote) and quote_in_text(quote, full_text) and len(normalize_text(quote)) >= int((self.policies.qualification.get("evidence") or {}).get("quote_min_chars", 12))
        if not quote_ok:
            gaps.append("no_verifiable_quote")
            blocking_gaps.append("no_verifiable_quote")
            if source_for_quote:
                return reject("llm_quote_not_verified")
        need_explicit = explicit_intent or bool(llm and quote_verified and llm.get("is_real_need") is True)
        if not need_explicit:
            gaps.append("need_not_explicit")
            blocking_gaps.append("need_not_explicit")
        else:
            reasons.append("explicit_need_evidence")

        # ── Gate 10: contacts (only what was published) ──────
        contacts: list[Contact] = []
        seen_contacts: set[tuple[str, str]] = set()
        for raw in context.get("contacts") or []:
            c = Contact(
                type=str(raw.get("type") or ""),
                value=str(raw.get("value") or "").strip(),
                source_url=str(raw.get("source_url") or ""),
                verified=bool(raw.get("verified", False)),
                label=str(raw.get("label") or ""),
            )
            if not c.type or not c.value or not c.source_url:
                continue
            key = (c.type, c.value.lower())
            if key in seen_contacts:
                continue
            seen_contacts.add(key)
            contacts.append(c)
        # AI-suggested contacts are accepted only when written literally in the source text.
        if llm and quote_verified:
            for raw in llm.get("contacts") or []:
                if not isinstance(raw, dict):
                    continue
                ctype, cvalue = str(raw.get("type") or ""), str(raw.get("value") or "").strip()
                if ctype not in ("public_email", "business_phone") or not cvalue:
                    continue
                if normalize_for_quote_check(cvalue) not in normalize_for_quote_check(full_text):
                    continue
                if (ctype, cvalue.lower()) in seen_contacts:
                    continue
                seen_contacts.add((ctype, cvalue.lower()))
                contacts.append(Contact(type=ctype, value=cvalue, source_url=source_url, verified=False, label="written in source text"))
        contact_dicts = [c.to_dict() for c in contacts]
        verified_contacts = [c for c in contacts if c.verified and c.source_url]
        if verified_contacts:
            contact_score = 1.0 if any(c.type in ("public_email", "business_phone", "contact_form") for c in verified_contacts) else 0.8
        elif contacts:
            contact_score = 0.5
        else:
            contact_score = 0.0
            gaps.append("no_public_contact")
            reasons.append("contact_route_missing")

        # ── Evidence verification (quote must exist in source) ─
        if quote and not quote_in_text(quote, full_text):
            return reject("quote_not_in_source")

        # ── Scoring ──────────────────────────────────────────
        service_scores = _get(signal, "service_scores", {}) or {}
        rerank_score = _get(signal, "rerank_score", None)
        embedding_score = _get(signal, "embedding_score", None)
        service_fit = _clamp(max(float(service_scores.get(service_id, 0.0) or 0.0), float(rerank_score or 0.0), float(embedding_score or 0.0) * 0.8, 0.3))
        explicit_need_score = 1.0 if need_explicit else 0.55
        evidence_strength = min(1.0, len(normalize_text(quote)) / 120.0) if quote_ok else 0.2
        source_quality = 0.8 if site_owned else 0.55

        components = {
            "explicit_need": explicit_need_score,
            "owner_identity": identity_score,
            "recency": recency_score,
            "contact_route": contact_score,
            "service_fit": service_fit if service_fit > 0 else 0.3,
            "source_quality": source_quality,
            "evidence_strength": evidence_strength,
        }
        quality = sum(float(self.weights.get(k, 0.0)) * v for k, v in components.items())
        # If weights are missing or do not sum to 1, normalise.
        wsum = sum(float(self.weights.get(k, 0.0)) for k in components) or 1.0
        quality = _clamp(quality / wsum)

        verdict_conf = float((llm or {}).get("confidence") or 0.0) if llm and quote_verified else None
        if verdict_conf is not None:
            confidence = _clamp(0.6 * quality + 0.4 * verdict_conf)
        else:
            confidence = _clamp(quality * (0.95 if rerank_score is None else 0.85 + 0.15 * float(rerank_score)))
        quality = round(quality, 4)
        confidence = round(confidence, 4)

        # ── Decision ─────────────────────────────────────────
        gaps = list(dict.fromkeys(gaps + blocking_gaps))
        min_quality = float(self.thresholds.get("qualified_min_quality", 0.55))
        min_conf = float(self.thresholds.get("qualified_min_confidence", 0.65))
        status = "qualified"
        if blocking_gaps:
            status = "needs_review"
        elif quality < min_quality:
            status = "needs_review"
            gaps.append("below_quality_threshold")
            reasons.append(f"quality_below_{min_quality}")
        elif confidence < min_conf:
            status = "needs_review"
            gaps.append("below_confidence_threshold")
            reasons.append(f"confidence_below_{min_conf}")
        if status == "qualified":
            reasons.extend(["service_allowed:" + service_id, "source_not_excluded", "quote_verified_in_source"])
            if market_ok:
                pass
            if verified_contacts:
                reasons.append("public_contact_verified")
            if llm and quote_verified:
                reasons.append("ai_verdict_supported_by_quote")
        gaps = list(dict.fromkeys(gaps))

        # ── Build the opportunity record ─────────────────────
        need_summary = ""
        if llm and quote_verified and llm.get("need_summary"):
            need_summary = str(llm["need_summary"])[:500]
        if not need_summary:
            need_summary = truncate(quote, 300) if quote else truncate(full_text, 300)

        published_dt = parse_dt(published_at)
        discovered_at = _get(doc, "captured_at", None) or to_iso(now)
        opp = Opportunity(
            id=stable_id("opp", doc_id, service_id),
            capture_id=doc_id,
            origin_id=str(context.get("origin_id") or ""),
            owner_name=owner_name if (self_identified or site_owned or (llm and quote_verified and llm.get("is_owner") is True)) else None,
            business_name=business_name,
            business_type=business_type,
            country_code=country if market_ok else None,
            language=lang,
            need_summary=need_summary,
            service_id=service_id,
            evidence_quote=quote if quote_ok else "",
            source_url=source_url,
            published_at=to_iso(published_dt) if published_dt else None,
            discovered_at=discovered_at,
            relation_evidence=relation,
            contacts=contact_dicts,
            quality_score=quality,
            confidence=confidence,
            reasons=list(dict.fromkeys(reasons)),
            gaps=gaps,
            status=status,
            metadata={
                "service_name": service.get("name", service_id),
                "scores": {k: round(float(v), 4) for k, v in components.items()},
                "age_days": round(age_d, 4) if age_d is not None else None,
                "llm_used": bool(llm and quote_verified),
                "tier_reached": _get(signal, "tier_reached", "none"),
                "signal_status": signal_status,
                "origin_domain": origin_domain or None,
            },
        )
        return QualificationResult(accepted=True, status=status, opportunity=opp, reasons=opp.reasons, gaps=gaps, scores=opp.metadata["scores"])

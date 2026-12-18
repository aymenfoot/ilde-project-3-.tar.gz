"""Tiered content intelligence: lingua → flashtext → fastembed → reranker → LLM.

Cheap deterministic tiers always run. Expensive local models run only for items
that pass earlier gates. Missing optional tools degrade gracefully and never
block the pipeline; decisions stay explainable through tier_trace.
"""

from __future__ import annotations

import logging
from typing import Any

from ..config import Policies, Settings
from ..models import ExtractedDocument, SignalAnalysis
from ..utils import stable_id
from .embeddings import Embedder, NullEmbedder, cosine
from .intent import IntentMatcher, quote_in_text
from .keyword_filter import KeywordMatcher
from .language import LanguageDetector
from .llm import LLMAnalyzer
from .reranker import Reranker

log = logging.getLogger("ilde.intelligence")


def _get(obj: Any, name: str, default: Any = None) -> Any:
    if isinstance(obj, dict):
        return obj.get(name, default)
    return getattr(obj, name, default)


class IntelligencePipeline:
    def __init__(
        self,
        policies: Policies,
        settings: Settings | None = None,
        *,
        http_client: Any = None,
        detector: LanguageDetector | None = None,
        matcher: KeywordMatcher | None = None,
        intent: IntentMatcher | None = None,
        embedder: Embedder | None = None,
        reranker: Reranker | None = None,
        llm: LLMAnalyzer | None = None,
    ):
        self.policies = policies
        self.settings = settings
        self.thresholds = policies.thresholds
        self.ai = policies.ai_config
        self.detector = detector or LanguageDetector()
        self.matcher = matcher or KeywordMatcher(policies.service_keys_by_id())
        self.intent = intent or IntentMatcher(policies)
        self.embedder = embedder or NullEmbedder()
        self.reranker = reranker
        self.llm = llm
        if settings is not None and settings.ai_enabled:
            if self.reranker is None and settings.reranker_base_url:
                self.reranker = Reranker(
                    settings.reranker_base_url, settings.reranker_model,
                    request_path=(self.ai.get("reranker", {}) or {}).get("request_path", "/v1/rerank"),
                    client=http_client,
                )
            if self.llm is None and settings.llm_base_url:
                self.llm = LLMAnalyzer(
                    settings.llm_base_url, settings.llm_model,
                    api_key=settings.llm_api_key,
                    request_path=(self.ai.get("llm", {}) or {}).get("request_path", "/v1/chat/completions"),
                    client=http_client,
                )
        elif settings is not None and not settings.ai_enabled:
            self.reranker = None
            self.llm = None
        self._service_vectors: dict[str, list[float]] | None = None

    def _ensure_service_vectors(self) -> None:
        if self._service_vectors is not None or not self.embedder.available:
            return
        services = self.policies.service_list
        texts = [f"{s.get('name', '')}. {s.get('description', '')}" for s in services]
        vectors = self.embedder.embed(texts)
        self._service_vectors = {str(s["id"]): v for s, v in zip(services, vectors)} if vectors else {}

    async def analyze(self, doc: ExtractedDocument | dict[str, Any]) -> SignalAnalysis:
        text = str(_get(doc, "text", "") or "")
        title = str(_get(doc, "title", "") or "")
        event_id = str(_get(doc, "event_id", "") or "")
        full_text = f"{title}\n{text}".strip() if title and title not in text[:200] else text
        trace: list[str] = []
        signal = SignalAnalysis(signal_id=stable_id("sig", event_id), event_id=event_id)

        # ── Tier 1a: language (Lingua) ───────────────────────
        lang = self.detector.detect(full_text[:4000]) or _get(doc, "language")
        if isinstance(lang, str):
            lang = lang.split("-")[0].lower()
        signal.language = lang
        trace.append("lingua")

        # ── Tier 1b: FlashText keyword + intent prescreen ────
        matches = self.matcher.match(full_text)
        keyword_hits = sum(len(v) for v in matches.values())
        all_keywords = sorted({k for words in matches.values() for k in words})
        signal.keywords = all_keywords
        intent_matches = self.intent.matches(full_text, lang)
        has_intent = bool(intent_matches)
        min_hits = int(self.thresholds.get("prescreen_min_keyword_hits", 1))

        service_scores: dict[str, float] = {}
        for sid in self.policies.service_ids:
            n = len(matches.get(sid, []))
            score = 0.0
            if n:
                score = min(0.9, 0.4 + 0.15 * n + (0.2 if has_intent else 0.0))
            service_scores[sid] = round(score, 3)
        signal.service_scores = service_scores
        negated = self.intent.is_negated(full_text)
        signal.negated = negated
        trace.append("flashtext")

        if keyword_hits == 0:
            signal.prescreen_pass = False
            signal.prescreen_score = 0.0
            signal.tier_reached = "flashtext"
            signal.tier_trace = trace
            signal.status = "rejected"
            return signal
        if negated:
            signal.prescreen_pass = False
            signal.prescreen_score = 0.0
            signal.tier_reached = "flashtext"
            signal.tier_trace = trace
            signal.status = "rejected"
            return signal

        prescreen_score = min(0.98, 0.3 + 0.12 * min(keyword_hits, 3) + (0.25 if has_intent else 0.0))
        signal.prescreen_pass = keyword_hits >= min_hits
        signal.prescreen_score = round(prescreen_score, 3)
        if not signal.prescreen_pass:
            signal.tier_reached = "flashtext"
            signal.tier_trace = trace
            signal.status = "rejected"
            return signal

        primary_service = max(service_scores, key=service_scores.get)
        signal.tier_reached = "flashtext"
        signal.status = "needs_review"  # deeper tiers may upgrade or reject
        preliminary = max(service_scores.values())

        # ── Tier 2: FastEmbed semantic similarity ────────────
        if self.embedder.available:
            self._ensure_service_vectors()
            vectors = self.embedder.embed([full_text[:2000]])
            if vectors and self._service_vectors:
                for sid, svec in self._service_vectors.items():
                    sim = max(0.0, cosine(vectors[0], svec))
                    service_scores[sid] = round(0.6 * service_scores.get(sid, 0.0) + 0.4 * sim, 3)
                signal.embedding_score = round(max(service_scores.values()), 3)
                primary_service = max(service_scores, key=service_scores.get)
                preliminary = max(service_scores.values())
                trace.append("fastembed")
            else:
                trace.append("fastembed:no_output")
        else:
            trace.append("fastembed:unavailable")
        signal.service_scores = service_scores
        signal.tier_trace = trace

        # ── Tier 3: Qwen3-Reranker-8B ────────────────────────
        escalation_min = float(self.thresholds.get("escalation_min_prescreen_score", 0.35))
        rerank_min = float(self.thresholds.get("rerank_min_score", 0.35))
        if self.reranker is not None and getattr(self.reranker, "available", False) and preliminary >= escalation_min:
            service_name = (self.policies.service_by_id(primary_service) or {}).get("name", primary_service)
            query = f"A business owner explicitly asking for help with {service_name}: {', '.join(all_keywords[:8])}"
            score = await self.reranker.score_single(query, full_text[:4000])
            if score is not None:
                signal.rerank_score = round(float(score), 4)
                signal.tier_reached = "qwen3_reranker_8b"
                trace.append("qwen3_reranker_8b")
                if signal.rerank_score < rerank_min:
                    signal.status = "rejected"
                    signal.tier_trace = trace
                    return signal
            else:
                trace.append("qwen3_reranker_8b:failed")
        else:
            trace.append("qwen3_reranker_8b:unavailable")

        # ── Tier 4: Qwen4-35B-A3B final analysis ─────────────
        llm_min = float(self.thresholds.get("llm_min_preliminary_score", 0.55))
        preliminary2 = 0.6 * preliminary + 0.4 * (signal.rerank_score if signal.rerank_score is not None else preliminary)
        if self.llm is not None and getattr(self.llm, "available", False) and preliminary2 >= llm_min:
            verdict = await self.llm.analyze(
                text=full_text,
                metadata={
                    "source_url": _get(doc, "source_url", ""),
                    "published_at": _get(doc, "published_at"),
                    "language_hint": lang,
                    "detected_keywords": all_keywords,
                },
                services=self.policies.service_list,
            )
            if verdict is not None:
                trace.append("qwen4_35b_a3b")
                signal.tier_reached = "qwen4_35b_a3b"
                signal.llm_verdict = self._verify_verdict(verdict, full_text)
                v = signal.llm_verdict
                if not v.get("quote_verified"):
                    # Unverifiable AI evidence is not accepted.
                    v["rejected_reason"] = "quote_not_in_source"
                    signal.status = "rejected" if v.get("is_real_need") is True else "needs_review"
                elif v.get("is_real_need") is True and v.get("service_id") in self.policies.service_ids:
                    signal.status = "candidate"
                    signal.service_scores = service_scores
                    effective = preliminary2
                    if signal.rerank_score is not None:
                        effective = 0.5 * effective + 0.5 * signal.rerank_score
                    signal.prescreen_score = round(max(signal.prescreen_score, effective), 3)
                elif v.get("is_real_need") is False:
                    signal.status = "rejected"
                else:
                    signal.status = "needs_review"
            else:
                trace.append("qwen4_35b_a3b:failed")
        else:
            trace.append("qwen4_35b_a3b:unavailable")

        signal.tier_trace = trace
        return signal

    def _verify_verdict(self, verdict: dict[str, Any], full_text: str) -> dict[str, Any]:
        v = dict(verdict)
        quote = v.get("evidence_quote")
        verified = quote_in_text(str(quote or ""), full_text)
        v["quote_verified"] = bool(verified)
        if not verified:
            v["evidence_quote"] = None
        sid = v.get("service_id")
        if sid not in self.policies.service_ids:
            v["service_id"] = None
        # Normalise booleans that LLMs may return as strings
        for key in ("is_owner", "is_real_need"):
            if isinstance(v.get(key), str):
                v[key] = v[key].strip().lower() in ("true", "yes", "1")
        try:
            v["confidence"] = max(0.0, min(1.0, float(v.get("confidence") or 0.0)))
        except (TypeError, ValueError):
            v["confidence"] = 0.0
        return v

    async def close(self) -> None:
        if self.llm is not None:
            await self.llm.close()
        if self.reranker is not None:
            await self.reranker.close()

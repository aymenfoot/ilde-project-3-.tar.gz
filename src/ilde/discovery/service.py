"""Discovery service: live search, Common Crawl, CDX and referral expansion."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from ..config import Policies, Settings
from ..hierarchy import AssetRegistry
from ..models import DiscoveryCandidate, Origin
from ..scope import discovery_scope_ok
from ..utils import host_of, normalize_url, registrable_domain, utcnow
from .cdx import CdxClient
from .commoncrawl import CommonCrawlIndex
from .expander import expansion_candidates, sector_queries
from .searxng import SearXNGClient, SearXNGError

log = logging.getLogger("ilde.discovery")


@dataclass
class DiscoveryStats:
    queries_run: int = 0
    results: int = 0
    candidates: int = 0
    registered: int = 0
    skipped: int = 0
    queued: int = 0
    skip_reasons: dict[str, int] = field(default_factory=dict)
    origins: list[Origin] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "queries_run": self.queries_run,
            "results": self.results,
            "candidates": self.candidates,
            "registered": self.registered,
            "skipped": self.skipped,
            "queued": self.queued,
            "skip_reasons": self.skip_reasons,
            "origins": [o.domain for o in self.origins],
            "errors": self.errors,
        }


class DiscoveryService:
    def __init__(
        self,
        policies: Policies,
        registry: AssetRegistry,
        settings: Settings,
        *,
        searxng: SearXNGClient | None = None,
        cdx: CdxClient | None = None,
        commoncrawl: CommonCrawlIndex | None = None,
        http_client: Any = None,
        frontier: Any = None,
    ):
        self.policies = policies
        self.registry = registry
        self.settings = settings
        self.frontier = frontier
        self.searxng = searxng or (SearXNGClient(settings.searxng_url, client=http_client) if settings.searxng_url else None)
        self.cdx = cdx or CdxClient(client=http_client)
        self.commoncrawl = commoncrawl or CommonCrawlIndex(settings.common_crawl_index, cdx=self.cdx, client=http_client)

    # ── Live search ──────────────────────────────────────────
    def build_queries(self, languages: list[str] | None = None) -> list[tuple[str, str]]:
        """Curated per-language queries plus sector × service templates from policies."""
        cfg = self.policies.discovery.get("search", {}) or {}
        lang_queries = cfg.get("language_queries", {}) or {}
        langs = languages or self.policies.preferred_languages
        out: list[tuple[str, str]] = []
        seen: set[tuple[str, str]] = set()
        for lang in langs:
            if lang in self.policies.excluded_languages:
                continue
            for query in lang_queries.get(lang, []) or []:
                key = (lang, str(query))
                if key not in seen:
                    seen.add(key)
                    out.append(key)
        if cfg.get("include_sector_queries", True):
            for lang, query in sector_queries(self.policies, langs):
                key = (lang, query)
                if key not in seen:
                    seen.add(key)
                    out.append(key)
        return out[: int(cfg.get("max_queries_per_run", 120))]

    async def _enqueue(self, url: str, *, origin_id: str, branch_id: str = "", priority: float = 0.5) -> bool:
        """Put a discovered URL into the durable crawl queue (and URLFrontier when active)."""
        if self.frontier is not None:
            return await self.frontier.enqueue(url, origin_id=origin_id, branch_id=branch_id, kind="web_page", priority=priority)
        return await self.registry.repo.enqueue_url(url, origin_id=origin_id, branch_id=branch_id, kind="web_page", priority=priority)

    async def _enqueue_urls(self, candidates: list[DiscoveryCandidate], *, limit: int, priority: float = 0.5) -> int:
        queued = 0
        seen: set[str] = set()
        for cand in candidates:
            if queued >= limit:
                break
            url = cand.url
            if not url or url in seen:
                continue
            seen.add(url)
            ok, _market, _reason = discovery_scope_ok(url, self.policies)
            if not ok:
                continue
            domain = registrable_domain(cand.domain or host_of(url))
            origin = await self.registry.repo.get_origin_by_domain(domain)
            if origin is None:
                continue
            if await self._enqueue(url, origin_id=origin.id, priority=max(priority, origin.priority)):
                queued += 1
        return queued

    async def discover_from_search(self, *, languages: list[str] | None = None, queries: list[tuple[str, str]] | None = None, per_query_limit: int | None = None) -> DiscoveryStats:
        stats = DiscoveryStats()
        if self.searxng is None or not self.settings.searxng_url:
            stats.errors.append("searxng_not_configured")
            return stats
        cfg = self.policies.discovery.get("search", {}) or {}
        limit = per_query_limit or int(cfg.get("results_per_query", 20))
        pairs = queries if queries is not None else self.build_queries(languages)
        categories = cfg.get("categories", ["general"])
        time_range = cfg.get("time_range")
        candidates: list[DiscoveryCandidate] = []
        for lang, query in pairs:
            stats.queries_run += 1
            try:
                results = await self.searxng.search(query, categories=categories, language=lang, time_range=time_range, limit=limit)
            except (SearXNGError, Exception) as exc:  # noqa: BLE001
                stats.errors.append(f"search:{lang}:{type(exc).__name__}:{str(exc)[:120]}")
                continue
            stats.results += len(results)
            for res in results:
                norm = normalize_url(res.url)
                host = host_of(norm)
                if not host:
                    continue
                candidates.append(
                    DiscoveryCandidate(
                        url=norm,
                        domain=host,
                        source="searxng",
                        query=query,
                        title=res.title,
                        snippet=res.snippet,
                        timestamp=res.published_at,
                        metadata={"language": lang, "engine": res.engine, **res.metadata},
                    )
                )
        stats.candidates = len(candidates)
        await self._register_candidates(candidates, stats)
        return stats

    # ── Common Crawl (historical/wide) ───────────────────────
    async def discover_from_common_crawl(self, seeds: list[str] | None = None, *, collection: str | None = None, limit: int | None = None) -> DiscoveryStats:
        stats = DiscoveryStats()
        cfg = self.policies.discovery.get("common_crawl", {}) or {}
        if not cfg.get("enabled", True):
            return stats
        seed_list = seeds or [o.domain for o in await self.registry.repo.list_origins(limit=int(cfg.get("max_seeds_per_run", 40)))]
        per_seed = limit or int(cfg.get("matches_per_seed", 200))
        candidates: list[DiscoveryCandidate] = []
        for seed in seed_list[: int(cfg.get("max_seeds_per_run", 40))]:
            stats.queries_run += 1
            try:
                found = await self.commoncrawl.candidates(seed, collection=collection or cfg.get("collection") or None, match_type="domain", limit=per_seed)
            except Exception as exc:  # noqa: BLE001
                stats.errors.append(f"common_crawl:{seed}:{type(exc).__name__}:{str(exc)[:120]}")
                continue
            stats.results += len(found)
            candidates.extend(found)
        stats.candidates = len(candidates)
        await self._register_candidates(candidates, stats)
        queue_limit = int(cfg.get("max_queue_per_seed", 20))
        if queue_limit > 0 and candidates:
            stats.queued = await self._enqueue_urls(candidates, limit=queue_limit * max(1, min(len(seed_list), int(cfg.get("max_seeds_per_run", 40)))))
        return stats

    # ── CDX queries (historical URL discovery for a domain) ──
    async def discover_from_cdx(self, domain_or_url: str, *, index_url: str | None = None, limit: int = 200) -> DiscoveryStats:
        stats = DiscoveryStats()
        candidates: list[DiscoveryCandidate] = []
        stats.queries_run = 1
        try:
            records = await self.cdx.query(index_url or self.settings.cdx_server, domain_or_url, match_type="domain", limit=limit)
        except Exception as exc:  # noqa: BLE001
            stats.errors.append(f"cdx:{type(exc).__name__}:{str(exc)[:120]}")
            return stats
        stats.results = len(records)
        for rec in records:
            norm = normalize_url(rec.url)
            host = host_of(norm)
            if host:
                candidates.append(DiscoveryCandidate(url=norm, domain=host, source="cdx", timestamp=rec.timestamp, metadata={"mime": rec.mime, "status": rec.status}))
        stats.candidates = len(candidates)
        await self._register_candidates(candidates, stats)
        queue_limit = int((self.policies.discovery.get("cdx", {}) or {}).get("enqueue_max_urls", 50))
        if queue_limit > 0 and candidates:
            stats.queued = await self._enqueue_urls(candidates, limit=queue_limit)
        return stats

    # ── Feedback loop 1: referrals / outlinks ────────────────
    async def discover_from_page(self, page_url: str, html: str) -> DiscoveryStats:
        stats = DiscoveryStats()
        cfg = self.policies.discovery.get("expansion", {}) or {}
        if not cfg.get("follow_outlinks", True):
            return stats
        candidates = expansion_candidates(
            html,
            page_url,
            self.policies,
            max_links=int(cfg.get("max_links_per_page", 60)),
            max_new_origins=int(cfg.get("max_new_origins_per_page", 8)),
        )
        stats.queries_run = 1
        stats.results = len(candidates)
        stats.candidates = len(candidates)
        await self._register_candidates(candidates, stats)
        return stats

    # ── Manual / sector registration ─────────────────────────
    async def register_manual(self, url_or_domain: str, *, discovered_via: str = "manual", discovered_from: str | None = None) -> tuple[Origin | None, str]:
        return await self.registry.register_candidate(
            url_or_domain, discovered_via=discovered_via, discovered_from=discovered_from, policies=self.policies
        )

    async def _register_candidates(self, candidates: list[DiscoveryCandidate], stats: DiscoveryStats) -> None:
        seen_in_batch: set[str] = set()
        for cand in candidates:
            target = cand.domain or host_of(cand.url)
            domain = registrable_domain(target)
            if not domain or domain in seen_in_batch:
                stats.skipped += 1
                continue
            seen_in_batch.add(domain)
            ok, _market, reason = discovery_scope_ok(target, self.policies)
            if not ok:
                stats.skipped += 1
                stats.skip_reasons[reason] = stats.skip_reasons.get(reason, 0) + 1
                continue
            existing = await self.registry.repo.get_origin_by_domain(domain)
            origin, reason = await self.registry.register_candidate(
                target,
                discovered_via=cand.source,
                discovered_from=cand.metadata.get("referrer") or cand.query or cand.url,
                policies=self.policies,
                priority=0.5,
            )
            if origin is None:
                stats.skipped += 1
                stats.skip_reasons[reason] = stats.skip_reasons.get(reason, 0) + 1
                continue
            if existing is None:
                stats.registered += 1
                stats.origins.append(origin)
            else:
                stats.skipped += 1
                stats.skip_reasons["already_known"] = stats.skip_reasons.get("already_known", 0) + 1

    async def close(self) -> None:
        await self.cdx.close()
        if self.searxng is not None:
            await self.searxng.close()

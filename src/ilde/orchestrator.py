"""End-to-end orchestration across discovery, inspection, capture, AI, qualification."""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime
from typing import Any

from .config import Policies, Settings
from .connectors import get_connector
from .crawl import AdaptiveScheduler, PageCrawler, create_frontier
from .discovery import DiscoveryService
from .extraction import ExtractionPipeline
from .feedback import FeedbackLoops
from .hierarchy import AssetRegistry
from .inspection import InspectionService
from .intelligence import Embedder, IntelligencePipeline, NullEmbedder, QualificationEngine, create_embedder
from .messaging import Event, Subjects
from .models import CaptureEvent, Endpoint, ExtractedDocument, SignalAnalysis
from .notify import TelegramNotifier
from .storage import Repository
from .storage.opensearch_store import SearchIndex, create_search_index
from .utils import host_of, normalize_url, registrable_domain, sha256_text, stable_id, to_iso, utcnow

log = logging.getLogger("ilde.orchestrator")


class IldePipeline:
    def __init__(
        self,
        *,
        policies: Policies,
        settings: Settings,
        repo: Repository,
        bus: Any,
        registry: AssetRegistry,
        discovery: DiscoveryService,
        inspection: InspectionService,
        extraction: ExtractionPipeline,
        intelligence: IntelligencePipeline,
        qualification: QualificationEngine,
        search_index: SearchIndex,
        frontier: Any,
        scheduler: AdaptiveScheduler,
        loops: FeedbackLoops,
        connectors: dict[str, Any] | None = None,
        embedder: Embedder | None = None,
        page_crawler: PageCrawler | None = None,
        notifier: TelegramNotifier | None = None,
    ):
        self.policies = policies
        self.settings = settings
        self.repo = repo
        self.bus = bus
        self.registry = registry
        self.discovery = discovery
        self.inspection = inspection
        self.extraction = extraction
        self.intelligence = intelligence
        self.qualification = qualification
        self.search_index = search_index
        self.frontier = frontier
        self.scheduler = scheduler
        self.loops = loops
        self.connector_overrides = connectors or {}
        self.embedder = embedder or NullEmbedder()
        self.page_crawler = page_crawler
        self.notifier = notifier
        self._llm_used = 0

    # ── Capture event processing ─────────────────────────────
    async def handle_event(self, event: Event) -> None:
        """Bus handler for ilde.capture events."""
        if event.subject != Subjects.CAPTURE:
            return
        capture = self._capture_from_payload(event.payload)
        await self.process_capture(capture, already_published=True)

    @staticmethod
    def _capture_from_payload(payload: dict[str, Any]) -> CaptureEvent:
        return CaptureEvent(
            event_id=str(payload.get("event_id") or ""),
            endpoint_id=str(payload.get("endpoint_id") or ""),
            origin_id=str(payload.get("origin_id") or ""),
            instance_id=str(payload.get("instance_id") or ""),
            branch_id=str(payload.get("branch_id") or ""),
            connector=str(payload.get("connector") or ""),
            source_url=str(payload.get("source_url") or ""),
            external_id=str(payload.get("external_id") or ""),
            author=payload.get("author") or {},
            title=str(payload.get("title") or ""),
            text=str(payload.get("text") or ""),
            published_at=payload.get("published_at"),
            captured_at=payload.get("captured_at"),
            language=payload.get("language"),
            idempotency_key=str(payload.get("idempotency_key") or payload.get("event_id") or ""),
            raw=payload.get("raw") or {},
            metadata=payload.get("metadata") or {},
        )

    async def process_capture(self, capture: CaptureEvent, *, already_published: bool = False) -> dict[str, Any]:
        """Process one capture with full idempotency. Safe to call twice."""
        is_new = await self.repo.save_capture(capture)
        if not is_new:
            return {"status": "duplicate", "event_id": capture.event_id, "source_url": capture.source_url}
        if not already_published:
            await self.bus.publish(Subjects.CAPTURE, Event.create(Subjects.CAPTURE, capture.to_dict(), idempotency_key=capture.idempotency_key))

        result: dict[str, Any] = {"status": "processed", "event_id": capture.event_id, "source_url": capture.source_url, "origin_id": capture.origin_id}

        # Feedback loop 1: expand new origins from captured HTML pages.
        if self.policies.discovery.get("expansion", {}).get("follow_outlinks", True) and capture.text and "<a" in capture.text.lower():
            try:
                expansion = await self.discovery.discover_from_page(capture.source_url, capture.text)
                result["new_origins"] = expansion.registered
            except Exception as exc:  # noqa: BLE001
                log.warning("Expansion failed for %s: %s", capture.source_url, exc)

        # Extraction: Trafilatura → extruct → Scrapling → Tika → builtin
        doc = await self.extraction.extract(capture)
        saved_doc = await self.repo.save_document(doc)
        result["extractor"] = doc.extractor
        result["document_id"] = doc.document_id
        result["document_new"] = saved_doc

        # Index in OpenSearch (with optional embedding vector).
        vector = None
        if self.embedder.available:
            vectors = self.embedder.embed([f"{doc.title}\n{doc.text[:2000]}"])
            vector = vectors[0] if vectors else None
        try:
            await self.search_index.index_document(
                {
                    "document_id": doc.document_id,
                    "event_id": doc.event_id,
                    "origin_id": capture.origin_id,
                    "branch_id": capture.branch_id,
                    "source_url": doc.source_url,
                    "title": doc.title,
                    "text": doc.text,
                    "language": doc.language,
                    "published_at": doc.published_at,
                    "captured_at": doc.captured_at,
                    "extractor": doc.extractor,
                    "content_hash": doc.content_hash,
                },
                vector=vector,
            )
        except Exception as exc:  # noqa: BLE001
            log.warning("Search indexing failed for %s: %s", doc.document_id, exc)
            result["index_error"] = str(exc)[:200]
        await self.bus.publish(Subjects.DOCUMENT, Event.create(Subjects.DOCUMENT, {"document_id": doc.document_id, "event_id": doc.event_id}, idempotency_key=doc.document_id))

        # Tiered intelligence.
        signal = await self.intelligence.analyze(doc)
        await self.repo.save_signal(signal)
        result["signal_status"] = signal.status
        result["tier_reached"] = signal.tier_reached
        await self.bus.publish(Subjects.SIGNAL, Event.create(Subjects.SIGNAL, signal.to_dict(), idempotency_key=signal.signal_id))

        if signal.status == "rejected":
            await self.loops.record_capture(origin_id=capture.origin_id, branch_id=capture.branch_id or None, signal=signal)
            return result

        # Build qualification context from the asset chain + extracted document.
        context = await self._build_context(capture, doc)
        qualification = self.qualification.qualify(doc, signal, context)
        result["qualification_status"] = qualification.status
        result["gaps"] = qualification.gaps
        if not qualification.accepted or qualification.opportunity is None:
            result["rejection_reason"] = qualification.rejection_reason
            await self.loops.record_capture(origin_id=capture.origin_id, branch_id=capture.branch_id or None, signal=signal)
            return result

        opp = qualification.opportunity
        await self.repo.save_opportunity(opp)
        await self.bus.publish(Subjects.OPPORTUNITY, Event.create(Subjects.OPPORTUNITY, opp.to_dict(), idempotency_key=opp.id))
        await self._notify_opportunity(opp)
        await self._refresh_report()
        result["opportunity_id"] = opp.id
        result["opportunity_status"] = opp.status
        result["quality_score"] = opp.quality_score
        result["confidence"] = opp.confidence
        await self.loops.record_capture(
            origin_id=capture.origin_id,
            branch_id=capture.branch_id or None,
            signal=signal,
            unique_lead=True,
            qualified=opp.status == "qualified",
            valid_contact=any(c.get("verified") and c.get("source_url") for c in opp.contacts),
        )
        return result

    async def _refresh_report(self) -> None:
        """Update the local HTML report (no token needed) after a new opportunity is saved."""
        path = str(getattr(self.settings, "report_path", "") or "").strip()
        if not path:
            return
        try:
            from .report import report_stats_from, write_report

            items = await self.repo.list_opportunities(status="qualified", limit=200)
            stats = report_stats_from(await self.repo.stats(), qualified_fallback=len(items))
            await asyncio.to_thread(write_report, path, items, stats=stats)
        except Exception as exc:  # noqa: BLE001
            log.warning("Report refresh failed: %s", exc)

    async def _notify_opportunity(self, opp: Any) -> None:
        """Send a Telegram message for new opportunities that match the configured statuses."""
        if self.notifier is None or not self.notifier.enabled:
            return
        raw = getattr(self.settings, "telegram_notify_statuses", "qualified") or ""
        wanted = {s.strip().lower() for s in str(raw).split(",") if s.strip()}
        if wanted and str(getattr(opp, "status", "")).lower() not in wanted:
            return
        try:
            result = await self.notifier.send_opportunity(opp)
            if not result.get("ok"):
                log.warning("Telegram notification failed for %s: %s", getattr(opp, "id", ""), result.get("description") or result.get("error") or result.get("reason"))
        except Exception as exc:  # noqa: BLE001
            log.warning("Telegram notification error for %s: %s", getattr(opp, "id", ""), exc)

    async def _build_context(self, capture: CaptureEvent, doc: ExtractedDocument) -> dict[str, Any]:
        chain = await self.registry.chain_for_branch(capture.branch_id) if capture.branch_id else None
        branch = chain.branch if chain else None
        instance = chain.instance if chain else None
        origin = chain.origin if chain else (await self.repo.get_origin(capture.origin_id) if capture.origin_id else None)
        if instance is None and capture.instance_id:
            instance = await self.repo.get_instance(capture.instance_id)
        if origin is None and instance is not None:
            origin = await self.repo.get_origin(instance.origin_id)
        origin_domain = origin.domain if origin else host_of(capture.source_url)
        source_host = host_of(capture.source_url)
        same_site = bool(origin_domain) and registrable_domain(origin_domain) == registrable_domain(source_host)
        instance_kind = instance.kind if instance else "other"
        site_owned = same_site and instance_kind in ("business", "blog", "ecommerce")
        meta = instance.metadata if instance else {}
        return {
            "origin_id": origin.id if origin else capture.origin_id,
            "origin_domain": origin_domain,
            "source_url": capture.source_url,
            "site_owned": site_owned,
            "instance_kind": instance_kind,
            "platform": instance.platform if instance else None,
            "contacts": meta.get("contacts") or [],
            "business_name": meta.get("business_name"),
            "structured": meta.get("structured") or {},
            "country_code": (instance.market if instance else None) or (origin.country_code if origin else None),
            "market": (origin.market if origin else None) or (instance.market if instance else None),
            "language": (instance.language if instance else None) or doc.language,
            "priority": origin.priority if origin else 0.5,
            "branch_url": branch.url if branch else None,
        }

    # ── Endpoint capture cycle ───────────────────────────────
    def _connector_for(self, endpoint: Endpoint) -> Any:
        if endpoint.connector in self.connector_overrides:
            return self.connector_overrides[endpoint.connector]
        return get_connector(endpoint.connector, config={"rsshub_base": self.settings.rsshub_url})

    async def capture_endpoint(self, endpoint: Endpoint) -> dict[str, Any]:
        chain = await self.registry.chain_for_branch(endpoint.branch_id)
        origin_id = chain.origin.id if chain.origin else ""
        instance_id = chain.instance.id if chain.instance else ""
        connector = self._connector_for(endpoint)
        try:
            result = await connector.fetch(endpoint, endpoint.cursor or {})
        except Exception as exc:  # noqa: BLE001
            log.warning("Connector %s failed for %s: %s", endpoint.connector, endpoint.url, exc)
            plan = self.scheduler.plan_after_fetch(endpoint, new_items=0, success=False, failure_count=endpoint.failure_count + 1)
            await self.repo.update_endpoint_after_fetch(
                endpoint.id, success=False, next_fetch_at=plan["next_fetch_at"], revisit_seconds=plan["revisit_seconds"],
                failure_count=plan["failure_count"],
            )
            return {"endpoint_id": endpoint.id, "status": "failed", "error": f"{type(exc).__name__}: {str(exc)[:200]}"}

        max_items = int((self.policies.discovery.get("crawl", {}) or {}).get("max_items_per_endpoint_per_run", 200))
        items = result.items[:max_items] if max_items > 0 else result.items
        plan = self.scheduler.plan_after_fetch(endpoint, new_items=len(items), success=True, failure_count=0)
        await self.repo.update_endpoint_after_fetch(
            endpoint.id,
            cursor=result.next_cursor,
            success=True,
            next_fetch_at=plan["next_fetch_at"],
            revisit_seconds=plan["revisit_seconds"],
            failure_count=0,
            metadata=result.metadata or None,
        )
        outcomes: list[dict[str, Any]] = []
        for item in items:
            event = connector.build_event(item, endpoint, origin_id=origin_id, instance_id=instance_id, branch_id=endpoint.branch_id)
            if self.settings.bus_mode == "nats":
                await self.bus.publish(Subjects.CAPTURE, Event.create(Subjects.CAPTURE, event.to_dict(), idempotency_key=event.idempotency_key))
                outcomes.append({"status": "published", "event_id": event.event_id})
            else:
                outcomes.append(await self.process_capture(event))
        return {
            "endpoint_id": endpoint.id,
            "status": "ok",
            "items": len(items),
            "not_modified": result.not_modified,
            "next_cursor": result.next_cursor,
            "revisit_seconds": plan["revisit_seconds"],
            "outcomes": outcomes,
        }

    async def run_capture_cycle(self, limit: int = 20) -> dict[str, Any]:
        endpoints = await self.repo.due_endpoints(limit=limit)
        stats = {"endpoints": len(endpoints), "items": 0, "processed": 0, "duplicates": 0, "failed": 0, "qualified": 0, "needs_review": 0, "rejected": 0}
        for ep in endpoints:
            outcome = await self.capture_endpoint(ep)
            if outcome["status"] == "failed":
                stats["failed"] += 1
                continue
            stats["items"] += int(outcome.get("items", 0))
            for o in outcome.get("outcomes", []):
                status = o.get("status")
                if status == "duplicate":
                    stats["duplicates"] += 1
                elif status in ("processed", "published"):
                    stats["processed"] += 1
                qstatus = o.get("opportunity_status") or o.get("qualification_status")
                if qstatus == "qualified":
                    stats["qualified"] += 1
                elif qstatus == "needs_review":
                    stats["needs_review"] += 1
                elif o.get("signal_status") == "rejected" or o.get("rejection_reason"):
                    stats["rejected"] += 1
        return stats

    # ── Crawl queue / frontier cycle ─────────────────────────
    async def run_crawl_cycle(self, limit: int | None = None) -> dict[str, Any]:
        """Lease queued URLs from the frontier, fetch pages and run the full pipeline."""
        crawl_cfg = self.policies.discovery.get("crawl", {}) or {}
        limit = int(limit if limit is not None else crawl_cfg.get("max_urls_per_run", 20))
        stats: dict[str, Any] = {"leased": 0, "fetched": 0, "processed": 0, "duplicates": 0, "skipped": 0, "failed": 0}
        if limit <= 0:
            return stats
        if self.page_crawler is None:
            self.page_crawler = PageCrawler(self.policies, self.settings)
        rows = await self.frontier.lease(limit=limit, lease_seconds=self.settings.lease_seconds)
        stats["leased"] = len(rows)
        max_attempts = int(crawl_cfg.get("max_attempts", 5))
        backoff_base = int(crawl_cfg.get("failure_backoff_base_seconds", 300))
        max_backoff = int(crawl_cfg.get("failure_backoff_max_seconds", 86400))
        from datetime import timedelta

        for row in rows:
            url = str(row.get("url") or "")
            queue_id = row.get("id")
            attempts = int(row.get("attempts") or 1)
            try:
                item = await self.page_crawler.fetch(url)
            except Exception as exc:  # noqa: BLE001
                log.warning("Crawl fetch failed for %s: %s", url, exc)
                stats["failed"] += 1
                if attempts >= max_attempts:
                    await self.frontier.complete(queue_id, success=False, url=url)
                else:
                    delay = min(max_backoff, backoff_base * (2 ** min(max(0, attempts - 1), 10)))
                    await self.frontier.complete(queue_id, success=False, next_run_at=utcnow() + timedelta(seconds=delay), url=url)
                continue
            if item is None:
                stats["skipped"] += 1
                await self.frontier.complete(queue_id, success=True, url=url)
                continue
            stats["fetched"] += 1
            captured = to_iso(utcnow()) or ""
            event = CaptureEvent(
                event_id=stable_id("evt", "frontier", url),
                endpoint_id=str(row.get("endpoint_id") or ""),
                origin_id=str(row.get("origin_id") or ""),
                branch_id=str(row.get("branch_id") or ""),
                connector="frontier",
                source_url=item.url or url,
                external_id=url,
                title=item.title or "",
                text=item.text or "",
                published_at=None,
                captured_at=captured,
                language=None,
                idempotency_key=sha256_text(f"frontier|{url}"),
                raw={},
                metadata=item.metadata,
            )
            try:
                if self.settings.bus_mode == "nats":
                    await self.bus.publish(Subjects.CAPTURE, Event.create(Subjects.CAPTURE, event.to_dict(), idempotency_key=event.idempotency_key))
                    stats["processed"] += 1
                else:
                    outcome = await self.process_capture(event)
                    if outcome.get("status") == "duplicate":
                        stats["duplicates"] += 1
                    else:
                        stats["processed"] += 1
                await self.frontier.complete(queue_id, success=True, url=url)
            except Exception as exc:  # noqa: BLE001
                log.warning("Crawl processing failed for %s: %s", url, exc)
                stats["failed"] += 1
                await self.frontier.complete(queue_id, success=False, url=url)
        return stats

    # ── Discovery + inspection cycles ────────────────────────
    async def run_discovery_cycle(self, *, search: bool = True, common_crawl: bool = False, limit: int | None = None) -> dict[str, Any]:
        out: dict[str, Any] = {}
        if search:
            stats = await self.discovery.discover_from_search()
            out["search"] = stats.to_dict()
        if common_crawl and self.policies.discovery.get("common_crawl", {}).get("enabled", True):
            stats = await self.discovery.discover_from_common_crawl()
            out["common_crawl"] = stats.to_dict()
        return out

    async def run_inspection_cycle(self, limit: int = 10) -> dict[str, Any]:
        outcomes = await self.inspection.inspect_pending(limit=limit)
        return {
            "inspected": len(outcomes),
            "instances": sum(1 for o in outcomes if o.instance is not None),
            "endpoints": sum(len(o.endpoints) for o in outcomes),
            "skipped": {o.origin.domain: o.skipped_reason for o in outcomes if o.skipped_reason},
        }

    async def run_once(self, *, search: bool = True, common_crawl: bool = False, inspect_limit: int = 10, capture_limit: int = 20, crawl_limit: int | None = None) -> dict[str, Any]:
        started = utcnow()
        stats: dict[str, Any] = {"started_at": to_iso(started)}
        try:
            stats["discovery"] = await self.run_discovery_cycle(search=search, common_crawl=common_crawl)
        except Exception as exc:  # noqa: BLE001
            log.exception("Discovery cycle failed")
            stats["discovery"] = {"error": f"{type(exc).__name__}: {str(exc)[:300]}"}
        try:
            stats["inspection"] = await self.run_inspection_cycle(limit=inspect_limit)
        except Exception as exc:  # noqa: BLE001
            log.exception("Inspection cycle failed")
            stats["inspection"] = {"error": f"{type(exc).__name__}: {str(exc)[:300]}"}
        try:
            stats["capture"] = await self.run_capture_cycle(limit=capture_limit)
        except Exception as exc:  # noqa: BLE001
            log.exception("Capture cycle failed")
            stats["capture"] = {"error": f"{type(exc).__name__}: {str(exc)[:300]}"}
        try:
            stats["crawl"] = await self.run_crawl_cycle(limit=crawl_limit)
        except Exception as exc:  # noqa: BLE001
            log.exception("Crawl cycle failed")
            stats["crawl"] = {"error": f"{type(exc).__name__}: {str(exc)[:300]}"}
        stats["finished_at"] = to_iso(utcnow())
        stats["db"] = await self.repo.stats()
        await self.repo.record_run("once", "ok", stats, started, utcnow())
        await self.bus.publish(Subjects.RUN_FINISHED, Event.create(Subjects.RUN_FINISHED, {"stats": stats}))
        return stats

    async def close(self) -> None:
        for obj in (self.discovery, self.inspection, self.extraction, self.intelligence, self.search_index, self.frontier, self.page_crawler):
            if obj is None:
                continue
            close = getattr(obj, "close", None)
            if close is not None:
                try:
                    await close()
                except Exception:  # noqa: BLE001
                    pass


def build_pipeline(
    policies: Policies,
    settings: Settings,
    repo: Repository,
    *,
    bus: Any = None,
    search_index: SearchIndex | None = None,
    http_client: Any = None,
    embedder: Embedder | None = None,
    connectors: dict[str, Any] | None = None,
    intelligence: IntelligencePipeline | None = None,
) -> IldePipeline:
    """Wire all services together. Optional components can be injected for tests."""
    from .messaging import create_bus

    if bus is None:
        bus = create_bus(settings)
    registry = AssetRegistry(repo)
    frontier = create_frontier(repo, settings)
    discovery = DiscoveryService(policies, registry, settings, http_client=http_client, frontier=frontier)
    inspection = InspectionService(policies, registry, settings, http_client=http_client, frontier=frontier)
    extraction = ExtractionPipeline(tika_url=settings.tika_url, timeout=settings.http_timeout)
    embedder = embedder or create_embedder(settings)
    if intelligence is None:
        intelligence = IntelligencePipeline(policies, settings, http_client=http_client, embedder=embedder)
    qualification = QualificationEngine(policies)
    if search_index is None:
        search_index = create_search_index(settings)
    page_crawler = PageCrawler(policies, settings, http_client=http_client)
    notifier = TelegramNotifier(
        getattr(settings, "telegram_bot_token", ""),
        getattr(settings, "telegram_chat_id", ""),
        api_base=getattr(settings, "telegram_api_base", "https://api.telegram.org"),
    )
    scheduler = AdaptiveScheduler(policies)
    loops = FeedbackLoops(repo, policies)
    return IldePipeline(
        policies=policies,
        settings=settings,
        repo=repo,
        bus=bus,
        registry=registry,
        discovery=discovery,
        inspection=inspection,
        extraction=extraction,
        intelligence=intelligence,
        qualification=qualification,
        search_index=search_index,
        frontier=frontier,
        scheduler=scheduler,
        loops=loops,
        connectors=connectors,
        embedder=embedder,
        page_crawler=page_crawler,
        notifier=notifier,
    )

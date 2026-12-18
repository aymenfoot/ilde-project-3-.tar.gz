"""Repository layer: persistent state, idempotent upserts, resume cursors, queue."""

from __future__ import annotations

import os
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import delete, func, select, text, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker, create_async_engine

from .. import __version__
from ..models import (
    Branch,
    CaptureEvent,
    Contact,
    DiscoveryCandidate,
    Endpoint,
    ExtractedDocument,
    Instance,
    Opportunity,
    Origin,
    SignalAnalysis,
)
from ..utils import parse_dt, stable_id, utcnow
from .tables import (
    Base,
    BranchRow,
    CaptureRow,
    CrawlQueueRow,
    DocumentRow,
    EndpointRow,
    InstanceRow,
    OpportunityRow,
    OriginRow,
    RunRow,
    SignalRow,
    SourceYieldRow,
)


def _aware(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


def _ensure_sqlite_dir(url: str) -> None:
    if url.startswith("sqlite"):
        path = url.split("///", 1)[-1]
        if path and path != ":memory:":
            parent = os.path.dirname(os.path.abspath(path))
            os.makedirs(parent, exist_ok=True)


class Repository:
    """Async persistence facade used by every ILDE service."""

    def __init__(self, database_url: str):
        self.database_url = database_url
        _ensure_sqlite_dir(database_url)
        self.engine: AsyncEngine = create_async_engine(database_url, future=True, pool_pre_ping=True)
        self.sessions = async_sessionmaker(self.engine, expire_on_commit=False, class_=AsyncSession)

    async def create_all(self) -> None:
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

    async def close(self) -> None:
        await self.engine.dispose()

    async def ping(self) -> bool:
        try:
            async with self.engine.connect() as conn:
                await conn.execute(text("SELECT 1"))
            return True
        except Exception:
            return False

    # ── Origins ──────────────────────────────────────────────
    async def upsert_origin(self, origin: Origin) -> Origin:
        now = utcnow()
        async with self.sessions() as s:
            row = await s.get(OriginRow, origin.id)
            if row is None:
                row = await s.scalar(select(OriginRow).where(OriginRow.domain == origin.domain))
            if row is None:
                row = OriginRow(
                    id=origin.id,
                    domain=origin.domain,
                    registered_domain=origin.registered_domain,
                    scheme=origin.scheme,
                    tld=origin.tld,
                    market=origin.market,
                    country_code=origin.country_code,
                    discovered_via=origin.discovered_via,
                    discovered_from=origin.discovered_from,
                    priority=origin.priority,
                    metadata_json=origin.metadata or {},
                    created_at=origin.created_at or now,
                    updated_at=now,
                )
                s.add(row)
            else:
                # Refresh market/priority when new evidence arrives; keep first discovery trail.
                row.market = origin.market or row.market
                row.country_code = origin.country_code or row.country_code
                row.priority = max(row.priority, origin.priority)
                if origin.discovered_from and not row.discovered_from:
                    row.discovered_from = origin.discovered_from
                if origin.discovered_via and row.discovered_via == "manual":
                    row.discovered_via = origin.discovered_via
                row.metadata_json = {**(row.metadata_json or {}), **(origin.metadata or {})}
                row.updated_at = now
            await s.commit()
            return self._origin(row)

    async def get_origin(self, origin_id: str) -> Origin | None:
        async with self.sessions() as s:
            row = await s.get(OriginRow, origin_id)
            return self._origin(row) if row else None

    async def get_origin_by_domain(self, domain: str) -> Origin | None:
        async with self.sessions() as s:
            row = await s.scalar(select(OriginRow).where(OriginRow.domain == domain))
            return self._origin(row) if row else None

    async def list_origins(self, limit: int = 200) -> list[Origin]:
        async with self.sessions() as s:
            rows = (await s.scalars(select(OriginRow).order_by(OriginRow.priority.desc()).limit(limit))).all()
            return [self._origin(r) for r in rows]

    async def update_origin_priority(self, origin_id: str, priority: float) -> None:
        async with self.sessions() as s:
            await s.execute(
                update(OriginRow).where(OriginRow.id == origin_id).values(priority=priority, updated_at=utcnow())
            )
            await s.commit()

    # ── Instances / branches / endpoints ─────────────────────
    async def upsert_instance(self, inst: Instance) -> Instance:
        now = utcnow()
        async with self.sessions() as s:
            row = await s.get(InstanceRow, inst.id)
            if row is None:
                row = InstanceRow(
                    id=inst.id,
                    origin_id=inst.origin_id,
                    base_url=inst.base_url,
                    kind=inst.kind,
                    platform=inst.platform,
                    technologies=inst.technologies or [],
                    title=inst.title,
                    language=inst.language,
                    market=inst.market,
                    priority=inst.priority,
                    metadata_json=inst.metadata or {},
                    created_at=inst.created_at or now,
                    updated_at=now,
                )
                s.add(row)
            else:
                row.kind = inst.kind
                row.platform = inst.platform
                row.technologies = sorted(set((row.technologies or []) + (inst.technologies or [])))
                row.title = inst.title or row.title
                row.language = inst.language or row.language
                row.market = inst.market or row.market
                row.priority = max(row.priority, inst.priority)
                row.metadata_json = {**(row.metadata_json or {}), **(inst.metadata or {})}
                row.updated_at = now
            await s.commit()
            return self._instance(row)

    async def get_instance(self, instance_id: str) -> Instance | None:
        async with self.sessions() as s:
            row = await s.get(InstanceRow, instance_id)
            return self._instance(row) if row else None

    async def list_instances(self, origin_id: str | None = None, limit: int = 200) -> list[Instance]:
        async with self.sessions() as s:
            q = select(InstanceRow).order_by(InstanceRow.priority.desc()).limit(limit)
            if origin_id:
                q = q.where(InstanceRow.origin_id == origin_id)
            rows = (await s.scalars(q)).all()
            return [self._instance(r) for r in rows]

    async def upsert_branch(self, branch: Branch) -> Branch:
        now = utcnow()
        async with self.sessions() as s:
            row = await s.get(BranchRow, branch.id)
            if row is None:
                row = await s.scalar(
                    select(BranchRow).where(
                        BranchRow.instance_id == branch.instance_id,
                        BranchRow.kind == branch.kind,
                        BranchRow.url == branch.url,
                    )
                )
            if row is None:
                row = BranchRow(
                    id=branch.id,
                    instance_id=branch.instance_id,
                    kind=branch.kind,
                    url=branch.url,
                    discovered_via=branch.discovered_via,
                    active=branch.active,
                    priority=branch.priority,
                    metadata_json=branch.metadata or {},
                    created_at=branch.created_at or now,
                    updated_at=now,
                )
                s.add(row)
            else:
                row.active = branch.active
                row.discovered_via = branch.discovered_via or row.discovered_via
                row.priority = max(row.priority, branch.priority)
                row.metadata_json = {**(row.metadata_json or {}), **(branch.metadata or {})}
                row.updated_at = now
            await s.commit()
            return self._branch(row)

    async def list_branches(self, instance_id: str | None = None) -> list[Branch]:
        async with self.sessions() as s:
            q = select(BranchRow).order_by(BranchRow.priority.desc())
            if instance_id:
                q = q.where(BranchRow.instance_id == instance_id)
            rows = (await s.scalars(q)).all()
            return [self._branch(r) for r in rows]

    async def upsert_endpoint(self, ep: Endpoint) -> Endpoint:
        now = utcnow()
        async with self.sessions() as s:
            row = await s.get(EndpointRow, ep.id)
            if row is None:
                row = await s.scalar(
                    select(EndpointRow).where(
                        EndpointRow.branch_id == ep.branch_id,
                        EndpointRow.connector == ep.connector,
                        EndpointRow.url == ep.url,
                    )
                )
            if row is None:
                row = EndpointRow(
                    id=ep.id,
                    branch_id=ep.branch_id,
                    connector=ep.connector,
                    url=ep.url,
                    method=ep.method,
                    params=ep.params or {},
                    cursor=ep.cursor or {},
                    active=ep.active,
                    priority=ep.priority,
                    revisit_seconds=ep.revisit_seconds,
                    failure_count=ep.failure_count,
                    last_checked_at=ep.last_checked_at,
                    last_success_at=ep.last_success_at,
                    next_fetch_at=ep.next_fetch_at,
                    metadata_json=ep.metadata or {},
                    created_at=ep.created_at or now,
                    updated_at=now,
                )
                s.add(row)
            else:
                row.active = ep.active
                row.priority = max(row.priority, ep.priority)
                row.params = {**(row.params or {}), **(ep.params or {})}
                row.metadata_json = {**(row.metadata_json or {}), **(ep.metadata or {})}
                if ep.next_fetch_at and not row.next_fetch_at:
                    row.next_fetch_at = ep.next_fetch_at
                row.updated_at = now
            await s.commit()
            return self._endpoint(row)

    async def get_endpoint(self, endpoint_id: str) -> Endpoint | None:
        async with self.sessions() as s:
            row = await s.get(EndpointRow, endpoint_id)
            return self._endpoint(row) if row else None

    async def list_endpoints(self, branch_id: str | None = None, active_only: bool = True) -> list[Endpoint]:
        async with self.sessions() as s:
            q = select(EndpointRow).order_by(EndpointRow.priority.desc())
            if branch_id:
                q = q.where(EndpointRow.branch_id == branch_id)
            if active_only:
                q = q.where(EndpointRow.active.is_(True))
            rows = (await s.scalars(q)).all()
            return [self._endpoint(r) for r in rows]

    async def due_endpoints(self, now: datetime | None = None, limit: int = 50) -> list[Endpoint]:
        now = now or utcnow()
        async with self.sessions() as s:
            q = (
                select(EndpointRow)
                .where(EndpointRow.active.is_(True))
                .where((EndpointRow.next_fetch_at.is_(None)) | (EndpointRow.next_fetch_at <= now))
                .order_by(EndpointRow.priority.desc(), EndpointRow.next_fetch_at.asc())
                .limit(limit)
            )
            rows = (await s.scalars(q)).all()
            return [self._endpoint(r) for r in rows]

    async def update_endpoint_after_fetch(
        self,
        endpoint_id: str,
        *,
        cursor: dict[str, Any] | None = None,
        success: bool,
        next_fetch_at: datetime | None,
        revisit_seconds: int | None = None,
        failure_count: int = 0,
        checked_at: datetime | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> None:
        now = checked_at or utcnow()
        values: dict[str, Any] = {
            "last_checked_at": now,
            "next_fetch_at": next_fetch_at,
            "failure_count": failure_count,
            "updated_at": now,
        }
        if success:
            values["last_success_at"] = now
        if cursor is not None:
            values["cursor"] = cursor
        if revisit_seconds is not None:
            values["revisit_seconds"] = revisit_seconds
        async with self.sessions() as s:
            row = await s.get(EndpointRow, endpoint_id)
            if row is None:
                return
            if metadata:
                row.metadata_json = {**(row.metadata_json or {}), **metadata}
            await s.execute(update(EndpointRow).where(EndpointRow.id == endpoint_id).values(**values))
            await s.commit()

    # ── Captures / documents / signals / opportunities ───────
    async def save_capture(self, event: CaptureEvent) -> bool:
        """Insert capture idempotently. Returns False if it already existed."""
        now = utcnow()
        async with self.sessions() as s:
            existing = await s.scalar(
                select(CaptureRow.id).where(
                    (CaptureRow.idempotency_key == event.idempotency_key) | (CaptureRow.event_id == event.event_id)
                )
            )
            if existing:
                return False
            s.add(
                CaptureRow(
                    id=stable_id("cap", event.event_id),
                    event_id=event.event_id,
                    endpoint_id=event.endpoint_id,
                    origin_id=event.origin_id,
                    instance_id=event.instance_id,
                    branch_id=event.branch_id,
                    connector=event.connector,
                    source_url=event.source_url,
                    external_id=event.external_id,
                    author=event.author or {},
                    title=event.title or "",
                    text=event.text or "",
                    published_at=parse_dt(event.published_at),
                    captured_at=parse_dt(event.captured_at) or now,
                    language=event.language,
                    idempotency_key=event.idempotency_key or event.event_id,
                    raw=event.raw or {},
                    metadata_json=event.metadata or {},
                    created_at=now,
                )
            )
            try:
                await s.commit()
            except IntegrityError:
                await s.rollback()
                return False
            return True

    async def capture_exists(self, idempotency_key: str) -> bool:
        async with self.sessions() as s:
            found = await s.scalar(select(CaptureRow.id).where(CaptureRow.idempotency_key == idempotency_key))
            return found is not None

    async def count_captures(self) -> int:
        async with self.sessions() as s:
            return int(await s.scalar(select(func.count()).select_from(CaptureRow)) or 0)

    async def save_document(self, doc: ExtractedDocument) -> bool:
        now = utcnow()
        async with self.sessions() as s:
            existing = await s.scalar(select(DocumentRow.id).where(DocumentRow.capture_id == stable_id("cap", doc.event_id)))
            if existing:
                return False
            s.add(
                DocumentRow(
                    id=doc.document_id,
                    capture_id=stable_id("cap", doc.event_id),
                    event_id=doc.event_id,
                    source_url=doc.source_url,
                    title=doc.title,
                    text=doc.text,
                    author=doc.author or {},
                    published_at=parse_dt(doc.published_at),
                    captured_at=parse_dt(doc.captured_at),
                    language=doc.language,
                    structured=doc.structured or {},
                    attachments=doc.attachments or [],
                    extractor=doc.extractor,
                    extractor_chain=doc.extractor_chain or [],
                    content_hash=doc.content_hash,
                    metadata_json=doc.metadata or {},
                    created_at=now,
                )
            )
            try:
                await s.commit()
            except IntegrityError:
                await s.rollback()
                return False
            return True

    async def save_signal(self, sig: SignalAnalysis) -> None:
        now = utcnow()
        async with self.sessions() as s:
            row = await s.get(SignalRow, sig.signal_id)
            data = dict(
                language=sig.language,
                keywords=sig.keywords or [],
                service_scores=sig.service_scores or {},
                prescreen_pass=sig.prescreen_pass,
                prescreen_score=sig.prescreen_score,
                negated=sig.negated,
                embedding_score=sig.embedding_score,
                rerank_score=sig.rerank_score,
                llm_verdict=sig.llm_verdict,
                tier_reached=sig.tier_reached,
                tier_trace=sig.tier_trace or [],
                status=sig.status,
            )
            if row is None:
                s.add(SignalRow(id=sig.signal_id, event_id=sig.event_id, created_at=now, **data))
            else:
                for k, v in data.items():
                    setattr(row, k, v)
            await s.commit()

    async def save_opportunity(self, opp: Opportunity) -> str:
        now = utcnow()
        async with self.sessions() as s:
            row = await s.get(OpportunityRow, opp.id)
            data = dict(
                capture_id=opp.capture_id,
                origin_id=opp.origin_id,
                owner_name=opp.owner_name,
                business_name=opp.business_name,
                business_type=opp.business_type,
                country_code=opp.country_code,
                language=opp.language,
                need_summary=opp.need_summary,
                service_id=opp.service_id,
                evidence_quote=opp.evidence_quote,
                source_url=opp.source_url,
                published_at=parse_dt(opp.published_at),
                discovered_at=parse_dt(opp.discovered_at) or now,
                relation_evidence=opp.relation_evidence,
                contacts=opp.contacts or [],
                quality_score=opp.quality_score,
                confidence=opp.confidence,
                reasons=opp.reasons or [],
                gaps=opp.gaps or [],
                status=opp.status,
                metadata_json=opp.metadata or {},
                updated_at=now,
            )
            if row is None:
                s.add(OpportunityRow(id=opp.id, created_at=now, **data))
            else:
                for k, v in data.items():
                    setattr(row, k, v)
            await s.commit()
            return opp.id

    async def list_opportunities(self, status: str | None = None, limit: int = 100) -> list[Opportunity]:
        async with self.sessions() as s:
            q = select(OpportunityRow).order_by(OpportunityRow.quality_score.desc(), OpportunityRow.created_at.desc()).limit(limit)
            if status:
                q = q.where(OpportunityRow.status == status)
            rows = (await s.scalars(q)).all()
            return [self._opportunity(r) for r in rows]

    async def get_opportunity(self, opp_id: str) -> Opportunity | None:
        async with self.sessions() as s:
            row = await s.get(OpportunityRow, opp_id)
            return self._opportunity(row) if row else None

    # ── Source yield (feedback loop 3) ───────────────────────
    async def record_yield(
        self,
        origin_id: str,
        branch_id: str | None = None,
        *,
        pages: int = 0,
        signals: int = 0,
        unique_leads: int = 0,
        qualified: int = 0,
        valid_contacts: int = 0,
        signal_at: datetime | None = None,
    ) -> SourceYieldRow:
        now = utcnow()
        bid = branch_id or ""
        async with self.sessions() as s:
            row = await s.get(SourceYieldRow, (origin_id, bid))
            if row is None:
                row = SourceYieldRow(
                    origin_id=origin_id,
                    branch_id=bid,
                    pages_fetched=0,
                    signals_count=0,
                    unique_leads=0,
                    qualified_leads=0,
                    valid_contacts=0,
                    updated_at=now,
                )
                s.add(row)
            row.pages_fetched += pages
            row.signals_count += signals
            row.unique_leads += unique_leads
            row.qualified_leads += qualified
            row.valid_contacts += valid_contacts
            if signal_at is not None:
                row.last_signal_at = signal_at
            row.updated_at = now
            await s.commit()
            return row

    async def list_source_yields(self, limit: int = 100) -> list[dict[str, Any]]:
        async with self.sessions() as s:
            rows = (
                await s.scalars(
                    select(SourceYieldRow)
                    .order_by(SourceYieldRow.qualified_leads.desc(), SourceYieldRow.unique_leads.desc())
                    .limit(limit)
                )
            ).all()
            return [
                {
                    "origin_id": r.origin_id,
                    "branch_id": r.branch_id or None,
                    "pages_fetched": r.pages_fetched,
                    "signals_count": r.signals_count,
                    "unique_leads": r.unique_leads,
                    "qualified_leads": r.qualified_leads,
                    "valid_contacts": r.valid_contacts,
                    "last_signal_at": r.last_signal_at,
                    "updated_at": r.updated_at,
                }
                for r in rows
            ]

    # ── Durable local crawl queue ────────────────────────────
    async def enqueue_url(
        self,
        url: str,
        *,
        origin_id: str = "",
        branch_id: str = "",
        endpoint_id: str = "",
        kind: str = "web_page",
        priority: float = 0.5,
        next_run_at: datetime | None = None,
    ) -> bool:
        now = utcnow()
        async with self.sessions() as s:
            existing = await s.scalar(select(CrawlQueueRow.id).where(CrawlQueueRow.url == url))
            if existing:
                return False
            s.add(
                CrawlQueueRow(
                    id=stable_id("q", url),
                    url=url,
                    origin_id=origin_id,
                    branch_id=branch_id,
                    endpoint_id=endpoint_id,
                    kind=kind,
                    priority=priority,
                    status="queued",
                    attempts=0,
                    next_run_at=next_run_at or now,
                    created_at=now,
                    updated_at=now,
                )
            )
            try:
                await s.commit()
            except IntegrityError:
                await s.rollback()
                return False
            return True

    async def lease_urls(self, limit: int = 20, lease_seconds: int = 300, now: datetime | None = None) -> list[dict[str, Any]]:
        now = now or utcnow()
        async with self.sessions() as s:
            rows = (
                await s.scalars(
                    select(CrawlQueueRow)
                    .where(
                        ((CrawlQueueRow.status == "queued") | ((CrawlQueueRow.status == "leased") & (CrawlQueueRow.lease_until <= now)))
                        & (CrawlQueueRow.next_run_at <= now)
                    )
                    .order_by(CrawlQueueRow.priority.desc(), CrawlQueueRow.next_run_at.asc())
                    .limit(limit)
                )
            ).all()
            out = []
            for r in rows:
                r.status = "leased"
                r.lease_until = now + timedelta(seconds=lease_seconds)
                r.attempts += 1
                r.updated_at = now
                out.append({"id": r.id, "url": r.url, "origin_id": r.origin_id, "branch_id": r.branch_id, "endpoint_id": r.endpoint_id, "kind": r.kind, "attempts": r.attempts})
            await s.commit()
            return out

    async def complete_url(self, queue_id: str, *, success: bool, next_run_at: datetime | None = None) -> None:
        now = utcnow()
        async with self.sessions() as s:
            row = await s.get(CrawlQueueRow, queue_id)
            if row is None:
                return
            row.status = "done" if success else "failed"
            row.lease_until = None
            if next_run_at:
                row.status = "queued"
                row.next_run_at = next_run_at
            row.updated_at = now
            await s.commit()

    # ── Runs ─────────────────────────────────────────────────
    async def record_run(self, kind: str, status: str, stats: dict[str, Any], started_at: datetime, finished_at: datetime | None = None) -> str:
        run_id = stable_id("run", kind, started_at.isoformat())
        async with self.sessions() as s:
            row = await s.get(RunRow, run_id)
            if row is None:
                s.add(RunRow(id=run_id, kind=kind, status=status, started_at=started_at, finished_at=finished_at, stats=stats or {}))
            else:
                row.status = status
                row.finished_at = finished_at
                row.stats = stats or {}
            await s.commit()
            return run_id

    async def list_runs(self, limit: int = 20) -> list[dict[str, Any]]:
        async with self.sessions() as s:
            rows = (await s.scalars(select(RunRow).order_by(RunRow.started_at.desc()).limit(limit))).all()
            return [{"id": r.id, "kind": r.kind, "status": r.status, "started_at": r.started_at, "finished_at": r.finished_at, "stats": r.stats} for r in rows]

    # ── Stats ────────────────────────────────────────────────
    async def stats(self) -> dict[str, Any]:
        async with self.sessions() as s:
            async def count(model: Any) -> int:
                return int(await s.scalar(select(func.count()).select_from(model)) or 0)

            opp_by_status: dict[str, int] = {}
            rows = (await s.execute(select(OpportunityRow.status, func.count()).group_by(OpportunityRow.status))).all()
            for status, n in rows:
                opp_by_status[status] = int(n)
            return {
                "version": __version__,
                "origins": await count(OriginRow),
                "instances": await count(InstanceRow),
                "branches": await count(BranchRow),
                "endpoints": await count(EndpointRow),
                "captures": await count(CaptureRow),
                "documents": await count(DocumentRow),
                "signals": await count(SignalRow),
                "opportunities": await count(OpportunityRow),
                "opportunities_by_status": opp_by_status,
                "queued_urls": await count(CrawlQueueRow),
                "runs": await count(RunRow),
            }

    async def purge_test_data(self) -> None:
        """Delete all rows (used by tests and explicit operator reset)."""
        async with self.sessions() as s:
            for model in (
                OpportunityRow, SignalRow, DocumentRow, CaptureRow, CrawlQueueRow,
                SourceYieldRow, EndpointRow, BranchRow, InstanceRow, OriginRow, RunRow,
            ):
                await s.execute(delete(model))
            await s.commit()

    # ── Row → model mappers ──────────────────────────────────
    @staticmethod
    def _origin(r: OriginRow) -> Origin:
        return Origin(
            id=r.id, domain=r.domain, registered_domain=r.registered_domain, scheme=r.scheme, tld=r.tld,
            market=r.market, country_code=r.country_code, discovered_via=r.discovered_via,
            discovered_from=r.discovered_from, priority=r.priority, metadata=r.metadata_json or {},
            created_at=_aware(r.created_at), updated_at=_aware(r.updated_at),
        )

    @staticmethod
    def _instance(r: InstanceRow) -> Instance:
        return Instance(
            id=r.id, origin_id=r.origin_id, base_url=r.base_url, kind=r.kind, platform=r.platform,
            technologies=r.technologies or [], title=r.title, language=r.language, market=r.market,
            priority=r.priority, metadata=r.metadata_json or {}, created_at=_aware(r.created_at), updated_at=_aware(r.updated_at),
        )

    @staticmethod
    def _branch(r: BranchRow) -> Branch:
        return Branch(
            id=r.id, instance_id=r.instance_id, kind=r.kind, url=r.url, discovered_via=r.discovered_via,
            active=r.active, priority=r.priority, metadata=r.metadata_json or {},
            created_at=_aware(r.created_at), updated_at=_aware(r.updated_at),
        )

    @staticmethod
    def _endpoint(r: EndpointRow) -> Endpoint:
        return Endpoint(
            id=r.id, branch_id=r.branch_id, connector=r.connector, url=r.url, method=r.method,
            params=r.params or {}, cursor=r.cursor or {}, active=r.active, priority=r.priority,
            revisit_seconds=r.revisit_seconds, failure_count=r.failure_count,
            last_checked_at=_aware(r.last_checked_at), last_success_at=_aware(r.last_success_at),
            next_fetch_at=_aware(r.next_fetch_at), metadata=r.metadata_json or {},
            created_at=_aware(r.created_at), updated_at=_aware(r.updated_at),
        )

    @staticmethod
    def _opportunity(r: OpportunityRow) -> Opportunity:
        return Opportunity(
            id=r.id, capture_id=r.capture_id, origin_id=r.origin_id, owner_name=r.owner_name,
            business_name=r.business_name, business_type=r.business_type, country_code=r.country_code,
            language=r.language, need_summary=r.need_summary, service_id=r.service_id,
            evidence_quote=r.evidence_quote, source_url=r.source_url, published_at=r.published_at,
            discovered_at=r.discovered_at, relation_evidence=r.relation_evidence, contacts=r.contacts or [],
            quality_score=r.quality_score, confidence=r.confidence, reasons=r.reasons or [], gaps=r.gaps or [],
            status=r.status, metadata=r.metadata_json or {},
        )


def create_repository(settings: Any) -> Repository:
    return Repository(settings.database_url)

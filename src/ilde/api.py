"""ILDE HTTP API (FastAPI): health, opportunities, sources, policies, runs."""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, PlainTextResponse

from . import __version__
from .config import Settings, load_policies
from .connectors import get_connector, registered_connectors
from .connectors.rss_atom import parse_feed_items
from .connectors.websub import verify_signature
from .messaging import create_bus
from .orchestrator import build_pipeline
from .storage import Repository
from .storage.opensearch_store import create_search_index

log = logging.getLogger("ilde.api")


def create_app(settings: Settings | None = None, policies: Any = None, repo: Repository | None = None) -> FastAPI:
    settings = settings or Settings.from_env()
    policies = policies or load_policies(settings.policies_dir or None)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        r = repo or Repository(settings.database_url)
        await r.create_all()
        bus = create_bus(settings)
        try:
            await bus.start()
        except Exception as exc:  # noqa: BLE001
            log.warning("Event bus unavailable at startup (%s); API continues in degraded mode", exc)
        index = create_search_index(settings)
        pipeline = build_pipeline(policies, settings, r, bus=bus, search_index=index)
        try:
            await index.ensure_index()
        except Exception as exc:  # noqa: BLE001
            log.warning("Search index not ready at startup: %s", exc)
        app.state.pipeline = pipeline
        app.state.repo = r
        app.state.bus = bus
        app.state.index = index
        app.state.policies = policies
        app.state.settings = settings
        app.state.owns_repo = repo is None
        try:
            yield
        finally:
            try:
                await pipeline.close()
            except Exception:
                pass
            try:
                await bus.close()
            except Exception:
                pass
            if app.state.owns_repo:
                await r.close()

    app = FastAPI(title="ILDE — Independent Lead Discovery Engine", version=__version__, lifespan=lifespan)

    @app.get("/", response_class=HTMLResponse)
    async def dashboard() -> HTMLResponse:
        """Arabic HTML dashboard of qualified opportunities only (no token needed)."""
        from .report import render_opportunities_html, report_stats_from

        items = await app.state.repo.list_opportunities(status="qualified", limit=200)
        stats = report_stats_from(await app.state.repo.stats(), qualified_fallback=len(items))
        return HTMLResponse(
            render_opportunities_html(
                items,
                title="ILDE — الطلبات المؤهلة",
                stats=stats,
                refresh_seconds=30,
            )
        )

    @app.get("/healthz")
    async def healthz() -> dict[str, Any]:
        return {"status": "ok", "service": "ilde", "version": __version__}

    @app.get("/readyz")
    async def readyz() -> dict[str, Any]:
        r: Repository = app.state.repo
        db_ok = await r.ping()
        bus_ok = await app.state.bus.healthy()
        search_ok = await app.state.index.healthy()
        ok = db_ok and bus_ok and search_ok
        payload = {"status": "ok" if ok else "degraded", "postgres": db_ok, "nats": bus_ok, "opensearch": search_ok}
        if not ok:
            raise HTTPException(status_code=503, detail=payload)
        return payload

    @app.get("/api/stats")
    async def stats() -> dict[str, Any]:
        return await app.state.repo.stats()

    @app.get("/api/opportunities")
    async def opportunities(status: str | None = Query(default=None), limit: int = Query(default=100, ge=1, le=500)) -> dict[str, Any]:
        items = await app.state.repo.list_opportunities(status=status, limit=limit)
        return {"count": len(items), "items": [o.to_dict() for o in items]}

    @app.get("/api/opportunities/{opp_id}")
    async def opportunity(opp_id: str) -> dict[str, Any]:
        opp = await app.state.repo.get_opportunity(opp_id)
        if opp is None:
            raise HTTPException(status_code=404, detail="opportunity not found")
        return opp.to_dict()

    @app.get("/api/sources")
    async def sources(limit: int = Query(default=200, ge=1, le=1000)) -> dict[str, Any]:
        origins = await app.state.repo.list_origins(limit=limit)
        yields = await app.state.repo.list_source_yields(limit=limit)
        return {
            "origins": [o.to_dict() for o in origins],
            "yield": yields,
        }

    @app.get("/api/instances")
    async def instances(origin_id: str | None = None, limit: int = Query(default=200, ge=1, le=1000)) -> dict[str, Any]:
        rows = await app.state.repo.list_instances(origin_id=origin_id, limit=limit)
        return {"count": len(rows), "items": [i.to_dict() for i in rows]}

    @app.get("/api/endpoints")
    async def endpoints(limit: int = Query(default=200, ge=1, le=1000)) -> dict[str, Any]:
        rows = await app.state.repo.list_endpoints()
        return {"count": len(rows[:limit]), "items": [e.to_dict() for e in rows[:limit]]}

    @app.get("/api/branches")
    async def branches(instance_id: str | None = None, limit: int = Query(default=200, ge=1, le=1000)) -> dict[str, Any]:
        rows = await app.state.repo.list_branches(instance_id=instance_id)
        return {"count": len(rows[:limit]), "items": [b.to_dict() for b in rows[:limit]]}

    @app.get("/api/search")
    async def search(q: str = Query(min_length=1, max_length=500), limit: int = Query(default=10, ge=1, le=100)) -> dict[str, Any]:
        """Hybrid text + semantic search over indexed documents (OpenSearch when configured)."""
        vector = None
        embedder = getattr(app.state.pipeline, "embedder", None)
        if embedder is not None and embedder.available:
            try:
                vectors = embedder.embed([q])
                vector = vectors[0] if vectors else None
            except Exception as exc:  # noqa: BLE001
                log.warning("Query embedding failed: %s", exc)
        try:
            hits = await app.state.index.search(q, vector=vector, size=limit)
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status_code=503, detail=f"search index unavailable: {type(exc).__name__}") from exc
        return {"query": q, "count": len(hits), "items": hits}

    @app.get("/api/connectors")
    async def connectors() -> dict[str, Any]:
        return {"connectors": registered_connectors()}

    @app.get("/api/policies")
    async def policies_summary() -> dict[str, Any]:
        return app.state.policies.summary()

    @app.get("/api/runs")
    async def runs(limit: int = Query(default=20, ge=1, le=100)) -> dict[str, Any]:
        return {"items": await app.state.repo.list_runs(limit=limit)}

    # ── WebSub push receiver ─────────────────────────────────
    async def _websub_endpoint(topic: str):
        if not topic:
            return None
        wanted = topic.rstrip("/")
        for ep in await app.state.repo.list_endpoints():
            if ep.connector != "websub":
                continue
            params = ep.params or {}
            candidates = {str(ep.url or "").rstrip("/"), str(params.get("topic") or "").rstrip("/")}
            if wanted in candidates:
                return ep
        return None

    @app.get("/hooks/websub")
    async def websub_verify(request: Request) -> PlainTextResponse:
        """Answer the hub's subscription intent verification with hub.challenge."""
        topic = request.query_params.get("hub.topic", "")
        challenge = request.query_params.get("hub.challenge", "")
        ep = await _websub_endpoint(topic)
        if ep is None or not challenge:
            raise HTTPException(status_code=404, detail="unknown WebSub topic")
        return PlainTextResponse(challenge)

    @app.post("/hooks/websub")
    async def websub_push(request: Request) -> dict[str, Any]:
        """Receive a signed WebSub push, parse the feed and run the pipeline."""
        body = await request.body()
        topic = request.query_params.get("hub.topic", "")
        ep = await _websub_endpoint(topic)
        if ep is None:
            raise HTTPException(status_code=404, detail="unknown WebSub topic")
        secret = str((ep.params or {}).get("secret") or "")
        signature = request.headers.get("x-hub-signature-256") or request.headers.get("x-hub-signature") or ""
        if not verify_signature(secret, body, signature):
            raise HTTPException(status_code=403, detail="invalid WebSub signature")
        items = parse_feed_items(body.decode("utf-8", errors="ignore"))
        pipeline = app.state.pipeline
        chain = await pipeline.registry.chain_for_branch(ep.branch_id)
        connector = get_connector("websub", config={"rsshub_base": app.state.settings.rsshub_url})
        outcomes: list[dict[str, Any]] = []
        for item in items:
            event = connector.build_event(
                item,
                ep,
                origin_id=chain.origin.id if chain.origin else "",
                instance_id=chain.instance.id if chain.instance else "",
                branch_id=ep.branch_id,
            )
            outcomes.append(await pipeline.process_capture(event))
        return {"accepted": len(items), "outcomes": outcomes}

    return app


# uvicorn ilde.api:app --host 0.0.0.0 --port 8080
app = create_app()

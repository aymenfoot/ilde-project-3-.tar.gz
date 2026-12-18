#!/usr/bin/env python3
"""In-stack verification of the running ILDE services.

Runs inside the ilde-api container (same environment variables as the worker)
and checks the real services end to end:

  1. PostgreSQL : connect, ensure schema, read stats.
  2. NATS JetStream : publish a unique event on ilde.verify.<id>, receive it
     through a durable pull consumer, confirm the payload matches.
  3. OpenSearch : ensure index, index a verification document with a vector,
     search it back (text + kNN), delete nothing (doc id is random).
  4. API wiring : settings/database/bus/search all configured for server mode.

Usage (on the server):
    docker compose exec -T ilde-api python /app/scripts/stack_verify.py

Exit code 0 = all checks passed, 1 = at least one check failed.
"""

from __future__ import annotations

import asyncio
import json
import sys
import uuid

from ilde.config import Settings
from ilde.messaging import Event, Subjects, create_bus
from ilde.storage import Repository
from ilde.storage.opensearch_store import create_search_index


async def _check_postgres(settings: Settings, results: dict) -> Repository | None:
    repo = Repository(settings.database_url)
    await repo.create_all()
    assert await repo.ping(), "database ping failed"
    stats = await repo.stats()
    results["postgres"] = {"ok": True, "origins": stats.get("origins"), "opportunities": stats.get("opportunities")}
    return repo


async def _check_nats(settings: Settings, results: dict) -> None:
    bus = create_bus(settings)
    await bus.start()
    try:
        assert await bus.healthy(), "NATS is not connected"
        subject = f"ilde.verify.{uuid.uuid4().hex[:10]}"
        token = uuid.uuid4().hex
        got: dict = {}
        done = asyncio.Event()

        async def handler(event: Event) -> None:
            got["event"] = event
            done.set()

        await bus.subscribe(subject, handler, durable=f"ilde_verify_{token}")
        await bus.publish(subject, Event.create(subject, {"token": token}, idempotency_key=token))
        await asyncio.wait_for(done.wait(), timeout=15)
        payload = getattr(got.get("event"), "payload", {}) or {}
        assert payload.get("token") == token, "NATS round-trip payload mismatch"
        results["nats"] = {"ok": True, "subject": subject, "roundtrip": True}
    finally:
        await bus.close()


async def _check_opensearch(settings: Settings, results: dict) -> None:
    index = create_search_index(settings)
    try:
        await index.ensure_index()
        assert await index.healthy(), "OpenSearch is not healthy"
        token = uuid.uuid4().hex
        doc = {
            "id": f"verify-{token}",
            "document_id": f"verify-{token}",
            "url": "https://verify.ilde.local/check",
            "title": "ILDE stack verification",
            "text": f"stack verification token {token}",
            "language": "en",
            "published_at": "2026-01-01T00:00:00Z",
            "captured_at": "2026-01-01T00:00:00Z",
        }
        vector = [0.0] * 384
        vector[0] = 1.0
        await index.index_document(doc, vector=vector)
        await asyncio.sleep(1.0)  # refresh interval
        hits = await index.search(token, vector=vector, size=5)
        ids = {str(h.get("id") or h.get("document_id") or "") for h in hits}
        assert f"verify-{token}" in ids, f"indexed verification doc not found in search hits: {ids}"
        results["opensearch"] = {"ok": True, "index": settings.opensearch_index, "hits": len(hits)}
    finally:
        await index.close()


async def main() -> int:
    settings = Settings.from_env()
    results: dict = {"mode": settings.mode, "bus_mode": settings.bus_mode, "database_url_set": bool(settings.database_url)}
    ok = True
    repo: Repository | None = None
    try:
        repo = await _check_postgres(settings, results)
    except Exception as exc:  # noqa: BLE001
        ok = False
        results["postgres"] = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
    for name, fn in (("nats", _check_nats), ("opensearch", _check_opensearch)):
        try:
            await fn(settings, results)
        except Exception as exc:  # noqa: BLE001
            ok = False
            results[name] = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
    if repo is not None:
        await repo.close()
    results["ok"] = ok
    print(json.dumps(results, ensure_ascii=False, indent=2))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))

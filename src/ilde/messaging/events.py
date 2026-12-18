"""Event envelope and subject names shared by workers, NATS and the API."""

from __future__ import annotations

import json
import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime
from typing import Any

from ..utils import parse_dt, to_iso, utcnow


class Subjects:
    DISCOVERY_CANDIDATE = "ilde.discovery.candidate"
    INSPECTION_DONE = "ilde.inspection.done"
    CAPTURE = "ilde.capture"
    DOCUMENT = "ilde.document"
    SIGNAL = "ilde.signal"
    OPPORTUNITY = "ilde.opportunity"
    DEADLETTER = "ilde.deadletter"
    RUN_FINISHED = "ilde.run.finished"
    ALL = "ilde.>"


@dataclass
class Event:
    subject: str
    payload: dict[str, Any]
    id: str = field(default_factory=lambda: uuid.uuid4().hex)
    type: str = "event"
    occurred_at: str = field(default_factory=lambda: to_iso(utcnow()) or "")
    idempotency_key: str = ""
    source: str = "ilde"
    schema_version: int = 1

    def __post_init__(self) -> None:
        if not self.idempotency_key:
            self.idempotency_key = self.id

    @classmethod
    def create(cls, subject: str, payload: dict[str, Any], *, type: str | None = None, idempotency_key: str = "") -> "Event":
        return cls(subject=subject, payload=payload, type=type or subject.rsplit(".", 1)[-1], idempotency_key=idempotency_key)

    @property
    def occurred_dt(self) -> datetime | None:
        return parse_dt(self.occurred_at)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    def to_json(self) -> bytes:
        return json.dumps(self.to_dict(), ensure_ascii=False, default=str).encode("utf-8")

    @classmethod
    def from_json(cls, data: bytes | str) -> "Event":
        raw = json.loads(data.decode("utf-8") if isinstance(data, bytes) else data)
        return cls(
            id=str(raw.get("id") or uuid.uuid4().hex),
            subject=str(raw.get("subject") or ""),
            type=str(raw.get("type") or "event"),
            occurred_at=str(raw.get("occurred_at") or to_iso(utcnow())),
            idempotency_key=str(raw.get("idempotency_key") or raw.get("id") or ""),
            payload=raw.get("payload") or {},
            source=str(raw.get("source") or "ilde"),
            schema_version=int(raw.get("schema_version") or 1),
        )

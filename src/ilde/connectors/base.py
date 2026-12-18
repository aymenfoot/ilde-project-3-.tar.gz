"""Connector contracts and registry.

A new source family is added by subclassing Connector and registering it:
    @register_connector("my_family")
    class MyConnector(Connector): ...
No core engine file needs to change.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any, Callable, TypeVar

from ..models import CaptureEvent, Endpoint
from ..utils import parse_dt, sha256_text, stable_id, to_iso, utcnow

C = TypeVar("C", bound="Connector")


@dataclass
class FetchedItem:
    """Connector-neutral item before it becomes a CaptureEvent."""

    external_id: str = ""
    url: str = ""
    title: str = ""
    text: str = ""
    author: dict[str, Any] = field(default_factory=dict)
    published_at: str | None = None
    language: str | None = None
    raw: dict[str, Any] = field(default_factory=dict)
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass
class FetchResult:
    items: list[FetchedItem] = field(default_factory=list)
    next_cursor: dict[str, Any] = field(default_factory=dict)
    not_modified: bool = False
    metadata: dict[str, Any] = field(default_factory=dict)


class Connector(ABC):
    """One connector per source family. Must be stateless across fetches."""

    family: str = "base"
    display_name: str = "Base connector"

    def __init__(self, *, config: dict[str, Any] | None = None, http_client: Any = None):
        self.config = config or {}
        self.http = http_client

    @abstractmethod
    async def fetch(self, endpoint: Endpoint, cursor: dict[str, Any] | None = None) -> FetchResult:
        """Fetch new content from one endpoint and return a resumable cursor."""

    def build_event(
        self,
        item: FetchedItem,
        endpoint: Endpoint,
        *,
        origin_id: str = "",
        instance_id: str = "",
        branch_id: str = "",
    ) -> CaptureEvent:
        """Normalise a fetched item into the unified CaptureEvent."""
        captured = to_iso(utcnow()) or ""
        published = to_iso(parse_dt(item.published_at)) if item.published_at else None
        identity = item.external_id or item.url
        idem_source = f"{self.family}|{endpoint.id}|{identity}|{published or ''}|{item.title[:80]}"
        idem = sha256_text(idem_source)
        event_id = stable_id("evt", self.family, endpoint.id, identity, published or "")
        return CaptureEvent(
            event_id=event_id,
            endpoint_id=endpoint.id,
            origin_id=origin_id,
            instance_id=instance_id,
            branch_id=branch_id,
            connector=self.family,
            source_url=item.url or endpoint.url,
            external_id=item.external_id or item.url,
            author=item.author or {},
            title=item.title or "",
            text=item.text or "",
            published_at=published,
            captured_at=captured,
            language=item.language,
            idempotency_key=idem,
            raw=item.raw or {},
            metadata={**(item.metadata or {}), "cursor_endpoint": endpoint.id},
        )


_REGISTRY: dict[str, type[Connector]] = {}


def register_connector(name: str) -> Callable[[type[C]], type[C]]:
    def decorator(cls: type[C]) -> type[C]:
        if not name or not name.strip():
            raise ValueError("Connector name must be non-empty")
        cls.family = name
        _REGISTRY[name] = cls
        return cls

    return decorator


def get_connector(name: str, **kwargs: Any) -> Connector:
    if name not in _REGISTRY:
        raise KeyError(f"Unknown connector family '{name}'. Registered: {sorted(_REGISTRY)}")
    return _REGISTRY[name](**kwargs)


def registered_connectors() -> dict[str, dict[str, str]]:
    return {name: {"family": cls.family, "display_name": getattr(cls, "display_name", name)} for name, cls in sorted(_REGISTRY.items())}

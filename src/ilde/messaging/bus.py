"""Event bus abstraction with two real backends: NATS JetStream and in-memory."""

from __future__ import annotations

import asyncio
import json
import logging
import re
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable

from .events import Event

log = logging.getLogger("ilde.bus")

Handler = Callable[[Event], Awaitable[None]]


@dataclass
class Subscription:
    subject: str
    handler: Handler
    durable: str | None = None
    queue: str | None = None
    task: asyncio.Task[Any] | None = None
    stats: dict[str, int] = field(default_factory=lambda: {"delivered": 0, "acked": 0, "failed": 0, "duplicates": 0})


class EventBus(ABC):
    """Durable, at-least-once bus with idempotency keys."""

    @abstractmethod
    async def start(self) -> None: ...

    @abstractmethod
    async def close(self) -> None: ...

    @abstractmethod
    async def publish(self, subject: str, event: Event) -> None: ...

    @abstractmethod
    async def subscribe(self, subject: str, handler: Handler, *, durable: str | None = None, queue: str | None = None) -> Subscription: ...

    @abstractmethod
    async def healthy(self) -> bool: ...

    def subscriptions(self) -> list[Subscription]:
        return list(getattr(self, "_subs", []))


class InMemoryBus(EventBus):
    """Local bus used in tests and in single-process local mode.

    It keeps the same contract as JetStream: dedupe by idempotency key,
    at-least-once handler invocation, and failed handlers are retried.
    """

    def __init__(self) -> None:
        self._subs: list[Subscription] = []
        self._seen: set[str] = set()
        self.published: list[Event] = []
        self.dead_letters: list[tuple[Event, str]] = []
        self.max_retries = 2

    async def start(self) -> None:
        return None

    async def close(self) -> None:
        for sub in self._subs:
            if sub.task and not sub.task.done():
                sub.task.cancel()

    async def publish(self, subject: str, event: Event) -> None:
        self.published.append(event)
        for sub in list(self._subs):
            if not _match(subject, sub.subject):
                continue
            if event.idempotency_key in self._seen and sub.durable:
                sub.stats["duplicates"] += 1
                continue
            await self._deliver(sub, event, subject)

    async def _deliver(self, sub: Subscription, event: Event, subject: str) -> None:
        last_error: Exception | None = None
        for _ in range(self.max_retries + 1):
            try:
                await sub.handler(event)
                sub.stats["delivered"] += 1
                sub.stats["acked"] += 1
                if sub.durable:
                    self._seen.add(event.idempotency_key)
                return
            except Exception as exc:  # noqa: BLE001 - retry and dead-letter
                last_error = exc
                sub.stats["failed"] += 1
        self.dead_letters.append((event, str(last_error)))

    async def subscribe(self, subject: str, handler: Handler, *, durable: str | None = None, queue: str | None = None) -> Subscription:
        sub = Subscription(subject=subject, handler=handler, durable=durable, queue=queue)
        self._subs.append(sub)
        return sub

    async def healthy(self) -> bool:
        return True


def _match(subject: str, pattern: str) -> bool:
    if pattern in (subject, ">", "#"):
        return True
    parts: list[str] = []
    for part in pattern.split("."):
        if part == ">":
            parts.append(".*")
        elif part == "*":
            parts.append(r"[^.]+")
        else:
            parts.append(re.escape(part))
    return re.match("^" + r"\.".join(parts) + "$", subject) is not None


def _sanitize_durable(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9_-]", "_", name)[:120]


class NatsJetStreamBus(EventBus):
    """NATS JetStream backend (nats-py). Durable consumers, explicit acks, dedupe headers."""

    def __init__(self, url: str, stream: str = "ILDE", subjects: list[str] | None = None, connect_timeout: float = 5.0):
        self.url = url
        self.stream = stream
        self.stream_subjects = subjects or ["ilde.>"]
        self.connect_timeout = connect_timeout
        self._nc: Any = None
        self._js: Any = None
        self._subs: list[Subscription] = []

    async def start(self) -> None:
        import nats
        from nats.js.api import RetentionPolicy, StreamConfig
        from nats.js.errors import NotFoundError

        self._nc = await nats.connect(self.url, connect_timeout=self.connect_timeout, max_reconnect_attempts=-1)
        self._js = self._nc.jetstream()
        try:
            await self._js.stream_info(self.stream)
        except NotFoundError:
            await self._js.add_stream(
                StreamConfig(
                    name=self.stream,
                    subjects=self.stream_subjects,
                    retention=RetentionPolicy.LIMITS,
                    duplicate_window=3600,  # seconds; Nats-Msg-Id dedupe window
                )
            )
        except Exception:
            # Some servers return a generic error when the stream is missing.
            try:
                await self._js.stream_info(self.stream)
            except Exception:
                await self._js.add_stream(StreamConfig(name=self.stream, subjects=self.stream_subjects, retention=RetentionPolicy.LIMITS, duplicate_window=3600))

    async def close(self) -> None:
        for sub in self._subs:
            if sub.task and not sub.task.done():
                sub.task.cancel()
        if self._nc is not None:
            try:
                await self._nc.drain()
            finally:
                self._nc = None

    async def publish(self, subject: str, event: Event) -> None:
        if self._js is None:
            raise RuntimeError("NATS bus is not started")
        await self._js.publish(
            subject,
            event.to_json(),
            headers={"Nats-Msg-Id": event.idempotency_key, "X-ILDE-Event-Id": event.id},
        )

    async def subscribe(self, subject: str, handler: Handler, *, durable: str | None = None, queue: str | None = None) -> Subscription:
        if self._js is None:
            raise RuntimeError("NATS bus is not started")
        from nats.js.api import AckPolicy, ConsumerConfig, DeliverPolicy

        sub = Subscription(subject=subject, handler=handler, durable=durable, queue=queue)
        durable_name = _sanitize_durable(durable or f"sub_{subject}")
        cfg = ConsumerConfig(ack_policy=AckPolicy.EXPLICIT, deliver_policy=DeliverPolicy.ALL, filter_subject=subject, durable_name=durable_name)
        psub = await self._js.pull_subscribe(subject, durable=durable_name, stream=self.stream, config=cfg)

        async def _loop() -> None:
            while True:
                try:
                    msgs = await psub.fetch(batch=20, timeout=2)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:  # timeout when idle, or reconnect
                    name = type(exc).__name__
                    if "Timeout" not in name and "NoMessages" not in name:
                        log.warning("JetStream fetch failed: %s", exc)
                        await asyncio.sleep(1)
                    continue
                for msg in msgs:
                    try:
                        event = Event.from_json(msg.data)
                        await handler(event)
                        await msg.ack()
                        sub.stats["delivered"] += 1
                        sub.stats["acked"] += 1
                    except Exception as exc:  # noqa: BLE001
                        log.exception("Handler failed for %s: %s", msg.subject, exc)
                        sub.stats["failed"] += 1
                        try:
                            await msg.nak(delay=5)
                        except Exception:
                            pass

        sub.task = asyncio.create_task(_loop(), name=f"js:{durable_name}")
        self._subs.append(sub)
        return sub

    async def healthy(self) -> bool:
        if self._nc is None:
            return False
        try:
            return bool(self._nc.is_connected)
        except Exception:
            return False


def create_bus(settings: Any) -> EventBus:
    if getattr(settings, "bus_mode", "memory") == "nats":
        return NatsJetStreamBus(settings.nats_url)
    return InMemoryBus()

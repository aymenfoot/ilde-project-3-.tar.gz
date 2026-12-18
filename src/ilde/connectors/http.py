"""Shared HTTP helper for connectors and probes."""

from __future__ import annotations

import logging
from typing import Any

import httpx

log = logging.getLogger("ilde.http")

DEFAULT_UA = "ILDE-Crawler/1.0 (+https://ilde.local/bot; polite research crawler)"


class HttpFetcher:
    """Thin async HTTP wrapper with a shared client and polite headers."""

    def __init__(self, *, user_agent: str = DEFAULT_UA, timeout: float = 20.0, client: httpx.AsyncClient | None = None):
        self.user_agent = user_agent
        self.timeout = timeout
        self._owns_client = client is None
        self.client = client or httpx.AsyncClient(
            timeout=httpx.Timeout(timeout),
            follow_redirects=True,
            headers={"User-Agent": user_agent, "Accept": "*/*"},
        )

    async def get(self, url: str, *, params: dict[str, Any] | None = None, headers: dict[str, str] | None = None) -> httpx.Response:
        merged = {"User-Agent": self.user_agent}
        if headers:
            merged.update(headers)
        return await self.client.get(url, params=params, headers=merged)

    async def post(self, url: str, *, data: Any = None, json: Any = None, headers: dict[str, str] | None = None, content: bytes | None = None) -> httpx.Response:
        merged = {"User-Agent": self.user_agent}
        if headers:
            merged.update(headers)
        return await self.client.post(url, data=data, json=json, content=content, headers=merged)

    async def close(self) -> None:
        if self._owns_client:
            await self.client.aclose()

"""SearXNG JSON API client (live, multi-engine web discovery)."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any

import httpx

log = logging.getLogger("ilde.discovery.searxng")


@dataclass
class SearchResult:
    url: str
    title: str = ""
    snippet: str = ""
    engine: str = ""
    language: str | None = None
    published_at: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)


class SearXNGError(RuntimeError):
    pass


class SearXNGClient:
    def __init__(self, base_url: str, *, timeout: float = 20.0, client: httpx.AsyncClient | None = None):
        self.base_url = (base_url or "").rstrip("/")
        self._owns_client = client is None
        self.client = client or httpx.AsyncClient(timeout=httpx.Timeout(timeout), follow_redirects=True)

    async def search(
        self,
        query: str,
        *,
        categories: list[str] | str | None = None,
        language: str | None = None,
        pageno: int = 1,
        time_range: str | None = None,
        limit: int = 20,
    ) -> list[SearchResult]:
        if not self.base_url:
            return []
        params: dict[str, Any] = {"q": query, "format": "json", "pageno": pageno}
        if categories:
            params["categories"] = ",".join(categories) if isinstance(categories, (list, tuple)) else categories
        if language:
            params["language"] = language
        if time_range:
            params["time_range"] = time_range
        resp = await self.client.get(f"{self.base_url}/search", params=params)
        if resp.status_code == 403:
            raise SearXNGError("SearXNG returned 403; enable 'json' in server.formats in settings.yml")
        if resp.status_code >= 400:
            raise SearXNGError(f"SearXNG HTTP {resp.status_code}: {resp.text[:200]}")
        try:
            payload = resp.json()
        except ValueError as exc:
            raise SearXNGError("SearXNG did not return JSON") from exc
        results: list[SearchResult] = []
        for raw in (payload.get("results") or [])[:limit]:
            url = str(raw.get("url") or "").strip()
            if not url:
                continue
            results.append(
                SearchResult(
                    url=url,
                    title=str(raw.get("title") or ""),
                    snippet=str(raw.get("content") or ""),
                    engine=str(raw.get("engine") or ""),
                    language=language,
                    published_at=raw.get("publishedDate") or raw.get("pubdate"),
                    metadata={k: raw.get(k) for k in ("engines", "score", "category") if raw.get(k) is not None},
                )
            )
        return results

    async def close(self) -> None:
        if self._owns_client:
            await self.client.aclose()

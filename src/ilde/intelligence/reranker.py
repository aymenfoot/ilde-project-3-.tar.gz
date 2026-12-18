"""Reranker client for a local Qwen3-Reranker-8B server (OpenAI/vLLM-compatible)."""

from __future__ import annotations

import logging
from typing import Any

import httpx

log = logging.getLogger("ilde.intelligence.reranker")


class Reranker:
    def __init__(self, base_url: str = "", model: str = "Qwen/Qwen3-Reranker-8B", *, request_path: str = "/v1/rerank", timeout: float = 60.0, client: httpx.AsyncClient | None = None, api_key: str = ""):
        self.base_url = (base_url or "").rstrip("/")
        self.model = model
        self.request_path = request_path
        self.timeout = timeout
        self.api_key = api_key
        self._owns_client = client is None
        self.client = client or httpx.AsyncClient(timeout=httpx.Timeout(timeout))

    @property
    def available(self) -> bool:
        return bool(self.base_url)

    async def rerank(self, query: str, documents: list[str], *, top_n: int | None = None) -> list[dict[str, Any]] | None:
        if not self.available or not documents:
            return None
        url = f"{self.base_url}{self.request_path}"
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        body: dict[str, Any] = {"model": self.model, "query": query, "documents": documents}
        if top_n:
            body["top_n"] = top_n
        try:
            resp = await self.client.post(url, json=body, headers=headers, timeout=self.timeout)
            if resp.status_code >= 400:
                log.warning("Reranker HTTP %s: %s", resp.status_code, resp.text[:200])
                return None
            data = resp.json()
            results = data.get("results") if isinstance(data, dict) else None
            if isinstance(results, list):
                return [{"index": int(r.get("index", i)), "relevance_score": float(r.get("relevance_score", 0.0))} for i, r in enumerate(results)]
            return None
        except Exception as exc:  # noqa: BLE001
            log.warning("Reranker failed: %s", exc)
            return None

    async def score_single(self, query: str, document: str) -> float | None:
        results = await self.rerank(query, [document], top_n=1)
        if not results:
            return None
        return float(results[0]["relevance_score"])

    async def close(self) -> None:
        if self._owns_client:
            await self.client.aclose()

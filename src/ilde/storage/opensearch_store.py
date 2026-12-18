"""OpenSearch content index (BM25 + kNN hybrid) with an in-memory local fallback."""

from __future__ import annotations

import logging
import math
import re
from abc import ABC, abstractmethod
from collections import Counter
from typing import Any

log = logging.getLogger("ilde.search")


class SearchIndex(ABC):
    @abstractmethod
    async def ensure_index(self) -> None: ...

    @abstractmethod
    async def index_document(self, doc: dict[str, Any], vector: list[float] | None = None) -> None: ...

    @abstractmethod
    async def search(self, query: str, *, vector: list[float] | None = None, size: int = 10) -> list[dict[str, Any]]: ...

    @abstractmethod
    async def healthy(self) -> bool: ...

    async def close(self) -> None:
        return None


class InMemorySearchIndex(SearchIndex):
    """Deterministic local index for tests and single-process mode."""

    def __init__(self) -> None:
        self.docs: dict[str, dict[str, Any]] = {}
        self.vectors: dict[str, list[float]] = {}

    async def ensure_index(self) -> None:
        return None

    async def index_document(self, doc: dict[str, Any], vector: list[float] | None = None) -> None:
        doc_id = str(doc.get("document_id") or doc.get("id") or "")
        if not doc_id:
            return
        self.docs[doc_id] = dict(doc)
        if vector:
            self.vectors[doc_id] = list(vector)

    async def search(self, query: str, *, vector: list[float] | None = None, size: int = 10) -> list[dict[str, Any]]:
        terms = re.findall(r"[\w']+", (query or "").lower())
        scored: list[tuple[float, dict[str, Any]]] = []
        for doc_id, doc in self.docs.items():
            text = f"{doc.get('title', '')} {doc.get('text', '')}".lower()
            score = sum(text.count(t) for t in terms if t) / (1 + len(terms))
            if vector and doc_id in self.vectors:
                score += max(0.0, _cosine(vector, self.vectors[doc_id]))
            if score > 0:
                scored.append((score, doc))
        scored.sort(key=lambda x: x[0], reverse=True)
        return [{**doc, "_score": score} for score, doc in scored[:size]]

    async def healthy(self) -> bool:
        return True


def _cosine(a: list[float], b: list[float]) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    return dot / (na * nb) if na and nb else 0.0


OPENSEARCH_MAPPING: dict[str, Any] = {
    "settings": {
        "index": {
            "knn": True,
            "number_of_shards": 1,
            "number_of_replicas": 0,
        }
    },
    "mappings": {
        "properties": {
            "document_id": {"type": "keyword"},
            "event_id": {"type": "keyword"},
            "origin_id": {"type": "keyword"},
            "branch_id": {"type": "keyword"},
            "source_url": {"type": "keyword", "ignore_above": 2048},
            "title": {"type": "text", "fields": {"keyword": {"type": "keyword", "ignore_above": 512}}},
            "text": {"type": "text"},
            "language": {"type": "keyword"},
            "published_at": {"type": "date", "format": "strict_date_optional_time||epoch_millis"},
            "captured_at": {"type": "date", "format": "strict_date_optional_time||epoch_millis"},
            "extractor": {"type": "keyword"},
            "content_hash": {"type": "keyword"},
            "unused": {"type": "text"},
            "embedding": {"type": "knn_vector", "dimension": 384, "method": {"name": "hnsw", "space_type": "cosinesimil", "engine": "lucene"}},
        }
    },
}


class OpenSearchIndex(SearchIndex):
    """OpenSearch backend (opensearch-py). Supports BM25, kNN, and hybrid search."""

    def __init__(self, url: str, index: str = "ilde_documents", *, client: Any = None, timeout: float = 20.0):
        self.url = url.rstrip("/")
        self.index = index
        self.timeout = timeout
        self._client = client
        self._owns = client is None

    @property
    def client(self) -> Any:
        if self._client is None:
            from opensearchpy import AsyncOpenSearch

            self._client = AsyncOpenSearch(hosts=[self.url], timeout=self.timeout, verify_certs=False, ssl_show_warn=False)
        return self._client

    async def ensure_index(self) -> None:
        client = self.client
        exists = await client.indices.exists(index=self.index)
        if not exists:
            await client.indices.create(index=self.index, body=OPENSEARCH_MAPPING)

    async def index_document(self, doc: dict[str, Any], vector: list[float] | None = None) -> None:
        body = dict(doc)
        if vector:
            body["embedding"] = vector
        await self.client.index(index=self.index, id=str(doc.get("document_id")), body=body, refresh=False)

    async def search(self, query: str, *, vector: list[float] | None = None, size: int = 10) -> list[dict[str, Any]]:
        bm25 = {"multi_match": {"query": query, "fields": ["title^2", "text"]}}
        if vector:
            knn = {"knn": {"embedding": {"vector": vector, "k": size}}}
            body = {
                "size": size,
                "query": {"bool": {"should": [bm25, knn], "minimum_should_match": 1}},
                "_source": {"excludes": ["embedding"]},
            }
        else:
            body = {"size": size, "query": bm25, "_source": {"excludes": ["embedding"]}}
        resp = await self.client.search(index=self.index, body=body)
        return [{**hit.get("_source", {}), "_score": hit.get("_score", 0.0)} for hit in resp.get("hits", {}).get("hits", [])]

    async def healthy(self) -> bool:
        try:
            return bool(await self.client.cluster.health(request_timeout=5))
        except Exception as exc:  # noqa: BLE001
            log.debug("OpenSearch unhealthy: %s", exc)
            return False

    async def close(self) -> None:
        if self._owns and self._client is not None:
            try:
                await self._client.close()
            except Exception:
                pass


def create_search_index(settings: Any) -> SearchIndex:
    if getattr(settings, "opensearch_url", ""):
        return OpenSearchIndex(settings.opensearch_url, settings.opensearch_index)
    return InMemorySearchIndex()

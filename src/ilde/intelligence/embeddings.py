"""Semantic embeddings with FastEmbed (local ONNX), optional and graceful."""

from __future__ import annotations

import logging
from typing import Any

log = logging.getLogger("ilde.intelligence.embeddings")


def cosine(a: list[float] | None, b: list[float] | None) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    na = sum(x * x for x in a) ** 0.5
    nb = sum(y * y for y in b) ** 0.5
    return dot / (na * nb) if na and nb else 0.0


class Embedder:
    available: bool = False
    dimension: int = 0

    def embed(self, texts: list[str]) -> list[list[float]]:
        raise NotImplementedError


class NullEmbedder(Embedder):
    available = False

    def embed(self, texts: list[str]) -> list[list[float]]:
        return []


def create_embedder(settings: Any = None) -> Embedder:
    """Build the FastEmbed embedder when installed, otherwise a safe no-op."""
    model = getattr(settings, "embedding_model", "") or "BAAI/bge-small-en-v1.5"
    cache_dir = getattr(settings, "fastembed_cache", "") or None
    try:
        import fastembed  # type: ignore  # noqa: F401
    except ImportError:
        log.info("fastembed is not installed; semantic embeddings are disabled")
        return NullEmbedder()
    emb = FastEmbedder(model_name=model, cache_dir=cache_dir)
    if not emb.available:
        return NullEmbedder()
    log.info("FastEmbed ready: %s", model)
    return emb


class FastEmbedder(Embedder):
    """FastEmbed local embeddings. Model downloads once and runs on CPU."""

    def __init__(self, model_name: str = "BAAI/bge-small-en-v1.5", cache_dir: str | None = None):
        self.model_name = model_name
        self.cache_dir = cache_dir
        self._model: Any = None
        self.available = True
        try:
            from fastembed import TextEmbedding  # type: ignore

            self._model = TextEmbedding(model_name=model_name, cache_dir=cache_dir)
            self.dimension = 384
        except Exception as exc:  # noqa: BLE001
            log.warning("FastEmbed unavailable (%s); semantic embeddings disabled", exc)
            self.available = False

    def embed(self, texts: list[str]) -> list[list[float]]:
        if not self.available or self._model is None:
            return []
        try:
            return [list(map(float, vec)) for vec in self._model.embed(texts)]
        except Exception as exc:  # noqa: BLE001
            log.warning("FastEmbed failed: %s", exc)
            return []

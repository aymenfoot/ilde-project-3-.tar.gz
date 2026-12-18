"""Language identification with Lingua, plus a stopword fallback for local tests."""

from __future__ import annotations

import logging
import re

log = logging.getLogger("ilde.intelligence.language")

_FALLBACK_MARKERS: dict[str, tuple[str, ...]] = {
    "en": (" the ", " and ", " we ", " our ", " need ", " looking ", " website ", " business "),
    "de": (" und ", " wir ", " unsere ", " brauchen ", " website ", " webseite ", " nicht "),
    "fr": (" et ", " nous ", " notre ", " besoin ", " cherche ", " site ", " pour "),
    "nl": (" en ", " wij ", " onze ", " zoek ", " website ", " hebben ", " niet "),
    "es": (" y ", " necesito ", " buscamos ", " nuestro ", " pagina ", " para ", " negocio "),
    "it": (" e ", " cerco ", " abbiamo ", " nostro ", " sito ", " bisogno ", " per "),
}


class LanguageDetector:
    def __init__(self, languages: list[str] | None = None):
        self._detector = None
        codes = languages or ["en", "de", "fr", "nl", "es", "it", "pt", "sv", "da", "fi", "no", "pl", "cs"]
        try:
            from lingua import Language, LanguageDetectorBuilder  # type: ignore

            enum = {l.name.lower(): l for l in Language}
            selected = [enum[c] for c in codes if c in enum]
            if selected:
                self._detector = LanguageDetectorBuilder.from_languages(*selected).with_minimum_relative_distance(0.05).build()
        except Exception as exc:  # noqa: BLE001
            log.debug("Lingua unavailable (%s); using fallback detector", exc)

    def detect(self, text: str | None) -> str | None:
        text = (text or "").strip()
        if len(text) < 12:
            return None
        if self._detector is not None:
            try:
                lang = self._detector.detect_language_of(text[:5000])
                if lang is not None:
                    return lang.iso_code_639_1.name.lower()
            except Exception as exc:  # noqa: BLE001
                log.debug("lingua detect failed: %s", exc)
        return self._fallback(text)

    @staticmethod
    def _fallback(text: str) -> str | None:
        lowered = f" {re.sub(r'\\s+', ' ', text.lower())[:3000]} "
        scores = {code: sum(1 for marker in markers if marker in lowered) for code, markers in _FALLBACK_MARKERS.items()}
        best = max(scores, key=scores.get) if scores else None
        return best if best and scores.get(best, 0) > 0 else None

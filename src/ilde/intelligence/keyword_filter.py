"""Fast keyword screening with FlashText (per service), regex fallback."""

from __future__ import annotations

import logging
import re
from typing import Any

log = logging.getLogger("ilde.intelligence.keywords")


class KeywordMatcher:
    """Return which policy service keywords occur in a text, grouped by service."""

    def __init__(self, keywords_by_service: dict[str, list[str]]):
        self.keywords_by_service = {sid: list(dict.fromkeys(k.lower() for k in kws if k)) for sid, kws in keywords_by_service.items()}
        self._processors: dict[str, Any] = {}
        try:
            from flashtext import KeywordProcessor  # type: ignore

            for sid, kws in self.keywords_by_service.items():
                kp = KeywordProcessor(case_sensitive=False)
                for kw in kws:
                    kp.add_keyword(kw)
                self._processors[sid] = kp
        except Exception as exc:  # noqa: BLE001
            log.debug("FlashText unavailable (%s); using regex fallback", exc)
            self._processors = {}
        self._regexes = {
            sid: re.compile(r"(?<!\w)(" + "|".join(re.escape(k) for k in sorted(kws, key=len, reverse=True)) + r")(?!\w)", re.IGNORECASE)
            for sid, kws in self.keywords_by_service.items()
            if kws
        }

    def match(self, text: str | None) -> dict[str, list[str]]:
        text = text or ""
        if not text.strip():
            return {}
        out: dict[str, list[str]] = {}
        if self._processors:
            for sid, kp in self._processors.items():
                try:
                    found = kp.extract_keywords(text)
                except Exception:  # noqa: BLE001
                    found = []
                if found:
                    out[sid] = sorted({str(f).lower() for f in found})
        else:
            for sid, rx in self._regexes.items():
                found = [m.group(1).lower() for m in rx.finditer(text)]
                if found:
                    out[sid] = sorted(set(found))
        # Always union with regex to catch plural/inflected forms FlashText misses.
        for sid, rx in self._regexes.items():
            extra = {m.group(1).lower() for m in rx.finditer(text)}
            if extra:
                out[sid] = sorted(set(out.get(sid, [])) | extra)
        return out

    def keyword_hits(self, text: str | None) -> dict[str, int]:
        return {sid: len(words) for sid, words in self.match(text).items()}

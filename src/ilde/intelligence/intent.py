"""Intent, negation, and evidence-quote matching from policy patterns."""

from __future__ import annotations

import re
from typing import Any

from ..config import Policies
from ..utils import normalize_text


class IntentMatcher:
    def __init__(self, policies: Policies):
        raw = policies.qualification.get("intent_patterns", {}) or {}
        self.patterns: dict[str, list[re.Pattern[str]]] = {}
        for lang, pats in raw.items():
            compiled = []
            for pat in pats or []:
                try:
                    compiled.append(re.compile(pat, re.IGNORECASE))
                except re.error:
                    compiled.append(re.compile(re.escape(str(pat)), re.IGNORECASE))
            self.patterns[lang] = compiled
        self.negations: list[re.Pattern[str]] = [
            re.compile(re.escape(str(p)), re.IGNORECASE) for p in (policies.qualification.get("negation_patterns") or [])
        ]
        self.exclusions: list[tuple[str, list[re.Pattern[str]]]] = []
        for category, pats in (policies.qualification.get("exclusions") or {}).items():
            self.exclusions.append((category, [re.compile(re.escape(str(p)), re.IGNORECASE) for p in (pats or [])]))

    def is_negated(self, text: str | None) -> bool:
        text = text or ""
        return any(rx.search(text) for rx in self.negations)

    def matches(self, text: str | None, lang: str | None = None) -> list[re.Match[str]]:
        text = text or ""
        langs = [lang] if lang and lang in self.patterns else list(self.patterns.keys())
        out: list[re.Match[str]] = []
        for code in langs:
            for rx in self.patterns.get(code, []):
                out.extend(rx.finditer(text))
        return out

    def has_intent(self, text: str | None, lang: str | None = None) -> bool:
        return bool(self.matches(text, lang))

    def exclusion_hit(self, text: str | None) -> tuple[str, str] | None:
        """Return (category, matched_phrase) for the first strict exclusion."""
        text = text or ""
        for category, regexes in self.exclusions:
            for rx in regexes:
                m = rx.search(text)
                if m:
                    return category, m.group(0)
        return None

    @staticmethod
    def extract_quote(text: str, match: re.Match[str], *, context_chars: int = 120, max_chars: int = 320) -> str:
        """Return the sentence (or window) around an intent match, as it appears in the source."""
        start = max(0, match.start() - context_chars)
        end = min(len(text), match.end() + context_chars)
        window = text[start:end]
        # Prefer a sentence boundary inside the window
        left = max(window.rfind(".", 0, match.start() - start), window.rfind("!", 0, match.start() - start), window.rfind("?", 0, match.start() - start), window.rfind("\n", 0, match.start() - start))
        right_candidates = [i for i in (window.find(".", match.end() - start), window.find("!", match.end() - start), window.find("?", match.end() - start), window.find("\n", match.end() - start)) if i != -1]
        right = min(right_candidates) + 1 if right_candidates else len(window)
        sentence = window[left + 1 if left != -1 else 0 : right].strip()
        if not sentence:
            sentence = window.strip()
        return normalize_text(sentence)[:max_chars]

    def fallback_quote(self, text: str, keywords: list[str], *, max_chars: int = 320) -> str:
        """Pick the sentence that contains the first keyword occurrence."""
        text = text or ""
        lowered = text.lower()
        for kw in keywords or []:
            idx = lowered.find(kw.lower())
            if idx == -1:
                continue
            left = max(text.rfind(".", 0, idx), text.rfind("\n", 0, idx), text.rfind("!", 0, idx), text.rfind("?", 0, idx))
            rights = [i for i in (text.find(".", idx), text.find("\n", idx), text.find("!", idx), text.find("?", idx)) if i != -1]
            right = min(rights) + 1 if rights else min(len(text), idx + max_chars)
            return normalize_text(text[left + 1 if left != -1 else 0 : right])[:max_chars]
        return ""


def normalize_for_quote_check(text: str | None) -> str:
    return re.sub(r"\s+", " ", normalize_text(text or "")).strip().lower()


def quote_in_text(quote: str | None, text: str | None) -> bool:
    q = normalize_for_quote_check(quote)
    if not q or len(q) < 8:
        return False
    return q in normalize_for_quote_check(text)

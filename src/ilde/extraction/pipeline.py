"""Tiered extraction pipeline: Trafilatura → extruct → Scrapling → Tika → builtin.

Each tool has one clear responsibility and every document records which tools
produced its result (extractor + extractor_chain).
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from html.parser import HTMLParser
from typing import Any
from urllib.parse import urljoin

import httpx

from ..models import CaptureEvent, ExtractedDocument
from ..utils import content_hash, normalize_text, parse_dt, stable_id, to_iso, truncate, utcnow

log = logging.getLogger("ilde.extraction")

_HTML_HINT_RE = re.compile(r"<\s*(html|body|article|div|p|br)\b", re.IGNORECASE)
_ATTACHMENT_RE = re.compile(r"""href\s*=\s*["']([^"']+\.(?:pdf|docx?|xlsx?|pptx?|odt|rtf))["']""", re.IGNORECASE)
_HTML_LIKE_TYPES = ("text/html", "application/xhtml", "application/xml", "text/xml")


class _TextExtractor(HTMLParser):
    SKIP = {"script", "style", "noscript", "svg", "template", "head"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._skip_depth = 0
        self.title_parts: list[str] = []
        self._in_title = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "title":
            self._in_title = True
        if tag in self.SKIP:
            self._skip_depth += 1
        if tag in ("p", "div", "br", "li", "h1", "h2", "h3", "h4", "tr", "article", "section"):
            self.parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag == "title":
            self._in_title = False
        if tag in self.SKIP and self._skip_depth > 0:
            self._skip_depth -= 1

    def handle_data(self, data: str) -> None:
        if self._in_title and data.strip():
            self.title_parts.append(data.strip())
        if self._skip_depth == 0 and data.strip():
            self.parts.append(data)

    def text(self) -> str:
        return normalize_text("".join(self.parts))

    def title(self) -> str:
        return normalize_text(" ".join(self.title_parts))


@dataclass
class ExtractionOutput:
    text: str = ""
    title: str = ""
    author: str = ""
    published_at: str | None = None
    language: str | None = None
    structured: dict[str, Any] = field(default_factory=dict)
    attachments: list[dict[str, Any]] = field(default_factory=list)
    extractor: str = "builtin"
    chain: list[str] = field(default_factory=list)


def _builtin_extract(html: str) -> ExtractionOutput:
    parser = _TextExtractor()
    try:
        parser.feed(html or "")
        parser.close()
    except Exception:  # noqa: BLE001 - malformed HTML should never crash the pipeline
        pass
    return ExtractionOutput(text=parser.text()[:500_000], title=parser.title()[:300], extractor="builtin", chain=["builtin"])


def _looks_like_html(event: CaptureEvent) -> bool:
    ctype = str((event.metadata or {}).get("content_type") or "").lower()
    if any(ctype.startswith(t) for t in _HTML_LIKE_TYPES):
        return True
    if event.source_url.lower().endswith((".html", ".htm", "/")):
        return True
    return bool(_HTML_HINT_RE.search(event.text or ""))


def _trafilatura_extract(html: str, url: str) -> tuple[str, dict[str, Any]]:
    try:
        import trafilatura

        doc = trafilatura.bare_extraction(html, url=url, with_metadata=True, include_comments=False, include_tables=True)
        if doc is None:
            return "", {}
        get = (lambda k: doc.get(k)) if isinstance(doc, dict) else (lambda k: getattr(doc, k, None))
        meta = {
            "title": get("title") or "",
            "author": get("author") or "",
            "date": get("date") or "",
            "language": get("language") or "",
            "sitename": get("sitename") or "",
            "description": get("description") or "",
        }
        return normalize_text(get("text") or ""), {k: v for k, v in meta.items() if v}
    except Exception as exc:  # noqa: BLE001
        log.debug("trafilatura failed: %s", exc)
        return "", {}


def _extruct_extract(html: str, url: str) -> dict[str, Any]:
    try:
        import extruct

        data = extruct.extract(html, base_url=url)
        out: dict[str, Any] = {}
        for key in ("json-ld", "microdata", "opengraph", "dublincore"):
            value = data.get(key)
            if value:
                out[key] = value
        return out
    except Exception as exc:  # noqa: BLE001
        log.debug("extruct failed: %s", exc)
        return {}


def _scrapling_extract(html: str) -> str:
    try:
        from scrapling import Selector  # type: ignore

        sel = Selector(html)
        text = sel.get_all_text() if hasattr(sel, "get_all_text") else " ".join(sel.css("body ::text").getall())
        return normalize_text(str(text or ""))
    except Exception as exc:  # noqa: BLE001 - optional tool
        log.debug("scrapling unavailable/failed: %s", exc)
        return ""


class ExtractionPipeline:
    def __init__(self, *, tika_url: str = "", timeout: float = 20.0, client: httpx.AsyncClient | None = None, min_text_chars: int = 60):
        self.tika_url = (tika_url or "").rstrip("/")
        self.timeout = timeout
        self.min_text_chars = min_text_chars
        self._owns_client = client is None
        self.client = client or httpx.AsyncClient(timeout=httpx.Timeout(timeout))

    async def _tika_extract(self, content: bytes, content_type: str = "application/octet-stream") -> str:
        if not self.tika_url:
            return ""
        try:
            resp = await self.client.put(
                f"{self.tika_url}/tika",
                content=content,
                headers={"Accept": "text/plain", "Content-Type": content_type},
            )
            if resp.status_code == 200:
                return normalize_text(resp.text)
        except Exception as exc:  # noqa: BLE001
            log.debug("tika failed: %s", exc)
        return ""

    async def extract(self, event: CaptureEvent) -> ExtractedDocument:
        raw_text = event.text or ""
        url = event.source_url or ""
        chain: list[str] = []
        structured: dict[str, Any] = {}
        attachments: list[dict[str, Any]] = []
        text = ""
        title = event.title or ""
        author = str((event.author or {}).get("display_name") or (event.author or {}).get("handle") or "")
        published_at = event.published_at
        language = event.language
        extractor = "passthrough"

        is_html = _looks_like_html(event)
        if is_html and raw_text.strip():
            chain.append("extruct")
            structured = _extruct_extract(raw_text, url)
            for href in _ATTACHMENT_RE.findall(raw_text):
                absolute = urljoin(url, href)
                attachments.append({"url": absolute, "type": absolute.rsplit(".", 1)[-1].lower()})

            text, meta = _trafilatura_extract(raw_text, url)
            if text:
                chain.append("trafilatura")
                extractor = "trafilatura"
                title = title or str(meta.get("title") or "")
                author = author or str(meta.get("author") or "")
                published_at = published_at or (to_iso(parse_dt(meta["date"])) if meta.get("date") else None)
                language = language or (str(meta["language"]).split("-")[0].lower() if meta.get("language") else None)
            if len(text) < self.min_text_chars:
                # Scrapling adaptive extraction for pages where generic extraction fails.
                alt = _scrapling_extract(raw_text)
                if alt and len(alt) > len(text):
                    chain.append("scrapling")
                    text = alt[:500_000]
                    extractor = "scrapling"
            if len(text) < self.min_text_chars:
                builtin = _builtin_extract(raw_text)
                if len(builtin.text) > len(text):
                    chain.append("builtin")
                    text = builtin.text
                    extractor = "builtin"
                    title = title or builtin.title
            if len(text) < self.min_text_chars:
                tika_text = await self._tika_extract(raw_text.encode("utf-8", errors="ignore"), "text/html")
                if tika_text and len(tika_text) > len(text):
                    chain.append("tika")
                    text = tika_text[:500_000]
                    extractor = "tika"
        elif raw_text.strip():
            text = normalize_text(raw_text)[:500_000]
            chain.append("plain")
            extractor = "plain"
        elif self.tika_url:
            # Non-text attachment or empty body: let Tika try to extract content.
            tika_text = await self._tika_extract(b"", "application/octet-stream")
            if tika_text:
                chain.append("tika")
                text = tika_text[:500_000]
                extractor = "tika"

        doc = ExtractedDocument(
            document_id=stable_id("doc", event.event_id),
            event_id=event.event_id,
            source_url=url,
            title=normalize_text(title)[:300],
            text=text,
            author=dict(event.author or {}, display_name=author) if author else dict(event.author or {}),
            published_at=published_at,
            captured_at=event.captured_at or to_iso(utcnow()),
            language=language,
            structured=structured,
            attachments=attachments,
            extractor=extractor,
            extractor_chain=chain,
            content_hash=content_hash(text),
            metadata={"connector": event.connector, "original_content_type": (event.metadata or {}).get("content_type")},
        )
        return doc

    async def close(self) -> None:
        if self._owns_client:
            await self.client.aclose()

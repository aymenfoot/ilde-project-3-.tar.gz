"""Discovery expansion: outlinks, referrals, sectors, languages and URL extraction."""

from __future__ import annotations

import html as html_lib
import re
from typing import Any
from urllib.parse import urljoin, urlsplit

from ..config import Policies
from ..models import DiscoveryCandidate
from ..scope import discovery_scope_ok
from ..utils import host_of, normalize_url, registrable_domain

_HREF_RE = re.compile(r"""<a\b[^>]*?href\s*=\s*["']([^"'#]+)["'][^>]*>(.*?)</a>""", re.IGNORECASE | re.DOTALL)
_LINK_RE = re.compile(r"""<link\b[^>]*>""", re.IGNORECASE)
_ATTR_RE = re.compile(r'([a-zA-Z-]+)\s*=\s*["\']([^"\']*)["\']')
_LOC_RE = re.compile(r"<loc>\s*(.*?)\s*</loc>", re.IGNORECASE | re.DOTALL)
_SITEMAP_INDEX_RE = re.compile(r"<sitemapindex\b", re.IGNORECASE)
_SKIP_SCHEMES = ("javascript:", "mailto:", "tel:", "data:", "ftp:", "file:")
_SKIP_EXTENSIONS = (".jpg", ".jpeg", ".png", ".gif", ".svg", ".webp", ".ico", ".css", ".js", ".woff", ".woff2", ".ttf", ".mp4", ".mp3", ".zip", ".pdf", ".exe", ".dmg")


def extract_links(html: str, base_url: str = "") -> list[str]:
    """Extract absolute outlinks from HTML, skipping fragments and non-page assets."""
    links: list[str] = []
    seen: set[str] = set()
    for href, _text in _HREF_RE.findall(html or ""):
        href = href.strip()
        if not href or href.startswith("#") or href.lower().startswith(_SKIP_SCHEMES):
            continue
        absolute = urljoin(base_url, href) if base_url else href
        absolute = normalize_url(absolute)
        if not absolute.startswith(("http://", "https://")):
            continue
        path = urlsplit(absolute).path.lower()
        if path.endswith(_SKIP_EXTENSIONS):
            continue
        if absolute not in seen:
            seen.add(absolute)
            links.append(absolute)
    return links


def extract_feed_links(html: str, base_url: str = "") -> list[dict[str, str]]:
    """Extract <link rel=alternate> feeds and rel=hub from HTML."""
    out: list[dict[str, str]] = []
    for tag in _LINK_RE.findall(html or ""):
        attrs = {k.lower(): v for k, v in _ATTR_RE.findall(tag)}
        rel = attrs.get("rel", "").lower()
        href = attrs.get("href", "").strip()
        if not href:
            continue
        absolute = normalize_url(urljoin(base_url, href)) if base_url else href
        if "alternate" in rel and any(t in attrs.get("type", "").lower() for t in ("rss", "atom", "xml", "json")):
            out.append({"rel": "alternate", "type": attrs.get("type", ""), "href": absolute})
        elif rel == "hub":
            out.append({"rel": "hub", "href": absolute})
        elif rel == "self":
            out.append({"rel": "self", "type": attrs.get("type", ""), "href": absolute})
    return out


def is_sitemap_index(xml_text: str) -> bool:
    return bool(_SITEMAP_INDEX_RE.search(xml_text or ""))


def extract_sitemap_locs(xml_text: str, base_url: str = "", *, limit: int = 500) -> list[str]:
    """Extract <loc> URLs from a sitemap or sitemap index, keeping order and dedupe."""
    out: list[str] = []
    seen: set[str] = set()
    for raw in _LOC_RE.findall(xml_text or ""):
        value = html_lib.unescape(raw.strip())
        if not value:
            continue
        absolute = normalize_url(urljoin(base_url, value) if base_url else value)
        if not absolute.startswith(("http://", "https://")):
            continue
        if absolute in seen:
            continue
        seen.add(absolute)
        out.append(absolute)
        if len(out) >= limit:
            break
    return out


def expansion_candidates(html: str, base_url: str, policies: Policies, *, max_links: int = 60, max_new_origins: int = 8) -> list[DiscoveryCandidate]:
    """Feedback loop 1: turn links on a captured page into new origin candidates."""
    base_domain = registrable_domain(host_of(base_url))
    candidates: list[DiscoveryCandidate] = []
    seen_domains: set[str] = set()
    for link in extract_links(html, base_url)[:max_links]:
        host = host_of(link)
        domain = registrable_domain(host)
        if not domain or domain == base_domain:
            continue
        if domain in seen_domains:
            continue
        ok, market, _reason = discovery_scope_ok(domain, policies)
        if not ok:
            continue
        seen_domains.add(domain)
        candidates.append(
            DiscoveryCandidate(
                url=link,
                domain=host,
                source="referral",
                market=market,
                metadata={"referrer": base_url, "target_domain": domain},
            )
        )
        if len(candidates) >= max_new_origins:
            break
    return candidates


# Localized "looking for / need / recommend" phrases so sector queries read
# naturally in each market language instead of English-only templates.
_INTENT_PHRASES: dict[str, str] = {
    "en": '"looking for" OR "need" OR "recommend"',
    "de": '"suche" OR "brauche" OR "empfehlung"',
    "fr": '"cherche" OR "besoin" OR "recommandation"',
    "nl": '"zoek" OR "nodig" OR "aanbeveling"',
    "es": '"busco" OR "necesito" OR "recomendacion"',
    "it": '"cerco" OR "bisogno" OR "consiglio"',
    "pt": '"procuro" OR "preciso" OR "recomendacao"',
}


def sector_queries(policies: Policies, languages: list[str] | None = None) -> list[tuple[str, str]]:
    """Build (language, query) pairs from sector × service keyword templates."""
    cfg = policies.discovery.get("search", {}) or {}
    langs = languages or policies.preferred_languages
    sectors = cfg.get("sectors") or []
    keywords_by_service = policies.service_keys_by_id()
    pairs: list[tuple[str, str]] = []
    for lang in langs:
        if lang in policies.excluded_languages:
            continue
        phrase = _INTENT_PHRASES.get(lang, _INTENT_PHRASES["en"])
        for service_id in keywords_by_service:
            lang_words = [
                w
                for svc in policies.service_list
                if svc.get("id") == service_id
                for w in (svc.get("keywords") or {}).get(lang, [])
            ]
            if not lang_words:
                continue
            word = lang_words[0]
            for sector in sectors[:4]:
                pairs.append((lang, f'"{word}" "{sector}" {phrase}'))
    return pairs

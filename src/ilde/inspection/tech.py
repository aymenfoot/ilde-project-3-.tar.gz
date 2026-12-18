"""Technology detection and branch/endpoint discovery from a probed page."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urljoin, urlsplit

from ..discovery.expander import extract_feed_links
from ..models import Contact
from ..scope import detect_country
from ..utils import host_of, normalize_url, registrable_domain
from .contacts import extract_contacts

_JSONLD_RE = re.compile(r'<script[^>]+type\s*=\s*["\']application/ld\+json["\'][^>]*>(.*?)</script>', re.IGNORECASE | re.DOTALL)
_SITEMAP_RE = re.compile(r"(?im)^\s*sitemap:\s*(\S+)\s*$")


@dataclass
class BranchCandidate:
    kind: str
    url: str
    connector: str | None = None
    params: dict[str, Any] = field(default_factory=dict)
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass
class InstanceProfile:
    kind: str = "other"
    platform: str = "unknown"
    technologies: list[str] = field(default_factory=list)
    title: str = ""
    description: str = ""
    language_hint: str | None = None
    country_code: str | None = None
    business_name: str | None = None
    branches: list[BranchCandidate] = field(default_factory=list)
    contacts: list[Contact] = field(default_factory=list)
    structured: dict[str, Any] = field(default_factory=dict)


def _jsonld_blocks(html: str) -> list[Any]:
    out: list[Any] = []
    for raw in _JSONLD_RE.findall(html or ""):
        raw = raw.strip()
        if not raw:
            continue
        try:
            data = json.loads(raw)
        except ValueError:
            continue
        if isinstance(data, list):
            out.extend(data)
        elif isinstance(data, dict):
            if "@graph" in data and isinstance(data["@graph"], list):
                out.extend(data["@graph"])
            else:
                out.append(data)
    return out


def _flatten_jsonld(blocks: list[Any]) -> dict[str, Any]:
    """Extract useful organisation facts from JSON-LD without inventing values."""
    facts: dict[str, Any] = {}
    for block in blocks:
        if not isinstance(block, dict):
            continue
        types = block.get("@type")
        type_list = types if isinstance(types, list) else [types]
        type_set = {str(t) for t in type_list if t}
        is_org = bool(type_set & {"Organization", "LocalBusiness", "Restaurant", "CafeOrCoffeeShop", "Hotel", "Store", "Shop", "AutoDealer", "RealEstateAgent", "ProfessionalService", "HomeAndConstructionBusiness", "HealthAndBeautyBusiness"})
        if is_org:
            facts.setdefault("organization_type", sorted(type_set & {"Organization", "LocalBusiness", "Restaurant", "CafeOrCoffeeShop", "Hotel", "Store", "Shop", "AutoDealer", "RealEstateAgent", "ProfessionalService", "HomeAndConstructionBusiness", "HealthAndBeautyBusiness"}))
            for key in ("name", "legalName", "telephone", "email", "url", "description"):
                if block.get(key) and key not in facts:
                    facts[key] = block[key]
            for key in ("sameAs", "founder", "owner"):
                if block.get(key) and key not in facts:
                    facts[key] = block[key]
            addr = block.get("address")
            if isinstance(addr, dict):
                facts.setdefault("address", {k: addr.get(k) for k in ("addressCountry", "addressLocality", "addressRegion", "postalCode", "streetAddress") if addr.get(k)})
                country = addr.get("addressCountry")
                if isinstance(country, dict):
                    country = country.get("name")
                if isinstance(country, str) and len(country) == 2:
                    facts["country_code"] = country.upper()
                elif isinstance(country, str) and country:
                    facts["country_name"] = country
            else:
                country = block.get("addressCountry")
                if isinstance(country, str) and len(country) == 2:
                    facts.setdefault("country_code", country.upper())
    return facts


def _host_url(base: str, path: str) -> str:
    parts = urlsplit(base)
    return normalize_url(f"{parts.scheme}://{parts.netloc}{path}")


def _add_branch(branches: list[BranchCandidate], seen: set[tuple[str, str]], kind: str, url: str, connector: str | None = None, params: dict[str, Any] | None = None, metadata: dict[str, Any] | None = None) -> None:
    url = normalize_url(url)
    if not url:
        return
    key = (kind, url)
    if key in seen:
        return
    seen.add(key)
    branches.append(BranchCandidate(kind=kind, url=url, connector=connector, params=params or {}, metadata=metadata or {}))


def detect_platform(base_url: str, headers: dict[str, str], html: str, hint_technologies: list[str] | None = None) -> tuple[str, list[str], str]:
    """Return (platform, technologies, kind)."""
    html_l = (html or "")[:500_000].lower()
    headers_l = {k.lower(): str(v).lower() for k, v in (headers or {}).items()}
    tech: list[str] = list(dict.fromkeys(hint_technologies or []))
    platform = "unknown"
    kind = "other"

    def has(marker: str) -> bool:
        return marker in html_l or any(marker in v for v in headers_l.values())

    def add(name: str) -> None:
        if name not in tech:
            tech.append(name)

    # Forum platforms first (they are the richest branches)
    if has("discourse") or "/site.json" in html_l or "x-discourse" in " ".join(headers_l.values()):
        platform, kind = "discourse", "forum"
        add("Discourse")
    elif has("flarum") or "/api/discussions" in html_l:
        platform, kind = "flarum", "forum"
        add("Flarum")
    elif has("xenforo"):
        platform, kind = "xenforo", "forum"
        add("XenForo")
    elif has("phpbb"):
        platform, kind = "phpbb", "forum"
        add("phpBB")
    elif has("nodebb"):
        platform, kind = "nodebb", "forum"
        add("NodeBB")
    elif has("shopify") or "cdn.shopify.com" in html_l or "myshopify.com" in html_l:
        platform, kind = "shopify", "ecommerce"
        add("Shopify")
    elif has("woocommerce"):
        platform, kind = "woocommerce", "ecommerce"
        add("WooCommerce")
        add("WordPress")
    elif has("wordpress") or "wp-content" in html_l or "wp-json" in html_l:
        platform, kind = "wordpress", "blog"
        add("WordPress")
    elif has("ghost") or "/ghost/api" in html_l:
        platform, kind = "ghost", "blog"
        add("Ghost")
    elif has("wix.com") or has("wixstatic"):
        platform = "wix"
        add("Wix")
    elif has("squarespace"):
        platform = "squarespace"
        add("Squarespace")
    elif has("webflow"):
        platform = "webflow"
        add("Webflow")
    elif has("drupal"):
        platform = "drupal"
        add("Drupal")
    elif has("joomla"):
        platform = "joomla"
        add("Joomla")

    # Page-type hints used when platform is unknown or a shop is layered on WP
    if kind == "other":
        if any(m in html_l for m in ('"@type":"product"', '"@type": "product"', "add to cart", "add-to-cart", "checkout", "warenkorb")):
            kind = "ecommerce"
        elif any(m in html_l for m in ("<article", "blog post", "posted on", "comment")):
            kind = "blog"
        elif any(m in html_l for m in ("faq", "qa-", "question", "answer")):
            kind = "qa"
        else:
            kind = "business"

    for extra in ("Cloudflare", "nginx", "Apache", "Next.js", "React", "Vue", "Hugo", "Jekyll"):
        key = extra.lower().replace(".", "")
        if key in " ".join(headers_l.values()) or key in html_l:
            if extra in ("Cloudflare",) and "cloudflare" in " ".join(headers_l.values()):
                add(extra)
    return platform, tech, kind


def detect_profile(base_url: str, *, headers: dict[str, str] | None = None, html: str = "", probe_technologies: list[str] | None = None, robots_txt: str = "") -> InstanceProfile:
    html = html or ""
    headers = headers or {}
    platform, technologies, kind = detect_platform(base_url, headers, html, probe_technologies)
    blocks = _jsonld_blocks(html)
    structured = _flatten_jsonld(blocks)
    branches: list[BranchCandidate] = []
    seen: set[tuple[str, str]] = set()

    # Title / description / language
    title_m = re.search(r"<title[^>]*>(.*?)</title>", html, re.IGNORECASE | re.DOTALL)
    title = " ".join(re.sub(r"<[^>]+>", " ", title_m.group(1)).split())[:300] if title_m else ""
    desc_m = re.search(r'<meta[^>]+name\s*=\s*["\']description["\'][^>]+content\s*=\s*["\']([^"\']*)["\']', html, re.IGNORECASE)
    description = desc_m.group(1) if desc_m else ""
    lang_m = re.search(r'<html[^>]+lang\s*=\s*["\']([a-zA-Z-]+)["\']', html, re.IGNORECASE)
    lang_hint = lang_m.group(1).split("-")[0].lower() if lang_m else None

    # Generic feed / WebSub links
    for link in extract_feed_links(html, base_url):
        if link.get("rel") == "alternate":
            _add_branch(branches, seen, "feed", link["href"], "rss_atom", metadata={"feed_title": link.get("type", "")})
        elif link.get("rel") == "hub":
            _add_branch(branches, seen, "websub", base_url, "websub", params={"hub": link["href"], "topic": base_url})

    # Sitemaps from robots.txt
    for sm in _SITEMAP_RE.findall(robots_txt or ""):
        _add_branch(branches, seen, "sitemap", urljoin(base_url, sm.strip()), None, metadata={"discovery_only": True})

    # Platform-specific branches
    if platform == "wordpress":
        _add_branch(branches, seen, "feed", _host_url(base_url, "/feed/"), "rss_atom")
        _add_branch(branches, seen, "api", _host_url(base_url, "/wp-json/wp/v2/posts"), "rest_json", params={
            "items_path": "", "content_type": "text/html",
            "mapping": {"id": "id", "url": "link", "title": "title.rendered", "text": "content.rendered", "published_at": "date", "author": "author"},
            "since_param": "after",
        })
        _add_branch(branches, seen, "sitemap", _host_url(base_url, "/wp-sitemap.xml"), None, metadata={"discovery_only": True})
    elif platform == "discourse":
        _add_branch(branches, seen, "api", _host_url(base_url, "/latest.json"), "rest_json", params={
            "items_path": "topic_list.topics", "content_type": "text/plain",
            "mapping": {"id": "id", "url": "/t/{slug}/{id}", "title": "title", "text": "excerpt", "published_at": "last_posted_at"},
            "content_type": "text/plain",
        })
        _add_branch(branches, seen, "feed", _host_url(base_url, "/posts.json"), "rest_json", params={
            "items_path": "latest_posts", "content_type": "text/html",
            "mapping": {"id": "id", "url": "/t/{topic_id}/{id}", "title": "username", "text": "cooked", "published_at": "created_at"},
        })
        _add_branch(branches, seen, "api", _host_url(base_url, "/search.json"), "rest_json", params={"query": {"q": "website"}, "items_path": "posts", "content_type": "text/html", "mapping": {"id": "id", "url": "/t/{topic_id}/{id}", "title": "username", "text": "blurb", "published_at": "created_at"}})
    elif platform == "flarum":
        _add_branch(branches, seen, "api", _host_url(base_url, "/api/discussions"), "rest_json", params={
            "items_path": "data", "content_type": "text/plain",
            "mapping": {"id": "id", "url": "/d/{attributes.slug}/{id}", "title": "attributes.title", "text": "attributes.firstPost", "published_at": "attributes.createdAt"},
        })
        _add_branch(branches, seen, "api", _host_url(base_url, "/api/posts"), "rest_json", params={
            "items_path": "data", "content_type": "text/html",
            "mapping": {"id": "id", "url": "/d/{id}", "title": "attributes.number", "text": "attributes.contentHtml", "published_at": "attributes.createdAt"},
        })
    elif platform == "shopify":
        _add_branch(branches, seen, "feed", _host_url(base_url, "/collections/all.atom"), "rss_atom")
        _add_branch(branches, seen, "product_catalog", _host_url(base_url, "/products.json"), "rest_json", params={
            "items_path": "products", "content_type": "text/html",
            "mapping": {"id": "id", "url": "/products/{handle}", "title": "title", "text": "body_html", "published_at": "published_at", "author": "vendor"},
        })
        _add_branch(branches, seen, "sitemap", _host_url(base_url, "/sitemap.xml"), None, metadata={"discovery_only": True})
    elif platform == "ghost":
        _add_branch(branches, seen, "feed", _host_url(base_url, "/rss/"), "rss_atom")
        _add_branch(branches, seen, "api", _host_url(base_url, "/ghost/api/content/posts/?key=public"), "rest_json", params={"items_path": "posts", "content_type": "text/html", "mapping": {"id": "id", "url": "url", "title": "title", "text": "html", "published_at": "published_at"}})
    elif platform == "woocommerce":
        _add_branch(branches, seen, "feed", _host_url(base_url, "/feed/"), "rss_atom")
        _add_branch(branches, seen, "product_catalog", _host_url(base_url, "/wp-json/wc/store/products"), "rest_json", params={"items_path": "", "content_type": "text/html", "mapping": {"id": "id", "url": "permalink", "title": "name", "text": "description"}})

    # Generic fallbacks present on most sites
    if not any(b.kind == "feed" for b in branches):
        for path in ("/feed", "/rss", "/rss.xml", "/atom.xml"):
            _add_branch(branches, seen, "feed", _host_url(base_url, path), "rss_atom", metadata={"fallback_probe": True})
    if not any(b.kind == "sitemap" for b in branches):
        _add_branch(branches, seen, "sitemap", _host_url(base_url, "/sitemap.xml"), None, metadata={"discovery_only": True, "fallback_probe": True})

    contacts = extract_contacts(html, base_url)
    # JSON-LD public contacts are also owner-published; keep the source URL.
    if structured.get("email") and not any(c.type == "public_email" and c.value.lower() == str(structured["email"]).lower() for c in contacts):
        contacts.append(Contact(type="public_email", value=str(structured["email"]), source_url=base_url, verified=True, label="JSON-LD email"))
    if structured.get("telephone") and not any(c.type == "business_phone" for c in contacts):
        contacts.append(Contact(type="business_phone", value=str(structured["telephone"]), source_url=base_url, verified=True, label="JSON-LD telephone"))

    country = detect_country(base_url, html[:100_000], structured.get("country_code"))
    business_name = structured.get("name") or (title.split("|")[0].split(" - ")[0].strip() if title else None) or None

    profile = InstanceProfile(
        kind=kind,
        platform=platform,
        technologies=technologies,
        title=title,
        description=description,
        language_hint=lang_hint,
        country_code=country,
        business_name=business_name,
        branches=branches,
        contacts=contacts,
        structured=structured,
    )
    return profile

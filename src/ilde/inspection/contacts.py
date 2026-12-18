"""Public contact extraction. Never invents an address; records the source URL."""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import urljoin, urlsplit

from ..models import Contact
from ..utils import host_of, normalize_url, registrable_domain

_MAILTO_RE = re.compile(r"""href\s*=\s*["']mailto:([^"'?]+)""", re.IGNORECASE)
_TEL_RE = re.compile(r"""href\s*=\s*["']tel:([^"']+)""", re.IGNORECASE)
_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_HREF_RE = re.compile(r"""<a\b[^>]*?href\s*=\s*["']([^"']+)["'][^>]*>(.*?)</a>""", re.IGNORECASE | re.DOTALL)
_CONTACT_WORDS = ("contact", "kontakt", "contacto", "contatti", "contattaci", "nous contacter", "contacteer", "contato")
_ABOUT_PATHS = ("/about", "/ueber-uns", "/über-uns", "/a-propos", "/over-ons", "/nosotros", "/chi-siamo", "/sobre-nosotros")
_BAD_EMAIL_HOSTS = ("example.com", "example.org", "sentry.io", "wixpress.com", "domain.com", "email.com", "yourdomain.com")
_BAD_EMAIL_PARTS = ("noreply", "no-reply", "donotreply", "sentry", "wordpress", "u003")
_SOCIAL_DOMAINS = ("linkedin.com", "facebook.com", "instagram.com", "x.com", "twitter.com", "tiktok.com", "youtube.com", "pinterest.com")


def _clean_email(email: str) -> str:
    return email.strip().strip(".,;:()[]<>\"'").lower()


def extract_contacts(html: str, page_url: str, social_domains: list[str] | None = None) -> list[Contact]:
    html = html or ""
    page_host = host_of(page_url)
    page_domain = registrable_domain(page_host)
    socials = tuple(social_domains or _SOCIAL_DOMAINS)
    contacts: list[Contact] = []
    seen: set[tuple[str, str]] = set()

    def add(ctype: str, value: str, *, verified: bool = False, label: str = "", source: str | None = None) -> None:
        value = (value or "").strip()
        if not value:
            return
        key = (ctype, value.lower())
        if key in seen:
            return
        seen.add(key)
        contacts.append(Contact(type=ctype, value=value, source_url=source or page_url, verified=verified, label=label))

    # 1. Direct mailto / tel links (published by the site owner)
    for email in _MAILTO_RE.findall(html):
        cleaned = _clean_email(email)
        if any(bad in cleaned for bad in _BAD_EMAIL_HOSTS) or any(part in cleaned for part in _BAD_EMAIL_PARTS):
            continue
        add("public_email", cleaned, verified=True, label="mailto link on page")

    for phone in _TEL_RE.findall(html):
        cleaned = re.sub(r"\s+", " ", phone).strip()
        digits = re.sub(r"\D", "", cleaned)
        if 7 <= len(digits) <= 16:
            add("business_phone", cleaned, verified=True, label="tel link on page")

    # 2. Links: contact pages, social profiles
    for href, text in _HREF_RE.findall(html):
        href = href.strip()
        if not href or href.startswith(("#", "mailto:", "tel:", "javascript:")):
            continue
        absolute = normalize_url(urljoin(page_url, href))
        host = host_of(absolute)
        if not host:
            continue
        label = " ".join(re.sub(r"<[^>]+>", " ", text).split())[:80]
        if registrable_domain(host) == page_domain:
            path = (urlsplit(absolute).path or "").lower()
            if any(w in path for w in _CONTACT_WORDS) or any(w in label.lower() for w in _CONTACT_WORDS):
                add("contact_page", absolute, verified=True, label=label or "contact page")
            elif any(path.startswith(p) or p in path for p in _ABOUT_PATHS):
                add("about_page", absolute, verified=True, label=label or "about page")
        else:
            for sd in socials:
                if host == sd or host.endswith("." + sd):
                    add("public_social_profile", absolute, verified=True, label=f"{sd} profile", source=page_url)
                    break

    # 3. Visible email addresses on the page (unverified deliverability, published publicly)
    text = re.sub(r"<[^>]+>", " ", html)
    for email in _EMAIL_RE.findall(text):
        cleaned = _clean_email(email)
        if any(bad in cleaned for bad in _BAD_EMAIL_HOSTS) or any(part in cleaned for part in _BAD_EMAIL_PARTS):
            continue
        if re.search(r"\.(png|jpe?g|gif|svg|webp|css|js)$", cleaned):
            continue
        add("public_email", cleaned, verified=False, label="email address visible on page")

    # 4. Contact form presence
    if re.search(r"<form\b", html, re.IGNORECASE) and re.search(r'type\s*=\s*["\']email["\']|name\s*=\s*["\'](email|e-mail|message)["\']', html, re.IGNORECASE):
        add("contact_form", page_url, verified=True, label="contact form on page")

    return contacts


def contacts_to_dicts(contacts: list[Contact]) -> list[dict[str, Any]]:
    return [c.to_dict() for c in contacts]

"""Small shared helpers: time, hashing, URL handling, dot-path access."""

from __future__ import annotations

import hashlib
import re
import unicodedata
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

# Two-level public suffixes relevant to the target markets. This is a compact,
# dependency-free list; it can be extended without touching calling code.
TWO_LEVEL_SUFFIXES = {
    "co.uk", "org.uk", "ac.uk", "gov.uk", "me.uk", "ltd.uk",
    "co.de", "com.de", "org.de",
    "co.fr", "asso.fr", "gouv.fr",
    "com.es", "org.es", "nom.es",
    "co.it", "gov.it",
    "co.nl", "org.nl",
    "com.pt", "org.pt",
    "co.at", "or.at", "gv.at",
    "com.pl", "net.pl", "org.pl",
    "co.se", "org.se",
    "com.br", "com.mx",
    "co.jp", "co.nz", "com.au", "co.za",
    "co.il", "com.tr", "com.sa", "com.eg", "com.ae",
    "com.ca", "gc.ca", "on.ca", "qc.ca", "bc.ca",
}

TRACKING_PARAMS = {
    "utm_source", "utm_medium", "utm_campaign", "utm_term", "utm_content",
    "gclid", "fbclid", "mc_cid", "mc_eid", "igshid", "ref", "ref_src",
}


def utcnow() -> datetime:
    return datetime.now(UTC)


def to_iso(dt: datetime | str | None) -> str | None:
    if dt is None:
        return None
    if isinstance(dt, str):
        return dt
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC).isoformat().replace("+00:00", "Z")


def parse_dt(value: Any) -> datetime | None:
    """Parse epoch seconds/milliseconds or ISO-8601 into an aware UTC datetime."""
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=UTC)
    if isinstance(value, (int, float)):
        seconds = value / 1000.0 if value > 1e11 else float(value)
        try:
            return datetime.fromtimestamp(seconds, tz=UTC)
        except (OverflowError, OSError, ValueError):
            return None
    text = str(value).strip()
    if not text:
        return None
    if text.isdigit():
        return parse_dt(int(text))
    # RFC 2822 used by RSS/Atom
    try:
        from email.utils import parsedate_to_datetime

        dt = parsedate_to_datetime(text)
        if dt is not None:
            return dt if dt.tzinfo else dt.replace(tzinfo=UTC)
    except (TypeError, ValueError, IndexError):
        pass
    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
        return dt if dt.tzinfo else dt.replace(tzinfo=UTC)
    except ValueError:
        pass
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d", "%Y%m%d", "%Y%m%d%H%M%S"):
        try:
            return datetime.strptime(text, fmt).replace(tzinfo=UTC)
        except ValueError:
            continue
    return None


def age_days(published_at: datetime | str | None, now: datetime | None = None) -> float | None:
    dt = parse_dt(published_at)
    if dt is None:
        return None
    now = now or utcnow()
    return (now - dt).total_seconds() / 86400.0


def stable_id(prefix: str, *parts: Any) -> str:
    raw = "|".join("" if p is None else str(p) for p in parts)
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]
    return f"{prefix}_{digest}"


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", errors="ignore")).hexdigest()


def content_hash(text: str) -> str:
    return hashlib.sha1(normalize_text(text).encode("utf-8", errors="ignore")).hexdigest()


def normalize_text(text: str | None) -> str:
    if not text:
        return ""
    text = unicodedata.normalize("NFKC", text)
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def normalize_host(host: str | None) -> str:
    if not host:
        return ""
    host = host.strip().lower().rstrip(".")
    if "://" in host:
        host = urlsplit(host).hostname or ""
    host = host.split("@")[-1].split(":")[0]
    if host.startswith("www."):
        host = host[4:]
    try:
        host = host.encode("idna").decode("ascii")
    except (UnicodeError, ValueError):
        pass
    return host


def normalize_url(url: str | None) -> str:
    if not url:
        return ""
    url = url.strip()
    if url.startswith("//"):
        url = "https:" + url
    parts = urlsplit(url)
    if not parts.scheme:
        url = "https://" + url
        parts = urlsplit(url)
    scheme = parts.scheme.lower()
    if scheme not in ("http", "https"):
        return url
    host = normalize_host(parts.hostname or "")
    port = parts.port
    netloc = host
    if port and not ((scheme == "http" and port == 80) or (scheme == "https" and port == 443)):
        netloc = f"{host}:{port}"
    path = parts.path or "/"
    if len(path) > 1 and path.endswith("/"):
        path = path.rstrip("/")
    query = urlencode(
        [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True) if k.lower() not in TRACKING_PARAMS]
    )
    return urlunsplit((scheme, netloc, path, query, ""))


def host_of(url: str | None) -> str:
    if not url:
        return ""
    try:
        return normalize_host(urlsplit(url).hostname)
    except ValueError:
        return ""


def registrable_domain(host_or_url: str | None) -> str:
    host = host_of(host_or_url or "") or normalize_host(host_or_url or "")
    if not host:
        return ""
    if re.fullmatch(r"[\d.]+", host):
        return host
    labels = host.split(".")
    if len(labels) <= 2:
        return host
    last_two = ".".join(labels[-2:])
    if last_two in TWO_LEVEL_SUFFIXES:
        return ".".join(labels[-3:])
    return last_two


def tld_of(host_or_url: str | None) -> str:
    host = host_of(host_or_url or "") or normalize_host(host_or_url or "")
    domain = registrable_domain(host)
    if "." not in domain:
        return ""
    return domain.split(".", 1)[1] if domain not in TWO_LEVEL_SUFFIXES else domain


def dot_get(obj: Any, path: str | None, default: Any = None) -> Any:
    """Read a value from nested dict/list with a dotted path (e.g. 'data.items')."""
    if not path:
        return obj
    cur = obj
    for part in path.split("."):
        if isinstance(cur, list):
            if part.isdigit() and int(part) < len(cur):
                cur = cur[int(part)]
            else:
                return default
        elif isinstance(cur, dict):
            if part not in cur:
                return default
            cur = cur[part]
        else:
            return default
    return cur


def within_days(published_at: Any, days: int, now: datetime | None = None) -> bool:
    dt = parse_dt(published_at)
    if dt is None:
        return False
    now = now or utcnow()
    return dt >= now - timedelta(days=days) and dt <= now + timedelta(days=1)


def truncate(text: str | None, limit: int = 500) -> str:
    text = (text or "").strip()
    return text if len(text) <= limit else text[: max(0, limit - 1)].rstrip() + "…"

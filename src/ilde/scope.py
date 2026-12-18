"""Market, language, and excluded-source scope checks driven by policy YAML."""

from __future__ import annotations

from .config import Policies
from .utils import normalize_host, registrable_domain, tld_of

# TLD → ISO country code for the target markets. gTLDs return None (unknown,
# needs evidence from JSON-LD, page language, or explicit statement).
TLD_TO_COUNTRY = {
    "us": "US", "ca": "CA",
    "uk": "GB", "ie": "IE",
    "de": "DE", "at": "AT", "ch": "CH", "fr": "FR", "be": "BE", "nl": "NL", "lu": "LU",
    "es": "ES", "pt": "PT", "it": "IT", "gr": "GR", "dk": "DK", "se": "SE", "no": "NO",
    "fi": "FI", "is": "IS", "pl": "PL", "cz": "CZ", "sk": "SK", "hu": "HU", "ro": "RO",
    "bg": "BG", "hr": "HR", "si": "SI", "ee": "EE", "lv": "LV", "lt": "LT", "mt": "MT",
    "cy": "CY",
}

# Country names and local domains used to confirm a market from page content.
COUNTRY_HINTS = {
    "US": ["united states", "usa", "u.s.a.", "california", "new york", "texas", "florida"],
    "CA": ["canada", "ontario", "quebec", "british columbia", "alberta"],
    "GB": ["united kingdom", "england", "scotland", "wales", "london", "manchester"],
    "IE": ["ireland", "dublin"],
    "DE": ["deutschland", "germany", "berlin", "münchen", "munich", "hamburg"],
    "AT": ["österreich", "austria", "wien", "vienna"],
    "CH": ["schweiz", "suisse", "svizzera", "switzerland", "zürich", "geneva"],
    "FR": ["france", "paris", "lyon", "marseille"],
    "BE": ["belgique", "belgië", "belgium", "brussel", "bruxelles"],
    "NL": ["nederland", "netherlands", "amsterdam", "rotterdam"],
    "ES": ["españa", "spain", "madrid", "barcelona"],
    "PT": ["portugal", "lisboa", "lisbon", "porto"],
    "IT": ["italia", "italy", "roma", "rome", "milano", "milan"],
    "PL": ["polska", "poland", "warszawa", "warsaw"],
    "SE": ["sverige", "sweden", "stockholm"],
    "DK": ["danmark", "denmark", "københavn", "copenhagen"],
    "NO": ["norge", "norway", "oslo"],
    "FI": ["suomi", "finland", "helsinki"],
}


def is_excluded_domain(host_or_url: str, policies: Policies) -> bool:
    domain = registrable_domain(host_or_url)
    host = normalize_host(host_or_url)
    if not domain:
        return False
    for excluded in policies.excluded_source_domains:
        ex = normalize_host(excluded)
        if host == ex or host.endswith("." + ex) or domain == ex or domain.endswith("." + ex):
            return True
    return False


def excluded_category_for(host_or_url: str, policies: Policies) -> str | None:
    for category, domains in policies.excluded_source_categories().items():
        host = normalize_host(host_or_url)
        domain = registrable_domain(host)
        for ex in domains:
            if ex and (host == ex or host.endswith("." + ex) or domain == ex or domain.endswith("." + ex)):
                return category
    return None


def country_from_tld(host_or_url: str, policies: Policies) -> str | None:
    tld = tld_of(host_or_url)
    if not tld:
        return None
    # Explicitly excluded TLDs win over allowed ones.
    raw_tld = tld.split(".")[-1]
    if raw_tld in {t.lower() for t in policies.targeting.get("markets", {}).get("excluded_tlds", [])}:
        return raw_tld.upper()
    return TLD_TO_COUNTRY.get(raw_tld)


def detect_country(host_or_url: str | None, text_hints: str = "", jsonld_country: str | None = None) -> str | None:
    """Return an ISO country code when there is positive evidence; else None."""
    if jsonld_country and len(jsonld_country) == 2:
        return jsonld_country.upper()
    if host_or_url:
        tld_country = TLD_TO_COUNTRY.get(tld_of(host_or_url))
        if tld_country:
            return tld_country
    lowered = f" {text_hints.lower()} "
    for code, hints in COUNTRY_HINTS.items():
        for hint in hints:
            if len(hint) > 4 and hint in lowered:
                return code
    return None


def market_from_domain(host_or_url: str, policies: Policies) -> str | None:
    """Return the market country code for a domain when the TLD proves it."""
    country = country_from_tld(host_or_url, policies)
    if country and country in policies.allowed_countries:
        return country
    return None


def is_market_allowed(country_code: str | None, policies: Policies) -> bool:
    if not country_code:
        return False
    code = country_code.upper()
    return code in policies.allowed_countries and code not in policies.excluded_countries


def is_excluded_country(country_code: str | None, policies: Policies) -> bool:
    return bool(country_code) and country_code.upper() in policies.excluded_countries


def is_language_allowed(lang: str | None, policies: Policies) -> bool:
    if not lang:
        return True  # unknown language passes discovery; qualification flags it
    code = lang.lower().split("-")[0]
    if code in policies.excluded_languages:
        return False
    return code in policies.allowed_languages


def discovery_scope_ok(url_or_domain: str, policies: Policies) -> tuple[bool, str | None, str]:
    """Check whether a newly discovered domain may be registered.

    Returns (ok, market_country_or_None, reason).
    gTLD domains are allowed as unknown-market candidates (discover_unknown_markets)
    so inspection can confirm the market later; excluded TLDs are rejected.
    """
    if not url_or_domain:
        return False, None, "empty"
    if is_excluded_domain(url_or_domain, policies):
        cat = excluded_category_for(url_or_domain, policies) or "excluded_source"
        return False, None, f"excluded_source:{cat}"
    tld = tld_of(url_or_domain)
    raw_tld = tld.split(".")[-1] if tld else ""
    excluded_tlds = {str(x).lower() for x in policies.targeting.get("markets", {}).get("excluded_tlds", [])}
    if raw_tld in excluded_tlds:
        return False, None, "excluded_market_tld"
    market = market_from_domain(url_or_domain, policies)
    if market:
        return True, market, "allowed_tld"
    # gTLD or unknown two-level suffix: allowed as an unconfirmed-market candidate.
    if policies.targeting.get("scope", {}).get("discover_unknown_markets", True):
        return True, None, "market_unconfirmed"
    return False, None, "market_not_allowed"

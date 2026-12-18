"""Inspection service: probe an origin, detect its structure, register branches/endpoints."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urljoin

from ..config import Policies, Settings
from ..discovery.expander import extract_feed_links, extract_sitemap_locs, is_sitemap_index
from ..hierarchy import AssetRegistry
from ..models import Branch, Endpoint, Instance, Origin
from ..scope import discovery_scope_ok, is_excluded_country, is_market_allowed
from ..utils import normalize_url, registrable_domain, utcnow
from .contacts import extract_contacts
from .httpx_probe import ProbeResult, SiteProbe
from .tech import InstanceProfile, detect_profile

log = logging.getLogger("ilde.inspection")


@dataclass
class InspectionOutcome:
    origin: Origin
    probe: ProbeResult | None = None
    profile: InstanceProfile | None = None
    instance: Instance | None = None
    branches: list[Branch] = field(default_factory=list)
    endpoints: list[Endpoint] = field(default_factory=list)
    skipped_reason: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "origin": self.origin.domain,
            "skipped_reason": self.skipped_reason,
            "platform": self.profile.platform if self.profile else None,
            "kind": self.profile.kind if self.profile else None,
            "instance_id": self.instance.id if self.instance else None,
            "branches": [{"kind": b.kind, "url": b.url} for b in self.branches],
            "endpoints": [{"connector": e.connector, "url": e.url} for e in self.endpoints],
            "status_code": self.probe.status_code if self.probe else None,
        }


class InspectionService:
    def __init__(self, policies: Policies, registry: AssetRegistry, settings: Settings, *, probe: SiteProbe | None = None, http_client: Any = None, frontier: Any = None):
        self.policies = policies
        self.registry = registry
        self.settings = settings
        self.frontier = frontier
        self.probe = probe or SiteProbe(
            user_agent=settings.crawl_user_agent,
            timeout=settings.http_timeout,
            client=http_client,
            use_httpx_cli=settings.use_httpx_cli,
            httpx_bin=settings.httpx_bin,
        )

    async def inspect_origin(self, origin: Origin, *, force: bool = False) -> InspectionOutcome:
        url = f"{origin.scheme or 'https'}://{origin.domain}"
        result = await self.probe.probe(url)
        outcome = InspectionOutcome(origin=origin, probe=result)
        if result.error and result.status_code is None:
            outcome.skipped_reason = f"probe_failed:{result.error}"
            return outcome
        if result.final_url and result.final_url.rstrip("/") != url.rstrip("/") and result.status_code in (301, 302, 307, 308):
            url = result.final_url

        robots = ""
        if self.policies.discovery.get("crawl", {}).get("respect_robots_txt", True):
            resp = await self.probe.fetch_text(urljoin(result.final_url or url, "/robots.txt"))
            if resp is not None and resp.status_code == 200 and "text" in (resp.headers.get("content-type", "text/plain") or "text/plain"):
                robots = resp.text[:100_000]

        profile = detect_profile(result.final_url or url, headers=result.headers, html=result.body, probe_technologies=result.technologies, robots_txt=robots)
        outcome.profile = profile
        enrich_cfg = self.policies.discovery.get("enrichment", {}) or {}

        # Enrich public contacts from the site's own contact/about pages.
        # Only pages linked by the site are fetched, and every contact keeps its source URL.
        if enrich_cfg.get("fetch_contact_pages", True):
            max_pages = int(enrich_cfg.get("max_contact_pages_per_instance", 3))
            seen_pages: list[str] = []
            for contact in profile.contacts:
                if contact.type not in ("contact_page", "about_page") or not contact.value:
                    continue
                if contact.value not in seen_pages:
                    seen_pages.append(contact.value)
            seen_contacts = {(c.type, c.value.lower()) for c in profile.contacts}
            for page_url in seen_pages[:max_pages]:
                try:
                    resp = await self.probe.fetch_text(page_url)
                except Exception as exc:  # noqa: BLE001
                    log.debug("contact page fetch failed for %s: %s", page_url, exc)
                    continue
                if resp is None or resp.status_code != 200:
                    continue
                for contact in extract_contacts(resp.text, str(resp.url) or page_url):
                    key = (contact.type, contact.value.lower())
                    if key not in seen_contacts:
                        seen_contacts.add(key)
                        profile.contacts.append(contact)

        # Market confirmation: excluded market → do not register.
        country = profile.country_code or origin.country_code or origin.market
        if is_excluded_country(country, self.policies):
            outcome.skipped_reason = "excluded_market"
            return outcome
        market = country if is_market_allowed(country, self.policies) else origin.market

        # Update the origin's market hints when confirmed by page evidence.
        if market and market != origin.market:
            origin.market = market
            origin.country_code = market
            origin = await self.registry.repo.upsert_origin(origin)

        instance = await self.registry.register_instance(
            origin,
            base_url=result.final_url or url,
            kind=profile.kind,
            platform=profile.platform,
            technologies=profile.technologies,
            title=profile.title,
            language=profile.language_hint,
            market=market,
            priority=origin.priority,
            metadata={
                "description": profile.description,
                "business_name": profile.business_name,
                "structured": profile.structured,
                "contacts": [c.to_dict() for c in profile.contacts],
                "probe": result.probe,
                "status_code": result.status_code,
            },
        )
        outcome.instance = instance

        now = utcnow()
        max_branches = int(self.policies.targeting.get("scope", {}).get("max_branches_per_instance", 40))
        max_endpoints = int(self.policies.targeting.get("scope", {}).get("max_endpoints_per_branch", 8))
        endpoint_count = 0
        for cand in profile.branches[:max_branches]:
            branch = await self.registry.register_branch(
                instance,
                kind=cand.kind,
                url=cand.url,
                discovered_via="inspection",
                priority=origin.priority,
                active=True,
                metadata=cand.metadata or {},
            )
            outcome.branches.append(branch)
            if cand.connector and endpoint_count < max_endpoints:
                revisit = int((self.policies.discovery.get("crawl", {}).get("default_revisit_seconds", {}) or {}).get("feed" if cand.connector in ("rss_atom", "rsshub", "websub") else "api", 900))
                ep = await self.registry.register_endpoint(
                    branch,
                    connector=cand.connector,
                    url=cand.url,
                    params=cand.params or {},
                    priority=origin.priority,
                    revisit_seconds=revisit,
                    next_fetch_at=now,
                    metadata={"platform": profile.platform, "branch_kind": cand.kind},
                )
                outcome.endpoints.append(ep)
                endpoint_count += 1

        # Sitemap branches: discover internal URLs and seed the crawl queue/frontier.
        if enrich_cfg.get("fetch_sitemaps", True):
            await self._discover_from_sitemaps(origin, instance, profile, outcome, now)
        return outcome

    async def _discover_from_sitemaps(self, origin: Origin, instance: Instance, profile: InstanceProfile, outcome: InspectionOutcome, now: Any) -> None:
        sitemap_urls: list[str] = []
        for cand in profile.branches:
            if cand.kind == "sitemap" and cand.url not in sitemap_urls:
                sitemap_urls.append(cand.url)
        if not sitemap_urls:
            return
        locs: list[str] = []
        for sitemap_url in sitemap_urls[:3]:
            try:
                resp = await self.probe.fetch_text(sitemap_url)
            except Exception as exc:  # noqa: BLE001
                log.debug("sitemap fetch failed for %s: %s", sitemap_url, exc)
                continue
            if resp is None or resp.status_code != 200:
                continue
            body = resp.text or ""
            if is_sitemap_index(body):
                # One level of nested sitemaps is enough for discovery seeding.
                for child in extract_sitemap_locs(body, str(resp.url) or sitemap_url)[:5]:
                    try:
                        child_resp = await self.probe.fetch_text(child)
                    except Exception:  # noqa: BLE001
                        continue
                    if child_resp is not None and child_resp.status_code == 200:
                        locs.extend(extract_sitemap_locs(child_resp.text or "", str(child_resp.url) or child))
            else:
                locs.extend(extract_sitemap_locs(body, str(resp.url) or sitemap_url))

        cfg = self.policies.discovery.get("enrichment", {}) or {}
        max_pages = int(cfg.get("max_sitemap_urls_per_instance", 20))
        origin_domain = registrable_domain(origin.domain)
        accepted: list[str] = []
        seen: set[str] = set()
        for loc in locs:
            if len(accepted) >= max_pages:
                break
            url = normalize_url(loc)
            if not url or url in seen:
                continue
            seen.add(url)
            ok, _market, _reason = discovery_scope_ok(url, self.policies)
            if not ok:
                continue
            if registrable_domain(url) != origin_domain:
                continue
            accepted.append(url)
        if not accepted:
            return
        for page_url in accepted:
            branch = await self.registry.register_branch(
                instance,
                kind="web_page",
                url=page_url,
                discovered_via="sitemap",
                priority=origin.priority,
                active=True,
            )
            outcome.branches.append(branch)
            try:
                if self.frontier is not None:
                    await self.frontier.enqueue(page_url, origin_id=origin.id, branch_id=branch.id, kind="web_page", priority=origin.priority)
                else:
                    await self.registry.repo.enqueue_url(page_url, origin_id=origin.id, branch_id=branch.id, kind="web_page", priority=origin.priority)
            except Exception as exc:  # noqa: BLE001 - discovery must not fail because queueing failed
                log.warning("Could not enqueue sitemap URL %s: %s", page_url, exc)

    async def inspect_pending(self, limit: int = 20) -> list[InspectionOutcome]:
        origins = await self.registry.repo.list_origins(limit=500)
        known = {i.origin_id for i in await self.registry.repo.list_instances(limit=2000)}
        pending = [o for o in origins if o.id not in known][:limit]
        outcomes: list[InspectionOutcome] = []
        for origin in pending:
            try:
                outcomes.append(await self.inspect_origin(origin))
            except Exception as exc:  # noqa: BLE001
                log.exception("Inspection failed for %s: %s", origin.domain, exc)
                outcomes.append(InspectionOutcome(origin=origin, skipped_reason=f"error:{type(exc).__name__}"))
        return outcomes

    async def close(self) -> None:
        await self.probe.close()

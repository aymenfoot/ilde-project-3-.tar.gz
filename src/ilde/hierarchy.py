"""Hierarchy registry: Origin → Instance → Branch → Endpoint.

Every registration is deterministic and idempotent. Re-registering the same
asset returns the same id and never duplicates rows.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any

from .models import Branch, Endpoint, Instance, Origin
from .scope import discovery_scope_ok, market_from_domain
from .storage.repository import Repository
from .utils import normalize_host, normalize_url, registrable_domain, stable_id, tld_of, utcnow


@dataclass
class AssetChain:
    endpoint: Endpoint | None
    branch: Branch | None
    instance: Instance | None
    origin: Origin | None


class AssetRegistry:
    def __init__(self, repo: Repository):
        self.repo = repo

    async def register_origin(
        self,
        url_or_domain: str,
        *,
        discovered_via: str = "manual",
        discovered_from: str | None = None,
        market: str | None = None,
        country_code: str | None = None,
        priority: float = 0.5,
        metadata: dict[str, Any] | None = None,
        policies: Any | None = None,
    ) -> Origin:
        url = normalize_url(url_or_domain) if "://" in url_or_domain else f"https://{url_or_domain}"
        host = normalize_host(url_or_domain)
        domain = registrable_domain(host)
        reg = domain
        scheme = "https"
        if policies is not None:
            detected_market = market or market_from_domain(host, policies)
        else:
            detected_market = market
        origin = Origin(
            id=stable_id("org", reg),
            domain=domain,
            registered_domain=reg,
            scheme=scheme,
            tld=tld_of(domain),
            market=detected_market,
            country_code=country_code or detected_market,
            discovered_via=discovered_via,
            discovered_from=discovered_from,
            priority=priority,
            metadata=metadata or {},
            created_at=utcnow(),
            updated_at=utcnow(),
        )
        return await self.repo.upsert_origin(origin)

    async def register_instance(
        self,
        origin: Origin,
        *,
        base_url: str,
        kind: str = "other",
        platform: str = "unknown",
        technologies: list[str] | None = None,
        title: str = "",
        language: str | None = None,
        market: str | None = None,
        priority: float = 0.5,
        metadata: dict[str, Any] | None = None,
    ) -> Instance:
        base_url = normalize_url(base_url) or origin.domain
        inst = Instance(
            id=stable_id("ins", origin.id, base_url),
            origin_id=origin.id,
            base_url=base_url,
            kind=kind,
            platform=platform,
            technologies=technologies or [],
            title=title,
            language=language,
            market=market or origin.market,
            priority=priority,
            metadata=metadata or {},
            created_at=utcnow(),
            updated_at=utcnow(),
        )
        return await self.repo.upsert_instance(inst)

    async def register_branch(
        self,
        instance: Instance,
        *,
        kind: str,
        url: str,
        discovered_via: str = "inspection",
        priority: float | None = None,
        active: bool = True,
        metadata: dict[str, Any] | None = None,
    ) -> Branch:
        url = normalize_url(url) or url
        branch = Branch(
            id=stable_id("br", instance.id, kind, url),
            instance_id=instance.id,
            kind=kind,
            url=url,
            discovered_via=discovered_via,
            active=active,
            priority=priority if priority is not None else instance.priority,
            metadata=metadata or {},
            created_at=utcnow(),
            updated_at=utcnow(),
        )
        return await self.repo.upsert_branch(branch)

    async def register_endpoint(
        self,
        branch: Branch,
        *,
        connector: str,
        url: str | None = None,
        method: str = "GET",
        params: dict[str, Any] | None = None,
        priority: float | None = None,
        revisit_seconds: int = 900,
        active: bool = True,
        next_fetch_at: datetime | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> Endpoint:
        url = normalize_url(url or branch.url) or (url or branch.url)
        ep = Endpoint(
            id=stable_id("ep", branch.id, connector, url),
            branch_id=branch.id,
            connector=connector,
            url=url,
            method=method,
            params=params or {},
            cursor={},
            active=active,
            priority=priority if priority is not None else branch.priority,
            revisit_seconds=revisit_seconds,
            next_fetch_at=next_fetch_at,
            metadata=metadata or {},
            created_at=utcnow(),
            updated_at=utcnow(),
        )
        return await self.repo.upsert_endpoint(ep)

    async def chain_for_endpoint(self, endpoint: Endpoint) -> AssetChain:
        branch = await self.repo.get_branch(endpoint.branch_id) if hasattr(self.repo, "get_branch") else None
        chain = await self.chain_for_branch(endpoint.branch_id)
        return AssetChain(endpoint=endpoint, branch=chain.branch or branch, instance=chain.instance, origin=chain.origin)

    async def chain_for_branch(self, branch_id: str) -> AssetChain:
        branches = await self.repo.list_branches()
        branch = next((b for b in branches if b.id == branch_id), None)
        if branch is None:
            return AssetChain(None, None, None, None)
        instances = await self.repo.list_instances()
        inst = next((i for i in instances if i.id == branch.instance_id), None)
        origin = await self.repo.get_origin(inst.origin_id) if inst else None
        return AssetChain(None, branch, inst, origin)

    async def register_candidate(
        self,
        domain_or_url: str,
        *,
        discovered_via: str,
        discovered_from: str | None,
        policies: Any,
        priority: float = 0.5,
    ) -> tuple[Origin | None, str]:
        ok, market, reason = discovery_scope_ok(domain_or_url, policies)
        if not ok:
            return None, reason
        origin = await self.register_origin(
            domain_or_url,
            discovered_via=discovered_via,
            discovered_from=discovered_from,
            market=market,
            priority=priority,
            policies=policies,
        )
        return origin, reason

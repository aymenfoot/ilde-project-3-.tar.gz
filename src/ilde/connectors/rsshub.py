"""RSSHub connector: builds an RSSHub route URL and reuses the RSS/Atom connector."""

from __future__ import annotations

import os
from typing import Any

from ..models import Endpoint
from .base import Connector, FetchResult, register_connector
from .rss_atom import RSSAtomConnector


@register_connector("rsshub")
class RSSHubConnector(Connector):
    display_name = "RSSHub route"

    def __init__(self, *, config: dict[str, Any] | None = None, http_client: Any = None):
        super().__init__(config=config, http_client=http_client)
        self._rss = RSSAtomConnector(config=config, http_client=http_client)

    def build_url(self, endpoint: Endpoint) -> str:
        params = endpoint.params or {}
        base = str(params.get("rsshub_base") or self.config.get("rsshub_base") or os.getenv("ILDE_RSSHUB_URL") or "").rstrip("/")
        route = str(params.get("route") or "")
        if route:
            return f"{base}/{route.lstrip('/')}" if base else f"/{route.lstrip('/')}"
        return endpoint.url

    async def fetch(self, endpoint: Endpoint, cursor: dict[str, Any] | None = None) -> FetchResult:
        url = self.build_url(endpoint)
        proxy_endpoint = Endpoint(
            id=endpoint.id,
            branch_id=endpoint.branch_id,
            connector="rss_atom",
            url=url,
            method="GET",
            params={},
            cursor=endpoint.cursor,
            metadata=endpoint.metadata,
        )
        result = await self._rss.fetch(proxy_endpoint, cursor)
        result.metadata = {**result.metadata, "rsshub_url": url}
        return result

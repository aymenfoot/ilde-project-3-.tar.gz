"""Generic REST/JSON adapter driven by endpoint params (mapping + pagination)."""

from __future__ import annotations

import os
import re
from typing import Any
from urllib.parse import urljoin

from ..models import Endpoint
from ..utils import dot_get, normalize_text, parse_dt, to_iso
from .base import Connector, FetchedItem, FetchResult, register_connector
from .http import HttpFetcher

_ENV_RE = re.compile(r"\$\{ENV:([A-Z0-9_]+)\}")
_TEMPLATE_RE = re.compile(r"\{([a-zA-Z0-9_]+)\}")


def resolve_env(value: Any) -> Any:
    """Replace ${ENV:NAME} placeholders with environment values (secrets never in YAML)."""
    if isinstance(value, str):
        return _ENV_RE.sub(lambda m: os.environ.get(m.group(1), ""), value)
    if isinstance(value, dict):
        return {k: resolve_env(v) for k, v in value.items()}
    if isinstance(value, list):
        return [resolve_env(v) for v in value]
    return value


@register_connector("rest_json")
class RestJsonConnector(Connector):
    display_name = "REST / JSON API"

    async def fetch(self, endpoint: Endpoint, cursor: dict[str, Any] | None = None) -> FetchResult:
        cursor = cursor or {}
        params_cfg: dict[str, Any] = dict(endpoint.params or {})
        params_cfg = resolve_env(params_cfg)
        mapping: dict[str, str] = params_cfg.get("mapping") or {}
        items_path: str | None = params_cfg.get("items_path")
        pagination: dict[str, Any] = params_cfg.get("pagination") or {}

        url = params_cfg.get("url_override") or endpoint.url
        url = _TEMPLATE_RE.sub(lambda m: str(cursor.get(m.group(1), "")), url)
        if params_cfg.get("base_url"):
            url = urljoin(str(params_cfg["base_url"]).rstrip("/") + "/", url.lstrip("/"))

        query: dict[str, Any] = dict(params_cfg.get("query") or {})
        # Cursor pagination parameters
        token_param = pagination.get("param")
        token_field = pagination.get("cursor_field")
        if token_param and cursor.get("next_token") is not None:
            query[token_param] = cursor["next_token"]
        elif params_cfg.get("cursor_param") and cursor.get("cursor") is not None:
            query[params_cfg["cursor_param"]] = cursor["cursor"]
        # Incremental "since" parameter
        if params_cfg.get("since_param"):
            since = cursor.get("since")
            if since:
                query[params_cfg["since_param"]] = since

        headers = dict(params_cfg.get("headers") or {})
        fetcher: HttpFetcher = self.http or HttpFetcher()
        method = (endpoint.method or "GET").upper()
        if method == "POST":
            resp = await fetcher.post(url, json=params_cfg.get("body") or {}, headers=headers)
        else:
            resp = await fetcher.get(url, params=query or None, headers=headers)
        if resp.status_code == 304:
            return FetchResult(items=[], next_cursor=cursor, not_modified=True)
        resp.raise_for_status()
        payload = resp.json()

        raw_items = dot_get(payload, items_path, []) if items_path else payload
        if isinstance(raw_items, dict):
            raw_items = [raw_items]
        if not isinstance(raw_items, list):
            raw_items = []

        def mapped(item: Any, key: str, default: str = "") -> Any:
            path = mapping.get(key)
            if not path:
                return item.get(key, default) if isinstance(item, dict) else default
            return dot_get(item, path, default)

        items: list[FetchedItem] = []
        seen_ids = set(cursor.get("seen_ids") or [])
        for raw in raw_items:
            if not isinstance(raw, dict):
                continue
            ext_id = str(mapped(raw, "id") or "")
            url_value = str(mapped(raw, "url") or "")
            if url_value and url_value.startswith("/"):
                url_value = urljoin(endpoint.url, url_value)
            if ext_id and ext_id in seen_ids:
                continue
            author_raw = mapped(raw, "author")
            if isinstance(author_raw, dict):
                author = {k: author_raw.get(k) for k in ("handle", "display_name", "profile_url", "name") if author_raw.get(k)}
            elif author_raw:
                author = {"display_name": str(author_raw)}
            else:
                author = {}
            published = to_iso(parse_dt(mapped(raw, "published_at"))) if mapped(raw, "published_at") else None
            text = str(mapped(raw, "text") or "")
            items.append(
                FetchedItem(
                    external_id=ext_id or url_value,
                    url=url_value or endpoint.url,
                    title=normalize_text(str(mapped(raw, "title") or "")),
                    text=text,
                    author=author,
                    published_at=published,
                    language=str(mapped(raw, "language") or "").split("-")[0].lower() or None,
                    raw=raw,
                    metadata={"content_type": params_cfg.get("content_type", "text/plain")},
                )
            )

        # Pagination cursor
        next_cursor: dict[str, Any] = {}
        next_path = pagination.get("next_path")
        next_token = dot_get(payload, next_path) if next_path else None
        if next_token is not None and next_token != cursor.get("next_token"):
            next_cursor["next_token"] = next_token
        # Incremental marker = newest published date seen or server "latest" param
        if params_cfg.get("since_param"):
            latest = params_cfg.get("latest_from_response")
            value = dot_get(payload, latest) if latest else None
            if value is None and items:
                dates = [i.published_at for i in items if i.published_at]
                value = max(dates) if dates else cursor.get("since")
            if value:
                next_cursor["since"] = value
        return FetchResult(items=items, next_cursor=next_cursor, metadata={"status": resp.status_code, "count": len(items)})

"""CDX index client: cdx_toolkit backend when installed, public HTTP CDX otherwise."""

from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import dataclass, field
from typing import Any

import httpx

log = logging.getLogger("ilde.discovery.cdx")


@dataclass
class CdxRecord:
    url: str
    timestamp: str = ""
    status: str = ""
    mime: str = ""
    digest: str = ""
    length: str = ""
    collection: str = ""
    source: str = ""
    metadata: dict[str, Any] = field(default_factory=dict)


class CdxClient:
    """Query CDX indexes (Common Crawl, Web Archive, any pywb CDX server)."""

    def __init__(self, *, timeout: float = 30.0, client: httpx.AsyncClient | None = None, prefer_toolkit: bool = True):
        self.timeout = timeout
        self._owns_client = client is None
        self.client = client or httpx.AsyncClient(timeout=httpx.Timeout(timeout), follow_redirects=True)
        self.prefer_toolkit = prefer_toolkit

    async def query(
        self,
        index_url: str,
        url: str,
        *,
        match_type: str = "domain",
        from_ts: str | None = None,
        to_ts: str | None = None,
        limit: int = 200,
        status_ok: tuple[str, ...] = ("200", "201", "202", "203", "206"),
        collapse: str | None = "urlkey",
        extra_filter: str | None = None,
        collection: str = "",
    ) -> list[CdxRecord]:
        if self.prefer_toolkit:
            try:
                return await asyncio.to_thread(
                    self._query_toolkit, index_url, url, match_type, from_ts, to_ts, limit, status_ok, collapse
                )
            except ImportError:
                pass
            except Exception as exc:  # noqa: BLE001 - fall back to HTTP on toolkit failures
                log.debug("cdx_toolkit failed (%s); using HTTP CDX", exc)
        return await self._query_http(index_url, url, match_type, from_ts, to_ts, limit, status_ok, collapse, extra_filter, collection)

    def _query_toolkit(
        self,
        index_url: str,
        url: str,
        match_type: str,
        from_ts: str | None,
        to_ts: str | None,
        limit: int,
        status_ok: tuple[str, ...],
        collapse: str | None,
    ) -> list[CdxRecord]:
        from cdx_toolkit import CDXApi  # type: ignore

        kwargs: dict[str, Any] = {"url": index_url.rstrip("/"), "limit": limit}
        if from_ts:
            kwargs["from_ts"] = from_ts
        if to_ts:
            kwargs["to_ts"] = to_ts
        if collapse:
            kwargs["collapse"] = collapse
        if match_type == "domain":
            # cdx_toolkit accepts url='example.com' with matchType default prefix/domain via filter
            kwargs["url"] = f"{url}/*" if not url.endswith("*") else url
        api = CDXApi(**kwargs)
        records: list[CdxRecord] = []
        for row in api.iter():
            status = str(row.get("statuscode") or row.get("status") or "")
            if status and status not in status_ok:
                continue
            records.append(
                CdxRecord(
                    url=str(row.get("url") or row.get("original") or ""),
                    timestamp=str(row.get("timestamp") or ""),
                    status=status,
                    mime=str(row.get("mimetype") or row.get("mime") or ""),
                    digest=str(row.get("digest") or ""),
                    length=str(row.get("length") or ""),
                    source="cdx_toolkit",
                )
            )
            if len(records) >= limit:
                break
        return records

    async def _query_http(
        self,
        index_url: str,
        url: str,
        match_type: str,
        from_ts: str | None,
        to_ts: str | None,
        limit: int,
        status_ok: tuple[str, ...],
        collapse: str | None,
        extra_filter: str | None,
        collection: str,
    ) -> list[CdxRecord]:
        base = index_url.rstrip("/")
        if "index.commoncrawl.org/CC-MAIN" in base:
            base = base + "/"
        params: dict[str, Any] = {"url": url, "output": "json", "limit": limit}
        if match_type == "domain":
            params["matchType"] = "domain"
        if from_ts:
            params["from"] = from_ts
        if to_ts:
            params["to"] = to_ts
        if collapse:
            params["collapse"] = collapse if "/CC-MAIN" not in base else collapse
        if extra_filter:
            params["filter"] = extra_filter
        resp = await self.client.get(base, params=params)
        if resp.status_code == 404:
            return []
        resp.raise_for_status()
        text = resp.text.strip()
        if not text:
            return []
        records: list[CdxRecord] = []
        for line in text.splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if "message" in row and "url" not in row:
                log.warning("CDX server message: %s", row.get("message"))
                continue
            status = str(row.get("status") or row.get("statuscode") or "")
            if status and status not in status_ok:
                continue
            records.append(
                CdxRecord(
                    url=str(row.get("url") or row.get("original") or ""),
                    timestamp=str(row.get("timestamp") or ""),
                    status=status,
                    mime=str(row.get("mime") or row.get("mimetype") or ""),
                    digest=str(row.get("digest") or ""),
                    length=str(row.get("length") or ""),
                    collection=collection,
                    source="http_cdx",
                    metadata={k: v for k, v in row.items() if k in ("offset", "filename")},
                )
            )
            if len(records) >= limit:
                break
        return records

    async def close(self) -> None:
        if self._owns_client:
            await self.client.aclose()

"""Site probing with ProjectDiscovery httpx CLI when available, Python fallback otherwise."""

from __future__ import annotations

import asyncio
import json
import logging
import re
import shutil
from dataclasses import dataclass, field
from typing import Any

import httpx

log = logging.getLogger("ilde.inspection.probe")

_TITLE_RE = re.compile(r"<title[^>]*>(.*?)</title>", re.IGNORECASE | re.DOTALL)
_META_GEN_RE = re.compile(r'<meta[^>]+name\s*=\s*["\']generator["\'][^>]*>', re.IGNORECASE)


@dataclass
class ProbeResult:
    url: str
    final_url: str = ""
    status_code: int | None = None
    title: str = ""
    headers: dict[str, str] = field(default_factory=dict)
    technologies: list[str] = field(default_factory=list)
    body: str = ""
    content_type: str = ""
    probe: str = "python"
    error: str | None = None


class SiteProbe:
    def __init__(
        self,
        *,
        user_agent: str = "ILDE-Crawler/1.0 (+https://ilde.local/bot; polite research crawler)",
        timeout: float = 20.0,
        client: httpx.AsyncClient | None = None,
        use_httpx_cli: bool = False,
        httpx_bin: str = "httpx",
    ):
        self.user_agent = user_agent
        self.timeout = timeout
        self.use_httpx_cli = use_httpx_cli and shutil.which(httpx_bin) is not None
        self.httpx_bin = httpx_bin
        self._owns_client = client is None
        self.client = client or httpx.AsyncClient(timeout=httpx.Timeout(timeout), follow_redirects=True, headers={"User-Agent": user_agent})

    async def _cli_probe(self, url: str) -> dict[str, Any]:
        cmd = [self.httpx_bin, "-json", "-silent", "-u", url, "-title", "-tech-detect", "-status-code", "-location"]
        proc = await asyncio.create_subprocess_exec(*cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        try:
            stdout, _stderr = await asyncio.wait_for(proc.communicate(), timeout=self.timeout + 5)
        except asyncio.TimeoutError:
            proc.kill()
            return {}
        for line in stdout.decode("utf-8", errors="ignore").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                return json.loads(line)
            except ValueError:
                continue
        return {}

    async def probe(self, url: str) -> ProbeResult:
        result = ProbeResult(url=url)
        cli_data: dict[str, Any] = {}
        if self.use_httpx_cli:
            try:
                cli_data = await self._cli_probe(url)
                result.probe = "httpx_cli"
            except Exception as exc:  # noqa: BLE001
                log.debug("httpx CLI failed: %s", exc)
        try:
            resp = await self.client.get(url)
        except Exception as exc:  # noqa: BLE001
            result.error = f"{type(exc).__name__}: {str(exc)[:200]}"
            if cli_data:
                result.status_code = cli_data.get("status_code")
                result.final_url = cli_data.get("url", url)
                result.technologies = list(cli_data.get("tech") or [])
                result.title = cli_data.get("title") or ""
            return result
        result.status_code = int(resp.status_code)
        result.final_url = str(resp.url)
        result.headers = {k.lower(): v for k, v in resp.headers.items()}
        result.content_type = result.headers.get("content-type", "")
        body = resp.text
        result.body = body[:2_000_000]
        m = _TITLE_RE.search(body)
        result.title = " ".join((m.group(1) if m else "").split())[:300]
        if cli_data:
            result.title = str(cli_data.get("title") or result.title)
            result.status_code = cli_data.get("status_code") or result.status_code
            result.technologies = list(cli_data.get("tech") or [])
        if not resp.is_success:
            result.error = f"HTTP {resp.status_code}"
        return result

    async def fetch_text(self, url: str, *, headers: dict[str, str] | None = None) -> httpx.Response | None:
        try:
            return await self.client.get(url, headers=headers)
        except Exception as exc:  # noqa: BLE001
            log.debug("fetch_text failed for %s: %s", url, exc)
            return None

    async def close(self) -> None:
        if self._owns_client:
            await self.client.aclose()

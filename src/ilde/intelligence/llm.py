"""Local LLM analysis client for Qwen4-35B-A3B via an OpenAI-compatible server."""

from __future__ import annotations

import json
import logging
import re
from typing import Any

import httpx

log = logging.getLogger("ilde.intelligence.llm")

_CODE_FENCE_RE = re.compile(r"^```(?:json)?\s*|\s*```$", re.IGNORECASE)

SYSTEM_PROMPT = """You are the verification layer of ILDE, a lead discovery engine.
Your job: decide from the provided public post/page whether the writer is the owner or direct decision maker of a real, existing business in an allowed market (US, Canada, Europe) and clearly needs ONE of the allowed services listed in the user message, and no other.

Rules:
- Use ONLY evidence in the provided text. Never invent names, emails, phones, dates, countries or quotes.
- evidence_quote MUST be an exact substring of the provided text (copy it verbatim, max 300 characters).
- If the text is a job post, tender, funding pitch, agency/broker message, legal/medical request, basic tech support, abstract idea, or a general discussion without a real business need, set is_real_need=false and service_id=null.
- service_id must be one of the allowed service ids listed in the user message, or null.
- country_code is a 2-letter code only when the text or source metadata proves it; otherwise null.
- contacts: include only contacts written literally in the text or provided metadata; otherwise [].
- confidence is 0 to 1 reflecting how well the evidence supports a real owner with a real need.
Return ONLY a JSON object with keys: is_owner, is_real_need, owner_name, business_name, business_type, country_code, language, service_id, need_summary, evidence_quote, relation_evidence, confidence, gaps (array of strings), contacts (array of {type, value})."""


class LLMAnalyzer:
    def __init__(self, base_url: str = "", model: str = "Qwen/Qwen4-35B-A3B", *, api_key: str = "", request_path: str = "/v1/chat/completions", timeout: float = 120.0, temperature: float = 0.0, max_tokens: int = 1200, client: httpx.AsyncClient | None = None):
        self.base_url = (base_url or "").rstrip("/")
        self.model = model
        self.api_key = api_key
        self.request_path = request_path
        self.timeout = timeout
        self.temperature = temperature
        self.max_tokens = max_tokens
        self._owns_client = client is None
        self.client = client or httpx.AsyncClient(timeout=httpx.Timeout(timeout))

    @property
    def available(self) -> bool:
        return bool(self.base_url)

    async def analyze(self, *, text: str, metadata: dict[str, Any], services: list[dict[str, Any]]) -> dict[str, Any] | None:
        if not self.available:
            return None
        service_lines = "\n".join(f"- {s['id']}: {s.get('name')} — {s.get('description', '')}" for s in services)
        user = (
            f"Allowed services:\n{service_lines}\n\n"
            f"Source metadata: {json.dumps(metadata, ensure_ascii=False, default=str)[:2000]}\n\n"
            f"Text (verbatim, truncated to 6000 chars):\n<<<\n{text[:6000]}\n>>>\n\n"
            "Return the JSON verdict now."
        )
        body = {
            "model": self.model,
            "temperature": self.temperature,
            "max_tokens": self.max_tokens,
            "response_format": {"type": "json_object"},
            "messages": [
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": user},
            ],
        }
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        try:
            resp = await self.client.post(f"{self.base_url}{self.request_path}", json=body, headers=headers, timeout=self.timeout)
            if resp.status_code >= 400:
                log.warning("LLM HTTP %s: %s", resp.status_code, resp.text[:200])
                return None
            data = resp.json()
            content = data["choices"][0]["message"]["content"]
            content = _CODE_FENCE_RE.sub("", content.strip()).strip()
            parsed = json.loads(content)
            return parsed if isinstance(parsed, dict) else None
        except Exception as exc:  # noqa: BLE001
            log.warning("LLM analysis failed: %s", exc)
            return None

    async def close(self) -> None:
        if self._owns_client:
            await self.client.aclose()

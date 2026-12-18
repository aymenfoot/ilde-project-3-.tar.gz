"""Telegram notifier: sends qualified opportunities to a Telegram chat via Bot API."""

from __future__ import annotations

import logging
from typing import Any

import httpx

log = logging.getLogger("ilde.notify.telegram")

SERVICE_LABELS = {
    "ai_agents": "وكلاء الذكاء الاصطناعي",
    "business_automation": "أتمتة الأعمال",
    "web_ecommerce": "الويب والتجارة الإلكترونية",
}


def _get(obj: Any, key: str, default: Any = None) -> Any:
    if isinstance(obj, dict):
        return obj.get(key, default)
    return getattr(obj, key, default)


def format_opportunity(opp: Any) -> str:
    """Build a short plain-text Telegram message for one opportunity."""
    service_id = str(_get(opp, "service_id", "") or "")
    service = SERVICE_LABELS.get(service_id, service_id or "غير محدد")
    status = str(_get(opp, "status", "") or "")
    status_label = {"qualified": "مؤهلة", "needs_review": "تحتاج مراجعة"}.get(status, status)
    name = _get(opp, "business_name") or _get(opp, "owner_name") or _get(opp, "origin_id") or "غير معروف"
    country = _get(opp, "country_code") or "غير محدد"
    need = str(_get(opp, "need_summary", "") or "").strip()
    evidence = str(_get(opp, "evidence_quote", "") or "").strip()
    source_url = str(_get(opp, "source_url", "") or "")
    quality = float(_get(opp, "quality_score", 0.0) or 0.0)
    confidence = float(_get(opp, "confidence", 0.0) or 0.0)

    lines = [
        "🎯 فرصة جديدة" + (f" — {status_label}" if status_label else ""),
        f"الخدمة: {service}",
        f"الجهة: {name}",
        f"الدولة: {country}",
    ]
    if need:
        lines.append(f"الاحتياج: {need[:300]}")
    if evidence:
        lines.append(f"الدليل: «{evidence[:200]}»")
    contacts = _get(opp, "contacts", []) or []
    shown = 0
    for c in contacts:
        value = str(_get(c, "value", "") or "").strip()
        if not value:
            continue
        ctype = str(_get(c, "type", "") or "contact")
        csource = str(_get(c, "source_url", "") or "").strip()
        lines.append(f"تواصل ({ctype}): {value}" + (f" — {csource}" if csource else ""))
        shown += 1
        if shown >= 3:
            break
    if shown == 0:
        lines.append("تواصل: لا توجد وسيلة مؤكدة بعد")
    if source_url:
        lines.append(f"المصدر: {source_url}")
    lines.append(f"الجودة: {quality:.2f} | الثقة: {confidence:.2f}")
    return "\n".join(lines)


class TelegramNotifier:
    """Minimal Telegram Bot API client (sendMessage + getUpdates)."""

    def __init__(
        self,
        token: str = "",
        chat_id: str = "",
        *,
        api_base: str = "https://api.telegram.org",
        timeout: float = 15.0,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self.token = (token or "").strip()
        self.chat_id = str(chat_id or "").strip()
        self.api_base = (api_base or "https://api.telegram.org").rstrip("/")
        self.timeout = timeout
        self._client = client

    @property
    def enabled(self) -> bool:
        # The chat_id can be discovered automatically from getUpdates.
        return bool(self.token)

    def _url(self, method: str) -> str:
        return f"{self.api_base}/bot{self.token}/{method}"

    async def _post(self, method: str, payload: dict[str, Any]) -> dict[str, Any]:
        if self._client is not None:
            resp = await self._client.post(self._url(method), json=payload, timeout=self.timeout)
        else:
            async with httpx.AsyncClient(timeout=self.timeout) as client:
                resp = await client.post(self._url(method), json=payload)
        try:
            data = resp.json()
        except Exception:  # noqa: BLE001
            data = {"ok": False, "error": f"HTTP {resp.status_code}"}
        if not isinstance(data, dict):
            data = {"ok": False, "error": "unexpected Telegram response"}
        data.setdefault("ok", resp.status_code == 200)
        return data

    async def _get(self, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        if self._client is not None:
            resp = await self._client.get(self._url(method), params=params or {}, timeout=self.timeout)
        else:
            async with httpx.AsyncClient(timeout=self.timeout) as client:
                resp = await client.get(self._url(method), params=params or {})
        try:
            data = resp.json()
        except Exception:  # noqa: BLE001
            data = {"ok": False, "error": f"HTTP {resp.status_code}"}
        if not isinstance(data, dict):
            data = {"ok": False, "error": "unexpected Telegram response"}
        data.setdefault("ok", resp.status_code == 200)
        return data

    async def send_message(self, text: str, *, chat_id: str | None = None) -> dict[str, Any]:
        target = str(chat_id or self.chat_id or "").strip()
        if not self.token:
            return {"ok": False, "skipped": True, "reason": "telegram token is not configured"}
        if not target:
            chats = await self.discover_chat_ids()
            if chats:
                target = str(chats[0]["chat_id"])
                self.chat_id = target
                log.info("Telegram chat_id auto-discovered: %s", target)
        if not target:
            return {"ok": False, "skipped": True, "reason": "no Telegram chat found; send /start to the bot and retry"}
        try:
            data = await self._post(
                "sendMessage",
                {"chat_id": target, "text": text[:4096], "disable_web_page_preview": True},
            )
        except Exception as exc:  # noqa: BLE001
            log.warning("Telegram sendMessage failed: %s", exc)
            return {"ok": False, "error": f"{type(exc).__name__}: {str(exc)[:200]}"}
        if not data.get("ok"):
            log.warning("Telegram rejected message: %s", data.get("description") or data.get("error"))
        return data

    async def send_opportunity(self, opp: Any) -> dict[str, Any]:
        return await self.send_message(format_opportunity(opp))

    async def discover_chat_ids(self) -> list[dict[str, Any]]:
        """Read recent getUpdates and return the chats that messaged the bot."""
        if not self.token:
            return []
        try:
            data = await self._get("getUpdates", {"limit": 100, "timeout": 0})
        except Exception as exc:  # noqa: BLE001
            log.warning("Telegram getUpdates failed: %s", exc)
            return []
        if not data.get("ok"):
            return []
        seen: dict[str, dict[str, Any]] = {}
        for update in data.get("result") or []:
            msg = update.get("message") or update.get("edited_message") or update.get("channel_post") or {}
            chat = msg.get("chat") or {}
            cid = chat.get("id")
            if cid is None:
                continue
            seen[str(cid)] = {
                "chat_id": str(cid),
                "type": chat.get("type"),
                "title": chat.get("title") or chat.get("username") or chat.get("first_name") or "",
            }
        return list(seen.values())

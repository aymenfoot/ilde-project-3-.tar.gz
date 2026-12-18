from types import SimpleNamespace

import httpx
import pytest

from ilde.models import Opportunity
from ilde.notify import TelegramNotifier, format_opportunity
from ilde.orchestrator import IldePipeline


def _opp(status: str = "qualified") -> Opportunity:
    return Opportunity(
        id="opp-1",
        capture_id="cap-1",
        origin_id="cafe-x.us",
        business_name="Cafe X",
        country_code="US",
        service_id="web_ecommerce",
        need_summary="We need a new online store for our cafe.",
        evidence_quote="We need a new website to sell our coffee online.",
        source_url="https://cafe-x.us/news/1",
        contacts=[{"type": "public_email", "value": "hello@cafe-x.us", "source_url": "https://cafe-x.us/contact", "verified": True}],
        quality_score=0.82,
        confidence=0.75,
        status=status,
    )


def test_format_opportunity_contains_evidence_and_contact():
    text = format_opportunity(_opp())
    assert "فرصة جديدة" in text
    assert "Cafe X" in text
    assert "US" in text
    assert "hello@cafe-x.us" in text
    assert "https://cafe-x.us/news/1" in text
    assert "0.82" in text


@pytest.mark.asyncio
async def test_telegram_send_message_uses_bot_api():
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"ok": True, "result": {"message_id": 1}})

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    notifier = TelegramNotifier("123:TEST", "9226709442", client=client)
    assert notifier.enabled
    result = await notifier.send_opportunity(_opp())
    await client.aclose()
    assert result["ok"] is True
    assert len(seen) == 1
    req = seen[0]
    assert req.url.path == "/bot123:TEST/sendMessage"
    import json

    body = json.loads(req.content)
    assert body["chat_id"] == "9226709442"
    assert "Cafe X" in body["text"]
    assert body["disable_web_page_preview"] is True


def test_settings_reads_telegram_token_from_env_txt(tmp_path, monkeypatch):
    from ilde.config import Settings

    monkeypatch.delenv("ILDE_TELEGRAM_BOT_TOKEN", raising=False)
    monkeypatch.delenv("ILDE_TELEGRAM_CHAT_ID", raising=False)
    monkeypatch.chdir(tmp_path)
    (tmp_path / "env.txt").write_text("# comment\nILDE_TELEGRAM_BOT_TOKEN=456:FROM_FILE\nILDE_TELEGRAM_CHAT_ID=\n", encoding="utf-8")
    settings = Settings.from_env()
    assert settings.telegram_bot_token == "456:FROM_FILE"
    assert settings.telegram_chat_id == ""
    # Real environment variables win over files.
    monkeypatch.setenv("ILDE_TELEGRAM_BOT_TOKEN", "789:FROM_ENV")
    assert Settings.from_env().telegram_bot_token == "789:FROM_ENV"


@pytest.mark.asyncio
async def test_telegram_auto_discovers_chat_id_when_missing():
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path)
        if request.url.path.endswith("/getUpdates"):
            return httpx.Response(200, json={"ok": True, "result": [{"update_id": 1, "message": {"chat": {"id": 4242, "type": "private"}}}]})
        return httpx.Response(200, json={"ok": True, "result": {"message_id": 7}})

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    notifier = TelegramNotifier("123:TEST", "", client=client)
    assert notifier.enabled
    result = await notifier.send_message("hello")
    await client.aclose()
    assert result["ok"] is True
    assert calls == ["/bot123:TEST/getUpdates", "/bot123:TEST/sendMessage"]
    assert notifier.chat_id == "4242"


@pytest.mark.asyncio
async def test_telegram_disabled_skips_without_request():
    def handler(request: httpx.Request) -> httpx.Response:  # pragma: no cover - must not run
        raise AssertionError("no request expected")

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    notifier = TelegramNotifier("", "", client=client)
    assert not notifier.enabled
    result = await notifier.send_opportunity(_opp())
    await client.aclose()
    assert result["ok"] is False and result["skipped"] is True


@pytest.mark.asyncio
async def test_telegram_discover_chat_ids():
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/bot123:TEST/getUpdates"
        return httpx.Response(
            200,
            json={
                "ok": True,
                "result": [
                    {"update_id": 1, "message": {"chat": {"id": 9226709442, "type": "private", "first_name": "Owner"}}},
                    {"update_id": 2, "message": {"chat": {"id": 9226709442, "type": "private", "first_name": "Owner"}}},
                ],
            },
        )

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    notifier = TelegramNotifier("123:TEST", "", client=client)
    chats = await notifier.discover_chat_ids()
    await client.aclose()
    assert chats == [{"chat_id": "9226709442", "type": "private", "title": "Owner"}]


@pytest.mark.asyncio
async def test_notify_opportunity_respects_status_filter():
    sent: list[Opportunity] = []

    class FakeNotifier:
        enabled = True

        async def send_opportunity(self, opp):
            sent.append(opp)
            return {"ok": True}

    pipeline = SimpleNamespace(notifier=FakeNotifier(), settings=SimpleNamespace(telegram_notify_statuses="qualified"))
    await IldePipeline._notify_opportunity(pipeline, _opp("needs_review"))
    assert sent == []
    await IldePipeline._notify_opportunity(pipeline, _opp("qualified"))
    assert len(sent) == 1

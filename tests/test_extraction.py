import pytest
import httpx

from ilde.extraction import ExtractionPipeline
from ilde.models import CaptureEvent

ARTICLE_HTML = """<!doctype html><html><head><title>New website needed</title>
<script type="application/ld+json">{"@type":"LocalBusiness","name":"Cafe X","telephone":"+1 617-555-0100","address":{"addressCountry":"US"}}</script>
</head><body><article><h1>Our cafe needs a new website</h1>
<p>We need a new website for our cafe in Boston because the old one is broken and customers cannot book a table. We want online booking and a simple menu page.</p>
<p>Please send offers to hello@cafe-x.us. We are a small family cafe with two locations in Boston and Cambridge.</p>
<p>The new site should show our menu, our opening hours, and let people reserve a table for dinner. We also want to sell gift cards online.</p>
<p>Our current website is slow, hard to update, and does not work well on phones. We have a small budget and want a simple solution.</p>
</article></body></html>"""


def _event(text: str, url: str = "https://cafe-x.us/news", content_type: str = "text/html") -> CaptureEvent:
    return CaptureEvent(
        event_id="evt_html",
        endpoint_id="ep1",
        source_url=url,
        title="",
        text=text,
        published_at="2026-12-16T10:00:00Z",
        captured_at="2026-12-16T12:00:00Z",
        metadata={"content_type": content_type},
    )


@pytest.mark.asyncio
async def test_trafilatura_extruct_pipeline():
    pipeline = ExtractionPipeline()
    doc = await pipeline.extract(_event(ARTICLE_HTML))
    assert doc.extractor == "trafilatura"
    assert "extruct" in doc.extractor_chain and "trafilatura" in doc.extractor_chain
    assert "We need a new website for our cafe in Boston" in doc.text
    assert "json-ld" in doc.structured
    assert "website" in doc.title.lower()
    assert doc.published_at == "2026-12-16T10:00:00Z"
    assert doc.content_hash
    await pipeline.close()


@pytest.mark.asyncio
async def test_plain_text_passthrough():
    pipeline = ExtractionPipeline()
    ev = _event("We need a new online store for our shop in Leeds. Contact hello@shop.co.uk.", content_type="text/plain")
    doc = await pipeline.extract(ev)
    assert doc.extractor == "plain"
    assert "online store" in doc.text
    await pipeline.close()


@pytest.mark.asyncio
async def test_builtin_and_tika_fallback():
    html = "<html><body><div>Hi</div></body></html>"
    called = []

    def handler(request: httpx.Request) -> httpx.Response:
        called.append(str(request.url))
        assert request.url.path == "/tika"
        return httpx.Response(200, text="Tika extracted long text: We need a booking system for our restaurant in Berlin. Contact us for a quote.")

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    pipeline = ExtractionPipeline(tika_url="http://tika:9998", client=client)
    doc = await pipeline.extract(_event(html))
    assert "tika" in doc.extractor_chain
    assert doc.extractor == "tika"
    assert "booking system" in doc.text
    assert called
    await pipeline.close()
    await client.aclose()


@pytest.mark.asyncio
async def test_builtin_fallback_without_tika():
    html = "<html><head><title>Raw</title></head><body><p></p><p>Short.</p></body></html>"
    pipeline = ExtractionPipeline(tika_url="")
    doc = await pipeline.extract(_event(html))
    # Trafilatura or builtin must still return readable source text, never crash.
    assert doc.text
    assert doc.extractor in ("trafilatura", "builtin", "scrapling")
    await pipeline.close()

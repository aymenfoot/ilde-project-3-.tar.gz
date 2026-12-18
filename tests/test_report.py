from __future__ import annotations

from ilde.report import SERVICE_LABELS, render_opportunities_html, report_stats_from, write_report


def _opp(**overrides):
    base = {
        "id": "opp-1",
        "service_id": "business_automation",
        "status": "qualified",
        "business_name": "Acme & Sons <Ltd>",
        "owner_name": "Jane Doe",
        "business_type": "restaurant",
        "country_code": "US",
        "language": "en",
        "need_summary": "They need an automated booking workflow.",
        "evidence_quote": "We are looking for a partner to automate intake.",
        "relation_evidence": "Owner-published website acme.us",
        "source_url": "https://example.com/need?x=1&y=2",
        "published_at": "2026-12-16T10:00:00Z",
        "discovered_at": "2026-12-16T12:00:00Z",
        "quality_score": 0.81,
        "confidence": 0.77,
        "reasons": ["explicit_need_evidence", "quote_verified_in_source"],
        "gaps": [],
        "contacts": [
            {"type": "public_email", "value": "owner@example.com", "source_url": "https://example.com/contact", "verified": True},
            {"type": "phone", "value": "", "source_url": ""},
        ],
    }
    base.update(overrides)
    return base


def test_report_renders_arabic_cards_and_escapes_html():
    html = render_opportunities_html([_opp()], generated_at="2026-01-01 00:00 UTC")
    assert '<html lang="ar" dir="rtl">' in html
    assert "الطلبات المؤهلة فقط" in html
    assert "أتمتة الأعمال" in html
    assert "مؤهلة" in html
    assert "Acme &amp; Sons &lt;Ltd&gt;" in html
    assert "owner@example.com" in html
    # Empty contact values are skipped.
    assert "هاتف" not in html
    assert "https://example.com/need?x=1&amp;y=2" in html
    assert "عدد الفرص: 1" in html
    # Full opportunity record fields required by the task.
    assert "Jane Doe" in html
    assert "restaurant" in html
    assert "تاريخ النشر" in html and "تاريخ الاكتشاف" in html
    assert "دليل العلاقة" in html
    assert "أسباب التأهيل" in html
    assert "explicit_need_evidence" in html


def test_report_empty_state():
    html = render_opportunities_html([])
    assert "لا توجد فرص بعد" in html
    assert "عدد الفرص: 0" in html


def test_report_shows_only_qualified_by_default():
    items = [
        _opp(id="opp-1", status="qualified", business_name="Qualified Biz"),
        _opp(id="opp-2", status="needs_review", business_name="Review Biz"),
    ]
    html = render_opportunities_html(items)
    assert "Qualified Biz" in html
    assert "Review Biz" not in html
    assert "عدد الفرص: 1" in html
    # Explicitly asking for other statuses shows them.
    html_all = render_opportunities_html(items, only_qualified=False)
    assert "Qualified Biz" in html_all and "Review Biz" in html_all
    assert "عدد الفرص: 2" in html_all


def test_report_accepts_objects_with_to_dict_and_writes_file(tmp_path):
    class Opp:
        def to_dict(self):
            return _opp(service_id="ai_agents", business_name="Bot Co", contacts=[])

    result = write_report(tmp_path / "out" / "opps.html", [Opp()])
    assert result["ok"] is True
    assert result["count"] == 1
    text = (tmp_path / "out" / "opps.html").read_text(encoding="utf-8")
    assert "وكلاء الذكاء الاصطناعي" in text
    assert "لا توجد وسيلة مؤكدة بعد" in text
    assert "تحديث تلقائي كل 30 ثانية" in text
    assert '<meta http-equiv="refresh" content="30">' in text


def test_report_has_search_filters_auto_refresh_and_three_services():
    html = render_opportunities_html([_opp(service_id="ai_agents")], refresh_seconds=15, stats=report_stats_from({"opportunities_by_status": {"qualified": 1, "needs_review": 2}, "origins": 5, "documents": 9}))
    assert '<meta http-equiv="refresh" content="15">' in html
    assert 'id="q"' in html and 'id="svc"' in html
    assert len(SERVICE_LABELS) == 3
    for sid, label in SERVICE_LABELS.items():
        assert f'value="{sid}"' in html
        assert label in html
    assert "وكلاء الذكاء الاصطناعي" in html
    assert ">5<" in html and "مصدر مكتشف" in html
    assert "محتوى مفهرس" in html


def test_report_stats_from_defaults():
    s = report_stats_from(None, qualified_fallback=3)
    assert s == {"qualified": 3, "needs_review": 0, "origins": 0, "documents": 0}

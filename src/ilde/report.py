"""Light, self-contained HTML dashboard of QUALIFIED opportunities.

Needs no Telegram token and no external service. The page is one HTML file
(Arabic, RTL, light theme, no external requests). Open it in any browser, or
view it live at GET / from the API.

By default only opportunities with status "qualified" are rendered. Pass
only_qualified=False (CLI: --status needs_review / all) to render others.
"""

from __future__ import annotations

from datetime import datetime, timezone
from html import escape
from pathlib import Path
from typing import Any

SERVICE_LABELS = {
    "ai_agents": "وكلاء الذكاء الاصطناعي",
    "business_automation": "أتمتة الأعمال",
    "web_ecommerce": "المواقع والمتاجر الإلكترونية",
}
STATUS_LABELS = {
    "qualified": "مؤهلة",
    "needs_review": "تحتاج مراجعة",
    "rejected": "مرفوضة",
}
CONTACT_LABELS = {
    "public_email": "بريد عام",
    "email": "بريد",
    "business_phone": "هاتف العمل",
    "phone": "هاتف",
    "contact_form": "نموذج تواصل",
    "contact_page": "صفحة تواصل",
    "public_social_profile": "حساب عام",
    "public_business_profile": "ملف نشاط عام",
    "mailto": "بريد",
    "tel": "هاتف",
}

_CSS = """
:root { color-scheme: light; }
* { box-sizing: border-box; }
body { margin: 0; font-family: "Segoe UI", Tahoma, Arial, sans-serif; background: #f3f6f9; color: #1c2733; line-height: 1.7; font-size: 15px; }
a { color: #0b5cad; word-break: break-word; }
.top { background: linear-gradient(135deg, #0f3a5f, #14588a); color: #fff; padding: 20px 0 18px; }
.wrap { max-width: 1040px; margin: 0 auto; padding: 0 16px; }
.top-in { display: flex; flex-wrap: wrap; align-items: flex-end; justify-content: space-between; gap: 10px; }
.brand { font-weight: 700; letter-spacing: 2px; font-size: 13px; opacity: .85; }
.top h1 { margin: 2px 0 0; font-size: 22px; font-weight: 700; }
.top .meta { font-size: 13px; opacity: .92; display: flex; align-items: center; gap: 6px; flex-wrap: wrap; }
.dot { width: 8px; height: 8px; border-radius: 50%; background: #5ef2a0; display: inline-block; box-shadow: 0 0 0 3px rgba(94,242,160,.25); }
.stats { display: grid; grid-template-columns: repeat(auto-fit, minmax(150px, 1fr)); gap: 12px; margin: 18px 0 10px; }
.stat { background: #fff; border: 1px solid #dde5ee; border-radius: 12px; padding: 12px 14px; }
.stat b { display: block; font-size: 24px; line-height: 1.2; color: #0f3a5f; }
.stat span { font-size: 13px; color: #5b6b7b; }
.toolbar { display: flex; flex-wrap: wrap; gap: 10px; margin: 12px 0 16px; }
.toolbar input, .toolbar select { font: inherit; padding: 9px 12px; border: 1px solid #cfdae6; border-radius: 10px; background: #fff; color: inherit; }
.toolbar input { flex: 1 1 220px; }
.toolbar select { flex: 0 1 230px; }
.card { background: #fff; border: 1px solid #dde5ee; border-radius: 14px; padding: 16px 18px; margin: 0 0 14px; box-shadow: 0 1px 2px rgba(16,42,67,.04); }
.card h2 { margin: 0 0 4px; font-size: 18px; display: flex; flex-wrap: wrap; align-items: center; gap: 8px; }
.badge { display: inline-block; font-size: 12px; font-weight: 600; padding: 2px 9px; border-radius: 999px; background: #e8eef5; color: #3c4d5f; }
.badge.qualified { background: #d9f2e3; color: #0d6b3a; }
.badge.needs_review { background: #fff1cc; color: #7a5600; }
.badge.service { background: #e3eefb; color: #0f4c81; }
.badge.country { background: #eef3f7; color: #3c4d5f; }
.grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(230px, 1fr)); gap: 4px 18px; margin-top: 8px; }
.row { margin: 3px 0; }
.row b { color: #4a5b6d; font-weight: 600; }
.full { grid-column: 1 / -1; }
.quote { background: #f5f8fb; border-inline-start: 3px solid #14588a; padding: 7px 11px; margin: 6px 0; border-radius: 6px; white-space: pre-wrap; }
.chips { display: flex; flex-wrap: wrap; gap: 6px; margin-top: 4px; }
.chip { font-size: 12px; background: #eef3f7; color: #3c4d5f; padding: 1px 8px; border-radius: 999px; }
.chip.gap { background: #fff1cc; color: #7a5600; }
.scores { margin-top: 10px; padding-top: 8px; border-top: 1px dashed #dde5ee; font-size: 13px; color: #5b6b7b; display: flex; flex-wrap: wrap; gap: 8px 18px; }
.empty { text-align: center; color: #5b6b7b; padding: 46px 12px; background: #fff; border: 1px dashed #cfdae6; border-radius: 14px; }
.empty b { display: block; font-size: 17px; color: #33465a; margin-bottom: 4px; }
.foot { text-align: center; font-size: 12px; color: #7c8b9a; padding: 8px 0 36px; }
@media (max-width: 560px) { .top h1 { font-size: 19px; } .card { padding: 13px 14px; } }
"""

_JS = """
(function () {
  var q = document.getElementById('q');
  var svc = document.getElementById('svc');
  var cards = Array.prototype.slice.call(document.querySelectorAll('[data-card]'));
  var empty = document.getElementById('filtered-empty');
  function apply() {
    var text = (q && q.value || '').trim().toLowerCase();
    var wanted = svc ? svc.value : '';
    var shown = 0;
    cards.forEach(function (c) {
      var okText = !text || (c.getAttribute('data-search') || '').indexOf(text) !== -1;
      var okSvc = !wanted || c.getAttribute('data-service') === wanted;
      var ok = okText && okSvc;
      c.style.display = ok ? '' : 'none';
      if (ok) shown += 1;
    });
    if (empty) empty.style.display = (cards.length && shown === 0) ? '' : 'none';
  }
  if (q) q.addEventListener('input', apply);
  if (svc) svc.addEventListener('change', apply);
})();
"""


def _row(opp: Any, key: str, default: Any = None) -> Any:
    if isinstance(opp, dict):
        return opp.get(key, default)
    return getattr(opp, key, default)


def _as_dict(opp: Any) -> dict[str, Any]:
    if hasattr(opp, "to_dict"):
        return opp.to_dict()
    if isinstance(opp, dict):
        return opp
    return {k: v for k, v in vars(opp).items()}


def _esc(value: Any) -> str:
    return escape(str(value if value is not None else ""), quote=True)


def _fmt_dt(value: Any) -> str:
    raw = str(value or "").strip()
    if not raw:
        return ""
    return raw.replace("T", " ")[:16] + (" UTC" if raw.endswith("Z") or raw.endswith("+00:00") else "")


def _link(url: str, label: str | None = None) -> str:
    if not url:
        return ""
    safe = _esc(url)
    return f'<a href="{safe}" target="_blank" rel="noopener noreferrer">{_esc(label or url)}</a>'


def _render_card(data: dict[str, Any]) -> str:
    service_id = str(data.get("service_id") or "")
    service = SERVICE_LABELS.get(service_id, service_id or "غير محدد")
    status = str(data.get("status") or "")
    status_label = STATUS_LABELS.get(status, status or "غير محدد")
    name = data.get("business_name") or data.get("owner_name") or data.get("origin_id") or "غير معروف"
    owner = str(data.get("owner_name") or "").strip()
    business_type = str(data.get("business_type") or "").strip()
    country = str(data.get("country_code") or "").strip()
    language = str(data.get("language") or "").strip()
    need = str(data.get("need_summary") or "").strip()
    quote = str(data.get("evidence_quote") or "").strip()
    source_url = str(data.get("source_url") or "").strip()
    relation = str(data.get("relation_evidence") or "").strip()
    published = _fmt_dt(data.get("published_at"))
    discovered = _fmt_dt(data.get("discovered_at"))
    quality = float(data.get("quality_score") or 0.0)
    confidence = float(data.get("confidence") or 0.0)
    reasons = [str(r) for r in (data.get("reasons") or [])][:8]
    gaps = [str(g) for g in (data.get("gaps") or [])][:8]

    rows: list[str] = []
    if owner:
        rows.append(f'<div class="row"><b>صاحب المشروع:</b> {_esc(owner)}</div>')
    if business_type:
        rows.append(f'<div class="row"><b>نوع النشاط:</b> {_esc(business_type)}</div>')
    rows.append(f'<div class="row"><b>الدولة:</b> {_esc(country or "غير محدد")}</div>')
    if language:
        rows.append(f'<div class="row"><b>اللغة:</b> {_esc(language)}</div>')
    if published:
        rows.append(f'<div class="row"><b>تاريخ النشر:</b> {_esc(published)}</div>')
    if discovered:
        rows.append(f'<div class="row"><b>تاريخ الاكتشاف:</b> {_esc(discovered)}</div>')

    full: list[str] = []
    if need:
        full.append(f'<div class="row full"><b>وصف الحاجة:</b> {_esc(need[:700])}</div>')
    if quote:
        full.append(f'<div class="row full"><b>الدليل من المصدر:</b><div class="quote">{_esc(quote[:600])}</div></div>')
    if relation:
        full.append(f'<div class="row full"><b>دليل العلاقة:</b> {_esc(relation[:400])}</div>')

    contact_parts: list[str] = []
    shown = 0
    for c in data.get("contacts") or []:
        if not isinstance(c, dict):
            continue
        value = str(c.get("value") or "").strip()
        if not value:
            continue
        ctype = str(c.get("type") or "")
        ctype_label = CONTACT_LABELS.get(ctype, ctype or "تواصل")
        csource = str(c.get("source_url") or "").strip()
        line = f"<b>{_esc(ctype_label)}:</b> {_esc(value)}"
        if csource:
            line += f" — المصدر: {_link(csource)}"
        if c.get("verified") is False:
            line += ' <span class="chip">غير متحقق</span>'
        contact_parts.append(f'<div class="row">{line}</div>')
        shown += 1
        if shown >= 5:
            break
    if contact_parts:
        full.append('<div class="row full"><b>وسائل التواصل المنشورة:</b>' + "".join(contact_parts) + "</div>")
    else:
        full.append('<div class="row full"><b>وسائل التواصل المنشورة:</b> لا توجد وسيلة مؤكدة بعد</div>')

    if source_url:
        full.append(f'<div class="row full"><b>رابط المصدر الأصلي:</b> {_link(source_url)}</div>')

    chips = ""
    if reasons:
        chips += '<div class="chips">' + "".join(f'<span class="chip">{_esc(r)}</span>' for r in reasons) + "</div>"
    if gaps:
        chips += '<div class="chips">' + "".join(f'<span class="chip gap">ناقص: {_esc(g)}</span>' for g in gaps) + "</div>"
    if chips:
        full.append(f'<div class="row full"><b>أسباب التأهيل وما يحتاج مراجعة:</b>{chips}</div>')

    parts = [
        f'<article class="card" data-card data-service="{_esc(service_id)}">',
        "<h2>"
        + _esc(str(name))
        + f' <span class="badge {_esc(status if status in ("qualified", "needs_review") else "other")}">{_esc(status_label)}</span>'
        + (f' <span class="badge service">{_esc(service)}</span>' if service_id else "")
        + (f' <span class="badge country">{_esc(country)}</span>' if country else "")
        + "</h2>",
        '<div class="grid">' + "".join(rows) + "</div>",
        "".join(full),
        f'<div class="scores"><span><b>الجودة:</b> {quality:.2f}</span><span><b>الثقة:</b> {confidence:.2f}</span></div>',
        "</article>",
    ]
    return "\n".join(parts)


def report_stats_from(stats: dict[str, Any] | None, *, qualified_fallback: int = 0) -> dict[str, int]:
    """Build the dashboard counters from Repository.stats() output."""
    stats = stats or {}
    by = stats.get("opportunities_by_status") or {}
    return {
        "qualified": int(by.get("qualified", qualified_fallback) or 0),
        "needs_review": int(by.get("needs_review", 0) or 0),
        "origins": int(stats.get("origins", 0) or 0),
        "documents": int(stats.get("documents", 0) or 0),
    }


def render_opportunities_html(
    opportunities: list[Any],
    *,
    title: str = "ILDE — الطلبات المؤهلة",
    generated_at: str | None = None,
    only_qualified: bool = True,
    stats: dict[str, Any] | None = None,
    refresh_seconds: int = 0,
) -> str:
    """Render a standalone Arabic HTML dashboard for the given opportunities."""
    now = generated_at or datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    all_items = [_as_dict(o) for o in opportunities]
    items = [d for d in all_items if str(d.get("status") or "") == "qualified"] if only_qualified else all_items
    cards = "\n".join(_render_card(d) for d in items)

    stats = stats or {"qualified": len(items)}
    stat_defs = [
        (stats.get("qualified", len(items)), "فرصة مؤهلة"),
        (stats.get("needs_review"), "قيد المراجعة"),
        (stats.get("origins"), "مصدر مكتشف"),
        (stats.get("documents"), "محتوى مفهرس"),
    ]
    stat_html = "".join(
        f'<div class="stat"><b>{int(v)}</b><span>{escape(label)}</span></div>'
        for v, label in stat_defs
        if v is not None
    )

    service_options = "".join(
        f'<option value="{escape(sid)}">{escape(label)}</option>' for sid, label in SERVICE_LABELS.items()
    )
    meta_refresh = f'<meta http-equiv="refresh" content="{int(refresh_seconds)}">\n' if refresh_seconds and refresh_seconds > 0 else ""
    refresh_note = f" — تحديث تلقائي كل {int(refresh_seconds)} ثانية" if refresh_seconds and refresh_seconds > 0 else ""

    if items:
        body = (
            '<div class="toolbar">'
            '<input id="q" type="search" placeholder="ابحث بالاسم أو الدولة أو الاحتياج أو الدليل…" aria-label="بحث">'
            f'<select id="svc" aria-label="تصفية بالخدمة"><option value="">كل الخدمات</option>{service_options}</select>'
            "</div>"
            f'<div id="cards">{cards}</div>'
            '<div class="empty" id="filtered-empty" style="display:none"><b>لا نتائج مطابقة للبحث.</b></div>'
        )
    else:
        body = '<div class="empty"><b>لا توجد فرص بعد.</b>المحرك يعمل، وستظهر الطلبات المؤهلة هنا تلقائيًا.</div>'

    heading = "الطلبات المؤهلة فقط" if only_qualified else "الفرص"
    return (
        "<!doctype html>\n"
        '<html lang="ar" dir="rtl">\n<head>\n<meta charset="utf-8">\n'
        '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
        f"{meta_refresh}"
        f"<title>{escape(title)}</title>\n<style>{_CSS}</style>\n</head>\n<body>\n"
        f'<header class="top"><div class="wrap top-in">'
        f'<div><div class="brand">ILDE</div><h1>{escape(title)}</h1></div>'
        f'<div class="meta"><span class="dot"></span>{escape(heading)} — عدد الفرص: {len(items)} — آخر تحديث: {escape(now)}{escape(refresh_note)}</div>'
        f"</div></header>\n"
        f'<main class="wrap">\n<section class="stats">{stat_html}</section>\n{body}\n'
        f'<div class="foot">ILDE — Independent Lead Discovery Engine · لا تُعرض هنا إلا الفرص المؤهلة بأدلتها</div>\n'
        f"</main>\n<script>{_JS}</script>\n</body>\n</html>\n"
    )


def write_report(
    path: str | Path,
    opportunities: list[Any],
    *,
    title: str = "ILDE — الطلبات المؤهلة",
    only_qualified: bool = True,
    stats: dict[str, Any] | None = None,
    refresh_seconds: int = 30,
) -> dict[str, Any]:
    """Write the HTML report to disk and return a small summary."""
    target = Path(path)
    if target.parent and str(target.parent) not in ("", "."):
        target.parent.mkdir(parents=True, exist_ok=True)
    html = render_opportunities_html(
        opportunities,
        title=title,
        only_qualified=only_qualified,
        stats=stats,
        refresh_seconds=refresh_seconds,
    )
    target.write_text(html, encoding="utf-8")
    count = sum(1 for o in opportunities if (not only_qualified or str(_as_dict(o).get("status") or "") == "qualified"))
    return {"ok": True, "path": str(target), "count": count}

"""Branded outputs: the email banner and small PDF reports (sent by email or Telegram).

Brand comes from settings: COMPANY_NAME, TEAM_NAME, COMPANY_ADDRESS (default "IIIT Kota").
"""
from __future__ import annotations

import html
import io
from datetime import date

from app.config import settings


def brand() -> dict:
    s = settings()
    return {"company": getattr(s, "company_name", "") or "Countercheck",
            "team": getattr(s, "team_name", "") or "Countercheck team",
            "address": getattr(s, "company_address", "") or "IIIT Kota, Rajasthan"}


def email_html(body: str) -> str:
    """Plain-text body -> HTML with a banner on top and the address at the bottom. Bullet lines stay bullets."""
    b = brand()
    paras, items = [], []
    for line in body.splitlines():
        t = line.strip()
        if t[:2] in ("- ", "• ", "* "):
            items.append(f"<li>{html.escape(t[2:])}</li>")
            continue
        if items:
            paras.append(f"<ul style='margin:6px 0 12px 18px;padding:0'>{''.join(items)}</ul>"); items = []
        paras.append(f"<p style='margin:0 0 12px'>{html.escape(t)}</p>" if t else "")
    if items:
        paras.append(f"<ul style='margin:6px 0 12px 18px;padding:0'>{''.join(items)}</ul>")
    return f"""<!doctype html><html><body style="margin:0;background:#eef0f3;font-family:Arial,Helvetica,sans-serif;color:#111216">
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="background:#eef0f3;padding:24px 0"><tr><td align="center">
<table role="presentation" width="600" cellpadding="0" cellspacing="0" style="background:#ffffff;border-radius:12px;overflow:hidden">
<tr><td style="background:#111216;padding:18px 24px">
  <span style="display:inline-block;width:14px;height:14px;border-radius:4px;background:#2f6fed;vertical-align:middle"></span>
  <span style="color:#ffffff;font-size:17px;font-weight:bold;vertical-align:middle;margin-left:8px">{html.escape(b['company'])}</span>
  <span style="color:#9ba1aa;font-size:12px;float:right;line-height:18px">{html.escape(b['team'])}</span></td></tr>
<tr><td style="padding:24px;font-size:14px;line-height:1.6">{''.join(paras)}</td></tr>
<tr><td style="padding:14px 24px;border-top:1px solid #e6e8ec;color:#6b7280;font-size:12px">
  {html.escape(b['company'])} · {html.escape(b['team'])} · {html.escape(b['address'])}<br>
  Sent by a procurement agent after a person approved it.</td></tr>
</table></td></tr></table></body></html>"""


def leveling_pdf(result: dict, *, company: str, team: str, address: str, names: dict | None = None) -> bytes:
    """One-page bid comparison: quoted vs like-for-like totals, and the excluded items."""
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import getSampleStyleSheet
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

    names = names or {}
    st = getSampleStyleSheet()
    rs = lambda x: f"Rs {x:,.0f}" if isinstance(x, (int, float)) else "-"  # noqa: E731
    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4, title="Bid comparison", author=f"{company} - {team}")
    rows = [["Bid", "Vendor", "Quoted", "Like-for-like (low)", "Like-for-like (high)", "Excluded"]]
    for v, t in sorted((result.get("totals") or {}).items()):
        lo, hi = t.get("adjusted_range") or [t.get("quoted"), t.get("quoted")]
        rows.append([v, (t.get("vendor") or names.get(v, ""))[:28], rs(t.get("quoted")), rs(lo), rs(hi), str(t.get("excluded_items", 0))])
    tbl = Table(rows, repeatRows=1, colWidths=[30, 140, 80, 95, 95, 50])
    tbl.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#111216")), ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
                             ("FONTSIZE", (0, 0), (-1, -1), 8.5), ("ALIGN", (2, 1), (-1, -1), "RIGHT"),
                             ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#f3f4f6")]),
                             ("LINEBELOW", (0, 0), (-1, -1), 0.25, colors.HexColor("#e6e8ec"))]))
    story = [Paragraph(f"<b>{html.escape(company)}</b> · {html.escape(team)}", st["Normal"]), Spacer(1, 6),
             Paragraph("Bid comparison (like for like)", st["Title"]),
             Paragraph(f"{date.today():%d %b %Y} · excluded items priced from the other bids' range", st["Normal"]), Spacer(1, 10), tbl]
    exc = result.get("exclusions") or []
    if exc:
        story += [Spacer(1, 14), Paragraph("Items a bid left out", st["Heading3"])]
        er = [["Bid", "Item", "Others quoted (range)"]] + [[e.get("vendor", ""), f"{e.get('code', '')} {e.get('description', '')}"[:60],
                                                           f"{rs((e.get('range_inr') or [None])[0])} - {rs((e.get('range_inr') or [None, None])[-1])}"] for e in exc[:20]]
        t2 = Table(er, colWidths=[30, 300, 160])
        t2.setStyle(TableStyle([("FONTSIZE", (0, 0), (-1, -1), 8.5), ("LINEBELOW", (0, 0), (-1, -1), 0.25, colors.HexColor("#e6e8ec")),
                                ("TEXTCOLOR", (0, 0), (-1, 0), colors.HexColor("#6b7280"))]))
        story.append(t2)
    story += [Spacer(1, 18), Paragraph(f"{html.escape(company)} · {html.escape(team)} · {html.escape(address)}", st["Normal"])]
    doc.build(story)
    return buf.getvalue()

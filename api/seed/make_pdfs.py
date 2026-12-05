"""Generate the demo tender: an RFQ and 4 vendor bid PDFs with ONE planted cover bid (C copies A).

Everything here is synthetic and labelled as such in the app.
Usage (from the api folder):  python -m seed.make_pdfs      -> writes seed/demo/*.pdf + seed/demo/tender.json
"""
from __future__ import annotations

import io
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np
from pypdf import PdfReader, PdfWriter
from reportlab.lib.pagesizes import A4
from reportlab.pdfgen import canvas

OUT = Path(__file__).parent / "demo"
RNG = np.random.default_rng(2026)

PROJECT = "Kota Data Hall, Phase 1"
PACKAGE = "LT Switchgear and Panels"
ESTIMATE_INR = 1_65_00_000

RFQ_TEXT = (
    "Supply, installation, testing and commissioning of LT switchgear and panels as per the attached specification. "
    "All prices shall be exclusive of GST and inclusive of freight to site. "
    "Bidders shall quote for every line item; any exclusion must be stated clearly. "
    "Delivery to site within 10 weeks of purchase order."
)

# (code, description, kind, qty, unit, base unit price INR)
LINES = [
    ("EQ-01", "Main LT panel 4000A, ACB incomer", "equipment", 1, "no", 1850000),
    ("EQ-02", "Sub-distribution panel 1600A", "equipment", 2, "no", 620000),
    ("EQ-03", "Air circuit breaker 2500A, 4P", "equipment", 2, "no", 410000),
    ("EQ-04", "MCCB 630A, 4P, 50kA", "equipment", 6, "no", 86000),
    ("EQ-05", "MCCB 250A, 4P, 36kA", "equipment", 12, "no", 31000),
    ("EQ-06", "APFC panel 600 kVAr", "equipment", 1, "no", 540000),
    ("EQ-07", "Busduct 2500A, aluminium", "equipment", 60, "m", 21500),
    ("EQ-08", "Busduct tap-off box 400A", "equipment", 8, "no", 38000),
    ("EQ-09", "Multifunction meter, class 0.5S", "equipment", 24, "no", 14500),
    ("EQ-10", "Surge protection device, type 1+2", "equipment", 6, "no", 26000),
    ("EQ-11", "LT XLPE cable 3.5C x 300 sq mm", "equipment", 900, "m", 2450),
    ("EQ-12", "LT XLPE cable 3.5C x 150 sq mm", "equipment", 1200, "m", 1320),
    ("EQ-13", "Cable tray, ladder type 600 mm", "equipment", 400, "m", 1850),
    ("EQ-14", "Earthing strip, copper 50x6", "equipment", 350, "m", 1650),
    ("EQ-15", "Cable glands and lugs, lot", "equipment", 1, "lot", 185000),
    ("EQ-16", "Panel space heaters and lighting kit", "equipment", 10, "set", 6500),
    ("EQ-17", "Rubber mats, 1100V class", "equipment", 30, "no", 4200),
    ("EQ-18", "Spares as per specification", "equipment", 1, "lot", 240000),
    ("LB-01", "Unloading and shifting of panels to room", "labour", 1, "lot", 95000),
    ("LB-02", "Erection of main LT panel", "labour", 1, "no", 140000),
    ("LB-03", "Erection of sub-distribution panels", "labour", 2, "no", 62000),
    ("LB-04", "Installation of busduct incl. supports", "labour", 60, "m", 2400),
    ("LB-05", "Laying of cable on tray, 300 sq mm", "labour", 900, "m", 310),
    ("LB-06", "Laying of cable on tray, 150 sq mm", "labour", 1200, "m", 220),
    ("LB-07", "Cable termination, 300 sq mm", "labour", 48, "no", 2900),
    ("LB-08", "Cable termination, 150 sq mm", "labour", 72, "no", 1800),
    ("LB-09", "Cable tray installation incl. hangers", "labour", 400, "m", 420),
    ("LB-10", "Earthing system installation and testing", "labour", 1, "lot", 160000),
    ("LB-11", "Meter wiring and SCADA interface", "labour", 24, "no", 3800),
    ("LB-12", "Pre-commissioning checks", "labour", 1, "lot", 120000),
    ("LB-13", "Testing and commissioning incl. relay settings", "labour", 1, "lot", 310000),
    ("LB-14", "Third-party inspection support", "labour", 1, "lot", 85000),
    ("LB-15", "As-built drawings and O&M manuals", "labour", 1, "lot", 70000),
    ("LB-16", "Site supervision, 10 weeks", "labour", 10, "week", 42000),
    ("LB-17", "Scaffolding and tools", "labour", 1, "lot", 55000),
    ("LB-18", "Housekeeping and debris removal", "labour", 1, "lot", 38000),
    ("LB-19", "Training of client operators", "labour", 2, "day", 25000),
    ("LB-20", "Defect liability support, 12 months", "labour", 1, "lot", 90000),
]

VENDORS = {
    "A": dict(name="Shakti Electricals Pvt Ltd", city="Jaipur", phone="+91 141 401 2290", email="bids@shaktielectricals.example",
              author="accounts-ps", markup=1.10, noise=0.06, lead_weeks=9),
    "B": dict(name="Bharat Switchgear Works", city="Udaipur", phone="+91 294 252 7781", email="tenders@bharatsgw.example",
              author="Rakesh Meena", markup=1.12, noise=0.08, lead_weeks=8),
    "C": dict(name="Chambal Power Systems", city="Kota", phone="+91 744 239 6604", email="sales@chambalpower.example",
              author="accounts-ps", markup=None, noise=None, lead_weeks=10),   # cover bid built from A
    "D": dict(name="Desert Grid Engineering LLP", city="Bikaner", phone="+91 151 220 4471", email="office@desertgrid.example",
              author="DGE Estimation", markup=1.06, noise=0.07, lead_weeks=11),
}

# Terms text. A and C share sentences with the same misspellings ("comissioning", "certifed", "guarentee").
TERMS = {
    "A": ["Our scope includes comissioning of all panels by certifed engineers deputed from our Jaipur office.",
          "Warranty guarentee of 18 months from the date of comissioning or 24 months from supply, whichever is earlier.",
          "Payment terms: 10% advance, 80% against delivery, 10% after comissioning.",
          "Prices are firm for the delivery period stated in this offer."],
    "B": ["Testing and commissioning is excluded from this offer and can be quoted separately on request.",
          "Warranty of 12 months from commissioning.",
          "Payment terms: 20% advance, 70% against delivery, 10% after handover.",
          "Our offer is valid for 60 days from the date of submission."],
    "C": ["Our scope includes comissioning of all panels by certifed engineers deputed from our Kota office.",
          "Warranty guarentee of 18 months from the date of comissioning or 24 months from supply, whichever is earlier.",
          "Payment terms: 15% advance, 75% against delivery, 10% after comissioning.",
          "Prices are subject to change if delivery is extended beyond the stated period."],
    "D": ["Testing and commissioning by our engineers is included in the offer.",
          "Warranty of 12 months from commissioning.",
          "Payment terms: 10% advance, 80% against delivery, 10% after handover.",
          "Our offer is valid for 60 days from the date of submission."],   # B and D share this boilerplate (honest)
}


def price_book() -> dict[str, dict[str, float | None]]:
    base = {c: p for c, _, _, _, _, p in LINES}
    kind = {c: k for c, _, k, _, _, _ in LINES}
    distributor = {c: base[c] * RNG.uniform(0.95, 1.05) for c in base if kind[c] == "equipment"}
    book: dict[str, dict[str, float | None]] = {}
    for v in ("A", "B", "D"):
        cfg = VENDORS[v]
        book[v] = {}
        for c in base:
            if kind[c] == "equipment":
                book[v][c] = round(distributor[c] * RNG.uniform(1.0, 1.08), -1)
            else:
                book[v][c] = round(base[c] * cfg["markup"] * RNG.lognormal(0, cfg["noise"]), -1)
    book["B"]["LB-13"] = None                    # B excludes testing and commissioning -> One Question
    book["D"]["LB-13"] = 420000.0                # D prices commissioning high, widening B's unknown range
    # C = cover bid: labour lines = A x 1.07 with tiny noise on ~85% of lines; equipment from the distributor
    book["C"] = {}
    for c in base:
        if kind[c] == "equipment":
            book["C"][c] = round(distributor[c] * RNG.uniform(1.0, 1.08), -1)
        elif RNG.random() < 0.85:
            book["C"][c] = round(book["A"][c] * 1.07 * RNG.lognormal(0, 0.004), -1)
        else:
            book["C"][c] = round(base[c] * 1.10 * RNG.lognormal(0, 0.06), -1)
    return book


def inr(x: float) -> str:
    return f"{x:,.2f}"


def make_pdf(v: str, prices: dict[str, float | None], created: datetime) -> bytes:
    cfg = VENDORS[v]
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=A4)
    W, H = A4
    y = H - 50

    def line(text: str, size: float = 9, dy: float = 13, font: str = "Helvetica"):
        nonlocal y
        if y < 60:
            c.showPage(); y = H - 50
        c.setFont(font, size); c.drawString(40, y, text); y -= dy

    line(cfg["name"], 14, 18, "Helvetica-Bold")
    line(f"{cfg['city']}, Rajasthan  |  Phone: {cfg['phone']}  |  Email: {cfg['email']}")
    line(f"Ref: {v}/KDH/LT/{created:%Y%m%d}   Date: {created:%d %b %Y}", dy=20)
    line(f"Commercial offer: {PACKAGE} for {PROJECT}", 11, 18, "Helvetica-Bold")
    line("Code | Description | Qty | Unit | Unit price INR | Amount INR", 9, 14, "Helvetica-Bold")
    total = 0.0
    for code, desc, _, qty, unit, _ in LINES:
        p = prices[code]
        if p is None:
            line(f"{code} | {desc} | {qty} | {unit} | EXCLUDED | EXCLUDED")
        else:
            amt = p * qty; total += amt
            line(f"{code} | {desc} | {qty} | {unit} | {inr(p)} | {inr(amt)}")
    y -= 6
    line(f"TOTAL (excl. GST) INR {inr(total)}", 11, 20, "Helvetica-Bold")
    line(f"Delivery: {cfg['lead_weeks']} weeks from purchase order.", dy=16)
    line("Terms and conditions", 10, 15, "Helvetica-Bold")
    for t in TERMS[v]:
        line(t)
    c.save()

    # set document metadata the way a real office PDF would carry it
    reader = PdfReader(io.BytesIO(buf.getvalue()))
    w = PdfWriter(); w.append(reader)
    w.add_metadata({"/Author": cfg["author"], "/Creator": "Microsoft Excel", "/Producer": "Microsoft: Print To PDF",
                    "/CreationDate": created.strftime("D:%Y%m%d%H%M%S+05'30'"), "/Title": f"Offer {PACKAGE}"})
    out = io.BytesIO(); w.write(out)
    return out.getvalue()


# Technical specification for the package (what Compliance checks every bid against).
# "check" tells app/skills/auditor/compliance.py how to test the clause deterministically.
SPEC_CLAUSES = [
    {"id": "3.1", "text": "Main LT panel shall have a 4000A air circuit breaker incomer.", "check": {"type": "line", "code": "EQ-01"}},
    {"id": "3.2", "text": "Busduct shall be aluminium, rated 2500A.", "check": {"type": "line", "code": "EQ-07"}},
    {"id": "3.3", "text": "Panels shall be type-tested to IEC 61439.", "check": {"type": "mention", "terms": ["IEC 61439", "type-tested", "type tested"]}},
    {"id": "3.4", "text": "Testing and commissioning shall be included in the supplier's scope.", "check": {"type": "line", "code": "LB-13"}},
    {"id": "3.5", "text": "Warranty shall be at least 18 months from commissioning.", "check": {"type": "number", "pattern": "warranty[^.]*?(\\d+)\\s*months", "min": 18, "unit": "months"}},
    {"id": "3.6", "text": "Delivery to site within 10 weeks of purchase order.", "check": {"type": "number", "pattern": "delivery:\\s*(\\d+)\\s*weeks", "max": 10, "unit": "weeks"}},
    {"id": "3.7", "text": "Earthing shall use copper strip 50x6.", "check": {"type": "line", "code": "EQ-14"}},
    {"id": "3.8", "text": "Spares shall be supplied as per specification.", "check": {"type": "line", "code": "EQ-18"}},
]


def make_spec_pdf() -> bytes:
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=A4)
    W, H = A4
    y = H - 50
    c.setFont("Helvetica-Bold", 14); c.drawString(40, y, f"Technical specification: {PACKAGE}"); y -= 20
    c.setFont("Helvetica", 9); c.drawString(40, y, f"{PROJECT}. Section 3: LT switchgear and panels."); y -= 24
    for cl in SPEC_CLAUSES:
        c.setFont("Helvetica", 10); c.drawString(40, y, f"{cl['id']} {cl['text']}"); y -= 16
    c.save()
    reader = PdfReader(io.BytesIO(buf.getvalue()))
    w = PdfWriter(); w.append(reader)
    w.add_metadata({"/Author": "KDH Design Team", "/Title": f"Specification {PACKAGE}"})
    out = io.BytesIO(); w.write(out)
    return out.getvalue()


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    book = price_book()
    t0 = datetime(2026, 11, 26, 16, 5, tzinfo=timezone(timedelta(hours=5, minutes=30)))
    created = {"A": t0, "C": t0 + timedelta(minutes=12), "B": t0 - timedelta(days=2, hours=3), "D": t0 + timedelta(days=1, hours=5)}
    meta = {"project": PROJECT, "package": PACKAGE, "estimate_inr": ESTIMATE_INR, "rfq_text": RFQ_TEXT,
            "planted": {"cover_pair": ["A", "C"], "note": "C's labour prices = A x 1.07 on ~85% of lines; shared terms text with misspellings; same PDF author; created 12 minutes apart"},
            "vendors": {}}
    for v in VENDORS:
        pdf = make_pdf(v, book[v], created[v])
        (OUT / f"bid_{v}.pdf").write_bytes(pdf)
        meta["vendors"][v] = {k: VENDORS[v][k] for k in ("name", "city", "phone", "email", "lead_weeks")}
    (OUT / "spec.pdf").write_bytes(make_spec_pdf())
    meta["spec_clauses"] = SPEC_CLAUSES
    (OUT / "tender.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")
    print("wrote", sorted(p.name for p in OUT.iterdir()))


if __name__ == "__main__":
    main()

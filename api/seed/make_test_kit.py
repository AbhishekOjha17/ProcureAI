"""Builds the test-kit PDFs. From api/:  python -m seed.make_test_kit   (writes to ../test-kit)"""
import io, sys, os
from pathlib import Path
from datetime import datetime
import numpy as np
from reportlab.lib.pagesizes import A4
from reportlab.lib import colors
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.platypus import SimpleDocTemplate, Table, TableStyle, Paragraph, Spacer
from reportlab.pdfgen import canvas
sys.path.insert(0, os.getcwd())
from seed.make_pdfs import LINES, price_book, make_pdf, VENDORS, TERMS, inr

OUT = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).resolve().parents[2] / "test-kit"
OUT.mkdir(parents=True, exist_ok=True)
st = getSampleStyleSheet()
rng = np.random.default_rng(7)
book = price_book()

def fmt(x): return f"{x:,.0f}"

# 1) ruled table, own numbering, complies with everything
rows = [["S.No", "Description of item", "Qty", "UoM", "Rate (INR)", "Amount (INR)"]]
tot = 0
for i, (code, desc, kind, qty, unit, base) in enumerate(LINES, 1):
    p = round(base * rng.uniform(1.02, 1.12), -1); tot += p * qty
    rows.append([str(i), desc, str(qty), unit, fmt(p), fmt(p * qty)])
doc = [Paragraph("Shree Electricals and Controls", st["Title"]),
       Paragraph("Bhilwara, Rajasthan · quotes@shree-ec.example · Offer SEC/2026/118", st["Normal"]), Spacer(1, 8),
       Paragraph("Commercial offer: LT Switchgear and Panels, Kota Data Hall, Phase 1", st["Heading3"])]
t = Table(rows, colWidths=[30, 250, 40, 35, 70, 80], repeatRows=1)
t.setStyle(TableStyle([("GRID", (0, 0), (-1, -1), 0.4, colors.grey), ("FONTSIZE", (0, 0), (-1, -1), 7.5),
                       ("BACKGROUND", (0, 0), (-1, 0), colors.lightgrey), ("ALIGN", (2, 1), (-1, -1), "RIGHT")]))
doc += [t, Spacer(1, 8), Paragraph(f"Total (excl. GST): INR {fmt(tot)}", st["Heading3"]),
        Paragraph("All panels are type-tested to IEC 61439. Testing and commissioning is included.", st["Normal"]),
        Paragraph("Warranty of 24 months from commissioning.", st["Normal"]),
        Paragraph("Delivery to site within 9 weeks from purchase order.", st["Normal"]),
        Paragraph("Payment terms: 10% advance, 80% against delivery, 10% after handover.", st["Normal"])]
SimpleDocTemplate(str(OUT / "01_bid_E_ruled_table.pdf"), pagesize=A4, leftMargin=30, rightMargin=30, author="SEC Estimation", creator="Microsoft Word").build(doc)

# 2) table with NO ruled lines, short list, one excluded item, 14-week delivery, 12-month warranty
short = [l for l in LINES if l[0] in ("EQ-01", "EQ-02", "EQ-06", "EQ-07", "EQ-17", "EQ-18", "LB-02", "LB-04", "LB-13")]
rows = [["Item", "Description", "Qty", "Unit", "Unit price"]]
for i, (code, desc, kind, qty, unit, base) in enumerate(short, 1):
    rows.append([f"{i}.", desc, str(qty), unit, "Not quoted" if code == "LB-13" else fmt(round(base * 0.97, -1))])
t = Table(rows, colWidths=[35, 260, 40, 40, 80])
t.setStyle(TableStyle([("FONTSIZE", (0, 0), (-1, -1), 8.5)]))
doc = [Paragraph("Marudhar Power Solutions", st["Title"]), Paragraph("Jodhpur · Budgetary offer (partial scope)", st["Normal"]), Spacer(1, 8),
       t, Spacer(1, 8), Paragraph("Warranty of 12 months from commissioning.", st["Normal"]),
       Paragraph("Delivery to site within 14 weeks from purchase order.", st["Normal"])]
SimpleDocTemplate(str(OUT / "02_bid_F_no_lines_partial.pdf"), pagesize=A4, author="Marudhar Office", creator="LibreOffice Calc").build(doc)

# 3) copycat: our standard format, prices copied from A x 1.05, A's misspelt terms, same PDF author as A and C
VENDORS["G"] = dict(name="Gajraj Electricals", city="Ajmer", phone="+91 145 262 1107", email="bids@gajraj.example",
                    author="accounts-ps", markup=None, noise=None, lead_weeks=10)
TERMS["G"] = ["Our scope includes comissioning of all panels by certifed engineers deputed from our Ajmer office.",
              "Warranty guarentee of 18 months from the date of comissioning or 24 months from supply, whichever is earlier.",
              "Payment terms: 10% advance, 80% against delivery, 10% after comissioning.",
              "Prices are firm for the delivery period stated in this offer."]
gp = {c: (None if p is None else round(p * 1.05 * rng.lognormal(0, 0.003), -1)) for c, p in book["A"].items()}
(OUT / "03_bid_G_copycat.pdf").write_bytes(make_pdf("G", gp, datetime(2026, 11, 21, 11, 5)))

# 4) a letter with prices in sentences (no table) -> needs the LLM (Groq/Gemini key)
c = canvas.Canvas(str(OUT / "04_bid_H_letter_needs_llm.pdf"), pagesize=A4); c.setAuthor("Hadoti Sales"); y = 800
for s in ["Hadoti Switchgear Co., Kota", "", "Dear Sir,", "Sub: Our offer for LT Switchgear and Panels, Kota Data Hall.",
          "", "We are pleased to offer the following:",
          "Main LT panel 4000A, ACB incomer: 1 no at Rs 18,40,000 each.",
          "Sub-distribution panel 1600A: 2 nos at Rs 6,15,000 each.",
          "APFC panel 600 kVAr: 1 no at Rs 5,35,000.",
          "Busduct 2500A, aluminium: 60 m at Rs 21,300 per metre.",
          "Testing and commissioning incl. relay settings: excluded from our scope.",
          "", "Warranty of 18 months from commissioning. Delivery within 10 weeks.", "", "Regards, Hadoti Switchgear"]:
    c.setFont("Helvetica", 10); c.drawString(50, y, s); y -= 16
c.save()

# 5) image-only (scanned) PDF -> no text at all -> should be refused politely
from PIL import Image, ImageDraw
img = Image.new("RGB", (1240, 1754), "white"); d = ImageDraw.Draw(img)
for i, s in enumerate(["SCANNED OFFER - Rana Electricals", "Main LT panel 4000A   1 no   18,20,000", "Busduct 2500A   60 m   21,000"]):
    d.text((80, 120 + i * 60), s, fill="black")
img.save(OUT / "05_scanned_image_only.pdf", "PDF", resolution=150)

# 6) not a PDF, just renamed
(OUT / "06_not_really_a_pdf.pdf").write_text("This is a text file with a .pdf name. The server must refuse it.\n")

# 7) bigger than the 8 MB limit
data = make_pdf("A", book["A"], datetime(2026, 11, 20))
pad = os.urandom(9 * 1024 * 1024)
(OUT / "07_too_big_9mb.pdf").write_bytes(data + b"\n%" + pad.hex()[: 9 * 1024 * 1024].encode())

# 8) a stricter spec v2
clauses = [("4.1", "Main LT panel shall have a 4000A air circuit breaker incomer."),
           ("4.2", "Busduct shall be aluminium, rated 2500A."),
           ("4.3", "Panels shall be type-tested to IEC 61439."),
           ("4.4", "Testing and commissioning shall be included in the supplier's scope."),
           ("4.5", "Warranty shall be at least 24 months from commissioning."),
           ("4.6", "Delivery to site within 9 weeks of purchase order."),
           ("4.7", "APFC panel 600 kVAr with detuned reactors shall be supplied."),
           ("4.8", "Rubber mats, 1100V class, shall be supplied for all panel rooms.")]
c = canvas.Canvas(str(OUT / "08_spec_v2_stricter.pdf"), pagesize=A4); y = 800
c.setFont("Helvetica-Bold", 13); c.drawString(50, y, "Technical specification (revision 2): LT Switchgear and Panels"); y -= 28
for cid, text in clauses:
    c.setFont("Helvetica", 10); c.drawString(50, y, f"{cid} {text}"); y -= 18
c.save()
print(sorted(p.name for p in OUT.iterdir()))

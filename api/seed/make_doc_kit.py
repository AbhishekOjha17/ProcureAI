"""Sample files for docs.understand. From api/:  python -m seed.make_doc_kit [out_dir]   (default ../test-kit/docs)"""
from __future__ import annotations

import json
import sys
from pathlib import Path

OUT = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).resolve().parents[2] / "test-kit" / "docs"

SLD = """flowchart LR
    TR["Transformer 1600 kVA 11kV/415V"] -->|"LT incomer"| ACB["Main LT panel (ACB 4000A)"]
    ACB -->|"4000A"| BD["Busduct 2500A"]
    ACB --- APFC["APFC panel 600 kVAr"]
    BD --> SP1["Sub-panel 1"]
    BD --> SP2["Sub-panel 2"]
    BD --> SP3["Sub-panel 3"]
"""

# same activities, durations and dependencies as seed/load.py `acts`
ACTS = [("A10", "Design freeze", 5, []), ("A20", "Busduct delivery", 18, ["A10"]), ("A30", "APFC panel delivery", 24, ["A10"]),
        ("A40", "Rubber mats delivery", 10, ["A10"]), ("A50", "Busduct installation", 8, ["A20"]), ("A60", "Panel erection", 10, ["A10"]),
        ("A70", "Cabling and terminations", 12, ["A50", "A60"]), ("A80", "APFC hook-up", 3, ["A30", "A70"]),
        ("A90", "Testing and commissioning", 6, ["A80", "A40"])]


def gantt() -> str:
    lines = ["gantt", "    title Substation electrical package", "    dateFormat YYYY-MM-DD", "    section Site"]
    for code, name, dur, deps in ACTS:
        start = "2026-01-05" if not deps else "after " + " ".join(d.lower() for d in deps)
        lines.append(f"    {name} :{code.lower()}, {start}, {dur}d")
    return "\n".join(lines) + "\n"


BOQ = {
    "project": "Substation electrical package",
    "currency": "INR",
    "sections": [
        {"name": "Equipment", "items": [
            {"item_no": "E-01", "desc": "ACB 4000A 4P draw-out", "quantity": 1, "uom": "nos", "rate_inr": 1850000, "amount_inr": 1850000},
            {"item_no": "E-02", "desc": "Busduct 2500A copper", "quantity": 120, "uom": "m", "rate_inr": 21400, "amount_inr": 2568000},
            {"item_no": "E-03", "desc": "APFC panel 600 kVAr", "quantity": 2, "uom": "nos", "rate_inr": 640000, "amount_inr": 1380000},   # planted: 2 x 640000 = 1280000
        ]},
        {"name": "Installation and testing", "items": [
            {"item_no": "L-01", "desc": "Busduct installation", "quantity": 120, "uom": "m", "rate_inr": 1800, "amount_inr": 216000},
            {"item_no": "L-02", "desc": "Testing and commissioning", "quantity": 1, "uom": "lot", "rate_inr": 150000, "amount_inr": 150000},
        ]},
    ],
}

CSV = "Activity ID,Activity Name,Duration (days),Predecessors\n" + "\n".join(
    f"{c},{n},{d},{';'.join(p)}" for c, n, d, p in ACTS) + "\n"


def datasheet(path: Path) -> None:
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import getSampleStyleSheet
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle
    st = getSampleStyleSheet()
    rows = [["Parameter", "Value"], ["Type", "Air circuit breaker, draw-out"], ["Rated current In :", "4000 A"],
            ["Rated operational voltage :", "415 V AC"], ["Number of poles :", "4 poles"], ["Frequency :", "50 Hz"],
            ["Rated ultimate breaking capacity Icu :", "65 kA"], ["Degree of protection :", "IP31"],
            ["Busbar material :", "Copper"], ["Standard :", "IEC 60947-2"]]
    t = Table(rows, colWidths=[260, 220])
    t.setStyle(TableStyle([("GRID", (0, 0), (-1, -1), 0.5, colors.grey), ("BACKGROUND", (0, 0), (-1, 0), colors.lightgrey)]))
    SimpleDocTemplate(str(path), pagesize=A4).build([Paragraph("ACB 4000A - Technical data sheet", st["Title"]), Spacer(1, 12), t])


def drawing(path: Path) -> None:
    from reportlab.lib.pagesizes import A3, landscape
    from reportlab.pdfgen import canvas
    w, h = landscape(A3)
    c = canvas.Canvas(str(path), pagesize=(w, h))
    c.rect(20, 20, w - 40, h - 40)
    boxes = [("TRANSFORMER", 60, h - 200), ("ACB-01", 300, h - 200), ("BD-2500", 540, h - 200), ("SUB-PANELS", 780, h - 200), ("APFC-600", 300, h - 340)]
    for label, x, y in boxes:
        c.rect(x, y, 140, 60)
        c.setFont("Helvetica", 11)
        c.drawString(x + 12, y + 26, label)
    for x in (200, 440, 680):
        c.line(x, h - 170, x + 100, h - 170)
    c.line(370, h - 200, 370, h - 280)
    # title block, bottom right
    x0, y0, bw = w - 420, 30, 390
    c.rect(x0, y0, bw, 150)
    for dy in (30, 60, 90, 120):
        c.line(x0, y0 + dy, x0 + bw, y0 + dy)
    c.setFont("Helvetica", 10)
    c.drawString(x0 + 8, y0 + 130, "Title: LT single line diagram")
    c.drawString(x0 + 8, y0 + 100, "Drawing No.: LT-SLD-01        Rev: B")
    c.drawString(x0 + 8, y0 + 70, "Scale: NTS        Date: 2026-03-12")
    c.drawString(x0 + 8, y0 + 40, "Drawn by: AK        Checked by: RS")
    c.drawString(x0 + 8, y0 + 10, "Substation electrical package")
    c.save()


def sld_png(path: Path) -> None:
    from PIL import Image, ImageDraw
    img = Image.new("RGB", (900, 420), "white")
    d = ImageDraw.Draw(img)
    boxes = {"TR": (30, 60, "Transformer"), "ACB": (250, 60, "Main LT panel ACB 4000A"), "BD": (470, 60, "Busduct 2500A"),
             "SP": (690, 60, "Sub-panels"), "AP": (250, 240, "APFC")}
    for _, (x, y, label) in boxes.items():
        d.rectangle([x, y, x + 170, y + 80], outline="black", width=2)
        d.text((x + 10, y + 34), label, fill="black")

    def arrow(x1, y1, x2, y2):
        d.line([x1, y1, x2, y2], fill="black", width=2)
        if x2 != x1:
            d.polygon([(x2, y2), (x2 - 10, y2 - 6), (x2 - 10, y2 + 6)], fill="black")
    arrow(200, 100, 250, 100); arrow(420, 100, 470, 100); arrow(640, 100, 690, 100)
    d.line([335, 140, 335, 240], fill="black", width=2)
    img.save(path)


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "single_line_diagram.mmd").write_text(SLD, encoding="utf-8")
    (OUT / "site_schedule.mmd").write_text(gantt(), encoding="utf-8")
    (OUT / "boq.json").write_text(json.dumps(BOQ, indent=2), encoding="utf-8")
    (OUT / "schedule.csv").write_text(CSV, encoding="utf-8")
    datasheet(OUT / "acb_datasheet.pdf")
    drawing(OUT / "drawing_LT-SLD-01.pdf")
    sld_png(OUT / "sld.png")
    print("wrote", ", ".join(sorted(p.name for p in OUT.iterdir())), "to", OUT)


if __name__ == "__main__":
    main()

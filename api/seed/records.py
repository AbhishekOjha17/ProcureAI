"""Synthetic "other systems" for the linking demo: a warehouse goods-receipt register and an accounts-payable
invoice register.  Everything here is SYNTHETIC (source='synthetic'), written the messy way real systems do it.
"""
from __future__ import annotations

from datetime import timedelta

from app.jobs import clock

RECORDS_SQL = """
ALTER TABLE vendors ADD COLUMN IF NOT EXISTS gstin text;
CREATE TABLE IF NOT EXISTS goods_receipts (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  org_id uuid NOT NULL REFERENCES orgs(id),
  grn_no text NOT NULL,
  received_on date NOT NULL,
  description text NOT NULL,
  qty numeric NOT NULL,
  unit text NOT NULL,
  supplier_text text NOT NULL,
  source text NOT NULL DEFAULT 'synthetic'
);
CREATE TABLE IF NOT EXISTS invoices (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  org_id uuid NOT NULL REFERENCES orgs(id),
  invoice_no text NOT NULL,
  invoice_date date NOT NULL,
  supplier_gstin text,
  supplier_text text NOT NULL,
  line_description text NOT NULL,
  qty numeric NOT NULL,
  unit text NOT NULL,
  amount_inr numeric NOT NULL,
  source text NOT NULL DEFAULT 'synthetic'
);
CREATE TABLE IF NOT EXISTS record_links (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  org_id uuid NOT NULL REFERENCES orgs(id),
  kind_a text NOT NULL,                      -- purchase_order
  id_a uuid NOT NULL,
  kind_b text NOT NULL,                      -- bid_line | goods_receipt | invoice | vendor_message
  id_b uuid NOT NULL,
  confidence numeric NOT NULL,
  method text NOT NULL,
  reasons jsonb NOT NULL DEFAULT '[]',
  status text NOT NULL DEFAULT 'auto',       -- auto | needs_review | confirmed | rejected
  created_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (org_id, kind_a, id_a, kind_b, id_b)
);
"""

# fake but well-formed GSTINs (15 characters)
GSTIN = {"A": "08AAACS1234F1Z5", "B": "08AAACB5678K1Z2", "C": "08AAACC9012P1Z8", "D": "08AAACD3456R1Z1"}
WRONG_GSTIN = "27AABCU9603R1ZX"       # a Mumbai firm, nothing to do with our vendors


def po_ref(po_id) -> str:
    """Short PO number printed on documents, e.g. PO-5C499E."""
    return "PO-" + str(po_id).replace("-", "")[:6].upper()


async def seed_records(conn, org_id) -> dict:
    await conn.execute(RECORDS_SQL)
    await conn.execute("DELETE FROM record_links WHERE org_id=$1", org_id)
    await conn.execute("DELETE FROM goods_receipts WHERE org_id=$1", org_id)
    await conn.execute("DELETE FROM invoices WHERE org_id=$1", org_id)
    await conn.execute("DELETE FROM vendor_messages WHERE po_id IS NULL AND direction='in' AND vendor_id IN (SELECT id FROM vendors WHERE org_id=$1)", org_id)
    vend = {r["short"]: r["id"] for r in await conn.fetch("SELECT id, short FROM vendors WHERE org_id=$1", org_id)}
    for s, g in GSTIN.items():
        await conn.execute("UPDATE vendors SET gstin=$1 WHERE id=$2", g, vend[s])
    po = {}
    for r in await conn.fetch("SELECT p.id, v.short FROM purchase_orders p JOIN vendors v ON v.id=p.vendor_id WHERE v.org_id=$1", org_id):
        po[r["short"]] = r["id"]
    today = clock.today()

    async def grn(no, days_ago, desc, qty, unit, supplier):
        await conn.execute("INSERT INTO goods_receipts (org_id, grn_no, received_on, description, qty, unit, supplier_text) VALUES ($1,$2,$3,$4,$5,$6,$7)",
                           org_id, no, today - timedelta(days=days_ago), desc, qty, unit, supplier)

    async def inv(no, days_ago, gstin, supplier, desc, qty, unit, amount):
        await conn.execute("""INSERT INTO invoices (org_id, invoice_no, invoice_date, supplier_gstin, supplier_text, line_description, qty, unit, amount_inr)
                              VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9)""", org_id, no, today - timedelta(days=days_ago), gstin, supplier, desc, qty, unit, amount)

    # --- busduct (PO to D, 60 m): delivered in two lots of 30 m, one invoice for 60 m
    await grn("GRN/24/0412", 9, "BUS DUCT AL 2500 A SANDWICH - 60 MTR LOT-1", 30, "m", "Desert Grid Engg.")
    await grn("GRN/24/0431", 4, "BUSDUCT ALUMINIUM 2500A 4W SANDWICH TYPE - LOT 2", 30, "m", "DESERT GRID ENGG")
    await inv("DGE/2425/0178", 3, GSTIN["D"], "Desert Grid Engineering LLP", "Al busduct 2500A 4W, 60 m", 60, "m", 28_80_000)
    # --- APFC (PO to B)
    await grn("GRN/24/0420", 6, "APFC PANEL 600KVAR W/ DETUNED REACTOR", 1, "no", "Bharat Switchgear")
    await inv("BSW/24-25/311", 2, GSTIN["B"], "Bharat Switchgear Works", "APFC panel 600 kVAr with detuned reactor 7%", 1, "no", 5_40_000)
    # --- rubber mats (PO to A): this GRN quotes the PO number, an exact key
    await grn("GRN/24/0425", 5, f"Electrical rubber mat 1100V (IS 15652) vide {po_ref(po['A'])}", 30, "nos", "Shakti Electricals")
    await inv("SE/2425/0952", 1, GSTIN["A"], "Shakti Electricals Pvt Ltd", "Rubber mat, electrical, 1100 V, IS15652", 30, "nos", 1_26_000)
    # --- traps
    await grn("GRN/24/0433", 3, "ACB 2500A 3P draw-out", 2, "no", "Chambal Power")                      # bid line says 4P
    await grn("GRN/24/0434", 3, "Busduct 2500A Cu sandwich 4W", 20, "m", "Chambal Power Systems")        # copper, other vendor
    await inv("SE/2425/0961", 1, WRONG_GSTIN, "Shakti Electricals", "Rubber mat, electrical, 1100 V, IS15652", 30, "nos", 1_26_000)  # wrong GSTIN
    # --- history: older deliveries of other items (no open PO, must stay unlinked)
    await grn("GRN/23/0877", 400, "MCCB 630A 4P 50kA fixed type", 6, "nos", "Bharat Switchgear")
    await inv("BSW/23-24/0562", 395, GSTIN["B"], "Bharat Switchgear Works", "MCCB 630A TPN 50kA", 6, "nos", 2_10_000)
    # --- vendor emails with no PO id on them (a shared inbox)
    msgs = [("D", "Dear Sir, 30 mtr of busduct 2500A aluminium sandwich dispatched by truck today, balance 30 mtr next week.", 8),
            ("A", "Rubber mats 1100V are ready at our works, will dispatch with next load.", 7),
            ("B", "Regards, kindly confirm the site address for your order.", 6)]      # generic: must NOT link
    for s, body, d in msgs:
        await conn.execute("INSERT INTO vendor_messages (vendor_id, po_id, direction, body, at) VALUES ($1,NULL,'in',$2,$3)",
                           vend[s], body, clock.now() - timedelta(days=d))
    n = {"goods_receipts": await conn.fetchval("SELECT count(*) FROM goods_receipts WHERE org_id=$1", org_id),
         "invoices": await conn.fetchval("SELECT count(*) FROM invoices WHERE org_id=$1", org_id)}
    return {**n, "label": "synthetic"}

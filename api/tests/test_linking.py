"""Linking records across systems: fingerprints, traps that must not link, partial delivery, idempotence."""
import os

import pytest
import pytest_asyncio

from app.linking.fingerprint import compare, fingerprint

needs_db = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="DATABASE_URL not set")


# ---------------------------------------------------------------- fingerprint (no database)
@pytest.mark.parametrize("text,expect", [
    ("BUS DUCT AL 2500 A SANDWICH - 60 MTR", {"amps": 2500, "material": "al", "type": "busduct", "length_m": 60}),
    ("Al busduct 2500A 4W, 60 m", {"amps": 2500, "material": "al", "poles": 4, "length_m": 60}),
    ("Busduct 2500A Cu sandwich", {"amps": 2500, "material": "cu", "type": "busduct"}),
    ("ACB 4000A 3P draw-out", {"amps": 4000, "poles": 3, "type": "acb"}),
    ("Air circuit breaker 4000A, TPN", {"amps": 4000, "poles": 4, "type": "acb"}),
    ("MCCB 250A TP 36kA", {"amps": 250, "poles": 3, "type": "mccb"}),
    ("APFC PANEL 600KVAR W/ DETUNED REACTOR", {"kvar": 600, "type": "apfc"}),
    ("Transformer 1600 kVA 11kV/433V", {"kva": 1600, "volts": 11000}),
    ("Electrical rubber mat 1100V (IS 15652) 40 nos", {"volts": 1100, "standards": ["IS 15652"], "count": 40, "type": "mat"}),
    ("Rubber mats 1100 V IS15652, 30 pcs", {"volts": 1100, "standards": ["IS 15652"], "count": 30}),
    ("Copper earthing strip 50x6, 350 metre", {"material": "cu", "length_m": 350}),
    ("Aluminium busway 3200 A 3P+N", {"amps": 3200, "material": "al", "poles": 4, "type": "busduct"}),
    ("Cable 3.5C x 300 sq mm", {"type": "cable"}),
])
def test_fingerprint_facts(text, expect):
    fp = fingerprint(text)
    for k, v in expect.items():
        assert fp.get(k) == v, (text, k, fp)
    assert "amps" not in fingerprint("APFC 600kVAr")          # kVAr is not amps


def test_synonyms_agree():
    a = fingerprint("Busduct 2500A, aluminium, 60 m")
    b = fingerprint("BUSDUCT AL 2500 A 60 MTR")
    score, why, conflicts = compare(a, b)
    assert conflicts == [] and score >= 0.9


def test_conflicts_cap_score():
    s, _, c = compare(fingerprint("ACB 4000A 3P"), fingerprint("ACB 4000A 4P"))
    assert s <= 0.3 and any("poles" in x for x in c)
    s, _, c = compare(fingerprint("Busduct 2500A Al"), fingerprint("Busduct 2500A Cu"))
    assert s <= 0.3 and any("material" in x for x in c)
    s, _, c = compare(fingerprint("ACB 2500A"), fingerprint("ACB 4000A"))
    assert s <= 0.3 and c


# ---------------------------------------------------------------- engine (database)
@pytest_asyncio.fixture
async def db():
    from app.db import pool as poolmod
    poolmod._pool = None
    await poolmod.open_pool()
    from app.models import runtime
    runtime.load()
    import app.skills.load_all  # noqa: F401
    import app.skills.auditor.link_records  # noqa: F401
    from seed import load
    await load.main()
    from seed.records import seed_records
    async with poolmod.pool().acquire() as c:
        org = await c.fetchval("SELECT org_id FROM vendors LIMIT 1")
        await seed_records(c, org)
        yield c, org
    await poolmod.pool().close()
    poolmod._pool = None


async def _po(c, word):
    return await c.fetchval("SELECT id FROM purchase_orders WHERE item ILIKE $1", f"%{word}%")


@needs_db
async def test_busduct_trail_and_traps(db):
    from app.linking import engine
    c, org = db
    res = await engine.link_all(c, org)
    t = await engine.trail(c, await _po(c, "busduct"))
    stages = [h["stage"] for h in t["chain"]]
    assert stages[0] == "bid_line" and "goods_receipt" in stages and "invoice" in stages and "vendor_message" in stages
    assert t["missing"] == []
    grns = [h for h in t["chain"] if h["stage"] == "goods_receipt"]
    assert len(grns) == 2 and all(h["status"] == "auto" for h in grns)           # two lots, both linked
    assert any("partial delivery: 30 of 60 m" in r for h in grns for r in h["reasons"])
    assert t["received_qty"] == 60 and t["invoiced_qty"] == 60
    # traps: copper busduct and ACB 3P never linked, and are reported as blocked
    linked_ids = {str(r["id_b"]) for r in await c.fetch("SELECT id_b FROM record_links")}
    for desc in ("ACB 2500A 3P draw-out", "Busduct 2500A Cu sandwich 4W"):
        gid = str(await c.fetchval("SELECT id FROM goods_receipts WHERE description=$1", desc))
        assert gid not in linked_ids
    texts = " | ".join(b["summary"] for b in res["blocked"])
    assert "poles differ" in texts and "material differs" in texts


@needs_db
async def test_gstin_mismatch_is_not_auto(db):
    from app.linking import engine
    c, org = db
    await engine.link_all(c, org)
    rows = await c.fetch("""SELECT l.confidence, l.status, i.supplier_gstin, v.gstin FROM record_links l
                            JOIN invoices i ON i.id=l.id_b JOIN purchase_orders p ON p.id=l.id_a JOIN vendors v ON v.id=p.vendor_id
                            WHERE l.kind_b='invoice'""")
    bad = [r for r in rows if r["supplier_gstin"] != r["gstin"]]
    good = [r for r in rows if r["supplier_gstin"] == r["gstin"]]
    assert bad and all(float(r["confidence"]) < 0.85 and r["status"] == "needs_review" for r in bad)
    assert good and all(r["status"] == "auto" for r in good)


@needs_db
async def test_exact_po_number_key(db):
    from app.linking import engine
    c, org = db
    await engine.link_all(c, org)
    row = await c.fetchrow("SELECT method, confidence FROM record_links WHERE kind_b='goods_receipt' AND method LIKE 'exact_key:po_number'")
    assert row and float(row["confidence"]) == 0.99


@needs_db
async def test_idempotent_and_keeps_human_decisions(db):
    from app.linking import engine
    c, org = db
    await engine.link_all(c, org)
    n1 = await c.fetchval("SELECT count(*) FROM record_links")
    await engine.link_all(c, org)
    assert await c.fetchval("SELECT count(*) FROM record_links") == n1
    review = await engine.review_queue(c, org)
    assert review
    a, b = review[0]["link_id"], review[1]["link_id"] if len(review) > 1 else None
    await engine.set_status(c, org, a, "confirmed")
    if b:
        await engine.set_status(c, org, b, "rejected")
    await engine.link_all(c, org)
    assert await c.fetchval("SELECT status FROM record_links WHERE id=$1::uuid", a) == "confirmed"
    if b:
        assert await c.fetchval("SELECT count(*) FROM record_links WHERE id=$1::uuid", b) == 1
        assert await c.fetchval("SELECT status FROM record_links WHERE id=$1::uuid", b) == "rejected"
    assert await c.fetchval("SELECT count(*) FROM record_links") == n1                  # nothing duplicated


@needs_db
async def test_llm_judge_only_for_leftovers(db):
    from app.linking import engine
    c, org = db
    calls = []

    async def judge(a, b):
        calls.append((a, b))
        return {"verdict": "unsure", "reason": "test"}
    await engine.link_all(c, org, judge=judge)
    for a, b in calls:                                   # never asked about the 3P/4P or Al/Cu traps
        assert "3P" not in a and "Cu" not in a


@needs_db
async def test_skill_runs_through_core(db):
    from app.harness import core
    c, org = db
    env = await core.run("records.link", {}, core.SYSTEM, conn=c)
    r = env.result
    assert env.meta["label"] == "synthetic"
    assert len(r["trails"]) == 3 and r["counts"]["auto"] > 0
    assert any("poles differ" in t for t in r["traps_caught"])
    assert env.needs_human is True                       # the wrong-GSTIN invoice waits for a person
    assert r["claims"] and all(cl["sources"] for cl in r["claims"])
    one = await core.run("records.link", {"po_id": str(await _po(c, "apfc"))}, core.SYSTEM, conn=c)
    assert len(one.result["trails"]) == 1


@needs_db
async def test_trail_skips_links_to_deleted_rows(db):
    """A linked row deleted later (re-seed, re-upload, cleanup) used to crash the trail with a 500."""
    from app.linking import engine
    c, org = db
    await engine.link_all(c, org)
    po = await _po(c, "busduct")
    msg = await c.fetchval("SELECT id_b FROM record_links WHERE id_a=$1 AND kind_b='vendor_message' LIMIT 1", po)
    await c.execute("DELETE FROM vendor_messages WHERE id=$1", msg)
    t = await engine.trail(c, po)
    assert all(h["record"] for h in t["chain"])
    assert str(msg) not in {h["record"]["ref"].split(":")[1] for h in t["chain"]}
    assert isinstance(await engine.review_queue(c, org), list)

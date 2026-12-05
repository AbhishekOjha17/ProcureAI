"""Load the demo data.  WARNING: wipes all rows first (this database is for the demo).

Usage (from the api folder, venv active):
    python -m seed.make_pdfs     # only if seed/demo/*.pdf are missing
    python -m seed.load

Prints a one-time MCP API key at the end. Save it in your password manager / .env, it is not shown again.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import secrets
from datetime import timedelta
from pathlib import Path

import asyncpg
import bcrypt

from app.config import settings
from app.db import ledger
from app.jobs import clock
from app.skills.auditor import bidparse
from app.skills.load_all import REGISTRY

DEMO = Path(__file__).parent / "demo"
TABLES = ["location_pings", "tracking_links", "email_intake", "telegram_link_codes", "delivery_history", "agent_wakeups", "schedule_activities", "vendor_candidates", "work_artifacts", "sandbox_runs", "web_pages", "api_key_usage", "llm_calls", "llm_cache", "trace_spans", "ledger_events", "notifications", "outbox", "approvals",
          "findings", "job_steps", "jobs", "vendor_messages", "purchase_orders", "bid_lines", "bids", "doc_chunks",
          "documents", "packages", "project_members", "projects", "vendors", "api_keys", "role_data_scopes",
          "role_skill_access", "skills", "users", "roles", "orgs"]

ROLES = {
    "Procurement manager": {"limit": 50_00_000, "default": 3},
    "Project engineer": {"limit": 5_00_000, "default": 2},
    "Site supervisor": {"limit": 0, "default": 1},
    "Outside agent (MCP)": {"limit": 0, "default": 2},
}


def level_for(role: str, sid: str, status: str) -> int:
    from app.skills.load_all import default_level
    return default_level(role, sid, status)


async def main() -> None:
    if not (DEMO / "tender.json").exists():
        raise SystemExit("seed/demo is empty: run  python -m seed.make_pdfs  first")
    t = json.loads((DEMO / "tender.json").read_text(encoding="utf-8"))
    conn = await asyncpg.connect(settings().database_url, statement_cache_size=0)
    await conn.set_type_codec("jsonb", encoder=json.dumps, decoder=json.loads, schema="pg_catalog")
    try:
        async with conn.transaction():
            await conn.execute("TRUNCATE " + ", ".join(TABLES) + " CASCADE")
            org = await conn.fetchval("INSERT INTO orgs (name) VALUES ('Countercheck Demo Org') RETURNING id")
            roles = {}
            for name, cfg in ROLES.items():
                roles[name] = await conn.fetchval("INSERT INTO roles (org_id, name, approval_limit_inr) VALUES ($1,$2,$3) RETURNING id",
                                                  org, name, cfg["limit"])
            for m in REGISTRY.values():
                await conn.execute("INSERT INTO skills (id, agent, name, description, irreversible, status) VALUES ($1,$2,$3,$4,$5,$6)",
                                   m.id, m.agent, m.name, m.description, m.irreversible, m.status)
                for rname, rid in roles.items():
                    await conn.execute("INSERT INTO role_skill_access VALUES ($1,$2,$3)", rid, m.id, level_for(rname, m.id, m.status))
            for rname, rid in roles.items():
                hidden = rname in ("Site supervisor", "Outside agent (MCP)")
                await conn.execute("INSERT INTO role_data_scopes VALUES ($1,'vendor_prices',$2),($1,'projects','all')",
                                   rid, "hidden" if hidden else "visible")
            pw = os.environ.get("DEMO_PASSWORD", "countercheck-demo")
            ph = bcrypt.hashpw(pw.encode(), bcrypt.gensalt()).decode()
            users = {}
            for email, name, role, admin in [("admin@countercheck.demo", "Asha Admin", "Procurement manager", True),
                                             ("buyer@countercheck.demo", "Kartik Buyer", "Procurement manager", False),
                                             ("engineer@countercheck.demo", "Neha Engineer", "Project engineer", False),
                                             ("site@countercheck.demo", "Vikram Site", "Site supervisor", False)]:
                users[email] = await conn.fetchval(
                    "INSERT INTO users (org_id, role_id, email, name, password_hash, is_admin) VALUES ($1,$2,$3,$4,$5,$6) RETURNING id",
                    org, roles[role], email, name, ph, admin)
            proj = await conn.fetchval("INSERT INTO projects (org_id, name, meta) VALUES ($1,$2,$3) RETURNING id",
                                       org, t["project"], {"synthetic": True})
            today = clock.today()
            pkg = await conn.fetchval(
                "INSERT INTO packages (project_id, name, stage, need_by, estimate_inr, rfq_text) VALUES ($1,$2,'bids_in',$3,$4,$5) RETURNING id",
                proj, t["package"], today + timedelta(days=70), t["estimate_inr"], t["rfq_text"])
            spec_pdf = (DEMO / "spec.pdf").read_bytes()
            await conn.execute("INSERT INTO documents (project_id, kind, filename, sha256, content) VALUES ($1,'spec','spec.pdf',$2,$3)",
                               proj, hashlib.sha256(spec_pdf).hexdigest(), spec_pdf)
            # Demo vendors get YOUR allow-listed test addresses (in order A, B, C, D) so real email lands in your inbox.
            allowed = [e.strip() for e in settings().email_allowed_to.split(",") if e.strip()]
            on_time = {"A": 0.82, "B": 0.74, "C": 0.69, "D": 0.88}
            vendors = {}
            for short, v in t["vendors"].items():
                vendors[short] = await conn.fetchval(
                    "INSERT INTO vendors (org_id, name, short, email, phone, on_time_rate) VALUES ($1,$2,$3,$4,$5,$6) RETURNING id",
                    org, v["name"], short, allowed["ABCD".index(short)] if len(allowed) >= 4 else v["email"], v["phone"], on_time[short])
                pdf = (DEMO / f"bid_{short}.pdf").read_bytes()
                parsed = bidparse.parse(pdf)
                doc = await conn.fetchval(
                    "INSERT INTO documents (project_id, kind, filename, sha256, content, pdf_meta) VALUES ($1,'bid',$2,$3,$4,$5) RETURNING id",
                    proj, f"bid_{short}.pdf", hashlib.sha256(pdf).hexdigest(), pdf,
                    {"author": parsed.author, "created": parsed.created.isoformat() if parsed.created else None, "producer": parsed.producer})
                bid = await conn.fetchval("INSERT INTO bids (package_id, vendor_id, document_id, total) VALUES ($1,$2,$3,$4) RETURNING id",
                                          pkg, vendors[short], doc, parsed.total)
                for i, ln in enumerate(parsed.lines, start=1):
                    await conn.execute(
                        """INSERT INTO bid_lines (bid_id, line_no, item_code, description, kind, qty, unit, unit_price, status, page)
                           VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10)""",
                        bid, i, ln.code, ln.description, ln.kind, ln.qty, ln.unit, ln.unit_price,
                        "included" if ln.unit_price is not None else "excluded", ln.page)
            # three open POs for Tracker (from an earlier package, same vendors)
            pos = [("Busduct 2500A, aluminium, 60 m", "D", 32_00_000, 6, 9, 1.0, 0.04, {"belief_slip": 8, "escalated": 1, "followups_sent": 2}),
                   ("APFC panel 600 kVAr", "B", 5_40_000, 12, 10, 1.0, 0.12, {"belief_slip": 6, "followups_sent": 1, "last_reply_hedge": 0.8}),
                   ("Rubber mats, 1100V class", "A", 1_26_000, 20, 18, 0.2, 0.10, {"followups_sent": 0})]
            po_ids = {}
            for item, short, amt, need, promise, crit, fee, st in pos:
                po = po_ids[short] = await conn.fetchval(
                    """INSERT INTO purchase_orders (package_id, vendor_id, item, amount_inr, need_by, promised_date, criticality, expedite_fee_share, state)
                       VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9) RETURNING id""",
                    pkg, vendors[short], item, amt, today + timedelta(days=need), today + timedelta(days=promise), crit, fee, st)
                if short == "B":
                    await conn.execute("INSERT INTO vendor_messages (vendor_id, po_id, direction, body, hedge, at) VALUES ($1,$2,'in',$3,$4,$5)",
                                       vendors[short], po, "We are working on it and will update you on dispatch soon.", 0.99,
                                       clock.now() - timedelta(days=3))
            # a small project schedule (activity network) for tracker.critical_items
            acts = [("A10", "Design freeze", 5, [], None), ("A20", "Busduct delivery", 18, ["A10"], po_ids["D"]),
                    ("A30", "APFC panel delivery", 24, ["A10"], po_ids["B"]), ("A40", "Rubber mats delivery", 10, ["A10"], po_ids["A"]),
                    ("A50", "Busduct installation", 8, ["A20"], None), ("A60", "Panel erection", 10, ["A10"], None),
                    ("A70", "Cabling and terminations", 12, ["A50", "A60"], None), ("A80", "APFC hook-up", 3, ["A30", "A70"], None),
                    ("A90", "Testing and commissioning", 6, ["A80", "A40"], None)]
            for code, name, dur, deps, po in acts:
                await conn.execute("INSERT INTO schedule_activities (project_id, code, name, duration_days, depends_on, po_id) VALUES ($1,$2,$3,$4,$5,$6)",
                                   proj, code, name, dur, deps, po)
            from seed.history import seed_history   # past deliveries per vendor (synthetic, labelled) for lead-time ranges
            await seed_history(conn, org)
            from seed.records import seed_records   # goods receipts + invoices from "other systems" (synthetic, messy on purpose)
            await seed_records(conn, org)
            # fresh data: every agent wakes up right away and looks at it
            await conn.execute("UPDATE agent_schedules SET next_run_at=now() + CASE WHEN task='digest' THEN interval '2 minutes' ELSE interval '0' END, last_summary=NULL, last_status=NULL, last_run_at=NULL")
            raw = "cc_live_" + secrets.token_urlsafe(24)
            await conn.execute("INSERT INTO api_keys (org_id, role_id, name, key_prefix, key_hash, daily_quota) VALUES ($1,$2,$3,$4,$5,$6)",
                               org, roles["Outside agent (MCP)"], "Demo MCP client", raw[:12], hashlib.sha256(raw.encode()).hexdigest(), 500)
            await ledger.append(conn, actor_type="system", actor_id="seed", event_type="seed_loaded", subject="demo",
                                payload={"package_id": str(pkg)}, project_id=proj)
        print(json.dumps({"org": str(org), "project": str(proj), "package_id": str(pkg),
                          "users": list(users), "password": "value of DEMO_PASSWORD (default: countercheck-demo)",
                          "skills": len(REGISTRY)}, indent=2))
        print("\nMCP API key (shown once, store it safely):", raw)
    finally:
        await conn.close()


if __name__ == "__main__":
    asyncio.run(main())

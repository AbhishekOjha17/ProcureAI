"""Import every skill module so the @skill decorators fill the registry, and keep the DB in sync with it."""
import importlib
import logging

from app.harness.core import REGISTRY

log = logging.getLogger("countercheck.skills")

MODULES = [
    "app.skills.auditor.skills",        # bid_leveling, cartel_lens, one_question
    "app.skills.tracker.skills",        # next_action + remaining stubs
    "app.skills.auditor.compliance",    # compliance
    "app.skills.auditor.track_record",  # track_record (web)
    "app.skills.tracker.critical_items",
    "app.skills.tracker.followups",     # real email (Gmail)
    "app.skills.tracker.price_check",   # web data + sandbox
    "app.skills.tracker.alternatives",  # web
    "app.skills.scout.discovery",       # vendor_discovery (web)
    "app.skills.conductor.analyze",     # agent-written script in the sandbox
    "app.skills.tracker.lead_time",     # P10/P50/P90 arrival ranges
    "app.skills.auditor.link_records",  # records.link: one trail per item across systems
    "app.skills.scout.understand_doc",  # docs.understand: Mermaid, JSON, data sheets, drawings, schedules
    "app.skills.tracker.priority",
    "app.skills.auditor.award",          # award card: one recommendation; approving it creates the order      # followup_priority: who to chase hardest, from the schedule DAG
    "app.skills.scout.read_pages",       # read every page of a PDF: sandbox splits, Gemini reads, one answer
]

for _m in MODULES:
    try:
        importlib.import_module(_m)
    except ModuleNotFoundError as e:
        if e.name != _m:          # a real missing dependency inside the module: surface it
            raise
        log.debug("skill module %s not present yet", _m)

DEFAULT_LEVEL = {"Procurement manager": 3, "Project engineer": 2, "Site supervisor": 1}


def default_level(role_name: str, skill_id: str, status: str) -> int:
    if role_name == "Site supervisor":
        return 2 if skill_id.startswith("receiver.") else 1
    if role_name == "Outside agent (MCP)":
        return 2 if status == "real" else 1
    return DEFAULT_LEVEL.get(role_name, 1)


async def sync_registry(conn) -> int:
    """Upsert every registered skill into `skills`, and give roles a default level for skills they don't have yet."""
    roles = await conn.fetch("SELECT id, name FROM roles")
    for m in REGISTRY.values():
        was = await conn.fetchval("SELECT status FROM skills WHERE id=$1", m.id)
        if was == "stub" and m.status == "real":
            # placeholder became real: raise each role to its default level (never lower what an admin set higher)
            for r in roles:
                await conn.execute("UPDATE role_skill_access SET level=greatest(level,$3) WHERE role_id=$1 AND skill_id=$2",
                                   r["id"], m.id, default_level(r["name"], m.id, m.status))
        await conn.execute(
            """INSERT INTO skills (id, agent, name, description, irreversible, status) VALUES ($1,$2,$3,$4,$5,$6)
               ON CONFLICT (id) DO UPDATE SET description=EXCLUDED.description, status=EXCLUDED.status, irreversible=EXCLUDED.irreversible""",
            m.id, m.agent, m.name, m.description, m.irreversible, m.status)
        for r in roles:
            await conn.execute("INSERT INTO role_skill_access VALUES ($1,$2,$3) ON CONFLICT DO NOTHING",
                               r["id"], m.id, default_level(r["name"], m.id, m.status))
    return len(REGISTRY)


__all__ = ["REGISTRY", "sync_registry", "default_level"]

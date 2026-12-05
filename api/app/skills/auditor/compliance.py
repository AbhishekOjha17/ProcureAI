"""Auditor: compliance. Check every bid against every numbered clause of the package specification.

Deterministic first (numbers, line items, required mentions), LLM only for clauses still unclear.
Every verdict cites the spec clause AND the place in the bid (or says plainly that the bid is silent).
"""
from __future__ import annotations

import json
import re
import uuid

from pydantic import BaseModel, Field
from rapidfuzz import fuzz

from app.harness.core import Envelope, SkillContext, Source, skill
from app.skills.auditor import bidparse
from app.skills.auditor.skills import doc_ref, load_package, parse_bid

CLAUSE_RE = re.compile(r"^\s*(\d+(?:\.\d+)+)\s+(.{10,})$")
NUM_UNIT_RE = re.compile(r"(\d+)\s*(months?|weeks?|days?|years?)", re.I)
STANDARD_RE = re.compile(r"\b(?:IEC|IS|IEEE|BS|EN|UL)\s?\d{3,5}\b")
STOP = {"shall", "be", "the", "a", "an", "of", "to", "in", "and", "with", "as", "per", "at", "least", "from", "within", "have",
        "supplier", "supplier's", "scope", "included", "use", "supplied", "specification", "rated"}


class ComplianceIn(BaseModel):
    package_id: str
    spec_document_id: str | None = Field(None, description="Spec PDF id; default = the package's latest spec document")


def parse_clauses(pdf_bytes: bytes) -> list[dict]:
    parsed = bidparse.parse(pdf_bytes)
    out = []
    for line in parsed.text.splitlines():
        m = CLAUSE_RE.match(line)
        if m:
            out.append({"id": m.group(1), "text": m.group(2).strip()})
    return out


def _keyword(clause: str) -> str:
    words = [w for w in re.findall(r"[A-Za-z][A-Za-z\-]+", clause) if w.lower() not in STOP]
    return words[0].lower() if words else ""


def check_clause(clause: dict, bid: bidparse.ParsedBid) -> dict:
    """Returns {status, how, evidence} with status in complies | does_not_comply | excluded | not_stated."""
    text = clause["text"]
    low_bid = bid.text.lower()
    # 1) number + unit ("at least 18 months", "within 10 weeks")
    nm = NUM_UNIT_RE.search(text)
    if nm:
        need, unit = int(nm.group(1)), nm.group(2).lower().rstrip("s")
        key = _keyword(text)
        m = re.search(rf"{re.escape(key)}[^.\n]*?(\d+)\s*{unit}s?", low_bid) if key else None
        if m:
            got = int(m.group(1))
            minimum = bool(re.search(r"at least|minimum|not less than", text, re.I))
            ok = got >= need if minimum else got <= need
            return {"status": "complies" if ok else "does_not_comply", "how": "number",
                    "evidence": f"bid says {got} {unit}s, spec {'needs at least' if minimum else 'allows at most'} {need}",
                    "quote": _sentence_around(bid.text, m.start())}
    # 2) a priced line in the bid that matches the clause
    best, score = None, 0
    for ln in bid.lines:
        s = fuzz.token_set_ratio(text.lower(), ln.description.lower())
        if s > score:
            best, score = ln, s
    if best is not None and score >= 62:
        if best.unit_price is None:
            return {"status": "excluded", "how": "line item", "evidence": f"{best.code} {best.description}: EXCLUDED in the bid",
                    "quote": f"{best.code} | {best.description} | EXCLUDED", "page": best.page}
        return {"status": "complies", "how": "line item", "evidence": f"{best.code} {best.description} is quoted",
                "quote": f"{best.code} | {best.description}", "page": best.page}
    # 3) required mentions (standards, key phrases)
    terms = STANDARD_RE.findall(text)
    if terms:
        hit = next((t for t in terms if t.lower() in low_bid), None)
        if hit:
            i = low_bid.index(hit.lower())
            return {"status": "complies", "how": "mention", "evidence": f"bid mentions {hit}", "quote": _sentence_around(bid.text, i)}
        return {"status": "not_stated", "how": "mention", "evidence": f"bid never mentions {', '.join(terms)}", "quote": None}
    return {"status": "not_stated", "how": "none", "evidence": "no matching line or statement found", "quote": None}


def _sentence_around(text: str, i: int) -> str:
    start = max(text.rfind(".", 0, i), text.rfind("\n", 0, i)) + 1
    end_dot, end_nl = text.find(".", i), text.find("\n", i)
    ends = [e for e in (end_dot, end_nl) if e != -1]
    end = min(ends) + 1 if ends else len(text)
    return text[start:end].strip()[:240]


def _json_list(text: str) -> list:
    t = re.sub(r"^```(?:json)?|```$", "", text.strip(), flags=re.M).strip()
    try:
        v = json.loads(t)
        return v if isinstance(v, list) else []
    except json.JSONDecodeError:
        return []


@skill(id="auditor.compliance", input=ComplianceIn, label="demo", handoff_below=0.0,
       description="Check every bid against every numbered clause of the specification. Each verdict cites the spec "
                   "clause and the bid text, or says the bid is silent. Numbers and line items are checked by code; "
                   "only unclear clauses go to the LLM.")
async def compliance(ctx: SkillContext, inp: ComplianceIn) -> Envelope:
    data = await load_package(ctx, inp.package_id)
    if inp.spec_document_id:
        spec = await ctx.conn.fetchrow("SELECT id, filename, content FROM documents WHERE id=$1", uuid.UUID(inp.spec_document_id))
    else:
        spec = await ctx.conn.fetchrow(
            "SELECT id, filename, content FROM documents WHERE project_id=$1 AND kind='spec' ORDER BY created_at DESC LIMIT 1",
            data["package"]["project_id"])
    if spec is None:
        return Envelope(result={"clauses": [], "matrix": {}}, confidence=0.0, needs_human=True,
                        reason="No specification uploaded for this project. Upload the spec PDF first.", meta={"label": "demo"})
    clauses = parse_clauses(bytes(spec["content"]))
    bids = {b["short"]: (b, parse_bid(b)) for b in data["bids"]}
    matrix: dict[str, dict[str, dict]] = {}
    unclear: dict[str, list[dict]] = {}
    async with ctx.tracer.span("auditor", "compliance.rules") as sp:
        for cl in clauses:
            matrix[cl["id"]] = {}
            for v, (_, pb) in bids.items():
                r = check_clause(cl, pb)
                matrix[cl["id"]][v] = r
                if r["status"] == "not_stated" and r["how"] == "none":
                    unclear.setdefault(v, []).append(cl)
        sp["decision"] = {"clauses": len(clauses), "bids": len(bids), "sent_to_llm": sum(len(x) for x in unclear.values())}
    # one LLM call per bid, only for clauses the rules could not settle
    for v, cls in unclear.items():
        pb = bids[v][1]
        sentences = "\n".join(s for _, s in pb.sentences)[:3000]
        res = await ctx.llm("compliance_check", [
            {"role": "system", "content": "You check a supplier's offer against specification clauses. Answer ONLY with a JSON list. "
                                          "For each clause: {\"id\": clause id, \"status\": \"complies\"|\"does_not_comply\"|\"not_stated\", "
                                          "\"quote\": exact words copied from the offer or null}. If the offer is silent, use not_stated. Never guess."},
            {"role": "user", "content": "Clauses:\n" + "\n".join(f"{c['id']} {c['text']}" for c in cls) + "\n\nOffer text:\n" + sentences}],
            fallback="[]", max_tokens=500)
        for item in _json_list(res["text"]):
            cid, st, q = str(item.get("id")), item.get("status"), item.get("quote")
            if cid in matrix and st in ("complies", "does_not_comply", "not_stated"):
                if q and q.lower()[:40] not in pb.text.lower():
                    continue          # quote not really in the offer: ignore the LLM verdict
                matrix[cid][v] = {"status": st, "how": "llm", "evidence": "read by the LLM, quote verified in the offer" if q else "LLM: offer is silent",
                                  "quote": q}
    order = {"does_not_comply": 0, "excluded": 1, "not_stated": 2, "complies": 3}
    summary = {v: {k: sum(1 for c in matrix if matrix[c][v]["status"] == k) for k in order} for v in bids}
    issues = [{"clause": c, "vendor": v, **matrix[c][v]} for c in matrix for v in bids if matrix[c][v]["status"] != "complies"]
    claims = [{"text": f"Bid {i['vendor']}: clause {i['clause']} {i['status'].replace('_', ' ')} ({i['evidence']})",
               "sources": [doc_ref(spec["id"]), doc_ref(bids[i["vendor"]][0]["doc_id"], i.get("page"))]} for i in issues]
    return Envelope(
        result={"spec": {"id": str(spec["id"]), "filename": spec["filename"]}, "clauses": clauses, "matrix": matrix,
                "summary": summary, "issues": issues, "claims": claims},
        sources=[Source(kind="doc", ref=doc_ref(spec["id"]), quote=spec["filename"])] +
                [Source(kind="doc", ref=doc_ref(b["doc_id"]), quote=b["filename"]) for b, _ in bids.values()],
        confidence=0.8, needs_human=any(i["status"] in ("does_not_comply", "excluded") for i in issues),
        reason=f"{len(issues)} clause gaps across {len(bids)} bids; a person should decide which ones matter." if issues else None,
        meta={"label": "demo", "decision": {"clauses": len(clauses), "gaps": len(issues), "by_vendor": summary}})

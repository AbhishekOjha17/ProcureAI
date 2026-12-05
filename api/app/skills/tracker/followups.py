"""tracker.followups: draft a chase email for a purchase order. Never sends; a person approves, then the outbox sends."""
from __future__ import annotations

import uuid
from typing import Literal

from pydantic import BaseModel

from app.config import settings
from app.harness.core import Envelope, SkillContext, Source, skill
from app.integrations import gmail


class FollowupIn(BaseModel):
    po_id: str
    tone: Literal["polite", "firm"] = "polite"
    note: str = ""


def _fallback(po, vendor: str, tone: str, note: str) -> str:
    ask = ("Could you please confirm in writing the dispatch date and the expected delivery date?" if tone == "polite"
           else "This delivery is now critical for us. Please confirm in writing, today, a firm dispatch date and delivery date.")
    extra = f"\n{note.strip()}\n" if note.strip() else ""
    return (f"Dear {vendor} team,\n\nWe are following up on our order for {po['item']} (promised {po['promised_date']}). "
            f"{extra}{ask}\n\nThank you,\nProcurement")


@skill(id="tracker.followups", input=FollowupIn, label="demo", handoff_below=0.0,
       description="Draft a follow-up email to the vendor of a purchase order. The draft goes to a person for approval; "
                   "nothing is sent by the skill.")
async def followups(ctx: SkillContext, inp: FollowupIn) -> Envelope:
    po = await ctx.conn.fetchrow(
        """SELECT p.*, v.name vendor_name, v.email vendor_email FROM purchase_orders p JOIN vendors v ON v.id=p.vendor_id
           WHERE p.id=$1""", uuid.UUID(inp.po_id))
    if po is None:
        raise ValueError(f"PO {inp.po_id} not found")
    msgs = await ctx.conn.fetch(
        "SELECT direction, body, at FROM vendor_messages WHERE po_id=$1 ORDER BY at DESC LIMIT 3", po["id"])
    thread = await ctx.conn.fetchrow(
        """SELECT gmail_thread_id, subject FROM vendor_messages WHERE po_id=$1 AND direction='out'
           AND gmail_thread_id IS NOT NULL ORDER BY at DESC LIMIT 1""", po["id"])
    thread_id = thread["gmail_thread_id"] if thread else None
    history = "\n".join(f"[{m['direction']}] {m['body'][:300]}" for m in reversed(msgs)) or "(no earlier messages)"
    prompt = (f"Write a short procurement follow-up email, under 90 words, {inp.tone} tone, plain text, no subject line. "
              f"Ask for a confirmed delivery date in writing.\nVendor: {po['vendor_name']}\nItem: {po['item']}\n"
              f"Promised date: {po['promised_date']}\nNeeded by: {po['need_by']}\nNote from buyer: {inp.note or 'none'}\n"
              f"Recent messages:\n{history}")
    fb = _fallback(po, po["vendor_name"], inp.tone, inp.note)
    res = await ctx.llm("draft_followup", [{"role": "user", "content": prompt}], fallback=fb, max_tokens=300)
    text = (res.get("text") or "").strip() or fb
    drafted_by = "template" if res.get("fallback_used") or not res.get("text") else f"{res.get('provider')}:{res.get('model')}"
    subject = (thread["subject"] if thread and thread["subject"] else f"Delivery confirmation: {po['item']}")
    to = po["vendor_email"] or ""
    will_send = to.strip().lower() in settings().allowed_recipients()
    result = {"po": {"id": str(po["id"]), "item": po["item"], "vendor": po["vendor_name"]}, "to": to, "subject": subject,
              "text": text, "drafted_by": drafted_by, "thread_id": thread_id, "will_send": will_send,
              "configured": gmail.configured()}
    decision = {"question": f"Chase {po['vendor_name']} about {po['item']}?", "tone": inp.tone,
                "will_send": will_send, "reason": None if will_send else "recipient not on the allow-list; it would be simulated"}
    return Envelope(
        result=result, sources=[Source(kind="row", ref=f"purchase_orders:{po['id']}")], confidence=0.8,
        needs_human=True, reason="Sending email needs approval",
        meta={"label": "demo", "decision": decision,
              "proposal": {"action": "send_followup",
                           "payload": {"to": to, "email": to, "subject": subject, "text": text, "po_id": str(po["id"]),
                                       "vendor_id": str(po["vendor_id"]), "thread_id": thread_id}}})

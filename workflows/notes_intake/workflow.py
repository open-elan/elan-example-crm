"""Notes Intake — notes-intake: meeting notes or an email thread, into the CRM.

    START -> prepare -> extract (model: structured JSON) -> match (code)
          -> {EMPTY: nothing_found, DEFAULT: approve}
    approve (records the proposal, PAUSES for Approve / Reject) -> decide (code)
          -> {APPROVED: apply, DEFAULT: rejected}

The model only READS the notes. Matching names to the user's existing records,
and what will be written, is code (match.py), and the user approves the exact
list before anything is written. Every read and write is the session user's own
(crmdb.user_of); no input names a user.

Launched by crm-assistant as a task (its `notes_intake` tool), or on its own
from the console's launch form.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from agentkit_core.manifest import Billing, Limits, WorkflowInput, WorkflowManifest
from google.adk.events.event import Event
from google.adk.workflow import DEFAULT_ROUTE, START, FunctionNode, Workflow

from . import crmdb, gate, llm
from .match import build_proposal, has_changes

WORKFLOW = "notes-intake"
OPEN_STAGES = ["LEAD", "QUALIFIED", "PROPOSAL", "NEGOTIATION"]
MAX_NOTES = 20000
KINDS = ("meeting", "call", "email", "note")

MANIFEST = WorkflowManifest(
    slug="notes-intake",
    version="0.1.1",
    display_name="Notes Intake",
    description=("Turns pasted meeting notes, a call summary or an email thread into CRM "
                 "changes: new or updated companies, contacts and deals, the activity, and "
                 "follow-up tasks. Shows every change and writes only after approval."),
    limits=Limits(max_concurrent=2, max_llm_calls=5, timeout_s=300),
    billing=Billing(unbilled=True),
    max_concurrency=2,
    resumable=True,
    inputs=[
        WorkflowInput(name="notes", label="Notes, call summary or email thread", type="text",
                      help="Paste it as it is. Names, companies, amounts, dates and next steps are picked out."),
        # A string, not an enum: the platform matches an enum's values exactly, and a
        # model launching this as a task writes MEETING as readily as meeting.
        WorkflowInput(name="kind", label="What it is", type="string", required=False, default="meeting",
                      help="meeting, call, email or note (any case)."),
        WorkflowInput(name="occurred_at", label="When it happened", type="date", required=False,
                      default="", help="Leave blank for today."),
    ],
)

EXTRACT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "companies": {"type": "array", "items": {"type": "object", "properties": {
            "name": {"type": "string"}, "domain": {"type": "string"}}, "required": ["name"]}},
        "contacts": {"type": "array", "items": {"type": "object", "properties": {
            "first_name": {"type": "string"}, "last_name": {"type": "string"},
            "email": {"type": "string"}, "title": {"type": "string"}, "phone": {"type": "string"},
            "company": {"type": "string", "description": "the company's name as in `companies`"}},
            "required": ["first_name"]}},
        "deals": {"type": "array", "items": {"type": "object", "properties": {
            "name": {"type": "string"}, "company": {"type": "string"},
            "contact": {"type": "string", "description": "the main contact's full name"},
            "stage": {"type": "string", "enum": ["", "LEAD", "QUALIFIED", "PROPOSAL", "NEGOTIATION",
                                                 "WON", "LOST"]},
            "amount": {"type": "string"}, "currency": {"type": "string"},
            "expected_close_date": {"type": "string", "description": "YYYY-MM-DD"}},
            "required": ["name"]}},
        "activity": {"type": "object", "properties": {
            "subject": {"type": "string", "description": "one line, e.g. 'Kickoff call with Acme'"},
            "summary": {"type": "string", "description": "3-6 bullet points: decisions, concerns, next steps"}},
            "required": ["subject", "summary"]},
        "tasks": {"type": "array", "items": {"type": "object", "properties": {
            "title": {"type": "string"}, "due_date": {"type": "string", "description": "YYYY-MM-DD"},
            "priority": {"type": "string", "enum": ["LOW", "MEDIUM", "HIGH"]},
            "contact": {"type": "string"}, "company": {"type": "string"}, "deal": {"type": "string"}},
            "required": ["title"]}},
    },
    "required": ["companies", "contacts", "deals", "activity", "tasks"],
}

EXTRACT_SYSTEM = """\
You read a salesperson's notes, call summary or email thread and pick out CRM facts.
Only extract what the text actually says; never invent people, companies, emails,
amounts or dates. Leave a field "" when the text does not give it.
- companies: organisations the user is selling to or working with (not the user's own company).
- contacts: people at those companies. Use the exact spelling in the text.
- deals: only when an opportunity, purchase, pilot, renewal or quote is discussed.
  Name it "<Company> <what>", e.g. "Acme pilot". Stage only if the text makes it clear.
- tasks: concrete next steps the USER has to do. Resolve relative dates ("Friday",
  "next week") against today's date and write YYYY-MM-DD.
"""


async def prepare(ctx, node_input: Any, notes: str = "", kind: str = "meeting",
                  occurred_at: str = "") -> dict[str, Any]:
    """Normalise the launch inputs (or free text sent instead of the form)."""
    crmdb.user_of(ctx)   # no signed-in user: refuse before any model call
    given, free_text = crmdb.launch_inputs(node_input, notes=notes, kind=kind, occurred_at=occurred_at)
    text = (str(given["notes"] or "") or free_text).strip()
    kind = str(given["kind"] or "meeting").strip().lower()
    return {"notes": text[:MAX_NOTES], "kind": kind if kind in KINDS else "meeting",
            "occurred_at": crmdb.when(given["occurred_at"]) if given["occurred_at"] else ""}


async def extract(ctx, node_input: dict[str, Any]) -> dict[str, Any]:
    """The model reads the notes into structured facts; the user's records are loaded for matching."""
    user = crmdb.user_of(ctx)
    if not node_input.get("notes"):
        return {**node_input, "extracted": None, "context": {}}
    today = datetime.now(UTC).strftime("%A %Y-%m-%d")
    extracted = await llm.generate_json(
        f"Today is {today}. This is a {node_input['kind']}.\n\n<notes>\n{node_input['notes']}\n</notes>",
        EXTRACT_SCHEMA, system=EXTRACT_SYSTEM)
    data = await crmdb.call("match_context", user_id=user, stages=OPEN_STAGES)
    context = {"companies": crmdb.nodes(data, "companyCollection"),
               "contacts": crmdb.nodes(data, "contactCollection"),
               "deals": crmdb.nodes(data, "dealCollection")}
    return {**node_input, "extracted": extracted if isinstance(extracted, dict) else None,
            "context": context}


async def match(ctx, node_input: dict[str, Any]) -> Event:
    """Code decides which records the notes refer to; route on whether there is anything to do."""
    if not node_input.get("extracted"):
        return Event(route=["EMPTY"], output={"reason": "nothing could be read from the notes"})
    proposal = build_proposal(node_input["extracted"], node_input["context"],
                              kind=node_input["kind"], occurred_at=node_input["occurred_at"],
                              notes=node_input["notes"])
    if not has_changes(proposal):
        return Event(route=["EMPTY"], output={
            "reason": "no company, person, deal or next step was found in the notes"})
    return Event(route=["CHANGES"], output=proposal)


async def nothing_found(ctx, node_input: Any) -> dict[str, Any]:
    reason = (node_input or {}).get("reason") if isinstance(node_input, dict) else None
    return {"status": "nothing_to_add", "reason": reason or "nothing found"}


async def approve(ctx, node_input: dict[str, Any]):
    """Record the proposal (the source of truth for apply), then pause for the user."""
    user = crmdb.user_of(ctx)
    await crmdb.start_run(user, WORKFLOW, ctx.invocation_id, status="PROPOSED",
                          proposal=node_input)
    lines = node_input.get("lines") or []
    yield gate.request_approval(
        title="Add these notes to your CRM?",
        body=f"{len(lines)} change(s) from your notes.",
        fields=[(f"{i + 1}", line) for i, line in enumerate(lines[:25])],
        payload={"changes": lines})


async def apply(ctx, node_input: Any) -> dict[str, Any]:
    """Write exactly the approved proposal, in order, resolving refs to ids."""
    user = crmdb.user_of(ctx)
    done = await crmdb.already_applied(user, ctx.invocation_id)
    if done is not None:
        return {**done, "status": "applied"}
    run = await crmdb.run_of(user, ctx.invocation_id)
    proposal = (run or {}).get("proposal") or {}
    ids: dict[str, str | None] = {}
    written: list[str] = []
    try:
        await _write(user, proposal, ids, written)
    except crmdb.CrmError as error:
        result = {"status": "failed", "error": str(error), "written": written}
        await crmdb.finish_run(user, ctx.invocation_id, status="FAILED", result=result)
        return result
    result = {"status": "applied", "written": written}
    await crmdb.finish_run(user, ctx.invocation_id, status="APPLIED", result=result)
    return result


async def _write(user: str, proposal: dict[str, Any], ids: dict[str, str | None],
                 written: list[str]) -> None:
    for c in proposal.get("companies") or []:
        if c["action"] == "existing":
            ids[c["ref"]] = c["id"]
            continue
        found = None
        if c.get("domain"):   # added since the proposal? use it rather than fail on the unique domain
            found = crmdb.first_node(await crmdb.call("find_company_by_domain", user_id=user,
                                                      domain=c["domain"]), "companyCollection")
        if found:
            ids[c["ref"]] = found["id"]
            continue
        rows = crmdb.records(await crmdb.call("add_companies", objects=[crmdb.clean(
            {"userId": user, "name": c["name"], "domain": c.get("domain")})]),
            "insertIntoCompanyCollection")
        ids[c["ref"]] = rows[0]["id"] if rows else None
        written.append(f"company {c['name']}")

    for p in proposal.get("contacts") or []:
        company_id = ids.get(p.get("companyRef") or "")
        if p["action"] == "existing":
            ids[p["ref"]] = p["id"]
            continue
        if p["action"] == "update":
            changes = {**(p.get("values") or {}), **({"companyId": company_id} if company_id else {})}
            await crmdb.call("update_contact", user_id=user, id=p["id"],
                             set={**changes, "updatedAt": crmdb.now()})
            ids[p["ref"]] = p["id"]
            written.append(f"contact {p['display']} (updated)")
            continue
        values = dict(p.get("values") or {})
        found = None
        if values.get("email"):
            found = crmdb.first_node(await crmdb.call("find_contact_by_email", user_id=user,
                                                      email=values["email"]), "contactCollection")
        if found:
            ids[p["ref"]] = found["id"]
            continue
        rows = crmdb.records(await crmdb.call("add_contacts", objects=[crmdb.clean(
            {"userId": user, **values, "companyId": company_id, "source": "notes"})]),
            "insertIntoContactCollection")
        ids[p["ref"]] = rows[0]["id"] if rows else None
        written.append(f"contact {p['display']}")

    for d in proposal.get("deals") or []:
        if d["action"] == "existing":
            ids[d["ref"]] = d["id"]
            continue
        values = dict(d.get("values") or {})
        if d["action"] == "update":
            if "amount" in values and crmdb.nodes(await crmdb.call(
                    "deal_line_items", user_id=user, deal_id=d["id"]), "dealLineItemCollection"):
                values.pop("amount")   # priced by line items: their total stands
            if values.get("stage") in ("WON", "LOST"):
                values["closedAt"] = crmdb.now()
            if values:
                await crmdb.call("update_deal", user_id=user, id=d["id"],
                                 set={**values, "updatedAt": crmdb.now()})
            ids[d["ref"]] = d["id"]
            written.append(f"deal {d['name']} (updated)")
            continue
        rows = crmdb.records(await crmdb.call("add_deals", objects=[crmdb.clean({
            "userId": user, "name": d["name"], **values,
            "companyId": ids.get(d.get("companyRef") or ""),
            "primaryContactId": ids.get(d.get("contactRef") or "")})]), "insertIntoDealCollection")
        ids[d["ref"]] = rows[0]["id"] if rows else None
        written.append(f"deal {d['name']}")

    act = proposal.get("activity")
    if act:
        await crmdb.write_activity(
            user, type=act["type"], subject=act["subject"], body=act.get("body") or "",
            company_id=ids.get(act.get("companyRef") or "") or "",
            contact_id=ids.get(act.get("contactRef") or "") or "",
            deal_id=ids.get(act.get("dealRef") or "") or "",
            occurred_at=act.get("occurredAt") or "", source="intake")
        written.append(f"{act['type'].lower()} '{act['subject']}'")

    tasks = [crmdb.clean({"userId": user, "title": t["title"], "dueAt": t.get("dueAt"),
                          "priority": t.get("priority"), "source": "intake",
                          "companyId": ids.get(t.get("companyRef") or ""),
                          "contactId": ids.get(t.get("contactRef") or ""),
                          "dealId": ids.get(t.get("dealRef") or "")})
             for t in proposal.get("tasks") or []]
    if tasks:
        await crmdb.call("add_tasks", objects=tasks)
        written.extend(f"task '{t['title']}'" for t in tasks)


async def rejected(ctx, node_input: Any) -> dict[str, Any]:
    user = crmdb.user_of(ctx)
    note = node_input.get("note") if isinstance(node_input, dict) else None
    result = {"status": "rejected", "note": note or None, "written": []}
    await crmdb.finish_run(user, ctx.invocation_id, status="REJECTED", result=result)
    return result


def build(ctx) -> Workflow:
    prepare_node = FunctionNode(name="prepare", func=prepare)
    extract_node = FunctionNode(name="extract", func=extract)
    match_node = FunctionNode(name="match", func=match)
    empty_node = FunctionNode(name="nothing_found", func=nothing_found)
    approve_node = FunctionNode(name="approve", func=approve)
    decide_node = FunctionNode(name="decide", func=gate.decide)
    apply_node = FunctionNode(name="apply", func=apply)
    rejected_node = FunctionNode(name="rejected", func=rejected)
    return Workflow(
        name="notes_intake",
        state_schema=ctx.state_schema(),
        edges=[
            (START, prepare_node, extract_node, match_node),
            (match_node, {"EMPTY": empty_node, DEFAULT_ROUTE: approve_node}),
            (approve_node, decide_node),
            # Only an explicit approve writes; DEFAULT_ROUTE catches everything else.
            (decide_node, {gate.APPROVED: apply_node, DEFAULT_ROUTE: rejected_node}),
        ],
    )

"""Pipeline Review — pipeline-review: which open deals need attention, and what to do next.

    START -> load (open deals, their last activity and open tasks)
          -> {NONE: no_deals, DEFAULT: flag}
    flag (code: stale, overdue, no next step, no amount)
       -> score (model, in parallel batches: risk 0-100, reason, next step)
       -> approve (records the digest and the proposed riskScore updates and
                   follow-up tasks; PAUSES for Approve / Reject)
       -> decide (code) -> {APPROVED: apply, DEFAULT: rejected}

The digest is the answer either way; approval decides only whether the risk
scores are saved on the deals and the follow-up tasks are created. Every read
and write is the session user's own.

Run it from crm-assistant ("review my pipeline"), from the console's launch
form, or on a schedule: crm-assistant can schedule it with Elan Agent Tasks
("review my pipeline every Monday at 9"). A scheduled run was approved on the
schedule's card, so it saves its scores and tasks without pausing (gate.scheduled).
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from typing import Any

from agentkit_core.manifest import Billing, Limits, WorkflowInput, WorkflowManifest
from google.adk.events.event import Event
from google.adk.workflow import DEFAULT_ROUTE, START, FunctionNode, Workflow

from . import crmdb, gate, llm
from .rules import flag, needs_task

WORKFLOW = "pipeline-review"
OPEN_STAGES = ["LEAD", "QUALIFIED", "PROPOSAL", "NEGOTIATION"]
BATCH = 15
PARALLEL = 3

MANIFEST = WorkflowManifest(
    slug="pipeline-review",
    version="0.1.3",
    display_name="Pipeline Review",
    description=("Reviews your open deals: flags stale, overdue and next-step-less deals, scores "
                 "each one's risk, and proposes risk scores and follow-up tasks to save, after "
                 "your approval."),
    limits=Limits(max_concurrent=2, max_llm_calls=20, timeout_s=600),
    billing=Billing(unbilled=True),
    max_concurrency=2,
    resumable=True,
    inputs=[
        WorkflowInput(name="stale_days", label="Stale after (days without activity)",
                      type="integer", required=False, default=14),
    ],
)

SCORE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {"deals": {"type": "array", "items": {"type": "object", "properties": {
        "id": {"type": "string"},
        "risk": {"type": "integer", "description": "0 = will close, 100 = lost"},
        "reason": {"type": "string", "description": "one sentence"},
        "next_step": {"type": "string", "description": "one concrete action for the salesperson"},
        "due_in_days": {"type": "integer"}},
        "required": ["id", "risk", "reason", "next_step", "due_in_days"]}}},
    "required": ["deals"],
}

SCORE_SYSTEM = """\
You are a sales manager reviewing deals. For each deal, judge the risk that it
will NOT close (0-100) from its stage, flags, days idle, close date and last
activity. Give one plain reason and one concrete next step the salesperson can
do this week (e.g. "Call Jane to confirm budget"), with how many days from now
it is due (1-14). Use only the facts given. Return every deal by its id.
"""


async def load(ctx, node_input: Any, stale_days: int = 14) -> Event:
    user = crmdb.user_of(ctx)
    given, _ = crmdb.launch_inputs(node_input, stale_days=stale_days)
    try:
        days = max(1, min(int(given["stale_days"] or 14), 365))
    except (TypeError, ValueError):
        days = 14
    data = await crmdb.call("open_deals_for_review", user_id=user, stages=OPEN_STAGES, first=200)
    deals = crmdb.nodes(data, "dealCollection")
    if not deals:
        return Event(route=["NONE"], output={"stale_days": days})
    return Event(route=["DEALS"], output={"stale_days": days, "deals": deals})


async def no_deals(ctx, node_input: Any) -> dict[str, Any]:
    return {"status": "no_open_deals", "digest": []}


async def flag_deals(ctx, node_input: dict[str, Any]) -> dict[str, Any]:
    today = datetime.now(UTC)
    flagged = [flag(d, stale_days=node_input["stale_days"], today=today)
               for d in node_input["deals"]]
    return {"stale_days": node_input["stale_days"], "deals": flagged}


async def _score_batch(batch: list[dict[str, Any]], gate_: asyncio.Semaphore) -> dict[str, dict]:
    facts = [{k: d[k] for k in ("id", "name", "stage", "amount", "currency", "company",
                                "expectedCloseDate", "daysIdle", "lastActivity", "openTasks",
                                "flags")} for d in batch]
    async with gate_:
        reply = await llm.generate_json(
            f"Today is {datetime.now(UTC).date().isoformat()}.\nDeals:\n{facts}",
            SCORE_SCHEMA, system=SCORE_SYSTEM)
    scores: dict[str, dict] = {}
    known = {d["id"] for d in batch}
    for s in (reply or {}).get("deals") or [] if isinstance(reply, dict) else []:
        if s.get("id") in known:
            s["risk"] = max(0, min(int(s.get("risk") or 0), 100))
            s["due_in_days"] = max(1, min(int(s.get("due_in_days") or 3), 30))
            scores[s["id"]] = s
    return scores


async def score(ctx, node_input: dict[str, Any]) -> dict[str, Any]:
    """Model risk scores, batched and in parallel. A deal the model skipped keeps
    its flags and gets no score, rather than a made-up one."""
    deals = node_input["deals"]
    gate_ = asyncio.Semaphore(PARALLEL)
    batches = [deals[i:i + BATCH] for i in range(0, len(deals), BATCH)]
    results = await asyncio.gather(*(_score_batch(b, gate_) for b in batches),
                                   return_exceptions=True)
    scores: dict[str, dict] = {}
    for r in results:
        if isinstance(r, dict):
            scores.update(r)
    return {**node_input, "scores": scores}


def digest_of(deals: list[dict[str, Any]], scores: dict[str, dict]) -> dict[str, Any]:
    """The digest, sorted riskiest first, and the changes to propose."""
    now = datetime.now(UTC)
    rows, updates, tasks = [], [], []
    for d in deals:
        s = scores.get(d["id"])
        rows.append({"id": d["id"], "deal": d["name"], "company": d.get("company"), "stage": d["stage"],
                     "amount": d.get("amount"), "currency": d.get("currency"),
                     "risk": (s or {}).get("risk"), "reason": (s or {}).get("reason"),
                     "flags": d["flags"], "nextStep": (s or {}).get("next_step")})
        if s:
            updates.append({"id": d["id"], "name": d["name"], "riskScore": s["risk"],
                            "riskNote": (s.get("reason") or "")[:500]})
        if needs_task(d, s):
            title = (s or {}).get("next_step") or f"Follow up on {d['name']}"
            due = now + timedelta(days=(s or {}).get("due_in_days") or 3)
            tasks.append({"dealId": d["id"], "companyId": d.get("companyId"),
                          "contactId": d.get("primaryContactId"), "deal": d["name"],
                          "title": title[:200], "dueAt": due.replace(hour=17, minute=0, second=0,
                                                                     microsecond=0).isoformat(),
                          "priority": "HIGH" if (s or {}).get("risk", 0) >= 70 else "MEDIUM"})
    rows.sort(key=lambda r: (-(r["risk"] if r["risk"] is not None else -1), r["deal"]))
    return {"digest": rows, "riskUpdates": updates, "tasks": tasks}


async def approve(ctx, node_input: dict[str, Any]):
    user = crmdb.user_of(ctx)
    proposal = digest_of(node_input["deals"], node_input["scores"])
    await crmdb.start_run(user, WORKFLOW, ctx.invocation_id, status="PROPOSED", proposal=proposal,
                          input={"stale_days": node_input["stale_days"]})
    schedule = await gate.scheduled(WORKFLOW)
    if schedule is not None:
        yield gate.schedule_decision(schedule)
        return
    top = [r for r in proposal["digest"] if r["risk"] is not None][:8]
    fields = [(f"{r['deal']} ({r['stage']})", f"risk {r['risk']}: {r['reason'] or ''}") for r in top]
    fields += [(f"Task: {t['deal']}", f"{t['title']} (due {t['dueAt'][:10]})")
               for t in proposal["tasks"][:10]]
    yield gate.request_approval(
        title="Save this pipeline review?",
        body=(f"{len(proposal['digest'])} open deal(s) reviewed. Approve to save "
              f"{len(proposal['riskUpdates'])} risk score(s) and create "
              f"{len(proposal['tasks'])} follow-up task(s)."),
        fields=fields, payload={"digest": proposal["digest"]})


async def apply(ctx, node_input: Any) -> dict[str, Any]:
    user = crmdb.user_of(ctx)
    done = await crmdb.already_applied(user, ctx.invocation_id)
    if done is not None:
        return {**done, "status": "applied"}
    proposal = ((await crmdb.run_of(user, ctx.invocation_id)) or {}).get("proposal") or {}
    try:
        for u in proposal.get("riskUpdates") or []:
            await crmdb.call("update_deal", user_id=user, id=u["id"],
                             set={"riskScore": u["riskScore"], "riskNote": u["riskNote"],
                                  "updatedAt": crmdb.now()})
        tasks = [crmdb.clean({"userId": user, "title": t["title"], "dueAt": t["dueAt"],
                              "priority": t["priority"], "source": "review", "dealId": t["dealId"],
                              "companyId": t.get("companyId"), "contactId": t.get("contactId")})
                 for t in proposal.get("tasks") or []]
        if tasks:
            await crmdb.call("add_tasks", objects=tasks)
    except crmdb.CrmError as error:
        result = {"status": "failed", "error": str(error), "digest": proposal.get("digest")}
        await crmdb.finish_run(user, ctx.invocation_id, status="FAILED", result=result)
        return result
    result = {"status": "applied", "digest": proposal.get("digest"),
              "riskScoresSaved": len(proposal.get("riskUpdates") or []),
              "tasksCreated": [t["title"] for t in proposal.get("tasks") or []]}
    await crmdb.finish_run(user, ctx.invocation_id, status="APPLIED", result=result)
    return result


async def rejected(ctx, node_input: Any) -> dict[str, Any]:
    user = crmdb.user_of(ctx)
    run = await crmdb.run_of(user, ctx.invocation_id)
    result = {"status": "rejected", "digest": ((run or {}).get("proposal") or {}).get("digest"),
              "note": node_input.get("note") if isinstance(node_input, dict) else None}
    await crmdb.finish_run(user, ctx.invocation_id, status="REJECTED", result=result)
    return result


def build(ctx) -> Workflow:
    load_node = FunctionNode(name="load", func=load)
    none_node = FunctionNode(name="no_deals", func=no_deals)
    flag_node = FunctionNode(name="flag", func=flag_deals)
    score_node = FunctionNode(name="score", func=score)
    approve_node = FunctionNode(name="approve", func=approve)
    decide_node = FunctionNode(name="decide", func=gate.decide)
    apply_node = FunctionNode(name="apply", func=apply)
    rejected_node = FunctionNode(name="rejected", func=rejected)
    return Workflow(
        name="pipeline_review",
        state_schema=ctx.state_schema(),
        edges=[
            (START, load_node),
            (load_node, {"NONE": none_node, DEFAULT_ROUTE: flag_node}),
            (flag_node, score_node, approve_node, decide_node),
            (decide_node, {gate.APPROVED: apply_node, DEFAULT_ROUTE: rejected_node}),
        ],
    )

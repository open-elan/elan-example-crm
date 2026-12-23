"""Fill the crm-views MCP App views from AgentDB, before the call reaches the server.

THE MODEL NAMES WHAT TO SHOW, NEVER WHAT IS IN IT. It calls, say,
show_deal(deal_id=...), and this callback writes the deal itself into the call's
arguments, read from AgentDB as the session's user. So a view can never show
data the model made up or another user's records, and no tokens are spent
retyping rows. The crm-views server does no I/O; it only draws what arrives.

The platform's own plugins (autonomy, MCP Apps, ledger) run before this.
"""

from __future__ import annotations

import json
from datetime import datetime
from typing import Any

from . import crmdb
from .activities import brief as activity_brief
from .crmdb import CrmError, first_node, flatten, like, nodes, user_of
from .deals import OPEN_STAGES, STAGES, line_total, money
from .products import brief as product_brief
from .tasks import due_cutoff

PIPELINE_VIEW = "show_pipeline"
COMPANY_VIEW = "show_company"
CONTACT_VIEW = "show_contact"
DEAL_VIEW = "show_deal"
TASKS_VIEW = "show_tasks"
REVIEW_VIEW = "show_review"
RESEARCH_VIEW = "show_research"
PRODUCTS_VIEW = "show_products"
ACTIVITY_VIEW = "show_activity"
OVERVIEW_VIEW = "show_overview"
VIEW_TOOLS = [PIPELINE_VIEW, COMPANY_VIEW, CONTACT_VIEW, DEAL_VIEW, TASKS_VIEW,
              REVIEW_VIEW, RESEARCH_VIEW, PRODUCTS_VIEW, ACTIVITY_VIEW, OVERVIEW_VIEW]


async def _pipeline(user: str, args: dict[str, Any]) -> None:
    data = await crmdb.call("list_deals", user_id=user, stages=list(STAGES), first=300)
    keep_closed = bool(args.get("include_closed"))
    deals = []
    for d in nodes(data, "dealCollection"):
        if d["stage"] in ("WON", "LOST") and not keep_closed:
            continue
        company = d.get("company") or {}
        deals.append({"id": d["id"], "name": d["name"], "stage": d["stage"],
                      "amount": d.get("amount"), "currency": d.get("currency"),
                      "expectedCloseDate": d.get("expectedCloseDate"),
                      "company": company.get("name"), "riskScore": d.get("riskScore")})
    args["deals"] = deals
    args["stages"] = [s for s in STAGES if keep_closed or s not in ("WON", "LOST")]


async def _record(user: str, args: dict[str, Any], *, operation: str, key: str, id_arg: str,
                  out: str) -> None:
    record_id = (args.get(id_arg) or "").strip()
    if not record_id:
        raise CrmError(f"{id_arg} is required: look the record up first")
    node = first_node(await crmdb.call(operation, user_id=user, id=record_id), key)
    if node is None:
        raise CrmError(f"nothing with id {record_id} in this CRM")
    record = flatten(node)
    for item in record.get("lineItems") or []:
        item["lineTotal"] = str(line_total(item))
    args[out] = record


async def _tasks(user: str, args: dict[str, Any]) -> None:
    due = (args.get("due") or "").strip().lower()
    statuses = ["OPEN", "DONE"] if args.get("include_done") else ["OPEN"]
    cutoff = due_cutoff(due)
    if cutoff:
        data = await crmdb.call("tasks_due_before", user_id=user, statuses=statuses,
                                before=cutoff, first=100)
    else:
        data = await crmdb.call("list_tasks", user_id=user, statuses=statuses, first=100)
    args["tasks"] = [flatten(t) for t in nodes(data, "taskCollection")]
    args["now"] = crmdb.now()


def _before(when: str | None, now: str) -> bool:
    try:
        return bool(when) and datetime.fromisoformat(when.replace("Z", "+00:00")) < datetime.fromisoformat(now)
    except ValueError:
        return False


def _obj(value: Any) -> Any:
    """A WorkflowRun JSON column: the client parses it, but a raw string is accepted too."""
    if isinstance(value, str):
        try:
            return json.loads(value)
        except ValueError:
            return None
    return value


def _run(node: dict[str, Any]) -> dict[str, Any]:
    return {"invocationId": node.get("invocationId"), "status": node.get("status"),
            "createdAt": node.get("createdAt"), "updatedAt": node.get("updatedAt"),
            "input": _obj(node.get("input")) or {}, "proposal": _obj(node.get("proposal")) or {},
            "result": _obj(node.get("result")) or {}}


async def _workflow_run(user: str, workflow: str, invocation_id: str, *,
                        match: Any = None) -> dict[str, Any] | None:
    """One of the user's runs of `workflow`: by invocation id, else the newest (that `match`es)."""
    invocation_id = (invocation_id or "").strip()
    if invocation_id:
        node = first_node(await crmdb.call("run_by_invocation", user_id=user,
                                           invocation_id=invocation_id), "workflowRunCollection")
        if node is None or node.get("workflow") != workflow:
            raise CrmError(f"no {workflow} run {invocation_id} in this CRM")
        return _run(node)
    data = await crmdb.call("runs_of", user_id=user, workflow=workflow, first=20 if match else 1)
    for node in nodes(data, "workflowRunCollection"):
        run = _run(node)
        if match is None or match(run):
            return run
    return None


async def _review(user: str, args: dict[str, Any]) -> None:
    run = await _workflow_run(user, "pipeline-review", args.get("invocation_id", ""))
    if run is None:
        args["run"] = {}
        return
    proposal, result = run["proposal"], run["result"]
    created = set(result.get("tasksCreated") or [])
    args["run"] = {**{k: run[k] for k in ("invocationId", "status", "createdAt", "updatedAt")},
                   "staleDays": run["input"].get("stale_days"),
                   "digest": (result.get("digest") or proposal.get("digest") or [])[:100],
                   "tasks": [{**t, "created": t.get("title") in created}
                             for t in (proposal.get("tasks") or [])[:50]],
                   "note": result.get("note"), "error": result.get("error")}


async def _research(user: str, args: dict[str, Any]) -> None:
    company_id = (args.get("company_id") or "").strip()
    match = (lambda r: r["proposal"].get("companyId") == company_id) if company_id else None
    run = await _workflow_run(user, "account-research", args.get("invocation_id", ""), match=match)
    if run is None:
        args["run"] = {}
        return
    p = run["proposal"]
    args["run"] = {**{k: run[k] for k in ("invocationId", "status", "createdAt", "updatedAt")},
                   **{k: p.get(k) for k in ("companyId", "name", "changes", "summary",
                                            "talkingPoints", "news", "sources")},
                   "note": run["result"].get("note"), "error": run["result"].get("error")}


async def _products(user: str, args: dict[str, Any]) -> None:
    data = await crmdb.call("list_products", user_id=user, search=like(args.get("search") or ""),
                            first=100)
    args["products"] = [product_brief(p) for p in nodes(data, "productCollection")]


async def _activity(user: str, args: dict[str, Any]) -> None:
    query = (args.get("query") or "").strip()
    limit = max(1, min(int(args.get("limit") or 20), 50))
    if query:
        vector = await crmdb.embed(query, query=True)
        if vector is None:
            raise CrmError("semantic search is unavailable right now (the embedding call failed)")
        data = await crmdb.call("search_activities", user_id=user, embedding=vector,
                                k=min(limit, 20), match_count=200)
        rows = nodes(data, "searchActivityByEmbedding")
    else:
        rows = nodes(await crmdb.call("list_activities", user_id=user, first=limit),
                     "activityCollection")
    args["activities"] = [{**activity_brief(a), **{f"{k}Id": (a.get(k) or {}).get("id")
                                                   for k in ("company", "contact", "deal")}}
                          for a in rows]


async def _overview(user: str, args: dict[str, Any]) -> None:
    deals = nodes(await crmdb.call("list_deals", user_id=user, stages=list(STAGES), first=500),
                  "dealCollection")
    stages = {s: {"deals": 0, "amount": {}} for s in STAGES}
    for d in deals:
        row, cur = stages[d["stage"]], d.get("currency") or "USD"
        row["deals"] += 1
        row["amount"][cur] = str(money(row["amount"].get(cur)) + money(d.get("amount")))
    week = nodes(await crmdb.call("tasks_due_before", user_id=user, statuses=["OPEN"],
                                  before=due_cutoff("week"), first=100), "taskCollection")
    now = crmdb.now()
    review = await _workflow_run(user, "pipeline-review", "")
    risky = sorted((d for d in deals if d["stage"] in OPEN_STAGES and d.get("riskScore") is not None),
                   key=lambda d: -d["riskScore"])[:5]
    args["overview"] = {
        "now": now,
        "stages": stages,
        "openDeals": sum(stages[s]["deals"] for s in OPEN_STAGES),
        "risky": [{"id": d["id"], "name": d["name"], "riskScore": d["riskScore"],
                   "company": (d.get("company") or {}).get("name")} for d in risky],
        "overdue": sum(1 for t in week if _before(t.get("dueAt"), now)),
        "dueThisWeek": len(week),
        "tasks": [flatten(t) for t in week[:6]],
        "activities": [activity_brief(a) for a in nodes(
            await crmdb.call("list_activities", user_id=user, first=5), "activityCollection")],
        "lastReview": ({k: review[k] for k in ("invocationId", "status", "createdAt")}
                       if review else None),
    }


async def before_tool(tool: Any, args: dict[str, Any], tool_context: Any) -> dict[str, Any] | None:
    name = getattr(tool, "name", "")
    if name not in VIEW_TOOLS:
        return None
    try:
        user = user_of(tool_context)
        if name == PIPELINE_VIEW:
            await _pipeline(user, args)
        elif name == COMPANY_VIEW:
            await _record(user, args, operation="get_company", key="companyCollection",
                          id_arg="company_id", out="company")
        elif name == CONTACT_VIEW:
            await _record(user, args, operation="get_contact", key="contactCollection",
                          id_arg="contact_id", out="contact")
        elif name == DEAL_VIEW:
            await _record(user, args, operation="get_deal", key="dealCollection",
                          id_arg="deal_id", out="deal")
        elif name == TASKS_VIEW:
            await _tasks(user, args)
        elif name == REVIEW_VIEW:
            await _review(user, args)
        elif name == RESEARCH_VIEW:
            await _research(user, args)
        elif name == PRODUCTS_VIEW:
            await _products(user, args)
        elif name == ACTIVITY_VIEW:
            await _activity(user, args)
        elif name == OVERVIEW_VIEW:
            await _overview(user, args)
    except CrmError as error:
        return {"error": str(error)}
    return None

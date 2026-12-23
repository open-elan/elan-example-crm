"""Fill the crm-views MCP App views from AgentDB, before the call reaches the server.

THE MODEL NAMES WHAT TO SHOW, NEVER WHAT IS IN IT. It calls, say,
show_deal(deal_id=...), and this callback writes the deal itself into the call's
arguments, read from AgentDB as the session's user. So a view can never show
data the model made up or another user's records, and no tokens are spent
retyping rows. The crm-views server does no I/O; it only draws what arrives.

The platform's own plugins (autonomy, MCP Apps, ledger) run before this.
"""

from __future__ import annotations

from typing import Any

from . import crmdb
from .crmdb import CrmError, first_node, flatten, nodes, user_of
from .deals import STAGES, line_total
from .tasks import due_cutoff

PIPELINE_VIEW = "show_pipeline"
COMPANY_VIEW = "show_company"
CONTACT_VIEW = "show_contact"
DEAL_VIEW = "show_deal"
TASKS_VIEW = "show_tasks"
VIEW_TOOLS = [PIPELINE_VIEW, COMPANY_VIEW, CONTACT_VIEW, DEAL_VIEW, TASKS_VIEW]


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
    except CrmError as error:
        return {"error": str(error)}
    return None

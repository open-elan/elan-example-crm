"""The overview behind show_overview, and the daily_brief tool built on it.

daily_brief is what a scheduled morning brief calls ("brief me every weekday at
8"): one read of what needs the user's attention today — overdue tasks, tasks
due today, the riskiest open deals and the latest activity. It writes nothing.

No `from __future__ import annotations`: ADK reads these signatures at runtime.
"""

from datetime import UTC, datetime, timedelta
from typing import Any

from google.adk.tools.tool_context import ToolContext

from . import crmdb
from .activities import brief as activity_brief
from .crmdb import flatten, nodes, reported, user_of
from .deals import OPEN_STAGES, STAGES, money
from .tasks import due_cutoff


def before(when: str | None, now: str) -> bool:
    """Whether the ISO time `when` is earlier than `now`; False for no or a bad time."""
    try:
        return bool(when) and (datetime.fromisoformat(when.replace("Z", "+00:00"))
                               < datetime.fromisoformat(now))
    except ValueError:
        return False


async def _latest_run(user: str, workflow: str) -> dict[str, Any] | None:
    node = next(iter(nodes(await crmdb.call("runs_of", user_id=user, workflow=workflow, first=1),
                           "workflowRunCollection")), None)
    return ({k: node.get(k) for k in ("invocationId", "status", "createdAt")}
            if node else None)


async def overview(user: str) -> dict[str, Any]:
    """Pipeline by stage and currency, this week's tasks, the riskiest open deals,
    the latest activities and the last pipeline review: all the user's own."""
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
    risky = sorted((d for d in deals if d["stage"] in OPEN_STAGES and d.get("riskScore") is not None),
                   key=lambda d: -d["riskScore"])[:5]
    return {
        "now": now,
        "stages": stages,
        "openDeals": sum(stages[s]["deals"] for s in OPEN_STAGES),
        "risky": [{"id": d["id"], "name": d["name"], "riskScore": d["riskScore"],
                   "company": (d.get("company") or {}).get("name")} for d in risky],
        "overdue": sum(1 for t in week if before(t.get("dueAt"), now)),
        "dueThisWeek": len(week),
        "tasks": [flatten(t) for t in week[:6]],
        "activities": [activity_brief(a) for a in nodes(
            await crmdb.call("list_activities", user_id=user, first=5), "activityCollection")],
        "lastReview": await _latest_run(user, "pipeline-review"),
        "_deals": deals,
        "_week": week,
    }


def _slim(t: dict[str, Any]) -> dict[str, Any]:
    t = flatten(t)
    return {k: t.get(k) for k in ("id", "title", "dueAt", "priority", "company", "deal", "contact")
            if t.get(k) is not None}


@reported
async def daily_brief(*, tool_context: ToolContext) -> dict:
    """What needs the user's attention today, in one read: overdue tasks, tasks due
    today, the riskiest open deals, deals closing within 7 days, and the latest
    activity. Use it for a morning brief or "what should I do today?". It writes nothing.
    """
    user = user_of(tool_context)
    o = await overview(user)
    now = datetime.fromisoformat(o["now"])
    today_ends = due_cutoff("today", now)
    overdue = [_slim(t) for t in o["_week"] if before(t.get("dueAt"), o["now"])]
    today = [_slim(t) for t in o["_week"]
             if not before(t.get("dueAt"), o["now"]) and before(t.get("dueAt"), today_ends)]
    soon = (now + timedelta(days=7)).date().isoformat()
    closing = [{"id": d["id"], "name": d["name"], "stage": d["stage"], "amount": d.get("amount"),
                "currency": d.get("currency"), "expectedCloseDate": d.get("expectedCloseDate")}
               for d in o["_deals"] if d["stage"] in OPEN_STAGES and d.get("expectedCloseDate")
               and str(d["expectedCloseDate"])[:10] <= soon]
    closing.sort(key=lambda d: str(d["expectedCloseDate"]))
    return {
        "now": o["now"],
        "overdueTasks": overdue[:20],
        "dueToday": today[:20],
        "riskiestDeals": o["risky"],
        "closingWithin7Days": closing[:10],
        "openDeals": o["openDeals"],
        "pipeline": {s: v for s, v in o["stages"].items() if s in OPEN_STAGES and v["deals"]},
        "latestActivity": o["activities"],
        "lastReview": o["lastReview"],
        "generatedAt": datetime.now(UTC).isoformat(),
    }

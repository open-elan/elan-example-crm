"""Task tools, and the history of workflow runs. Every call is scoped to the session's user.

Times are UTC. "today" ends at midnight UTC.

No `from __future__ import annotations`: ADK reads these signatures at runtime.
"""

from datetime import UTC, datetime, timedelta
from typing import Any

from google.adk.tools.tool_context import ToolContext

from .crmdb import CrmError, call, clean, nodes, now, owned, records, reported, user_of

STATUSES = ("OPEN", "DONE", "CANCELLED")
PRIORITIES = ("LOW", "MEDIUM", "HIGH")
CLEARABLE = {"notes", "dueAt", "companyId", "contactId", "dealId"}
DUE = ("overdue", "today", "week")


def brief(t: dict[str, Any]) -> dict[str, Any]:
    company, contact, deal = t.get("company") or {}, t.get("contact") or {}, t.get("deal") or {}
    return clean({
        "id": t.get("id"), "title": t.get("title"), "dueAt": t.get("dueAt"),
        "status": t.get("status"), "priority": t.get("priority"), "notes": t.get("notes"),
        "company": company.get("name"), "deal": deal.get("name"),
        "contact": " ".join(filter(None, [contact.get("firstName"), contact.get("lastName")])) or None,
        "source": t.get("source"),
    })


def due_cutoff(due: str, at: datetime | None = None) -> str | None:
    """The instant `due` ends: overdue = now, today = next UTC midnight, week = now + 7 days."""
    at = at or datetime.now(UTC)
    if due == "overdue":
        return at.isoformat()
    if due == "today":
        return (at.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)).isoformat()
    if due == "week":
        return (at + timedelta(days=7)).isoformat()
    return None


def _when(value: str) -> str:
    if not value:
        return ""
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError as error:
        raise CrmError(f"{value!r} is not a time; use ISO 8601, e.g. 2026-12-26T17:00:00Z") from error
    return (parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)).isoformat()


@reported
async def list_tasks(status: str = "OPEN", due: str = "", limit: int = 50, *,
                     tool_context: ToolContext) -> dict:
    """The user's tasks, soonest due first.

    Args:
      status: OPEN (default), DONE, CANCELLED, or ALL.
      due: "" for any due date; "overdue", "today" or "week" for tasks due before then.
      limit: At most this many, 1-100.
    """
    user = user_of(tool_context)
    chosen = status.strip().upper() or "OPEN"
    statuses = list(STATUSES) if chosen == "ALL" else [chosen]
    if any(s not in STATUSES for s in statuses):
        raise CrmError(f"status must be one of {', '.join(STATUSES)} or ALL")
    limit = max(1, min(limit or 50, 100))
    when = due.strip().lower()
    if when and when not in DUE:
        raise CrmError(f"due must be one of {', '.join(DUE)}, or empty")
    if when:
        data = await call("tasks_due_before", user_id=user, statuses=statuses,
                          before=due_cutoff(when), first=limit)
    else:
        data = await call("list_tasks", user_id=user, statuses=statuses, first=limit)
    return {"tasks": [brief(t) for t in nodes(data, "taskCollection")]}


@reported
async def save_task(task_id: str = "", title: str = "", notes: str = "", due_at: str = "",
                    priority: str = "", company_id: str = "", contact_id: str = "",
                    deal_id: str = "", clear: list[str] | None = None, *,
                    tool_context: ToolContext) -> dict:
    """Create a task or follow-up, or change one. To finish one, use complete_task.

    Args:
      task_id: "" to create a new task; an existing task's id to change it.
      title: What to do, e.g. "Send the revised quote to Jane". Required to create.
      notes: Any detail.
      due_at: When it is due, ISO 8601, e.g. "2026-12-26T17:00:00Z". Work out dates like
        "Friday" from today's date yourself.
      priority: LOW, MEDIUM (default) or HIGH.
      company_id: The company's id, from find_companies.
      contact_id: The contact's id, from find_contacts.
      deal_id: The deal's id, from list_deals.
      clear: Field names to blank on an existing task, e.g. ["dueAt"].
    """
    user = user_of(tool_context)
    level = priority.strip().upper()
    if level and level not in PRIORITIES:
        raise CrmError(f"priority must be one of {', '.join(PRIORITIES)}")
    await owned(user, company_ids=[company_id], contact_ids=[contact_id], deal_ids=[deal_id])
    values = clean({"title": title.strip(), "notes": notes, "dueAt": _when(due_at),
                    "priority": level, "companyId": company_id, "contactId": contact_id,
                    "dealId": deal_id})
    if not task_id:
        if not values.get("title"):
            raise CrmError("a new task needs a title")
        created = records(await call("add_tasks", objects=[{"userId": user, **values}]),
                          "insertIntoTaskCollection")
        return {"created": brief(created[0]) if created else None}
    blank = {f: None for f in (clear or []) if f in CLEARABLE}
    if not values and not blank:
        raise CrmError("nothing to change: pass at least one field")
    data = await call("update_task", user_id=user, id=task_id,
                      set={**values, **blank, "updatedAt": now()})
    changed = records(data, "updateTaskCollection")
    if not changed:
        raise CrmError(f"no task with id {task_id} in this CRM")
    return {"updated": brief(changed[0])}


@reported
async def complete_task(task_id: str, cancelled: bool = False, *, tool_context: ToolContext) -> dict:
    """Mark a task done (or cancelled).

    Args:
      task_id: The task's id, from list_tasks.
      cancelled: True if it will not be done, rather than done.
    """
    data = await call("update_task", user_id=user_of(tool_context), id=task_id,
                      set={"status": "CANCELLED" if cancelled else "DONE",
                           "completedAt": now(), "updatedAt": now()})
    changed = records(data, "updateTaskCollection")
    if not changed:
        raise CrmError(f"no task with id {task_id} in this CRM")
    return {"completed": brief(changed[0])}


@reported
async def delete_task(task_id: str, *, tool_context: ToolContext) -> dict:
    """Delete a task outright. To finish one, use complete_task instead.

    Args:
      task_id: The task's id, from list_tasks.
    """
    data = await call("delete_task", user_id=user_of(tool_context), id=task_id)
    gone = records(data, "deleteFromTaskCollection")
    if not gone:
        raise CrmError(f"no task with id {task_id} in this CRM")
    return {"deleted": gone[0]}


@reported
async def recent_runs(limit: int = 5, *, tool_context: ToolContext) -> dict:
    """The user's latest workflow runs (notes intake, pipeline review, account research):
    what each proposed, whether it was approved, and what it wrote.

    Args:
      limit: At most this many, 1-20.
    """
    data = await call("recent_runs", user_id=user_of(tool_context), first=max(1, min(limit or 5, 20)))
    return {"runs": [clean({"workflow": r.get("workflow"), "status": r.get("status"),
                            "at": r.get("createdAt"), "result": r.get("result")})
                     for r in nodes(data, "workflowRunCollection")]}

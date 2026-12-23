"""The pipeline's hygiene rules: deterministic flags, computed in code.

A model scores risk afterwards, but whether a deal is STALE, OVERDUE or has NO
NEXT STEP is arithmetic on dates and counts, so it is code: reviewable,
testable, and the same every run.
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from typing import Any


def _instant(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def _day(value: str | None) -> date | None:
    try:
        return date.fromisoformat((value or "")[:10])
    except ValueError:
        return None


def flag(deal: dict[str, Any], *, stale_days: int, today: datetime) -> dict[str, Any]:
    """One deal from OpenDealsForReview, reduced to what review needs plus its flags."""
    activities = ((deal.get("activities") or {}).get("edges")) or []
    last = activities[0]["node"] if activities else None
    last_touch = _instant(last.get("occurredAt") if last else None) or _instant(deal.get("createdAt"))
    idle = (today - last_touch).days if last_touch else None
    open_tasks = ((deal.get("tasks") or {}).get("totalCount")) or 0
    close = _day(deal.get("expectedCloseDate"))
    flags = []
    if idle is not None and idle >= stale_days:
        flags.append(f"no activity for {idle} days")
    if close and close < today.date():
        flags.append(f"close date {close.isoformat()} has passed")
    if not close:
        flags.append("no expected close date")
    if open_tasks == 0:
        flags.append("no open next step")
    try:
        if float(deal.get("amount") or 0) == 0:
            flags.append("no amount")
    except (TypeError, ValueError):
        pass
    company = deal.get("company") or {}
    return {
        "id": deal["id"], "name": deal["name"], "stage": deal["stage"],
        "amount": deal.get("amount"), "currency": deal.get("currency"),
        "company": company.get("name"), "companyId": deal.get("companyId"),
        "primaryContactId": deal.get("primaryContactId"),
        "expectedCloseDate": deal.get("expectedCloseDate"), "daysIdle": idle,
        "lastActivity": (last or {}).get("subject"), "openTasks": open_tasks, "flags": flags,
        "previousRisk": deal.get("riskScore"),
    }


def needs_task(deal: dict[str, Any], score: dict[str, Any] | None) -> bool:
    """Propose a follow-up for a deal that has no next step and is at some risk."""
    risk = (score or {}).get("risk")
    at_risk = risk is not None and risk >= 40
    return deal["openTasks"] == 0 and (at_risk or bool(deal["flags"]))

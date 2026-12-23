"""Activity tools: log notes, calls, emails and meetings; search them by meaning.

Each activity is embedded (gemini-embedding-001, 768 dimensions) when it is
logged. A failed embedding never loses the activity: it is saved without one
and semantic search skips it.

THE SEARCH FUNCTION RANKS EVERY USER'S ROWS, and the userId filter applies after
it, so SearchActivities asks for the nearest 200 and keeps the user's own. That
cannot leak another user's rows; it can miss the user's own when the project
holds many other users' similar ones (see README, "Known limitations").

No `from __future__ import annotations`: ADK reads these signatures at runtime.
"""

from typing import Any

from google.adk.tools.tool_context import ToolContext

from .crmdb import CrmError, call, clean, embed, nodes, reported, user_of, write_activity

SNIPPET = 400


def brief(a: dict[str, Any]) -> dict[str, Any]:
    company, contact, deal = a.get("company") or {}, a.get("contact") or {}, a.get("deal") or {}
    body = a.get("body") or ""
    return clean({
        "id": a.get("id"), "type": a.get("type"), "subject": a.get("subject"),
        "body": body if len(body) <= SNIPPET else body[:SNIPPET] + "…",
        "occurredAt": a.get("occurredAt"), "source": a.get("source"),
        "company": company.get("name"),
        "contact": " ".join(filter(None, [contact.get("firstName"), contact.get("lastName")])) or None,
        "deal": deal.get("name"),
    })


@reported
async def log_activity(type: str, subject: str, body: str = "", company_id: str = "",
                       contact_id: str = "", deal_id: str = "", occurred_at: str = "", *,
                       tool_context: ToolContext) -> dict:
    """Log a note, call, email or meeting against a company, contact and/or deal.

    Args:
      type: NOTE, CALL, EMAIL or MEETING.
      subject: One line, e.g. "Pricing call with Jane".
      body: What happened, in the user's words: decisions, concerns, next steps.
      company_id: The company's id, from find_companies.
      contact_id: The contact's id, from find_contacts. A call, email or meeting also
        updates when they were last contacted.
      deal_id: The deal's id, from list_deals.
      occurred_at: When it happened, ISO 8601. Default: now.
    """
    logged = await write_activity(user_of(tool_context), type=type, subject=subject, body=body,
                                  company_id=company_id, contact_id=contact_id, deal_id=deal_id,
                                  occurred_at=occurred_at)
    out = {"logged": clean({k: logged.get(k) for k in ("id", "type", "subject", "occurredAt")})}
    if not logged["searchable"]:
        out["note"] = "Saved, but it could not be indexed for semantic search."
    return out


@reported
async def list_activities(limit: int = 20, *, tool_context: ToolContext) -> dict:
    """The user's latest activities across every record, newest first. For one record's
    history use get_company, get_contact or get_deal.

    Args:
      limit: At most this many, 1-50.
    """
    data = await call("list_activities", user_id=user_of(tool_context),
                      first=max(1, min(limit or 20, 50)))
    return {"activities": [brief(a) for a in nodes(data, "activityCollection")]}


@reported
async def search_activities(query: str, limit: int = 5, *, tool_context: ToolContext) -> dict:
    """Find the user's activities by MEANING, not exact words, e.g. "budget worries"
    finds a call where "pricing was a concern".

    Args:
      query: What to look for, in plain words.
      limit: At most this many, 1-20.
    """
    user = user_of(tool_context)
    if not query.strip():
        raise CrmError("say what to search for")
    vector = await embed(query, query=True)
    if vector is None:
        raise CrmError("semantic search is unavailable right now (the embedding call failed)")
    data = await call("search_activities", user_id=user, embedding=vector,
                      k=max(1, min(limit or 5, 20)), match_count=200)
    return {"activities": [brief(a) for a in nodes(data, "searchActivityByEmbedding")]}

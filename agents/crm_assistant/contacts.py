"""Contact tools. Every call is scoped to the session's user (crmdb.user_of).

No `from __future__ import annotations`: ADK reads these signatures at runtime.
"""

from typing import Any

from google.adk.tools.tool_context import ToolContext

from .crmdb import (
    CrmError,
    call,
    clean,
    first_node,
    flatten,
    like,
    nodes,
    now,
    owned,
    records,
    reported,
    tags_of,
    total,
    user_of,
)

STAGES = ("LEAD", "PROSPECT", "CUSTOMER", "CHURNED")
CLEARABLE = {"lastName", "email", "phone", "title", "source", "tags", "companyId"}


def brief(c: dict[str, Any]) -> dict[str, Any]:
    company = c.get("company") or {}
    return clean({"id": c.get("id"), "firstName": c.get("firstName"), "lastName": c.get("lastName"),
                  "email": c.get("email"), "title": c.get("title"),
                  "lifecycleStage": c.get("lifecycleStage"), "company": company.get("name"),
                  "companyId": c.get("companyId"), "tags": c.get("tags")})


@reported
async def find_contacts(search: str = "", lifecycle_stage: str = "", tags: list[str] | None = None,
                        limit: int = 25, *, tool_context: ToolContext) -> dict:
    """Find the user's contacts by name or email, by lifecycle stage, or by tags.
    To list the people at one company, use get_company instead.

    Args:
      search: Part of a first name, last name or email, e.g. "jane". "" lists the most recent.
      lifecycle_stage: Only contacts in this stage: LEAD, PROSPECT, CUSTOMER or CHURNED. Ignores `search`.
      tags: Only contacts carrying ALL of these tags. Ignores `search`.
      limit: At most this many, 1-50.
    """
    user = user_of(tool_context)
    limit = max(1, min(limit or 25, 50))
    stage = lifecycle_stage.strip().upper()
    wanted = tags_of(tags)
    if stage:
        if stage not in STAGES:
            raise CrmError(f"lifecycle_stage must be one of {', '.join(STAGES)}")
        data = await call("contacts_in_stage", user_id=user, stage=stage, first=limit)
    elif wanted:
        data = await call("contacts_with_tags", user_id=user, tags=wanted, first=limit)
    else:
        data = await call("list_contacts", user_id=user, search=like(search), first=limit)
    return {"contacts": [brief(c) for c in nodes(data, "contactCollection")],
            "total": total(data, "contactCollection")}


@reported
async def get_contact(contact_id: str, *, tool_context: ToolContext) -> dict:
    """One contact in full: their fields, company, deals, open tasks and latest activities.

    Args:
      contact_id: The contact's id, from find_contacts or get_company.
    """
    data = await call("get_contact", user_id=user_of(tool_context), id=contact_id)
    contact = first_node(data, "contactCollection")
    if contact is None:
        raise CrmError(f"no contact with id {contact_id} in this CRM")
    return {"contact": flatten(contact)}


@reported
async def save_contact(contact_id: str = "", first_name: str = "", last_name: str = "",
                       email: str = "", phone: str = "", title: str = "", company_id: str = "",
                       lifecycle_stage: str = "", source: str = "", tags: list[str] | None = None,
                       clear: list[str] | None = None, *, tool_context: ToolContext) -> dict:
    """Create a contact, or change one. Look them up with find_contacts first, so a
    person is never added twice.

    Args:
      contact_id: "" to create a new contact; an existing contact's id to change them.
      first_name: Required to create.
      last_name: Family name.
      email: Their email address.
      phone: Their phone number.
      title: Job title, e.g. "VP Operations".
      company_id: The id of their company, from find_companies. Create the company first if it is new.
      lifecycle_stage: LEAD, PROSPECT, CUSTOMER or CHURNED. New contacts default to LEAD.
      source: Where they came from, e.g. "referral", "website", "event".
      tags: Tags to SET (they replace the existing ones).
      clear: Field names to blank on an existing contact, e.g. ["phone", "companyId"].
    """
    user = user_of(tool_context)
    stage = lifecycle_stage.strip().upper()
    if stage and stage not in STAGES:
        raise CrmError(f"lifecycle_stage must be one of {', '.join(STAGES)}")
    values = clean({"firstName": first_name.strip(), "lastName": last_name.strip(),
                    "email": email.strip().lower(), "phone": phone, "title": title,
                    "companyId": company_id, "lifecycleStage": stage, "source": source,
                    "tags": tags_of(tags)})
    await owned(user, company_ids=[company_id])
    if not contact_id:
        if not values.get("firstName"):
            raise CrmError("a new contact needs a first name")
        if values.get("email"):
            existing = first_node(await call("find_contact_by_email", user_id=user,
                                             email=values["email"]), "contactCollection")
            if existing:
                return {"exists": brief(existing),
                        "note": "A contact with this email is already in the CRM; nothing was added."}
        created = records(await call("add_contacts", objects=[{"userId": user, **values}]),
                          "insertIntoContactCollection")
        return {"created": brief(created[0]) if created else None}
    blank = {f: None for f in (clear or []) if f in CLEARABLE}
    if not values and not blank:
        raise CrmError("nothing to change: pass at least one field")
    data = await call("update_contact", user_id=user, id=contact_id,
                      set={**values, **blank, "updatedAt": now()})
    changed = records(data, "updateContactCollection")
    if not changed:
        raise CrmError(f"no contact with id {contact_id} in this CRM")
    return {"updated": brief(changed[0])}


@reported
async def delete_contact(contact_id: str, *, tool_context: ToolContext) -> dict:
    """Delete a contact. Their deals, activities and tasks are kept, unlinked from them.

    Args:
      contact_id: The contact's id, from find_contacts.
    """
    data = await call("delete_contact", user_id=user_of(tool_context), id=contact_id)
    gone = records(data, "deleteFromContactCollection")
    if not gone:
        raise CrmError(f"no contact with id {contact_id} in this CRM")
    return {"deleted": gone[0]}

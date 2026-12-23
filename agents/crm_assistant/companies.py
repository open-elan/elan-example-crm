"""Company tools. Every call is scoped to the session's user (crmdb.user_of).

No `from __future__ import annotations`: ADK reads these signatures at runtime.
"""

from typing import Any

from google.adk.tools.tool_context import ToolContext

from .crmdb import (
    CrmError,
    call,
    clean,
    domain_of,
    first_node,
    flatten,
    like,
    nodes,
    now,
    records,
    reported,
    tags_of,
    total,
    user_of,
)

#: Fields `clear` may blank. `name` is required, so it cannot be cleared.
CLEARABLE = {"domain", "industry", "employeeRange", "website", "phone", "city", "country",
             "description", "tags"}


def brief(c: dict[str, Any]) -> dict[str, Any]:
    """What the model needs to name and pick a company, nothing more."""
    return clean({"id": c.get("id"), "name": c.get("name"), "domain": c.get("domain"),
                  "industry": c.get("industry"), "city": c.get("city"), "tags": c.get("tags")})


@reported
async def find_companies(search: str = "", tags: list[str] | None = None, limit: int = 25, *,
                         tool_context: ToolContext) -> dict:
    """Find the user's companies by name or domain, or by tags.

    Args:
      search: Part of a company's name or domain, e.g. "acme". "" lists the most recently updated.
      tags: Only companies carrying ALL of these tags, e.g. ["enterprise"]. Ignores `search`.
      limit: At most this many, 1-50.
    """
    user = user_of(tool_context)
    limit = max(1, min(limit or 25, 50))
    wanted = tags_of(tags)
    if wanted:
        data = await call("companies_with_tags", user_id=user, tags=wanted, first=limit)
    else:
        data = await call("list_companies", user_id=user, search=like(search), first=limit)
    found = nodes(data, "companyCollection")
    return {"companies": [brief(c) for c in found], "total": total(data, "companyCollection")}


@reported
async def get_company(company_id: str, *, tool_context: ToolContext) -> dict:
    """One company in full: its fields, contacts, deals, open tasks and latest activities.

    Args:
      company_id: The company's id, from find_companies.
    """
    data = await call("get_company", user_id=user_of(tool_context), id=company_id)
    company = first_node(data, "companyCollection")
    if company is None:
        raise CrmError(f"no company with id {company_id} in this CRM")
    return {"company": flatten(company)}


@reported
async def save_company(company_id: str = "", name: str = "", domain: str = "", industry: str = "",
                       employee_range: str = "", website: str = "", phone: str = "", city: str = "",
                       country: str = "", description: str = "", tags: list[str] | None = None,
                       clear: list[str] | None = None, *, tool_context: ToolContext) -> dict:
    """Create a company, or change one. Look it up with find_companies first, so a
    company is never added twice.

    Args:
      company_id: "" to create a new company; an existing company's id to change it.
      name: The company's name. Required to create.
      domain: Its web domain, e.g. "acme.com" (a URL is fine; it is reduced to the domain).
      industry: e.g. "manufacturing".
      employee_range: Head-count band, e.g. "51-200".
      website: Full URL of its website.
      phone: Main phone number.
      city: City of its head office.
      country: Country of its head office.
      description: One or two sentences on what it does.
      tags: Tags to SET (they replace the existing ones), e.g. ["enterprise", "priority"].
      clear: Field names to blank on an existing company, e.g. ["phone"].
    """
    user = user_of(tool_context)
    values = clean({"name": name.strip(), "domain": domain_of(domain) or domain_of(website),
                    "industry": industry, "employeeRange": employee_range, "website": website,
                    "phone": phone, "city": city, "country": country, "description": description,
                    "tags": tags_of(tags)})
    if not company_id:
        if not values.get("name"):
            raise CrmError("a new company needs a name")
        if values.get("domain"):
            existing = first_node(await call("find_company_by_domain", user_id=user,
                                             domain=values["domain"]), "companyCollection")
            if existing:
                return {"exists": brief(existing),
                        "note": "A company with this domain is already in the CRM; nothing was added."}
        created = records(await call("add_companies", objects=[{"userId": user, **values}]),
                          "insertIntoCompanyCollection")
        return {"created": brief(created[0]) if created else None}
    blank = {f: None for f in (clear or []) if f in CLEARABLE}
    if not values and not blank:
        raise CrmError("nothing to change: pass at least one field")
    data = await call("update_company", user_id=user, id=company_id,
                      set={**values, **blank, "updatedAt": now()})
    changed = records(data, "updateCompanyCollection")
    if not changed:
        raise CrmError(f"no company with id {company_id} in this CRM")
    return {"updated": brief(changed[0])}


@reported
async def delete_company(company_id: str, *, tool_context: ToolContext) -> dict:
    """Delete a company. Its contacts, deals, activities and tasks are kept, unlinked from it.

    Args:
      company_id: The company's id, from find_companies.
    """
    data = await call("delete_company", user_id=user_of(tool_context), id=company_id)
    gone = records(data, "deleteFromCompanyCollection")
    if not gone:
        raise CrmError(f"no company with id {company_id} in this CRM")
    return {"deleted": gone[0]}

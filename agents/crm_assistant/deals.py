"""Deal and pipeline tools. Every call is scoped to the session's user.

Deal.amount is STORED and kept equal to its line items' total by `recompute`,
which every line-item change calls (AgentDB has no triggers). A deal with no
line items may have its amount set directly; once it has any, it is computed.

No `from __future__ import annotations`: ADK reads these signatures at runtime.
"""

from datetime import date
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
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

STAGES = ("LEAD", "QUALIFIED", "PROPOSAL", "NEGOTIATION", "WON", "LOST")
OPEN_STAGES = ("LEAD", "QUALIFIED", "PROPOSAL", "NEGOTIATION")
CLOSED = ("WON", "LOST")
CLEARABLE = {"expectedCloseDate", "lostReason", "tags", "companyId", "primaryContactId"}
CENTS = Decimal("0.01")


def money(value: Any) -> Decimal:
    try:
        return Decimal(str(value if value not in (None, "") else "0"))
    except InvalidOperation as error:
        raise CrmError(f"{value!r} is not an amount") from error


def brief(d: dict[str, Any]) -> dict[str, Any]:
    company = d.get("company") or {}
    contact = d.get("primaryContact") or {}
    return clean({"id": d.get("id"), "name": d.get("name"), "stage": d.get("stage"),
                  "amount": d.get("amount"), "currency": d.get("currency"),
                  "expectedCloseDate": d.get("expectedCloseDate"), "company": company.get("name"),
                  "companyId": d.get("companyId"),
                  "primaryContact": " ".join(filter(None, [contact.get("firstName"),
                                                           contact.get("lastName")])) or None,
                  "riskScore": d.get("riskScore"), "tags": d.get("tags")})


def _stage(value: str) -> str:
    stage = (value or "").strip().upper()
    if stage and stage not in STAGES:
        raise CrmError(f"stage must be one of {', '.join(STAGES)}")
    return stage


def _date(value: str) -> str:
    if not value:
        return ""
    try:
        return date.fromisoformat(value.strip()[:10]).isoformat()
    except ValueError as error:
        raise CrmError(f"{value!r} is not a date; use YYYY-MM-DD") from error


def line_total(item: dict[str, Any]) -> Decimal:
    gross = money(item.get("unitPrice")) * Decimal(int(item.get("quantity") or 0))
    discount = Decimal(str(item.get("discountPct") or 0)) / Decimal(100)
    return (gross * (Decimal(1) - discount)).quantize(CENTS, rounding=ROUND_HALF_UP)


async def recompute(user: str, deal_id: str) -> str:
    """Set the deal's amount to its line items' total, and return it."""
    items = nodes(await call("deal_line_items", user_id=user, deal_id=deal_id),
                  "dealLineItemCollection")
    amount = sum((line_total(i) for i in items), Decimal(0)).quantize(CENTS)
    await call("update_deal", user_id=user, id=deal_id,
               set={"amount": str(amount), "updatedAt": now()})
    return str(amount)


@reported
async def list_deals(stages: list[str] | None = None, search: str = "",
                     tags: list[str] | None = None, limit: int = 50, *,
                     tool_context: ToolContext) -> dict:
    """List the user's deals: by stage, by name, or by tags.

    Args:
      stages: Only these stages, e.g. ["PROPOSAL", "NEGOTIATION"]. Default: every open stage
        (LEAD, QUALIFIED, PROPOSAL, NEGOTIATION). Include WON and LOST to see closed deals.
      search: Part of a deal's name; when set, `stages` is ignored.
      tags: Only deals carrying ALL of these tags; when set, `stages` and `search` are ignored.
      limit: At most this many, 1-100.
    """
    user = user_of(tool_context)
    limit = max(1, min(limit or 50, 100))
    wanted = tags_of(tags)
    if wanted:
        data = await call("deals_with_tags", user_id=user, tags=wanted, first=limit)
    elif search.strip():
        data = await call("find_deals", user_id=user, search=like(search), first=limit)
    else:
        chosen = [s for s in (_stage(s) for s in stages or []) if s] or list(OPEN_STAGES)
        data = await call("list_deals", user_id=user, stages=chosen, first=limit)
    return {"deals": [brief(d) for d in nodes(data, "dealCollection")],
            "total": total(data, "dealCollection")}


@reported
async def get_deal(deal_id: str, *, tool_context: ToolContext) -> dict:
    """One deal in full: company, primary contact, line items, open tasks and latest activities.

    Args:
      deal_id: The deal's id, from list_deals.
    """
    data = await call("get_deal", user_id=user_of(tool_context), id=deal_id)
    deal = first_node(data, "dealCollection")
    if deal is None:
        raise CrmError(f"no deal with id {deal_id} in this CRM")
    deal = flatten(deal)
    for item in deal.get("lineItems") or []:
        item["lineTotal"] = str(line_total(item))
    return {"deal": deal}


@reported
async def save_deal(deal_id: str = "", name: str = "", stage: str = "", amount: str = "",
                    currency: str = "", company_id: str = "", primary_contact_id: str = "",
                    expected_close_date: str = "", tags: list[str] | None = None,
                    clear: list[str] | None = None, *, tool_context: ToolContext) -> dict:
    """Create a deal, or change one. To move a deal to another stage, use move_deal_stage.

    Args:
      deal_id: "" to create a new deal; an existing deal's id to change it.
      name: e.g. "Acme pilot". Required to create.
      stage: Only when creating: LEAD (default), QUALIFIED, PROPOSAL or NEGOTIATION.
      amount: The deal's value, e.g. "20000". Only for a deal without line items; with line
        items the amount is their total and is kept up to date automatically.
      currency: ISO code, e.g. "USD" (the default) or "EUR".
      company_id: The company's id, from find_companies.
      primary_contact_id: The main contact's id, from find_contacts.
      expected_close_date: YYYY-MM-DD.
      tags: Tags to SET (they replace the existing ones).
      clear: Field names to blank on an existing deal, e.g. ["expectedCloseDate"].
    """
    user = user_of(tool_context)
    chosen = _stage(stage)
    await owned(user, company_ids=[company_id], contact_ids=[primary_contact_id])
    values = clean({"name": name.strip(), "currency": currency.strip().upper(),
                    "companyId": company_id, "primaryContactId": primary_contact_id,
                    "expectedCloseDate": _date(expected_close_date), "tags": tags_of(tags)})
    if amount != "":
        values["amount"] = str(money(amount).quantize(CENTS))
    if not deal_id:
        if not values.get("name"):
            raise CrmError("a new deal needs a name")
        if chosen in CLOSED:
            raise CrmError("create the deal open, then close it with move_deal_stage")
        if chosen:
            values["stage"] = chosen
        created = records(await call("add_deals", objects=[{"userId": user, **values}]),
                          "insertIntoDealCollection")
        return {"created": brief(created[0]) if created else None}
    if chosen:
        raise CrmError("use move_deal_stage to change a deal's stage")
    if "amount" in values:
        items = nodes(await call("deal_line_items", user_id=user, deal_id=deal_id),
                      "dealLineItemCollection")
        if items:
            raise CrmError("this deal has line items, so its amount is their total; "
                           "change the line items instead")
    blank = {f: None for f in (clear or []) if f in CLEARABLE}
    if not values and not blank:
        raise CrmError("nothing to change: pass at least one field")
    data = await call("update_deal", user_id=user, id=deal_id,
                      set={**values, **blank, "updatedAt": now()})
    changed = records(data, "updateDealCollection")
    if not changed:
        raise CrmError(f"no deal with id {deal_id} in this CRM")
    return {"updated": brief(changed[0])}


@reported
async def move_deal_stage(deal_id: str, stage: str, lost_reason: str = "", *,
                          tool_context: ToolContext) -> dict:
    """Move a deal to another pipeline stage. WON and LOST close it; any other stage reopens it.

    Args:
      deal_id: The deal's id, from list_deals.
      stage: LEAD, QUALIFIED, PROPOSAL, NEGOTIATION, WON or LOST.
      lost_reason: Why it was lost, when stage is LOST, e.g. "went with a competitor".
    """
    chosen = _stage(stage)
    if not chosen:
        raise CrmError("say which stage to move the deal to")
    closing = chosen in CLOSED
    patch: dict[str, Any] = {"stage": chosen, "updatedAt": now(),
                             "closedAt": now() if closing else None}
    if chosen == "LOST":
        patch["lostReason"] = lost_reason.strip() or None
    elif not closing:
        patch["lostReason"] = None
    data = await call("update_deal", user_id=user_of(tool_context), id=deal_id, set=patch)
    changed = records(data, "updateDealCollection")
    if not changed:
        raise CrmError(f"no deal with id {deal_id} in this CRM")
    return {"moved": brief(changed[0])}


@reported
async def pipeline_summary(*, tool_context: ToolContext) -> dict:
    """The user's pipeline at a glance: deal count and total amount per stage, per currency."""
    data = await call("list_deals", user_id=user_of(tool_context), stages=list(STAGES), first=500)
    by_stage: dict[str, dict[str, Any]] = {s: {"deals": 0, "amount": {}} for s in STAGES}
    for d in nodes(data, "dealCollection"):
        row = by_stage[d["stage"]]
        row["deals"] += 1
        cur = d.get("currency") or "USD"
        row["amount"][cur] = str(money(row["amount"].get(cur)) + money(d.get("amount")))
    open_total: dict[str, Decimal] = {}
    for s in OPEN_STAGES:
        for cur, value in by_stage[s]["amount"].items():
            open_total[cur] = open_total.get(cur, Decimal(0)) + money(value)
    return {"stages": by_stage, "open": {c: str(v) for c, v in open_total.items()},
            "dealCount": total(data, "dealCollection")}


@reported
async def delete_deal(deal_id: str, *, tool_context: ToolContext) -> dict:
    """Delete a deal and its line items. Its activities and tasks are kept, unlinked from it.

    Args:
      deal_id: The deal's id, from list_deals.
    """
    data = await call("delete_deal", user_id=user_of(tool_context), id=deal_id)
    gone = records(data, "deleteFromDealCollection")
    if not gone:
        raise CrmError(f"no deal with id {deal_id} in this CRM")
    return {"deleted": gone[0]}

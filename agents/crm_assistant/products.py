"""Product catalogue and deal line-item tools. Every call is scoped to the session's user.

A line item copies the product's price when it is added, so a later price change
never rewrites a deal already quoted. Adding or removing one recomputes the
deal's amount (deals.recompute).

No `from __future__ import annotations`: ADK reads these signatures at runtime.
"""

from typing import Any

from google.adk.tools.tool_context import ToolContext

from .crmdb import CrmError, call, clean, first_node, like, nodes, now, owned, records, reported, user_of
from .deals import CENTS, line_total, money, recompute

CLEARABLE = {"sku", "description"}


def brief(p: dict[str, Any]) -> dict[str, Any]:
    return clean({"id": p.get("id"), "name": p.get("name"), "sku": p.get("sku"),
                  "unitPrice": p.get("unitPrice"), "currency": p.get("currency"),
                  "active": p.get("active")})


@reported
async def list_products(search: str = "", *, tool_context: ToolContext) -> dict:
    """The user's product catalogue, optionally only products whose name or SKU matches.

    Args:
      search: Part of a product's name or SKU. "" lists them all.
    """
    data = await call("list_products", user_id=user_of(tool_context), search=like(search), first=100)
    return {"products": [brief(p) for p in nodes(data, "productCollection")]}


@reported
async def save_product(product_id: str = "", name: str = "", sku: str = "", unit_price: str = "",
                       currency: str = "", description: str = "", active: bool | None = None,
                       clear: list[str] | None = None, *, tool_context: ToolContext) -> dict:
    """Create a product, or change one. Changing a price does not change deals already quoted.

    Args:
      product_id: "" to create a new product; an existing product's id to change it.
      name: e.g. "Seat licence". Required to create.
      sku: The product code, unique in the catalogue.
      unit_price: Price of one unit, e.g. "50". Required to create.
      currency: ISO code, e.g. "USD" (the default).
      description: One line on what it is.
      active: False to retire it from new deals.
      clear: Field names to blank on an existing product: "sku" or "description".
    """
    user = user_of(tool_context)
    values = clean({"name": name.strip(), "sku": sku.strip(), "currency": currency.strip().upper(),
                    "description": description, "active": active})
    if unit_price != "":
        price = money(unit_price)
        if price < 0:
            raise CrmError("a price cannot be negative")
        values["unitPrice"] = str(price.quantize(CENTS))
    if not product_id:
        if not values.get("name") or "unitPrice" not in values:
            raise CrmError("a new product needs a name and a unit_price")
        created = records(await call("add_products", objects=[{"userId": user, **values}]),
                          "insertIntoProductCollection")
        return {"created": brief(created[0]) if created else None}
    blank = {f: None for f in (clear or []) if f in CLEARABLE}
    if not values and not blank:
        raise CrmError("nothing to change: pass at least one field")
    data = await call("update_product", user_id=user, id=product_id,
                      set={**values, **blank, "updatedAt": now()})
    changed = records(data, "updateProductCollection")
    if not changed:
        raise CrmError(f"no product with id {product_id} in this CRM")
    return {"updated": brief(changed[0])}


@reported
async def delete_product(product_id: str, *, tool_context: ToolContext) -> dict:
    """Delete a product. Refused while any deal still has it as a line item.

    Args:
      product_id: The product's id, from list_products.
    """
    try:
        data = await call("delete_product", user_id=user_of(tool_context), id=product_id)
    except CrmError as error:
        if "foreign key" in str(error).lower() or "violates" in str(error).lower():
            raise CrmError("this product is on at least one deal; remove those line items "
                           "first, or set active=False to retire it") from error
        raise
    gone = records(data, "deleteFromProductCollection")
    if not gone:
        raise CrmError(f"no product with id {product_id} in this CRM")
    return {"deleted": gone[0]}


@reported
async def add_line_item(deal_id: str, product_id: str, quantity: int = 1,
                        discount_pct: float = 0.0, unit_price: str = "", *,
                        tool_context: ToolContext) -> dict:
    """Add a product to a deal, and update the deal's amount to the new total.

    Args:
      deal_id: The deal's id, from list_deals.
      product_id: The product's id, from list_products. Create the product first if it is new.
      quantity: How many units, at least 1.
      discount_pct: Percentage off this line, 0-100.
      unit_price: Only to override the catalogue price for this deal, e.g. "45".
    """
    user = user_of(tool_context)
    if quantity < 1:
        raise CrmError("quantity must be at least 1")
    if not 0 <= discount_pct <= 100:
        raise CrmError("discount_pct must be between 0 and 100")
    found = await owned(user, deal_ids=[deal_id], product_ids=[product_id])
    product, deal = found["products"][product_id], found["deals"][deal_id]
    if (product.get("currency") or "USD") != (deal.get("currency") or "USD"):
        raise CrmError(f"the product is priced in {product.get('currency')} but the deal is in "
                       f"{deal.get('currency')}; use a product in the deal's currency")
    price = money(unit_price) if unit_price != "" else money(product.get("unitPrice"))
    item = {"userId": user, "dealId": deal_id, "productId": product_id, "quantity": quantity,
            "unitPrice": str(price.quantize(CENTS)), "discountPct": float(discount_pct)}
    added = records(await call("add_line_items", objects=[item]), "insertIntoDealLineItemCollection")
    amount = await recompute(user, deal_id)
    return {"added": {**(added[0] if added else item), "lineTotal": str(line_total(item))},
            "dealAmount": amount}


@reported
async def remove_line_item(line_item_id: str, *, tool_context: ToolContext) -> dict:
    """Remove a line item from its deal, and update the deal's amount.

    Args:
      line_item_id: The line item's id, from get_deal.
    """
    user = user_of(tool_context)
    item = first_node(await call("get_line_item", user_id=user, id=line_item_id),
                      "dealLineItemCollection")
    if item is None:
        raise CrmError(f"no line item with id {line_item_id} in this CRM")
    await call("delete_line_item", user_id=user, id=line_item_id)
    amount = await recompute(user, item["dealId"])
    return {"removed": line_item_id, "dealId": item["dealId"], "dealAmount": amount}

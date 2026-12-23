"""Companies, contacts, deals, products and line items behave as the tools promise."""

from __future__ import annotations

from agents.crm_assistant import companies, contacts, deals, products
from tests.conftest import ctx

U = ctx("alice")


async def test_company_domain_is_normalised_and_deduplicated(db):
    out = await companies.save_company(name="Acme", website="https://www.Acme.com/about", tool_context=U)
    assert out["created"]["domain"] == "acme.com"
    again = await companies.save_company(name="ACME Inc", domain="acme.com", tool_context=U)
    assert "exists" in again and len(db.rows("Company")) == 1


async def test_update_changes_only_what_was_passed_and_clear_blanks(db):
    c = (await companies.save_company(name="Acme", city="Pune", phone="123", tool_context=U))["created"]
    await companies.save_company(c["id"], industry="manufacturing", clear=["phone"], tool_context=U)
    row = db.t["Company"][c["id"]]
    assert (row["city"], row["industry"], row["phone"]) == ("Pune", "manufacturing", None)
    assert "nothing to change" in (await companies.save_company(c["id"], tool_context=U))["error"]


async def test_contact_email_is_unique_per_user(db):
    await contacts.save_contact(first_name="Jane", email="Jane@Acme.com", tool_context=U)
    again = await contacts.save_contact(first_name="J", email="jane@acme.com", tool_context=U)
    assert "exists" in again
    found = await contacts.find_contacts("jan", tool_context=U)
    assert [c["email"] for c in found["contacts"]] == ["jane@acme.com"]


async def test_tags_are_normalised_and_searchable(db):
    await companies.save_company(name="Acme", tags=["Enterprise", " enterprise", "Priority"], tool_context=U)
    await companies.save_company(name="Tiny", tags=["smb"], tool_context=U)
    found = await companies.find_companies(tags=["enterprise"], tool_context=U)
    assert [c["name"] for c in found["companies"]] == ["Acme"]
    assert found["companies"][0]["tags"] == ["enterprise", "priority"]


async def test_line_items_keep_the_deal_amount_equal_to_their_total(db):
    deal = (await deals.save_deal(name="Pilot", tool_context=U))["created"]
    seat = (await products.save_product(name="Seat", unit_price="50", tool_context=U))["created"]
    setup = (await products.save_product(name="Setup", unit_price="1000", tool_context=U))["created"]
    a = await products.add_line_item(deal["id"], seat["id"], quantity=10, tool_context=U)
    assert a["dealAmount"] == "500.00"
    b = await products.add_line_item(deal["id"], setup["id"], discount_pct=25, tool_context=U)
    assert b["dealAmount"] == "1250.00"
    # A later price change does not rewrite the quote.
    await products.save_product(seat["id"], unit_price="80", tool_context=U)
    full = await deals.get_deal(deal["id"], tool_context=U)
    assert sorted(i["lineTotal"] for i in full["deal"]["lineItems"]) == ["500.00", "750.00"]
    removed = await products.remove_line_item(a["added"]["id"], tool_context=U)
    assert removed["dealAmount"] == "750.00"
    assert db.t["Deal"][deal["id"]]["amount"] == "750.00"


async def test_amount_cannot_be_typed_over_line_items(db):
    deal = (await deals.save_deal(name="Pilot", amount="20000", tool_context=U))["created"]
    assert db.t["Deal"][deal["id"]]["amount"] == "20000.00"
    seat = (await products.save_product(name="Seat", unit_price="50", tool_context=U))["created"]
    await products.add_line_item(deal["id"], seat["id"], tool_context=U)
    out = await deals.save_deal(deal["id"], amount="99", tool_context=U)
    assert "line items" in out["error"]


async def test_a_product_in_another_currency_is_refused(db):
    deal = (await deals.save_deal(name="Pilot", currency="EUR", tool_context=U))["created"]
    seat = (await products.save_product(name="Seat", unit_price="50", tool_context=U))["created"]
    out = await products.add_line_item(deal["id"], seat["id"], tool_context=U)
    assert "USD" in out["error"] and "EUR" in out["error"]


async def test_stage_moves_close_and_reopen(db):
    deal = (await deals.save_deal(name="Pilot", stage="proposal", tool_context=U))["created"]
    assert deal["stage"] == "PROPOSAL"
    lost = await deals.move_deal_stage(deal["id"], "LOST", "went with a competitor", tool_context=U)
    row = db.t["Deal"][deal["id"]]
    assert lost["moved"]["stage"] == "LOST" and row["closedAt"] and row["lostReason"]
    await deals.move_deal_stage(deal["id"], "NEGOTIATION", tool_context=U)
    assert row["closedAt"] is None and row["lostReason"] is None
    assert "move_deal_stage" in (await deals.save_deal(deal["id"], stage="WON", tool_context=U))["error"]
    assert "error" in await deals.move_deal_stage(deal["id"], "DONE", tool_context=U)


async def test_pipeline_summary_totals_per_stage_and_currency(db):
    await deals.save_deal(name="A", amount="100", stage="LEAD", tool_context=U)
    await deals.save_deal(name="B", amount="250.50", stage="LEAD", tool_context=U)
    c = (await deals.save_deal(name="C", amount="1000", tool_context=U))["created"]
    await deals.move_deal_stage(c["id"], "WON", tool_context=U)
    s = await deals.pipeline_summary(tool_context=U)
    assert s["stages"]["LEAD"] == {"deals": 2, "amount": {"USD": "350.50"}}
    assert s["stages"]["WON"]["deals"] == 1
    assert s["open"] == {"USD": "350.50"}


async def test_deleting_a_deal_removes_its_line_items_and_keeps_the_product(db):
    deal = (await deals.save_deal(name="Pilot", tool_context=U))["created"]
    seat = (await products.save_product(name="Seat", unit_price="50", tool_context=U))["created"]
    await products.add_line_item(deal["id"], seat["id"], tool_context=U)
    blocked = await products.delete_product(seat["id"], tool_context=U)
    assert "on at least one deal" in blocked["error"]
    await deals.delete_deal(deal["id"], tool_context=U)
    assert db.rows("DealLineItem") == []
    assert "deleted" in await products.delete_product(seat["id"], tool_context=U)


async def test_deleting_a_company_unlinks_but_keeps_its_contacts(db):
    acme = (await companies.save_company(name="Acme", tool_context=U))["created"]
    jane = (await contacts.save_contact(first_name="Jane", company_id=acme["id"], tool_context=U))["created"]
    await companies.delete_company(acme["id"], tool_context=U)
    assert db.t["Contact"][jane["id"]]["companyId"] is None

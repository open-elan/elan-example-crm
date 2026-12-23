"""One user can never read, change, link to or delete another user's records."""

from __future__ import annotations

from agents.crm_assistant import activities, companies, contacts, deals, products, tasks
from tests.conftest import ctx

ALICE, BOB = ctx("alice"), ctx("bob")


async def test_each_user_sees_only_their_own_companies(db):
    await companies.save_company(name="Acme", domain="acme.com", tool_context=ALICE)
    await companies.save_company(name="Acme", domain="acme.com", tool_context=BOB)
    mine = await companies.find_companies(tool_context=ALICE)
    assert [c["name"] for c in mine["companies"]] == ["Acme"]
    assert len(db.rows("Company")) == 2   # same domain, two users: no clash


async def test_another_users_record_cannot_be_read_changed_or_deleted(db):
    acme = db.seed("Company", userId="alice", name="Acme")
    assert "error" in await companies.get_company(acme["id"], tool_context=BOB)
    assert "error" in await companies.save_company(acme["id"], name="Pwned", tool_context=BOB)
    assert "error" in await companies.delete_company(acme["id"], tool_context=BOB)
    assert db.t["Company"][acme["id"]]["name"] == "Acme"


async def test_a_foreign_id_is_never_linked(db):
    bobs = db.seed("Company", userId="bob", name="Bob Co")
    bobs_deal = db.seed("Deal", userId="bob", name="Bob deal")
    out = await contacts.save_contact(first_name="Jane", company_id=bobs["id"], tool_context=ALICE)
    assert "no company with id" in out["error"]
    out = await activities.log_activity("CALL", "Hi", deal_id=bobs_deal["id"], tool_context=ALICE)
    assert "no deal with id" in out["error"]
    out = await tasks.save_task(title="x", company_id=bobs["id"], tool_context=ALICE)
    assert "error" in out
    assert db.rows("Contact") == [] and db.rows("Activity") == [] and db.rows("Task") == []


async def test_a_made_up_id_is_refused(db):
    out = await deals.save_deal(name="Pilot", company_id="00000000-0000-0000-0000-000000000000",
                                tool_context=ALICE)
    assert "look it up first" in out["error"]


async def test_no_signed_in_user_reads_nothing(db):
    out = await companies.find_companies(tool_context=ctx(""))
    assert "no signed-in user" in out["error"]
    assert db.calls == []


async def test_every_call_carries_the_session_user(db):
    acme = (await companies.save_company(name="Acme", domain="acme.com", tool_context=ALICE))["created"]
    jane = (await contacts.save_contact(first_name="Jane", email="J@acme.com", company_id=acme["id"],
                                        tool_context=ALICE))["created"]
    deal = (await deals.save_deal(name="Acme pilot", company_id=acme["id"],
                                  primary_contact_id=jane["id"], tool_context=ALICE))["created"]
    seat = (await products.save_product(name="Seat", unit_price="50", tool_context=ALICE))["created"]
    await products.add_line_item(deal["id"], seat["id"], quantity=2, tool_context=ALICE)
    await activities.log_activity("CALL", "Kickoff", contact_id=jane["id"], tool_context=ALICE)
    await tasks.save_task(title="Send quote", deal_id=deal["id"], tool_context=ALICE)
    await deals.pipeline_summary(tool_context=ALICE)
    for method, kwargs in db.calls:
        if "user_id" in kwargs:
            assert kwargs["user_id"] == "alice", method
        for obj in kwargs.get("objects") or []:
            assert obj["userId"] == "alice", method
    assert {r["userId"] for t in db.t.values() for r in t.values()} == {"alice"}

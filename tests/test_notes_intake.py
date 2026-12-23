"""notes-intake: matching is code, nothing is written before approval, and nothing twice."""

from __future__ import annotations

import types

from workflows.notes_intake import match, workflow as wf
from tests.conftest import ctx
from tests.workflow_harness import decision, paused, route_of, run_node

NOTES = """Call with Jane Doe (VP Ops, jane@acme.com) and Raj from Acme Inc.
They want a pilot for 20 seats, about 12000 USD, decision by end of January.
Pricing is a concern. I need to send the revised quote by Friday."""

EXTRACTED = {
    "companies": [{"name": "Acme Inc", "domain": "acme.com"}],
    "contacts": [{"first_name": "Jane", "last_name": "Doe", "email": "jane@acme.com",
                  "title": "VP Ops", "company": "Acme Inc"},
                 {"first_name": "Raj", "last_name": "", "company": "Acme"}],
    "deals": [{"name": "Acme pilot", "company": "Acme", "contact": "Jane Doe", "stage": "PROPOSAL",
               "amount": "12,000", "currency": "usd", "expected_close_date": "2027-01-31"}],
    "activity": {"subject": "Pilot call with Acme", "summary": "- 20 seat pilot\n- pricing concern"},
    "tasks": [{"title": "Send revised quote", "due_date": "2026-12-25", "priority": "HIGH",
               "contact": "Jane Doe"}],
}


def test_the_graph_builds():
    c = types.SimpleNamespace(model="gemini-flash-latest", manifest=wf.MANIFEST,
                              state_schema=wf.MANIFEST.state_model)
    assert wf.build(c).name == "notes_intake"


def test_matching_reuses_existing_records_by_domain_email_and_name():
    context = {"companies": [{"id": "c-1", "name": "ACME, Inc.", "domain": "acme.com"}],
               "contacts": [{"id": "p-1", "firstName": "Jane", "lastName": "Doe",
                             "email": "jane@acme.com", "title": "Director", "companyId": "c-1"}],
               "deals": [{"id": "d-1", "name": "Acme Pilot", "stage": "QUALIFIED"}]}
    p = match.build_proposal(EXTRACTED, context, kind="call", occurred_at="", notes=NOTES)
    assert p["companies"][0] == {"ref": "c1", "action": "existing", "id": "c-1", "name": "ACME, Inc."}
    jane = p["contacts"][0]
    assert (jane["action"], jane["id"], jane["values"]) == ("update", "p-1", {"title": "VP Ops"})
    raj = p["contacts"][1]
    assert raj["action"] == "create" and raj["companyRef"] == "c1"
    deal = p["deals"][0]
    assert deal["action"] == "update" and deal["values"]["stage"] == "PROPOSAL"
    assert deal["values"]["amount"] == "12000.00"
    assert p["tasks"][0]["contactRef"] == "p1" and p["tasks"][0]["dueAt"].startswith("2026-12-25")
    assert p["activity"]["type"] == "CALL" and NOTES.strip() in p["activity"]["body"]


def test_a_new_deal_never_starts_closed():
    extracted = {**EXTRACTED, "deals": [{"name": "Acme renewal", "stage": "WON"}]}
    p = match.build_proposal(extracted, {}, kind="meeting", occurred_at="", notes="x")
    assert p["deals"][0]["action"] == "create" and "stage" not in p["deals"][0]["values"]


async def _propose(model, db, user="alice", inv="inv-1"):
    c = ctx(user, inv)
    model.json_reply = EXTRACTED
    prepared = await run_node(wf.prepare, c, None, notes=NOTES, kind="call", occurred_at="")
    extracted = await run_node(wf.extract, c, prepared)
    route, proposal = route_of(await run_node(wf.match, c, extracted))
    assert route == "CHANGES"
    request = paused(await run_node(wf.approve, c, proposal))
    return c, proposal, request


async def test_nothing_is_written_before_approval_then_exactly_the_proposal(db, model):
    c, proposal, request = await _propose(model, db)
    assert "Create company Acme Inc (acme.com)" in request.payload["changes"]
    assert db.rows("Company") == [] and db.rows("Contact") == []     # paused: nothing written
    assert db.rows("WorkflowRun")[0]["status"] == "PROPOSED"

    route, decided = route_of(wf.gate.decide(decision(True)))
    assert route == "APPROVED"
    result = await run_node(wf.apply, c, decided)
    assert result["status"] == "applied"
    acme = db.rows("Company", "alice")[0]
    assert (acme["name"], acme["domain"]) == ("Acme Inc", "acme.com")
    people = {p["firstName"]: p for p in db.rows("Contact", "alice")}
    assert set(people) == {"Jane", "Raj"} and people["Jane"]["companyId"] == acme["id"]
    deal = db.rows("Deal", "alice")[0]
    assert (deal["name"], deal["stage"], deal["amount"], deal["primaryContactId"]) == (
        "Acme pilot", "PROPOSAL", "12000.00", people["Jane"]["id"])
    act = db.rows("Activity", "alice")[0]
    assert act["source"] == "intake" and act["dealId"] == deal["id"] and act["embedding"]
    task = db.rows("Task", "alice")[0]
    assert task["priority"] == "HIGH" and task["contactId"] == people["Jane"]["id"]
    assert db.rows("WorkflowRun")[0]["status"] == "APPLIED"


async def test_a_replayed_apply_writes_nothing_twice(db, model):
    c, _, _ = await _propose(model, db)
    first = await run_node(wf.apply, c, decision(True))
    again = await run_node(wf.apply, c, decision(True))
    assert again["written"] == first["written"]
    assert len(db.rows("Company")) == 1 and len(db.rows("Task")) == 1 and len(db.rows("Activity")) == 1


async def test_reject_writes_nothing_and_records_it(db, model):
    c, _, _ = await _propose(model, db)
    route, decided = route_of(wf.gate.decide(decision(False, "not now")))
    assert route == "REJECTED"
    out = await run_node(wf.rejected, c, decided)
    assert out == {"status": "rejected", "note": "not now", "written": []}
    assert db.rows("Company") == [] and db.rows("WorkflowRun")[0]["status"] == "REJECTED"


def test_only_an_explicit_approve_writes():
    for answer in (None, {}, {"approved": "yes"}, {"approved": 1}, "approve"):
        assert route_of(wf.gate.decide(answer))[0] == "REJECTED"


async def test_notes_with_nothing_in_them_end_without_asking(db, model):
    c = ctx()
    model.json_reply = {"companies": [], "contacts": [], "deals": [], "tasks": [],
                        "activity": {"subject": "x", "summary": ""}}
    prepared = await run_node(wf.prepare, c, None, notes="lovely weather", kind="note", occurred_at="")
    route, out = route_of(await run_node(wf.match, c, await run_node(wf.extract, c, prepared)))
    assert route == "EMPTY"
    assert (await run_node(wf.nothing_found, c, out))["status"] == "nothing_to_add"


async def test_approval_reads_the_proposal_of_the_same_user_only(db, model):
    await _propose(model, db, user="alice", inv="inv-1")
    out = await run_node(wf.apply, ctx("bob", "inv-1"), decision(True))
    assert out["written"] == [] and db.rows("Company") == []      # bob has no such run: nothing applies


async def test_a_task_launch_reads_its_arguments_from_the_json_document(db, model):
    # How the platform delivers a task launched by the agent: one JSON document as
    # node_input, with the model's own casing; state holds only the defaults.
    doc = '{"notes": "Met Jane at Acme", "kind": "MEETING", "occurred_at": "2026-12-20"}'
    out = await run_node(wf.prepare, ctx(), doc)
    assert out["notes"] == "Met Jane at Acme" and out["kind"] == "meeting"
    assert out["occurred_at"].startswith("2026-12-20")


async def test_form_inputs_free_text_and_unknown_kinds(db, model):
    form = await run_node(wf.prepare, ctx(), None, notes="From the form", kind="Call", occurred_at="")
    assert (form["notes"], form["kind"], form["occurred_at"]) == ("From the form", "call", "")
    free = await run_node(wf.prepare, ctx(), "  just some pasted text  ")
    assert free["notes"] == "just some pasted text" and free["kind"] == "meeting"
    odd = await run_node(wf.prepare, ctx(), '{"notes": "x", "kind": "webinar"}')
    assert odd["kind"] == "meeting"


def test_kind_is_not_an_enum_the_platform_would_refuse():
    kind = next(i for i in wf.MANIFEST.inputs if i.name == "kind")
    assert kind.type == "string"


def test_a_deal_named_with_the_company_suffix_is_the_existing_deal():
    # Seen live: the model wrote "Acme Test Co pilot" for the existing "Acme Test pilot".
    context = {"companies": [{"id": "c-1", "name": "Acme Test Co", "domain": "acme-test.example"}],
               "contacts": [], "deals": [{"id": "d-1", "name": "Acme Test pilot", "stage": "LEAD",
                                          "companyId": "c-1"}]}
    extracted = {"companies": [{"name": "Acme Test Co"}],
                 "deals": [{"name": "Acme Test Co pilot", "company": "Acme Test Co",
                            "expected_close_date": "2027-01-31"}]}
    deal = match.build_proposal(extracted, context, kind="meeting", occurred_at="", notes="x")["deals"][0]
    assert (deal["action"], deal["id"]) == ("update", "d-1")


def test_a_partial_deal_name_matches_only_one_deal_of_the_same_company():
    deals = [{"id": "d-1", "name": "Pilot", "stage": "LEAD", "companyId": "c-1"},
             {"id": "d-2", "name": "Globex pilot", "stage": "LEAD", "companyId": "c-2"}]
    context = {"companies": [{"id": "c-1", "name": "Acme"}, {"id": "c-2", "name": "Globex"}],
               "contacts": [], "deals": deals}
    one = {"companies": [{"name": "Acme"}], "deals": [{"name": "Pilot extension", "company": "Acme"}]}
    assert match.build_proposal(one, context, kind="note", occurred_at="", notes="x")["deals"][0]["id"] == "d-1"
    two = {**context, "deals": deals + [{"id": "d-3", "name": "Pilot phase 2", "stage": "LEAD", "companyId": "c-1"}]}
    got = match.build_proposal({"companies": [{"name": "Acme"}],
                                "deals": [{"name": "Pilot", "company": "Acme"}]}, two,
                               kind="note", occurred_at="", notes="x")["deals"][0]
    assert got["id"] == "d-1"                       # exact name still wins outright
    vague = match.build_proposal({"companies": [{"name": "Acme"}],
                                  "deals": [{"name": "Acme pilot phase 2 extension", "company": "Acme"}]},
                                 {**two, "deals": deals + [{"id": "d-4", "name": "Pilot phase", "stage": "LEAD",
                                                            "companyId": "c-1"}]},
                                 kind="note", occurred_at="", notes="x")["deals"][0]
    assert vague["action"] == "create"              # two candidates: never a guess
    other = match.build_proposal({"deals": [{"name": "Pilot extension", "company": "Globex"}]},
                                 context, kind="note", occurred_at="", notes="x")["deals"][0]
    assert other["action"] == "create"              # no existing company named in the notes: no fuzzy match

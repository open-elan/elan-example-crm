"""account-research: resolves the user's own company, researches in parallel, writes after approval."""

from __future__ import annotations

import types

from workflows.account_research import research, workflow as wf
from tests.conftest import ctx
from tests.workflow_harness import decision, paused, route_of, run_node

PROFILE = ({"name": "Acme", "domain": "acme.com", "industry": "Industrial automation",
            "employee_range": "201-500", "city": "Pune", "country": "India",
            "description": "Acme builds control panels."},
           [{"url": "https://acme.com/about", "title": "About Acme"}])
NEWS = ({"news": [{"headline": "Acme opens a second plant", "date": "2026-11-02",
                   "why_it_matters": "capacity"}], "signals": ["expanding"]},
        [{"url": "https://news.example/acme", "title": "Acme expands"},
         {"url": "https://acme.com/about", "title": "About Acme"}])
SYNTH = {"fields": {"industry": "Industrial automation"}, "tags": ["Manufacturing", "mid-market"],
         "talking_points": ["Ask how the new plant changes panel volumes"],
         "summary": "Acme builds control panels and just opened a second plant."}


def test_the_graph_builds():
    c = types.SimpleNamespace(model="gemini-flash-latest", manifest=wf.MANIFEST,
                              state_schema=wf.MANIFEST.state_model)
    assert wf.build(c).name == "account_research"


def test_changes_show_from_and_to_and_add_tags():
    existing = {"industry": "Manufacturing", "city": "Pune", "tags": ["priority"]}
    changes = research.proposed_changes(existing, {"industry": "Industrial automation", "city": "Pune",
                                                   "domain": "WWW.Acme.com"}, ["Priority", "new"])
    assert changes["industry"] == {"from": "Manufacturing", "to": "Industrial automation"}
    assert "city" not in changes and changes["domain"]["to"] == "acme.com"
    assert changes["tags"] == {"from": ["priority"], "to": ["priority", "new"]}


async def _run_to_pause(model, c, query):
    model.search_replies = {"profile": PROFILE, "news": NEWS}
    model.json_reply = SYNTH
    route, resolved = route_of(await run_node(wf.resolve, c, None, company=query))
    assert route == "RESEARCH"
    branch = await run_node(wf.start_research, c, resolved)
    joined = {"profile": await run_node(wf.profile, c, branch),
              "news": await run_node(wf.news, c, branch)}
    proposal = await run_node(wf.synthesize, c, joined)
    return proposal, paused(await run_node(wf.approve, c, proposal))


async def test_researching_an_existing_company_updates_it_after_approval(db, model):
    acme = db.seed("Company", userId="alice", name="Acme", domain="acme.com", city="Pune")
    c = ctx("alice", "res-1")
    proposal, request = await _run_to_pause(model, c, "acme.com")
    assert proposal["companyId"] == acme["id"]
    assert len(proposal["sources"]) == 2                      # de-duplicated across branches
    assert "city" not in proposal["changes"]                  # already right: not proposed
    assert db.t["Company"][acme["id"]].get("industry") is None  # paused: nothing written
    result = await run_node(wf.apply, c, route_of(wf.gate.decide(decision(True)))[1])
    row = db.t["Company"][acme["id"]]
    assert result["status"] == "applied"
    assert (row["industry"], row["employeeRange"], row["tags"]) == (
        "Industrial automation", "201-500", ["manufacturing", "mid-market"])
    assert row["researchedAt"]
    note = db.rows("Activity", "alice")[0]
    assert note["type"] == "NOTE" and note["source"] == "research" and note["companyId"] == acme["id"]
    assert "Talking points" in note["body"] and "https://news.example/acme" in note["body"]


async def test_a_company_not_in_the_crm_is_created_on_approval(db, model):
    c = ctx("alice", "res-2")
    proposal, _ = await _run_to_pause(model, c, "Acme")
    assert proposal["companyId"] is None
    await run_node(wf.apply, c, decision(True))
    assert [r["name"] for r in db.rows("Company", "alice")] == ["Acme"]
    assert db.rows("Company", "alice")[0]["domain"] == "acme.com"


async def test_ambiguous_names_are_not_guessed(db, model):
    db.seed("Company", userId="alice", name="Acme Pune")
    db.seed("Company", userId="alice", name="Acme Delhi")
    route, out = route_of(await run_node(wf.resolve, ctx(), None, company="Acme"))
    assert route == "AMBIGUOUS" and len(out["candidates"]) == 2
    assert (await run_node(wf.ambiguous, ctx(), out))["status"] == "needs_clarification"


async def test_another_users_company_is_never_resolved(db, model):
    db.seed("Company", userId="bob", name="Acme", domain="acme.com")
    route, out = route_of(await run_node(wf.resolve, ctx("alice"), None, company="acme.com"))
    assert route == "RESEARCH" and out["company"] is None


async def test_reject_keeps_the_brief_and_writes_nothing(db, model):
    c = ctx("alice", "res-3")
    await _run_to_pause(model, c, "Acme")
    out = await run_node(wf.rejected, c, decision(False))
    assert out["status"] == "rejected" and out["talkingPoints"]
    assert db.rows("Company") == [] and db.rows("Activity") == []


async def test_a_task_launch_researches_the_company_not_the_json(db, model):
    acme = db.seed("Company", userId="alice", name="Acme", domain="acme.com")
    route, out = route_of(await run_node(wf.resolve, ctx("alice"), '{"company": "acme.com"}'))
    assert route == "RESEARCH" and out["company"]["id"] == acme["id"]


async def test_a_scheduled_refresh_writes_without_asking(db, model, run_source):
    acme = db.seed("Company", userId="alice", name="Acme", domain="acme.com")
    run_source.schedule = {"id": "sch_r", "title": "Monthly Acme research", "target": "account-research"}
    c = ctx("alice", "res-s1")
    model.search_replies = {"profile": PROFILE, "news": NEWS}
    model.json_reply = SYNTH
    _, resolved = route_of(await run_node(wf.resolve, c, None, company="acme.com"))
    branch = await run_node(wf.start_research, c, resolved)
    proposal = await run_node(wf.synthesize, c, {"profile": await run_node(wf.profile, c, branch),
                                                 "news": await run_node(wf.news, c, branch)})
    items = await run_node(wf.approve, c, proposal)
    assert len(items) == 1 and items[0]["decided_by"] == "schedule"
    result = await run_node(wf.apply, c, route_of(wf.gate.decide(items[0]))[1])
    assert result["status"] == "applied" and db.t["Company"][acme["id"]]["researchedAt"]

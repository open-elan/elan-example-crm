"""pipeline-review: flags are code, scores come from the model, writes wait for approval."""

from __future__ import annotations

import ast
import types
from datetime import UTC, datetime, timedelta

from workflows.pipeline_review import rules, workflow as wf
from tests.conftest import ctx
from tests.workflow_harness import decision, paused, route_of, run_node

NOW = datetime(2026, 12, 23, 12, tzinfo=UTC)


def test_the_graph_builds():
    c = types.SimpleNamespace(model="gemini-flash-latest", manifest=wf.MANIFEST,
                              state_schema=wf.MANIFEST.state_model)
    assert wf.build(c).name == "pipeline_review"


def test_flags_are_arithmetic():
    deal = {"id": "d", "name": "Pilot", "stage": "PROPOSAL", "amount": "0", "currency": "USD",
            "expectedCloseDate": "2026-12-01", "createdAt": "2026-10-01T00:00:00+00:00",
            "activities": {"edges": [{"node": {"occurredAt": "2026-12-01T00:00:00+00:00",
                                               "subject": "Demo"}}]},
            "tasks": {"totalCount": 0}}
    f = rules.flag(deal, stale_days=14, today=NOW)
    assert f["daysIdle"] == 22 and f["lastActivity"] == "Demo"
    assert f["flags"] == ["no activity for 22 days", "close date 2026-12-01 has passed",
                          "no open next step", "no amount"]
    fresh = {**deal, "amount": "10", "expectedCloseDate": "2027-02-01", "tasks": {"totalCount": 1},
             "activities": {"edges": [{"node": {"occurredAt": "2026-12-22T00:00:00+00:00"}}]}}
    assert rules.flag(fresh, stale_days=14, today=NOW)["flags"] == []


def _scores(prompt: str):
    deals = ast.literal_eval(prompt.split("Deals:\n", 1)[1])
    return {"deals": [{"id": d["id"], "risk": 80 if d["flags"] else 10, "reason": "quiet" if d["flags"] else "on track",
                       "next_step": f"Call about {d['name']}", "due_in_days": 2} for d in deals]}


async def test_review_proposes_then_saves_only_after_approval(db, model):
    old = (datetime.now(UTC) - timedelta(days=40)).isoformat()
    stale = db.seed("Deal", userId="alice", name="Stale", stage="PROPOSAL", amount="5000",
                    expectedCloseDate="2027-03-01")
    db.seed("Activity", userId="alice", type="CALL", subject="Last call", occurredAt=old,
            dealId=stale["id"])
    healthy = db.seed("Deal", userId="alice", name="Healthy", stage="NEGOTIATION", amount="9000",
                      expectedCloseDate="2027-03-01")
    db.seed("Activity", userId="alice", type="CALL", subject="Yesterday",
            occurredAt=datetime.now(UTC).isoformat(), dealId=healthy["id"])
    db.seed("Task", userId="alice", title="Send contract", dealId=healthy["id"])
    db.seed("Deal", userId="alice", name="Closed", stage="WON")
    db.seed("Deal", userId="bob", name="Bob's", stage="LEAD")
    model.json_reply = _scores

    c = ctx("alice", "rev-1")
    route, loaded = route_of(await run_node(wf.load, c, None, stale_days=14))
    assert route == "DEALS" and {d["name"] for d in loaded["deals"]} == {"Stale", "Healthy"}
    scored = await run_node(wf.score, c, await run_node(wf.flag_deals, c, loaded))
    request = paused(await run_node(wf.approve, c, scored))
    assert request.payload["digest"][0]["deal"] == "Stale"         # riskiest first
    assert db.rows("Task", "alice") and len(db.rows("Task", "alice")) == 1   # nothing new yet
    assert db.t["Deal"][stale["id"]].get("riskScore") is None

    result = await run_node(wf.apply, c, route_of(wf.gate.decide(decision(True)))[1])
    assert result["status"] == "applied" and result["tasksCreated"] == ["Call about Stale"]
    assert db.t["Deal"][stale["id"]]["riskScore"] == 80
    assert db.t["Deal"][healthy["id"]]["riskScore"] == 10
    new = [t for t in db.rows("Task", "alice") if t["source"] == "review"]
    assert len(new) == 1 and new[0]["dealId"] == stale["id"] and new[0]["priority"] == "HIGH"
    again = await run_node(wf.apply, c, decision(True))
    assert again["status"] == "applied" and len(db.rows("Task", "alice")) == 2


async def test_a_model_that_skips_a_deal_does_not_invent_a_score(db, model):
    db.seed("Deal", userId="alice", name="Quiet", stage="LEAD")
    model.json_reply = {"deals": [{"id": "not-a-deal", "risk": 99, "reason": "x", "next_step": "x",
                                   "due_in_days": 1}]}
    c = ctx("alice", "rev-2")
    _, loaded = route_of(await run_node(wf.load, c, None, stale_days=14))
    scored = await run_node(wf.score, c, await run_node(wf.flag_deals, c, loaded))
    assert scored["scores"] == {}
    proposal = wf.digest_of(scored["deals"], scored["scores"])
    assert proposal["riskUpdates"] == [] and proposal["digest"][0]["risk"] is None
    assert proposal["tasks"][0]["title"] == "Follow up on Quiet"   # flags alone still propose a step


async def test_no_open_deals_ends_without_asking(db, model):
    route, out = route_of(await run_node(wf.load, ctx(), None, stale_days=14))
    assert route == "NONE" and (await run_node(wf.no_deals, ctx(), out))["status"] == "no_open_deals"


async def test_reject_keeps_the_digest_and_writes_nothing(db, model):
    d = db.seed("Deal", userId="alice", name="Quiet", stage="LEAD")
    model.json_reply = _scores
    c = ctx("alice", "rev-3")
    _, loaded = route_of(await run_node(wf.load, c, None, stale_days=14))
    paused(await run_node(wf.approve, c, await run_node(
        wf.score, c, await run_node(wf.flag_deals, c, loaded))))
    out = await run_node(wf.rejected, c, decision(False))
    assert out["status"] == "rejected" and out["digest"][0]["deal"] == "Quiet"
    assert db.t["Deal"][d["id"]].get("riskScore") is None and db.rows("Task") == []


async def test_a_task_launch_reads_stale_days_from_the_json_document(db, model):
    db.seed("Deal", userId="alice", name="Quiet", stage="LEAD")
    _, out = route_of(await run_node(wf.load, ctx("alice"), '{"stale_days": 30}'))
    assert out["stale_days"] == 30
    _, bad = route_of(await run_node(wf.load, ctx("alice"), '{"stale_days": "soon"}'))
    assert bad["stale_days"] == 14


async def _scored(db, model, c):
    db.seed("Deal", userId="alice", name="Quiet", stage="LEAD")
    model.json_reply = _scores
    _, loaded = route_of(await run_node(wf.load, c, None, stale_days=14))
    return await run_node(wf.score, c, await run_node(wf.flag_deals, c, loaded))


async def test_a_scheduled_review_was_approved_on_its_card_and_writes(db, model, run_source):
    run_source.schedule = {"id": "sch_1", "title": "Weekly pipeline review",
                           "target": "pipeline-review", "unattended_tools": []}
    c = ctx("alice", "rev-s1")
    items = await run_node(wf.approve, c, await _scored(db, model, c))
    assert len(items) == 1 and items[0]["approved"] is True and items[0]["decided_by"] == "schedule"
    assert "Weekly pipeline review" in items[0]["note"]
    result = await run_node(wf.apply, c, route_of(wf.gate.decide(items[0]))[1])
    assert result["status"] == "applied" and [t["source"] for t in db.rows("Task", "alice")] == ["review"]
    assert db.rows("WorkflowRun", "alice")[0]["status"] == "APPLIED"


async def test_a_session_merely_named_sched_still_asks(db, model, run_source):
    """Only rt-service's run details make a run scheduled; a session id proves nothing."""
    c = ctx("alice", "rev-s2")
    c.session_id = "sched-made-up"
    paused(await run_node(wf.approve, c, await _scored(db, model, c)))
    assert db.rows("Task") == []


async def test_a_schedule_for_another_target_does_not_approve_this_one(db, model, run_source):
    run_source.schedule = {"id": "sch_2", "title": "Research Acme", "target": "account-research"}
    c = ctx("alice", "rev-s3")
    paused(await run_node(wf.approve, c, await _scored(db, model, c)))

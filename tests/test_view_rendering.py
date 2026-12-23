"""Every crm-views view, drawn end to end without a browser or a model:

    the agent's before-tool callback fills the args from the (fake) AgentDB
    → the crm-views tool returns its result
    → the view's own script draws it in Node, against a fake DOM

and each button's sentence is checked: buttons only ever send text to the chat.
Needs `node`; skips without it. FastMCP is stubbed when it is not installed,
since only the tool functions and the view document are used here.
"""

from __future__ import annotations

import ast
import json
import shutil
import subprocess
import sys
import types
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from agents.crm_assistant import callbacks
from tests.conftest import ctx

NODE = shutil.which("node")
pytestmark = pytest.mark.skipif(NODE is None, reason="node is not installed")
ROOT = Path(__file__).resolve().parent.parent
HARNESS = ROOT / "tests" / "view_harness.js"

try:
    import fastmcp  # noqa: F401
    from mcp_servers.crm_views import server
except ImportError:  # the agents' venv: only the tool functions are needed here
    sys.modules["fastmcp"] = types.SimpleNamespace(FastMCP=object)
    try:
        from mcp_servers.crm_views import server
    finally:
        del sys.modules["fastmcp"]   # never leak the stub into tests that need the real one

SCRIPT = server.VIEW_HTML.split("<script>", 1)[1].split("</script>", 1)[0]
U = ctx("alice", "inv-view")


def draw(result: dict) -> dict:
    out = subprocess.run([NODE, str(HARNESS)], input=json.dumps(
        {"mode": result.get("view", ""), "script": SCRIPT, "result": result}),
        capture_output=True, text=True, timeout=30, check=True)
    drawn = json.loads(out.stdout)
    assert drawn["errors"] == [], drawn["errors"]
    assert drawn["messages"][:2] == ["ui/initialize", "ui/notifications/initialized"]
    assert "ui/notifications/size-changed" in drawn["messages"]
    drawn["all"] = " ".join(drawn["text"])
    return drawn


async def through(tool: str, **args) -> dict:
    """What the host would draw for this call: the callback fills, the server returns."""
    refused = await callbacks.before_tool(types.SimpleNamespace(name=tool), args, U)
    assert refused is None, refused
    return getattr(server, tool)(**args)


def test_the_view_document_parses_as_python_literal():
    tree = ast.parse((ROOT / "mcp_servers/crm_views/server.py").read_text())
    assert any(isinstance(n, ast.Assign) and getattr(n.targets[0], "id", "") == "VIEW_HTML" for n in tree.body)


async def _seed(db):
    acme = db.seed("Company", userId="alice", name="Acme", domain="acme.com")
    jane = db.seed("Contact", userId="alice", firstName="Jane", lastName="Doe", companyId=acme["id"])
    pilot = db.seed("Deal", userId="alice", name="Acme pilot", stage="PROPOSAL", amount="5000",
                    currency="USD", companyId=acme["id"], riskScore=80, riskNote="quiet for 3 weeks")
    db.seed("Deal", userId="alice", name="Globex renewal", stage="LEAD", amount="1200", currency="USD")
    db.seed("Deal", userId="alice", name="Won thing", stage="WON", amount="900", currency="USD")
    db.seed("Deal", userId="bob", name="Bob's secret deal", stage="LEAD", amount="99")
    db.seed("Task", userId="alice", title="Send revised quote", dealId=pilot["id"],
            dueAt=(datetime.now(UTC) - timedelta(days=1)).isoformat(), priority="HIGH")
    db.seed("Activity", userId="alice", type="CALL", subject="Pricing call", body="Budget is tight",
            companyId=acme["id"], contactId=jane["id"], dealId=pilot["id"],
            occurredAt=datetime.now(UTC).isoformat())
    db.seed("Product", userId="alice", name="Seat licence", sku="SEAT-1", unitPrice="50", currency="USD")
    return acme, pilot


async def test_overview(db):
    _, pilot = await _seed(db)
    d = draw(await through("show_overview"))
    for text in ("Overview", "open deals", "Acme pilot", "Send revised quote", "Pricing call", "None yet."):
        assert text in d["all"], text
    assert "Bob's secret deal" not in d["all"]
    assert f"Show the deal 'Acme pilot' (id {pilot['id']})" in d["buttons"]
    assert "Review my pipeline" in d["buttons"] and "Show my pipeline" in d["buttons"]
    tiles = d["text"]
    assert tiles[tiles.index("tasks overdue") - 1] == "1"


async def test_review_digest_waiting_then_saved(db):
    _, pilot = await _seed(db)
    assert "No pipeline review yet." in draw(await through("show_review"))["all"]
    digest = [{"id": pilot["id"], "deal": "Acme pilot", "company": "Acme", "stage": "PROPOSAL",
               "amount": "5000", "currency": "USD", "risk": 80, "reason": "quiet for 3 weeks",
               "flags": ["no activity for 22 days"], "nextStep": "Call Jane"},
              {"id": "d-x", "deal": "Globex renewal", "stage": "LEAD", "amount": "1200",
               "currency": "USD", "risk": None, "reason": None, "flags": [], "nextStep": None}]
    tasks = [{"dealId": pilot["id"], "deal": "Acme pilot", "title": "Call Jane",
              "dueAt": "2026-12-26T17:00:00+00:00", "priority": "HIGH"}]
    db.seed("WorkflowRun", userId="alice", workflow="pipeline-review", invocationId="rev-1",
            status="PROPOSED", input={"stale_days": 14}, proposal={"digest": digest, "tasks": tasks})
    d = draw(await through("show_review"))
    for text in ("Pipeline review", "waiting for approval", "stale after 14 days", "quiet for 3 weeks",
                 "no activity for 22 days", "Call Jane", "Proposed follow-ups", "risk 80"):
        assert text in d["all"], text
    assert d["all"].index("Acme pilot") < d["all"].index("Globex renewal")
    assert f"Show the deal 'Acme pilot' (id {pilot['id']})" in d["buttons"]

    db.t["WorkflowRun"][next(iter(db.t["WorkflowRun"]))].update(
        status="APPLIED", result={"status": "applied", "digest": digest, "tasksCreated": ["Call Jane"]})
    saved = draw(await through("show_review", invocation_id="rev-1"))
    assert "approved and saved" in saved["all"] and "created" in saved["text"]


async def test_review_of_another_users_run_is_refused(db):
    db.seed("WorkflowRun", userId="bob", workflow="pipeline-review", invocationId="rev-b",
            status="PROPOSED", proposal={"digest": []})
    out = await callbacks.before_tool(types.SimpleNamespace(name="show_review"),
                                      {"invocation_id": "rev-b"}, U)
    assert "no pipeline-review run rev-b" in out["error"]
    assert "No pipeline review yet." in draw(await through("show_review"))["all"]


async def test_research_brief_for_one_company(db):
    acme, _ = await _seed(db)
    db.seed("WorkflowRun", userId="alice", workflow="account-research", invocationId="res-1",
            status="PROPOSED", proposal={
                "companyId": acme["id"], "name": "Acme", "summary": "Acme builds control panels.",
                "changes": {"industry": {"from": None, "to": "Industrial automation"},
                            "tags": {"from": [], "to": ["manufacturing"]}},
                "talkingPoints": ["Ask about the new plant"],
                "news": [{"headline": "Acme opens a second plant", "date": "2026-11-02"}],
                "sources": [{"url": "https://acme.com/about", "title": "About Acme"}]})
    db.seed("WorkflowRun", userId="alice", workflow="account-research", invocationId="res-2",
            status="APPLIED", proposal={"companyId": "someone-else", "name": "Globex"})
    d = draw(await through("show_research", company_id=acme["id"]))
    for text in ("Acme", "waiting for approval", "Industrial automation", "manufacturing",
                 "Ask about the new plant", "Acme opens a second plant", "https://acme.com/about"):
        assert text in d["all"], text
    assert "Globex" not in d["all"]
    assert f"Show company 'Acme' (id {acme['id']})" in d["buttons"]


async def test_products(db):
    await _seed(db)
    d = draw(await through("show_products"))
    assert "Seat licence" in d["all"] and "SEAT-1" in d["all"]
    assert any(b.startswith("Add 1 × Seat licence (product id ") for b in d["buttons"])
    assert "No products yet." in draw(await through("show_products", search="nothing-like-this"))["all"]


async def test_activity_timeline_and_search(db):
    acme, pilot = await _seed(db)
    d = draw(await through("show_activity"))
    assert "Recent activity" in d["all"] and "Pricing call" in d["all"]
    assert f"Show company 'Acme' (id {acme['id']})" in d["buttons"]
    assert f"Show the deal 'Acme pilot' (id {pilot['id']})" in d["buttons"]
    found = draw(await through("show_activity", query="budget worries"))
    assert "Matches for “budget worries”" in found["all"] and "nearest in meaning" in found["all"]


async def test_the_original_views_still_draw(db):
    acme, pilot = await _seed(db)
    board = draw(await through("show_pipeline"))
    assert "Acme pilot" in board["all"] and "Won thing" not in board["all"]
    assert f"Move deal 'Acme pilot' (id {pilot['id']}) to WON" in board["buttons"]
    assert "Acme pilot" in draw(await through("show_company", company_id=acme["id"]))["all"]
    deal = draw(await through("show_deal", deal_id=pilot["id"]))
    assert "Advance to NEGOTIATION" in deal["all"]
    assert "Send revised quote" in draw(await through("show_tasks", due="overdue"))["all"]


def test_every_view_draws_an_error_instead_of_breaking():
    for mode in server.MODES.values():
        assert "nothing with id x" in draw({"view": mode, "error": "nothing with id x"})["all"]
        draw({"view": mode})   # empty data: no exception

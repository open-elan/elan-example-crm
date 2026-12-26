"""The agent's manifest, tool declarations and view callback."""

from __future__ import annotations

from types import SimpleNamespace

from google.adk.tools import FunctionTool

from agents.crm_assistant import agent, callbacks, companies, deals, products, tasks
from tests.conftest import ctx

U = ctx("alice")
READS = {"find_companies", "get_company", "find_contacts", "get_contact", "list_deals", "get_deal",
         "pipeline_summary", "list_products", "list_activities", "search_activities", "list_tasks",
         "recent_runs", "daily_brief"}


def test_every_tool_declares_cleanly_and_hides_tool_context():
    for fn in agent.TOOLS:
        decl = FunctionTool(fn)._get_declaration()
        assert decl.name == fn.__name__
        props = set((decl.parameters.properties or {}) if decl.parameters else {})
        assert "tool_context" not in props, fn.__name__
        assert decl.description, f"{fn.__name__} needs a docstring"


def test_every_writing_tool_is_a_declared_action_and_every_read_is_not():
    names = {fn.__name__ for fn in agent.TOOLS}
    acting = names - READS
    assert acting == set(agent.WRITES) | set(agent.DELETES)
    assert set(agent.MANIFEST.actions) == acting | set(agent.LAUNCHES)
    assert not READS & set(agent.MANIFEST.actions)


def test_deletes_always_ask_and_writes_may_run_unattended():
    assert agent.MANIFEST.default_tier == "t2"
    for name, policy in agent.MANIFEST.actions.items():
        expected = "t1" if name.startswith("delete_") else "t2"
        assert (policy.tier, policy.ceiling) == (expected, expected), name


def test_workflow_and_view_bindings():
    bindings = {(b.kind, b.ref) for b in agent.MANIFEST.tools}
    assert ("mcp", "views") in bindings
    assert {("workflow", w) for w in agent.WORKFLOWS} <= bindings
    views = next(b for b in agent.MANIFEST.tools if b.kind == "mcp")
    assert views.server == "crm-views" and set(views.tool_filter) == set(callbacks.VIEW_TOOLS)


def test_instruction_carries_todays_date():
    text = agent.instruction(None)
    assert "today is " in text and "{today}" not in text and "{{" not in text


def test_scheduling_runs_only_what_may_run_unattended():
    policy = agent.MANIFEST.scheduling
    assert policy is not None and policy.self_instructions and policy.recurring
    assert set(policy.workflows) <= set(agent.WORKFLOWS)
    assert "notes-intake" not in policy.workflows
    for name in policy.unattended_tools:
        action = agent.MANIFEST.actions[name]
        assert (action.tier, action.ceiling) == ("t1", "t1"), name
        assert not name.startswith("delete_"), name


def tool(name: str) -> SimpleNamespace:
    return SimpleNamespace(name=name)


async def test_views_are_filled_from_agentdb_not_the_model(db):
    acme = (await companies.save_company(name="Acme", tool_context=U))["created"]
    deal = (await deals.save_deal(name="Pilot", company_id=acme["id"], stage="PROPOSAL",
                                  tool_context=U))["created"]
    won = (await deals.save_deal(name="Old", tool_context=U))["created"]
    await deals.move_deal_stage(won["id"], "WON", tool_context=U)
    seat = (await products.save_product(name="Seat", unit_price="50", tool_context=U))["created"]
    await products.add_line_item(deal["id"], seat["id"], quantity=3, tool_context=U)
    await tasks.save_task(title="Send quote", deal_id=deal["id"], tool_context=U)

    args = {"deals": [{"name": "INVENTED"}]}
    assert await callbacks.before_tool(tool("show_pipeline"), args, U) is None
    assert [d["name"] for d in args["deals"]] == ["Pilot"]      # model's rows replaced; WON hidden
    args = {"include_closed": True}
    await callbacks.before_tool(tool("show_pipeline"), args, U)
    assert {d["name"] for d in args["deals"]} == {"Pilot", "Old"} and "WON" in args["stages"]

    args = {"deal_id": deal["id"]}
    await callbacks.before_tool(tool("show_deal"), args, U)
    assert args["deal"]["lineItems"][0]["lineTotal"] == "150.00"
    assert args["deal"]["tasks"][0]["title"] == "Send quote"

    args = {"company_id": acme["id"]}
    await callbacks.before_tool(tool("show_company"), args, U)
    assert args["company"]["deals"][0]["name"] == "Pilot"

    args = {"due": ""}
    await callbacks.before_tool(tool("show_tasks"), args, U)
    assert [t["title"] for t in args["tasks"]] == ["Send quote"] and args["now"]


async def test_a_view_of_someone_elses_record_is_refused(db):
    bobs = db.seed("Company", userId="bob", name="Bob Co")
    out = await callbacks.before_tool(tool("show_company"), {"company_id": bobs["id"]}, U)
    assert "nothing with id" in out["error"]
    assert "required" in (await callbacks.before_tool(tool("show_deal"), {}, U))["error"]


async def test_other_tools_pass_through_the_callback(db):
    assert await callbacks.before_tool(tool("find_companies"), {}, U) is None

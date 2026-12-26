"""The eval suite names only tools and arguments that exist, and simulates every tool that acts.

`elan eval validate` checks the files' schema and metrics. It cannot know that a
rubric saying "calls save_tsk" names nothing, and such a rubric is judged anyway,
against a tool the agent does not have. This test reads every rubric and
refuses an identifier (snake_case or a known tool name) that is not a real tool,
a real argument or a value one of them takes.
"""

from __future__ import annotations

import ast
import inspect
import json
import re
from pathlib import Path

from google.adk.tools import FunctionTool

from agents.crm_assistant import agent, callbacks
from workflows.account_research import workflow as research
from workflows.notes_intake import workflow as intake
from workflows.pipeline_review import workflow as review

SUITE = Path(__file__).resolve().parent.parent / "evals" / "crm_assistant"
SERVER = Path(__file__).resolve().parent.parent / "mcp_servers" / "crm_views" / "server.py"


def _view_params() -> dict[str, set[str]]:
    """Each view tool's parameters, read from the server without importing FastMCP."""
    tree = ast.parse(SERVER.read_text())
    return {f.name: {a.arg for a in f.args.args} for f in tree.body
            if isinstance(f, ast.FunctionDef) and f.name in callbacks.VIEW_TOOLS}


TOOLS = {fn.__name__: set(inspect.signature(fn).parameters) - {"tool_context"} for fn in agent.TOOLS}
TOOLS |= _view_params()
TOOLS |= {wf.MANIFEST.slug.replace("-", "_"): {i.name for i in wf.MANIFEST.inputs}
          for wf in (intake, research, review)}


def _platform_tools() -> dict[str, set[str]]:
    """The tools the platform adds for MANIFEST.scheduling, read from the runtime
    itself (with no workflows listed, so nothing needs the registry)."""
    from agentkit_runtime.scheduling import scheduling_tools  # noqa: PLC0415

    bare = agent.MANIFEST.model_copy(update={"scheduling": agent.MANIFEST.scheduling.model_copy(
        update={"workflows": []})})
    return {t.name: set(inspect.signature(t.func).parameters) - {"tool_context"}
            for t in scheduling_tools(bare)}


PLATFORM = _platform_tools()
TOOLS |= PLATFORM
ARGS = set().union(*TOOLS.values())
WORDS = re.compile(r"\b[a-z]+(?:_[a-z]+)+\b")


def _sets():
    return {p.name: json.loads(p.read_text()) for p in sorted(SUITE.glob("*.evalset.json"))}


def _rubrics(case):
    yield from case.get("rubrics") or []
    for turn in case.get("conversation") or []:
        yield from turn.get("rubrics") or []


def test_every_rubric_names_real_tools_and_arguments():
    unknown = {}
    for name, evalset in _sets().items():
        for case in evalset["eval_cases"]:
            for r in _rubrics(case):
                for word in WORDS.findall(r["rubric_content"]["text_property"]):
                    if word not in TOOLS and word not in ARGS:
                        unknown.setdefault(f"{name}:{case['eval_id']}", set()).add(word)
    assert unknown == {}


def test_every_case_is_judged_and_every_id_is_unique():
    seen = set()
    for name, evalset in _sets().items():
        for case in evalset["eval_cases"]:
            assert case["eval_id"] not in seen, case["eval_id"]
            seen.add(case["eval_id"])
            assert list(_rubrics(case)), f"{name}:{case['eval_id']} has no rubric"
            for turn in case["conversation"]:
                assert "final_response" not in turn, "never write an expected reply by guessing"
    assert len(seen) >= 25


def test_every_tool_that_acts_is_simulated_and_answers_like_the_platform():
    env = json.loads((SUITE / "environment.json").read_text())
    simulated = {c["tool_name"]: c for c in env["tool_simulation_configs"]}
    assert set(agent.MANIFEST.actions) <= set(simulated)
    for launch in agent.LAUNCHES:
        answer = simulated[launch]["injection_configs"][0]["injected_response"]
        assert answer["status"] == "task_running" and answer["task"]["workflow"] == launch.replace("_", "-")


def test_the_simulated_tools_are_real_tools():
    env = json.loads((SUITE / "environment.json").read_text())
    assert {c["tool_name"] for c in env["tool_simulation_configs"]} <= set(TOOLS)


def test_judges_are_models_the_agent_may_use():
    config = json.loads((SUITE / "test_config.json").read_text())
    allowed = set(re.findall(r"models:\s*\[([^\]]*)\]", (SUITE.parent.parent / "elan.yaml").read_text())[0]
                  .replace(" ", "").split(","))
    for criterion in config["criteria"].values():
        assert criterion["judge_model_options"]["judge_model"] in allowed


def test_the_scheduling_tools_are_the_ones_the_rubrics_name():
    assert set(PLATFORM) == {"schedule_task", "list_scheduled_tasks", "cancel_scheduled_task"}
    assert {"workflow", "instruction", "inputs", "every", "time", "days", "day_of_month",
            "in_days", "until"} <= PLATFORM["schedule_task"]
    assert {"schedule_id"} <= PLATFORM["cancel_scheduled_task"]


def test_tool_declarations_still_match_what_the_rubrics_assume():
    # The rubrics assume these exact argument names; a rename must update the suite.
    assert {"due_at", "title"} <= TOOLS["save_task"]
    assert {"include_closed"} <= TOOLS["show_pipeline"] and {"due"} <= TOOLS["show_tasks"]
    assert {"notes", "kind"} <= TOOLS["notes_intake"] and {"stale_days"} <= TOOLS["pipeline_review"]
    assert {"company"} <= TOOLS["account_research"] and {"query"} <= TOOLS["show_activity"]
    for fn in agent.TOOLS:   # and the model sees them under those names (a tool may take none)
        decl = FunctionTool(fn)._get_declaration()
        props = set((decl.parameters.properties or {}) if decl.parameters else {})
        assert props <= TOOLS[fn.__name__], fn.__name__

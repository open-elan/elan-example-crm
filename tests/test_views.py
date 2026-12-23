"""crm-views: the tools the agent binds exist, carry a view, and take the args its callback fills.

The MCP image has FastMCP 4, which ADK's environment cannot install beside it,
so this file skips in the agents' venv. Run it with the servers' dependencies:

    uv run --with 'fastmcp>=4,<5' --with pytest --with pytest-asyncio \
        python -m pytest -q -p no:cacheprovider tests/test_views.py
"""

from __future__ import annotations

import ast
import inspect
from pathlib import Path

import pytest

fastmcp = pytest.importorskip("fastmcp.server")

from mcp_servers.crm_views import server  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
FILLED = {"show_pipeline": {"deals", "stages"}, "show_company": {"company"},
          "show_contact": {"contact"}, "show_deal": {"deal"}, "show_tasks": {"tasks", "now"},
          "show_review": {"run"}, "show_research": {"run"}, "show_products": {"products"},
          "show_activity": {"activities"}, "show_overview": {"overview"}}


def _agent_view_tools() -> list[str]:
    """VIEW_TOOLS from the agent's callbacks, read without importing ADK."""
    tree = ast.parse((ROOT / "agents/crm_assistant/callbacks.py").read_text())
    consts = {t.id: n.value.value for n in tree.body if isinstance(n, ast.Assign)
              for t in n.targets if isinstance(t, ast.Name) and isinstance(n.value, ast.Constant)}
    for n in tree.body:
        if isinstance(n, ast.Assign) and getattr(n.targets[0], "id", "") == "VIEW_TOOLS":
            return [consts[e.id] for e in n.value.elts]
    raise AssertionError("VIEW_TOOLS not found")


async def test_every_bound_view_tool_exists_and_points_at_a_view():
    srv = server.build()
    tools = {t.name: t for t in await srv.list_tools()}
    assert set(_agent_view_tools()) == set(tools) == set(FILLED)
    resources = {str(r.uri): r for r in await srv.list_resources()}
    for name, tool in tools.items():
        uri = (tool.meta or {})["ui"]["resourceUri"]
        assert uri in resources and uri.endswith("-v2")
        assert resources[uri].mime_type == server.VIEW_MIME


def test_the_filled_args_exist_and_default_to_empty():
    for name, filled in FILLED.items():
        params = inspect.signature(getattr(server, name)).parameters
        for arg in filled:
            assert arg in params and not params[arg].default, f"{name}.{arg}"


def test_each_view_document_is_self_contained_and_speaks_the_protocol():
    for mode in server.MODES.values():
        html = server.view_html(mode)
        assert "__MODE__" not in html and f'"{mode}"' in html
        for needed in ("ui/initialize", "ui/notifications/initialized",
                       "ui/notifications/size-changed", "ui/message"):
            assert needed in html
        for banned in ("innerHTML", "outerHTML", "insertAdjacentHTML", "<script src", "http://",
                       "https://"):
            assert banned not in html, banned


def test_views_cap_what_they_draw():
    rows = [{"id": str(i)} for i in range(server.MAX_DEALS + 5)]
    assert len(server.show_pipeline(deals=rows)["deals"]) == server.MAX_DEALS
    assert len(server.show_tasks(tasks=rows)["tasks"]) == server.MAX_TASKS


def test_the_manifest_matches_the_contract():
    import yaml  # noqa: PLC0415  (PyYAML ships with fastmcp's dependencies)

    contract = yaml.safe_load((ROOT / "elan.yaml").read_text())
    blob = repr(contract)
    assert server.MANIFEST["slug"] == "crm-views" and "crm-views" in blob
    assert server.MANIFEST["auth"] == "platform"

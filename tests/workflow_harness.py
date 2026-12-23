"""Walk a workflow's nodes the way its graph does, without ADK's runner.

Each node function is called directly with a stand-in Context. Routing nodes
return an Event; its `route` picks the next node and its `output` is the next
node's input. An `approve` node is an async generator that yields RequestInput;
the harness collects it, then hands the next node the decision the platform
would pass on resume ({"approved": ..., "note": ..., "decided_by": ...}).
"""

from __future__ import annotations

import inspect
from typing import Any

from google.adk.events.event import Event
from google.adk.events.request_input import RequestInput


async def run_node(fn, ctx: Any, node_input: Any, **state: Any) -> Any:
    params = inspect.signature(fn).parameters
    kwargs: dict[str, Any] = {}
    if "ctx" in params:
        kwargs["ctx"] = ctx
    if "node_input" in params:
        kwargs["node_input"] = node_input
    for name, value in state.items():
        if name in params:
            kwargs[name] = value
    result = fn(**kwargs)
    if inspect.isasyncgen(result):
        return [item async for item in result]
    if inspect.isawaitable(result):
        return await result
    return result


def route_of(event: Any) -> tuple[str | None, Any]:
    if isinstance(event, Event):
        return (event.actions.route[0] if getattr(event.actions, "route", None) else
                (event.route[0] if getattr(event, "route", None) else None)), event.output
    return None, event


def paused(items: list[Any]) -> RequestInput:
    requests = [i for i in items if isinstance(i, RequestInput)]
    assert len(requests) == 1, items
    return requests[0]


def decision(approved: bool, note: str = "") -> dict[str, Any]:
    return {"approved": approved, "note": note, "decided_by": "alice"}

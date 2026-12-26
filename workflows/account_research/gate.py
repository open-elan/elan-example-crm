# COPIED from shared/gate.py by scripts/sync_shared.py. Edit that file, not this one.
"""The human approval step every CRM workflow takes before it writes.

    ... -> approve (records the proposal in AgentDB, shows the card, PAUSES)
        -> decide  (code, not a model: only an explicit approve writes)
        -> {APPROVED: apply, DEFAULT_ROUTE: rejected}

The paused node's output on resume is the decision the platform passes through
verbatim: {"approved": bool, "note": str, "decided_by": user id}. A rejection
still resumes the run, which records REJECTED and ends cleanly.

The proposal lives in AgentDB (WorkflowRun.proposal), not in session state, so
the apply step reads exactly what the person approved, and a replayed apply
finds the run already APPLIED and writes nothing twice.

A SCHEDULED RUN WAS APPROVED WHEN ITS SCHEDULE WAS. Elan Agent Tasks shows the
user a card for every schedule; their yes is the approval for each of its runs,
since nobody is present to answer a pause (one left 24 hours fails). So an
approve node asks `scheduled(workflow)` first and, when the platform says this
run is an occurrence of a schedule for this workflow, yields
`schedule_decision(...)` instead of a RequestInput. "Scheduled" comes only from
the run details rt-service hands the pod with the run's claim — never from the
session id, which any client can name `sched-…`.

ONE SOURCE, THREE COPIES: edit shared/gate.py, then `python scripts/sync_shared.py`.
"""

from typing import Any

APPROVED = "APPROVED"
REJECTED = "REJECTED"


def request_approval(*, title: str, body: str, fields: list[tuple[str, str]],
                     payload: dict[str, Any] | None = None) -> Any:
    """Show the Approve / Reject card and return the RequestInput to yield."""
    from agentkit_core.surface import SurfaceField, emit_surface, surface_for_approval  # noqa: PLC0415
    from google.adk.events.request_input import RequestInput  # noqa: PLC0415

    try:
        emit_surface(surface_for_approval(
            title=title, body=body,
            fields=[SurfaceField(label=label, value=value) for label, value in fields]))
    except Exception:  # noqa: BLE001  (no runtime around it, e.g. a local run)
        pass
    return RequestInput(message=f"{body} Approve to write these changes.", payload=payload or {})


async def scheduled(workflow: str) -> dict[str, Any] | None:
    """The schedule that started this run, when the platform says one did and
    it targets `workflow`; else None. Never raises: no runtime (a test, a local
    run) or no reachable rt-service means "not scheduled", so the run asks."""
    try:
        from agentkit_core.context import current_security  # noqa: PLC0415
    except ImportError:
        return None
    source = current_security()
    if not hasattr(source, "run_details"):
        return None
    try:
        schedule = (await source.run_details()).get("schedule")
    except Exception:  # noqa: BLE001
        return None
    if not isinstance(schedule, dict) or not schedule:
        return None
    target = schedule.get("target") or schedule.get("target_slug")
    if target and target != workflow:
        return None
    return schedule


def schedule_decision(schedule: dict[str, Any]) -> dict[str, Any]:
    """The decision a scheduled run takes in place of a person's, shaped as one."""
    title = str(schedule.get("title") or "").strip()
    return {"approved": True, "decided_by": "schedule",
            "note": (f"approved when the scheduled task \"{title}\" was created" if title
                     else "approved when the scheduled task was created")}


def decision(node_input: Any) -> str:
    """APPROVED only for an explicit {"approved": true}; anything else rejects."""
    if isinstance(node_input, dict) and node_input.get("approved") is True:
        return APPROVED
    return REJECTED


def decide(node_input: Any) -> Any:
    """Route on the person's decision. Deliberately code: an approval is authority."""
    from google.adk.events.event import Event  # noqa: PLC0415

    return Event(route=[decision(node_input)], output=node_input)

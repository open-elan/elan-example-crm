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


def decision(node_input: Any) -> str:
    """APPROVED only for an explicit {"approved": true}; anything else rejects."""
    if isinstance(node_input, dict) and node_input.get("approved") is True:
        return APPROVED
    return REJECTED


def decide(node_input: Any) -> Any:
    """Route on the person's decision. Deliberately code: an approval is authority."""
    from google.adk.events.event import Event  # noqa: PLC0415

    return Event(route=[decision(node_input)], output=node_input)

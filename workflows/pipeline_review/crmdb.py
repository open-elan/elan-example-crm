# COPIED from shared/crmdb.py by scripts/sync_shared.py. Edit that file, not this one.
"""The project's AgentDB, as the CRM's tools and workflow nodes use it.

ONE SOURCE, FOUR COPIES. A target may import only from its own directory (the
image copies agents/ and workflows/ and nothing else), so this file lives in
shared/ and is copied verbatim into each target. EDIT shared/crmdb.py, then run
`python scripts/sync_shared.py`; tests/test_shared_copies.py fails if a copy drifts.

EVERY CALL IS SCOPED TO ONE END USER. `user_of(ctx)` reads the session's user id
from a ToolContext or a workflow node's Context (they are the same class), and
every operation in agentdb/operations/ filters on it. No tool takes a user id
from the model, and no workflow takes one as a launch input.

No `from __future__ import annotations`: ADK reads tool signatures at runtime,
and tools import helpers from here.
"""

import functools
import json
import logging
import os
from collections.abc import Awaitable, Callable, Iterable
from datetime import UTC, datetime
from typing import Any

logger = logging.getLogger(__name__)

EMBED_MODEL = "gemini-embedding-001"
EMBED_DIMS = 768

_db: Any = None
_embedder: Callable[[str, bool], Awaitable[list[float] | None]] | None = None


class CrmError(Exception):
    """A refusal or failure the tool reports to the model as {"error": ...}."""


# ── the client ──────────────────────────────────────────────────────────────

def client() -> Any:
    """The generated AgentDB client, created on first use rather than at
    import: a missing setting is an error on the call, not a pod that never starts."""
    global _db
    if _db is None:
        from agentdb_client import AgentDB  # noqa: PLC0415  (installed into the image)

        _db = AgentDB()
    return _db


def use(db: Any) -> None:
    """Replace the client (tests)."""
    global _db
    _db = db


async def call(operation: str, **variables: Any) -> dict[str, Any]:
    """Run one registered operation by its generated method name and return
    the GraphQL-shaped answer (camelCase keys), whatever the client returned."""
    try:
        result = await getattr(client(), operation)(**variables)
    except CrmError:
        raise
    except Exception as error:  # AgentDBError, a network failure, a waking database
        raise CrmError(f"the CRM database refused {operation}: {error}") from error
    if hasattr(result, "model_dump"):
        return result.model_dump(mode="json", by_alias=True)
    return result or {}


def reported(fn: Callable[..., Awaitable[dict[str, Any]]]) -> Callable[..., Awaitable[dict[str, Any]]]:
    """Wrap a tool so a CrmError becomes {"error": ...} for the model instead of
    an exception. functools.wraps keeps the name, docstring and signature ADK reads."""
    @functools.wraps(fn)
    async def wrapper(*args: Any, **kwargs: Any) -> dict[str, Any]:
        try:
            return await fn(*args, **kwargs)
        except CrmError as error:
            return {"error": str(error)}
    return wrapper


def user_of(ctx: Any) -> str:
    """The session's end user. Refuses rather than guessing when there is none."""
    user = getattr(ctx, "user_id", None) or ""
    if not user:
        raise CrmError("there is no signed-in user on this session, so no CRM data can be read")
    return user


# ── shapes ──────────────────────────────────────────────────────────────────

def nodes(data: dict[str, Any] | None, key: str) -> list[dict[str, Any]]:
    """The nodes of a connection: data[key].edges[].node."""
    connection = (data or {}).get(key) or {}
    return [e["node"] for e in connection.get("edges") or [] if e.get("node")]


def first_node(data: dict[str, Any] | None, key: str) -> dict[str, Any] | None:
    found = nodes(data, key)
    return found[0] if found else None


def records(data: dict[str, Any] | None, key: str) -> list[dict[str, Any]]:
    """The records a mutation returned: data[key].records."""
    return list(((data or {}).get(key) or {}).get("records") or [])


def total(data: dict[str, Any] | None, key: str) -> int | None:
    return ((data or {}).get(key) or {}).get("totalCount")


def flatten(node: dict[str, Any]) -> dict[str, Any]:
    """Replace every nested connection ({edges: [{node}]}) with a plain list."""
    out: dict[str, Any] = {}
    for k, v in node.items():
        if isinstance(v, dict) and "edges" in v:
            out[k] = [flatten(e["node"]) for e in v.get("edges") or [] if e.get("node")]
            if v.get("totalCount") is not None:
                out[f"{k}Count"] = v["totalCount"]
        else:
            out[k] = v
    return out


def clean(values: dict[str, Any]) -> dict[str, Any]:
    """Drop the arguments the model left empty, so an update changes only what was asked."""
    return {k: v for k, v in values.items() if v is not None and v != "" and v != []}


def now() -> str:
    return datetime.now(UTC).isoformat()


def like(term: str) -> str:
    """An ilike pattern matching `term` anywhere, with its own % and _ taken literally."""
    term = (term or "").strip()
    if not term:
        return "%"
    escaped = term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


def domain_of(value: str | None) -> str | None:
    """acme.com from 'https://www.Acme.com/about', or None."""
    if not value:
        return None
    v = value.strip().lower()
    for prefix in ("https://", "http://"):
        if v.startswith(prefix):
            v = v[len(prefix):]
    v = v.split("/")[0].split("?")[0]
    if v.startswith("www."):
        v = v[4:]
    return v or None


def tags_of(tags: Iterable[str] | None) -> list[str] | None:
    """Lower-case, trimmed, de-duplicated tags; None when there are none."""
    if not tags:
        return None
    out: list[str] = []
    for t in tags:
        t = (t or "").strip().lower()
        if t and t not in out:
            out.append(t)
    return out or None


# ── the guard on links between records ──────────────────────────────────────

async def owned(user: str, *, company_ids: Iterable[str | None] = (),
                contact_ids: Iterable[str | None] = (), deal_ids: Iterable[str | None] = (),
                product_ids: Iterable[str | None] = ()) -> dict[str, dict[str, Any]]:
    """Check that every id belongs to `user` before a write links to it.

    Raises CrmError naming the first id that does not, so a hallucinated or
    foreign id is refused rather than linked. Returns what was found, by kind
    and id ({"deals": {id: {id, currency}}, "products": {id: {id, unitPrice,
    currency}}, ...}), because adding a line item needs the prices.
    """
    wanted = {
        "companyCollection": sorted({i for i in company_ids if i}),
        "contactCollection": sorted({i for i in contact_ids if i}),
        "dealCollection": sorted({i for i in deal_ids if i}),
        "productCollection": sorted({i for i in product_ids if i}),
    }
    if not any(wanted.values()):
        return {"companies": {}, "contacts": {}, "deals": {}, "products": {}}
    data = await call("owned_ids", user_id=user, company_ids=wanted["companyCollection"],
                      contact_ids=wanted["contactCollection"], deal_ids=wanted["dealCollection"],
                      product_ids=wanted["productCollection"])
    labels = {"companyCollection": "company", "contactCollection": "contact",
              "dealCollection": "deal", "productCollection": "product"}
    for key, ids in wanted.items():
        found = {n["id"] for n in nodes(data, key)}
        for i in ids:
            if i not in found:
                raise CrmError(f"no {labels[key]} with id {i} in this CRM; look it up first")
    return {plural: {n["id"]: n for n in nodes(data, key)}
            for key, plural in (("companyCollection", "companies"), ("contactCollection", "contacts"),
                                ("dealCollection", "deals"), ("productCollection", "products"))}


# ── embeddings, for semantic search over activities ─────────────────────────

def set_embedder(fn: Callable[[str, bool], Awaitable[list[float] | None]] | None) -> None:
    """Replace the embedding call (tests)."""
    global _embedder
    _embedder = fn


async def embed(text: str, *, query: bool = False) -> list[float] | None:
    """gemini-embedding-001 at 768 dimensions, or None when it fails.

    A failed embedding must never lose the activity it belongs to, so this
    never raises: the row is saved without one and semantic search skips it.
    """
    text = (text or "").strip()
    if not text:
        return None
    if _embedder is not None:
        return await _embedder(text, query)
    try:
        from google import genai  # noqa: PLC0415
        from google.genai import types  # noqa: PLC0415

        api = genai.Client(api_key=os.environ.get("GOOGLE_API_KEY"))
        result = await api.aio.models.embed_content(
            model=EMBED_MODEL, contents=text[:8000],
            config=types.EmbedContentConfig(
                task_type="RETRIEVAL_QUERY" if query else "RETRIEVAL_DOCUMENT",
                output_dimensionality=EMBED_DIMS))
        values = list(result.embeddings[0].values or [])
        return values if len(values) == EMBED_DIMS else None
    except Exception:  # noqa: BLE001
        logger.warning("embedding failed; saving without one", exc_info=True)
        return None


# ── activities, written by the agent and by the workflows ───────────────────

ACTIVITY_TYPES = ("NOTE", "CALL", "EMAIL", "MEETING")


def when(value: str | None) -> str:
    """An ISO 8601 instant (UTC when no zone is given); now when empty."""
    if not value:
        return now()
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError as error:
        raise CrmError(f"{value!r} is not a time; use ISO 8601, e.g. 2026-12-23T15:00:00Z") from error
    return (parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)).isoformat()


async def write_activity(user: str, *, type: str, subject: str, body: str = "",
                         company_id: str = "", contact_id: str = "", deal_id: str = "",
                         occurred_at: str = "", source: str = "manual") -> dict[str, Any]:
    """Check, embed and insert one activity; a call, email or meeting also
    sets its contact's lastContactedAt. Returns the row plus `searchable`."""
    kind = (type or "").strip().upper()
    if kind not in ACTIVITY_TYPES:
        raise CrmError(f"type must be one of {', '.join(ACTIVITY_TYPES)}")
    if not (subject or "").strip():
        raise CrmError("an activity needs a subject")
    await owned(user, company_ids=[company_id], contact_ids=[contact_id], deal_ids=[deal_id])
    at = when(occurred_at)
    vector = await embed(f"{subject.strip()}\n{(body or '').strip()}")
    row = clean({"userId": user, "type": kind, "subject": subject.strip(),
                 "body": (body or "").strip(), "occurredAt": at, "source": source,
                 "companyId": company_id, "contactId": contact_id, "dealId": deal_id,
                 "embedding": vector})
    created = records(await call("add_activities", objects=[row]), "insertIntoActivityCollection")
    if contact_id and kind != "NOTE":
        await call("update_contact", user_id=user, id=contact_id,
                   set={"lastContactedAt": at, "updatedAt": now()})
    return {**(created[0] if created else row), "searchable": vector is not None}



# ── workflow launch inputs ──

def launch_inputs(node_input: Any, **from_state: Any) -> tuple[dict[str, Any], str]:
    """A workflow's declared inputs, however it was launched.

    Launched as a task by the agent, the arguments arrive as ONE JSON document in
    the first node's node_input. Launched from the console form, they are in
    session state, which the node receives as keyword arguments (`from_state`,
    with their defaults). The document wins for any key it carries. The second
    value is free text sent instead of either, or "".
    """
    doc: Any = node_input
    if isinstance(node_input, str):
        try:
            doc = json.loads(node_input)
        except ValueError:
            doc = None
    if isinstance(doc, dict):
        return {k: doc.get(k, v) if doc.get(k) not in (None, "") else v
                for k, v in from_state.items()}, ""
    text = node_input.strip() if isinstance(node_input, str) else ""
    return dict(from_state), text

# ── workflow runs: the record of each run, and the guard against applying twice ──

async def run_of(user: str, invocation_id: str) -> dict[str, Any] | None:
    data = await call("run_by_invocation", user_id=user, invocation_id=invocation_id)
    return first_node(data, "workflowRunCollection")


async def start_run(user: str, workflow: str, invocation_id: str, *, status: str,
                    input: dict | None = None, proposal: dict | None = None) -> None:
    """Record a run once. A replayed node finds it already there and moves on."""
    if await run_of(user, invocation_id):
        await call("update_run", user_id=user, invocation_id=invocation_id,
                   set=clean({"status": status, "proposal": proposal, "updatedAt": now()}))
        return
    await call("start_run", objects=[clean({
        "userId": user, "workflow": workflow, "invocationId": invocation_id,
        "status": status, "input": input, "proposal": proposal})])


async def finish_run(user: str, invocation_id: str, *, status: str,
                     result: dict | None = None) -> None:
    await call("update_run", user_id=user, invocation_id=invocation_id,
               set=clean({"status": status, "result": result, "updatedAt": now()}))


async def already_applied(user: str, invocation_id: str) -> dict[str, Any] | None:
    """The stored result if this run already wrote its changes, else None."""
    run = await run_of(user, invocation_id)
    if run and run.get("status") == "APPLIED":
        return run.get("result") or {}
    return None

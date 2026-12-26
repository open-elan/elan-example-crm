"""Shared fixtures. Nothing here reaches AgentDB, a network or a model.

Each target carries its OWN copy of crmdb.py and llm.py (a target may import only
from its own directory), so every copy is pointed at the same fake here.
"""

from __future__ import annotations

import importlib
import os
import re
from types import SimpleNamespace
from typing import Any

import pytest

from tests.fakes import FakeAgentDB

os.environ.setdefault("AGENTKIT_ENV", "local")
os.environ.setdefault("GOOGLE_API_KEY", "test-not-used")

CRMDB_COPIES = ["agents.crm_assistant.crmdb", "workflows.notes_intake.crmdb",
                "workflows.pipeline_review.crmdb", "workflows.account_research.crmdb"]
LLM_COPIES = ["workflows.notes_intake.llm", "workflows.pipeline_review.llm",
              "workflows.account_research.llm"]

#: A toy "meaning" space for the fake embedder: words in one group land on one axis,
#: so "budget worries" is near "pricing is a concern" and far from "weather".
CONCEPTS = [
    {"budget", "pricing", "price", "cost", "costs", "expensive", "discount", "money", "spend"},
    {"security", "compliance", "audit", "soc", "gdpr", "risk"},
    {"timeline", "deadline", "launch", "date", "schedule", "quarter"},
    {"competitor", "competition", "alternative", "rival"},
    {"weather", "holiday", "lunch", "football"},
]


async def fake_embed(text: str, query: bool) -> list[float]:
    words = set(re.findall(r"[a-z]+", text.lower()))
    vector = [float(len(words & group)) for group in CONCEPTS] + [0.01]
    return vector + [0.0] * (768 - len(vector))


def ctx(user: str = "alice", invocation_id: str = "inv-1") -> SimpleNamespace:
    """A ToolContext / workflow node Context stand-in: the session's user and run."""
    return SimpleNamespace(user_id=user, invocation_id=invocation_id, state={})


@pytest.fixture
def make_ctx():
    return ctx


@pytest.fixture(autouse=True)
def db() -> Any:
    """Every test gets an empty in-memory AgentDB and the toy embedder, in every copy."""
    fake = FakeAgentDB()
    modules = [importlib.import_module(name) for name in CRMDB_COPIES]
    for m in modules:
        m.use(fake)
        m.set_embedder(fake_embed)
    yield fake
    for m in modules:
        m.use(None)
        m.set_embedder(None)


class FakeModel:
    """Stands in for llm.generate_json / llm.grounded_search in every workflow copy.
    Set `json_reply` / `search_replies` (a callable or a value) per test."""

    def __init__(self) -> None:
        self.json_reply: Any = None
        self.search_replies: dict[str, tuple[Any, list[dict]]] = {}
        self.prompts: list[str] = []

    async def json_call(self, prompt: str, schema: dict, *, system: str | None = None) -> Any:
        self.prompts.append(prompt)
        reply = self.json_reply
        return reply(prompt) if callable(reply) else reply

    async def search_call(self, prompt: str, *, system: str | None = None) -> tuple[Any, list[dict]]:
        self.prompts.append(prompt)
        kind = "news" if "news" in prompt.lower() else "profile"
        return self.search_replies.get(kind, (None, []))


@pytest.fixture
def model() -> Any:
    fake = FakeModel()
    modules = [importlib.import_module(name) for name in LLM_COPIES]
    for m in modules:
        m.set_backend(json_call=fake.json_call, search_call=fake.search_call)
    yield fake
    for m in modules:
        m.set_backend()


class FakeRunSource:
    """Stands in for the runtime's SecurityContextResolver: what rt-service said
    about this run. `schedule` set means the scheduler started it."""

    def __init__(self) -> None:
        self.schedule: dict[str, Any] | None = None
        self.timezone = "Asia/Kolkata"

    async def run_details(self) -> dict[str, Any]:
        return {"timezone": self.timezone, "schedule": self.schedule}


@pytest.fixture
def run_source(monkeypatch) -> Any:
    """Bind a fake run-details source where the platform's code (and gate.scheduled)
    looks for it: agentkit_core.context.current_security()."""
    import agentkit_core.context as context  # noqa: PLC0415

    fake = FakeRunSource()
    monkeypatch.setattr(context, "current_security", lambda: fake)
    return fake

# COPIED from shared/llm.py by scripts/sync_shared.py. Edit that file, not this one.
"""The model calls the workflows' nodes make: structured JSON, and Google Search grounding.

Called from FunctionNodes rather than placed in the graph as LlmAgents, because
an LlmAgent between two function nodes hands the next one a sentence, not data.
Both run on the pod's GOOGLE_API_KEY (AI Studio), on a model elan.yaml lists.

Tests replace both with `set_backend(...)`; nothing else in a graph talks to a model.

ONE SOURCE, THREE COPIES: edit shared/llm.py, then `python scripts/sync_shared.py`.
"""

import json
import logging
import re
from collections.abc import Awaitable, Callable
from typing import Any

logger = logging.getLogger(__name__)

MODEL = "gemini-flash-latest"

_client: Any = None
_json_backend: Callable[..., Awaitable[Any]] | None = None
_search_backend: Callable[..., Awaitable[tuple[Any, list[dict]]]] | None = None


def set_backend(*, json_call: Callable[..., Awaitable[Any]] | None = None,
                search_call: Callable[..., Awaitable[tuple[Any, list[dict]]]] | None = None) -> None:
    """Replace the model calls (tests). None restores the real ones."""
    global _json_backend, _search_backend
    _json_backend, _search_backend = json_call, search_call


def _genai() -> Any:
    """Created lazily: `build()` must do no I/O, and the key is read in the pod."""
    global _client
    if _client is None:
        from google import genai  # noqa: PLC0415
        from google.genai import types  # noqa: PLC0415

        _client = genai.Client(http_options=types.HttpOptions(
            retry_options=types.HttpRetryOptions(
                attempts=4, initial_delay=2.0, max_delay=20.0, exp_base=2.0, jitter=1.0,
                http_status_codes=[429, 500, 502, 503, 504])))
    return _client


def parse_json(text: str | None) -> Any:
    """The first JSON value in a model's reply, fences and prose around it ignored."""
    if not text:
        return None
    cleaned = re.sub(r"```(?:json)?", "", text).strip()
    try:
        return json.loads(cleaned)
    except ValueError:
        pass
    for opener, closer in (("{", "}"), ("[", "]")):
        start, end = cleaned.find(opener), cleaned.rfind(closer)
        if 0 <= start < end:
            try:
                return json.loads(cleaned[start:end + 1])
            except ValueError:
                continue
    return None


async def generate_json(prompt: str, schema: dict[str, Any], *, system: str | None = None) -> Any:
    """A structured-output call. Returns the parsed JSON, or None if the model's
    reply could not be parsed (the caller decides what that means)."""
    if _json_backend is not None:
        return await _json_backend(prompt, schema, system=system)
    from google.genai import types  # noqa: PLC0415

    config = types.GenerateContentConfig(response_mime_type="application/json",
                                         response_json_schema=schema, temperature=0.1,
                                         system_instruction=system)
    response = await _genai().aio.models.generate_content(model=MODEL, contents=prompt,
                                                          config=config)
    return parse_json(response.text)


def _sources(response: Any) -> list[dict[str, str]]:
    found: list[dict[str, str]] = []
    for candidate in getattr(response, "candidates", None) or []:
        metadata = getattr(candidate, "grounding_metadata", None)
        for chunk in getattr(metadata, "grounding_chunks", None) or []:
            web = getattr(chunk, "web", None)
            uri = getattr(web, "uri", None)
            if uri and all(s["url"] != uri for s in found):
                found.append({"url": uri, "title": getattr(web, "title", "") or ""})
    return found


async def grounded_search(prompt: str, *, system: str | None = None) -> tuple[Any, list[dict]]:
    """Gemini with the google_search tool. Returns (the reply's JSON or None, the
    pages it grounded on). Grounding cannot be combined with a response schema,
    so the prompt asks for JSON and parse_json reads it."""
    if _search_backend is not None:
        return await _search_backend(prompt, system=system)
    from google.genai import types  # noqa: PLC0415

    config = types.GenerateContentConfig(tools=[types.Tool(google_search=types.GoogleSearch())],
                                         temperature=0.2, system_instruction=system)
    response = await _genai().aio.models.generate_content(model=MODEL, contents=prompt,
                                                          config=config)
    return parse_json(response.text), _sources(response)

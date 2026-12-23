"""Each target's copy of a shared/ helper must equal its source.

Targets cannot import across directories, so shared/crmdb.py, shared/llm.py and
shared/gate.py are copied into them by scripts/sync_shared.py. Edit shared/,
then run `python scripts/sync_shared.py`.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("sync_shared", ROOT / "scripts" / "sync_shared.py")
sync = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sync)

CASES = [(name, target) for name, targets in sync.COPIES.items() for target in targets]


@pytest.mark.parametrize(("name", "target"), CASES, ids=[f"{t}/{n}" for n, t in CASES])
def test_copy_matches_shared_source(name: str, target: str) -> None:
    copy = ROOT / target / name
    assert copy.exists(), f"{copy} is missing: run `python scripts/sync_shared.py`"
    assert copy.read_text() == sync.expected(name), (
        f"{target}/{name} differs from shared/{name}: edit shared/, then run "
        "`python scripts/sync_shared.py`")


def test_launch_inputs_prefers_the_document_and_keeps_state_defaults():
    import shared.crmdb as c
    assert c.launch_inputs('{"a": "doc"}', a="state", b="kept") == ({"a": "doc", "b": "kept"}, "")
    assert c.launch_inputs({"a": ""}, a="state") == ({"a": "state"}, "")
    assert c.launch_inputs("plain text", a="state") == ({"a": "state"}, "plain text")
    assert c.launch_inputs(None, a=1) == ({"a": 1}, "")

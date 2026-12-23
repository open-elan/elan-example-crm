"""Copy shared/*.py into every target that uses it.

A target may import only from its own directory: the image copies agents/,
workflows/ and mcp_servers/ and nothing else. So the helpers every target needs
live once in shared/ and are copied, verbatim, into each target below.
tests/test_shared_copies.py fails if a copy drifts from its source.

    python scripts/sync_shared.py
"""

import pathlib
import shutil

ROOT = pathlib.Path(__file__).resolve().parent.parent

#: shared file -> the targets that carry a copy of it.
COPIES = {
    "crmdb.py": ["agents/crm_assistant", "workflows/notes_intake", "workflows/pipeline_review",
                 "workflows/account_research"],
    "llm.py": ["workflows/notes_intake", "workflows/pipeline_review", "workflows/account_research"],
    "gate.py": ["workflows/notes_intake", "workflows/pipeline_review", "workflows/account_research"],
}

HEADER = "# COPIED from shared/{name} by scripts/sync_shared.py. Edit that file, not this one.\n"


def expected(name: str) -> str:
    return HEADER.format(name=name) + (ROOT / "shared" / name).read_text()


def main() -> None:
    for name, targets in COPIES.items():
        for target in targets:
            dest = ROOT / target / name
            dest.write_text(expected(name))
            print(f"wrote {dest.relative_to(ROOT)}")


if __name__ == "__main__":
    shutil.os.chdir(ROOT)
    main()

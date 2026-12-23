"""Static checks over agentdb/operations: no operation can read or write across users.

AgentDB knows the project, not the end user, so per-user isolation is exactly as
good as the operations' filters. This fails any operation that:
  - reads a root collection, the search function, or a NESTED connection without
    `filter: { userId: { eq: $userId } }`;
  - updates or deletes without that filter, or without `atMost`;
  - inserts anything but a `$objects` variable (the tools add userId; the fake
    AgentDB refuses an insert without one).
"""

from __future__ import annotations

from pathlib import Path

import pytest
from graphql import (
    ArgumentNode,
    FieldNode,
    FragmentDefinitionNode,
    ObjectValueNode,
    OperationDefinitionNode,
    VariableNode,
    parse,
)

OPERATIONS = sorted((Path(__file__).resolve().parents[1] / "agentdb" / "operations").glob("*.graphql"))


def _arg(field: FieldNode, name: str) -> ArgumentNode | None:
    return next((a for a in field.arguments or [] if a.name.value == name), None)


def _scoped(field: FieldNode) -> bool:
    """filter: { userId: { eq: $userId } } — at the top level of the filter object."""
    f = _arg(field, "filter")
    if f is None or not isinstance(f.value, ObjectValueNode):
        return False
    for of in f.value.fields:
        if of.name.value == "userId" and isinstance(of.value, ObjectValueNode):
            for op in of.value.fields:
                if (op.name.value == "eq" and isinstance(op.value, VariableNode)
                        and op.value.name.value == "userId"):
                    return True
    return False


def _is_connection(field: FieldNode, fragments: dict[str, FragmentDefinitionNode]) -> bool:
    names = {s.name.value for s in (field.selection_set.selections if field.selection_set else [])
             if isinstance(s, FieldNode)}
    return "edges" in names or "totalCount" in names and field.name.value.endswith("s")


def _walk(field: FieldNode, fragments, problems: list[str], where: str) -> None:
    for sel in field.selection_set.selections if field.selection_set else []:
        if not isinstance(sel, FieldNode):
            continue
        if sel.name.value in ("edges", "node", "records"):
            _walk(sel, fragments, problems, where)
            continue
        if sel.selection_set and _is_connection(sel, fragments) and not _scoped(sel):
            problems.append(f"{where}: nested connection `{sel.name.value}` is not filtered on $userId")
        if sel.selection_set:
            _walk(sel, fragments, problems, f"{where}.{sel.name.value}")


def _problems(path: Path) -> list[str]:
    doc = parse(path.read_text())
    fragments = {d.name.value: d for d in doc.definitions if isinstance(d, FragmentDefinitionNode)}
    problems: list[str] = []
    for op in doc.definitions:
        if not isinstance(op, OperationDefinitionNode):
            continue
        name = op.name.value
        variables = {v.variable.name.value for v in op.variable_definitions or []}
        for root in op.selection_set.selections:
            assert isinstance(root, FieldNode)
            field = root.name.value
            where = f"{path.name}:{name}.{field}"
            if field.startswith("insertInto"):
                objects = _arg(root, "objects")
                if not (objects and isinstance(objects.value, VariableNode)
                        and objects.value.name.value == "objects"):
                    problems.append(f"{where}: insert must take `objects: $objects`")
                continue
            if "userId" not in variables:
                problems.append(f"{where}: operation does not take $userId")
            if not _scoped(root):
                problems.append(f"{where}: not filtered on userId = $userId")
            if (field.startswith("update") or field.startswith("deleteFrom")) and not _arg(root, "atMost"):
                problems.append(f"{where}: a write must set atMost")
            _walk(root, fragments, problems, where)
    return problems


@pytest.mark.parametrize("path", OPERATIONS, ids=lambda p: p.name)
def test_every_operation_is_scoped_to_the_user(path: Path) -> None:
    assert _problems(path) == []


def test_the_check_catches_an_unscoped_operation(tmp_path: Path) -> None:
    bad = tmp_path / "bad.graphql"
    bad.write_text("""
    query Leaky($userId: String!) {
      companyCollection(first: 5) { edges { node { id
        deals(first: 5) { edges { node { id } } }
      } } }
    }
    mutation Wipe($id: UUID!) { deleteFromCompanyCollection(filter: { id: { eq: $id } }) { affectedCount } }
    """)
    found = _problems(bad)
    assert any("Leaky.companyCollection: not filtered" in p for p in found)
    assert any("nested connection `deals`" in p for p in found)
    assert any("Wipe.deleteFromCompanyCollection: operation does not take $userId" in p for p in found)
    assert any("must set atMost" in p for p in found)

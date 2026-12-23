"""An in-memory AgentDB with the generated client's method names.

It mimics what the operations in agentdb/operations/ do, including the parts
that matter for safety: every read and write filters on user_id; inserts must
carry userId; unique indexes, CASCADE / SET_NULL / RESTRICT on delete; and the
vector search ranks EVERY user's rows before the userId filter applies, as the
real search function does. Answers are GraphQL-shaped dicts (camelCase), the
same shape crmdb.call returns from the real client.

`calls` records every (method, kwargs), so a test can assert that each call was
scoped to the session's user.
"""

from __future__ import annotations

import math
import re
import uuid
from datetime import UTC, datetime
from typing import Any

TABLES = ("Company", "Contact", "Deal", "Activity", "Task", "Product", "DealLineItem", "WorkflowRun")
COLLECTION = {t: t[0].lower() + t[1:] + "Collection" for t in TABLES}
DEFAULTS: dict[str, dict[str, Any]] = {
    "Contact": {"lifecycleStage": "LEAD"},
    "Deal": {"stage": "LEAD", "amount": "0", "currency": "USD"},
    "Activity": {"source": "manual"},
    "Task": {"status": "OPEN", "priority": "MEDIUM", "source": "manual"},
    "Product": {"currency": "USD", "active": True},
    "DealLineItem": {"quantity": 1, "discountPct": 0.0},
    "WorkflowRun": {"status": "PROPOSED"},
}
UNIQUE = {"Company": [("userId", "domain")], "Contact": [("userId", "email")],
          "Product": [("userId", "sku")], "WorkflowRun": [("invocationId",)]}
#: child table -> [(fk column, parent table, on delete)]
FKS = {
    "Contact": [("companyId", "Company", "SET_NULL")],
    "Deal": [("companyId", "Company", "SET_NULL"), ("primaryContactId", "Contact", "SET_NULL")],
    "Activity": [("companyId", "Company", "SET_NULL"), ("contactId", "Contact", "SET_NULL"),
                 ("dealId", "Deal", "SET_NULL")],
    "Task": [("companyId", "Company", "SET_NULL"), ("contactId", "Contact", "SET_NULL"),
             ("dealId", "Deal", "SET_NULL")],
    "DealLineItem": [("dealId", "Deal", "CASCADE"), ("productId", "Product", "RESTRICT")],
}


class FakeAgentDBError(Exception):
    pass


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _ilike(pattern: str, value: str | None) -> bool:
    if value is None:
        return False
    regex, i = "", 0
    while i < len(pattern):
        ch = pattern[i]
        if ch == "\\" and i + 1 < len(pattern):
            regex += re.escape(pattern[i + 1]); i += 2; continue
        regex += ".*" if ch == "%" else "." if ch == "_" else re.escape(ch)
        i += 1
    return re.fullmatch(regex, value, flags=re.IGNORECASE | re.DOTALL) is not None


def _cos(a: list[float], b: list[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b, strict=False))
    na, nb = math.sqrt(sum(x * x for x in a)), math.sqrt(sum(y * y for y in b))
    return 1 - dot / (na * nb) if na and nb else 2.0


def conn(rows: list[dict[str, Any]], total: bool = False) -> dict[str, Any]:
    out: dict[str, Any] = {"edges": [{"node": r} for r in rows]}
    if total:
        out["totalCount"] = len(rows)
    return out


class FakeAgentDB:
    def __init__(self) -> None:
        self.t: dict[str, dict[str, dict[str, Any]]] = {name: {} for name in TABLES}
        self.calls: list[tuple[str, dict[str, Any]]] = []

    # ── plumbing ────────────────────────────────────────────────────────────
    def __getattribute__(self, name: str) -> Any:
        attr = object.__getattribute__(self, name)
        if name.startswith("_") or name in ("t", "calls", "rows", "seed") or not callable(attr):
            return attr

        async def recorded(**kwargs: Any) -> Any:
            object.__getattribute__(self, "calls").append((name, kwargs))
            return await attr(**kwargs)
        return recorded

    def rows(self, table: str, user: str | None = None) -> list[dict[str, Any]]:
        found = list(self.t[table].values())
        return [r for r in found if user is None or r.get("userId") == user]

    def seed(self, table: str, **values: Any) -> dict[str, Any]:
        """Insert directly (test setup); returns the row."""
        return self._insert(table, [values])[0]

    def _insert(self, table: str, objects: list[dict[str, Any]]) -> list[dict[str, Any]]:
        out = []
        for obj in objects:
            if not obj.get("userId"):
                raise FakeAgentDBError(f"insert into {table} without userId")
            row = {**DEFAULTS.get(table, {}), "id": str(uuid.uuid4()), "createdAt": _now(),
                   "updatedAt": _now(), **obj}
            for fk, parent, _ in FKS.get(table, []):
                if row.get(fk) and row[fk] not in self.t[parent]:
                    raise FakeAgentDBError(f"insert or update on {table} violates foreign key {fk}")
            self._check_unique(table, row)
            self.t[table][row["id"]] = row
            out.append(dict(row))
        return out

    def _check_unique(self, table: str, row: dict[str, Any]) -> None:
        for cols in UNIQUE.get(table, []):
            if any(row.get(c) is None for c in cols):
                continue
            for other in self.t[table].values():
                if other["id"] != row["id"] and all(other.get(c) == row.get(c) for c in cols):
                    raise FakeAgentDBError(f"duplicate key value violates unique constraint {cols}")

    def _update(self, table: str, user: str, match: dict[str, Any], values: dict[str, Any],
                at_most: int = 1) -> dict[str, Any]:
        hit = [r for r in self.rows(table, user) if all(r.get(k) == v for k, v in match.items())]
        if len(hit) > at_most:
            raise FakeAgentDBError("update affects more rows than atMost")
        for r in hit:
            if "userId" in values and values["userId"] != user:
                raise FakeAgentDBError("update tried to move a row to another user")
            r.update(values)
            self._check_unique(table, r)
        return {"affectedCount": len(hit), "records": [dict(r) for r in hit]}

    def _delete(self, table: str, user: str, row_id: str) -> dict[str, Any]:
        row = self.t[table].get(row_id)
        if not row or row.get("userId") != user:
            return {"affectedCount": 0, "records": []}
        for child, fks in FKS.items():
            for fk, parent, rule in fks:
                if parent != table:
                    continue
                kids = [c for c in self.t[child].values() if c.get(fk) == row_id]
                if kids and rule == "RESTRICT":
                    raise FakeAgentDBError(f"update or delete on {table} violates foreign key constraint on {child}")
                for c in kids:
                    if rule == "CASCADE":
                        del self.t[child][c["id"]]
                    elif rule == "SET_NULL":
                        c[fk] = None
        del self.t[table][row_id]
        return {"affectedCount": 1, "records": [dict(row)]}

    def _ref(self, table: str, row_id: str | None, fields: tuple[str, ...]) -> dict[str, Any] | None:
        r = self.t[table].get(row_id) if row_id else None
        return {f: r.get(f) for f in fields} if r else None

    def _children(self, table: str, fk: str, parent_id: str, user: str, *,
                  status: str | None = None) -> list[dict[str, Any]]:
        out = [dict(r) for r in self.rows(table, user) if r.get(fk) == parent_id]
        if status:
            out = [r for r in out if r.get("status") == status]
        return out

    # ── companies ───────────────────────────────────────────────────────────
    async def list_companies(self, *, user_id, search=None, first=None):
        p = search or "%"
        rows = [r for r in self.rows("Company", user_id)
                if _ilike(p, r.get("name")) or _ilike(p, r.get("domain"))]
        rows.sort(key=lambda r: r["updatedAt"], reverse=True)
        return {"companyCollection": conn(rows[: first or 25], total=True)}

    async def companies_with_tags(self, *, user_id, tags, first=None):
        rows = [r for r in self.rows("Company", user_id) if set(tags) <= set(r.get("tags") or [])]
        return {"companyCollection": conn(rows[: first or 25], total=True)}

    async def find_company_by_domain(self, *, user_id, domain):
        rows = [r for r in self.rows("Company", user_id) if r.get("domain") == domain]
        return {"companyCollection": conn(rows[:1])}

    async def get_company(self, *, user_id, id):
        c = self.t["Company"].get(id)
        if not c or c["userId"] != user_id:
            return {"companyCollection": conn([])}
        node = {**c,
                "contacts": conn(self._children("Contact", "companyId", id, user_id)),
                "deals": conn(self._children("Deal", "companyId", id, user_id)),
                "tasks": conn(self._children("Task", "companyId", id, user_id, status="OPEN")),
                "activities": conn(self._children("Activity", "companyId", id, user_id))}
        return {"companyCollection": conn([node])}

    async def add_companies(self, *, objects):
        return {"insertIntoCompanyCollection": {"records": self._insert("Company", objects)}}

    async def update_company(self, *, user_id, id, set):
        return {"updateCompanyCollection": self._update("Company", user_id, {"id": id}, set)}

    async def delete_company(self, *, user_id, id):
        return {"deleteFromCompanyCollection": self._delete("Company", user_id, id)}

    # ── contacts ────────────────────────────────────────────────────────────
    def _contact(self, r: dict[str, Any]) -> dict[str, Any]:
        return {**r, "company": self._ref("Company", r.get("companyId"), ("id", "name"))}

    async def list_contacts(self, *, user_id, search=None, first=None):
        p = search or "%"
        rows = [self._contact(r) for r in self.rows("Contact", user_id)
                if any(_ilike(p, r.get(f)) for f in ("firstName", "lastName", "email"))]
        return {"contactCollection": conn(rows[: first or 25], total=True)}

    async def contacts_in_stage(self, *, user_id, stage, first=None):
        rows = [self._contact(r) for r in self.rows("Contact", user_id) if r.get("lifecycleStage") == stage]
        return {"contactCollection": conn(rows[: first or 25], total=True)}

    async def contacts_with_tags(self, *, user_id, tags, first=None):
        rows = [self._contact(r) for r in self.rows("Contact", user_id)
                if set(tags) <= set(r.get("tags") or [])]
        return {"contactCollection": conn(rows[: first or 25], total=True)}

    async def find_contact_by_email(self, *, user_id, email):
        rows = [r for r in self.rows("Contact", user_id) if r.get("email") == email]
        return {"contactCollection": conn(rows[:1])}

    async def get_contact(self, *, user_id, id):
        c = self.t["Contact"].get(id)
        if not c or c["userId"] != user_id:
            return {"contactCollection": conn([])}
        node = {**c, "company": self._ref("Company", c.get("companyId"), ("id", "name", "domain")),
                "deals": conn(self._children("Deal", "primaryContactId", id, user_id)),
                "tasks": conn(self._children("Task", "contactId", id, user_id, status="OPEN")),
                "activities": conn(self._children("Activity", "contactId", id, user_id))}
        return {"contactCollection": conn([node])}

    async def add_contacts(self, *, objects):
        return {"insertIntoContactCollection": {"records": self._insert("Contact", objects)}}

    async def update_contact(self, *, user_id, id, set):
        return {"updateContactCollection": self._update("Contact", user_id, {"id": id}, set)}

    async def delete_contact(self, *, user_id, id):
        return {"deleteFromContactCollection": self._delete("Contact", user_id, id)}

    # ── deals and line items ────────────────────────────────────────────────
    def _deal(self, r: dict[str, Any]) -> dict[str, Any]:
        return {**r, "company": self._ref("Company", r.get("companyId"), ("id", "name")),
                "primaryContact": self._ref("Contact", r.get("primaryContactId"),
                                            ("id", "firstName", "lastName"))}

    async def list_deals(self, *, user_id, stages, first=None):
        rows = [self._deal(r) for r in self.rows("Deal", user_id) if r["stage"] in stages]
        return {"dealCollection": conn(rows[: first or 50], total=True)}

    async def find_deals(self, *, user_id, search, first=None):
        rows = [self._deal(r) for r in self.rows("Deal", user_id) if _ilike(search, r.get("name"))]
        return {"dealCollection": conn(rows[: first or 25], total=True)}

    async def deals_with_tags(self, *, user_id, tags, first=None):
        rows = [self._deal(r) for r in self.rows("Deal", user_id) if set(tags) <= set(r.get("tags") or [])]
        return {"dealCollection": conn(rows[: first or 25], total=True)}

    async def get_deal(self, *, user_id, id):
        d = self.t["Deal"].get(id)
        if not d or d["userId"] != user_id:
            return {"dealCollection": conn([])}
        items = [{**li, "product": self._ref("Product", li["productId"], ("id", "name", "sku", "currency"))}
                 for li in self._children("DealLineItem", "dealId", id, user_id)]
        node = {**self._deal(d), "lineItems": conn(items),
                "tasks": conn(self._children("Task", "dealId", id, user_id, status="OPEN")),
                "activities": conn(self._children("Activity", "dealId", id, user_id))}
        return {"dealCollection": conn([node])}

    async def open_deals_for_review(self, *, user_id, stages, first=None):
        out = []
        for d in self.rows("Deal", user_id):
            if d["stage"] not in stages:
                continue
            acts = sorted(self._children("Activity", "dealId", d["id"], user_id),
                          key=lambda a: a["occurredAt"], reverse=True)[:1]
            tasks = self._children("Task", "dealId", d["id"], user_id, status="OPEN")
            out.append({**self._deal(d), "activities": conn(acts),
                        "tasks": {"totalCount": len(tasks)}})
        return {"dealCollection": conn(out[: first or 200])}

    async def add_deals(self, *, objects):
        return {"insertIntoDealCollection": {"records": self._insert("Deal", objects)}}

    async def update_deal(self, *, user_id, id, set):
        return {"updateDealCollection": self._update("Deal", user_id, {"id": id}, set)}

    async def delete_deal(self, *, user_id, id):
        return {"deleteFromDealCollection": self._delete("Deal", user_id, id)}

    async def deal_line_items(self, *, user_id, deal_id):
        return {"dealLineItemCollection": conn(self._children("DealLineItem", "dealId", deal_id, user_id))}

    async def get_line_item(self, *, user_id, id):
        r = self.t["DealLineItem"].get(id)
        return {"dealLineItemCollection": conn([dict(r)] if r and r["userId"] == user_id else [])}

    async def add_line_items(self, *, objects):
        return {"insertIntoDealLineItemCollection": {"records": self._insert("DealLineItem", objects)}}

    async def delete_line_item(self, *, user_id, id):
        return {"deleteFromDealLineItemCollection": self._delete("DealLineItem", user_id, id)}

    # ── products ────────────────────────────────────────────────────────────
    async def list_products(self, *, user_id, search=None, first=None):
        p = search or "%"
        rows = [r for r in self.rows("Product", user_id) if _ilike(p, r.get("name")) or _ilike(p, r.get("sku"))]
        return {"productCollection": conn(rows[: first or 50])}

    async def add_products(self, *, objects):
        return {"insertIntoProductCollection": {"records": self._insert("Product", objects)}}

    async def update_product(self, *, user_id, id, set):
        return {"updateProductCollection": self._update("Product", user_id, {"id": id}, set)}

    async def delete_product(self, *, user_id, id):
        return {"deleteFromProductCollection": self._delete("Product", user_id, id)}

    # ── activities ──────────────────────────────────────────────────────────
    def _activity(self, r: dict[str, Any]) -> dict[str, Any]:
        out = {k: v for k, v in r.items() if k != "embedding"}
        return {**out, "company": self._ref("Company", r.get("companyId"), ("id", "name")),
                "contact": self._ref("Contact", r.get("contactId"), ("id", "firstName", "lastName")),
                "deal": self._ref("Deal", r.get("dealId"), ("id", "name"))}

    async def list_activities(self, *, user_id, first=None):
        rows = sorted(self.rows("Activity", user_id), key=lambda r: r["occurredAt"], reverse=True)
        return {"activityCollection": conn([self._activity(r) for r in rows[: first or 20]])}

    async def search_activities(self, *, user_id, embedding, k=None, match_count=None):
        # Like the real search function: rank EVERY row, keep match_count, THEN filter.
        ranked = sorted((r for r in self.t["Activity"].values() if r.get("embedding")),
                        key=lambda r: _cos(r["embedding"], embedding))[: match_count or 10]
        mine = [self._activity(r) for r in ranked if r["userId"] == user_id][: k or 5]
        return {"searchActivityByEmbedding": conn(mine)}

    async def add_activities(self, *, objects):
        return {"insertIntoActivityCollection": {"records": [
            {k: v for k, v in r.items() if k != "embedding"} for r in self._insert("Activity", objects)]}}

    # ── tasks ───────────────────────────────────────────────────────────────
    def _task(self, r: dict[str, Any]) -> dict[str, Any]:
        return {**r, "company": self._ref("Company", r.get("companyId"), ("id", "name")),
                "contact": self._ref("Contact", r.get("contactId"), ("id", "firstName", "lastName")),
                "deal": self._ref("Deal", r.get("dealId"), ("id", "name"))}

    async def list_tasks(self, *, user_id, statuses, first=None):
        rows = [self._task(r) for r in self.rows("Task", user_id) if r["status"] in statuses]
        rows.sort(key=lambda r: (r.get("dueAt") is None, r.get("dueAt") or ""))
        return {"taskCollection": conn(rows[: first or 50], total=True)}

    async def tasks_due_before(self, *, user_id, statuses, before, first=None):
        rows = [self._task(r) for r in self.rows("Task", user_id)
                if r["status"] in statuses and r.get("dueAt") and r["dueAt"] < before]
        return {"taskCollection": conn(rows[: first or 50], total=True)}

    async def add_tasks(self, *, objects):
        return {"insertIntoTaskCollection": {"records": self._insert("Task", objects)}}

    async def update_task(self, *, user_id, id, set):
        return {"updateTaskCollection": self._update("Task", user_id, {"id": id}, set)}

    async def delete_task(self, *, user_id, id):
        return {"deleteFromTaskCollection": self._delete("Task", user_id, id)}

    # ── shared ──────────────────────────────────────────────────────────────
    async def owned_ids(self, *, user_id, company_ids, contact_ids, deal_ids, product_ids):
        def mine(table, ids, fields=("id",)):
            return conn([{f: r.get(f) for f in fields} for r in self.rows(table, user_id) if r["id"] in ids])
        return {"companyCollection": mine("Company", company_ids),
                "contactCollection": mine("Contact", contact_ids),
                "dealCollection": mine("Deal", deal_ids, ("id", "currency")),
                "productCollection": mine("Product", product_ids, ("id", "unitPrice", "currency"))}

    async def match_context(self, *, user_id, stages):
        return {"companyCollection": conn(self.rows("Company", user_id)),
                "contactCollection": conn(self.rows("Contact", user_id)),
                "dealCollection": conn([d for d in self.rows("Deal", user_id) if d["stage"] in stages])}

    async def start_run(self, *, objects):
        return {"insertIntoWorkflowRunCollection": {"records": self._insert("WorkflowRun", objects)}}

    async def run_by_invocation(self, *, user_id, invocation_id):
        rows = [r for r in self.rows("WorkflowRun", user_id) if r["invocationId"] == invocation_id]
        return {"workflowRunCollection": conn(rows[:1])}

    async def update_run(self, *, user_id, invocation_id, set):
        return {"updateWorkflowRunCollection": self._update(
            "WorkflowRun", user_id, {"invocationId": invocation_id}, set)}

    async def runs_of(self, *, user_id, workflow, first=None):
        rows = [r for r in self.rows("WorkflowRun", user_id) if r["workflow"] == workflow]
        rows.sort(key=lambda r: r["createdAt"], reverse=True)
        return {"workflowRunCollection": conn(rows[: first or 1])}

    async def recent_runs(self, *, user_id, first=None):
        rows = sorted(self.rows("WorkflowRun", user_id), key=lambda r: r["createdAt"], reverse=True)
        return {"workflowRunCollection": conn(rows[: first or 10])}

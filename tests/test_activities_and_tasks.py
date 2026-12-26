"""Activities (with semantic search) and tasks."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from agents.crm_assistant import activities, contacts, crmdb, tasks
from tests.conftest import ctx

U = ctx("alice")


async def test_a_call_updates_when_the_contact_was_last_contacted(db):
    jane = (await contacts.save_contact(first_name="Jane", tool_context=U))["created"]
    out = await activities.log_activity("call", "Pricing call", "They want a discount",
                                        contact_id=jane["id"], occurred_at="2026-12-20T10:00:00Z",
                                        tool_context=U)
    assert out["logged"]["type"] == "CALL"
    assert db.t["Contact"][jane["id"]]["lastContactedAt"].startswith("2026-12-20T10:00:00")
    note = await activities.log_activity("NOTE", "Thought", contact_id=jane["id"], tool_context=U)
    assert "logged" in note
    assert db.t["Contact"][jane["id"]]["lastContactedAt"].startswith("2026-12-20")  # a note is not contact


async def test_semantic_search_finds_by_meaning_and_only_the_users_own(db):
    await activities.log_activity("CALL", "Call with Jane", "Pricing is a concern, wants a discount",
                                  tool_context=U)
    await activities.log_activity("NOTE", "Team lunch", "Talked about the weather", tool_context=U)
    await activities.log_activity("CALL", "Bob's call", "budget and cost worries", tool_context=ctx("bob"))
    found = await activities.search_activities("budget worries", limit=5, tool_context=U)
    subjects = [a["subject"] for a in found["activities"]]
    assert subjects[0] == "Call with Jane"
    assert "Bob's call" not in subjects


async def test_a_failed_embedding_still_saves_the_activity(db):
    async def broken(text, query):
        return None
    crmdb.set_embedder(broken)
    out = await activities.log_activity("MEETING", "Kickoff", "notes", tool_context=U)
    assert out["note"].startswith("Saved, but")
    assert len(db.rows("Activity")) == 1 and "embedding" not in db.rows("Activity")[0]
    assert "unavailable" in (await activities.search_activities("x", tool_context=U))["error"]


async def test_bad_activity_input_is_refused_before_writing(db):
    assert "type must be" in (await activities.log_activity("SMS", "x", tool_context=U))["error"]
    assert "subject" in (await activities.log_activity("CALL", "  ", tool_context=U))["error"]
    assert db.rows("Activity") == []


async def test_tasks_by_due_window_and_completion(db):
    now = datetime.now(UTC)
    await tasks.save_task(title="Overdue", due_at=(now - timedelta(days=1)).isoformat(), tool_context=U)
    await tasks.save_task(title="Soon", due_at=(now + timedelta(days=3)).isoformat(), priority="high",
                          tool_context=U)
    await tasks.save_task(title="Later", due_at=(now + timedelta(days=30)).isoformat(), tool_context=U)
    await tasks.save_task(title="Undated", tool_context=U)
    assert [t["title"] for t in (await tasks.list_tasks(due="overdue", tool_context=U))["tasks"]] == ["Overdue"]
    week = [t["title"] for t in (await tasks.list_tasks(due="week", tool_context=U))["tasks"]]
    assert set(week) == {"Overdue", "Soon"}
    assert len((await tasks.list_tasks(tool_context=U))["tasks"]) == 4
    soon = next(r for r in db.rows("Task") if r["title"] == "Soon")
    assert soon["priority"] == "HIGH"
    await tasks.complete_task(soon["id"], tool_context=U)
    assert soon["status"] == "DONE" and soon["completedAt"]
    assert [t["title"] for t in (await tasks.list_tasks(status="DONE", tool_context=U))["tasks"]] == ["Soon"]
    assert "error" in await tasks.list_tasks(due="someday", tool_context=U)


async def test_a_naive_due_time_is_taken_as_utc(db):
    out = await tasks.save_task(title="Call", due_at="2026-12-26T17:00:00", tool_context=U)
    assert out["created"]["dueAt"] == "2026-12-26T17:00:00+00:00"


async def test_daily_brief_splits_overdue_from_today_and_reads_only_the_users_own(db):
    from agents.crm_assistant import brief

    now = datetime.now(UTC)
    end_of_today = datetime.fromisoformat(tasks.due_cutoff("today", now))
    db.seed("Task", userId="alice", title="Late", dueAt=(now - timedelta(days=1)).isoformat())
    db.seed("Task", userId="alice", title="Today", dueAt=(now + (end_of_today - now) / 2).isoformat())
    db.seed("Task", userId="alice", title="Later", dueAt=(now + timedelta(days=3)).isoformat())
    db.seed("Task", userId="bob", title="Bob's", dueAt=(now - timedelta(days=1)).isoformat())
    soon = (now + timedelta(days=2)).date().isoformat()
    db.seed("Deal", userId="alice", name="Closing", stage="PROPOSAL", expectedCloseDate=soon,
            riskScore=70)
    db.seed("Deal", userId="alice", name="Far", stage="LEAD", expectedCloseDate="2099-01-01")
    out = await brief.daily_brief(tool_context=U)
    assert [t["title"] for t in out["overdueTasks"]] == ["Late"]
    assert [t["title"] for t in out["dueToday"]] == ["Today"]
    assert [d["name"] for d in out["closingWithin7Days"]] == ["Closing"]
    assert out["riskiestDeals"][0]["name"] == "Closing" and out["openDeals"] == 2
    assert not any(k.startswith("_") for k in out)

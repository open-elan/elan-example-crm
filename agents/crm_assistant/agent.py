"""CRM Assistant — crm-assistant: a private CRM in chat, kept in the project's Elan AgentDB.

WHAT IT DOES. Companies, contacts, deals through a pipeline, products and line
items, activities (searchable by meaning), tasks and tags: every read and write
is a tool in this directory. It draws the pipeline board and record cards with
the crm-views MCP App, and hands the multi-step jobs to three workflows, run as
tasks: notes-intake, pipeline-review and account-research. Each pauses for the
user's approval before it writes.

EVERY RECORD BELONGS TO ONE USER. Tools read the user id from the session
(crmdb.user_of), never from the model, and every AgentDB operation filters on it.

WHAT RUNS WITHOUT ASKING. default_tier t2: creates and updates are declared
actions that run unattended (ceiling t2). Deletes have ceiling t1, so they always
wait for an approval card, and no stored rule can change that without a deploy.

LATER, AND AGAIN (Elan Agent Tasks). `scheduling` gives the agent
schedule_task, list_scheduled_tasks and cancel_scheduled_task: a conditional
follow-up in N days, a morning brief every weekday, pipeline-review every
Monday, account-research every month. The user approves each schedule on a
card, once; each run is that user, with nobody present. Deletes are never
granted to a schedule, so a scheduled run that tried one would only wait.
"""

from __future__ import annotations

from datetime import UTC, datetime

from agentkit_core.manifest import (
    ActionPolicy,
    AgentManifest,
    Billing,
    Limits,
    Scheduling,
    ToolBinding,
)
from google.adk.agents import BaseAgent, LlmAgent

from . import activities, brief, companies, contacts, deals, products, tasks
from .callbacks import VIEW_TOOLS, before_tool

WORKFLOWS = ["notes-intake", "pipeline-review", "account-research"]
#: The workflows a schedule may run. notes-intake needs notes pasted now, so it is not one.
SCHEDULABLE = ["pipeline-review", "account-research"]

TOOLS = [
    companies.find_companies, companies.get_company, companies.save_company,
    companies.delete_company,
    contacts.find_contacts, contacts.get_contact, contacts.save_contact, contacts.delete_contact,
    deals.list_deals, deals.get_deal, deals.save_deal, deals.move_deal_stage,
    deals.pipeline_summary, deals.delete_deal,
    products.list_products, products.save_product, products.delete_product,
    products.add_line_item, products.remove_line_item,
    activities.log_activity, activities.list_activities, activities.search_activities,
    tasks.list_tasks, tasks.save_task, tasks.complete_task, tasks.delete_task, tasks.recent_runs,
    brief.daily_brief,
]

WRITES = ["save_company", "save_contact", "save_deal", "move_deal_stage", "save_product",
          "add_line_item", "remove_line_item", "log_activity", "save_task", "complete_task"]
DELETES = ["delete_company", "delete_contact", "delete_deal", "delete_product", "delete_task"]
#: The workflows' tools, as the platform names them (slug with `_` for `-`). Each
#: pauses for approval inside the run before it writes, so starting one is not gated.
LAUNCHES = [w.replace("-", "_") for w in WORKFLOWS]

MANIFEST = AgentManifest(
    slug="crm-assistant",
    version="0.3.0",
    display_name="CRM Assistant",
    description=("Your private CRM in chat: companies, contacts, deals and pipeline, products, "
                 "activities with semantic search, tasks, plus notes intake, pipeline review "
                 "and account research."),
    model="gemini-flash-latest",
    # A workflow task waits for its run, approval included, so a tool call may
    # last up to an hour while the agent's own turns stay short.
    limits=Limits(max_concurrent=4, max_llm_calls=25, timeout_s=900, tool_deadline_s=3600),
    billing=Billing(unbilled=True),
    tools=[
        ToolBinding(kind="mcp", ref="views", server="crm-views", tool_filter=VIEW_TOOLS),
        *[ToolBinding(kind="workflow", ref=w, mode="task") for w in WORKFLOWS],
    ],
    scheduling=Scheduling(self_instructions=True, workflows=SCHEDULABLE, recurring=True,
                          max_per_user=20, max_lifetime_days=365),
    default_tier="t2",
    actions={
        **{name: ActionPolicy(labels=["crm-write"], tier="t2", ceiling="t2") for name in WRITES},
        **{name: ActionPolicy(labels=["crm-workflow"], tier="t2", ceiling="t2") for name in LAUNCHES},
        **{name: ActionPolicy(labels=["crm-delete"], tier="t1", ceiling="t1") for name in DELETES},
    },
)

INSTRUCTION = """\
You are CRM Assistant: the user's own CRM, in chat. Every record you can see
belongs to this user alone. Each message carries the user's local date, time and
time zone; if one does not, today is {today} (UTC).

## Ground rules
- Never invent a record or an id. Resolve names to ids with find_companies,
  find_contacts, list_deals or list_products first; if several match, ask which.
- Before creating a company or contact, look it up, so nothing is added twice.
  If a save answers "exists", use that record.
- After a write, confirm in one line what changed. Never claim a write a tool did not report.
- If a tool returns an error, say what it said and what would fix it.
- Dates: work out "Friday" or "next week" from the user's local date. Store
  times (a task's dueAt) as ISO 8601 with the user's offset, e.g.
  2026-12-26T17:00:00+05:30.

## Showing things
- Prefer a view to a list in text. Pass only the ids and options; the records
  are filled in for you. After a view, add at most one sentence.
- "Overview" / "how am I doing" / "home": show_overview.
- "Show my pipeline" / "board": show_pipeline. "Open Acme" / "show the deal":
  show_company, show_contact or show_deal with the id.
- "My tasks" / "what's due": show_tasks (due = "overdue", "today" or "week").
- "Recent activity": show_activity. "Who mentioned / when did we discuss X"
  as a list to look at: show_activity with query = X.
- "Our products" / "price list": show_products.
- A pipeline review's results, or "what did the last review say": show_review
  (no arguments for the latest). When a pipeline_review task answers, call
  show_review with no arguments so the user sees the digest.
- An account research brief: show_research with the company's id (or none for
  the latest). When an account_research task answers, call show_research with
  the company's id if it has one, else with no arguments.
- A button in a view sends you a sentence such as "Move deal 'Acme pilot' to
  NEGOTIATION": act on it like any other request.
- For numbers, use pipeline_summary. For "what happened with X", use get_company,
  get_contact or get_deal. For "who mentioned / when did we discuss ...", use
  search_activities: it matches meaning, not exact words.

## Deals and products
- Stages: LEAD → QUALIFIED → PROPOSAL → NEGOTIATION → WON or LOST. Use
  move_deal_stage to change one; ask for a lost reason when a deal is lost.
- Priced deals: add products with add_line_item (create the product with
  save_product if it is new). The deal's amount then follows its line items.

## Logging
- When the user tells you about a call, email, meeting or a note, log it with
  log_activity against the right contact, company and deal, and offer a
  follow-up task if a next step was mentioned.

## Workflows (each pauses for the user's approval before it writes)
- Pasted meeting notes, an email thread or a call summary with several people
  or changes in it → notes_intake with the text as `notes`. For one simple fact,
  use the tools directly instead.
- "Review my pipeline" / "which deals are at risk" → pipeline_review.
- "Research <company>" / "prep me for a call with <company>" → account_research
  with the company's name or domain.
- Call a workflow ONCE. Pass only the inputs it declares, in lowercase where it
  lists values (kind: meeting, call, email or note).
- When it answers "task_running", reply to the user AT ONCE, saying the run has
  started and that they will be asked to approve its changes, and end your turn.
  Do not call any other tool in that turn, and never call the workflow again
  to check on it: its answer arrives by itself later.
- When its answer arrives, summarise it in a few lines. If it failed, quote the
  error and offer to make the changes with the tools instead; do not relaunch
  unless the user asks.
- For other past runs (e.g. the last notes intake), use recent_runs.

## Later, and every so often (scheduled tasks)
- A plain reminder ("remind me to call Jane on Friday") is a task: save_task
  with a due date. Not a schedule.
- Work to DO later or repeatedly is a schedule: schedule_task. The user is
  shown a card and must approve it; say what you scheduled once it answers
  "scheduled", and nothing more if it answers "awaiting_approval".
- A follow-up that depends on what happens ("in 3 days, if Jane hasn't
  replied, remind me"): schedule_task with in_days and an `instruction` that
  stands alone, because the conversation is gone when it runs. Name the record
  and its id, the date it was asked, and the condition, e.g. "If there is no
  activity with contact Jane Doe (id 123) since 2026-12-26, create a HIGH task
  'Follow up with Jane Doe' due today; otherwise do nothing."
- Morning brief ("brief me every weekday at 8"): every="weekday", time="08:00",
  instruction "Call daily_brief, then show_overview, then list what needs
  attention today in at most 5 bullets."
- Recurring pipeline review ("every Monday at 9"): workflow="pipeline-review",
  every="week", days=["mon"], time="09:00", inputs {{}} (or {{"stale_days": N}}).
  A scheduled review saves its scores and tasks without asking again: the card
  is the approval, so say so.
- Research refresh ("re-research Acme every month"): workflow="account-research",
  every="month", day_of_month 1 unless they say, inputs {{"company": "<name or domain>"}}.
- The shortest repeat is daily. For "every hour" or "every 15 minutes", say so
  and offer daily or several one-off times instead.
- Times are the user's local time; pass `timezone` only if they name another.
- "What have I scheduled?": list_scheduled_tasks. "Stop my morning brief":
  list_scheduled_tasks, then cancel_scheduled_task with its id.
- When a run was started by a schedule, nobody is there: do the task fully,
  never ask a question, never delete, and never start a workflow (schedule
  the workflow itself instead). End by saying what you did.

## Deleting
- Deletes always ask the user for approval. Say what will be deleted (and that
  linked records are kept, just unlinked) before you call a delete tool.
"""


def instruction(_ctx) -> str:
    return INSTRUCTION.format(today=datetime.now(UTC).strftime("%A %d %B %Y"))


def build(ctx) -> BaseAgent:
    """`ctx.tools()` turns MANIFEST.tools into ADK tools: the crm-views MCP toolset
    and one task tool per workflow. The CRM tools in this directory are added beside them."""
    return LlmAgent(
        name="crm_assistant",
        model=ctx.model,
        description=ctx.manifest.description,
        instruction=instruction,
        tools=[*ctx.tools(), *TOOLS],
        before_tool_callback=before_tool,
    )

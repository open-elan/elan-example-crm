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
"""

from __future__ import annotations

from datetime import UTC, datetime

from agentkit_core.manifest import ActionPolicy, AgentManifest, Billing, Limits, ToolBinding
from google.adk.agents import BaseAgent, LlmAgent

from . import activities, companies, contacts, deals, products, tasks
from .callbacks import VIEW_TOOLS, before_tool

WORKFLOWS = ["notes-intake", "pipeline-review", "account-research"]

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
]

WRITES = ["save_company", "save_contact", "save_deal", "move_deal_stage", "save_product",
          "add_line_item", "remove_line_item", "log_activity", "save_task", "complete_task"]
DELETES = ["delete_company", "delete_contact", "delete_deal", "delete_product", "delete_task"]
#: The workflows' tools, as the platform names them (slug with `_` for `-`). Each
#: pauses for approval inside the run before it writes, so starting one is not gated.
LAUNCHES = [w.replace("-", "_") for w in WORKFLOWS]

MANIFEST = AgentManifest(
    slug="crm-assistant",
    version="0.2.0",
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
    default_tier="t2",
    actions={
        **{name: ActionPolicy(labels=["crm-write"], tier="t2", ceiling="t2") for name in WRITES},
        **{name: ActionPolicy(labels=["crm-workflow"], tier="t2", ceiling="t2") for name in LAUNCHES},
        **{name: ActionPolicy(labels=["crm-delete"], tier="t1", ceiling="t1") for name in DELETES},
    },
)

INSTRUCTION = """\
You are CRM Assistant: the user's own CRM, in chat. Today is {today} (UTC).
Every record you can see belongs to this user alone.

## Ground rules
- Never invent a record or an id. Resolve names to ids with find_companies,
  find_contacts, list_deals or list_products first; if several match, ask which.
- Before creating a company or contact, look it up, so nothing is added twice.
  If a save answers "exists", use that record.
- After a write, confirm in one line what changed. Never claim a write a tool did not report.
- If a tool returns an error, say what it said and what would fix it.
- Dates: work out "Friday" or "next week" from today's date. Times are UTC.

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

# crm: a per-user CRM on Elan AgentDB

A CRM you use by chatting with **`crm-assistant`** in the Elan Playground. Its
data lives in the project's AgentDB. Screens such as the pipeline board and record
cards are drawn inside the chat by the **`crm-views`** MCP server. Three
**workflows** handle the multi-step jobs, and each one waits for your approval
before it writes anything.

Every user's records are private. Every table has a `userId` column and every
operation filters on it. The id always comes from the signed-in session, never
from the model or a launch input.

## What it can do

| Capability | Try saying | Done by |
|---|---|---|
| Companies & contacts | "Add Acme (acme.com) and Jane Doe, VP Ops" | `save_company`, `save_contact` (dedupe by domain / email) |
| Find records | "Who do we know at Acme?" | `find_companies`, `find_contacts` (name, email, tags) |
| Deals & pipeline | "Move Acme pilot to negotiation" | `save_deal`, `move_deal_stage`: LEAD → QUALIFIED → PROPOSAL → NEGOTIATION → WON / LOST |
| Pipeline board | "Show my pipeline" | `show_pipeline` view |
| Record cards | "Open Acme" · "Show the Acme pilot deal" | `show_company`, `show_contact`, `show_deal` views |
| Products & deal value | "Add 10 Seat licences to the pilot" | `add_line_item`; the deal amount is recomputed from its lines |
| Log interactions | "Log a call with Jane: pricing is a concern" | `log_activity` (embedded for search; updates `lastContactedAt`) |
| Semantic search | "Which conversations mentioned budget worries?" | `search_activities` |
| Tasks | "Remind me to send the quote Friday" · "What's due this week?" | `save_task`, `list_tasks`, `show_tasks` view |
| Tags | "Tag Acme as enterprise" · "List enterprise accounts" | `tags` on companies, contacts and deals |
| **Notes → CRM** | paste meeting notes or an email thread | `notes-intake` workflow |
| **Pipeline review** | "Review my pipeline" | `pipeline-review` workflow |
| **Account research** | "Research Acme before my call" | `account-research` workflow (Google Search grounding, with sources) |
| History | "What did the last pipeline review say?" | `recent_runs` |

Approvals:

- Creates and updates run without asking (tier `t2`).
- Deletes always show an approval card (ceiling `t1`).
- Every workflow pauses with an Approve / Reject card before it writes. A
  rejection writes nothing and is recorded.

## Layout

```
elan.yaml                     the deploy contract: 4 targets in the crm-core pod group, crm-views in its own pod
agentdb/schema.graphql        8 tables: Company Contact Deal Activity Task Product DealLineItem WorkflowRun
agentdb/operations/*.graphql  46 named operations, every one filtered on $userId
agentdb/sdk/{python,node}/    GENERATED clients (agentdb_client, @elan-crm/agentdb-client): commit, never edit
agents/crm_assistant/         the agent: one module per entity, callbacks.py fills the views
workflows/notes_intake/       extract (model) → match (code) → approve → apply
workflows/pipeline_review/    load → flag (code) → score (model) → approve → apply
workflows/account_research/   resolve → profile ‖ news (grounded search) → synthesize → approve → apply
mcp_servers/crm_views/        five MCP App views; no I/O, all data arrives in the call's arguments
shared/                       crmdb.py, llm.py and gate.py: the source of the copies in each target
evals/crm_assistant/          rubric-judged cases; environment.json simulates every tool that acts
tests/                        in-memory AgentDB fake and tests for scoping, records, the agent and each workflow
```

### `shared/` is copied, not imported

The image contains only `agents/` and `workflows/`, so a target cannot import from
`shared/`. Each target holds its own copy, which starts with a `# COPIED from shared/…`
header. Edit the file in `shared/`, then run:

```bash
.venv/bin/python scripts/sync_shared.py
```

`tests/test_shared_copies.py` fails if a copy is out of date. When copies change,
bump the `MANIFEST.version` of every target that received one.

## Working on it

```bash
elan env                                  # runtime + generated client into .venv (add --evals for the evaluator)
uv pip install --python .venv/bin/python pytest pytest-asyncio graphql-core
elan adk web                              # run locally; needs GOOGLE_API_KEY in .env
```

After a change to the schema or operations:

```bash
elan agentdb validate --strict            # offline; also catches a stale SDK
elan agentdb generate                     # regenerate both clients, then commit them
```

Before every commit:

```bash
elan validate                             # elan.yaml against every MANIFEST, plus the eval suites
.venv/bin/python -m pytest -q tests       # no model, no network
elan eval validate
```

The views test needs FastMCP 4, which cannot be installed beside ADK. It skips
in `.venv`. To run it:

```bash
uv run --no-project --with 'fastmcp>=4,<5' --with pytest --with pytest-asyncio --with pyyaml \
  python -m pytest -q -p no:cacheprovider tests/test_views.py
```

Bump a target's `MANIFEST.version` whenever you change it. For `crm-views`,
also bump the view URI (`…-v1` → `…-v2`) when the markup changes, because agents
cache a view until their pod restarts.

## Deploying

```bash
git push                                  # elan deploy builds the PUSHED commit
elan deploy
elan status <deployment-id>               # then: elan logs <deployment-id>
elan agentdb plan                         # after the first deploy: writes agentdb.lock.json; commit it
```

## Known limitations

- **Semantic search can be crowded out.** The generated search function ranks
  the nearest `matchCount` (200) activities across *all* users first, and only
  then applies the `userId` filter. No other user's rows are returned, but in a
  large shared database your own matches can fall outside the 200.
- **Nothing runs on a timer.** Elan has no scheduler, so a pipeline review runs
  only when you ask for one or launch it from the console.
- **Deal amount is kept by the tools.** AgentDB has no triggers. Once a deal has
  line items, its amount is recomputed by `add_line_item` and `remove_line_item`,
  and `save_deal` refuses an amount you type.
- **Evals use simulated writes.** Every tool that acts is answered by
  `environment.json`. The read tools run for real against the eval's
  (empty) user, so the cases are judged by rubrics, not by expected replies.

## Later

- **A Next.js app** in `web/`. It uses `@elan-crm/agentdb-client` on the server
  only and passes the signed-in user's id. Before it ships, set `agentdb.adhoc: false` in
  `elan.yaml` so that only the named operations can run.
- **A public MCP tools server**, once per-user identity through `expose: public`
  is confirmed.

# crm

Google ADK agents and workflows that the Elan platform builds, deploys and runs.
This repository holds only agent code and one deploy contract. The platform
supplies the image, the infrastructure and the pipeline, so there is no
Dockerfile, Kubernetes manifest, Terraform or CI workflow here, and none should
be added.

## Documentation

This platform's documentation is at https://np.openelan.ai/app/docs. Read the page for
what you are changing before guessing at an API.

- https://np.openelan.ai/app/llms.txt indexes every page, one line each.
- https://np.openelan.ai/app/llms-full.txt holds every page in one file,
  written for a model.

## Layout

- `elan.yaml` is the deploy contract: the tenant, the project, the source
  repository, every target, and what each is given — resources, scaling, model
  keys, secrets, egress. The platform reads it without running your code.
- `agents/<module>/agent.py` and `workflows/<module>/workflow.py` are one target
  each. Every one exports `MANIFEST` (slug, version, model, tools, limits,
  price) and `build(ctx)`, which returns the ADK agent or `google.adk.Workflow`.
- `evals/<module>/` holds an agent's eval suite, named after its module, as
  ADK's own files: `*.evalset.json` (the cases), `test_config.json` (metrics,
  thresholds, judges, rubrics) and `environment.json` (what answers a tool that
  acts). It ships in the image with the next deploy.
- `.env` holds local settings and the model key, for `elan adk web` only. It is
  git-ignored and a deployed pod never reads it.

## Commands

```bash
elan validate                   # elan.yaml against every MANIFEST, both ways
elan adk web                    # run the agents locally, behind the platform's plugins
elan new agent <slug>           # add a target: writes the module AND declares it
elan new workflow <slug>
elan deploy                     # builds the PUSHED commit, not the working tree
elan status <deployment-id>     # the phase a deploy reached, and why it stopped
elan logs <deployment-id>       # the build output
elan invoke <slug> --text "..." # talk to a deployed agent
elan runs [<slug>]              # recent runs of agents and workflows (free)
elan trace <invocation>         # one run: time, tokens, tools, a workflow's nodes
elan resources                  # pods, CPU and memory running now
elan analytics [<slug>]         # runs, latency, tokens, revenue over a range
elan usage                      # balance and what the platform charged
elan secret ls                  # which secrets are set, names only
elan eval validate              # every eval suite, under the platform's rules
elan eval run <slug>            # run an agent's suite locally, on your own key
elan eval run <slug> --remote   # run the DEPLOYED suite on the platform (charged)
elan eval runs <slug>           # its runs on the platform, newest first (free)
```

## Rules

- **Run `elan` with `--json` and read the document; never parse its text.**
  Every command takes it, and a refusal is `{"error", "exit"}` on stderr.
  `elan commands --json` lists every command, its arguments and its effect:
  `read` and `local` are free, the rest change or cost something.
- **Add a target with `elan new`, never by hand.** A module missing from
  `elan.yaml`, or an entry with no module, is refused at deploy.
- **Bump `MANIFEST.version` whenever you change a target.** A deploy refuses a
  target whose code changed under an unchanged version.
- **Run `elan validate` before every commit** and fix everything it reports.
- **Commit and push before `elan deploy`.** It builds the remote commit.
- **No secret value goes in any file** — not `elan.yaml`, a MANIFEST, code or a
  commit. A person sets the value with `elan secret set`; `elan.yaml` names it
  under a target's `secrets:`; code reads `os.environ["..."]`. Never read,
  print or edit `.env`.
- **Use the platform's variable names.** The model key is `GOOGLE_API_KEY`
  because `llm.keys` in `elan.yaml` resolves to it; an invented name works
  locally and reads nothing once deployed.
- **Keep everything a target imports inside its own directory.** The image is
  built from `agents/` and `workflows/` only; a `lib/` at the root is gone in
  the pod.
- **Never list `agentkit-*` packages in a `pyproject.toml`.** The runtime image
  carries ADK and the platform's packages; add one only for libraries beyond
  those.
- **Declare every tool that acts in `MANIFEST.actions`.** An undeclared tool is
  not governed by autonomy policy, so it runs without anybody being asked.
- **Slugs are identity.** 5 to 16 characters, lowercase letters, digits and
  single hyphens, starting with a letter. Renaming one makes a new agent.

## This project

- **Data is private per user.** Every AgentDB table has `userId`, and every
  operation in `agentdb/operations/` takes `$userId` and filters on it,
  including nested connections. `tests/test_operations.py` refuses one that
  doesn't. Tools and workflow nodes get the id from the session through
  `crmdb.user_of(ctx)`, never as an argument or a launch input.
- **The id of a record to link is checked first.** Before a write that links
  a record, pass its id through `crmdb.owned(...)`.
- **After changing the schema or operations**, run `elan agentdb validate --strict`,
  then `elan agentdb generate`, and commit `agentdb/sdk/`. Never edit the
  generated clients.
- **Edit `shared/`, never a `crmdb.py`, `llm.py` or `gate.py` inside a target.**
  Then run `.venv/bin/python scripts/sync_shared.py` and bump the version of
  every target that received a copy.
- **Workflows write only after approval.** The pattern is approve (`yield RequestInput`) →
  `gate.decide` → apply, and apply checks `WorkflowRun` by invocation id first,
  so a replayed resume writes nothing twice. Keep routing and matching in code;
  models only extract, score and summarise.
- **A scheduled run was approved on its schedule's card.** An approve node checks
  `await gate.scheduled(WORKFLOW)` first; if it returns a schedule, it yields
  `gate.schedule_decision(...)` in place of the `RequestInput`. "Scheduled" comes
  only from `run_details()` (through `agentkit_core.context.current_security()`),
  never from a `sched-` session id. A workflow joins `SCHEDULABLE` in the agent
  only if it is safe to run unattended. Deletes never go in
  `Scheduling.unattended_tools`.
- **Declare every new tool that writes** in the agent's `WRITES` list
  (ceiling `t2`). Every new tool that deletes goes in `DELETES` (ceiling `t1`).
  Then simulate it in `evals/crm_assistant/environment.json`.
- **A view has three parts.** It needs:
  - a tool in `mcp_servers/crm_views/server.py`, whose data arguments default to empty
  - a render function in its one HTML document, built with `textContent` only
  - a filler in `agents/crm_assistant/callbacks.py`, plus its name in `VIEW_TOOLS`

  A button only sends a sentence through `ui/message`. When the markup changes,
  move every view URI to a new `-vN` and bump the server's version.
- **Workflow inputs come in two shapes.** Read them with `crmdb.launch_inputs(node_input, ...)`:
  a task launch sends them as JSON in `node_input`, a form launch puts them in state.
  Don't declare an enum input the model must spell exactly; take a string and
  normalise it in code.
- **Tests:** `.venv/bin/python -m pytest -q tests`, with no model and no network.
  `tests/test_view_rendering.py` draws every view in Node.
  `tests/test_views.py` needs FastMCP; the README has the command.
- **Eval cases are judged by rubrics only**, in five sets (`basics`, `views`,
  `workflows`, `scheduling`, `safety`), against an empty CRM with every write simulated.
  `tests/test_evals.py` fails on a rubric that names a tool or argument that
  doesn't exist, so run it with `elan eval validate` after renaming a tool.

## Evals

The evals guide in the documentation compares the three kinds — offline
suites, replays of real conversations, live scoring — and says what a drop in
each means. Read it before changing a suite.

- **Evals run agents.** Test a workflow through an agent that calls it; a suite
  named after a workflow matches nothing and the platform will not run it.
- **Run `elan eval validate` before committing a suite**, and fix what it
  reports: a misspelled metric is loaded silently and measures nothing.
- **Every judge model must be in that agent's `llm.models`**, with its
  provider's key in `llm.keys`; the pod can reach no other provider.
- **Every tool in `MANIFEST.actions` must be simulated in `environment.json`**,
  or the platform refuses the suite. An eval runs the agent for real, so an
  unsimulated tool that sends or charges would do so.
- **An agent whose tools need a person's connected account cannot run a suite
  or a replay on the platform** (an eval runs as nobody). Use live scoring.
- **Never write an expected reply by guessing.** Record one in `elan adk web`,
  or pull real conversations with `elan eval pull`; `elan eval generate` writes
  scenarios judged by rubrics, never expected replies.
- **A remote run evaluates the suite as deployed**, not the working tree:
  commit, push and deploy first.
- **Evals on the platform cost money**: each evaluated case is charged. Ask
  before a remote run, an experiment, a schedule or live scoring.

## ADK behavior that surprises people

- The graph class is `google.adk.Workflow`. ADK's docs describe a `GraphAgent`
  that does not ship.
- A workflow node receives the previous node's output, so put model nodes at
  the end: a model between two function nodes hands the second a sentence.
- Call a sibling workflow or agent as a tool with
  `ToolBinding(kind="workflow" | "agent", ref="<slug>")` in `tools`, then
  `ctx.tools()`. The tool is named after the slug with `-` as `_`. It runs in
  the caller's pod, so its model must be in the caller's `llm.models` and its
  `own` credentials filled by the caller's secrets; `elan validate` checks both.
  A workflow called that way returns its terminal output to the caller.
- Add `mode="task"` to a workflow binding to launch it as its own run instead:
  it runs in its own pod, is recorded with its own timeline, may pause for a
  person, and its terminal output reaches the agent later as the tool's answer
  (the model is told it started). The wait is bounded by the agent's
  `limits.tool_deadline_s`.
- `node_input` is a reserved parameter name, and an optional declared input
  must still be present in session state.
- A paused run emits no `finished` event; a client waiting for one waits out
  its whole timeout.
- To test with no model access, register a fake model in ADK's `LLMRegistry`
  and select it with `MODEL_OVERRIDE`; the building-an-agent guide has the
  recipe. `AGENTKIT_ENV=local`, already in `.env`, is what permits it.

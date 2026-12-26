"""Account Research — account-research: research one company, update it, and brief the user.

    START -> resolve (code: the user's own company, by domain or name)
          -> {AMBIGUOUS: ambiguous, DEFAULT: research}
    research -> (profile | news)   parallel Google Search grounded calls
          -> gather (JoinNode) -> synthesize (model: structured fields, tags,
                                              talking points)
          -> approve (records the proposal; PAUSES for Approve / Reject)
          -> decide (code) -> {APPROVED: apply, DEFAULT: rejected}

apply updates (or, for a company the CRM does not have yet, creates) the company,
stamps researchedAt, and logs a NOTE activity with the summary, talking points
and sources. The brief is the answer either way; approval decides only what is
written. Every read and write is the session user's own.

crm-assistant can schedule it ("refresh my research on Acme every month"). A
scheduled run was approved on the schedule's card, so it writes without pausing
(gate.scheduled).

Google Search grounding goes to the model provider's own host, so this needs no
egress rule. Its sources are kept with the result and in the logged note.
"""

from __future__ import annotations

from typing import Any

from agentkit_core.manifest import Billing, Limits, WorkflowInput, WorkflowManifest
from google.adk.events.event import Event
from google.adk.workflow import DEFAULT_ROUTE, START, FunctionNode, JoinNode, Workflow

from . import crmdb, gate, llm
from .research import (
    NEWS_SYSTEM,
    PROFILE_SYSTEM,
    SYNTH_SCHEMA,
    SYNTH_SYSTEM,
    news_prompt,
    profile_prompt,
    proposed_changes,
)

WORKFLOW = "account-research"

MANIFEST = WorkflowManifest(
    slug="account-research",
    version="0.1.2",
    display_name="Account Research",
    description=("Researches one company with Google Search: profile, recent news and buying "
                 "signals. Proposes updates to the company record and logs a call brief with "
                 "talking points and sources, after your approval."),
    limits=Limits(max_concurrent=2, max_llm_calls=10, timeout_s=600),
    billing=Billing(unbilled=True),
    max_concurrency=2,
    resumable=True,
    inputs=[
        WorkflowInput(name="company", label="Company name or domain", type="string",
                      help="One of your companies, or a new one, e.g. \"Acme\" or \"acme.com\"."),
    ],
)


async def resolve(ctx, node_input: Any, company: str = "") -> Event:
    """Which of the user's companies this is: exact domain, then exact name, then
    a single partial match. Several partial matches are refused, not guessed."""
    user = crmdb.user_of(ctx)
    given, free_text = crmdb.launch_inputs(node_input, company=company)
    query = (str(given["company"] or "") or free_text).strip()
    if not query:
        return Event(route=["AMBIGUOUS"], output={"query": "", "candidates": [],
                                                  "reason": "say which company to research"})
    domain = crmdb.domain_of(query) if "." in query else None
    found = None
    if domain:
        found = crmdb.first_node(await crmdb.call("find_company_by_domain", user_id=user,
                                                  domain=domain), "companyCollection")
    if not found:
        matches = crmdb.nodes(await crmdb.call("list_companies", user_id=user,
                                               search=crmdb.like(query), first=10),
                              "companyCollection")
        exact = [c for c in matches if c["name"].strip().lower() == query.lower()]
        if len(exact) == 1 or len(matches) == 1:
            found = (exact or matches)[0]
        elif len(matches) > 1:
            return Event(route=["AMBIGUOUS"], output={
                "query": query, "reason": "several of your companies match",
                "candidates": [{"id": c["id"], "name": c["name"], "domain": c.get("domain")}
                               for c in matches]})
    return Event(route=["RESEARCH"], output={"query": query, "company": found})


async def ambiguous(ctx, node_input: dict[str, Any]) -> dict[str, Any]:
    return {"status": "needs_clarification", **node_input}


async def start_research(ctx, node_input: dict[str, Any]) -> dict[str, Any]:
    """Pass the resolved company to both searches."""
    return node_input


async def profile(ctx, node_input: dict[str, Any]) -> dict[str, Any]:
    known = node_input.get("company")
    data, sources = await llm.grounded_search(profile_prompt(node_input["query"], known),
                                              system=PROFILE_SYSTEM)
    return {"profile": data if isinstance(data, dict) else {}, "sources": sources,
            "query": node_input["query"], "company": known}


async def news(ctx, node_input: dict[str, Any]) -> dict[str, Any]:
    data, sources = await llm.grounded_search(news_prompt(node_input["query"],
                                                          node_input.get("company")),
                                              system=NEWS_SYSTEM)
    return {"news": data if isinstance(data, dict) else {}, "sources": sources}


async def synthesize(ctx, node_input: dict[str, Any]) -> dict[str, Any]:
    """Merge both branches (the JoinNode hands them over keyed by node name)."""
    prof = node_input.get("profile") or {}
    new = node_input.get("news") or {}
    existing = prof.get("company")
    merged = await llm.generate_json(
        f"Company profile:\n{prof.get('profile')}\n\nRecent news and signals:\n{new.get('news')}",
        SYNTH_SCHEMA, system=SYNTH_SYSTEM)
    merged = merged if isinstance(merged, dict) else {}
    profile_fields = {k: v for k, v in (prof.get("profile") or {}).items() if isinstance(v, str)}
    fields = {**profile_fields, **{k: v for k, v in (merged.get("fields") or {}).items() if v}}
    sources = []
    for s in (prof.get("sources") or []) + (new.get("sources") or []):
        if s.get("url") and all(x["url"] != s["url"] for x in sources):
            sources.append(s)
    name = (existing or {}).get("name") or (fields.get("name") or prof.get("query") or "").strip()
    return {
        "companyId": (existing or {}).get("id"), "name": name,
        "changes": proposed_changes(existing, fields, merged.get("tags") or []),
        "summary": (merged.get("summary") or "").strip(),
        "talkingPoints": [t for t in merged.get("talking_points") or [] if t][:5],
        "news": ((new.get("news") or {}).get("news") or [])[:5],
        "sources": sources[:10],
    }


async def approve(ctx, node_input: dict[str, Any]):
    user = crmdb.user_of(ctx)
    await crmdb.start_run(user, WORKFLOW, ctx.invocation_id, status="PROPOSED", proposal=node_input,
                          input={"company": node_input["name"]})
    schedule = await gate.scheduled(WORKFLOW)
    if schedule is not None:
        yield gate.schedule_decision(schedule)
        return
    verb = "Update" if node_input.get("companyId") else "Create"
    fields = [(column, f"{c.get('from') or '—'} → {c['to']}")
              for column, c in node_input["changes"].items()]
    fields += [("Talking point", t) for t in node_input["talkingPoints"][:3]]
    yield gate.request_approval(
        title=f"{verb} {node_input['name']} from research?",
        body=(f"{len(node_input['changes'])} field change(s), plus a research note with "
              f"{len(node_input['talkingPoints'])} talking point(s) and "
              f"{len(node_input['sources'])} source(s)."),
        fields=fields, payload={"summary": node_input["summary"]})


def _note(p: dict[str, Any]) -> str:
    lines = [p.get("summary") or "", "", "Talking points:"]
    lines += [f"- {t}" for t in p.get("talkingPoints") or []]
    if p.get("news"):
        lines += ["", "Recent news:"]
        lines += [f"- {n.get('date') or ''} {n.get('headline') or ''}".strip() for n in p["news"]]
    if p.get("sources"):
        lines += ["", "Sources:"] + [f"- {s.get('title') or s['url']}: {s['url']}" for s in p["sources"]]
    return "\n".join(lines).strip()


async def apply(ctx, node_input: Any) -> dict[str, Any]:
    user = crmdb.user_of(ctx)
    done = await crmdb.already_applied(user, ctx.invocation_id)
    if done is not None:
        return {**done, "status": "applied"}
    p = ((await crmdb.run_of(user, ctx.invocation_id)) or {}).get("proposal") or {}
    values = {column: c["to"] for column, c in (p.get("changes") or {}).items()}
    try:
        company_id = p.get("companyId")
        if company_id:
            await crmdb.call("update_company", user_id=user, id=company_id,
                             set={**values, "researchedAt": crmdb.now(), "updatedAt": crmdb.now()})
        else:
            existing = None
            if values.get("domain"):
                existing = crmdb.first_node(await crmdb.call(
                    "find_company_by_domain", user_id=user, domain=values["domain"]),
                    "companyCollection")
            if existing:
                company_id = existing["id"]
                await crmdb.call("update_company", user_id=user, id=company_id,
                                 set={**values, "researchedAt": crmdb.now(), "updatedAt": crmdb.now()})
            else:
                rows = crmdb.records(await crmdb.call("add_companies", objects=[crmdb.clean({
                    "userId": user, "name": p["name"], **values, "researchedAt": crmdb.now()})]),
                    "insertIntoCompanyCollection")
                company_id = rows[0]["id"] if rows else None
        await crmdb.write_activity(user, type="NOTE", subject=f"Account research: {p['name']}",
                                   body=_note(p), company_id=company_id or "", source="research")
    except crmdb.CrmError as error:
        result = {"status": "failed", "error": str(error)}
        await crmdb.finish_run(user, ctx.invocation_id, status="FAILED", result=result)
        return result
    result = {"status": "applied", "companyId": company_id, "name": p.get("name"),
              "updated": sorted(values), "summary": p.get("summary"),
              "talkingPoints": p.get("talkingPoints"), "sources": p.get("sources")}
    await crmdb.finish_run(user, ctx.invocation_id, status="APPLIED", result=result)
    return result


async def rejected(ctx, node_input: Any) -> dict[str, Any]:
    user = crmdb.user_of(ctx)
    p = ((await crmdb.run_of(user, ctx.invocation_id)) or {}).get("proposal") or {}
    result = {"status": "rejected", "name": p.get("name"), "summary": p.get("summary"),
              "talkingPoints": p.get("talkingPoints"), "sources": p.get("sources")}
    await crmdb.finish_run(user, ctx.invocation_id, status="REJECTED", result=result)
    return result


def build(ctx) -> Workflow:
    resolve_node = FunctionNode(name="resolve", func=resolve)
    ambiguous_node = FunctionNode(name="ambiguous", func=ambiguous)
    research_node = FunctionNode(name="research", func=start_research)
    profile_node = FunctionNode(name="profile", func=profile)
    news_node = FunctionNode(name="news", func=news)
    gather = JoinNode(name="gather")
    synth_node = FunctionNode(name="synthesize", func=synthesize)
    approve_node = FunctionNode(name="approve", func=approve)
    decide_node = FunctionNode(name="decide", func=gate.decide)
    apply_node = FunctionNode(name="apply", func=apply)
    rejected_node = FunctionNode(name="rejected", func=rejected)
    return Workflow(
        name="account_research",
        state_schema=ctx.state_schema(),
        edges=[
            (START, resolve_node),
            (resolve_node, {"AMBIGUOUS": ambiguous_node, DEFAULT_ROUTE: research_node}),
            # A tuple is a parallel fan-out; the JoinNode waits for both searches.
            # Nothing between `research` and the join routes, so both always fire
            # and the join cannot deadlock.
            (research_node, (profile_node, news_node), gather),
            (gather, synth_node, approve_node, decide_node),
            (decide_node, {gate.APPROVED: apply_node, DEFAULT_ROUTE: rejected_node}),
        ],
    )

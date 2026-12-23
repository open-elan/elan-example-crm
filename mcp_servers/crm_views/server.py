"""CRM Views — crm-views: the CRM's MCP App views, drawn inside the Playground chat.

Five views, one self-contained document (inline CSS and JS, nothing external,
so the host's deny-by-default CSP never blanks it):

    show_pipeline   the board: one column per stage, deal cards, stage totals
    show_company    a company card: fields, tags, contacts, deals, tasks, timeline
    show_contact    a contact card: fields, company, deals, tasks, timeline
    show_deal       a deal card: stage, line items and total, contact, tasks, timeline
    show_tasks      the task list: overdue, due soon, later, (done)

THE RECORDS ARE NOT TYPED BY THE MODEL. crm-assistant's before-tool callback
reads them from the project's AgentDB, as the session's user, and writes them
into the call's arguments (`deals`, `company`, `contact`, `deal`, `tasks`). This
server does no I/O itself; those arguments default to empty so the model leaves
them out.

Buttons only send a sentence into the conversation (`ui/message`), e.g. "Move
deal 'Acme pilot' (id …) to NEGOTIATION"; the agent then acts on it through its
declared tools. A view cannot write anything itself. Every node is built with
textContent.

Served at /mcp/<tenant>/<project>/crm-views, `expose: project`.
"""

from __future__ import annotations

from typing import Any

from fastmcp import FastMCP

MANIFEST = {
    "slug": "crm-views",
    # Bump on every change: the deploy refuses a changed server whose version did not move.
    "version": "0.1.0",
    "display_name": "CRM Views",
    "description": "MCP App views for the CRM: the pipeline board, company, contact and deal "
                   "cards, and the task list.",
    "auth": "platform",
}

VIEW_MIME = "text/html;profile=mcp-app"
# VERSIONED: an agent fetches a view once and keeps it until its pod restarts,
# so changed markup needs a new URI (and a new MANIFEST version).
VIEW_PIPELINE = "ui://crm-views/pipeline-v1"
VIEW_COMPANY = "ui://crm-views/company-v1"
VIEW_CONTACT = "ui://crm-views/contact-v1"
VIEW_DEAL = "ui://crm-views/deal-v1"
VIEW_TASKS = "ui://crm-views/tasks-v1"
MODES = {VIEW_PIPELINE: "pipeline", VIEW_COMPANY: "company", VIEW_CONTACT: "contact",
         VIEW_DEAL: "deal", VIEW_TASKS: "tasks"}
MAX_DEALS = 300
MAX_TASKS = 100


def show_pipeline(include_closed: bool = False,
                  deals: list[dict[str, Any]] = [],  # noqa: B006
                  stages: list[str] = []) -> dict:  # noqa: B006
    """Show the user's pipeline as a board: a column per stage with its deals and
    totals. Pass include_closed=True to add the WON and LOST columns. The deals are
    filled in automatically."""
    return {"view": "pipeline", "deals": list(deals)[:MAX_DEALS], "stages": list(stages),
            "includeClosed": include_closed}


def show_company(company_id: str, company: dict[str, Any] = {}) -> dict:  # noqa: B006
    """Show one company as a card: its details, tags, contacts, deals, open tasks and
    latest activities. Pass only company_id (from find_companies)."""
    return {"view": "company", "company": dict(company)}


def show_contact(contact_id: str, contact: dict[str, Any] = {}) -> dict:  # noqa: B006
    """Show one contact as a card: their details, company, deals, open tasks and latest
    activities. Pass only contact_id (from find_contacts)."""
    return {"view": "contact", "contact": dict(contact)}


def show_deal(deal_id: str, deal: dict[str, Any] = {}) -> dict:  # noqa: B006
    """Show one deal as a card: its stage, amount and line items, company, primary
    contact, open tasks and latest activities. Pass only deal_id (from list_deals)."""
    return {"view": "deal", "deal": dict(deal)}


def show_tasks(due: str = "", include_done: bool = False,
               tasks: list[dict[str, Any]] = [],  # noqa: B006
               now: str = "") -> dict:
    """Show the user's tasks grouped as overdue, due soon and later. due: "" for every
    open task, or "overdue", "today" or "week". include_done=True adds finished ones.
    The tasks are filled in automatically."""
    return {"view": "tasks", "due": due, "tasks": list(tasks)[:MAX_TASKS], "now": now,
            "includeDone": include_done}


def build() -> FastMCP:
    """Return the server. NO I/O HERE: the build calls this with no network to list the tools."""
    server = FastMCP("CRM Views")
    server.tool(meta={"ui": {"resourceUri": VIEW_PIPELINE}})(show_pipeline)
    server.tool(meta={"ui": {"resourceUri": VIEW_COMPANY}})(show_company)
    server.tool(meta={"ui": {"resourceUri": VIEW_CONTACT}})(show_contact)
    server.tool(meta={"ui": {"resourceUri": VIEW_DEAL}})(show_deal)
    server.tool(meta={"ui": {"resourceUri": VIEW_TASKS}})(show_tasks)
    for uri, mode in MODES.items():
        server.resource(uri, mime_type=VIEW_MIME, name=f"view-{mode}", meta={
            "ui": {"csp": {"connectDomains": [], "resourceDomains": []}}})(_document(mode))
    return server


def view_html(mode: str) -> str:
    return VIEW_HTML.replace("__MODE__", mode)


def _document(mode: str):
    def document() -> str:
        return view_html(mode)
    document.__name__ = f"view_{mode}"
    return document


# THE VIEW. One document for all five modes; __MODE__ is replaced per resource.
# The script is not optional: without `initialized` the host never sends the
# tool's result, and without `size-changed` the frame stays at its fallback height.
VIEW_HTML = r"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><title>CRM</title>
<style>
  :root { color-scheme: light dark;
    --bg: #ffffff; --panel: #f6f7f9; --line: #e3e6ea; --ink: #1b1f24; --muted: #66707a;
    --accent: #3559e0; --good: #1f8a4c; --warn: #b26a00; --bad: #c2361d; }
  @media (prefers-color-scheme: dark) { :root {
    --bg: #15181c; --panel: #1d2126; --line: #2c3238; --ink: #e8eaed; --muted: #9aa3ad;
    --accent: #7d97ff; --good: #4cc27f; --warn: #e0a040; --bad: #ff7a63; } }
  * { box-sizing: border-box; }
  body { margin: 0; padding: 12px 14px; background: var(--bg); color: var(--ink);
         font: 13px/1.45 system-ui, -apple-system, "Segoe UI", sans-serif; }
  h1 { font-size: 16px; margin: 0 0 2px; } h2 { font-size: 13px; margin: 14px 0 6px; color: var(--muted);
       text-transform: uppercase; letter-spacing: .04em; font-weight: 600; }
  .sub { color: var(--muted); margin-bottom: 8px; }
  .row { display: flex; gap: 8px; align-items: center; flex-wrap: wrap; }
  .tag { display: inline-block; padding: 0 7px; border-radius: 9px; background: var(--panel);
         border: 1px solid var(--line); color: var(--muted); font-size: 11px; }
  .badge { display: inline-block; padding: 0 6px; border-radius: 4px; font-size: 11px; font-weight: 600; }
  .risk-low { background: color-mix(in srgb, var(--good) 15%, transparent); color: var(--good); }
  .risk-mid { background: color-mix(in srgb, var(--warn) 18%, transparent); color: var(--warn); }
  .risk-high { background: color-mix(in srgb, var(--bad) 15%, transparent); color: var(--bad); }
  button { font: inherit; font-size: 12px; padding: 2px 9px; border-radius: 6px; cursor: pointer;
           border: 1px solid var(--line); background: var(--panel); color: var(--ink); }
  button:hover { border-color: var(--accent); color: var(--accent); }
  button.primary { background: var(--accent); border-color: var(--accent); color: #fff; }
  select { font: inherit; font-size: 12px; border-radius: 6px; border: 1px solid var(--line);
           background: var(--panel); color: var(--ink); padding: 1px 4px; }
  .board { display: grid; grid-auto-flow: column; grid-auto-columns: minmax(170px, 1fr); gap: 8px;
           overflow-x: auto; padding-bottom: 4px; }
  .col { background: var(--panel); border: 1px solid var(--line); border-radius: 8px; padding: 8px;
         min-height: 80px; }
  .col h3 { margin: 0; font-size: 12px; display: flex; justify-content: space-between; }
  .col .sum { color: var(--muted); font-size: 11px; margin-bottom: 6px; }
  .card { background: var(--bg); border: 1px solid var(--line); border-radius: 7px; padding: 7px 8px;
          margin-top: 6px; }
  .card .name { font-weight: 600; cursor: pointer; } .card .name:hover { color: var(--accent); }
  .card .meta { color: var(--muted); font-size: 11.5px; }
  .grid { display: grid; grid-template-columns: max-content 1fr; gap: 3px 12px; margin-top: 6px; }
  .grid .k { color: var(--muted); }
  table { width: 100%; border-collapse: collapse; margin-top: 4px; }
  th, td { text-align: left; padding: 4px 6px; border-bottom: 1px solid var(--line); vertical-align: top; }
  th { color: var(--muted); font-weight: 600; font-size: 11.5px; }
  td.num, th.num { text-align: right; font-variant-numeric: tabular-nums; }
  .link { cursor: pointer; color: var(--accent); }
  .timeline .item { border-left: 2px solid var(--line); padding: 2px 0 6px 10px; margin-left: 4px; }
  .timeline .when { color: var(--muted); font-size: 11.5px; }
  .body { white-space: pre-wrap; color: var(--ink); margin-top: 2px; max-height: 7.5em; overflow: hidden; }
  .empty { color: var(--muted); font-style: italic; padding: 6px 0; }
  .overdue { color: var(--bad); font-weight: 600; }
  .total { font-weight: 700; }
</style></head>
<body><div id="root"><div class="empty">Loading…</div></div>
<script>
(function () {
  var MODE = "__MODE__";
  var STAGES = ["LEAD", "QUALIFIED", "PROPOSAL", "NEGOTIATION", "WON", "LOST"];
  function send(m) { parent.postMessage(m, "*"); }
  function notify(method, params) { send({ jsonrpc: "2.0", method: method, params: params || {} }); }
  var last = 0;
  function size() {
    var h = Math.ceil(document.documentElement.scrollHeight);
    if (h !== last) { last = h; notify("ui/notifications/size-changed", { height: h }); }
  }
  function ask(text) {
    send({ jsonrpc: "2.0", id: "msg-" + Date.now(), method: "ui/message",
           params: { role: "user", content: { type: "text", text: text } } });
  }
  function el(tag, cls, text) {
    var n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text !== undefined && text !== null) n.textContent = String(text);
    return n;
  }
  function add(parent) { for (var i = 1; i < arguments.length; i++) if (arguments[i]) parent.appendChild(arguments[i]); return parent; }
  function button(label, text, primary) {
    var b = el("button", primary ? "primary" : "", label);
    b.addEventListener("click", function () { ask(text); });
    return b;
  }
  function money(amount, currency) {
    var n = Number(amount || 0);
    try { return new Intl.NumberFormat(undefined, { style: "currency", currency: currency || "USD",
                                                    maximumFractionDigits: 0 }).format(n); }
    catch (e) { return (currency || "") + " " + n.toFixed(0); }
  }
  function day(iso) {
    if (!iso) return "";
    var d = new Date(iso);
    return isNaN(d) ? String(iso) : d.toLocaleDateString(undefined, { day: "numeric", month: "short", year: "numeric" });
  }
  function person(p) { return p ? [p.firstName, p.lastName].filter(Boolean).join(" ") : ""; }
  function riskBadge(r) {
    if (r === null || r === undefined) return null;
    return el("span", "badge " + (r >= 70 ? "risk-high" : r >= 40 ? "risk-mid" : "risk-low"), "risk " + r);
  }
  function tags(list) {
    var row = el("div", "row");
    (list || []).forEach(function (t) { row.appendChild(el("span", "tag", t)); });
    return (list || []).length ? row : null;
  }
  function fields(pairs) {
    var g = el("div", "grid");
    pairs.forEach(function (p) {
      if (p[1] === undefined || p[1] === null || p[1] === "") return;
      add(g, el("div", "k", p[0]), el("div", "", p[1]));
    });
    return g;
  }
  function timeline(items) {
    var box = el("div", "timeline");
    if (!items || !items.length) return add(box, el("div", "empty", "No activity yet."));
    items.forEach(function (a) {
      var it = el("div", "item");
      add(it, el("div", "when", (a.type || "") + " · " + day(a.occurredAt) + (a.source && a.source !== "manual" ? " · " + a.source : "")),
              el("div", "", a.subject), a.body ? el("div", "body", a.body) : null);
      box.appendChild(it);
    });
    return box;
  }
  function taskTable(items, nowIso) {
    if (!items || !items.length) return el("div", "empty", "No open tasks.");
    var t = el("table"), head = el("tr");
    ["Task", "Due", "Priority", ""].forEach(function (h) { head.appendChild(el("th", "", h)); });
    t.appendChild(head);
    var now = nowIso ? new Date(nowIso) : new Date();
    items.forEach(function (k) {
      var tr = el("tr");
      var due = el("td", k.dueAt && new Date(k.dueAt) < now && k.status === "OPEN" ? "overdue" : "", day(k.dueAt) || "—");
      var act = el("td");
      if (k.status === "OPEN") act.appendChild(button("Done", "Mark task '" + k.title + "' (id " + k.id + ") done"));
      else act.appendChild(el("span", "tag", k.status));
      var what = el("td"); what.appendChild(el("div", "", k.title));
      var about = [k.deal && k.deal.name, k.company && k.company.name, person(k.contact)].filter(Boolean).join(" · ");
      if (about) what.appendChild(el("div", "sub", about));
      add(tr, what, due, el("td", "", k.priority || ""), act);
      t.appendChild(tr);
    });
    return t;
  }

  function pipeline(d) {
    var root = el("div");
    var deals = d.deals || [];
    var stages = (d.stages && d.stages.length) ? d.stages : STAGES.slice(0, 4);
    var open = deals.filter(function (x) { return x.stage !== "WON" && x.stage !== "LOST"; });
    var cur = (open[0] && open[0].currency) || "USD";
    var openTotal = open.reduce(function (s, x) { return s + (x.currency === cur ? Number(x.amount || 0) : 0); }, 0);
    add(root, el("h1", "", "Pipeline"),
        el("div", "sub", open.length + " open deal(s) · " + money(openTotal, cur) + " open"));
    if (!deals.length) {
      root.appendChild(el("div", "empty", "No deals yet. Ask me to create one."));
      return root;
    }
    var board = el("div", "board");
    stages.forEach(function (stage) {
      var col = el("div", "col");
      var inStage = deals.filter(function (x) { return x.stage === stage; });
      var total = inStage.reduce(function (s, x) { return s + Number(x.amount || 0); }, 0);
      var h = el("h3"); add(h, el("span", "", stage), el("span", "", String(inStage.length)));
      add(col, h, el("div", "sum", money(total, (inStage[0] && inStage[0].currency) || cur)));
      inStage.forEach(function (x) {
        var c = el("div", "card");
        var name = el("div", "name", x.name);
        name.addEventListener("click", function () { ask("Show the deal '" + x.name + "' (id " + x.id + ")"); });
        var meta = [x.company, money(x.amount, x.currency), x.expectedCloseDate ? "closes " + day(x.expectedCloseDate) : ""]
          .filter(Boolean).join(" · ");
        var row = el("div", "row");
        var sel = el("select");
        add(sel, el("option", "", "Move to…"));
        STAGES.forEach(function (s) { if (s !== stage) { var o = el("option", "", s); o.value = s; sel.appendChild(o); } });
        sel.addEventListener("change", function () {
          if (sel.value && sel.value !== "Move to…") ask("Move deal '" + x.name + "' (id " + x.id + ") to " + sel.value);
        });
        add(row, sel, riskBadge(x.riskScore));
        add(c, name, el("div", "meta", meta), row);
        col.appendChild(c);
      });
      if (!inStage.length) col.appendChild(el("div", "empty", "—"));
      board.appendChild(col);
    });
    return add(root, board);
  }

  function company(c) {
    var root = el("div");
    if (!c || !c.id) return add(root, el("div", "empty", "Company not found."));
    var title = el("div", "row"); add(title, el("h1", "", c.name), c.domain ? el("span", "tag", c.domain) : null);
    add(root, title, el("div", "sub", [c.industry, c.employeeRange && c.employeeRange + " people", [c.city, c.country].filter(Boolean).join(", ")].filter(Boolean).join(" · ")),
        tags(c.tags), c.description ? el("div", "", c.description) : null,
        fields([["Website", c.website], ["Phone", c.phone], ["Researched", day(c.researchedAt)]]));
    var actions = el("div", "row");
    add(actions, button("Research", "Research the company " + c.name + (c.domain ? " (" + c.domain + ")" : "")),
        button("Log a note", "Log a note on " + c.name + ": "), button("New deal", "Create a deal for " + c.name + " (company id " + c.id + ")"));
    actions.style.marginTop = "8px";
    root.appendChild(actions);
    root.appendChild(el("h2", "", "Contacts"));
    if (!(c.contacts || []).length) root.appendChild(el("div", "empty", "No contacts."));
    else {
      var t = el("table"); var hr = el("tr");
      ["Name", "Title", "Email", "Stage"].forEach(function (h) { hr.appendChild(el("th", "", h)); }); t.appendChild(hr);
      c.contacts.forEach(function (p) {
        var tr = el("tr"); var n = el("td", "link", person(p));
        n.addEventListener("click", function () { ask("Show contact " + person(p) + " (id " + p.id + ")"); });
        add(tr, n, el("td", "", p.title || ""), el("td", "", p.email || ""), el("td", "", p.lifecycleStage || ""));
        t.appendChild(tr);
      });
      root.appendChild(t);
    }
    root.appendChild(el("h2", "", "Deals"));
    root.appendChild(dealTable(c.deals));
    root.appendChild(el("h2", "", "Open tasks"));
    root.appendChild(taskTable(c.tasks));
    root.appendChild(el("h2", "", "Activity"));
    root.appendChild(timeline(c.activities));
    return root;
  }

  function dealTable(deals) {
    if (!deals || !deals.length) return el("div", "empty", "No deals.");
    var t = el("table"); var hr = el("tr");
    ["Deal", "Stage", "Amount", ""].forEach(function (h, i) { hr.appendChild(el("th", i === 2 ? "num" : "", h)); }); t.appendChild(hr);
    deals.forEach(function (x) {
      var tr = el("tr"); var n = el("td", "link", x.name);
      n.addEventListener("click", function () { ask("Show the deal '" + x.name + "' (id " + x.id + ")"); });
      var r = el("td"); add(r, riskBadge(x.riskScore));
      add(tr, n, el("td", "", x.stage), el("td", "num", money(x.amount, x.currency)), r);
      t.appendChild(tr);
    });
    return t;
  }

  function contact(p) {
    var root = el("div");
    if (!p || !p.id) return add(root, el("div", "empty", "Contact not found."));
    add(root, el("h1", "", person(p)),
        el("div", "sub", [p.title, p.company && p.company.name, p.lifecycleStage].filter(Boolean).join(" · ")),
        tags(p.tags),
        fields([["Email", p.email], ["Phone", p.phone], ["Source", p.source], ["Last contacted", day(p.lastContactedAt)]]));
    var actions = el("div", "row"); actions.style.marginTop = "8px";
    add(actions, button("Log a call", "Log a call with " + person(p) + " (contact id " + p.id + "): "),
        button("Follow-up task", "Create a follow-up task for " + person(p) + " (contact id " + p.id + ")"),
        p.company ? button("Open company", "Show company " + p.company.name + " (id " + p.company.id + ")") : null);
    root.appendChild(actions);
    root.appendChild(el("h2", "", "Deals")); root.appendChild(dealTable(p.deals));
    root.appendChild(el("h2", "", "Open tasks")); root.appendChild(taskTable(p.tasks));
    root.appendChild(el("h2", "", "Activity")); root.appendChild(timeline(p.activities));
    return root;
  }

  function deal(x) {
    var root = el("div");
    if (!x || !x.id) return add(root, el("div", "empty", "Deal not found."));
    var title = el("div", "row"); add(title, el("h1", "", x.name), el("span", "tag", x.stage), riskBadge(x.riskScore));
    add(root, title,
        el("div", "sub", [x.company && x.company.name, person(x.primaryContact), x.expectedCloseDate ? "closes " + day(x.expectedCloseDate) : ""].filter(Boolean).join(" · ")),
        tags(x.tags), x.riskNote ? el("div", "sub", "Risk: " + x.riskNote) : null,
        x.lostReason ? el("div", "sub", "Lost: " + x.lostReason) : null);
    var actions = el("div", "row"); actions.style.marginTop = "6px";
    var idx = STAGES.indexOf(x.stage);
    if (idx >= 0 && idx < 3) actions.appendChild(button("Advance to " + STAGES[idx + 1], "Move deal '" + x.name + "' (id " + x.id + ") to " + STAGES[idx + 1], true));
    if (x.stage !== "WON") actions.appendChild(button("Won", "Move deal '" + x.name + "' (id " + x.id + ") to WON"));
    if (x.stage !== "LOST") actions.appendChild(button("Lost", "Mark deal '" + x.name + "' (id " + x.id + ") as LOST. Reason: "));
    actions.appendChild(button("Add product", "Add a product to deal '" + x.name + "' (id " + x.id + "): "));
    root.appendChild(actions);
    root.appendChild(el("h2", "", "Line items"));
    var items = x.lineItems || [];
    if (!items.length) {
      root.appendChild(el("div", "", "Amount: " + money(x.amount, x.currency) + " (no line items)"));
    } else {
      var t = el("table"); var hr = el("tr");
      ["Product", "Qty", "Unit", "Disc.", "Total", ""].forEach(function (h, i) { hr.appendChild(el("th", i > 0 && i < 5 ? "num" : "", h)); }); t.appendChild(hr);
      items.forEach(function (li) {
        var tr = el("tr"); var rm = el("td");
        rm.appendChild(button("Remove", "Remove line item " + li.id + " (" + ((li.product && li.product.name) || "product") + ") from deal '" + x.name + "'"));
        add(tr, el("td", "", (li.product && li.product.name) || ""), el("td", "num", li.quantity),
            el("td", "num", money(li.unitPrice, x.currency)), el("td", "num", (li.discountPct || 0) + "%"),
            el("td", "num", money(li.lineTotal, x.currency)), rm);
        t.appendChild(tr);
      });
      var tot = el("tr"); add(tot, el("td", "total", "Total"), el("td"), el("td"), el("td"), el("td", "num total", money(x.amount, x.currency)), el("td"));
      t.appendChild(tot);
      root.appendChild(t);
    }
    root.appendChild(el("h2", "", "Open tasks")); root.appendChild(taskTable(x.tasks));
    root.appendChild(el("h2", "", "Activity")); root.appendChild(timeline(x.activities));
    return root;
  }

  function tasks(d) {
    var root = el("div");
    var items = d.tasks || [];
    var now = d.now ? new Date(d.now) : new Date();
    var soon = new Date(now.getTime() + 7 * 86400000);
    var label = { overdue: "Overdue tasks", today: "Due today", week: "Due this week" }[d.due] || "Tasks";
    add(root, el("h1", "", label), el("div", "sub", items.length + " task(s)"));
    if (!items.length) return add(root, el("div", "empty", "Nothing here."));
    var groups = [["Overdue", []], ["Due in the next 7 days", []], ["Later / no date", []], ["Done", []]];
    items.forEach(function (k) {
      if (k.status !== "OPEN") groups[3][1].push(k);
      else if (k.dueAt && new Date(k.dueAt) < now) groups[0][1].push(k);
      else if (k.dueAt && new Date(k.dueAt) < soon) groups[1][1].push(k);
      else groups[2][1].push(k);
    });
    groups.forEach(function (g) {
      if (!g[1].length) return;
      root.appendChild(el("h2", "", g[0] + " (" + g[1].length + ")"));
      root.appendChild(taskTable(g[1], d.now));
    });
    return root;
  }

  function render(result) {
    var root = document.getElementById("root");
    root.textContent = "";
    var view = result.view || MODE;
    if (result.error) root.appendChild(el("div", "empty", result.error));
    else if (view === "pipeline") root.appendChild(pipeline(result));
    else if (view === "company") root.appendChild(company(result.company));
    else if (view === "contact") root.appendChild(contact(result.contact));
    else if (view === "deal") root.appendChild(deal(result.deal));
    else if (view === "tasks") root.appendChild(tasks(result));
    size();
  }

  window.addEventListener("message", function (event) {
    var d = event.data;
    if (!d || d.jsonrpc !== "2.0") return;
    if (d.method === "ui/notifications/tool-result") {
      render((d.params && d.params.structuredContent) || {});
    }
    size();
  });
  send({ jsonrpc: "2.0", id: "init", method: "ui/initialize", params: {} });
  notify("ui/notifications/initialized");
  size();
  if (window.ResizeObserver) new ResizeObserver(size).observe(document.documentElement);
})();
</script></body></html>
"""

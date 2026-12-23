"""Match what the model extracted to the user's existing records, and build the proposal.

DETERMINISTIC, NO MODEL. The model only reads the notes; deciding which existing
record a name refers to is code, so the proposal the user approves is exactly
what will be written and the same notes always propose the same changes.

    companies  domain exact, then normalised name exact, else create
    contacts   email exact, then normalised full name exact, else create
    deals      among OPEN deals: name exact, ignoring company suffixes anywhere
               ("Acme Co pilot" = "Acme pilot"); else, within the same existing
               company, the ONE deal whose words contain the other's; else create
    activity   always one: the notes themselves, summarised
    tasks      always created

Every item carries a `ref` (c1, p1, d1) so later items can point at records
that do not exist yet; apply resolves refs to ids in order.
"""

from __future__ import annotations

import re
from datetime import date
from typing import Any

SUFFIXES = {"inc", "incorporated", "ltd", "limited", "llc", "llp", "corp", "corporation", "co",
            "company", "gmbh", "plc", "pvt", "private", "sa", "ag", "bv", "pte"}
DEAL_STAGES = ("LEAD", "QUALIFIED", "PROPOSAL", "NEGOTIATION", "WON", "LOST")
KINDS = {"meeting": "MEETING", "email": "EMAIL", "call": "CALL", "note": "NOTE"}


def norm_company(name: str | None) -> str:
    words = re.sub(r"[^a-z0-9 ]+", " ", (name or "").lower()).split()
    while words and words[-1] in SUFFIXES:
        words.pop()
    return " ".join(words)


def norm_person(first: str | None, last: str | None) -> str:
    return " ".join(re.sub(r"[^a-z0-9 ]+", " ", f"{first or ''} {last or ''}".lower()).split())


def norm(text: str | None) -> str:
    return " ".join(re.sub(r"[^a-z0-9 ]+", " ", (text or "").lower()).split())


def norm_deal(name: str | None) -> str:
    """A deal name with company suffixes dropped wherever they are."""
    return " ".join(w for w in norm(name).split() if w not in SUFFIXES)


def domain_of(value: str | None) -> str | None:
    if not value:
        return None
    v = value.strip().lower()
    for prefix in ("https://", "http://"):
        if v.startswith(prefix):
            v = v[len(prefix):]
    v = v.split("/")[0]
    v = v[4:] if v.startswith("www.") else v
    return v if "." in v else None


def iso_date(value: str | None) -> str | None:
    try:
        return date.fromisoformat((value or "").strip()[:10]).isoformat()
    except ValueError:
        return None


def amount_of(value: Any) -> str | None:
    text = re.sub(r"[^0-9.]", "", str(value or ""))
    try:
        return f"{float(text):.2f}" if text else None
    except ValueError:
        return None


class Index:
    """The user's records, keyed the ways notes refer to them."""

    def __init__(self, context: dict[str, list[dict[str, Any]]]) -> None:
        self.by_domain = {c["domain"]: c for c in context.get("companies", []) if c.get("domain")}
        self.by_company = {norm_company(c["name"]): c for c in context.get("companies", [])}
        self.by_email = {p["email"].lower(): p for p in context.get("contacts", []) if p.get("email")}
        self.by_person = {norm_person(p.get("firstName"), p.get("lastName")): p
                          for p in context.get("contacts", [])}
        self.deals = list(context.get("deals", []))
        self.by_deal = {norm_deal(d["name"]): d for d in self.deals}

    def deal(self, name: str, company_id: str | None) -> dict[str, Any] | None:
        """The open deal a name refers to, or None. Never a guess between two."""
        found = self.by_deal.get(norm_deal(name))
        if found or not company_id:
            return found
        words = set(norm_deal(name).split())
        close = [d for d in self.deals if d.get("companyId") == company_id
                 and words and ((w := set(norm_deal(d["name"]).split())) <= words or words <= w)]
        return close[0] if len(close) == 1 else None


def build_proposal(extracted: dict[str, Any] | None, context: dict[str, list[dict[str, Any]]], *,
                   kind: str, occurred_at: str, notes: str) -> dict[str, Any]:
    """The changes to propose, as plain data, plus one human-readable line each."""
    extracted = extracted or {}
    idx = Index(context)
    proposal: dict[str, Any] = {"companies": [], "contacts": [], "deals": [], "activity": None,
                                "tasks": [], "lines": []}
    company_ref: dict[str, str] = {}   # normalised name -> ref
    contact_ref: dict[str, str] = {}   # normalised full name -> ref
    deal_ref: dict[str, str] = {}      # normalised deal name -> ref

    def company_for(name: str | None) -> str | None:
        return company_ref.get(norm_company(name)) if name else None

    def contact_for(name: str | None) -> str | None:
        return contact_ref.get(norm(name)) if name else None

    def existing_company_id(ref: str | None) -> str | None:
        return next((c.get("id") for c in proposal["companies"] if c["ref"] == ref), None)

    def deal_for(name: str | None) -> str | None:
        return deal_ref.get(norm(name)) if name else None

    # Companies.
    for c in extracted.get("companies") or []:
        name = (c.get("name") or "").strip()
        key = norm_company(name)
        if not key or key in company_ref:
            continue
        ref = f"c{len(proposal['companies']) + 1}"
        domain = domain_of(c.get("domain"))
        found = (idx.by_domain.get(domain) if domain else None) or idx.by_company.get(key)
        if found:
            item = {"ref": ref, "action": "existing", "id": found["id"], "name": found["name"]}
        else:
            item = {"ref": ref, "action": "create", "name": name, "domain": domain}
            proposal["lines"].append(f"Create company {name}" + (f" ({domain})" if domain else ""))
        proposal["companies"].append(item)
        company_ref[key] = ref

    # Contacts.
    for p in extracted.get("contacts") or []:
        first = (p.get("first_name") or "").strip()
        last = (p.get("last_name") or "").strip()
        email = (p.get("email") or "").strip().lower() or None
        full = norm_person(first, last)
        if not first or full in contact_ref:
            continue
        ref = f"p{len(proposal['contacts']) + 1}"
        cref = company_for(p.get("company"))
        found = (idx.by_email.get(email) if email else None) or idx.by_person.get(full)
        display = " ".join(filter(None, [first, last]))
        values = {k: v for k, v in {"title": (p.get("title") or "").strip() or None,
                                    "phone": (p.get("phone") or "").strip() or None}.items() if v}
        if found:
            changes = {k: v for k, v in values.items() if found.get(k) != v}
            if email and not found.get("email"):
                changes["email"] = email
            item = {"ref": ref, "action": "update" if (changes or (cref and not found.get("companyId")))
                    else "existing", "id": found["id"], "display": display, "values": changes,
                    "companyRef": cref if not found.get("companyId") else None}
            if item["action"] == "update":
                what = ", ".join(f"{k} → {v}" for k, v in changes.items()) or "link to company"
                proposal["lines"].append(f"Update contact {display}: {what}")
        else:
            item = {"ref": ref, "action": "create", "display": display, "companyRef": cref,
                    "values": {"firstName": first, "lastName": last or None, "email": email, **values}}
            at = next((c["name"] for c in proposal["companies"] if c["ref"] == cref), None)
            proposal["lines"].append(f"Create contact {display}" + (f" at {at}" if at else "")
                                     + (f" <{email}>" if email else ""))
        proposal["contacts"].append(item)
        contact_ref[norm(display)] = ref
        if first:
            contact_ref.setdefault(norm(first), ref)

    # Deals.
    for d in extracted.get("deals") or []:
        name = (d.get("name") or "").strip()
        key = norm(name)
        if not key or key in deal_ref:
            continue
        ref = f"d{len(proposal['deals']) + 1}"
        stage = (d.get("stage") or "").strip().upper()
        stage = stage if stage in DEAL_STAGES else None
        values = {k: v for k, v in {"amount": amount_of(d.get("amount")),
                                    "currency": (d.get("currency") or "").strip().upper() or None,
                                    "expectedCloseDate": iso_date(d.get("expected_close_date"))
                                    }.items() if v}
        found = idx.deal(name, existing_company_id(company_for(d.get("company"))))
        if found:
            changes = dict(values)
            if stage and stage != found.get("stage"):
                changes["stage"] = stage
            item = {"ref": ref, "action": "update" if changes else "existing", "id": found["id"],
                    "name": found["name"], "values": changes}
            if changes:
                proposal["lines"].append(f"Update deal '{found['name']}': " + ", ".join(
                    f"{k} → {v}" for k, v in changes.items()))
        else:
            if stage in ("WON", "LOST"):
                stage = None   # a new deal starts open; closing it is a separate, deliberate step
            item = {"ref": ref, "action": "create", "name": name,
                    "companyRef": company_for(d.get("company")),
                    "contactRef": contact_for(d.get("contact")),
                    "values": {**values, **({"stage": stage} if stage else {})}}
            proposal["lines"].append(f"Create deal '{name}'" + (f" ({stage})" if stage else "")
                                     + (f", {values['amount']} {values.get('currency', 'USD')}"
                                        if values.get("amount") else ""))
        proposal["deals"].append(item)
        deal_ref[key] = ref

    # The activity: the notes themselves, linked to the first of each kind mentioned.
    act = extracted.get("activity") or {}
    subject = (act.get("subject") or "").strip() or f"{KINDS.get(kind, 'NOTE').title()} notes"
    proposal["activity"] = {
        "type": KINDS.get(kind, "NOTE"), "subject": subject[:200],
        "body": ((act.get("summary") or "").strip() + "\n\n---\n" + notes.strip())[:20000],
        "occurredAt": occurred_at or None,
        "companyRef": (proposal["companies"][0]["ref"] if proposal["companies"] else None),
        "contactRef": (proposal["contacts"][0]["ref"] if proposal["contacts"] else None),
        "dealRef": (proposal["deals"][0]["ref"] if proposal["deals"] else None),
    }
    proposal["lines"].append(f"Log {proposal['activity']['type']} '{subject[:80]}'")

    # Tasks.
    for t in extracted.get("tasks") or []:
        title = (t.get("title") or "").strip()
        if not title:
            continue
        due = iso_date(t.get("due_date"))
        priority = (t.get("priority") or "").strip().upper()
        proposal["tasks"].append({
            "title": title[:200], "dueAt": f"{due}T17:00:00+00:00" if due else None,
            "priority": priority if priority in ("LOW", "MEDIUM", "HIGH") else "MEDIUM",
            "companyRef": company_for(t.get("company")) or proposal["activity"]["companyRef"],
            "contactRef": contact_for(t.get("contact")) or proposal["activity"]["contactRef"],
            "dealRef": deal_for(t.get("deal")) or proposal["activity"]["dealRef"],
        })
        proposal["lines"].append(f"Create task '{title[:80]}'" + (f" due {due}" if due else ""))
    return proposal


def has_changes(proposal: dict[str, Any]) -> bool:
    """Anything beyond the activity log itself? An activity alone is still worth
    proposing when the notes named at least one record or task."""
    return bool(proposal["companies"] or proposal["contacts"] or proposal["deals"]
                or proposal["tasks"])

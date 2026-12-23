"""What account-research asks Google Search for, and how its findings become a proposal.

Two grounded searches run in parallel (profile, news); a structured call then
merges them into field updates and talking points. The diff against what the CRM
already holds is code (`proposed_changes`): the user approves field by field
what will change, and a field the CRM already has is shown as a change, never
overwritten silently.
"""

from __future__ import annotations

from typing import Any

PROFILE_SYSTEM = """\
You research a company for a salesperson using Google Search. Answer ONLY with
JSON: {"name", "domain", "website", "industry", "employee_range", "city",
"country", "description"}. employee_range is a band like "11-50", "51-200",
"201-500", "501-1000", "1001-5000", "5000+". description is two sentences on what
the company does and for whom. Use "" for anything you could not verify.
"""

NEWS_SYSTEM = """\
You brief a salesperson before a call, using Google Search. Answer ONLY with JSON:
{"news": [{"headline", "date", "why_it_matters"}], "signals": ["..."]}.
news: up to 5 items from the last 12 months (funding, launches, hires, layoffs,
expansions, partnerships), newest first. signals: up to 4 short buying signals or
risks for a seller. Use only what the sources say.
"""

SYNTH_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "fields": {"type": "object", "properties": {
            "industry": {"type": "string"}, "employee_range": {"type": "string"},
            "website": {"type": "string"}, "domain": {"type": "string"}, "city": {"type": "string"},
            "country": {"type": "string"}, "description": {"type": "string"}}},
        "tags": {"type": "array", "items": {"type": "string"},
                 "description": "2-4 lower-case segment tags, e.g. 'manufacturing', 'mid-market'"},
        "talking_points": {"type": "array", "items": {"type": "string"},
                           "description": "3-5 specific openers or questions for the next call"},
        "summary": {"type": "string", "description": "3 sentences: who they are, what's new, why now"},
    },
    "required": ["fields", "tags", "talking_points", "summary"],
}

SYNTH_SYSTEM = """\
Merge a company profile and recent news into CRM updates and a call brief.
Keep only facts present in the inputs. Talking points must be specific to this
company (cite the news item or signal they come from), never generic sales advice.
"""

#: research field -> Company column
FIELDS = {"industry": "industry", "employee_range": "employeeRange", "website": "website",
          "domain": "domain", "city": "city", "country": "country", "description": "description"}


def profile_prompt(query: str, known: dict[str, Any] | None) -> str:
    hint = ""
    if known:
        hint = (f"\nThe CRM already has: name {known.get('name')!r}, domain "
                f"{known.get('domain')!r}, city {known.get('city')!r}. Make sure it is the same company.")
    return f"Research this company: {query}.{hint}"


def news_prompt(query: str, known: dict[str, Any] | None) -> str:
    name = (known or {}).get("name") or query
    domain = (known or {}).get("domain")
    return f"Recent news about {name}" + (f" ({domain})" if domain else "") + "."


def proposed_changes(existing: dict[str, Any] | None, fields: dict[str, Any],
                     tags: list[str]) -> dict[str, dict[str, Any]]:
    """{column: {"from": current, "to": researched}} for every field research
    found and the CRM lacks or disagrees on. Tags are added to, never replaced."""
    existing = existing or {}
    changes: dict[str, dict[str, Any]] = {}
    for key, column in FIELDS.items():
        value = (fields.get(key) or "").strip()
        if column == "domain":
            value = value.lower().removeprefix("www.")
        if value and value != (existing.get(column) or ""):
            changes[column] = {"from": existing.get(column), "to": value}
    have = list(existing.get("tags") or [])
    new = [t.strip().lower() for t in tags or [] if t and t.strip().lower() not in have]
    if new:
        changes["tags"] = {"from": have or None, "to": have + new[:4]}
    return changes

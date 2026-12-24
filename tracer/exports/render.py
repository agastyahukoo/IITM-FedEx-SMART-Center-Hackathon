from typing import Any

from jinja2 import Environment, PackageLoader, select_autoescape

environment = Environment(
    loader=PackageLoader("tracer.exports", "templates"),
    autoescape=select_autoescape(["html"]),
    trim_blocks=True,
    lstrip_blocks=True,
)
STANDING = ("supported", "open", "unresolved", "weakened", "rejected")


def by_standing(hypotheses: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return sorted(hypotheses, key=lambda h: STANDING.index(h["status"]) if h["status"] in STANDING else 1)


environment.filters["by_standing"] = by_standing


def render_html(package: dict[str, Any], review: dict[str, Any] | None = None) -> str:
    content = dict(package)
    if review:
        content["review"] = review
    return environment.get_template("report.html").render(p=content)


def review_line(review: dict[str, Any]) -> str:
    by = (
        f" by {review['reviewer_reference']} at {review['decided_at']}"
        if review.get("reviewer_reference")
        else ""
    )
    return f"Review decision: {review['decision_state']}{by}"


def change_block(change: dict[str, Any] | None) -> list[str]:
    if not change:
        return []
    parts = (change.get("repository"), change.get("file"), change.get("line") and f"line {change['line']}")
    place = " · ".join(str(x) for x in parts if x) or str(change.get("resource") or "")
    return ["", f"**{change['label']}** · {place}", "", "```diff", change["diff"], "```"]


def cited(ids: list[str]) -> str:
    return f" ({', '.join(ids[:6])})" if ids else ""


def factor_line(factor: dict[str, Any]) -> str:
    mark = "raises it" if factor["raises"] else "noted" if factor["recorded"] else "not recorded"
    return f"{factor['name']}: {factor['finding']} [{mark}]{cited(factor['evidence_ids'])}"


def travelled(dependencies: dict[str, Any]) -> list[str]:
    if not dependencies:
        return []
    lines = []
    if steps := dependencies["propagation"]:
        lines += ["", "## How the failure travelled"]
        lines += [f"{s['order']}. **{s['component']}** {s['what']}{cited(s['evidence_ids'])}" for s in steps]
    for title, key in (("Upstream", "upstream"), ("Downstream", "downstream")):
        if found := dependencies[key]:
            lines += ["", f"## {title} of {dependencies['centre']}"]
            lines += [f"- {n['component']} ({n['component_type']}) {n['condition']}" for n in found]
    return [*lines, *(["", dependencies["note"]] if dependencies["note"] else [])]


def known_lines(knowledge: dict[str, Any]) -> list[str]:
    if not knowledge:
        return []
    lines = []
    for title, key in (("Confirmed by the records", "confirmed"), ("Inferred, not confirmed", "inferred")):
        if found := knowledge[key]:
            lines += ["", f"## {title}", *[f"- {s['text']}{cited(s['evidence_ids'])}" for s in found]]
    if knowledge["assumed"]:
        lines += ["", "## Assumed", *[f"- {a}" for a in knowledge["assumed"]]]
    if read := knowledge["evidence_available"]:
        shown = ", ".join(f"{n} {kind.replace('_', ' ')}" for kind, n in read.items())
        lines += ["", "## Evidence that was available", shown]
    if knowledge["evidence_unavailable"]:
        lines += ["", "## Missing evidence", *[f"- {m}" for m in knowledge["evidence_unavailable"]]]
    return lines


def past_lines(hints: list[dict[str, Any]]) -> list[str]:
    if not hints:
        return []
    found = [f"- {h['incident_id']}: {h['summary']} ({'; '.join(h['similarity'])})" for h in hints]
    return [
        "",
        "## Similar past incidents",
        *found,
        "",
        "They guide the search and are never evidence for this cause.",
    ]


LISTED = ("evidence_", "gaps_", "questions_")


def change_lines(identity: dict[str, Any]) -> list[str]:
    changed = identity.get("what_changed")
    if changed is None:
        return []
    return [
        f"{name.replace('_', ' ').capitalize()}: {('; ' if name.startswith(LISTED) else ' → ').join(values)}"
        for name, values in changed.items()
    ] or ["Rechecked the same evidence. Diagnosis and advice are unchanged."]


environment.filters["change_lines"] = change_lines


def follow_up_lines(identity: dict[str, Any]) -> list[str]:
    if not identity.get("follow_up_question"):
        return []
    return [
        "",
        f"## Follow-up of revision {identity.get('parent_revision')}",
        f"Question: {identity['follow_up_question']}",
        *([f"Answer: {identity['follow_up_answer']}"] if identity.get("follow_up_answer") else []),
        *[f"- {line}" for line in change_lines(identity)],
    ]


def render_markdown(package: dict[str, Any]) -> str:
    d, o, r = package["diagnosis"], package["observation"], package["recommendation"]
    seen = o["locations"]
    open_items = [*d["missing_checks"], *d["open_questions"]]
    when = f" failed first, at {seen['first_failing_time']}" if seen.get("first_failing_time") else ""
    lines = [
        f"# Incident {package['identity']['incident_id']} (revision {package['identity']['revision']})",
        *follow_up_lines(package["identity"]),
        "",
        "## What broke",
        f"**{seen.get('first_failing_component') or 'Unconfirmed component'}**{when}. Verdict: **{o['verdict']}** — {o['verdict_reason']}",
        f"Severity: **{o['severity']['level']}** — {o['severity']['rule']}",
        *[f"- {factor_line(f)}" for f in o["severity"].get("factors", [])],
        "",
        "## Why",
        d["root_cause_statement"],
        "",
        "## What should change",
        r.get("description") or r.get("phase_note") or "",
        *change_block(r.get("proposed_change")),
        "",
        f"Status: {r['status']} · No change applied",
        *([f"Withheld because {r['withheld_reason']}"] if r.get("withheld_reason") else []),
        "",
        "## How sure",
        f"Cause grade: **{d['cause_grade']}**; failure class: {d['failure_class']}. {' · '.join(d['grade_reasons'][:2])}",
        *([f"Still open: {open_items[0]}"] if open_items else []),
        "",
        "## Evidence chain",
        *[f"{line['text']} ({', '.join(line['cites'])})" for line in d.get("narrative", [])],
        "",
    ]
    lines += [
        f"{link['order']}. [{link['status']}] {link['statement']} ({', '.join(link['supporting_ids'])})"
        for link in d["causal_links"]
    ]
    lines += travelled(package["investigation"].get("dependencies") or {})
    lines += past_lines(package["investigation"].get("history_hints") or [])
    lines += ["", "## Impact"]
    lines += [f"- {i['asset']}: {i['status']} — {i['reason']}" for i in package["investigation"]["impact"]]
    lines += ["", "## Recommendation", review_line(package["review"]), f"Target: {r['target']}"]
    if r.get("before_after") and not r.get("proposed_change"):
        lines += [r["before_after"]]
    if touched := r.get("affected_components"):
        lines += ["", "## Affected components", *[f"- {c['name']}: {c['effect']}" for c in touched]]
    for section in ("prerequisites", "risks", "validation", "stop_conditions", "assumptions"):
        if r.get(section):
            title = section.replace("_", " ").capitalize()
            lines += ["", f"## {title}", *[f"- {item}" for item in r[section]]]
    lines += ["", "## Rollback", r["rollback"] or "No change proposed."]
    ai = package.get("ai_contribution") or {}
    if ai:
        lines += ["", "## AI contribution", ai["statement"]]
        lines += [f"Reasoning: {package['identity'].get('reasoning', 'rules_only').replace('_', ' ')}."]
        lines += [
            f"- {a['role']}: {a['status'].replace('_', ' ')} — {a['summary']}"
            + (f" Effect: {a['decision']['effect']}." if a.get("decision") else "")
            for a in ai["roles"]
        ]
    lines += known_lines(package.get("knowledge") or {})
    return "\n".join(lines) + "\n"

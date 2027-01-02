from typing import Any

from jinja2 import Environment, PackageLoader, select_autoescape

from tracer.domain.decision import opened, with_subject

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


def reviewed(package: dict[str, Any], review: dict[str, Any] | None = None) -> dict[str, Any]:
    return {**package, "review": with_subject(package, review or package["review"])}


def render_html(package: dict[str, Any], review: dict[str, Any] | None = None) -> str:
    content = reviewed(package, review)
    return environment.get_template("report.html").render(p=content)


def review_line(review: dict[str, Any]) -> str:
    by = (
        f" by {review['reviewer_reference']} at {review['decided_at']}"
        if review.get("reviewer_reference")
        else ""
    )
    return f"Review decision: {review['decision_state']}{by}"


def said_of(item: dict[str, Any]) -> str:
    return f"{item['text']}{cited(item.get('evidence_ids') or [])}"


def lead_lines(leads: list[dict[str, Any]]) -> list[str]:
    if not leads:
        return []
    listed = [
        f"- {k['explanation']} {k['reason']} To check: {k['check']} ({', '.join(k['evidence_ids'])})"
        for k in leads
    ]
    return ["", "## Leads to check", "Suggested by the model. None of them is confirmed.", *listed]


def brief_lines(review: dict[str, Any]) -> list[str]:
    brief = review["brief"]
    advice = brief["advice_confidence"] or ("not assessed" if brief["proposed"] else "nothing proposed")
    decisive = brief["decisive"]
    return [
        "",
        "## Decision",
        f"This revision asks for a decision on {review['subject']['text']}.",
        f"- Failing component: {brief['component']}",
        f"- Consequence: {said_of(brief['consequence'])}",
        f"- Cause confidence: **{brief['cause_confidence']}** · Advice confidence: **{advice}**",
        f"- Strongest objection: {said_of(brief['objection'])}",
        *([f"- First safety blocker: {said_of(brief['blocker'])}"] if brief["blocker"] else []),
        *(
            [f"- Open first: {decisive['evidence_id']}, {decisive['text'].lower()}; {decisive['why']}"]
            if decisive
            else []
        ),
        f"- {review['outcome']}. {review.get('resolution') or 'No change was applied.'}",
    ]


def acceptance_lines(checks: list[dict[str, Any]]) -> list[str]:
    lines = []
    for title, stage in (("Look at before acting", "before"), ("Look at after acting", "after")):
        if found := [c for c in checks if c["stage"] == stage]:
            lines += ["", f"## {title}"]
            lines += [
                f"- {c['question']} Expected: {c['expected']}{cited(c['evidence_ids'])} Otherwise: {c['if_not']}"
                for c in found
            ]
    return lines


STANDS = {
    "hurt": "hurt by the incident",
    "at_risk": "at risk",
    "healthy": "healthy now",
    "unknown": "not known",
}


def rehearsal_lines(tried: dict[str, Any] | None) -> list[str]:
    if not tried:
        return []
    said = tried.get("recorded_error")
    return [
        "",
        "## Rehearsal of the change",
        f"{tried['summary']}{cited(tried['evidence_ids'])}",
        *[
            f"- {s['title']}: {s['outcome']}"
            + (f". On record: {said}" if s["step"] == "now" and not s["ran"] and said else "")
            for s in tried["steps"]
        ],
        *[f"- {a}" for a in tried["assumptions"]],
    ]


def prevention_lines(found: dict[str, Any] | None) -> list[str]:
    if not found:
        return []
    return [
        "",
        "## Catch it next time",
        found["summary"],
        f"- Check: {found['rule']}",
        f"- When: {found['runs']}",
        *[
            f"- {r['time'].replace('T', ' ').removesuffix('Z')} UTC, {'fires' if r['fires'] else 'quiet'}: {r['label']}{cited(r['evidence_ids'])}"
            for r in found["readings"][-6:]
        ],
        *[f"- {x}" for x in found["limits"]],
    ]


def exposure_lines(exposed: dict[str, Any] | None) -> list[str]:
    if not exposed:
        return []
    lines = ["", "## Who the proposed change would reach", f"It starts at {', '.join(exposed['starts_at'])}."]
    lines += [
        f"- {a['name']} ({a['asset_type']}, criticality {a['criticality']}): {STANDS[a['state']]}; {a['effect']}{cited(a['evidence_ids'])}"
        for a in exposed["assets"]
    ]
    if exposed["truncated"]:
        lines.append(f"- {exposed['reached'] - len(exposed['assets'])} more are not listed.")
    return [*lines, *[f"- Not known: {u}" for u in exposed["unknown"]]]


CONCLUDED = {
    "cause_supported": "the cause stands",
    "cause_needs_evidence": "the cause would need more evidence",
    "outside_scope": "the incident could not be examined",
}
WOULD = {
    "still_supported": "the change would still be proposed",
    "withheld": "the change would be withheld",
    "cannot_assess": "the change could not be assessed",
}


environment.globals.update(CONCLUDED=CONCLUDED, WOULD=WOULD, STANDS=STANDS)


def challenge_lines(found: dict[str, Any] | None) -> list[str]:
    if not found:
        return []
    lines = ["", "## Challenge this fix (hypothetical, not a result)"]
    if found["status"] != "available":
        return [*lines, f"Not available: {found['reason']}"]
    lines.append(
        "Each case leaves out one source that was read and decides again. Nothing was read, run or changed."
    )
    lines += [
        f"- Without {s['excluded']['label']}{cited(s['excluded']['evidence_ids'])}: {CONCLUDED[s['diagnosis']]}"
        f" ({s['cause_grade']} confidence), {WOULD[s['proposal']]}. {s['explanation']}"
        for s in found["scenarios"]
    ]
    return [*lines, *[f"- Limit: {x}" for x in found["limitations"]]]


def validation_lines(status: dict[str, Any] | None) -> list[str]:
    if not status:
        return []
    needed = f" Needed: {status['needed']}." if status.get("needed") else ""
    return [
        "",
        f"Validation of the change: {status['state']}. {opened(status['finding'].rstrip('.'))}.{needed}",
    ]


def safety_lines(decision: dict[str, Any] | None) -> list[str]:
    if not decision:
        return []
    left = [p for p in decision["premises"] if p["result"] != "supported"]
    held = len(decision["premises"]) - len(left)
    lines = [
        "",
        "## Conditions for this advice",
        f"{held} of {len(decision['premises'])} hold. Policy: {decision['playbook']}.",
    ]
    return lines + [
        f"- {'Blocks the proposal' if p['stage'] == 'before_proposing' else 'Settle before applying'}: {p['question']}"
        f" {p['finding']}.{cited([*p['evidence_ids'], *p['conflicting_ids']])}"
        + (f" Needed: {p['needed']}" if p.get("needed") else "")
        for p in left
    ]


def separate_lines(observation: dict[str, Any]) -> list[str]:
    found = observation.get("separate_issues") or []
    if not found:
        return []
    return ["", "## Alerts kept apart", *[f"- {said_of(s)}" for s in found]]


def link_lines(identity: dict[str, Any]) -> list[str]:
    run = f"/api/v1/runs/{identity['run_id']}"
    page = f"/api/v1/incidents/{identity['incident_id']}/packages/{identity['revision']}"
    return [
        "",
        "## Records of this run",
        f"- Package: {page}",
        f"- Trace: {run}/trace",
        f"- Usage: {run}/usage",
    ]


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


def source_lines(identity: dict[str, Any]) -> list[str]:
    sources = (identity.get("input_source") or {}).get("sources") or []
    if not sources:
        return []
    return [
        "",
        "## Connected sources",
        *[
            f"- {s['name']} ({s['provider']}): {s['records']} records, {s['outcome'].replace('_', ' ')},"
            f" read at {s['observed_at']}{', out of date' if s.get('stale') else ''}"
            for s in sources
        ],
    ]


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
        *([f"Evidence: {identity['follow_up_basis']}"] if identity.get("follow_up_basis") else []),
        *[f"- {line}" for line in change_lines(identity)],
    ]


def render_markdown(package: dict[str, Any]) -> str:
    package = reviewed(package)
    d, o, r = package["diagnosis"], package["observation"], package["recommendation"]
    seen = o["locations"]
    open_items = [*d["missing_checks"], *d["open_questions"]]
    when = f" failed first, at {seen['first_failing_time']}" if seen.get("first_failing_time") else ""
    lines = [
        f"# Incident {package['identity']['incident_id']} (revision {package['identity']['revision']})",
        *follow_up_lines(package["identity"]),
        *brief_lines(package["review"]),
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
        (r.get("description") or r.get("phase_note") or "") + cited(r.get("evidence_ids") or []),
        *change_block(r.get("proposed_change")),
        "",
        f"Status: {r['status']} · No change applied",
        *([f"Withheld because {r['withheld_reason']}"] if r.get("withheld_reason") else []),
        "",
        "## How sure",
        f"Cause grade: **{d['cause_grade']}**; failure class: {d['failure_class']}. {' · '.join(d['grade_reasons'][:2])}",
        *([f"Still open: {open_items[0]}"] if open_items else []),
        *lead_lines(d.get("leads") or []),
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
    lines += [
        "",
        "## Recommendation",
        review_line(package["review"]),
        f"Target: {r['target']}",
    ]
    if r.get("before_after") and not r.get("proposed_change"):
        lines += [r["before_after"]]
    lines += rehearsal_lines(r.get("rehearsal"))
    lines += validation_lines(r.get("validation_status"))
    lines += safety_lines(r.get("decision"))
    if touched := r.get("affected_components"):
        lines += ["", "## Affected components", *[f"- {c['name']}: {c['effect']}" for c in touched]]
    lines += exposure_lines(r.get("exposure"))
    lines += acceptance_lines(r.get("acceptance") or [])
    for section in ("prerequisites", "risks", "validation", "stop_conditions", "assumptions"):
        if r.get(section):
            title = section.replace("_", " ").capitalize()
            lines += ["", f"## {title}", *[f"- {item}" for item in r[section]]]
    lines += ["", "## Rollback", r["rollback"] or "No change proposed."]
    lines += prevention_lines(package.get("prevention"))
    lines += challenge_lines(package.get("challenge"))
    lines += separate_lines(o)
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
    lines += source_lines(package["identity"])
    lines += link_lines(package["identity"])
    return "\n".join(lines) + "\n"

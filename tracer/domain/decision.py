"""What a review decides, in words that every surface shares.

The subject comes from the stored revision alone, so a client cannot say what it approves.
"""

from typing import Any

UNNAMED = (None, "", "unknown")
RIVAL = {"supported": 0, "open": 1, "unresolved": 2, "weakened": 3}
CRITICAL = {"critical": 0, "high": 1, "unknown": 2, "standard": 3, "low": 4}
NARROWER = "A less specific reading also fits"
UNRESOLVED = "Approval records a decision. It does not confirm that the incident is resolved."


def subject_of(package: dict[str, Any]) -> dict[str, Any]:
    """A recommendation when the revision proposes one, and otherwise only the assessment."""
    advice, seen = package["recommendation"], package["observation"]["locations"]
    proposed = advice["status"] == "proposed_not_applied"
    component = seen.get("first_failing_component") or seen.get("alerting_asset") or "the incident"
    change = (advice.get("proposed_change") or {}) if proposed else {}
    place = change.get("file") or change.get("setting") or change.get("resource")
    if proposed:
        kind = (advice.get("response_type") or "response").replace("_", " ")
        text = f"the proposed {kind} for {component}" + (f", in {place}" if place else "")
    else:
        text = f"the assessment of {component}, without any proposed change"
    return {
        "kind": "recommendation" if proposed else "assessment",
        "text": text,
        "approve_label": "Approve recommendation" if proposed else "Accept assessment",
        "revision": package["identity"]["revision"],
        "fingerprint": package.get("fingerprint", ""),
    }


def outcome_label(decision_state: str, kind: str) -> str:
    recommendation = kind == "recommendation"
    return {
        "approved": "Recommendation approved" if recommendation else "Assessment accepted",
        "rejected": "Recommendation rejected" if recommendation else "Assessment rejected",
        "more_requested": "More evidence requested",
    }.get(decision_state, "Awaiting review")


def with_subject(package: dict[str, Any], review: dict[str, Any]) -> dict[str, Any]:
    """The review as every surface shows it: what was decided, about what, and what that leaves open."""
    subject = subject_of(package)
    state = review.get("decision_state", "awaiting_review")
    found = {**review, "subject": subject, "outcome": outcome_label(state, subject["kind"])}
    found["brief"] = brief_of(package)
    if state == "approved":
        found["resolution"] = UNRESOLVED
    return found


def strongest_objection(package: dict[str, Any], proposed: bool) -> dict[str, Any]:
    """What speaks most against acting: a dispute, then a rival cause, then an open point, then a single point of proof."""
    diagnosis, advice = package["diagnosis"], package["recommendation"]
    disputed = next((c for c in diagnosis["claims"] if c.get("conflicting_ids")), None)
    if disputed:
        return point(f"Records disagree about this: {disputed['statement']}", disputed["conflicting_ids"])
    rivals = [
        h
        for h in package["investigation"]["hypotheses"]
        if h["status"] in {"supported", "open", "unresolved", "weakened"}
        and h["mechanism"] != diagnosis.get("leading_mechanism")
        and h.get("relation", "none") in {"none", "competes", "independent"}
    ]
    rivals.sort(key=lambda h: (h.get("relation", "none") == "none", RIVAL.get(h["status"], 9)))
    if rivals and rivals[0].get("relation", "none") != "none":
        rival = rivals[0]
        check = rival.get("separating_check")
        settles = f" This would separate them: {check}." if check else ""
        return point(
            f"Another cause is still possible: {rival['description']}{settles}", rival["evidence_for"]
        )
    gaps = [*diagnosis["missing_checks"], *diagnosis["open_questions"]]
    if gaps := [g for g in gaps if not g.startswith(NARROWER)]:
        return point(opened(gaps[0]), [])
    single = next(
        (s for s in (package.get("challenge") or {}).get("scenarios", []) if s["role"] == "change_proof"),
        None,
    )
    if single and single["proposal"] != "still_supported":
        return point(
            f"The proposal rests on one source: {single['excluded']['label']}.",
            single["excluded"]["evidence_ids"],
        )
    doubts = [p for p in (advice.get("decision") or {}).get("premises", []) if p["result"] != "supported"]
    if proposed and doubts:
        return point(
            f"{doubts[0]['question']} {doubts[0]['finding'].capitalize()}.", doubts[0]["evidence_ids"]
        )
    if diagnosis["cause_grade"] == "Low":
        return point("No conclusion was reached, so there is nothing to argue against yet.", [])
    return point("Nothing that was read speaks against this conclusion.", [])


def opened(text: str) -> str:
    return text[:1].upper() + text[1:]


def point(text: str, ids: list[str]) -> dict[str, Any]:
    return {"text": text, "evidence_ids": ids[:4]}


def first_blocker(advice: dict[str, Any], proposed: bool) -> dict[str, Any] | None:
    """The first thing that has to be true before anyone acts, or the reason why nothing is proposed."""
    premises = (advice.get("decision") or {}).get("premises", [])
    if not proposed:
        blocked = next((p for p in premises if p["result"] != "supported" and p.get("needed")), None)
        if blocked:
            return point(
                f"{opened(blocked['finding'])}. Needed: {blocked['needed']}",
                blocked["evidence_ids"],
            )
        return point(opened(advice["withheld_reason"]), []) if advice.get("withheld_reason") else None
    waiting = next(
        (
            p
            for p in premises
            if p["stage"] == "before_applying" and p["result"] != "supported" and p.get("needed")
        ),
        None,
    )
    if waiting:
        return point(waiting["needed"], waiting["evidence_ids"])
    before = next((c for c in advice.get("acceptance") or [] if c["stage"] == "before"), None)
    if before:
        return point(f"{before['question']} Expected: {before['expected']}", before["evidence_ids"])
    return point(advice["prerequisites"][0], []) if advice.get("prerequisites") else None


def consequence(package: dict[str, Any]) -> dict[str, Any]:
    """Who the incident hurts, critical consumers first. Nothing is estimated: a cost is only shown if recorded."""
    rows = package["investigation"]["impact"]
    hurt = [i for i in rows if i["status"] == "confirmed_affected"]
    risk = [i for i in rows if i["status"] == "at_risk"]
    for group in (hurt, risk):
        group.sort(key=lambda i: (CRITICAL.get(i.get("criticality") or "unknown", 2), i["asset"]))
    if hurt or risk:
        first = (hurt or risk)[0]
        more = len(hurt or risk) - 1
        text = f"{first['asset']} is {'affected' if hurt else 'at risk'}: {first['reason']}."
        if more:
            text += f" {more} more {'are' if more > 1 else 'is'} {'affected' if hurt else 'at risk'}."
        if hurt and risk:
            text += (
                f" {risk[0]['asset']}{f' and {len(risk) - 1} more are' if len(risk) > 1 else ' is'} at risk."
            )
        return point(text, first["evidence_ids"])
    if package["observation"]["verdict"] == "FALSE_ALARM":
        return point("No consumer is affected.", [])
    return point("No consumer is shown to be affected in the records that were read.", [])


def decisive_record(package: dict[str, Any], proposed: bool) -> dict[str, str] | None:
    """The one record to open first: the source the proposal rests on, or else the one the cause rests on."""
    records = {e["evidence_id"]: e for e in package["evidence"]["records"]}
    choices: list[str] = []
    if proposed:
        for scenario in (package.get("challenge") or {}).get("scenarios", []):
            if scenario["role"] == "change_proof":
                choices += scenario["excluded"]["evidence_ids"]
    diagnosis = package["diagnosis"]
    root = next((c for c in diagnosis["claims"] if c["claim_id"] == diagnosis.get("root_cause")), None)
    choices += [
        *(root or {}).get("supporting_ids", []),
        *package["observation"].get("trigger_evidence_ids", []),
    ]
    for choice in choices:
        if choice in records:
            kind = records[choice]["source_type"].replace("_", " ")
            why = "the proposal rests on it" if proposed and choice == choices[0] else "the cause rests on it"
            return {
                "evidence_id": choice,
                "text": f"{kind[:1].upper()}{kind[1:]}",
                "why": why if root else "it raised the alert",
            }
    return None


def brief_of(package: dict[str, Any]) -> dict[str, Any]:
    """The first screen of a revision. The page, the report and the Markdown all show exactly this."""
    advice, diagnosis = package["recommendation"], package["diagnosis"]
    proposed = advice["status"] == "proposed_not_applied"
    seen = package["observation"]["locations"]
    named = [n for k in ("first_failing_component", "alerting_asset") if (n := seen.get(k)) not in UNNAMED]
    return {
        "component": named[0] if named else "Component not established",
        "consequence": consequence(package),
        "cause": diagnosis["root_cause_statement"],
        "response": advice.get("description") or advice.get("phase_note") or "No action is proposed.",
        "proposed": proposed,
        "cause_confidence": diagnosis["cause_grade"],
        "advice_confidence": advice.get("advice_grade") if proposed else None,
        "objection": strongest_objection(package, proposed),
        "blocker": first_blocker(advice, proposed),
        "decisive": decisive_record(package, proposed),
    }

from dataclasses import dataclass, field
from typing import Any

from tracer.domain.package import AiRole, Attempt
from tracer.domain.reasoning import Hypothesis, HypothesisStatus
from tracer.model.client import DisabledModelClient
from tracer.model.prompts import trusted
from tracer.model.schemas import SecondDecision
from tracer.model.structured import attempt_of, call_structured
from tracer.worker.analysis.facts import FACTS, FactContext, FactResult
from tracer.worker.checks import CandidateCheck, facts_resolved_by, separation
from tracer.worker.context import RunContext
from tracer.worker.deps import Deps
from tracer.worker.grading import competes, pick_leading
from tracer.worker.hypotheses import strength
from tracer.worker.state import WorkflowState

MOST_ATTEMPTS = 2
MOST_CHECKS = 8
MOST_RIVALS = 5
MOST_EVIDENCE = 8
EXPECTED_INPUT = 1500
EXPECTED_OUTPUT = 150
UNSETTLED = {HypothesisStatus.open, HypothesisStatus.unresolved, HypothesisStatus.weakened}
AGAINST = {HypothesisStatus.rejected, HypothesisStatus.weakened}


@dataclass(frozen=True)
class Contradiction:
    explanation: Hypothesis
    evidence_ids: list[str]
    text: str


@dataclass(frozen=True)
class Offer:
    checks: dict[str, CandidateCheck]
    settles: dict[str, set[str]]
    rivals: dict[str, Hypothesis]
    disproving: dict[str, dict[str, str]]
    evidence: list[str]
    contradiction: Contradiction
    problems: list[str] = field(default_factory=list)


def known_facts(state: WorkflowState, fc: FactContext) -> dict[str, FactResult]:
    asked = {
        f
        for h in state.hypotheses
        for f in (
            *h.expected_observations,
            *h.contradicting_observations,
            *h.corroborating_observations,
            *h.trigger_observations,
        )
    }
    return {f: fc.other(f) for f in sorted(asked - {"no_known_mechanism_explains"})}


def follow_explanation(state: WorkflowState, facts: dict[str, FactResult], read: set[str]) -> None:
    leading = pick_leading(state.hypotheses, facts)
    state.explanation = (
        {
            "hypothesis_id": leading.hypothesis_id,
            "against": list(leading.evidence_against),
            "read": sorted(read),
        }
        if leading
        else None
    )


def contradiction(state: WorkflowState, facts: dict[str, FactResult]) -> Contradiction | None:
    before = state.explanation
    held = next((h for h in state.hypotheses if before and h.hypothesis_id == before["hypothesis_id"]), None)
    if before is None or held is None:
        return None
    against = [i for i in held.evidence_against if i not in before["against"]]
    if held.status in AGAINST and against:
        return Contradiction(held, against, f"{', '.join(against[:4])} speaks against {held.mechanism}")
    leading = pick_leading(state.hypotheses, facts)
    if leading is None or leading.hypothesis_id == held.hypothesis_id or not competes(leading, held):
        return None
    if strength(leading, facts)[:3] <= strength(held, facts)[:3]:
        return None
    own = {
        i
        for f in (*leading.expected_observations, *leading.corroborating_observations)
        if (r := facts.get(f)) is not None and r.holds
        for i in r.evidence_ids
    }
    fresh = sorted(own - set(before["read"]), key=lambda i: (len(i), i))
    if not fresh:
        return None
    return Contradiction(
        held, fresh, f"{', '.join(fresh[:4])} fits {leading.mechanism} better than {held.mechanism}"
    )


def disproving(h: Hypothesis, settled: set[str]) -> dict[str, str]:
    return {
        **{f: "absent" for f in h.expected_observations if f in settled},
        **{f: "seen" for f in h.contradicting_observations if f in settled},
    }


def offer_of(
    state: WorkflowState,
    facts: dict[str, FactResult],
    ranked: list[CandidateCheck],
    found: Contradiction,
    book: Any,
) -> Offer:
    useful = [c for c in ranked if separation(c, state.hypotheses) > 0]
    checks = {f"K{n}": c for n, c in enumerate(useful[:MOST_CHECKS], 1)}
    settles = {
        key: {
            f
            for f in facts_resolved_by(c.capability, c.role)
            if (r := facts.get(f)) is not None and r.holds is None
        }
        for key, c in checks.items()
    }
    rivals: dict[str, Hypothesis] = {}
    ways: dict[str, dict[str, str]] = {}
    for h in sorted(state.hypotheses, key=lambda h: strength(h, facts), reverse=True):
        if (
            h.status not in UNSETTLED
            or h.source == "generic"
            or strength(h, facts)[0] == 0
            or len(rivals) == MOST_RIVALS
        ):
            continue
        reach = {f for key, c in checks.items() if h.hypothesis_id in c.informs for f in settles[key]}
        if way := disproving(h, reach):
            rivals[h.hypothesis_id], ways[h.hypothesis_id] = h, way
    telling = {
        key
        for key, c in checks.items()
        if any(i in rivals and set(ways[i]) & settles[key] for i in c.informs)
    }
    checks = {key: c for key, c in checks.items() if key in telling}
    settles = {key: settles[key] & {f for way in ways.values() for f in way} for key in checks}
    evidence = list(
        dict.fromkeys(
            [
                *found.evidence_ids,
                *found.explanation.evidence_for,
                *(i for h in rivals.values() for i in h.evidence_for),
            ]
        )
    )
    offered = [i for i in evidence if i in book.items][:MOST_EVIDENCE]
    return Offer(checks, settles, rivals, ways, offered, found)


def payload_of(offer: Offer, book: Any) -> dict[str, Any]:
    found = offer.contradiction
    return {
        "explanation": {
            "id": found.explanation.hypothesis_id,
            "mechanism": trusted(found.explanation.mechanism),
            "status": trusted(found.explanation.status.value),
        },
        "contradicted_by": [i for i in found.evidence_ids if i in offer.evidence],
        "rivals": [
            {
                "id": key,
                "mechanism": trusted(h.mechanism),
                "disproving": [
                    {"observation": trusted(f), "when": trusted(when)}
                    for f, when in sorted(offer.disproving[key].items())
                ],
            }
            for key, h in offer.rivals.items()
        ],
        "checks": [
            {
                "key": trusted(key),
                "capability": trusted(c.capability),
                "resource": c.handle.display_name,
                "informs": sorted(i for i in c.informs if i in offer.rivals),
                "settles": [trusted(f) for f in sorted(offer.settles[key])],
            }
            for key, c in offer.checks.items()
        ],
        "evidence": [
            {
                "id": i,
                "capability": trusted(book.items[i].capability),
                "excerpt": (book.items[i].excerpt or "")[:200],
            }
            for i in offer.evidence
        ],
    }


def refused(answer: SecondDecision, offer: Offer) -> str | None:
    rival, chosen = offer.rivals.get(answer.rival), offer.checks.get(answer.check)
    if rival is None:
        return "it names a rival that was not offered"
    if chosen is None:
        return "it names a check that was not offered"
    if any(i not in offer.evidence for i in answer.cited_evidence):
        return "it cites a record that was not offered"
    if not set(answer.cited_evidence) & set(offer.contradiction.evidence_ids):
        return "no cited record speaks against the earlier explanation"
    if answer.rival not in chosen.informs:
        return "the check does not concern the rival"
    if answer.disproved_by not in offer.disproving[answer.rival]:
        return "the named observation would not disprove the rival"
    if answer.disproved_by not in offer.settles[answer.check]:
        return "the check cannot show the named observation"
    return None


def told_of(check: CandidateCheck) -> str:
    return f"{check.capability} on {check.handle.display_name}"


async def reconsider(
    ctx: RunContext,
    state: WorkflowState,
    deps: Deps,
    facts: dict[str, FactResult],
    ranked: list[CandidateCheck],
) -> CandidateCheck | None:
    role = next((r for r in state.ai_roles if r.role == "planner"), None)
    if (
        role is None
        or role.status != "used"
        or len(role.decision.attempts) >= MOST_ATTEMPTS
        or isinstance(deps.model, DisabledModelClient)
        or not ranked
        or (found := contradiction(state, facts)) is None
    ):
        return None
    number = len(role.decision.attempts) + 1
    told: dict[str, Any] = {
        "number": number,
        "trigger": found.text,
        "trigger_evidence": found.evidence_ids[:MOST_EVIDENCE],
        "default_choice": told_of(ranked[0]),
    }
    offer = offer_of(state, facts, ranked, found, ctx.book)
    if len(offer.checks) < 2 or not offer.rivals or not set(offer.evidence) & set(found.evidence_ids):
        passed_over(ctx, role, told, "no choice between reads could separate the open explanations")
        return None
    if not ctx.budget.spare_call("planner", EXPECTED_INPUT, EXPECTED_OUTPUT):
        passed_over(ctx, role, told, "the remaining budget is kept for the later steps")
        return None
    result = await call_structured(
        deps.model,
        deps.prompts,
        ctx.budget,
        ctx.trace,
        "planner_second",
        payload_of(offer, ctx.book),
        SecondDecision,
        "Which read could rule out the rival that the new records favour?",
    )
    if result.value is None:
        role.decision.attempts.append(
            attempt_of("separate_rivals", result, **told, consequence="none; the rule order was kept")
        )
        return None
    answer = result.value
    if problem := refused(answer, offer):
        role.rejected += 1
        role.decision.attempts.append(
            attempt_of(
                "separate_rivals",
                result,
                **told,
                rejected=[problem],
                consequence="none; the rule order was kept",
            ).model_copy(update={"status": "rejected"})
        )
        ctx.trace.emit(
            "model_reconsidered",
            question="Which read could rule out the rival that the new records favour?",
            outcome="refused",
            detail={"reason": problem},
        )
        return None
    chosen = offer.checks[answer.check]
    rank = next(n for n, c in enumerate(ranked, 1) if c.key == chosen.key)
    role.accepted += 1
    role.decision.attempts.append(
        attempt_of(
            "separate_rivals",
            result,
            **told,
            model_choice=told_of(chosen),
            rule_rank=rank,
            rival=answer.rival,
            cited_evidence=list(dict.fromkeys(answer.cited_evidence)),
            disproved_by=answer.disproved_by,
        )
    )
    ctx.trace.emit(
        "model_reconsidered",
        question="Which read could rule out the rival that the new records favour?",
        outcome="accepted",
        evidence_ids=found.evidence_ids[:MOST_EVIDENCE],
        detail={
            "reason": f"{told_of(chosen)}, to test {offer.rivals[answer.rival].mechanism}",
            "rule_rank": rank,
            "disproved_by": answer.disproved_by,
        },
    )
    state.second_choice = {
        "key": chosen.key,
        "observation": answer.disproved_by,
        "when": offer.disproving[answer.rival][answer.disproved_by],
        "status": offer.rivals[answer.rival].status.value,
        "attempt": number,
    }
    return chosen


def passed_over(ctx: RunContext, role: AiRole, told: dict[str, Any], why: str) -> None:
    role.decision.attempts.append(
        Attempt(purpose="separate_rivals", status="skipped", fallback_reason=why, **told)
    )
    ctx.trace.emit(
        "model_reconsidered",
        question="Is a second planner decision worth its cost?",
        outcome="not asked",
        detail={"reason": why},
    )


def judge_second(state: WorkflowState, facts: dict[str, FactResult], round_size: int) -> None:
    waiting = state.second_choice
    role = next((r for r in state.ai_roles if r.role == "planner"), None)
    if waiting is None or role is None:
        return
    state.second_choice = None
    attempt = next(a for a in role.decision.attempts if a.number == waiting["attempt"])
    picked = next((s for s in state.model_checks if s["key"] == waiting["key"]), {})
    attempt.returned_evidence = list(picked.get("evidence_ids", []))[:20]
    seen = facts.get(waiting["observation"])
    text = FACTS[waiting["observation"]].description.rstrip(".")
    if seen is None or seen.holds is None:
        attempt.verdict = f"unsettled: the read did not show whether {text[0].lower()}{text[1:]}"
    else:
        disproved = seen.holds is (waiting["when"] == "seen")
        attempt.verdict = (
            f"{'disproved' if disproved else 'not disproved'}: {text} is {'true' if seen.holds else 'false'}"
        )
    rival = next(h for h in state.hypotheses if h.hypothesis_id == attempt.rival)
    moved = (
        f"{rival.mechanism} went from {waiting['status']} to {rival.status.value}"
        if rival.status.value != waiting["status"]
        else f"{rival.mechanism} stayed {rival.status.value}"
    )
    rank = attempt.rule_rank or 1
    same = (
        "the rules had the same first choice"
        if rank == 1
        else f"the rules would have made this read in the same round, as number {rank}"
        if rank <= round_size
        else f"the rules had it as number {rank}, after this round"
    )
    attempt.consequence = f"{moved}; {same}"

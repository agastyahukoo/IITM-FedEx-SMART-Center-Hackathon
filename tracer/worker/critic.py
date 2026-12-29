from dataclasses import dataclass, replace
from typing import Any

from tracer.domain.package import Attempt
from tracer.domain.reasoning import (
    Premise,
    PremiseResult,
    ProposalDecision,
    Recommendation,
    RecommendationStatus,
)
from tracer.model.prompts import trusted
from tracer.model.schemas import AdviserOutput
from tracer.model.structured import StructuredResult, attempt_of
from tracer.worker.analysis.eligibility import Case, premise
from tracer.worker.context import RunContext
from tracer.worker.state import WorkflowState

MOST_PREMISES = 10
MOST_RECORDS = 8
SETTLED = {PremiseResult.supported, PremiseResult.inapplicable}


@dataclass(frozen=True)
class Offered:
    premises: dict[str, Premise]
    records: list[str]
    disputed: dict[str, set[str]]


@dataclass(frozen=True)
class Weighed:
    attempt: Attempt
    conflict: Premise | None = None
    ask_first: str | None = None


def material(decision: ProposalDecision) -> list[Premise]:
    held = [p for p in decision.premises if p.result is not PremiseResult.inapplicable]
    return sorted(held, key=lambda p: p.result in SETTLED)[:MOST_PREMISES]


def disputes(p: Premise, state: WorkflowState) -> set[str]:
    leading = next((h for h in state.hypotheses if h.hypothesis_id == state.cause.get("hypothesis_id")), None)
    about = set(p.evidence_ids)
    found = set(p.conflicting_ids)
    for claim in state.claims:
        if claim.on_chain and about & set(claim.supporting_ids):
            found |= set(claim.conflicting_ids)
    if leading and about & set(leading.evidence_for):
        found |= set(leading.evidence_against)
    return found


def offer(ctx: RunContext, state: WorkflowState, decision: ProposalDecision) -> Offered:
    premises = {f"P{n}": p for n, p in enumerate(material(decision), 1)}
    disputed = {key: disputes(p, state) & set(ctx.book.items) for key, p in premises.items()}
    used = {i for p in premises.values() for i in p.evidence_ids}
    doubtful = sorted({i for ids in disputed.values() for i in ids}, key=lambda i: int(i[1:]))
    chain = [i for c in state.claims if c.on_chain for i in c.supporting_ids if i in ctx.book.items]
    others = [i for i in dict.fromkeys(chain) if i not in used and i not in doubtful]
    return Offered(premises, [*doubtful, *others][:MOST_RECORDS], disputed)


def payload_of(offered: Offered, ctx: RunContext) -> dict[str, Any]:
    return {
        "premises": [
            {
                "id": trusted(key),
                "question": p.question,
                "result": trusted(p.result.value),
                "evidence_ids": p.evidence_ids[:4],
            }
            for key, p in offered.premises.items()
        ],
        "other_records": [
            {"id": i, "excerpt": (ctx.book.items[i].excerpt or "")[:160]} for i in offered.records
        ],
    }


def default_premise(offered: Offered) -> Premise | None:
    return next((p for p in offered.premises.values() if p.result not in SETTLED), None)


def weigh(
    result: StructuredResult[AdviserOutput], offered: Offered, component: str, owner: str | None
) -> Weighed:
    first = default_premise(offered)
    told: dict[str, Any] = {"number": 2, "default_choice": first.question if first else None}

    def closed(consequence: str, **more: Any) -> Weighed:
        found = attempt_of("weakest_premise", result, **told, **more, consequence=consequence)
        return Weighed(shared(found))

    answer = result.value
    if answer is None:
        return closed("none; the conditions were judged by the rules alone")
    if answer.weakest_premise is None or answer.weakest_reason == "none":
        return closed("none; it named no weak premise")
    chosen = offered.premises.get(answer.weakest_premise)
    known = {*offered.records, *(i for p in offered.premises.values() for i in p.evidence_ids)}
    cited = list(dict.fromkeys(answer.weakest_evidence_ids))
    problem = (
        "it names a premise that was not offered"
        if chosen is None
        else "it cites a record that was not offered"
        if any(i not in known for i in cited)
        else None
    )
    if problem or chosen is None:
        refused = closed("none; the answer was refused", rejected=[problem or ""])
        return replace(refused, attempt=refused.attempt.model_copy(update={"status": "rejected"}))
    told |= {
        "model_choice": chosen.question,
        "cited_evidence": cited,
        "rule_rank": next(n for n, p in enumerate(offered.premises.values(), 1) if p is chosen),
    }
    against = sorted(offered.disputed[answer.weakest_premise] & set(cited))
    if answer.weakest_reason == "a_record_conflicts" and against:
        conflict = premise(
            "weakest_premise_holds",
            f"Do the records agree on this: {chosen.question}",
            False,
            f"{', '.join(against)} disputes what the change rests on",
            against=against,
            needed=f"A record that settles this for {component}: {chosen.question}",
        )
        found = attempt_of(
            "weakest_premise",
            result,
            **told,
            verdict=f"verified: {', '.join(against)} is on record against this premise",
            consequence="the change is withheld until the conflict is settled",
        )
        return Weighed(shared(found), conflict=conflict)
    if chosen.result not in SETTLED and chosen.needed:
        found = attempt_of(
            "weakest_premise",
            result,
            **told,
            verdict=f"verified: the rules also hold this premise open ({chosen.result.value.replace('_', ' ')})",
            consequence=f"asked first of {owner or f'the owner of {component}'}: {chosen.needed}",
        )
        return Weighed(shared(found), ask_first=chosen.needed)
    return closed(
        "none; a bare statement of the model changes nothing",
        verdict="not verified: no record on file speaks against this premise",
    )


def shared(attempt: Attempt) -> Attempt:
    return attempt.model_copy(
        update={"calls": 0, "latency_s": None, "input_tokens": None, "output_tokens": None}
    )


def asked_first(rec: Recommendation, need: str | None) -> Recommendation:
    if need is None or rec.status is not RecommendationStatus.proposed_not_applied:
        return rec
    if need not in rec.prerequisites:
        return rec
    rest = [p for p in rec.prerequisites if p != need]
    return rec.model_copy(update={"prerequisites": [need, *rest]})


def disputed_case(case: Case, verdict: Weighed | None) -> Case:
    return replace(case, disputed=(verdict.conflict,)) if verdict and verdict.conflict else case

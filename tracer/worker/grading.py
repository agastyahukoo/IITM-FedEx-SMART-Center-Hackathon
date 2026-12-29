import re
from dataclasses import dataclass, field

from tracer.domain.base import Grade
from tracer.domain.reasoning import Claim, ClaimStatus, Hypothesis, HypothesisStatus
from tracer.worker.analysis.facts import (
    ABSENCE_FACTS,
    FACTS,
    LOCATION_FACTS,
    SECOND_HAND_FACTS,
    TOLD_BY_FAILURE,
    FactResult,
    own_observations,
)
from tracer.worker.analysis.facts_symptoms import SYMPTOM_FACTS
from tracer.worker.book import EvidenceBook
from tracer.worker.hypotheses import strength
from tracer.worker.validator import independent_origins, strongest_rival

UNEXPLAINED = "The complete error output and logs of the first failing component, and the change records for the failure window: no known mechanism explains the failure yet"


@dataclass
class CauseGrade:
    grade: Grade
    reasons: list[str] = field(default_factory=list)
    leading: Hypothesis | None = None
    rival: Hypothesis | None = None
    missing_checks: list[str] = field(default_factory=list)
    standing: str = "none"


def lower_only(rule_grade: Grade, proposed: Grade | None) -> Grade:
    if proposed is None:
        return rule_grade
    return proposed if proposed.rank < rule_grade.rank else rule_grade


def speaks(h: Hypothesis, facts: dict[str, FactResult]) -> bool:
    own = own_observations(h, facts)
    if h.status is HypothesisStatus.weakened:
        return any(f in TOLD_BY_FAILURE or f in SYMPTOM_FACTS for f in own)
    return bool(own)


def pick_leading(
    hypotheses: list[Hypothesis], facts: dict[str, FactResult] | None = None
) -> Hypothesis | None:
    known = facts or {}
    supported = [h for h in hypotheses if h.status is HypothesisStatus.supported and h.source != "generic"]
    if supported:
        return max(supported, key=lambda h: (strength(h, known), h.source != "planner"))
    candidates = [
        h
        for h in hypotheses
        if h.status in {HypothesisStatus.open, HypothesisStatus.unresolved, HypothesisStatus.weakened}
        and h.source not in {"generic", "planner"}
        and speaks(h, known)
    ]
    return max(candidates, key=lambda h: strength(h, known), default=None)


STEP_BACK = {"input_volume_jump"}


def competes(other: Hypothesis, leading: Hypothesis) -> bool:
    if other.hypothesis_id == leading.hypothesis_id:
        return False
    held, asked = (set(h.expected_observations) - LOCATION_FACTS for h in (leading, other))
    if held < asked and asked - held <= STEP_BACK and other.status is not HypothesisStatus.supported:
        return False
    contained = {
        *leading.expected_observations,
        *leading.corroborating_observations,
        *leading.trigger_observations,
        *LOCATION_FACTS,
    }
    return other.failure_class != leading.failure_class or not set(other.expected_observations) <= contained


def unsupported_rival(
    rival: Hypothesis, leading: Hypothesis, facts: dict[str, FactResult], located: bool
) -> bool:
    if rival.defining_observed or strength(leading, facts)[0] < 2 or not located:
        return False
    own = set(rival.expected_observations) - LOCATION_FACTS - set(leading.expected_observations)
    return not any((r := facts.get(f)) is not None and r.holds is True for f in own)


def trigger_known(leading: Hypothesis, facts: dict[str, FactResult]) -> bool:
    wanted = leading.trigger_observations
    return not wanted or any((r := facts.get(f)) is not None and r.holds is True for f in wanted)


def lowered(text: str) -> str:
    text = text.rstrip(".")
    return text[:1].lower() + text[1:] if text[1:2].islower() or text[1:2] == " " else text


def reads_for(fact_id: str) -> str:
    return ", ".join(
        f"{capability} on the {role.replace('_', ' ')}" for capability, role in FACTS[fact_id].needs
    )


def in_short(gap: str) -> str:
    return lowered(re.split(r": |; | \(", gap, maxsplit=1)[0])


def missing_for(hypothesis: Hypothesis | None, facts: dict[str, FactResult]) -> list[str]:
    if hypothesis is None:
        return []
    missing = []
    for fact_id in [] if trigger_known(hypothesis, facts) else hypothesis.trigger_observations:
        result = facts.get(fact_id)
        note = f": {result.note}" if result is not None and result.note else ""
        missing.append(f"What set it off{note}")
    for fact_id in hypothesis.expected_observations:
        result = facts.get(fact_id)
        if result is not None and result.holds is not None:
            continue
        open_point = f"Whether {lowered(FACTS[fact_id].description)}"
        if needs := reads_for(fact_id):
            missing.append(f"{open_point} (needs {needs})")
        elif result is not None and result.note:
            missing.append(f"{open_point} (undecided: {result.note})")
        else:
            missing.append(f"{open_point} (needs an additional artifact)")
    return missing


def distinguishing(hypotheses: list[Hypothesis], facts: dict[str, FactResult], most: int = 4) -> list[str]:
    found: dict[str, str] = {}
    unsettled = [
        h
        for h in hypotheses
        if h.source not in {"generic", "planner"}
        and h.status in {HypothesisStatus.open, HypothesisStatus.unresolved}
    ]
    for h in sorted(unsettled, key=lambda h: strength(h, facts), reverse=True):
        undecided = [
            f
            for f in (*h.expected_observations, *h.trigger_observations)
            if FACTS[f].needs and ((r := facts.get(f)) is None or r.holds is None)
        ]
        if h.failure_class in found or not undecided:
            continue
        found[h.failure_class] = (
            f"Whether {lowered(FACTS[undecided[0]].description)}, which would point to “{h.mechanism.replace('_', ' ')}”"
            f" (needs {reads_for(undecided[0])})"
        )
    return list(found.values())[:most]


def disproved_for(hypothesis: Hypothesis, facts: dict[str, FactResult]) -> list[str]:
    return [
        f"A change or audit record that shows that {lowered(FACTS[f].description)}; the records read do not show it ({facts[f].note or 'they contradict it'})"
        for f in hypothesis.expected_observations
        if (r := facts.get(f)) is not None and r.holds is False
    ]


def grade_cause(
    hypotheses: list[Hypothesis],
    claims: list[Claim],
    facts: dict[str, FactResult],
    book: EvidenceBook,
    proposed: Grade | None = None,
    located: bool = True,
) -> CauseGrade:
    leading = pick_leading(hypotheses, facts)
    rival = strongest_rival([h for h in hypotheses if leading is None or competes(h, leading)])
    apart = [h for h in hypotheses if h.relation == "independent" and h is not leading]
    if leading is None:
        reasons = ["no mechanism is supported by the evidence read"]
        if (known := facts.get("no_known_mechanism_explains")) is not None and known.note:
            reasons.append(known.note)
        return CauseGrade(Grade.low, reasons, None, rival, [UNEXPLAINED, *distinguishing(hypotheses, facts)])
    missing = missing_for(leading, facts)
    if leading.source == "planner":
        proposed = Grade.medium if proposed is None or proposed.rank > Grade.medium.rank else proposed
        missing = [*missing, "a playbook that describes the mechanism the model proposed"]
    mechanism_claims = [c for c in claims if c.relation == "caused" and c.on_chain]
    chain = [c for c in claims if c.on_chain]
    if leading.status is HypothesisStatus.supported and mechanism_claims:
        established = all(c.status is ClaimStatus.established for c in chain)
        support_ids = sorted({i for c in chain for i in c.supporting_ids})
        origins = independent_origins(support_ids, book)
        link_origins = {c.claim_id: independent_origins(c.supporting_ids, book) for c in chain}
        rival_rejected = rival is None or (
            rival.status is HypothesisStatus.rejected and bool(rival.evidence_against)
        )
        idle = rival is not None and not rival_rejected and unsupported_rival(rival, leading, facts, located)
        contradictions = [c for c in chain if c.conflicting_ids]
        triggered = trigger_known(leading, facts)
        inferred = bool(ABSENCE_FACTS & set(leading.expected_observations)) and not any(
            c.relation == "initiated" for c in chain
        )
        if (
            established
            and origins >= 2
            and all(link_origins.values())
            and not apart
            and (rival_rejected or idle)
            and not contradictions
            and triggered
            and not inferred
        ):
            reasons = [
                "mechanism claim established",
                "every link from trigger to symptom established"
                if any(c.relation == "initiated" for c in chain)
                else "every link from the immediate cause to the symptom established; what set it off is not on record",
                f"{origins} independent origins corroborate the chain ("
                + ", ".join(f"{claim}: {count}" for claim, count in link_origins.items())
                + ")",
                f"no record supports the strongest rival {rival.hypothesis_id}, which stays an open question"
                if idle and rival is not None
                else "strongest rival rejected with evidence",
            ]
            return CauseGrade(
                lower_only(Grade.high, proposed), reasons, leading, rival, standing="established"
            )
        reasons = []
        if not established:
            reasons.append("at least one causal link is inferred, not established")
        if origins < 2:
            reasons.append(f"only {origins} independent origin supports the chain")
        if apart:
            reasons.append(
                f"{', '.join(h.hypothesis_id for h in apart)} is supported on records of its own, so this may not be the whole cause"
            )
        elif not rival_rejected and rival is not None:
            reasons.append(
                f"rival {rival.hypothesis_id} is {rival.status.value}"
                + (f"; {rival.separating_check} would separate them" if rival.separating_check else "")
            )
        if contradictions:
            reasons.append("conflicting records remain on the chain")
        if not triggered:
            reasons.append("the mechanism is shown, but no record proves what set it off")
        if inferred:
            reasons.append(
                "the mechanism rests on a record that is missing; no record shows what became of the batch"
            )
            missing = [
                *missing,
                "The delivery or load record of the missing batch, which would show whether it was sent, delayed or lost",
            ]
        rule = Grade.medium
        if origins < 2 and set(leading.expected_observations) - LOCATION_FACTS <= SECOND_HAND_FACTS:
            rule = Grade.low
            reasons.append(
                "only the failing component says this, about something outside it; no record of that thing confirms it"
            )
        return CauseGrade(lower_only(rule, proposed), reasons, leading, rival, missing, "supported")
    defining = leading.expected_observations[0] if leading.expected_observations else None
    known_true = [f for f in leading.expected_observations if facts.get(f) and facts[f].holds is True]
    if (
        defining
        and facts.get(defining)
        and facts[defining].holds is True
        and len(known_true) * 2 >= len(leading.expected_observations)
        and not any(facts.get(f) and facts[f].holds is False for f in leading.expected_observations)
    ):
        held, wanted = len(known_true), len(leading.expected_observations)
        reasons = [
            f"mechanism {leading.mechanism} is suspected: every expected observation holds, but no single record ties it to this failure"
            if held == wanted
            else f"mechanism {leading.mechanism} is suspected: {held} of {wanted} expected observations hold"
        ]
        return CauseGrade(lower_only(Grade.medium, proposed), reasons, leading, rival, missing, "suspected")
    return CauseGrade(
        Grade.low,
        ["only symptoms or weak associations are established; decisive evidence is missing"],
        leading,
        rival,
        [*missing, *disproved_for(leading, facts)] + ([] if mechanism_claims else [UNEXPLAINED]),
        "weak",
    )


def grade_advice(
    cause: Grade, target_verified: bool, semantics_verified: bool, proposed: Grade | None = None
) -> Grade:
    if cause is Grade.high and target_verified and semantics_verified:
        rule = Grade.high
    elif cause is Grade.low:
        rule = Grade.low
    else:
        rule = Grade.medium
    return lower_only(rule, proposed)

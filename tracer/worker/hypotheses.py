from collections.abc import Iterable

from tracer.domain.evidence import Evidence
from tracer.domain.reasoning import Hypothesis, HypothesisStatus
from tracer.playbooks.schema import Playbook
from tracer.worker.analysis.facts import (
    CONTEXT_FACTS,
    FACTS,
    TOLD_BY_FAILURE,
    FactContext,
    FactResult,
    own_observations,
)
from tracer.worker.analysis.facts_symptoms import SYMPTOM_FACTS


def open_from_playbooks(
    playbooks: list[Playbook], existing: list[Hypothesis], component: str | None
) -> list[Hypothesis]:
    taken = {(h.source, h.mechanism) for h in existing}
    opened: list[Hypothesis] = []
    number = len(existing)
    for playbook in playbooks:
        for mechanism in playbook.mechanisms:
            source = "generic" if playbook.id == "generic" else f"playbook:{playbook.id}"
            if (source, mechanism.id) in taken:
                continue
            number += 1
            checks = mechanism.confirming_checks + mechanism.disconfirming_checks
            cheapest = f"{checks[0].capability} on {checks[0].role}" if checks else None
            opened.append(
                Hypothesis(
                    hypothesis_id=f"H{number}",
                    failure_class=playbook.failure_class,
                    component=component,
                    mechanism=mechanism.id,
                    description=mechanism.description,
                    expected_observations=list(mechanism.expected_observations),
                    contradicting_observations=list(mechanism.contradicting_observations),
                    corroborating_observations=list(mechanism.corroborating_observations),
                    trigger_observations=list(mechanism.trigger_observations),
                    cheapest_discriminating_check=cheapest,
                    source=source,
                )
            )
    return opened


CLASS_WHEN = {"provider_incident": ("incident_of_called_service", "api_dependency")}


def shown_by(playbooks: Iterable[Playbook]) -> dict[str, set[str]]:
    found: dict[str, set[str]] = {}
    for playbook in playbooks:
        if playbook.id == "generic":
            continue
        for mechanism in playbook.mechanisms:
            wanted = {*mechanism.expected_observations, *mechanism.corroborating_observations} - CONTEXT_FACTS
            found.setdefault(playbook.failure_class, set()).update(wanted)
            if mechanism.id in CLASS_WHEN:
                found.setdefault(CLASS_WHEN[mechanism.id][1], set()).update(wanted)
    return found


def classified(h: Hypothesis, fc: FactContext) -> Hypothesis:
    observation, failure_class = CLASS_WHEN.get(h.mechanism, ("", ""))
    if not observation or fc.other(observation).holds is not True:
        return h
    return h.model_copy(update={"failure_class": failure_class})


def strength(h: Hypothesis, facts: dict[str, FactResult]) -> tuple[int, int, int, int, str]:
    states = [facts[f].holds if f in facts else None for f in h.expected_observations]
    discriminating = [
        facts[f].holds
        for f in [*h.expected_observations, *h.corroborating_observations, *h.trigger_observations]
        if f not in CONTEXT_FACTS and f in facts
    ]
    return (
        sum(1 for v in discriminating if v is True),
        -sum(1 for v in states if v is False),
        -sum(1 for v in states if v is None),
        len(set(h.evidence_for)),
        h.mechanism,
    )


def evaluate(
    hypotheses: list[Hypothesis], fc: FactContext, checks_remaining: dict[str, bool]
) -> list[Hypothesis]:
    results: dict[str, FactResult] = {}
    for hypothesis in hypotheses:
        for fact_id in [
            *hypothesis.expected_observations,
            *hypothesis.contradicting_observations,
            *hypothesis.corroborating_observations,
            *hypothesis.trigger_observations,
        ]:
            if fact_id != "no_known_mechanism_explains":
                results[fact_id] = fc.other(fact_id)
    updated: list[Hypothesis] = []
    for hypothesis in hypotheses:
        if hypothesis.source == "generic":
            updated.append(hypothesis)
            continue
        judged = classified(judge(hypothesis, fc, checks_remaining.get(hypothesis.hypothesis_id, False)), fc)
        if judged.source == "planner":
            told = {
                f for f in own_observations(judged, results) if f in TOLD_BY_FAILURE or f in SYMPTOM_FACTS
            }
            if judged.status is HypothesisStatus.supported and not told:
                judged = judged.model_copy(
                    update={
                        "status": HypothesisStatus.unresolved,
                        "closure_reason": "what it names was seen, and nothing the failure says ties it to the failure",
                    }
                )
            judged = judged.model_copy(
                update={
                    "closure_reason": f"proposed by the model and judged by the rules on registered observations: {judged.closure_reason or judged.status.value}"
                }
            )
        updated.append(judged)
    updated = relate(updated, fc)
    final = []
    for hypothesis in updated:
        if hypothesis.source == "generic":
            fc.state.hypotheses = [h for h in updated if h.source != "generic"] + [hypothesis]
            fc.results["no_known_mechanism_explains"] = FACTS["no_known_mechanism_explains"].compute(fc)
            hypothesis = judge(hypothesis, fc, False)
        final.append(hypothesis)
    return final


def own_evidence(h: Hypothesis, fc: FactContext) -> set[str]:
    """Records behind what this mechanism alone would leave, without the place, the time or the symptom."""
    facts = [*h.expected_observations, *h.corroborating_observations, *h.trigger_observations]
    return {
        i
        for f in facts
        if f not in CONTEXT_FACTS and (r := fc.results.get(f)) is not None and r.holds is True
        for i in r.evidence_ids
    }


def separating(a: Hypothesis, b: Hypothesis, facts: dict[str, FactResult]) -> str | None:
    """The cheapest permitted read whose answer would differ under the two mechanisms."""

    def stance(h: Hypothesis, fact_id: str) -> int:
        if fact_id in h.contradicting_observations:
            return -1
        return int(
            fact_id in {*h.expected_observations, *h.trigger_observations, *h.corroborating_observations}
        )

    open_facts = [
        f
        for h in (a, b)
        for f in (*h.contradicting_observations, *h.trigger_observations, *h.corroborating_observations)
        if stance(a, f) != stance(b, f)
        and FACTS[f].needs
        and (r := facts.get(f)) is not None
        and r.holds is None
    ]
    if not open_facts:
        return None
    first = min(open_facts, key=lambda f: (stance(a, f) * stance(b, f), f))
    capability, role = FACTS[first].needs[0]
    text = FACTS[first].description.rstrip(".")
    return f"{capability} on the {role.replace('_', ' ')}, to settle whether {text[0].lower()}{text[1:]}"


def same_release(general: Hypothesis, specific: Hypothesis, fc: FactContext) -> bool:
    """Whether the change behind one mechanism is only the release that carried the change behind the other."""

    def changes(h: Hypothesis) -> list[Evidence]:
        found = [fc.book.items.get(i) for i in sorted(own_evidence(h, fc))]
        return [e for e in found if e is not None and e.source_type == "deployment_event"]

    parts = [e.values for e in changes(specific) if e.values.get("setting")]
    return bool(parts) and any(
        part.get("target") == release.values.get("target")
        and set(release.values.get("files") or []) <= set(part.get("files") or [])
        for release in changes(general)
        if release.values.get("revision") and not release.values.get("setting")
        for part in parts
    )


def relate(hypotheses: list[Hypothesis], fc: FactContext) -> list[Hypothesis]:
    """Compare every supported mechanism with the strongest one.

    A mechanism that rests on the same records is either a broader reading of the strongest one or a rival to
    it. One that rests on records of its own is a cause of its own and stays supported.
    """
    best = [h for h in hypotheses if h.status is HypothesisStatus.supported]
    if len(best) < 2:
        return hypotheses
    ranked = sorted(best, key=lambda h: strength(h, fc.results), reverse=True)
    winner = ranked[0]
    lead = winner.hypothesis_id
    held = own_evidence(winner, fc)
    changed: dict[str, dict[str, object]] = {}
    for h in ranked[1:]:
        own = own_evidence(h, fc)
        if own and not own & held and h.failure_class != winner.failure_class:
            changed[h.hypothesis_id] = {
                "relation": "independent",
                "closure_reason": f"supported on records of its own, apart from those behind {lead}",
            }
        elif same_release(h, winner, fc):
            changed[h.hypothesis_id] = {
                "status": HypothesisStatus.weakened,
                "relation": "refined",
                "closure_reason": f"a broader reading of {lead}: the release it names is the one that carried that change",
            }
        elif strength(h, fc.results)[:2] == strength(winner, fc.results)[:2]:
            read = separating(winner, h, fc.results)
            changed[h.hypothesis_id] = {
                "status": HypothesisStatus.unresolved,
                "relation": "competes",
                "separating_check": read,
                "closure_reason": f"tied with {lead} on the evidence read; "
                + (f"what would separate them is {read}" if read else "the records do not separate them"),
            }
        else:
            changed[h.hypothesis_id] = {
                "status": HypothesisStatus.weakened,
                "relation": "refined",
                "closure_reason": f"explained by the more specific mechanism {lead}, which satisfies more discriminating observations",
            }
    return [
        h.model_copy(update={**changed[h.hypothesis_id], "related_to": lead})
        if h.hypothesis_id in changed
        else h
        for h in hypotheses
    ]


SEARCHED = {
    "deploy.get": "deployment_event",
    "logs.query": "service_log",
    "service_health.list": "provider_incident",
    "quota.get": "quota_usage",
    "data.profile.get": "batch_manifest",
    "warehouse.schema.get": "schema_snapshot",
    "contract.get": "data_contract",
}


def searched_records(fc: FactContext, fact_id: str) -> set[str]:
    types = {SEARCHED[cap] for cap, _ in FACTS[fact_id].needs if cap in SEARCHED}
    found = {e.evidence_id for t in types for e in fc.book.of_type(t)}
    return found or ({run.evidence_id} if (run := fc.failing_run()) is not None else set())


def judge(hypothesis: Hypothesis, fc: FactContext, more_checks: bool) -> Hypothesis:
    expected = {
        f: fc.other(f) if f != "no_known_mechanism_explains" else fc.results[f]
        for f in hypothesis.expected_observations
    }
    contradicting = {f: fc.other(f) for f in hypothesis.contradicting_observations}
    extra = [fc.other(f) for f in [*hypothesis.corroborating_observations, *hypothesis.trigger_observations]]
    evidence_for = sorted(
        {i for r in [*expected.values(), *extra] if r.holds is True for i in r.evidence_ids},
        key=lambda i: int(i[1:]),
    )
    contra_true = {f: r for f, r in contradicting.items() if r.holds is True}
    expected_false = {f: r for f, r in expected.items() if r.holds is False}
    defining = hypothesis.expected_observations[0] if hypothesis.expected_observations else None
    against = {i for r in [*contra_true.values(), *expected_false.values()] for i in r.evidence_ids}
    if defining and expected[defining].holds is False and not against:
        against = searched_records(fc, defining)
    evidence_against = sorted(against, key=lambda i: int(i[1:]))
    if contra_true:
        fact_id = sorted(contra_true)[0]
        status, reason = (
            HypothesisStatus.rejected,
            f"contradicted by observation: {FACTS[fact_id].description}",
        )
    elif defining and expected[defining].holds is False:
        note = f" ({expected[defining].note})" if expected[defining].note else ""
        status, reason = (
            HypothesisStatus.rejected,
            f"defining observation not seen: {FACTS[defining].description}{note}",
        )
    elif open_question := next(
        (
            f
            for f, r in sorted(contradicting.items())
            if r.holds is None and r.evidence_ids and all(e.holds is True for e in expected.values())
        ),
        None,
    ):
        status, reason = (
            HypothesisStatus.unresolved,
            f"a record that could contradict it is not settled: {contradicting[open_question].note}",
        )
    elif expected and set(expected) <= CONTEXT_FACTS and all(r.holds is True for r in expected.values()):
        status, reason = (
            HypothesisStatus.unresolved,
            "the records show where it failed and what stayed the same, which every cause would leave",
        )
    elif expected and all(r.holds is True for r in expected.values()):
        status, reason = (
            HypothesisStatus.supported,
            "every expected observation holds and no contradicting observation was seen",
        )
    elif expected_false:
        status, reason = (
            HypothesisStatus.weakened,
            f"expected observation not seen: {FACTS[sorted(expected_false)[0]].description}",
        )
    elif more_checks:
        status, reason = HypothesisStatus.open, None
    else:
        undecided = expected.get("no_known_mechanism_explains")
        status, reason = (
            HypothesisStatus.unresolved,
            (undecided.note if undecided else "")
            or "the records that would settle it are not among those available to read",
        )
    return hypothesis.model_copy(
        update={
            "status": status,
            "closure_reason": reason if status is not HypothesisStatus.open else None,
            "evidence_for": evidence_for,
            "evidence_against": evidence_against,
            "defining_observed": bool(defining and expected[defining].holds is True),
            "relation": "none",
            "related_to": None,
            "separating_check": None,
        }
    )

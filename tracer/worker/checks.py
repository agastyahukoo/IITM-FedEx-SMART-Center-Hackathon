from dataclasses import dataclass, field
from itertools import combinations
from typing import Any

from tracer.domain.cases import HandleView
from tracer.domain.reasoning import Hypothesis, HypothesisStatus
from tracer.gateway.catalog import CAPABILITIES
from tracer.playbooks.schema import Check, Playbook
from tracer.worker.analysis.facts import FACTS

IDENTITY_RESOLVERS = {"warehouse.job.get", "runs.list"}


@dataclass(frozen=True)
class CandidateCheck:
    key: str
    capability: str
    role: str
    handle: HandleView
    known_revision: str | None
    parameters: tuple[tuple[str, Any], ...]
    informs: frozenset[str]
    identity_resolving: bool
    size_rank: int
    question: str = field(default="", compare=False)


def check_key(
    capability: str, handle: HandleView, known_revision: str | None, parameters: dict[str, Any]
) -> str:
    return f"{capability}|{handle.handle}|{known_revision or ''}|{sorted(parameters.items())}"


def resolve_check(
    check: Check, roles: dict[str, HandleView], values: dict[str, str]
) -> tuple[CandidateCheck | None, str | None]:
    handle = roles.get(check.role)
    if handle is None:
        return None, f"{check.capability}: role {check.role} is not resolved yet"
    if handle.resource_type not in CAPABILITIES[check.capability].resource_types:
        return None, f"{check.capability}: {check.role} is a {handle.resource_type}, which it cannot read"
    revision = None
    if check.known_revision:
        placeholder = check.known_revision.strip("{}")
        revision = values.get(placeholder)
        if revision is None:
            return None, f"{check.capability}: {placeholder} is not known yet"
    parameters: dict[str, Any] = {}
    for name, template in check.parameters.items():
        key = template.strip("{}")
        if key not in values:
            return None, f"{check.capability}: {key} is not known yet"
        if values[key] == "":
            continue
        kind = CAPABILITIES[check.capability].parameters.get(name, "str")
        parameters[name] = int(values[key]) if kind == "int" else values[key]
    return (
        CandidateCheck(
            check_key(check.capability, handle, revision, parameters),
            check.capability,
            check.role,
            handle,
            revision,
            tuple(sorted(parameters.items())),
            frozenset(),
            check.capability in IDENTITY_RESOLVERS,
            CAPABILITIES[check.capability].size_rank,
            f"Does {check.capability} on {handle.display_name} settle the open hypotheses?",
        ),
        None,
    )


def facts_resolved_by(capability: str, role: str) -> set[str]:
    return {fid for fid, spec in FACTS.items() if (capability, role) in spec.needs}


def implied_checks(hypothesis: Hypothesis, declared: list[Check]) -> list[Check]:
    reads_file = any(c.capability == "repo.file_at_revision" for c in declared)
    implied = []
    for fact_id in [*hypothesis.expected_observations, *hypothesis.contradicting_observations]:
        for capability, role in FACTS[fact_id].needs:
            if capability == "repo.file_at_revision":
                if not reads_file:
                    implied.append(
                        Check(capability=capability, role=role, known_revision="{reader_revision}")
                    )
                continue
            implied.append(Check(capability=capability, role=role))
    return implied


def gather_candidates(
    playbooks: dict[str, Playbook],
    hypotheses: list[Hypothesis],
    roles: dict[str, HandleView],
    values: dict[str, str],
    done: set[str],
) -> tuple[list[CandidateCheck], list[str]]:
    informs: dict[str, set[str]] = {}
    templates: dict[str, CandidateCheck] = {}
    waiting: list[str] = []
    contested = {h.related_to for h in hypotheses if h.relation == "competes"}
    for hypothesis in hypotheses:
        settled = hypothesis.status in {HypothesisStatus.rejected, HypothesisStatus.supported}
        if settled and hypothesis.hypothesis_id not in contested:
            continue
        playbook_id = hypothesis.source.split(":", 1)[-1]
        playbook = playbooks.get(playbook_id)
        declared: list[Check] = []
        if playbook is not None:
            for mechanism in playbook.mechanisms:
                if mechanism.id == hypothesis.mechanism:
                    declared = mechanism.confirming_checks + mechanism.disconfirming_checks
            if not declared and playbook is not None:
                declared = list(playbook.fallback_checks)
        for check in [*declared, *implied_checks(hypothesis, declared)]:
            candidate, why = resolve_check(check, roles, values)
            if candidate is None:
                if why and why not in waiting:
                    waiting.append(why)
                continue
            if candidate.key in done:
                continue
            templates.setdefault(candidate.key, candidate)
            informs.setdefault(candidate.key, set()).add(hypothesis.hypothesis_id)
    candidates = [
        CandidateCheck(
            c.key,
            c.capability,
            c.role,
            c.handle,
            c.known_revision,
            c.parameters,
            frozenset(informs[c.key]),
            c.identity_resolving,
            c.size_rank,
            c.question,
        )
        for c in templates.values()
    ]
    return candidates, waiting


def separation(check: CandidateCheck, hypotheses: list[Hypothesis]) -> int:
    resolved = facts_resolved_by(check.capability, check.role)
    contested = {h.related_to for h in hypotheses if h.relation == "competes"}
    live = [
        h
        for h in hypotheses
        if h.hypothesis_id in contested
        or h.status in {HypothesisStatus.open, HypothesisStatus.unresolved, HypothesisStatus.weakened}
    ]

    def stance(h: Hypothesis) -> tuple[int, ...]:
        return tuple(
            1 if f in h.expected_observations else -1 if f in h.contradicting_observations else 0
            for f in sorted(resolved)
        )

    return sum(1 for a, b in combinations(live, 2) if stance(a) != stance(b))


def check_reason(
    check: CandidateCheck, hypotheses: list[Hypothesis], unavailable: set[tuple[str, str]]
) -> str:
    if check.identity_resolving:
        return "resolves the execution or source identity needed to interpret later evidence"
    pairs = separation(check, hypotheses)
    coverage = (
        "source previously unavailable"
        if (check.capability, check.handle.display_name) in unavailable
        else "source available or untested"
    )
    return f"separates {pairs} open hypothesis pairs at read cost rank {check.size_rank}, {coverage}"


def rank_checks(
    candidates: list[CandidateCheck],
    hypotheses: list[Hypothesis],
    unavailable: set[tuple[str, str]] | None = None,
) -> list[CandidateCheck]:
    missing = unavailable or set()
    return sorted(
        candidates,
        key=lambda c: (
            not c.identity_resolving,
            (c.capability, c.handle.display_name) in missing,
            -separation(c, hypotheses),
            c.size_rank,
            c.capability,
            c.handle.display_name,
        ),
    )

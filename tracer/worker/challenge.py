"""Would the published change still be proposed if one of its sources were missing?

The module re-runs the ordinary rules on a copy of the evidence without one source. It holds the claim and the
change fixed, reads nothing, asks no model, and can only withdraw support, never add any.
"""

import time
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass, replace

from tracer.common.canonical import canonical_json
from tracer.common.timeutil import iso
from tracer.domain.base import Grade
from tracer.domain.challenge import Challenge, ExcludedSource, PremiseChange, Scenario
from tracer.domain.evidence import Evidence
from tracer.domain.reasoning import (
    Claim,
    ClaimStatus,
    Hypothesis,
    Operation,
    Premise,
    PremiseResult,
    PremiseStage,
    ProposalDecision,
    Recommendation,
    RecommendationStatus,
)
from tracer.playbooks.registry import PlaybookRegistry
from tracer.worker.analysis.eligibility import POLICY_VERSION, Case, decide
from tracer.worker.analysis.facts import FactContext, evaluate_all
from tracer.worker.analysis.traversal import build_graph
from tracer.worker.book import EvidenceBook
from tracer.worker.grading import grade_cause, pick_leading
from tracer.worker.hypotheses import evaluate
from tracer.worker.roles import resolve_roles
from tracer.worker.stages.common import merge_lineage
from tracer.worker.stages.diagnose import ClaimBuilder, cap_grade, in_place, note_open_rival
from tracer.worker.stages.investigate import compare_runs
from tracer.worker.state import WorkflowState
from tracer.worker.validator import ValidationContext, validate_claims

KNOWN = {
    Operation.rename_field: "a documented field replacement",
    Operation.restore_setting: "a setting put back to its earlier value",
    Operation.restore_version: "a library put back to its earlier version",
    Operation.restore_lines: "a release undone in one place",
    Operation.restore_binding: "an access grant restored",
    Operation.cast_field: "a type cast in one place",
    Operation.guard_division: "a guard against division by zero",
    Operation.qualify_name: "a name tied to one input",
    Operation.leave_out_field: "a new column left out",
}
TIME_LIMIT_S = 5.0
LABELS = {"identity", "contract_id", "deploy_id", "event_id", "manifest_id", "policy_id"}
KINDS = {
    "data_contract": "data contract",
    "repo_file": "code file",
    "schema_snapshot": "schema snapshot",
    "deployment_event": "change record",
    "task_run": "run record",
    "warehouse_job": "warehouse job",
    "batch_manifest": "batch manifest",
    "metric_sample": "metric",
    "service_log": "service log",
    "provider_incident": "provider incident",
    "quota_usage": "quota reading",
    "past_incident": "past incident",
}
CONTROLS = (
    "deployment_event",
    "provider_incident",
    "quota_usage",
    "service_log",
    "data_contract",
    "batch_manifest",
    "past_incident",
    "task_run",
)
STANDS = {"established", "supported"}


@dataclass(frozen=True)
class Source:
    """Every record that goes back to one underlying record, copies included."""

    records: tuple[Evidence, ...]

    @property
    def ids(self) -> set[str]:
        return {e.evidence_id for e in self.records}

    @property
    def kind(self) -> str:
        return self.records[0].source_type

    @property
    def label(self) -> str:
        first, v = self.records[0], self.records[0].values
        kind = KINDS.get(first.source_type, first.source_type.replace("_", " "))
        names = {
            "data_contract": f"version {v.get('version')} of {v.get('asset')}",
            "repo_file": f"{v.get('path')} at {first.revision}",
            "schema_snapshot": f"of {v.get('table')}",
            "deployment_event": f"{v.get('setting') or v.get('revision') or v.get('deploy_id')} on {v.get('target')}",
            "task_run": f"{v.get('task')} {v.get('run_id')}",
            "warehouse_job": f"{v.get('job_id')}",
            "batch_manifest": f"of {v.get('asset')}",
        }
        name = names.get(first.source_type) or first.origin_key.partition(":")[2] or first.origin_key
        at = (
            f", {iso(first.event_time)}"
            if first.source_type == "schema_snapshot" and first.event_time
            else ""
        )
        copies = f" and {len(self.records) - 1} more of the same" if len(self.records) > 1 else ""
        return f"{kind} {name}{at}{copies}"


def underlying(record: Evidence) -> str:
    """The record that a read goes back to. Two excerpts of one file revision are one source."""
    v = record.values
    if record.source_type == "repo_file":
        return f"repo:{v.get('repo')}:{v.get('path')}:{record.revision}"
    if record.source_type == "metric_sample":
        return f"metric:{v.get('asset')}:{v.get('metric')}"
    return record.origin_key


def sources_of(book: EvidenceBook) -> list[Source]:
    """Group records by origin, and count exact copies under another label as one source."""
    leader: dict[str, str] = {}

    def find(i: str) -> str:
        while leader[i] != i:
            i = leader[i]
        return i

    seen: dict[tuple[str, str], str] = {}
    for record in sorted(book.items.values(), key=number):
        ident = record.evidence_id
        leader[ident] = ident
        said = {k: v for k, v in record.values.items() if k not in LABELS}
        keys = [("origin", underlying(record))]
        if said and record.source_type != "repo_file":
            keys.append((record.source_type, canonical_json(said).decode()))
        for key in keys:
            if key in seen:
                leader[find(ident)] = find(seen[key])
            else:
                seen[key] = ident
    groups: dict[str, list[Evidence]] = defaultdict(list)
    for record in sorted(book.items.values(), key=number):
        groups[find(record.evidence_id)].append(record)
    return [Source(tuple(g)) for g in groups.values()]


def number(record: Evidence) -> int:
    return int(record.evidence_id[1:])


def without(book: EvidenceBook, gone: set[str]) -> tuple[EvidenceBook, list[str]]:
    """A new book without these records, without what was derived from them and without names only they gave."""
    items = {i: e for i, e in book.items.items() if i not in gone}
    lost = set(gone)
    while more := {
        d.derivation_id
        for d in book.derivations.values()
        if set(d.inputs) & lost and d.derivation_id not in lost
    }:
        lost |= more
    derivations = {i: d for i, d in book.derivations.items() if i not in lost}
    used = {e.resource_handle for e in items.values()}
    said = canonical_json([e.values for e in items.values()]).decode()
    handles = {
        i: h
        for i, h in book.handles.items()
        if h.discovered_in not in gone or i in used or h.display_name in said
    }
    return EvidenceBook(items, handles, derivations), sorted(lost - gone, key=lambda i: int(i[1:]))


@dataclass
class Assessment:
    mechanism: str | None
    standing: str
    grade: Grade
    claims: list[Claim]
    decision: ProposalDecision
    located: bool

    def premises(self) -> dict[str, Premise]:
        return {p.premise_id: p for p in self.decision.premises if p.stage is PremiseStage.before_proposing}

    def chain(self) -> list[Claim]:
        return [c for c in self.claims if c.on_chain and c.status is not ClaimStatus.rejected]


@dataclass(frozen=True)
class Subject:
    """What stays fixed: the component, the batch, the mechanism and the change."""

    state: WorkflowState
    advice: Recommendation
    leading: Hypothesis
    registry: PlaybookRegistry
    patch_limit: int
    least_points: int


def assess(subject: Subject, book: EvidenceBook) -> Assessment:
    """The ordinary rules, applied to one set of records."""
    known = subject.state
    state = known.model_copy(
        update={
            "edges": [],
            "comparison": {},
            "roles": {},
            "claims": [],
            "open_questions": [],
            "separate_issues": [],
            "lateness": known.lateness
            if any(d.kind == "lateness" for d in book.derivations.values())
            else {},
            "locations": {
                **known.locations,
                "trigger_evidence_ids": [
                    i
                    for i in known.locations.get("trigger_evidence_ids", [])
                    if i in book.items or i in book.derivations
                ],
                "disputed_failure": i
                if (i := known.locations.get("disputed_failure")) in book.items
                else None,
            },
        }
    )
    merge_lineage(book, state)
    if (pair := compare_runs(book, state)) is not None:
        state.comparison = {
            "healthy_evidence": pair.healthy.evidence_id if pair.healthy else None,
            "failing_evidence": pair.failing.evidence_id,
        }
    fc = FactContext(book, state, resolve_roles(state, book))
    fc.patch_limit = subject.patch_limit
    evaluate_all(fc)
    state.hypotheses = evaluate([h for h in known.hypotheses if h.source != "planner"], fc, {})
    leading = pick_leading(state.hypotheses, fc.results)
    builder = ClaimBuilder(book, state, fc, leading)
    builder.build_chain()
    note_open_rival(state, leading)
    graph = build_graph([(e["from"], e["to"], e["verification"]) for e in state.edges])
    component = str(state.locations.get("first_failing_component"))
    claims, _ = validate_claims(
        builder.claims,
        ValidationContext(
            book,
            fc.results,
            state.hypotheses,
            graph,
            component,
            state.open_questions,
            state.verdict,
            state.target_batch,
            leading.hypothesis_id if leading else None,
        ),
    )
    grade = grade_cause(state.hypotheses, claims, fc.results, book, located=in_place(fc, leading))
    cap_grade(grade, state, fc, claims, subject.least_points)
    same = grade.leading is not None and grade.leading.mechanism == subject.leading.mechanism
    case = Case(
        fc,
        claims if same else [],
        grade.grade if same else Grade.low,
        component,
        subject.registry.policy_for(subject.leading.source),
        subject.leading.mechanism,
        tuple(h for h in state.hypotheses if leading and h.related_to == leading.hypothesis_id),
    )
    return Assessment(
        grade.leading.mechanism if grade.leading else None,
        grade.standing,
        grade.grade,
        claims,
        decide(subject.advice, case),
        fc.failure() is not None,
    )


def differs(subject: Subject, base: Assessment) -> str | None:
    """Why the full evidence does not lead back to what was published, if it does not."""
    published = subject.advice.decision
    rule_grade = subject.state.cause.get("rule_grade")
    if base.mechanism != subject.leading.mechanism:
        return "the full evidence does not lead back to the published cause"
    if base.grade.value != rule_grade:
        return f"the full evidence gives the cause {base.grade.value} confidence, not {rule_grade}"
    if published is None or base.decision.outcome != published.outcome:
        return "the full evidence does not lead back to the published decision"
    before = {p.premise_id: p.result for p in published.premises if p.stage is PremiseStage.before_proposing}
    if before != {k: p.result for k, p in base.premises().items()}:
        return "a condition of the published decision comes out differently on the full evidence"
    return None


# Which sources to leave out


def failure_ids(subject: Subject, book: EvidenceBook) -> set[str]:
    """The failure itself is what both conclusions are about, so it is never left out."""
    state = subject.state
    fc = FactContext(book, state, resolve_roles(state, book))
    records = [fc.failure(), *fc.failing_jobs(), *book.of_type("alert"), *(e for e, _ in fc.error_sources())]
    return {e.evidence_id for e in records if e is not None}


def choose(subject: Subject, book: EvidenceBook, base: Assessment) -> list[tuple[str, Source]]:
    """The source the change leans on most, one the diagnosis leans on, and one that neither uses."""
    fixed = failure_ids(subject, book)
    pool = [s for s in sources_of(book) if not s.ids & fixed]
    chain = base.chain()
    essential = [
        p
        for p in base.premises().values()
        if p.result is PremiseResult.supported and p.evidence_ids and p.premise_id != "cause_supported"
    ]
    told = {i for c in chain for i in c.supporting_ids}

    def premises_on(s: Source) -> int:
        return sum(bool(s.ids & set(p.evidence_ids)) for p in essential)

    def latest(s: Source) -> float:
        return max((e.event_time.timestamp() for e in s.records if e.event_time), default=0.0)

    def alone(s: Source) -> int:
        return sum(set(c.supporting_ids) <= s.ids for c in chain)

    def claims_on(s: Source) -> int:
        return sum(bool(s.ids & set(c.supporting_ids)) for c in chain)

    chosen: list[tuple[str, Source]] = []
    if proof := [s for s in pool if premises_on(s)]:
        best = max(proof, key=lambda s: (premises_on(s), not s.ids & told, latest(s), -number(s.records[0])))
        chosen.append(("change_proof", best))
    taken = {i for _, s in chosen for i in s.ids}
    if cause := [s for s in pool if claims_on(s) and not s.ids & taken]:
        best = max(
            cause,
            key=lambda s: (alone(s) > 0, premises_on(s), claims_on(s), latest(s), -number(s.records[0])),
        )
        chosen.append(("diagnosis_proof", best))
    cited = told | {i for p in base.decision.premises for i in [*p.evidence_ids, *p.conflicting_ids]}
    cited |= {i for c in base.claims for i in [*c.supporting_ids, *c.conflicting_ids]}
    cited |= {i for d in book.derivations.values() for i in d.inputs}
    cited |= set(subject.advice.evidence_ids) | set(subject.leading.evidence_for)
    if spare := [s for s in pool if s.kind in CONTROLS and not s.ids & (cited | taken)]:
        best = min(spare, key=lambda s: (CONTROLS.index(s.kind), -latest(s), number(s.records[0])))
        chosen.append(("control", best))
    return chosen


# What each exclusion changes


def scenario(
    n: int, role: str, source: Source, subject: Subject, book: EvidenceBook, base: Assessment
) -> Scenario:
    view, derived = without(book, source.ids)
    after = assess(subject, view)
    same = after.mechanism == subject.leading.mechanism and after.standing in STANDS
    gone = base.located and not after.located
    diagnosis = "outside_scope" if gone else "cause_supported" if same else "cause_needs_evidence"
    grade = min(base.grade, after.grade, key=lambda g: g.rank) if same else Grade.low
    held, now = base.premises(), after.premises()
    changed = [
        PremiseChange(
            premise_id=k,
            question=p.question,
            before=held[k].result if k in held else PremiseResult.inapplicable,
            after=p.result,
            finding=p.finding,
            needed=p.needed,
            evidence_ids=p.evidence_ids,
        )
        for k, p in now.items()
        if k not in held or held[k].result is not p.result
    ]
    changed += [
        PremiseChange(
            premise_id=k,
            question=p.question,
            before=p.result,
            after=PremiseResult.unknown,
            finding="the records left do not reach this question",
            needed=p.needed,
        )
        for k, p in held.items()
        if k not in now and p.result is PremiseResult.supported
    ]
    kept = after.decision.outcome == "proposed" and same
    proposal = "cannot_assess" if gone else "still_supported" if kept else "withheld"
    blocked = [p for p in now.values() if p.blocks]
    told = {c.statement for c in after.chain()}
    lost = [c.statement for c in base.chain() if c.statement not in told]
    kept_statements = [c.statement for c in base.chain() if c.statement in told]
    support = [i for p in now.values() if p.result is PremiseResult.supported for i in p.evidence_ids]
    support += [i for c in after.chain() for i in c.supporting_ids]
    request = next((p.needed for p in blocked if p.needed), None)
    codes = [f"{c.premise_id}:{c.before.value}->{c.after.value}" for c in changed]
    codes += [f"cause:{base.grade.value}->{grade.value}"] if grade is not base.grade else []
    return Scenario(
        scenario_id=f"S{n}",
        role=role,
        excluded=ExcludedSource(
            label=source.label,
            origins=sorted({underlying(e) for e in source.records}),
            evidence_ids=[e.evidence_id for e in source.records],
            derivation_ids=derived,
        ),
        diagnosis=diagnosis,
        cause_grade=grade,
        proposal=proposal,
        changed_premises=changed,
        remaining_ids=sorted(dict.fromkeys(support), key=lambda i: (i[0], int(i[1:]))),
        lost_statements=lost,
        kept_statements=kept_statements,
        request=request if proposal == "withheld" else None,
        explanation=explain(source, base.grade, grade, diagnosis, proposal, blocked, role),
        reason_codes=codes or ["nothing_changed"],
    )


def explain(
    source: Source,
    before: Grade,
    grade: Grade,
    diagnosis: str,
    proposal: str,
    blocked: list[Premise],
    role: str,
) -> str:
    cause = {
        "cause_supported": "the cause stands as before"
        if grade is before
        else f"the cause still stands, with {grade.value} instead of {before.value} confidence",
        "cause_needs_evidence": "the records left no longer support the cause",
        "outside_scope": "the failure itself is no longer on record",
    }[diagnosis]
    if proposal == "withheld":
        why = blocked[0].finding.rstrip(".") if blocked else "a condition for it is no longer met"
        change = f"Tracer would withhold the change: {why}."
    elif proposal == "cannot_assess":
        change = "The change cannot be judged without it."
    elif role == "control":
        change = "The change does not depend on this record."
    else:
        change = "Other sources still meet every condition for the change."
    return f"Without the {source.label}, {cause}. {change}"


def limits(subject: Subject) -> list[str]:
    change = subject.advice.proposed_change
    found = [
        "Only records that this investigation had already read were weighed again; nothing was read, run or changed.",
        "It shows what the decision rests on. It does not show that the change will work in production.",
    ]
    if change is not None and change.operation is Operation.rename_field:
        found += [
            f"{change.file} was read as plain SQL in the lines retrieved; templates and macros are not expanded.",
            "No record says whether older partitions are still read, or what contracts downstream consumers hold.",
        ]
    elif change is not None and change.operation is Operation.restore_setting:
        found.append(
            f"The value of {change.setting} in use now was not read; the change records stop at the cutoff."
        )
    return found


def unavailable(reason: str) -> Challenge:
    return Challenge(status="unavailable", reason=reason)


def challenge(
    state: WorkflowState,
    book: EvidenceBook,
    registry: PlaybookRegistry,
    patch_limit: int,
    least_points: int,
    clock: Callable[[], float] = time.monotonic,
    limit_s: float = TIME_LIMIT_S,
) -> Challenge:
    started = clock()
    advice = state.recommendation
    if advice is None or advice.status is not RecommendationStatus.proposed_not_applied:
        return unavailable("no change is proposed, so there is no change to challenge")
    change = advice.proposed_change
    if change is None:
        return unavailable("the advice proposes no exact change, so there is nothing to compare")
    if change.operation not in KNOWN:
        return unavailable("the change is of a kind that has no declared conditions to compare")
    leading = next((h for h in state.hypotheses if h.hypothesis_id == state.cause.get("hypothesis_id")), None)
    if leading is None or leading.source == "planner":
        return unavailable("no declared mechanism stands behind the change")
    subject = Subject(state, advice, leading, registry, patch_limit, least_points)
    base = assess(subject, replace(book))
    if problem := differs(subject, base):
        return unavailable(problem)
    scenarios = []
    for n, (role, source) in enumerate(choose(subject, book, base), 1):
        if clock() - started > limit_s:
            return unavailable("the comparison did not finish in the time set aside for it")
        scenarios.append(scenario(n, role, source, subject, book, base))
    if not scenarios:
        return unavailable("no source can be left out on its own")
    return Challenge(
        status="available",
        policy_version=POLICY_VERSION,
        component=state.locations.get("first_failing_component"),
        mechanism=leading.mechanism,
        change=KNOWN[change.operation],
        cause_grade=base.grade,
        premises_checked=len(base.premises()),
        scenarios=scenarios,
        limitations=limits(subject),
        runtime_ms=round((clock() - started) * 1000, 1),
    )

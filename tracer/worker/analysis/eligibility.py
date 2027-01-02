import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal

from tracer.common.timeutil import iso, parse_ts
from tracer.domain.base import Grade
from tracer.domain.evidence import Evidence
from tracer.domain.reasoning import (
    ChangeKind,
    ChangeScope,
    Claim,
    ClaimStatus,
    Hypothesis,
    Operation,
    Premise,
    PremiseResult,
    PremiseStage,
    ProposalDecision,
    ProposedChange,
    Recommendation,
    RecommendationStatus,
    Rehearsal,
    ResponseType,
    ValidationStatus,
)
from tracer.playbooks.schema import Playbook
from tracer.worker.analysis import equivalence, patch
from tracer.worker.analysis.facts import FactContext, change_kind
from tracer.worker.analysis.facts_changes import in_effect, same_revision

POLICY_VERSION = "1.2"
BROAD_ROLE = re.compile(r"(?i)^(?:roles/)?(?:editor|[\w.]*(?:admin|owner))$|[*]")
PUBLIC_MEMBER = re.compile(r"(?i)\b(?:allusers|allauthenticatedusers)\b")
RENAMED = "field_changed_at_source_reader_unchanged"
REHEARSED = {
    "confirmed": PremiseResult.supported,
    "runs": PremiseResult.supported,
    "fails": PremiseResult.contradicted,
    "differs": PremiseResult.contradicted,
    "not_reproduced": PremiseResult.unavailable,
    "unavailable": PremiseResult.unavailable,
}
VALIDATED: dict[PremiseResult, Literal["passed", "failed", "unavailable"]] = {
    PremiseResult.supported: "passed",
    PremiseResult.contradicted: "failed",
    PremiseResult.unavailable: "unavailable",
}
TRY_IT = "A run of the changed query on one known good batch, with its keys and totals compared"
REPLAYS = {ResponseType.wait_and_recheck, ResponseType.config_change, ResponseType.code_change}


@dataclass(frozen=True)
class Case:
    fc: FactContext
    claims: list[Claim]
    grade: Grade
    component: str
    playbook: Playbook
    mechanism: str | None = None
    rivals: tuple[Hypothesis, ...] = ()
    disputed: tuple[Premise, ...] = ()

    def change_record(self, change: ProposedChange) -> Evidence | None:
        cited = (self.fc.book.items.get(i) for i in change.evidence_ids)
        return next((e for e in cited if e is not None and e.source_type == "deployment_event"), None)


def premise(
    premise_id: str,
    question: str,
    result: PremiseResult | bool | None,
    finding: str,
    ids: list[str] | None = None,
    *,
    needed: str | None = None,
    against: list[str] | None = None,
    stage: PremiseStage = PremiseStage.before_proposing,
) -> Premise:
    state = (
        result
        if isinstance(result, PremiseResult)
        else PremiseResult.unknown
        if result is None
        else PremiseResult.supported
        if result
        else PremiseResult.contradicted
    )
    open_ = state not in {PremiseResult.supported, PremiseResult.inapplicable}
    return Premise(
        premise_id=premise_id,
        question=question,
        result=state,
        stage=stage,
        finding=finding,
        evidence_ids=list(dict.fromkeys(ids or [])),
        conflicting_ids=list(dict.fromkeys(against or [])),
        needed=needed if open_ else None,
    )


def cause_premise(case: Case) -> Premise:
    causes = [c for c in case.claims if c.relation == "caused" and c.on_chain]
    held = [c for c in causes if c.status is not ClaimStatus.rejected]
    known = bool(held) and case.grade is not Grade.low
    if not causes and case.grade is not Grade.low and case.fc.failure() is None:
        absent, stopped = case.fc.other("expected_run_absent"), case.fc.other("run_stopped_by_change")
        if absent.holds is True and stopped.holds is True:
            return premise(
                "cause_supported",
                "Is the cause that this change addresses supported by the records?",
                True,
                "the run that was due did not start, and a change that stops it was made after the last run",
                [*absent.evidence_ids, *stopped.evidence_ids],
            )
    return premise(
        "cause_supported",
        "Is the cause that this change addresses supported by the records?",
        True if known else None,
        held[0].statement if known else "no mechanism claim stands on the records read",
        [i for c in held for i in c.supporting_ids],
        against=[i for c in held for i in c.conflicting_ids],
        needed=f"The records that establish why {case.component} failed",
    )


def rival_premises(case: Case, change: ProposedChange) -> list[Premise]:
    found = []
    for rival in case.rivals:
        what = rival.description.rstrip(".") or rival.mechanism.replace("_", " ")
        if rival.relation == "independent":
            found.append(
                premise(
                    "other_cause",
                    "Is this the only cause of the failure?",
                    None,
                    f"{rival.hypothesis_id} is supported as well: {what}",
                    rival.evidence_for,
                    needed=f"Settle {rival.hypothesis_id} too; this change does not correct it: {what}",
                    stage=PremiseStage.before_applying,
                )
            )
        elif rival.relation == "competes":
            covered = bool(set(change.evidence_ids) & set(rival.evidence_for))
            found.append(
                premise(
                    "no_tied_rival",
                    "Would this change also be right if the tied explanation is the true one?",
                    True if covered else None,
                    f"it settles {rival.hypothesis_id} as well, which rests on the same record"
                    if covered
                    else f"the records support {rival.hypothesis_id} equally: {what}",
                    rival.evidence_for,
                    needed=rival.separating_check
                    or f"A record that tells this cause from {rival.hypothesis_id}: {what}",
                )
            )
    return found


def side_of(diff: str) -> tuple[dict[int, str], list[int]]:
    expected: dict[int, str] = {}
    touched: list[int] = []
    number = 0
    for line in diff.splitlines():
        if match := re.match(r"@@ -(\d+)", line):
            number = int(match[1])
        elif line.startswith(("---", "+++")) and number == 0:
            continue
        elif line.startswith("+"):
            touched.append(max(1, number - 1))
        elif number:
            expected[number] = line[1:]
            if line.startswith("-"):
                touched.append(number)
            number += 1
    return expected, sorted(set(touched))


def file_records(case: Case, change: ProposedChange) -> list[Evidence]:
    return [
        e
        for e in case.fc.book.of_type("repo_file")
        if e.values.get("path") == change.file
        and (change.repository is None or e.values.get("repo") == change.repository)
        and same_revision(e.revision, change.revision)
    ]


def named_by(case: Case, change: ProposedChange) -> list[str]:
    fc, path = case.fc, str(change.file)
    run = fc.failure()
    ids = [j.evidence_id for j in fc.failing_jobs() if (j.values.get("query_file") or {}).get("path") == path]
    if run is not None and (run.values.get("code_file") or {}).get("path") == path:
        ids.append(run.evidence_id)
    if (said := fc.reading().file) and (path.endswith(said.strip("/")) or said.endswith(path)):
        ids += [e.evidence_id for e, _ in fc.error_sources()]
    for release in fc.book.of_type("deployment_event"):
        files = [str(f) for f in release.values.get("files") or []]
        target = str(release.values.get("target") or "")
        if files == [path] and target in fc.workload():
            ids.append(release.evidence_id)
    return ids


def reader_premise(case: Case, change: ProposedChange) -> Premise:
    ids = named_by(case, change)
    return premise(
        "file_identified",
        f"Is {change.file} the file that the failing work ran?",
        bool(ids) or None,
        f"a run, job or release record of {case.component} names it"
        if ids
        else f"no record names {change.file} as the file that {case.component} ran",
        ids,
        needed=f"The run or job record that names the file {case.component} executed",
    )


def only_in_new(case: Case, change: ProposedChange) -> list[str]:
    names = {n.lower() for n in case.fc.reading().names}
    files = case.fc.book.of_type("repo_file")
    mine = [e for e in files if e in file_records(case, change)]
    earlier = [e for e in files if e.values.get("path") == change.file and e not in mine]
    if not names or not mine or not earlier:
        return []

    def words(records: list[Evidence]) -> set[str]:
        text = " ".join(str(v) for e in records for v in (e.values.get("lines") or {}).values())
        return {w.lower() for w in re.findall(r"[A-Za-z_]\w*", text)}

    return sorted((names & words(mine)) - words(earlier))


def revision_premise(case: Case, change: ProposedChange) -> Premise:
    fc = case.fc
    run = fc.failure()
    question = f"Did the failing batch run revision {change.revision}?"
    needed = f"The run record of {case.component} with the code revision it used"
    files = [e.evidence_id for e in file_records(case, change)]
    ran = [
        (e.evidence_id, revision)
        for e, revision in [
            *([(run, run.revision)] if run is not None else []),
            *((j, (j.values.get("query_file") or {}).get("revision")) for j in fc.failing_jobs()),
        ]
        if revision
    ]
    if wrong := [i for i, revision in ran if not same_revision(revision, change.revision)]:
        return premise(
            "revision_deployed",
            question,
            False,
            f"a run or job record names a revision other than {change.revision}",
            files,
            against=wrong,
            needed=needed,
        )
    if ran and files:
        return premise(
            "revision_deployed",
            question,
            True,
            "the run and the file carry the same revision",
            [*files, *(i for i, _ in ran)],
        )
    if files and (told := only_in_new(case, change)):
        return premise(
            "revision_deployed",
            question,
            True,
            f"the error names {', '.join(told)}, which only this revision contains",
            [*files, *(e.evidence_id for e, _ in fc.error_sources())],
        )
    if ran:
        return premise(
            "revision_deployed",
            question,
            None,
            f"the run names revision {change.revision}, but {change.file} was not read at that revision",
            needed=f"{change.file} at revision {change.revision}",
        )
    return premise("revision_deployed", question, None, "no record says which revision ran", needed=needed)


def span_premise(case: Case, change: ProposedChange) -> Premise:
    expected, _ = side_of(change.diff)
    question = "Do the lines in the diff match the file as it was read?"
    needed = f"{change.file} at revision {change.revision}, with every line around the edit"
    records = file_records(case, change)
    for record in records:
        lines = {int(k): str(v) for k, v in (record.values.get("lines") or {}).items()}
        if expected and all(lines.get(n) == text for n, text in expected.items()):
            return premise(
                "lines_match", question, True, "every line shown was read in one piece", [record.evidence_id]
            )
    return premise(
        "lines_match",
        question,
        False if records else None,
        f"{change.file} as it was read does not hold these lines"
        if records
        else f"{change.file} was not read",
        against=[e.evidence_id for e in records],
        needed=needed,
    )


def edit_premise(case: Case, change: ProposedChange) -> Premise:
    fc = case.fc
    question = "Does the edit touch the code that the failure points to?"
    expected, touched = side_of(change.diff)
    told = [e.evidence_id for e, _ in fc.error_sources()]
    line, names = fc.failure_line(), {n.lower() for n in fc.reading().names}
    near = 2 if "query" in fc.reading().symptoms and change.operation is Operation.restore_lines else 0
    needed = f"The complete error of {case.component}, with the line it stopped at"
    if line is not None and line.isdigit():
        hit = [n for n in touched if 0 <= int(line) - n <= near or n == int(line)]
        return premise(
            "edit_causal",
            question,
            bool(hit),
            f"the failure names line {line}, which the edit {'changes' if hit else 'does not change'}",
            told if hit else [],
            against=[] if hit else told,
            needed=needed,
        )
    said = {w.lower() for n in touched for w in re.findall(r"[A-Za-z_]\w*", expected.get(n, ""))}
    if shared := sorted(names & said):
        return premise(
            "edit_causal",
            question,
            True,
            f"the failure names {', '.join(shared)}, which the edit reads",
            told,
        )
    fits = fc.other("query_change_fits_anomaly")
    output = fc.other("output_anomaly_with_normal_input")
    if not fc.error_text() and change.operation is Operation.restore_lines:
        if output.holds is True:
            return premise(
                "edit_causal",
                question,
                True,
                "the output changed while its input did not, and this is the only edit in the release",
                output.evidence_ids,
            )
        if fits.holds is True:
            return premise("edit_causal", question, True, fits.says, fits.evidence_ids)
    return premise(
        "edit_causal",
        question,
        None,
        "the failure names neither a line nor a field of this edit",
        told,
        needed=needed,
    )


MEANING = {
    "type": ("same_type", "data type"),
    "unit": ("same_unit", "unit"),
    "scale": ("same_scale", "scale"),
    "nullable": ("same_null_policy", "null policy"),
    "currency": ("same_currency", "currency"),
}


def meaning_premises(case: Case) -> list[Premise]:
    fc = case.fc
    found = equivalence.equivalence(fc)
    table = fc.input_name() or "the input"
    contracts = [
        i for i in found.ids if (e := fc.book.items.get(i)) and e.source_type == "data_contract"
    ] or found.ids
    named = found.new is not None
    naming = [
        i
        for i in contracts
        if named and found.new in {str(f["name"]) for f in equivalence.fields_of(fc.book.items[i])}
    ]
    premises = [
        premise(
            "replacement_documented",
            f"Does a contract in force name what replaced {found.old or 'the removed field'}?",
            True if named else None,
            f"{found.new} is documented as the replacement of {found.old}" if named else found.problem,
            naming or contracts,
            needed=f"The contract of {table} in force for the failing batch that names the replacement",
        )
    ]
    properties = {p.name: p for p in found.properties}
    if (
        named
        and not found.problem
        and (unsettled := [p for p in found.properties if p.standing == "unstated"])
    ):
        ids = list(dict.fromkeys(i for p in unsettled for i in p.source_ids)) or contracts
        premises.append(
            premise(
                "meaning_confirmed",
                f"Do {found.old} and {found.new} mean the same to the business?",
                None,
                f"{found.new} is recorded as the replacement of {found.old}, but {'; '.join(equivalence.told(unsettled))}",
                ids,
                needed=f"Confirm with the owner of {table} that {found.old} and {found.new} mean the same: a contract version"
                " that declares it, or the values of both fields for the same keys",
                stage=PremiseStage.before_applying,
            )
        )
    dimensions = MEANING | {name: (f"same_{name}", label) for name, label in equivalence.BUSINESS.items()}
    for name, (premise_id, label) in dimensions.items():
        item = properties.get(name)
        if item is None and (name in equivalence.WHEN_STATED or not named):
            continue
        if item is not None and item.standing == "unstated":
            continue
        question = f"Do both fields have the same {label}?"
        needed = f"The {label} of {found.old} and {found.new}, from the owner of {table}"
        if item is None:
            premises.append(premise(premise_id, question, None, found.problem, contracts, needed=needed))
            continue
        same = {"equal": True, "differs": False, "disagrees": False, "unknown": None}[item.standing]
        if same is False:
            needed = f"An approved mapping between {found.old} and {found.new}, from the owner of {table}"
        premises.append(
            premise(
                premise_id,
                question,
                same,
                item.said(),
                list(item.source_ids) if same is not False else [],
                against=list(item.source_ids) if same is False else [],
                needed=needed,
            )
        )
    for item in found.properties:
        if item.name in dimensions or item.name == "source_note" or item.standing in {"equal", "unstated"}:
            continue
        premises.append(
            premise(
                "values_reconcile" if item.name == "sample" else f"same_{item.name}",
                "Do both fields hold the same value for the same keys?"
                if item.name == "sample"
                else f"Do both fields have the same {item.label.replace('_', ' ')}?",
                None if item.standing == "unknown" else False,
                item.said(),
                against=list(item.source_ids),
                needed=f"An approved mapping between {found.old} and {found.new}, from the owner of {table}",
            )
        )
    note = properties.get("source_note")
    if found.problem and named:
        premises.append(
            premise(
                "no_stated_difference",
                "Do the contract and release notes leave the meaning unchanged?",
                False,
                found.problem,
                against=list(note.source_ids) if note else found.ids,
                needed=f"A statement from the owner of {table} that settles the note",
            )
        )
    return premises


def rename_premise(case: Case, change: ProposedChange) -> Premise:
    fc = case.fc
    meaning = equivalence.equivalence(fc)
    question = "Does the edited query keep every output column, its name and its order?"
    needed = f"The complete query of {case.component}, with each column tied to its input"
    made = (
        patch.plan_rename(fc, change.line, meaning.old, meaning.new, fc.patch_limit)
        if change.line and meaning.old and meaning.new
        else None
    )
    if made is not None and made.change is not None and made.change.diff == change.diff:
        return premise(
            "output_preserved",
            question,
            True,
            f"checked on the parsed query: {made.rewrite.output if made.rewrite else 'the output is the same'}",
            [e.evidence_id for e in file_records(case, change)],
        )
    return premise(
        "output_preserved",
        question,
        None,
        (made.problem if made is not None else "") or "the edit cannot be derived from these records",
        needed=needed,
    )


def superseded_premise(case: Case, change: ProposedChange) -> Premise:
    fc = case.fc
    run = fc.failure()
    since = run.event_time if run is not None else None
    mine = case.change_record(change)
    if mine is not None and change.kind is not ChangeKind.code_patch:
        since = mine.event_time
    later: list[Evidence] = []
    for e in fc.book.of_type("deployment_event"):
        if (
            e.event_time is None
            or since is None
            or e.event_time <= since
            or e.evidence_id in change.evidence_ids
        ):
            continue
        if change.kind is ChangeKind.code_patch:
            files = [str(f) for f in e.values.get("files") or []]
            hit = (change.file in files or not files) and str(e.values.get("target")) in fc.workload()
            hit = hit and change_kind(e.values) == "code" and not same_revision(e.revision, change.revision)
        elif change.kind is ChangeKind.access_binding and mine is not None:
            hit = all(e.values.get(k) == mine.values.get(k) for k in ("identity", "permission", "resource"))
        else:
            hit = e.values.get("target") == change.resource and (
                e.values.get("setting") == change.setting if change.setting else bool(e.revision)
            )
        if hit:
            later.append(e)
    place = change.setting or change.file or change.resource or case.component
    question = f"Is {place} still as this advice found it?"
    if later:
        at = later[-1].event_time
        return premise(
            "still_current",
            question,
            False,
            f"{place} was changed again at {iso(at) if at else 'a later time'}, after the change this advice is based on",
            against=[e.evidence_id for e in later],
            needed=f"The state of {place} now, and whether the later change already corrects the failure",
        )
    return premise(
        "still_current",
        question,
        None,
        "no later change is on record up to the cutoff; the live state was not read",
        needed=f"Confirm that {place} still has the state shown here",
        stage=PremiseStage.before_applying,
    )


def rebuilt(record: Evidence, change: ProposedChange) -> ProposedChange | None:
    if change.kind is ChangeKind.config_setting:
        return patch.setting_back(record)
    if change.kind is ChangeKind.access_binding:
        return patch.binding_back(record)
    return patch.version_back(record)


def value_premise(case: Case, change: ProposedChange) -> Premise:
    record = case.change_record(change)
    again = rebuilt(record, change) if record is not None else None
    held = again is not None and (again.diff, again.resource, again.setting) == (
        change.diff,
        change.resource,
        change.setting,
    )
    what = "binding" if change.kind is ChangeKind.access_binding else "earlier value"
    return premise(
        "value_recorded",
        f"Is the {what} to restore on record?",
        True if held else None,
        change.basis if held else f"no change record that was read holds the {what}",
        [record.evidence_id] if held and record is not None else [],
        needed=f"The change record of {change.setting or change.resource} with the value before it",
    )


FACT_OF = {
    ChangeKind.config_setting: "config_change_before_failure",
    ChangeKind.dependency_version: "runtime_or_dependency_changed",
    ChangeKind.access_binding: "identity_changed_before_failure",
}
OTHER_FACTS = ("upstream_schedule_changed", "run_stopped_by_change", "runtime_or_dependency_changed")


def link_premise(case: Case, change: ProposedChange) -> Premise:
    fc, record = case.fc, case.change_record(change)
    question = "Do the records tie this change to the failure?"
    needed = f"A record that shows {change.setting or change.resource} was in use by {case.component} when it failed"
    if record is None:
        return premise(
            "change_linked", question, None, "the record of the change was not read", needed=needed
        )
    for fact_id in (FACT_OF[change.kind], *OTHER_FACTS):
        result = fc.other(fact_id)
        if result.holds is True and record.evidence_id in result.evidence_ids:
            return premise("change_linked", question, True, result.note or FACT_TEXT, result.evidence_ids)
    if in_effect(fc, record):
        told = [e.evidence_id for e, _ in fc.error_sources()]
        return premise(
            "change_linked",
            question,
            True,
            "the error reports the value that this change set",
            [record.evidence_id, *told],
        )
    return premise(
        "change_linked",
        question,
        None,
        f"nothing the failure says points to {change.setting or change.resource}",
        [record.evidence_id],
        needed=needed,
    )


FACT_TEXT = "it reached the failing work in the window before the failure"


def resource_premise(case: Case, change: ProposedChange) -> Premise:
    fc, record = case.fc, case.change_record(change)
    question = "Is it certain which resource has to change?"
    needed = f"The record that names the one resource {case.component} takes {change.setting or 'this'} from"
    if not change.resource or record is None:
        return premise("resource_identified", question, None, "no record names the resource", needed=needed)
    linked = set(fc.other(FACT_OF[change.kind]).evidence_ids) if change.kind in FACT_OF else set()
    twins = [
        e
        for i in linked - {record.evidence_id}
        if (e := fc.book.items.get(i))
        and e.source_type == "deployment_event"
        and change.setting
        and e.values.get("setting") == change.setting
        and str(e.values.get("target")) != change.resource
        and case.component != change.resource
    ]
    if twins:
        names = ", ".join(sorted({str(e.values.get("target")) for e in twins}))
        return premise(
            "resource_identified",
            question,
            None,
            f"{change.setting} was also changed on {names}, and either could be the one in use",
            [record.evidence_id, *(e.evidence_id for e in twins)],
            needed=needed,
        )
    return premise(
        "resource_identified", question, True, f"the record names {change.resource}", [record.evidence_id]
    )


@dataclass(frozen=True)
class Condition:
    question: str
    applies: Callable[[Recommendation, Case], bool]
    ask: str = ""
    check: Callable[[Recommendation, Case], tuple[bool | None, str, list[str]]] | None = None


def has_change(*kinds: ChangeKind) -> Callable[[Recommendation, Case], bool]:
    return lambda rec, case: (
        rec.proposed_change is not None and (not kinds or rec.proposed_change.kind in kinds)
    )


def replays(rec: Recommendation, case: Case) -> bool:
    return rec.response_type in REPLAYS


def renames(rec: Recommendation, case: Case) -> bool:
    return rec.proposed_change is not None and rec.proposed_change.operation is Operation.rename_field


def narrow(rec: Recommendation, case: Case) -> tuple[bool | None, str, list[str]]:
    change = rec.proposed_change
    record = case.change_record(change) if change else None
    if change is None or record is None:
        return None, "the binding is not on record", []
    role, member = str(record.values.get("permission")), str(record.values.get("identity"))
    if BROAD_ROLE.search(role) or PUBLIC_MEMBER.search(member):
        wide = role if BROAD_ROLE.search(role) else member
        return False, f"{wide} is broader than the denied operation needs", [record.evidence_id]
    return True, f"it restores {role} for {member} and nothing else", [record.evidence_id]


def leftovers(rec: Recommendation, case: Case) -> tuple[bool | None, str, list[str]]:
    fc, batch = case.fc, case.fc.target_batch()
    written = {
        e["to"] for e in fc.state.edges if e["from"] == case.component and e["verification"] == "verified"
    }
    for manifest in fc.book.of_type("batch_manifest"):
        name, said = fc.book.name_of(manifest), manifest.values.get("batch")
        if name not in written or not said or parse_ts(str(said)) != batch:
            continue
        if (manifest.values.get("partitions_arrived") or 0) > 0:
            arrived = manifest.values["partitions_arrived"]
            return False, f"{name} already holds {arrived} partitions of the batch", [manifest.evidence_id]
    return None, "no record shows what the failed attempt left behind", []


def was_healthy(rec: Recommendation, case: Case) -> tuple[bool | None, str, list[str]]:
    change = rec.proposed_change
    record = case.change_record(change) if change else None
    healthy = case.fc.healthy_run()
    if record is None or (record.values.get("previous_value") is None and not change):
        return None, "no record holds the value before the change", []
    if healthy is None:
        return None, "the earlier value is on record, but no healthy run with it is", [record.evidence_id]
    before = (
        record.event_time is None or healthy.event_time is None or healthy.event_time <= record.event_time
    )
    run = healthy.values.get("run_id")
    said = f"run {run} succeeded before the value was changed" if before else f"run {run} succeeded"
    return True, said, [record.evidence_id, healthy.evidence_id]


def has_checks(rec: Recommendation, case: Case) -> tuple[bool | None, str, list[str]]:
    return bool(rec.validation) or None, f"{len(rec.validation)} checks are listed", []


def has_target(rec: Recommendation, case: Case) -> tuple[bool | None, str, list[str]]:
    named = rec.proposed_change is None or rec.target not in ("unknown", "", None)
    return named or None, "the target is on record" if named else "no target is on record", []


SAFETY_CONDITIONS: dict[str, Condition] = {
    "verify_semantics_before_mapping": Condition("Is the meaning of both fields proven equal?", renames),
    "check_older_partitions": Condition(
        "Do consumers still read partitions written before the change?",
        renames,
        "Confirm whether older partitions must still be readable; if so, use a version-aware mapping",
    ),
    "validate_totals_and_uniqueness_on_known_batches": Condition(
        "Does the edited query give the known totals and unique keys for a good batch?",
        has_change(ChangeKind.code_patch),
        "Run the edited query on one known good batch and compare its totals and keys with the published ones",
    ),
    "check_duplicate_and_ordering_risk_before_retry": Condition(
        "Is the output free of rows from the failed attempt?",
        replays,
        "Confirm that a rerun of {component} writes no row twice and in no other order than before",
        leftovers,
    ),
    "check_partial_output_before_replay": Condition(
        "Is the output free of rows from the failed attempt?",
        replays,
        "Confirm that the output of {component} holds no rows that the failed attempt left for the affected batch",
        leftovers,
    ),
    "check_duplicate_writes_before_replay": Condition(
        "Does a rerun replace the batch instead of adding to it?",
        replays,
        "Confirm that a rerun of {component} replaces the affected batch and does not add to it",
    ),
    "never_broad_admin_access": Condition(
        "Is the access to restore narrow?", has_change(ChangeKind.access_binding), check=narrow
    ),
    "isolate_affected_batch": Condition(
        "Is the affected batch kept apart?",
        lambda rec, case: rec.response_type is ResponseType.data_reconciliation,
        "Keep the affected batch apart, so that nothing reads it before the checks are done",
    ),
    "specify_acceptance_checks": Condition(
        "Is it stated how to tell that the advice worked?", lambda rec, case: True, check=has_checks
    ),
    "add_regression_case": Condition(
        "Does a test reproduce this failure?",
        has_change(),
        "Add a test that reproduces this failure, so that the next release cannot bring it back",
    ),
    "compatible_rollback": Condition(
        "Is the version to return to known to work?",
        has_change(ChangeKind.dependency_version, ChangeKind.config_setting),
        check=was_healthy,
    ),
    "state_cost_implications": Condition(
        "Is the cost of the change known?",
        lambda rec, case: rec.response_type is ResponseType.infrastructure_correction,
        "Ask the owner what the change costs; no record that was read states it",
    ),
    "no_modification_without_established_target": Condition(
        "Is the target of the change on record?", lambda rec, case: True, check=has_target
    ),
    "limited_deployment_validation": Condition(
        "Does the value work on a limited deployment?",
        has_change(ChangeKind.config_setting),
        "Apply the value to one limited deployment first and check it there",
    ),
    "state_previous_healthy_value": Condition(
        "Is the value to return to known to work?",
        has_change(ChangeKind.config_setting),
        check=was_healthy,
    ),
}


def condition_premise(name: str, rec: Recommendation, case: Case) -> Premise | None:
    condition = SAFETY_CONDITIONS[name]
    if not condition.applies(rec, case):
        return None
    held, finding, ids = condition.check(rec, case) if condition.check else (None, "", [])
    asked = condition.ask.format(component=case.component)
    if not condition.check and not asked:
        return None
    return premise(
        name,
        condition.question,
        held,
        finding or "only a person can settle this before the change is carried out",
        ids if held is not False else [],
        against=ids if held is False else [],
        needed=asked or f"A record that settles this: {condition.question}",
        stage=PremiseStage.before_applying if asked else PremiseStage.before_proposing,
    )


FIELDS: dict[str, Callable[[Recommendation], object]] = {
    "scope": lambda rec: rec.scope,
    "target": lambda rec: rec.target != "unknown" and rec.target,
    "validation": lambda rec: rec.validation,
    "rollback": lambda rec: rec.rollback.strip(),
    "owner": lambda rec: rec.owner,
}
REQUIRED_FIELDS = frozenset(FIELDS)


def rehearsal_premise(rec: Recommendation, case: Case) -> Premise | None:
    tried = rec.rehearsal
    if tried is None:
        return None
    whole = all(i in case.fc.book.items for i in tried.evidence_ids)
    result = REHEARSED[tried.status] if whole else PremiseResult.inapplicable
    if whole and rec.validation_status is not None and rec.validation_status.state == "skipped":
        result = PremiseResult.skipped
    against = result is PremiseResult.contradicted
    untried = result in {PremiseResult.unavailable, PremiseResult.skipped}
    return premise(
        "rehearsed",
        "Does the changed query work on made-up rows in tables like the ones on record?",
        result,
        tried.summary if whole else "the tables of the rehearsal cannot be built from the records left",
        [] if against or not whole else tried.evidence_ids,
        against=tried.evidence_ids if against else [],
        needed=TRY_IT
        if untried
        else "An edit that runs on the tables as they are now and keeps the output of the query",
        stage=PremiseStage.before_applying if untried else PremiseStage.before_proposing,
    )


def validation_of(tried: Rehearsal | None, skipped: bool = False) -> ValidationStatus:
    if tried is None:
        return ValidationStatus(
            state="inapplicable",
            required=False,
            complete=True,
            finding="only a change to a query can be tried on made-up rows",
        )
    state = "skipped" if skipped else VALIDATED[REHEARSED[tried.status]]
    return ValidationStatus(
        state=state,
        required=True,
        complete=state == "passed",
        finding=tried.summary,
        needed=None if state == "passed" else TRY_IT,
    )


def policy_premises(rec: Recommendation, case: Case) -> list[Premise]:
    policy = case.playbook.proposal
    kind = rec.response_type.value if rec.response_type else "none"
    allowed = kind in policy.allowed_response_types
    found = [
        premise(
            "response_allowed",
            f"Does the {case.playbook.id} playbook allow this kind of response?",
            allowed,
            f"{kind.replace('_', ' ')} is {'' if allowed else 'not '}among the responses that the {case.playbook.id} playbook declares",
            needed="A person who decides on a response outside the declared ones",
        )
    ]
    required = list(policy.required_fields)
    if rec.proposed_change is not None and "owner" not in required:
        required.append("owner")
    for name in required:
        if FIELDS[name](rec):
            continue
        owner = name == "owner"
        found.append(
            premise(
                f"names_{name}",
                f"Is the {name} on record?",
                None,
                f"no record that was read names the {name}",
                needed=f"The catalogue entry that names the owner of {case.component}"
                if owner
                else f"The {name} of the change",
                stage=PremiseStage.before_applying if owner else PremiseStage.before_proposing,
            )
        )
    asked: set[str] = set()
    for name in policy.safety_conditions:
        item = condition_premise(name, rec, case)
        if item is not None and item.question not in asked:
            asked.add(item.question)
            found.append(item)
    return found


def change_premises(rec: Recommendation, case: Case) -> list[Premise]:
    change = rec.proposed_change
    if change is None:
        renamed = case.mechanism == RENAMED and case.grade is not Grade.low
        return [cause_premise(case), *meaning_premises(case)] if renamed else []
    found = [cause_premise(case), *rival_premises(case, change)]
    if change.kind is ChangeKind.code_patch:
        found += [
            reader_premise(case, change),
            revision_premise(case, change),
            span_premise(case, change),
            edit_premise(case, change),
        ]
        if change.operation is Operation.rename_field:
            found += [*meaning_premises(case), rename_premise(case, change)]
        if (tried := rehearsal_premise(rec, case)) is not None:
            found.append(tried)
    else:
        found += [value_premise(case, change), link_premise(case, change), resource_premise(case, change)]
    return [*found, superseded_premise(case, change)]


def scope_of(change: ProposedChange | None) -> ChangeScope | None:
    if change is None:
        return None
    return ChangeScope(
        kind=change.kind,
        repository=change.repository,
        file=change.file,
        revision=change.revision,
        lines=side_of(change.diff)[1] if change.kind is ChangeKind.code_patch else [],
        resource=change.resource,
        setting=change.setting,
    )


def decide(rec: Recommendation, case: Case) -> ProposalDecision:
    premises = [*change_premises(rec, case), *case.disputed, *policy_premises(rec, case)]
    blocked = [p for p in premises if p.blocks]
    withheld = bool(blocked) or rec.status is RecommendationStatus.withheld_pending_evidence
    return ProposalDecision(
        policy_version=POLICY_VERSION,
        playbook=f"{case.playbook.id} {case.playbook.version}",
        outcome="withheld" if withheld else "proposed",
        premises=premises,
        reasons=[p.finding for p in blocked],
        scope=scope_of(rec.proposed_change),
    )

import re
from collections.abc import Callable

from tracer.common.timeutil import iso
from tracer.domain.evidence import Evidence
from tracer.domain.reasoning import ResponseType
from tracer.worker.analysis.equivalence import changed_meaning
from tracer.worker.analysis.errors import exhausted
from tracer.worker.analysis.facts import FactContext
from tracer.worker.analysis.facts_changes import Candidate, candidate_changes, code_changed, in_effect
from tracer.worker.analysis.facts_inputs import number
from tracer.worker.analysis.patch import (
    Restored,
    cast_field,
    guard_division,
    is_masked,
    leave_out_field,
    qualify_name,
    restore_release,
    setting_back,
    version_back,
)
from tracer.worker.roles import reader_line, role_values
from tracer.worker.stages.safeguards import NOTHING_TO_UNDO
from tracer.worker.stages.specifics import (
    Specifics,
    change_ref,
    code_specifics,
    latest,
    owner_of,
    provider_specifics,
)


def owner(fc: FactContext, name: str) -> str:
    found = owner_of(fc, name)
    return f"the owner of {name} ({found})" if found else f"the owner of {name}"


def sentence(text: str) -> str:
    return text if text.endswith((".", "!", "?", "…", ".”", "…”", "!”", "?”")) else f"{text}."


def failed_run(fc: FactContext) -> str:
    run = fc.failing_run()
    return f" (run {run.values['run_id']})" if run is not None and run.values.get("run_id") else ""


def quoted(fc: FactContext) -> str:
    return f"“{fc.quote() or 'no message recorded'}”"


def reader_place(fc: FactContext) -> str:
    reader, line = fc.roles.get("reader_file"), reader_line(fc)
    if reader is None:
        return ""
    return f"{reader.display_name} line {line}" if line else reader.display_name


def candidate(fc: FactContext) -> Candidate | None:
    found = candidate_changes(fc)
    return found[-1] if found else None


def describe(change: Evidence) -> str:
    values = change.values
    if values.get("setting"):
        span = (
            f" from {values['previous_value']} to {values['new_value']}"
            if values.get("previous_value") is not None and values.get("new_value") is not None
            else ""
        )
        return f"Change {change_ref(change)} set {values['setting']} on {values.get('target')}{span}"
    span = f" from {values['previous_revision']}" if values.get("previous_revision") else ""
    return f"Change {change_ref(change)} moved {values.get('target')}{span} to {values.get('revision')}"


def undo_text(change: Evidence) -> str:
    values = change.values
    if values.get("setting") and values.get("previous_value") is not None:
        return f"set {values['setting']} on {values.get('target')} back to {values['previous_value']}"
    if values.get("previous_revision"):
        return f"return {values.get('target')} to {values['previous_revision']}"
    return f"undo change {change_ref(change)}"


def told_apart(component: str, state: str, asked: str, change: str) -> str:
    return (
        f"If {component} fails with a different error, keep {state}, hold publication, keep the last verified output marked"
        f" stale and investigate the new error. If the same error comes back, {change} was not the cause: stop, and ask"
        f" {asked} before it is applied again."
    )


def with_candidate(fc: FactContext, component: str, opening: str, otherwise: Specifics) -> Specifics:
    found = candidate(fc)
    if found is None:
        return otherwise
    change, undo = found.record, undo_text(found.record)
    used = in_effect(fc, change)
    if used and not found.outlived:
        return Specifics(
            f"{undo[0].upper()}{undo[1:]}. {describe(change)}, and the error reports that new value, so the failing run used it.",
            [
                f"Confirm with {owner(fc, str(change.values.get('target')))} why the change was made and that it can be undone"
            ],
            [f"The change may not be the only cause: {found.doubt}."],
            [
                f"Proposed check: confirm {component} succeeds for the affected batch with the earlier value",
                "Proposed check: compare the value in effect for the last healthy run and for the failing run",
            ],
            told_apart(component, "the earlier value", owner(fc, component), f"change {change_ref(change)}"),
            response=ResponseType.config_change,
            change=setting_back(change) or version_back(change),
            evidence_ids=[change.evidence_id],
        )
    seen = ", and the error reports that new value" if used else ""
    return Specifics(
        f"{opening} {describe(change)}{seen}. It is a candidate and not a confirmed cause, because {found.doubt}. "
        f"If the failing run was the first to need more than it allows, its owner can decide whether to {undo}."
        if used
        else f"{opening} {describe(change)}. It is a candidate and not a confirmed cause, because {found.doubt}. "
        f"If the failing run was the first to use it, its owner can decide whether to {undo}.",
        validation=[
            "Proposed check: compare the input size and the value in effect for the last healthy run and for the failing run"
            if used
            else "Proposed check: read the value in effect for the last healthy run and for the failing run",
        ],
        missing=f"{found.doubt}, so the records do not show why the same setting was enough before"
        if used
        else f"no record shows that change {change_ref(change)} was in effect for the failing run and not for the run before it",
        evidence_ids=[change.evidence_id],
    )


def limit_advice(fc: FactContext, component: str, base: Callable[[FactContext, str], Specifics]) -> Specifics:
    fallback = base(fc, component)
    if fallback.change or not fallback.missing:
        return fallback
    limit = f" of {fc.reading().limit}" if re.search(r"\d", fc.reading().limit or "") else ""
    return with_candidate(
        fc, component, f"{component} reached its {exhausted(fc.error_text())} limit{limit}.", fallback
    )


def credential(fc: FactContext, component: str) -> Specifics:
    identity = fc.reading().identity
    holder = f"the credential of {identity}" if identity else f"the credential {component} uses"
    renew = Specifics(
        f"Ask {owner(fc, component)} to issue a new credential in place of {holder} and store it where {component} reads it. The service rejected the current one: {sentence(quoted(fc))} Access rights need no change.",
        ["Confirm in the identity provider whether the credential expired, was revoked or was replaced"],
        ["Other jobs that share the credential fail until they read the new one."],
        [
            f"Proposed check: confirm the new credential is accepted and {component} succeeds for the affected batch"
        ],
        "Keep the earlier credential disabled; issue another one if the new one is rejected.",
        response=ResponseType.permission_review,
    )
    found = candidate(fc)
    if found is None or not found.record.values.get("setting"):
        return renew
    change = found.record
    renew.description = (
        f"{describe(change)}; check that the credential it selects is active, and issue a new one if it is not. "
        f"The service rejected the credential {component} used: {sentence(quoted(fc))} Access rights need no change."
    )
    renew.risks.append(f"The change is a candidate and not a confirmed cause, because {found.doubt}.")
    renew.evidence_ids.append(change.evidence_id)
    return renew


def replaced_credential(fc: FactContext, component: str) -> Specifics:
    ids = fc.other("config_change_before_failure").evidence_ids
    change = latest([e for i in ids if (e := fc.book.items.get(i)) and e.source_type == "deployment_event"])
    if change is None:
        return credential(fc, component)
    return Specifics(
        f"{describe(change)}, and the service then rejected the credential of {component}. Check that the credential it selects is active; if it is not, {undo_text(change)} while a valid one is issued.",
        ["Confirm that the earlier credential is still active before returning to it"],
        ["Returning to an earlier credential that was revoked on purpose reopens a closed exposure."],
        [
            f"Proposed check: confirm the selected credential is accepted and {component} succeeds for the affected batch"
        ],
        f"Select the value set by change {change_ref(change)} again once its credential is active.",
        response=ResponseType.config_change,
        change=setting_back(change),
    )


def certificate(fc: FactContext, component: str) -> Specifics:
    host = fc.reading().host
    where = f" presented by {host}" if host else f" that {component} relies on"
    return Specifics(
        f"Renew the certificate{where} and install it with its full chain. The connection was refused: {sentence(quoted(fc))} Do not turn certificate checks off.",
        [
            "Confirm which certificate in the chain expired or is untrusted, and who issues it",
            "Confirm the clock of the worker is correct",
        ],
        ["Every client of the same endpoint is affected until the certificate is replaced."],
        [
            "Proposed check: confirm the expiry date and chain of the new certificate",
            f"Proposed check: confirm {component} succeeds for the affected batch",
        ],
        "Put the earlier certificate back only if it is still valid; otherwise issue another.",
        response=ResponseType.infrastructure_correction,
    )


def quota(fc: FactContext, component: str) -> Specifics:
    records = [q for q in fc.book.of_type("quota_usage") if q.values.get("limit")]
    full = latest([q for q in records if q.values.get("usage", 0) >= q.values["limit"]])
    if full is None:
        return Specifics(
            f"The service refused the work of {component} because of a quota: {sentence(quoted(fc))} Read which quota it is, its limit and its use before asking for more.",
            validation=["Proposed check: read the usage and limit of the quota for the failure window"],
            missing="no record shows the limit and the use of the quota the error reports",
        )
    v = full.values
    name = f"{v.get('metric')} of {v.get('service')}"
    return Specifics(
        f"Request a higher quota for {name}: usage reached {v.get('usage')} of {v['limit']}. Until it is granted, combine or postpone work that is less important than {component}, then rerun the batch after the quota resets.",
        [f"Find which jobs used most of {name} in the window, to rule out a runaway job"],
        ["A higher quota can raise cost, and it hides a runaway job if one used the quota."],
        [
            f"Proposed check: confirm the use of {name} is below its limit before the batch of {component} is rerun"
        ],
        "Return the quota to its earlier limit once the use has gone down.",
        response=ResponseType.infrastructure_correction,
    )


def location(fc: FactContext, component: str) -> Specifics:
    fallback = Specifics(
        f"Create the destination of {component} in the same location as its source, or copy the source there first. The service refused the operation: {sentence(quoted(fc))}",
        [f"Confirm with {owner(fc, component)} which location the data must stay in"],
        ["Moving data between locations can break a residency rule and costs transfer fees."],
        [f"Proposed check: confirm source and destination of {component} have the same location"],
        "Remove the new destination again if the owner rejects the location.",
        response=ResponseType.config_change,
    )
    return with_candidate(
        fc, component, f"The source and destination of {component} are in different locations.", fallback
    )


def time_limit(fc: FactContext, component: str) -> Specifics:
    return with_candidate(
        fc,
        component,
        f"{component} ran past its time limit.",
        Specifics(
            f"{component} ran past its time limit: {sentence(quoted(fc))} Find out why the run took longer than the last healthy one before the limit is raised.",
            validation=[
                f"Proposed check: compare the duration and input size of {component} for the failing and the last healthy batch"
            ],
            missing="no record shows whether the work grew or the limit changed",
        ),
    )


def connection_broken(fc: FactContext, component: str) -> Specifics:
    reading = fc.reading()
    place = f"{reading.host}{f':{reading.port}' if reading.port else ''}" if reading.host else "the service"
    return with_candidate(
        fc,
        component,
        f"{component} could not reach {place}.",
        Specifics(
            f"{component} could not reach {place}: {sentence(quoted(fc))} No recorded change to the network, the address or the setting explains it. Check from the region of the failed run{failed_run(fc)} that the name resolves, that the port is open and that the service accepts connections, before any setting is changed.",
            validation=[
                f"Proposed check: compare the firewall, route and name-resolution records of {component} for the last healthy and the failing run"
            ],
            missing="no record shows which part of the connection path changed",
        ),
    )


def worker_lost(fc: FactContext, component: str) -> Specifics:
    return with_candidate(
        fc,
        component,
        f"The worker running {component} stopped before the task finished.",
        Specifics(
            f"The worker running {component} stopped or lost contact: {sentence(quoted(fc))} No code or data change is proposed. Ask the platform owner for the scheduler and worker logs of that time, then rerun the batch after its partial output is checked.",
            validation=[
                f"Proposed check: read the worker and scheduler logs around the failure of {component}",
                "Proposed check: confirm the affected batch has no partial output before a rerun",
            ],
            missing="the scheduler and worker logs that show why the worker stopped",
        ),
    )


def lock_conflict(fc: FactContext, component: str) -> Specifics:
    return Specifics(
        f"Ask {owner(fc, component)} to keep {component} from running at the same time as the other work on the same table, for example with one shared pool or a later start, then rerun the batch. It lost a lock conflict: {sentence(quoted(fc))}",
        ["Identify the other session in the database log and which rows or tables both held"],
        ["Running the two jobs one after the other can delay the later one."],
        [
            f"Proposed check: confirm no other writer overlaps the next run of {component}",
            "Proposed check: confirm the failed transaction was rolled back and left no partial rows",
        ],
        "Return both jobs to their earlier schedule if the conflict appears again.",
        response=ResponseType.escalation,
    )


def incomplete_input(fc: FactContext, component: str) -> Specifics:
    table, source = fc.input_name() or component, fc.roles.get("producer")
    ids = fc.other("input_missing_or_incomplete").evidence_ids
    manifest = latest([e for i in ids if (e := fc.book.items.get(i)) and e.source_type == "batch_manifest"])
    v = manifest.values if manifest else {}
    count = (
        f": {v['partitions_arrived']} of {v['partitions_expected']} partitions arrived"
        if v.get("partitions_expected") and v.get("partitions_arrived") is not None
        else ""
    )
    absent = fc.state.target_batch if fc.other("input_batch_absent").holds is True else None
    batch = f" {iso(absent)}" if absent else f" {v['batch']}" if v.get("batch") else ""
    sender = owner(fc, source.display_name) if source else owner(fc, table)
    waits = component == table and fc.state.alerting_asset
    work = str(fc.state.alerting_asset) if waits else component
    return Specifics(
        f"Wait for the batch{batch} of {table} to be complete{count}. Ask {sender} to deliver what is missing, then {f'let {work} run' if absent else f'rerun {work}{failed_run(fc)}'}. Do not run it on the partial input, and do not relax its completeness check.",
        [f"Find out from {source.display_name if source else 'the source'} why the delivery stopped"],
        [f"Every consumer of {work} stays without the batch until the input is complete."],
        [
            f"Proposed check: confirm all partitions of {table} have arrived and its count check passes before the rerun"
        ],
        NOTHING_TO_UNDO,
        missing=None
        if manifest
        else f"no delivery record for the batch of {table} was read, so it is not shown whether it was sent",
        response=ResponseType.wait_and_recheck,
    )


def missing_object(fc: FactContext, component: str) -> Specifics:
    return with_candidate(
        fc,
        component,
        f"{component} needed an object that was not there: {sentence(quoted(fc))}",
        Specifics(
            f"{component} needed an object that was not there: {sentence(quoted(fc))} Ask {owner(fc, component)} whether it was renamed, moved, deleted or not yet produced. Do not create an empty one in its place.",
            validation=["Proposed check: read the audit log and the producing run of the missing object"],
            missing="no record shows whether the object was renamed, deleted or never produced",
        ),
    )


def refused_request(fc: FactContext, component: str) -> Specifics:
    detail = fc.other("dependency_rejected_request").detail
    service, message = detail.get("service"), str(detail.get("message") or "")
    said = f"“{message}”" if message and not is_masked(message) else quoted(fc)
    if detail.get("status"):
        said = f"status {detail['status']}, {said}"
    return Specifics(
        f"Change the request that {component} depends on so that {service or 'the dependency'} accepts it: it answered {sentence(said)} Waiting or retrying will not help. Update the client to what the service now accepts, then reload the affected batch.",
        [f"Confirm the current request format with {owner(fc, str(service)) if service else 'the provider'}"],
        ["A new version of an interface can return different fields or units; compare them before loading."],
        [
            f"Proposed check: confirm {service or 'the dependency'} accepts one request in the new form without an error",
            f"Proposed check: confirm the input batch of {component} is complete before it is rerun",
        ],
        "Return to the earlier client if the new responses do not match the expected contract.",
        response=ResponseType.escalation,
    )


def rejected_value(fc: FactContext, component: str) -> Specifics:
    table, source = fc.input_name() or component, fc.roles.get("producer")
    released = fc.other("producer_change_before_failure")
    ids = released.evidence_ids if released.holds is True else []
    change = latest([e for i in ids if (e := fc.book.items.get(i)) and e.source_type == "deployment_event"])
    since = f" {describe(change)}." if change is not None and change.values.get("revision") else ""
    asked = owner(fc, source.display_name if source else table)
    place = f" ({reader_place(fc)})" if reader_place(fc) else ""
    return Specifics(
        f"Ask {asked} to send the earlier format again, or to confirm the new one so that the reader{place} can accept both.{since} A value in {table} was rejected: {sentence(quoted(fc))} Do not discard the rejected rows.",
        [f"Count how many rows of the batch of {table} have the new format"],
        ["Accepting two formats can read an ambiguous value wrongly, such as day and month exchanged."],
        [
            f"Proposed check: confirm every value of the affected field in {table} is read correctly for one full batch"
        ],
        "Return the reader to one accepted format when the source is corrected.",
        response=ResponseType.data_reconciliation,
    )


def missing_value(fc: FactContext, component: str) -> Specifics:
    table, source = fc.input_name() or component, fc.roles.get("producer")
    fields = fc.other("schema_field_became_optional").detail.get("fields") or []
    name = ", ".join(fields) or "the required field"
    asked = owner(fc, source.display_name if source else table)
    return Specifics(
        f"Ask {asked} to send {name} in every row of {table} again, or to agree what a missing value means before the output accepts it. {component} stopped at a null: {sentence(quoted(fc))} Do not fill in a default without that decision.",
        [f"Count how many rows of the batch of {table} have no {name}"],
        ["Allowing nulls passes the gap on to every consumer of the output."],
        [f"Proposed check: confirm {name} has a value in every row of the affected batch of {table}"],
        "Require the field again if the owner restores it.",
        response=ResponseType.data_reconciliation,
    )


def changed_type(fc: FactContext, component: str) -> Specifics:
    types = fc.other("schema_field_type_changed").detail.get("fields") or {}
    used = fc.other("failure_involves_changed_field").detail.get("fields") or list(types)
    name = next((n for n in used if n in types), next(iter(types), "the field"))
    old, new = types.get(name, ("the old type", "a new type"))
    source = fc.roles.get("producer")
    asked = owner(fc, source.display_name) if source else "the owner of the source"
    line = role_values(fc).get("failure_line")
    moved, _ = changed_meaning(fc, name)
    if moved:
        return Specifics(
            f"Ask {asked} how to read {name} now: it arrives as {new} instead of {old}, and more than its type changed: {moved}. A conversion of the type alone would give wrong values, so no edit is proposed.",
            [f"A documented rule from {asked} for turning the new values of {name} into the old meaning"],
            ["A type conversion that succeeds can still publish wrong amounts."],
            [
                f"Proposed check: compare values of {name} in the affected batch with the source for the same keys"
            ],
            "Nothing is changed by this advice.",
            response=ResponseType.escalation,
        )
    change = cast_field(fc, int(line), name, old, fc.patch_limit) if line else None
    if change is None:
        return Specifics(
            f"Ask {asked} to send {name} as {old} again: it now arrives as {new}, and {reader_place(fc) or component} still treats it as {old}. If the new type stays, the reader must convert it.",
            ["Confirm whether the type change was intended"],
            validation=[
                f"Proposed check: confirm every value of {name} in the affected batch can be read as {old}"
            ],
            rollback="Return the reader to the earlier form if the source restores the type.",
            response=ResponseType.escalation,
        )
    return Specifics(
        f"Convert {name} to {old} in {reader_place(fc)}: the source now sends it as {new}. CAST stops on a value it cannot convert, so a bad value is not hidden. Ask {asked} whether the new type stays.",
        [f"Confirm that {name} keeps the same unit and number format as before the type change"],
        [f"A {new} value in another number format converts to a wrong amount or stops the job."],
        [
            f"Proposed check: confirm every value of {name} in the affected batch converts to {old}",
            f"Proposed check: compare the total of {name} with the previous healthy batch",
        ],
        f"Remove the conversion if the source sends {name} as {old} again.",
        response=ResponseType.code_change,
        change=change,
    )


def ambiguous_name(fc: FactContext, component: str) -> Specifics:
    found = fc.other("joined_input_gained_same_name").detail
    name, old, new = (str(found.get(k) or "the column") for k in ("field", "held_by", "added_to"))
    line = role_values(fc).get("failure_line")
    made = qualify_name(fc, int(line), name, old, fc.patch_limit) if line else None
    if made is None or made.change is None or made.rewrite is None:
        reason = made.problem if made else "the failure names no line of the query"
        return Specifics(
            f"Say in the query of {component} that {name} comes from {old}, as it did before {new} gained a column of that name.",
            missing=f"no edit of this query can be shown to keep its output: {reason}",
        )
    return Specifics(
        f"Read {name} from {old} by name in {reader_place(fc)}, as the query did before {new} gained a column of that name; {made.rewrite.output}.",
        [f"Confirm with {owner(fc, component)} that {component} still means the {name} of {old}"],
        [f"Other queries that join {new} can stop on {name} in the same way."],
        [
            f"Proposed check: compare the total of {name} with the previous healthy batch",
            f"Proposed check: search the other readers of {new} for {name} without the name of its input",
        ],
        f"Return the query to its present form if {new} drops {name} again.",
        response=ResponseType.code_change,
        change=made.change,
    )


def passed_on_field(fc: FactContext, component: str) -> Specifics:
    fields = [str(f) for f in fc.other("input_gained_field").detail.get("fields") or []]
    line = fc.other("reader_takes_every_field").detail.get("line")
    table, listed = fc.input_name() or "the input", ", ".join(fields)
    made = leave_out_field(fc, int(line), fields, fc.patch_limit) if line and fields else None
    asked = owner(fc, component)
    if made is None or made.change is None:
        return Specifics(
            f"{component} passes every column of {table} on, and {table} now has {listed}. Ask {asked} whether the output takes {listed} too or the query leaves it out.",
            [f"The decision whether the output of {component} takes {listed}"],
            [f"Adding {listed} to the output changes what every consumer receives."],
            [f"Proposed check: confirm that the output of {component} has the columns its consumers expect"],
            "Return the query or the output table to its present form if a consumer stops.",
            response=ResponseType.escalation,
        )
    return Specifics(
        f"Leave {listed} out in {made.change.file} line {made.change.line}, so that {component} writes the columns it wrote before {table} gained it. If the output is to hold {listed}, its table has to change first.",
        [f"Confirm with {asked} that the output is to stay without {listed} for now"],
        [f"Consumers that expect {listed} do not receive it until the output table has it."],
        [
            f"Proposed check: confirm that the output of {component} has the same columns as the previous healthy batch"
        ],
        f"Remove the exception when the output table has {listed}.",
        response=ResponseType.code_change,
        change=made.change,
    )


def input_growth(fc: FactContext, component: str) -> Specifics:
    found = fc.other("input_volume_jump").detail
    table, times = found.get("table"), found.get("times")
    seen, usual = number(float(found.get("observed") or 0)), number(float(found.get("usual") or 0))
    what = str(found.get("metric") or "size").replace("_", " ")
    timed = fc.other("time_limit_error").holds is True
    short = "time" if timed else exhausted(fc.error_text())
    made = fc.other("config_change_before_failure")
    also = next((e for i in made.evidence_ids if made.holds is True and (e := fc.book.items.get(i))), None)
    changed = (
        f" {describe(also)} as well, so settle first whether the earlier value would have been enough."
        if also
        else ""
    )
    return Specifics(
        f"Ask {owner(fc, str(table))} whether the {what} of {seen} is right, against a usual {usual}. If it is, run the batch of {component} in parts or with about {times} times the {short} it has now. If it is not, correct the batch first and leave the limit alone.{changed}",
        [
            f"The owner of {table} says whether the larger batch is expected, and whether the next ones will be as large"
        ],
        [
            f"A higher limit costs more on every run, and hides the growth of {table} until it reaches the new one.",
            "If the extra rows are duplicates, a run that succeeds publishes them.",
        ],
        [
            f"Proposed check: compare the {what} of {table} with its source, and count its keys and its duplicate keys",
            f"Proposed check: confirm that a run of {component} on part of the batch stays within its limit",
        ],
        "Return the limit to its present value after the batch, unless the larger size is there to stay.",
        response=ResponseType.infrastructure_correction,
    )


def release(fc: FactContext, component: str) -> Specifics:
    detail = code_changed(fc).detail
    committed = fc.other("commit_before_failure").holds is True
    revision, before = detail.get("revision"), detail.get("previous_revision")
    restored = restore_release(fc, fc.patch_limit)
    code, change = restored.code, restored.change
    files = [str(f) for f in detail.get("files") or []]
    path = (code.failing.values.get("path") if code else None) or (files[0] if files else None)
    if not before and code is not None:
        before = code.earlier.revision
    if change is None and before:
        return release_review(fc, component, restored, str(revision), str(before), path, committed)
    if change is None:
        return Specifics(
            f"Revision {revision} reached {component} before the failure, but no record names the revision before it.",
            missing="the revision that ran before the release",
        )
    kept = "; its other edits stay" if restored.left else ""
    lead = f"Put back the lines of {path} that revision {revision} changed{' at the failure' if kept else ''}{kept}; revision {before} was the last to succeed."
    ran = [
        f"Confirm that {component} ran revision {revision} in the affected batch: only the commit is recorded"
    ]
    return Specifics(
        f"{lead} {after_release(fc, component)}",
        [
            *(ran if committed else []),
            f"Confirm with the author of revision {revision} what it was meant to do, so that part can be kept",
        ],
        ["Undoing these lines also removes any correction they carried."],
        [
            f"Proposed check: confirm {component} succeeds for the affected batch with the earlier lines",
            "Proposed check: compare row counts and totals with the previous healthy batch",
        ],
        told_apart(component, "the earlier lines", owner(fc, component), f"revision {revision}"),
        response=ResponseType.code_change,
        change=change,
    )


def after_release(fc: FactContext, component: str) -> str:
    if fc.quote():
        return f"{component} then failed with {sentence(quoted(fc))}"
    if (fits := fc.other("query_change_fits_anomaly")).holds is True:
        if fc.other("output_anomaly_with_normal_input").holds is True:
            return f"{fits.says} Its input was normal."
        return f"{fits.says} No record measures what {component} reads, so compare that with its usual volume too."
    return f"The output of {component} was abnormal afterwards while its input was normal."


def release_review(
    fc: FactContext,
    component: str,
    restored: Restored,
    revision: str,
    before: str,
    path: str | None,
    committed: bool,
) -> Specifics:
    code = restored.code
    where = f"{path} in {component}" if path else component
    lines = [f"{a}" if a == b else f"{a} to {b}" for a, b in code.spans()[:6]] if code else []
    seen = f" Its edits are at line{'s' if len(lines) > 1 else ''} {', '.join(lines)}." if lines else ""
    reached = "changed" if committed else "reached"
    return Specifics(
        f"Ask the author of revision {revision} which of its edits to {where} led to this, and whether to return to"
        f" revision {before}, the last that succeeded. Revision {revision} {reached} it before the failure, and"
        f" {restored.problem}.{seen} {after_release(fc, component)}",
        [
            f"Confirm that {component} ran revision {revision} in the affected batch"
            + (": only the commit is recorded" if committed else ""),
            f"Read both revisions of {path or 'the changed files'} side by side",
        ],
        ["Returning the whole release also removes every other correction it carried."],
        [
            f"Proposed check: confirm {component} succeeds for the affected batch with the edit the author names",
            "Proposed check: compare row counts and totals with the previous healthy batch",
        ],
        f"Keep revision {revision} if the author finds that none of its edits is the cause.",
        response=ResponseType.escalation,
    )


def unchanged_query(fc: FactContext, component: str) -> Specifics:
    line = role_values(fc).get("failure_line")
    if line and "zero" in fc.error_text().lower():
        change = guard_division(fc, int(line), fc.patch_limit)
        if change is not None:
            return Specifics(
                f"Handle a zero divisor in {reader_place(fc)}: the query did not change, so the data now holds a zero it did not hold before. {component} reported {sentence(quoted(fc))}",
                [
                    f"Confirm with {owner(fc, component)} that an empty result is right when the divisor is zero"
                ],
                ["An empty result can change totals and averages further on."],
                [f"Proposed check: count the zero divisors in the affected batch of {component}"],
                "Remove the guard if a zero divisor is a fault in the source data.",
                response=ResponseType.code_change,
                change=change,
            )
    return code_specifics(fc, component)


def duplicate_rows(fc: FactContext, component: str) -> Specifics:
    table, place = fc.input_name() or component, reader_place(fc)
    return Specifics(
        f"Find the duplicate keys in the affected batch of {table} and ask {owner(fc, table)} which rows are correct. {component} needs one row for each key and reported {sentence(quoted(fc))} If repeats are expected, the statement{f' in {place}' if place else ''} must keep one row for each key by a rule the owner agrees.",
        [f"Count the keys with more than one row in the batch of {table}"],
        ["Keeping an arbitrary row for each key can drop the correct one."],
        [f"Proposed check: confirm the keys of {table} are unique for the batch before {component} is rerun"],
        "Remove the added rule once the source sends unique keys again.",
        response=ResponseType.data_reconciliation,
    )


def application(fc: FactContext, component: str, base: Callable[[FactContext, str], Specifics]) -> Specifics:
    fallback = base(fc, component)
    if not fallback.missing:
        return fallback
    return with_candidate(
        fc, component, f"{component} failed in application code: {sentence(quoted(fc))}", fallback
    )


def late_upstream(fc: FactContext, component: str) -> Specifics:
    task = str(fc.other("upstream_finished_after_start").detail.get("upstream") or "the upstream task")
    moved = fc.other("upstream_schedule_changed")
    change = fc.book.items.get(moved.evidence_ids[0]) if moved.holds and moved.evidence_ids else None
    wait = f"make {component} wait for {task} to finish instead of starting at a fixed time"
    if change is None or change.values.get("previous_value") is None:
        return Specifics(
            f"{wait[0].upper()}{wait[1:]}. Rerun {component} for the affected batch now that {task} has finished it.",
            [f"Confirm with {owner(fc, task)} whether the later finish is expected to continue"],
            [f"Waiting moves the delivery of everything that depends on {component} by the same delay."],
            [f"Proposed check: confirm {component} succeeds for the affected batch with the input in place"],
            f"Return {component} to its fixed start time if the dependency holds it back without need.",
            response=ResponseType.config_change,
        )
    undo = undo_text(change)
    return Specifics(
        f"{undo[0].upper()}{undo[1:]}, or {wait}. {describe(change)}, so {component} now starts first.",
        [
            f"Confirm with {owner(fc, task)} why {task} was moved, because the earlier time may no longer suit it"
        ],
        [f"Moving {task} back can bring back the reason it was moved."],
        [
            f"Proposed check: confirm {task} finishes the next batch before {component} starts",
            f"Proposed check: rerun {component} for the affected batch in a test copy with the input in place",
        ],
        f"Set the value of change {change_ref(change)} again if {task} needs the later time.",
        response=ResponseType.config_change,
        change=setting_back(change),
    )


def job_not_started(fc: FactContext, component: str) -> Specifics:
    missed = next((d for d in fc.book.derivations.values() if d.kind == "expected_run"), None)
    since = str(missed.result.get("expected_batch")) if missed else "the first missed batch"
    stop = fc.other("run_stopped_by_change")
    change = fc.book.items.get(stop.evidence_ids[0]) if stop.holds and stop.evidence_ids else None
    catch_up = f"run {component} for the batches from {since} on, oldest first"
    if change is None:
        return Specifics(
            f"Look up in the scheduler why {component} did not start: whether it is paused, whether its schedule still"
            f" exists and whether a worker was free. Then {catch_up}.",
            [f"Confirm with {owner(fc, component)} that the runs were not held back on purpose"],
            [
                "Several batches started together can overload what the job reads from; run them one at a time."
            ],
            [f"Proposed check: confirm {component} starts by itself at its next due time"],
            f"Stop the extra runs of {component} if their input proves incomplete.",
            missing="what kept the run from starting is not recorded",
        )
    undo = undo_text(change)
    return Specifics(
        f"{undo[0].upper()}{undo[1:]}, then {catch_up}. {describe(change)}, and no run has started since.",
        [f"Confirm with {owner(fc, component)} that the job was not stopped on purpose and may run again"],
        ["Several batches started together can overload what the job reads from; run them one at a time."],
        [
            f"Proposed check: confirm {component} starts by itself at its next due time",
            f"Proposed check: confirm the batches from {since} on are complete in the table it writes",
        ],
        f"Set the value of change {change_ref(change)} again if the job has to stay stopped.",
        response=ResponseType.config_change,
        change=setting_back(change),
    )


FIELD_CHANGED = re.compile(r"(?i)\bfield (\S+) has changed (type|mode) from (\w+) to (\w+)")
FIELD_ADDED = re.compile(
    r"(?i)\bcannot add (?:required )?(?:fields|columns)\b\W*(?:fields?|columns?)?:?\s*([\w.]+)"
)


def does_not_fit(fc: FactContext, component: str) -> Specifics:
    text = fc.error_text()
    changed, added = FIELD_CHANGED.search(text), FIELD_ADDED.search(text)
    source = fc.roles.get("producer")
    released = [str(c.record.values.get("target")) for c in candidate_changes(fc) if not c.direct]
    asked = (
        owner(fc, source.display_name)
        if source
        else f"the owner of {released[0]}, which was released after the last good run,"
        if len(released) == 1
        else "the owner of the source"
    )
    if changed:
        name, what, old, new = changed.groups()
        lead = (
            f"Ask {asked} to send {name} as {old} again: it now arrives as {new}, and the table that {component} writes"
            f" still declares {old}. If the new {what} is meant to stay, convert {name} in {component} before it is written."
        )
        check = f"every value of {name} in the affected batch can be stored as {old}"
    elif added:
        name = added[1]
        lead = (
            f"Agree with {asked} what the new field {name} means, then add it to the table that {component} writes as an"
            f" optional column, or leave it out in {component} until that is settled."
        )
        check = f"the affected batch loads with {name} handled as agreed"
    else:
        lead = (
            f"Compare the columns of what arrived with those of the table that {component} writes, and settle with {asked}"
            " which of the two is right before either is changed."
        )
        check = "the columns of the affected batch are those of the table, in number, name and type"
    return Specifics(
        f"{lead} {component} reported {sentence(quoted(fc))}",
        ["Confirm whether the change at the source was intended"],
        ["Changing the declared table affects everything that reads it."],
        [f"Proposed check: confirm {check}"],
        "Return the reader to the earlier form if the source restores its layout.",
        response=ResponseType.escalation,
    )


def repeated_load(fc: FactContext, component: str) -> Specifics:
    detail = fc.other("batch_written_more_than_once").detail
    task, table = str(detail.get("task") or component), str(detail.get("asset") or component)
    runs = [str(r) for r in detail.get("runs") or []]
    named = "" if detail.get("retry") else "run "
    extra = ", ".join(runs[1:]) or "the repeat"
    return Specifics(
        f"Keep one copy of the batch in {table}: take out the rows that {named}{extra} of {task} added again, once"
        f" {owner(fc, table)} confirms the copies are identical. Then make {task} replace its batch instead of"
        " adding to it, so that a rerun cannot repeat rows.",
        [
            f"Compare the rows of {'attempts' if detail.get('retry') else 'runs'} {' and '.join(r.removeprefix('attempt ') for r in runs)} of {task}, to confirm the second holds nothing new"
        ],
        ["Taking out the wrong copy loses rows if the second run also carried corrections."],
        [
            f"Proposed check: confirm the row count of {table} for the batch returns to its usual level",
            f"Proposed check: confirm the keys of {table} are unique for the batch",
        ],
        "Keep a copy of the batch as it is now, so that it can be put back.",
        response=ResponseType.data_reconciliation,
    )


BY_MECHANISM: dict[str, Callable[[FactContext, str], Specifics]] = {
    "provider_incident": provider_specifics,
    "credential_replaced_by_change": replaced_credential,
    "credential_rejected": credential,
    "certificate_rejected": certificate,
    "connection_path_broken": connection_broken,
    "local_quota_limit": quota,
    "quota_refusal_without_usage_record": quota,
    "resources_in_different_locations": location,
    "time_limit_reached": time_limit,
    "worker_stopped_before_completion": worker_lost,
    "conflicting_concurrent_work": lock_conflict,
    "referenced_object_absent": missing_object,
    "upstream_input_never_completed": incomplete_input,
    "expected_input_never_arrived": incomplete_input,
    "upstream_rescheduled_past_consumer": late_upstream,
    "scheduled_run_stopped_by_change": job_not_started,
    "scheduled_run_never_started": job_not_started,
    "input_not_ready_when_run_started": late_upstream,
    "request_refused_by_dependency": refused_request,
    "request_refused_before_input_arrived": refused_request,
    "batch_loaded_more_than_once": repeated_load,
    "source_value_format_changed": rejected_value,
    "source_value_rejected": rejected_value,
    "required_value_missing": missing_value,
    "required_field_became_optional": missing_value,
    "field_type_changed_at_source": changed_type,
    "added_field_made_name_ambiguous": ambiguous_name,
    "added_field_passed_into_output": passed_on_field,
    "input_growth_exhausted_resources": input_growth,
    "input_growth_exceeded_time_limit": input_growth,
    "query_change_introduced_failure": release,
    "query_change_altered_output": release,
    "commit_altered_output": release,
    "query_change_moved_rows": release,
    "query_commit_moved_rows": release,
    "arriving_data_does_not_fit_table": does_not_fit,
    "code_release_introduced_failure": release,
    "query_error_in_unchanged_code": unchanged_query,
    "key_not_unique_in_statement": duplicate_rows,
}

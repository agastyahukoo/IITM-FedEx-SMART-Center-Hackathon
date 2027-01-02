import json
import re
from dataclasses import dataclass, field
from typing import Any

from tracer.common.timeutil import iso
from tracer.domain.evidence import Evidence
from tracer.domain.reasoning import ProposedChange, ResponseType
from tracer.worker.analysis import facts_changes
from tracer.worker.analysis.errors import exhausted
from tracer.worker.analysis.facts import (
    FactContext,
    anomaly_text,
    deployments_before_failure,
    named_libraries,
    outage,
)
from tracer.worker.analysis.match import ROLE_PERMISSIONS
from tracer.worker.analysis.patch import binding_back, setting_back, version_back
from tracer.worker.analysis.resources import parse
from tracer.worker.roles import reader_line, role_values
from tracer.worker.stages.safeguards import NOTHING_TO_UNDO


@dataclass
class Specifics:
    description: str
    prerequisites: list[str] = field(default_factory=list)
    risks: list[str] = field(default_factory=list)
    validation: list[str] = field(default_factory=list)
    rollback: str | None = None
    missing: str | None = None
    response: ResponseType | None = None
    change: ProposedChange | None = None
    stops: list[str] = field(default_factory=list)
    evidence_ids: list[str] = field(default_factory=list)


def latest(records: list[Evidence]) -> Evidence | None:
    dated = sorted(
        records,
        key=lambda e: (
            e.event_time is not None,
            e.event_time,
            json.dumps(e.values, sort_keys=True, default=str),
        ),
    )
    return dated[-1] if dated else None


def latest_unique(records: list[Evidence]) -> Evidence | None:
    chosen = latest(records)
    if chosen is None:
        return None
    rivals = [r for r in records if r.event_time == chosen.event_time and r.evidence_id != chosen.evidence_id]
    key = ("identity", "permission", "resource", "change")
    if any(tuple(r.values.get(k) for k in key) != tuple(chosen.values.get(k) for k in key) for r in rivals):
        return None
    return chosen


def matched(fc: FactContext, fact_id: str) -> tuple[list[Evidence], str]:
    result = fc.other(fact_id)
    found = [fc.book.items[i] for i in result.evidence_ids if i in fc.book.items] if result.holds else []
    return found, "" if result.holds else result.note


def change_ref(change: Evidence) -> str:
    return str(change.values.get("deploy_id") or change.evidence_id)


AUDIT = {
    "identity": "the run or job record that names the principal {component} ran as",
    "resource": "the audit entry naming the project, dataset and table of the changed binding",
    "operation": "the permission list of {permission}, to show it grants {operation}",
    "direction": "the audit entry showing whether {permission} was removed or only edited",
    "time": "the time the entitlement change took effect",
    "reversal": "the bindings in effect at the failure time",
    "effect": "the audit log entry that shows when the removal took effect",
}


def excluded_text(fc: FactContext, matches: dict[str, dict[str, Any]]) -> str:
    return "; ".join(
        f"{change_ref(fc.book.items[i])} does not match ({', '.join(d['reason'] for d in m['dimensions'].values() if d['state'] == 'contradicted')})"
        for i, m in matches.items()
        if i in fc.book.items and any(d["state"] == "contradicted" for d in m["dimensions"].values())
    )


def access_specifics(fc: FactContext, component: str) -> Specifics:
    reading = fc.reading()
    denied = next(iter((*reading.tables, *reading.objects)), None)
    operation = f" for {reading.permission}" if reading.permission else ""
    where = denied or component
    actor = f" as {reading.identity}" if reading.identity else ""
    result = fc.other("identity_changed_before_failure")
    matches = {m["evidence_id"]: m for m in result.detail.get("matches", [])}
    supporting = [fc.book.items[i] for i in result.evidence_ids if i in matches and matches[i]["supports"]]
    change = latest_unique(supporting) if result.holds else None
    excluded = excluded_text(fc, matches)
    excluded_ids = [
        i
        for i, match in matches.items()
        if i in fc.book.items and any(d["state"] == "contradicted" for d in match["dimensions"].values())
    ]
    if result.holds and change is None:
        refs = ", ".join(change_ref(c) for c in supporting)
        return Specifics(
            f"Access to {where}{operation} was denied when {component} ran{actor}. The changes {refs} were recorded at the same time and differ, so the records do not show which binding to restore.",
            validation=[f"Proposed check: read the audit log entries for {refs} to establish their order"],
            missing=f"the order of the simultaneous changes {refs}",
            evidence_ids=[c.evidence_id for c in supporting],
        )
    open_ = [
        fc.book.items[i]
        for i, m in matches.items()
        if i in fc.book.items
        and not m["supports"]
        and not any(d["state"] == "contradicted" for d in m["dimensions"].values())
    ]
    if change is None and open_:
        candidate = latest(open_)
        assert candidate is not None
        values = candidate.values
        gaps = matches[candidate.evidence_id]["missing"]
        reasons = [matches[candidate.evidence_id]["dimensions"][g]["reason"] for g in gaps]
        needed = [
            AUDIT.get(g, g).format(
                component=component,
                permission=values.get("permission"),
                operation=reading.permission or "the denied operation",
            )
            for g in gaps
        ]
        on = f" on {values.get('resource')}" if values.get("resource") else ""
        if gaps == ["effect"]:
            binding = f"{values.get('permission')}{on} for {values.get('identity')}"
            return Specifics(
                f"Access to {where}{operation} was denied when {component} ran{actor}. Change {change_ref(candidate)} removed {binding} and fits the denial in identity, resource and permission. It is not confirmed, because {reasons[0]}; a permission change can take minutes to reach a running service. If the audit log shows that it took effect between the two runs, that one binding is the change to review.",
                [f"Confirm with the owner that change {change_ref(candidate)} was not intended"],
                ["A broader role or scope would widen access beyond what the failure shows."],
                [f"Proposed check: read {n}" for n in needed],
                missing="; ".join(needed),
                evidence_ids=[candidate.evidence_id],
            )
        return Specifics(
            f"Access to {where}{operation} was denied when {component} ran{actor}. "
            f"The change {change_ref(candidate)} ({values.get('change') or 'changed'} {values.get('permission')}{on} for {values.get('identity')}) is not confirmed as the cause: "
            + "; ".join(reasons)
            + (f". Excluded: {excluded}" if excluded else "")
            + ". No permission change is proposed until "
            + "; ".join(needed)
            + " is read.",
            validation=[f"Proposed check: read {n}" for n in needed],
            missing="; ".join(needed),
            evidence_ids=[candidate.evidence_id, *excluded_ids],
        )
    if change is None:
        return Specifics(
            f"Access to {where}{operation} was denied when {component} ran{actor}. No recorded entitlement change matches this denial"
            + (f": {excluded}" if excluded else "")
            + f". Request the access audit log for {where} covering the failure window before any permission change.",
            validation=[
                f"Proposed check: read the access audit log for {where} between the last healthy run and the failure"
            ],
            missing=f"no recorded entitlement change matches the denied access to {where}; the audit log for {where} is needed",
            evidence_ids=excluded_ids,
        )
    values = change.values
    identity, permission, resource = values.get("identity"), values.get("permission"), values.get("resource")
    on = f" on {resource}" if resource else ""
    action = str(values.get("change") or "changed")
    grants = ROLE_PERMISSIONS.get(str(permission).lower(), frozenset())
    wider = sorted(p for p in grants if reading.permission and p != reading.permission.lower())
    narrower = (
        f" {permission} also grants {', '.join(wider)}; if the owner prefers, grant only {reading.permission} through a custom role on the same resource."
        if wider
        else ""
    )
    return Specifics(
        f"Restore the binding {permission}{on} for the identity {identity}, which {component} used when the operation was denied. {narrow_scope(fc, resource, values.get('scope'))}",
        [
            f"Confirm with the owner that the entitlement change {change_ref(change)} ({action}) was not intended"
        ],
        [
            "Grant only the binding that was removed; a broader role or scope would widen access beyond what the failure shows."
            + narrower
        ],
        [
            f"Proposed check: confirm {identity} holds {permission}{on} and that {component} succeeds for the affected batch"
        ],
        f"Remove the binding {permission}{on} from {identity} again if the owner did not intend the restoration.",
        change=binding_back(change),
    )


def measured(fc: FactContext) -> str:
    text = fc.error_text()
    what = exhausted(text)
    if what != "resource":
        return f"the {what} use"
    return (
        "the run time" if re.search(r"(?i)time[d ]?[- ]?(?:out|limit)|deadline", text) else "the resource use"
    )


def kept_apart(component: str, state: str, measure: str, owner: str, unsafe: str | None) -> str:
    known = f" {unsafe}, so it is not a safe fallback." if unsafe else ""
    return (
        f"If {component} fails with a different error, keep {state}, hold publication, keep the last verified output marked"
        f" stale and investigate the new error. If the change itself raises {measure} beyond what {owner} accepts, stop the"
        f" limited rollout and ask {owner} to choose a safe value; no record that was read sets that limit.{known}"
    )


def config_specifics(fc: FactContext, component: str) -> Specifics:
    changes, why_not = matched(fc, "config_change_before_failure")
    change = latest([c for c in changes if c.values.get("setting")])
    unnamed = [
        c for c in deployments_before_failure(fc, {"config", "infrastructure"}) if not c.values.get("setting")
    ]
    if change is None and not changes and why_not and not unnamed:
        reading = fc.reading()
        if "resource_limit" in reading.categories:
            limit = f" {reading.limit}" if reading.limit else ""
            what = exhausted(fc.error_text())
            return Specifics(
                f"{component} exceeded its{limit} {what} limit. {why_not[0].upper()}{why_not[1:]}. Compare the input volume and {what} use of the failing run with the last healthy run before changing the limit.",
                validation=[
                    f"Proposed check: compare the {what} use and input size of {component} for the failing and the last healthy batch"
                ],
                missing="no configuration change in the failure window names a setting that explains why the workload exceeded its limit",
            )
        return Specifics(
            f"No recorded configuration change explains the failure of {component}: {why_not}.",
            missing="no configuration change connected to the failure",
        )
    if change is None:
        return Specifics(
            f"A configuration change preceded the failure of {component}, but its record does not name the changed setting.",
            missing="the change record does not name the setting and its previous value",
        )
    values = change.values
    setting, previous, current = values["setting"], values.get("previous_value"), values.get("new_value")
    revision = values.get("previous_revision")
    if previous is None and not revision:
        return Specifics(
            f"The setting {setting} was changed before {component} failed, but the record has no previous value or revision.",
            missing="the change record has no previous value or revision",
        )
    target = values.get("target", component)
    back = f"to {previous}" if previous is not None else f"to revision {revision}"
    was = f"from {previous} to {current}" if previous is not None and current is not None else "recently"
    via = (
        f" (revision {revision}, before change {change_ref(change)})"
        if revision
        else f" (before change {change_ref(change)})"
    )
    return Specifics(
        f"Set {setting} on {target} back {back}{via}; it was changed {was} before the failure.",
        [f"Confirm with the owner that change {change_ref(change)} has no purpose that must be kept"],
        ["Raising the setting again can change cost or capacity; apply it first to a limited deployment."],
        [
            f"Proposed check: confirm {setting} on {target} is {previous if previous is not None else 'at the earlier revision'} and that {component} succeeds for the affected batch"
        ],
        kept_apart(
            component,
            f"{setting} at {previous if previous is not None else 'the restored value'}",
            f"{measured(fc)} or the cost of {component}",
            str(owner_of(fc, str(target)) or owner_of(fc, component) or f"the owner of {component}"),
            f"{current} is the value that preceded this failure" if current is not None else None,
        ),
        change=setting_back(change),
    )


def code_specifics(fc: FactContext, component: str) -> Specifics:
    reader, line = fc.roles.get("reader_file"), reader_line(fc)
    reported = line is not None and line == role_values(fc).get("failure_line")
    jobs = fc.failing_jobs()
    error = (jobs[0].values.get("error") or {}) if jobs else {}
    name = error.get("field") or next(iter(fc.reading().names), None)
    if not reader or not line:
        return Specifics(
            f"The failing query of {component} is not tied to a file and line in the records.",
            missing="the failing file and line are not established",
        )
    subject = f"the reference to {name}" if name else "the failing expression"
    return Specifics(
        f"Correct {subject} in {reader.display_name} at line {line}, {f'the line reported for {component}' if reported else 'the only line of the file that uses it'}.",
        validation=[
            f"Proposed check: confirm {component} succeeds for the affected batch with the corrected line"
        ],
    )


def owner_of(fc: FactContext, name: str) -> str | None:
    for record in fc.book.of_type("asset_catalog"):
        if record.values.get("name") == name and record.values.get("owner"):
            return str(record.values["owner"])
    return None


def narrow_scope(fc: FactContext, resource: str | None, scope: str | None = None) -> str:
    ref = parse(resource, scope)
    denied = [parse(t) for t in fc.reading().tables]
    if scope in {"project", "folder", "organization"}:
        needed = next((d.raw for d in denied if d is not None), None)
        return f"It covered the whole {scope}." + (
            f" If the job needs only {needed}, the owner can grant it there instead." if needed else ""
        )
    if ref is not None and (
        ref.kind == "dataset"
        or (ref.dataset is None and any(d is not None and d.dataset == resource for d in denied))
    ):
        return "Bind it on that dataset only, not on its project."
    return "Bind it on that resource only, not on its dataset or project."


def provider_specifics(fc: FactContext, component: str) -> Specifics:
    incidents, why_not = matched(fc, "provider_incident_overlaps_failure")
    incident = latest(incidents)
    if incident is None:
        return Specifics(
            f"No provider incident is recorded that matches the failure of {component}"
            + (f": {why_not}." if why_not else ".")
            + " Escalate only after the provider status for the run's own region and service has been read.",
            missing="no provider incident matches the region, service and time of the failure",
        )
    values = incident.values
    return Specifics(
        f"Open a support case with the provider: {outage(values)} started at {values.get('started_at')} and overlaps the failure of {component}. No change to the pipeline is proposed; rerun the batch once the incident has ended.",
        validation=[
            f"Proposed check: confirm {component} succeeds once incident {values.get('event_id') or 'at the provider'} has ended"
        ],
        response=ResponseType.escalation,
        rollback=NOTHING_TO_UNDO,
        stops=[f"Stop before the rerun if {outage(values)} has not ended."],
    )


def framework_specifics(fc: FactContext, component: str) -> Specifics:
    changes = named_libraries(fc, deployments_before_failure(fc, {"runtime", "dependency"}))
    change = latest(changes)
    if change is None:
        return Specifics(
            f"The failure of {component} shows an application stack trace but no runtime or dependency change is recorded.",
            missing="no runtime or dependency change record",
        )
    values = change.values
    if values.get("setting") and values.get("previous_value") is not None:
        name, now, before = values["setting"], values.get("new_value"), values["previous_value"]
        return Specifics(
            f"Pin {name} for {component} back to {before}: it moved from {before} to {now}, and {component} then stopped with an exception in code. Plan the move to {now} separately, with the code changed to match it.",
            validation=[
                f"Proposed check: confirm {component} succeeds for the affected batch with {name} {before}",
                f"Proposed check: search the code of {component} for other calls that {name} {now} no longer accepts",
            ],
            risks=[f"Staying on {name} {before} also leaves out the fixes made since then."],
            rollback=kept_apart(
                component,
                f"{name} at {before}",
                f"the results or the cost of {component}",
                owner_of(fc, component) or f"the owner of {component}",
                f"{component} failed with {name} {now}",
            ),
            change=setting_back(change),
        )
    previous = values.get("previous_revision")
    pin = f" and pin it to {previous} until a fix is released" if previous else ""
    return Specifics(
        f"Report the stack trace of {component} to the maintainers of {values.get('target')}, which changed to {values.get('revision')} (change {change_ref(change)}){pin}.",
        validation=[
            f"Proposed check: confirm {component} succeeds for the affected batch with the pinned version"
        ],
        change=version_back(change),
        evidence_ids=[change.evidence_id],
    )


def pipeline_specifics(fc: FactContext, component: str) -> Specifics:
    run = fc.failing_run()
    if run is None:
        return Specifics(f"No failed run of {component} is recorded.", missing="no failing run record")
    owner = owner_of(fc, component)
    error = str(run.values.get("error") or "no error text recorded")[:160]
    addressee = f"the owner {owner}" if owner else f"the owner of {component}"
    return Specifics(
        f"Ask {addressee} to examine run {run.values.get('run_id')} of {component} for batch {run.values.get('batch')}, which failed with: {error}",
        validation=[
            f"Proposed check: confirm {component} succeeds for batch {run.values.get('batch')} after the owner's fix"
        ],
    )


def quality_specifics(fc: FactContext, component: str) -> Specifics:
    table = fc.input_name() or component
    manifest = latest([m for m in fc.book.of_type("batch_manifest") if m.values.get("duplicate_keys")])
    if manifest is not None:
        return Specifics(
            f"Reconcile the batch of {table}: manifest {manifest.values.get('manifest_id')} reports {manifest.values['duplicate_keys']} duplicate keys. Isolate the batch until the owner confirms which rows are correct.",
            validation=[
                f"Proposed check: confirm the keys of {table} are unique for the batch after reconciliation"
            ],
            evidence_ids=[manifest.evidence_id],
        )
    flagged = [
        d
        for d in fc.book.derivations.values()
        if d.result.get("flagged")
        and (d.kind == "modified_z" or (d.kind == "metric_anomaly" and d.parameters.get("asset") == table))
    ]
    if flagged:
        source = fc.roles.get("producer")
        sender = source.display_name if source else table
        causes = facts_changes.anomaly_changes(fc)
        first = ""
        if causes:
            values, reason = causes[-1].record.values, causes[-1].reason
            sender = str(values.get("target") or sender)
            first = f" Start with change {change_ref(causes[-1].record)} to {sender}, because {reason}."
        steps = (
            f"The batch of {table} has to be reconciled with its source, because its profile departs from the usual:"
            f" {anomaly_text(flagged[-1])} ({flagged[-1].derivation_id}). Isolate the batch until the owner of {sender}"
            f" confirms the values or sends them again; do not fill the gap downstream.{first}"
        )
        return Specifics(
            steps,
            risks=[
                "Consumers that already read the batch keep the abnormal values until they are refreshed."
            ],
            rollback="Release the isolated batch unchanged if the owner confirms the values are right.",
            validation=[
                f"Proposed check: compare totals and null rates of {table} with the previous healthy batches"
            ],
            missing=f"no failed step or rejected check shows that the values are wrong and not a real change; the owner of {sender} has to confirm it"
            if fc.failing_run() is None
            else None,
            evidence_ids=[flagged[-1].derivation_id, *([causes[-1].record.evidence_id] if causes else [])],
        )
    return Specifics(
        f"The source profile of {table} is not shown as abnormal in the records.",
        missing="no profile anomaly or duplicate-key record",
    )


def dependency_specifics(fc: FactContext, component: str) -> Specifics:
    calls = fc.calls()
    if not calls.before:
        said = f" It reported: “{fc.quote()}”" if fc.quote() else ""
        return Specifics(
            f"No call records of the upstream service are available for this batch of {component}.{said} Wait for the service to recover before the batch is rerun, and read its status first.",
            missing="no service log shows whether the dependency has recovered",
        )
    failed = [c for c in calls.before if not 100 <= c.status < 400] or calls.before
    service = failed[-1].service
    statuses = sorted({str(c.status) for c in failed})
    back = next((c for c in calls.after if c.succeeded), None)
    since = (
        f" After the failure, a call at {iso(back.time)} succeeded ({back.evidence_id}); that shows it answered"
        " again, not that the missing data arrived."
        if back
        else ""
    )
    return Specifics(
        f"Wait for {service} to recover (its calls returned status {', '.join(statuses)} for this batch), then rerun the batch of {component}.{since}",
        risks=["A rerun before the service recovers can publish partial data."],
        validation=[f"Proposed check: confirm calls to {service} succeed before the rerun"],
        rollback=NOTHING_TO_UNDO,
    )


def sql_specifics(fc: FactContext, component: str) -> Specifics:
    duplicates = fc.other("duplicate_keys_in_input")
    if duplicates.holds is not True:
        return code_specifics(fc, component)
    manifest = latest([m for m in fc.book.of_type("batch_manifest") if m.values.get("duplicate_keys")])
    table = fc.input_name() or component
    count = manifest.values["duplicate_keys"] if manifest else "some"
    reader = fc.roles.get("reader_file")
    line = role_values(fc).get("failure_line")
    where = f" in {reader.display_name} at line {line}" if reader and line else ""
    return Specifics(
        f"The join{where} multiplies rows because {table} holds {count} duplicate keys for the batch. Ask the owner of {table} to make the key unique, or deduplicate before the join.",
        validation=[
            f"Proposed check: confirm the keys of {table} are unique and {component} succeeds for the affected batch"
        ],
    )

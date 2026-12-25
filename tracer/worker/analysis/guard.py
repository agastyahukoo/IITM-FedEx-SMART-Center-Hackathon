"""The check that would have caught this incident earlier, replayed over the records that were read.

A check is offered only when the same records show that it fires before the first alert. Each reading is judged
with what was known at that time, and earlier normal readings count how often it would have raised a false alarm.
"""

import statistics
from collections.abc import Callable
from datetime import datetime

from tracer.common.timeutil import iso
from tracer.domain.base import Grade
from tracer.domain.evidence import Derivation, Evidence
from tracer.domain.reasoning import ClaimStatus, Guard, GuardReading, Rehearsal
from tracer.worker.analysis.anomaly import SHORTEST, detect, materiality_of
from tracer.worker.analysis.equivalence import canonical_null, canonical_type
from tracer.worker.analysis.facts import (
    FactContext,
    amount,
    change_kind,
    in_force_since,
    in_reach,
    resolve_manifests,
    snapshots_for,
)
from tracer.worker.analysis.facts_changes import code_change, code_changed, words_in
from tracer.worker.analysis.facts_inputs import LEAST_GROWTH, number, volumes
from tracer.worker.analysis.runs import attempts, batch_of, moment

MOST = 40
QUOTA_SHARE = 0.8
LEAST_LEAD_S = 60
TRIAL = "It takes a trial run to fail in the way the scheduled run did."
FEW = "No earlier normal reading is on record, so it is not known how often this check would raise a false alarm."


def reading(at: datetime | None, label: str, fires: bool, ids: list[str]) -> GuardReading | None:
    return GuardReading(time=at, label=label, fires=fires, evidence_ids=ids) if at is not None else None


def told(metric: str, value: float) -> str:
    return amount(metric, int(value) if value == int(value) and abs(value) > 1 else value)


Found = tuple[str, str, str, list[GuardReading | None]]


def linked_changes(fc: FactContext) -> list[Evidence]:
    cited = {
        i
        for c in fc.state.claims
        if c.on_chain and c.status is not ClaimStatus.rejected
        for i in [*c.supporting_ids]
    }
    return [e for e in fc.book.of_type("deployment_event") if e.evidence_id in cited]


# One function for each kind of check


def schema_check(fc: FactContext) -> Found | None:
    table, code, snapshots = fc.input_name(), fc.reader_code(), snapshots_for(fc)
    if not table or code is None or len(snapshots) < 2:
        return None
    read = words_in("\n".join(str(v) for v in code.values.get("lines", {}).values()))

    def shape(snapshot: Evidence) -> dict[str, tuple[str | None, str | None]]:
        return {
            str(c["name"]).lower(): (canonical_type(c.get("type")), canonical_null(c.get("mode")))
            for c in snapshot.values.get("columns") or []
            if c.get("name")
        }

    wanted = {n: v for n, v in shape(snapshots[0]).items() if n in read}
    if not wanted:
        return None
    release = fc.other("producer_change_before_failure")
    releases = [e for i in release.evidence_ids if release.holds is True and (e := fc.book.items.get(i))]
    made = [e for e in releases if e.source_type == "deployment_event" and e.event_time]
    found = []
    for snapshot in snapshots:
        now = shape(snapshot)
        gone = [n for n in wanted if n not in now]
        changed = [
            n
            for n, v in wanted.items()
            if n in now and any(a and b and a != b for a, b in zip(v, now[n], strict=True))
        ]
        said = [f"{n} is gone" for n in gone] + [f"{n} changed its type or null rule" for n in changed]
        ids, at = [snapshot.evidence_id, code.evidence_id], in_force_since(fc, snapshot)[0]
        if said and made:
            at = min(e.event_time for e in made if e.event_time)
            ids.append(made[0].evidence_id)
        found.append(
            reading(at, ", ".join(said) or f"{table} has every column that the query reads", bool(said), ids)
        )
    where = (
        f"before each release of {made[0].values.get('target')}"
        if made
        else f"each time the schema of {table} changes"
    )
    columns = ", ".join(sorted(wanted)[:8])
    return (
        "schema",
        f"Every column that {code.values.get('path')} reads from {table} is still there, with the same type and null rule: {columns}.",
        where,
        found,
    )


def gained_check(fc: FactContext) -> Found | None:
    """A new column is harmless to most readers, so this looks only for the two ways it breaks this one."""
    same, passed = fc.other("joined_input_gained_same_name"), fc.other("input_gained_field")
    code = fc.reader_code()
    if code is None or not (same.holds is True or passed.holds is True):
        return None
    table = str(same.detail.get("added_to")) if same.holds is True else str(fc.input_name())
    fields = (
        {str(same.detail["field"]).lower()}
        if same.holds is True
        else {str(f).lower() for f in passed.detail["fields"]}
    )
    path, found = code.values.get("path"), []
    for snapshot in fc.book.of_type("schema_snapshot"):
        if fc.book.name_of(snapshot) != table:
            continue
        held = {str(c.get("name")).lower() for c in snapshot.values.get("columns") or []} & fields
        label = (
            f"{table} has gained {', '.join(sorted(held))}"
            if held
            else f"{table} has only the columns {path} was written for"
        )
        found.append(
            reading(snapshot.event_time, label, bool(held), [snapshot.evidence_id, code.evidence_id])
        )
    rule = (
        f"{table} gains no column whose name {path} uses without saying which input it means."
        if same.holds is True
        else f"{table} gains no column while {path} selects every column of it."
    )
    return "schema", rule, f"each time the schema of {table} changes", found


def size_check(fc: FactContext) -> Found | None:
    jump = fc.other("input_volume_jump")
    if jump.holds is not True or fc.anomaly is None:
        return None
    table, metric = str(jump.detail["table"]), str(jump.detail["metric"])
    normal: list[float] = []
    found = []
    for at, value, record in sorted(volumes(fc, table).get(metric, []), key=lambda s: s[0]):
        fires = detect(
            normal, value, 1.0, reported=True
        ).flagged and value >= LEAST_GROWTH * statistics.median(normal)
        if not fires:
            normal.append(value)
        if fires or len(normal) > SHORTEST:
            found.append(
                reading(at, f"{metric.replace('_', ' ')} {number(value)}", fires, [record.evidence_id])
            )
    usual = number(statistics.median(normal)) if normal else "its usual size"
    component = fc.state.locations.get("first_failing_component")
    return (
        "metric",
        f"The {metric.replace('_', ' ')} of {table} is less than {LEAST_GROWTH:g} times its usual {usual}.",
        f"before {component} starts on a batch",
        found,
    )


def metric_check(fc: FactContext) -> Found | None:
    config, book = fc.anomaly, fc.book
    flagged = [
        d
        for d in book.derivations.values()
        if d.kind in {"metric_anomaly", "modified_z"} and d.result.get("flagged")
    ]
    if config is None or not flagged:
        return None

    def when(d: Derivation) -> datetime:
        return max(e.event_time for i in d.inputs if (e := book.items.get(i)) and e.event_time)

    first = min(flagged, key=when)
    asset, metric, column = (str(first.parameters.get(k) or "") for k in ("asset", "metric", "column"))
    if first.kind == "modified_z":
        source = [(e, e.values.get(metric)) for i in first.inputs if (e := book.items.get(i))]
    else:
        source = [
            (e, e.values.get("value"))
            for e in book.of_type("metric_sample")
            if [str(e.values.get(k) or "") for k in ("asset", "metric", "column")] == [asset, metric, column]
        ]
    name = "number of partitions" if metric == "partitions_arrived" else metric.replace("_", " ")
    normal: list[float] = []
    found = []
    for sample, value in sorted(source, key=lambda s: (s[0].event_time is None, s[0].event_time)):
        if sample.event_time is None or sample.event_time > when(first) or not isinstance(value, int | float):
            continue
        result = detect(
            normal,
            float(value),
            materiality_of(metric, config.materiality),
            config.history,
            config.min_points,
            config.z_threshold,
            True,
            config.least_share,
        )
        if not result.flagged:
            normal.append(float(value))
        if result.flagged or len(normal) > SHORTEST:  # the first readings have nothing to be compared with
            label = f"{name} {told(metric, float(value))}"
            found.append(reading(sample.event_time, label, result.flagged, [sample.evidence_id]))
    if not normal:
        return None
    of = f"{column} in {asset}" if column else asset
    low, high = told(metric, min(normal)), told(metric, max(normal))
    usual = f"were all {low}" if low == high else f"ran from {low} to {high}"
    return (
        "metric",
        f"The {name} of {of} stays close to its recent values, which {usual}.",
        f"each time {asset} is loaded, before anything reads it",
        found,
    )


def quota_check(fc: FactContext) -> Found | None:
    full = [
        e
        for i in fc.other("quota_exhausted").evidence_ids
        if (e := fc.book.items.get(i)) and e.source_type == "quota_usage"
    ]
    if not full or fc.other("quota_exhausted").holds is not True:
        return None
    service, metric = full[-1].values.get("service"), full[-1].values.get("metric")
    found = []
    for sample in fc.book.of_type("quota_usage"):
        v = sample.values
        used, most = v.get("usage"), v.get("limit")
        if (
            (v.get("service"), v.get("metric")) != (service, metric)
            or not isinstance(used, int | float)
            or not most
        ):
            continue
        found.append(
            reading(
                sample.event_time, f"{used} of {most} used", used >= QUOTA_SHARE * most, [sample.evidence_id]
            )
        )
    return (
        "quota",
        f"{service} has used less than {QUOTA_SHARE:.0%} of its {str(metric).replace('_', ' ')} limit.",
        "each time the usage is sampled",
        found,
    )


def access_check(fc: FactContext) -> Found | None:
    failing = fc.failing_run()
    mine = [c for c in linked_changes(fc) if change_kind(c.values) == "identity" and c.values.get("identity")]
    if failing is None or not mine:
        return None
    identity, task = mine[0].values["identity"], failing.values.get("task")
    found = []
    for change in fc.book.of_type("deployment_event"):
        if change_kind(change.values) != "identity" or change.values.get("identity") != identity:
            continue
        v, fires = change.values, change in mine
        what = f"{v.get('permission') or 'access'} on {v.get('resource') or v.get('target')}"
        label = f"takes {what} from {identity}, and {task} still needs it" if fires else f"changes {what}"
        ids = [change.evidence_id, *([failing.evidence_id] if fires else [])]
        found.append(reading(change.event_time, label, fires, ids))
    return (
        "access",
        f"No access that a scheduled step still needs is taken away. {task} runs as {identity}.",
        "before an access change is applied",
        found,
    )


def completeness_check(fc: FactContext) -> Found | None:
    table = fc.input_name()
    groups: dict[datetime, list[Evidence]] = {}
    for manifest in fc.book.of_type("batch_manifest"):
        if table and fc.book.name_of(manifest) == table and (batch := batch_of(manifest)):
            groups.setdefault(batch, []).append(manifest)
    found = []
    for batch, records in sorted(groups.items()):
        if fc.state.target_batch and batch > fc.state.target_batch:
            continue
        for manifest in resolve_manifests(records)[-1:]:
            v = manifest.values
            due, got = v.get("partitions_expected"), v.get("partitions_arrived")
            short = due is not None and got is not None and got < due
            failed, repeated = str(v.get("count_check") or "") == "failed", v.get("duplicate_keys") or 0
            said = [f"{got} of {due} partitions"] if due is not None and got is not None else []
            said += ["its count check failed"] if failed else []
            said += [f"{repeated} duplicate keys"] if repeated else []
            fires = bool(short or failed or repeated)
            found.append(
                reading(manifest.event_time, ", ".join(said) or "complete", fires, [manifest.evidence_id])
            )
    component = fc.state.locations.get("first_failing_component")
    seen = [m.values for records in groups.values() for m in records]
    parts = [
        text
        for key, text in (
            ("partitions_expected", "has every partition"),
            ("count_check", "passes its count check"),
            ("duplicate_keys", "holds no key twice"),
        )
        if any(v.get(key) is not None for v in seen)
    ]
    if not parts:
        return None
    rule = " and ".join(parts) if len(parts) < 3 else f"{parts[0]}, {parts[1]} and {parts[2]}"
    return (
        "completeness",
        f"The batch of {table} {rule}.",
        f"before {component} starts on a batch",
        found,
    )


def query_check(fc: FactContext, tried: Rehearsal | None) -> Found | None:
    steps = {s.step: s for s in tried.steps} if tried else {}
    change, release = code_change(fc), code_changed(fc)
    if (
        tried is None
        or change is None
        or not tried.reproduced
        or not steps.get("before")
        or not steps["before"].ran
    ):
        return None
    made = [
        e for i in release.evidence_ids if (e := fc.book.items.get(i)) and e.source_type == "deployment_event"
    ]
    if not made:
        return None
    path, healthy = change.failing.values.get("path"), fc.healthy_run()
    before = reading(
        healthy.event_time if healthy else None,
        f"revision {change.earlier.revision} runs on made-up rows",
        False,
        [change.earlier.evidence_id],
    )
    after = reading(
        made[-1].event_time,
        f"revision {change.failing.revision} {steps['now'].outcome}",
        True,
        [change.failing.evidence_id, made[-1].evidence_id],
    )
    return (
        "query",
        f"{path} runs on made-up rows in tables that have the present columns.",
        f"before a revision of {path} is released",
        [before, after],
    )


def trial_check(fc: FactContext) -> Found | None:
    """A change that broke the next run would have been held back by one trial run."""
    kinds = {"config", "infrastructure", "runtime", "dependency", "code"}
    mine = [c for c in linked_changes(fc) if change_kind(c.values) in kinds]
    failing = fc.failing_run()
    if not mine or failing is None:
        return None
    component = str(failing.values.get("task"))
    runs = [r for r in fc.book.where("task_run", task=component) if not r.values.get("backfill")]
    found = []
    for change in fc.book.of_type("deployment_event"):
        if change_kind(change.values) not in kinds or change.event_time is None:
            continue
        if change not in mine and not (change.values.get("target") in fc.workload() and in_reach(fc, change)):
            continue
        after = attempts(r for r in runs if r.event_time and r.event_time >= change.event_time)
        ended = [a for a in after if a.state in {"success", "failed"}]
        if not ended:
            continue
        v, fires = change.values, change in mine and ended[0].state == "failed"
        if ended[0].state == "failed" and not fires:
            continue
        what = (
            f"{v['setting']} set to {v.get('new_value')}"
            if v.get("setting")
            else f"revision {v.get('revision')}"
        )
        run = f"run {ended[0].record.values.get('run_id')}"
        label = f"{what}: {run}, the first after it, {'failed' if fires else 'succeeded'}"
        found.append(
            reading(change.event_time, label, fires, [change.evidence_id, ended[0].record.evidence_id])
        )
    target = mine[0].values.get("target") or component
    return (
        "trial",
        f"One trial run of {component} succeeds with the change before the change goes live.",
        f"on each change to the settings, code or libraries of {target}",
        found,
    )


Check = Callable[[FactContext], Found | None]
SCHEMA: tuple[Check, ...] = (schema_check, completeness_check)
CHANGE: tuple[Check, ...] = (trial_check,)
BY_MECHANISM: dict[str, tuple[Check, ...]] = {
    "field_changed_at_source_reader_unchanged": SCHEMA,
    "field_type_changed_at_source": SCHEMA,
    "required_field_became_optional": SCHEMA,
    "added_field_made_name_ambiguous": (gained_check,),
    "added_field_passed_into_output": (gained_check,),
    "input_growth_exhausted_resources": (size_check,),
    "input_growth_exceeded_time_limit": (size_check,),
    "arriving_data_does_not_fit_table": SCHEMA,
    "abnormal_source_data": (metric_check, completeness_check),
    "batch_loaded_more_than_once": (metric_check,),
    "query_change_altered_output": (trial_check, metric_check),
    "commit_altered_output": (metric_check,),
    "duplicate_keys_upstream": (completeness_check, metric_check),
    "local_quota_limit": (quota_check,),
    "entitlement_missing_or_revoked": (access_check,),
    "upstream_input_never_completed": (completeness_check,),
    "source_unavailable_or_incomplete": (completeness_check,),
    "configuration_regression": CHANGE,
    "resource_limit_reached": CHANGE,
    "code_release_introduced_failure": CHANGE,
    "runtime_or_code_defect": CHANGE,
    "query_change_introduced_failure": CHANGE,
}


def first_signal(fc: FactContext) -> tuple[datetime, str] | None:
    """The moment that a check has to beat: the failure or the first alert, whichever came first."""
    known = fc.state.locations.get("trigger_evidence_ids", [])
    known = [*known, *(i for a in fc.state.alerts for i in a.get("evidence_ids") or [])]
    times = [
        (e.event_time, "the first alert")
        for i in known
        if (e := fc.book.items.get(i)) and e.source_type == "alert" and e.event_time
    ]
    failed = fc.failing_run()
    if failed is not None and (at := moment(failed, "ended_at") or failed.event_time):
        times.append((at, "the failure"))
    return min(times, default=None)


def guard(fc: FactContext, mechanism: str | None, grade: Grade, tried: Rehearsal | None) -> Guard | None:
    if grade is Grade.low or mechanism not in BY_MECHANISM or (signal := first_signal(fc)) is None:
        return None
    at, beaten = signal
    for make in ((lambda c: query_check(c, tried)), *BY_MECHANISM[mechanism]):
        found = make(fc)
        if found is None:
            continue
        kind, rule, runs, made = found
        readings = sorted((r for r in made if r is not None), key=lambda r: r.time)
        # What fires last before the signal is this incident. Anything earlier that fires is a false alarm.
        early = [r for r in readings if r.fires and (at - r.time).total_seconds() >= LEAST_LEAD_S]
        if not early:
            continue
        caught = early[-1]
        for r in reversed(readings[: readings.index(caught)]):
            if not r.fires:
                break
            caught = r  # a check that keeps firing caught it the first time
        before = [r for r in readings if r.time < caught.time or (r.time == caught.time and not r.fires)]
        quiet, wrong = sum(not r.fires for r in before), sum(r.fires for r in before)
        lead = (at - caught.time).total_seconds() / 60
        said = (
            f"This check would have caught it {spoken_time(caught.time, at)}, {spoken(lead)} before {beaten}"
        )
        said += f", and stays quiet on {quiet} earlier reading{'' if quiet == 1 else 's'}" if quiet else ""
        said += f", but it also fires {wrong} time{'' if wrong == 1 else 's'} before that" if wrong else ""
        return Guard(
            kind=kind,
            rule=rule,
            runs=runs,
            readings=[*before, caught][-MOST:],
            caught_at=caught.time,
            lead_minutes=round(lead, 1),
            before=beaten,
            quiet=quiet,
            false_alarms=wrong,
            summary=f"{said}.",
            limits=[
                *([FEW] if not quiet else []),
                *([TRIAL] if kind == "trial" else []),
                "It was replayed over the records of this incident only. Tracer has not set it up anywhere.",
            ],
            evidence_ids=list(dict.fromkeys(i for r in [*before, caught] for i in r.evidence_ids))[:MOST],
        )
    return None


def spoken_time(caught: datetime, signal: datetime) -> str:
    day = "" if caught.date() == signal.date() else f"on {caught:%b} {caught.day} "
    return f"{day}at {iso(caught)[11:16]} UTC"


def spoken(minutes: float) -> str:
    if minutes < 1:
        return "less than a minute"
    if minutes < 90:
        return f"{round(minutes)} minute{'' if round(minutes) == 1 else 's'}"
    hours = minutes / 60
    return f"{hours:.0f} hours" if hours < 36 else f"{hours / 24:.0f} days"

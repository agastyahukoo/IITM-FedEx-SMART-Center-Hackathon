import math
import re
import statistics
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from typing import Any

from tracer.common.levels import ERROR_LEVELS
from tracer.common.timeutil import iso, parse_ts
from tracer.domain.base import Verdict
from tracer.domain.cases import HandleView
from tracer.domain.evidence import Evidence, TimeWindow
from tracer.worker.analysis.alert_rule import AlertRule, text_of
from tracer.worker.analysis.anomaly import detect, materiality_of, seasonal
from tracer.worker.analysis.calendar import learn
from tracer.worker.analysis.calls import Call, calls_in, healed_by, in_order
from tracer.worker.analysis.lateness import compute_lateness
from tracer.worker.analysis.runs import Attempt, attempts, batch_of, histories
from tracer.worker.context import RunContext
from tracer.worker.stages.common import latest_sample, merge_lineage, policy_from
from tracer.worker.state import WorkflowState


@dataclass
class Signal:
    kind: str
    verdict: Verdict = Verdict.inconclusive
    reason: str = ""
    recovery: str = "not_applicable"
    trigger_ids: list[str] = field(default_factory=list)
    target_batch: datetime | None = None
    due_at: datetime | None = None
    verified: bool = False
    notes: list[str] = field(default_factory=list)
    disputes: list[dict[str, Any]] = field(default_factory=list)

    def decided(self) -> bool:
        return self.verdict is not Verdict.inconclusive


async def freshness(
    ctx: RunContext, state: WorkflowState, handle: HandleView, observed_at: datetime
) -> Signal:
    signal = Signal("freshness")
    found = policy_from(ctx.book, handle.display_name)
    samples = [
        s for s in ctx.book.of_type("freshness_sample") if s.values.get("asset") == handle.display_name
    ]
    if not (found and samples):
        return signal
    policy, policy_ids = found
    sample = latest_sample(samples, observed_at)
    last_batch = parse_ts(sample.values["latest_published_batch"]) if sample else None
    lateness = compute_lateness(policy, observed_at, last_batch)
    inputs = [*policy_ids, *([sample.evidence_id] if sample else [])]
    derivation = ctx.derive(
        "lateness",
        inputs,
        "expected batch from cadence, anchor and grace; compared with last published batch",
        {"policy_id": policy.policy_id, "observed_at": iso(observed_at)},
        {
            "expected_batch": iso(lateness.expected_batch) if lateness.expected_batch else None,
            "due_at": iso(lateness.due_at) if lateness.due_at else None,
            "observed_at": iso(observed_at),
            "last_published_batch": iso(last_batch) if last_batch else None,
            "batches_behind": lateness.batches_behind,
            "data_age_minutes": lateness.data_age_minutes,
            "minutes_past_deadline": lateness.minutes_past_deadline,
            "late": lateness.late,
            "excused_by_maintenance": lateness.excused_by_maintenance,
        },
    )
    state.lateness = {**derivation.result, "derivation_id": derivation.derivation_id}
    state.policy = {
        "policy_id": policy.policy_id,
        "cadence_minutes": policy.cadence_minutes,
        "grace_minutes": policy.grace_minutes,
        "evidence_ids": policy_ids,
    }
    signal.trigger_ids = inputs
    signal.target_batch = lateness.expected_batch
    signal.due_at = lateness.due_at
    if lateness.late:
        later = [s for s in samples if s.event_time and s.event_time > observed_at]
        recovered = next(
            (
                s
                for s in later
                if lateness.expected_batch
                and parse_ts(s.values["latest_published_batch"]) >= lateness.expected_batch
            ),
            None,
        )
        signal.verified = True
        if recovered:
            signal.verdict, signal.recovery = Verdict.recovered, "recovered"
            signal.reason = f"policy violation verified ({derivation.derivation_id}) and later recovered ({recovered.evidence_id})"
            signal.trigger_ids.append(recovered.evidence_id)
        else:
            signal.verdict, signal.recovery = Verdict.real, "not_recovered"
            batch = iso(lateness.expected_batch) if lateness.expected_batch else ""
            signal.reason = f"verified policy violation: {lateness.minutes_past_deadline:.0f} min past the deadline for the {batch} batch ({derivation.derivation_id})"
    elif sample is not None and lateness.expected_batch is not None:
        signal.verified = True
        signal.verdict = Verdict.false_alarm
        signal.reason = f"timely publication of the expected batch is documented ({sample.evidence_id}, {derivation.derivation_id}); the alert contradicts the delivery policy"
    else:
        signal.reason = "no freshness sample at the alert time"
    return signal


def cadence_of(batches: list[datetime]) -> timedelta | None:
    steps = [(b - a).total_seconds() for a, b in zip(batches, batches[1:], strict=False) if b > a]
    return timedelta(seconds=statistics.median(steps)) if steps else None


STARTED_WITHIN = timedelta(minutes=5)
FULL_WEEKS = 15
AGE = re.compile(r"(?i)\b(\d+(?:\.\d+)?)\s*(hours?|hrs?|h|days?|d)\b")
STALE = re.compile(
    r"(?i)\b(?:stale|staleness|freshness|overdue|delayed|late|sla|behind|old data|out of date"
    r"|(?:not|n't) (?:been )?(?:updated|refreshed|loaded|arrived)|no (?:new |recent )?(?:data|rows|updates?|loads?)"
    r"|last updated|missing (?:data|load|batch|partition))\b"
)
BASELINE_WINDOW = timedelta(days=45)


def dispute(attempt: Attempt, label: str) -> dict[str, Any]:
    what = attempt.label()
    return {
        "what": what,
        "said": f"the scheduler records of {what} for {label} disagree on how it ended: {attempt.disagreement()};"
        " no revision, supersession or authoritative mark says which one counts",
        "needed": f"the scheduler's own final state of {what} for {label}: its task history, or a revised run record",
        "evidence_ids": attempt.ids,
    }


def task_signal(name: str, label: str, runs: list[Evidence]) -> Signal:
    signal = Signal("runs")
    tried = attempts(runs)
    last, failures = tried[-1], [a for a in tried if a.state == "failed"]
    signal.disputes = [dispute(a, label) for a in tried if a.state == "conflict"]
    doubted = [a for a in tried[:-1] if a.state == "conflict"]
    signal.trigger_ids = [last.record.evidence_id]
    settled = f"; {last.basis}" if last.basis else ""

    def real(reason: str, recovery: str = "not_recovered") -> None:
        signal.verified, signal.verdict, signal.recovery = True, Verdict.real, recovery
        signal.reason = reason

    if last.state == "conflict":
        said = signal.disputes[-1]["said"]
        signal.trigger_ids = last.ids
        if failures:
            first = failures[-1].record.evidence_id
            real(
                f"run failed for {label} ({first}); whether a retry repaired it is not settled: {said}",
                "unknown",
            )
            signal.trigger_ids = [first, *last.ids]
        else:
            signal.reason = said
    elif last.state == "failed":
        real(f"required task failed for {label} ({last.record.evidence_id}{settled})")
    elif last.state == "success" and (failures or doubted):
        before = (failures or doubted)[-1]
        ids = [before.record.evidence_id] if failures else before.ids
        signal.verified, signal.verdict, signal.recovery = True, Verdict.recovered, "recovered"
        said = "run failed" if failures else "the records of an earlier attempt disagree on whether it failed"
        signal.reason = (
            f"{said} ({', '.join(ids)}) and a retry for the same batch succeeded ({last.record.evidence_id})"
        )
        signal.trigger_ids = [*ids, last.record.evidence_id]
    elif last.state == "pending" and failures:
        first = failures[-1].record.evidence_id
        real(f"run failed for {label} ({first}); a retry is still {last.status} ({last.record.evidence_id})")
        signal.trigger_ids = [first, last.record.evidence_id]
    elif last.state == "success":
        signal.verified, signal.verdict = True, Verdict.false_alarm
        signal.reason = f"the run for {label} succeeded ({last.record.evidence_id}{settled})"
    elif last.state == "pending":
        signal.reason = f"the run of {name} for {label} is still {last.status} ({last.record.evidence_id}); no success, failure or deadline breach is recorded yet"
        signal.notes.append(f"the run of {name} for {label} had not finished when the evidence was read")
    else:
        signal.reason = f"the run of {name} for {label} has status {last.status or 'none'} ({last.record.evidence_id}), which records neither success nor failure"
    return signal


def batch_runs_signal(name: str, batch: datetime | None, runs: list[Evidence]) -> Signal:
    label = f"the {iso(batch)} batch" if batch else "the latest batch"
    tasks: dict[str, list[Evidence]] = defaultdict(list)
    for run in runs:
        tasks[str(run.values.get("task") or name)].append(run)
    never = datetime.max.replace(tzinfo=UTC)
    began = {t: min((r.event_time for r in g if r.event_time), default=never) for t, g in tasks.items()}
    signals = [task_signal(t, label, tasks[t]) for t in sorted(tasks, key=lambda t: (began[t], t))]

    chosen = next((s for s in signals if s.verdict is Verdict.real), None)
    chosen = chosen or next((s for s in signals if s.disputes and not s.decided()), None)
    for wanted in (Verdict.recovered, Verdict.inconclusive):
        chosen = chosen or next((s for s in signals if s.verdict is wanted), None)
    if chosen is None:
        chosen = Signal(
            "runs",
            Verdict.false_alarm,
            signals[-1].reason,
            trigger_ids=signals[-1].trigger_ids,
            verified=True,
        )
    chosen.disputes = [d for s in signals for d in s.disputes]
    chosen.target_batch = batch
    return chosen


def runs_signal(ctx: RunContext, name: str, observed_at: datetime, batch: datetime | None = None) -> Signal:
    runs = [
        r
        for r in ctx.book.of_type("task_run")
        if name in (r.values.get("task"), r.values.get("pipeline")) and not r.values.get("backfill")
    ]
    if not runs:
        return Signal("runs", reason=f"no run history is readable for {name}")
    batches = sorted({b for r in runs if (b := batch_of(r))})
    if batch is not None:
        if batch not in batches:
            begun = [r for r in runs if r.event_time and abs(r.event_time - batch) <= STARTED_WITHIN]
            batch = next((b for r in begun if (b := batch_of(r))), batch)
        chosen = [r for r in runs if batch_of(r) == batch]
        if chosen:
            return batch_runs_signal(name, batch, chosen)
        stall = stalled(ctx, name, runs, [b for b in batches if b < batch], observed_at)
        if stall is not None:
            return stall
        return Signal(
            "runs",
            reason=f"no run of {name} is recorded for the {iso(batch)} batch named by the alert",
            target_batch=batch,
        )
    started = [b for b in batches if b <= observed_at] or batches
    if not started:
        return batch_runs_signal(name, None, runs)
    latest = started[-1]
    signal = batch_runs_signal(name, latest, [r for r in runs if batch_of(r) == latest])
    if signal.verdict is not Verdict.false_alarm:
        return signal
    stall = stalled(ctx, name, runs, batches, observed_at)
    if stall is not None:
        return stall
    finals = [tried[-1] for (b, _), tried in histories(runs).items() if b in started[:-1]]
    failed = [a for a in finals if a.state in {"failed", "conflict"}]
    if failed:
        earlier, disputed = failed[-1], failed[-1].state == "conflict"
        signal.verdict, signal.verified = Verdict.inconclusive, False
        signal.reason = (
            f"the alert names no batch; the latest batch {iso(latest)} succeeded ({signal.trigger_ids[0]}) but"
            f" {'the records of an earlier batch disagree' if disputed else 'an earlier batch failed'}"
            f" ({', '.join(earlier.ids if disputed else [earlier.record.evidence_id])})"
        )
        signal.trigger_ids += earlier.ids if disputed else [earlier.record.evidence_id]
        if disputed:
            signal.disputes.append(dispute(earlier, f"the {iso(batch_of(earlier.record) or latest)} batch"))
    return signal


def start_delay(runs: list[Evidence]) -> timedelta:
    delays = [
        (r.event_time - b).total_seconds()
        for r in runs
        if r.event_time and (b := batch_of(r)) and r.event_time > b
    ]
    return timedelta(seconds=statistics.median(delays)) if delays else timedelta(0)


def stalled(
    ctx: RunContext,
    name: str,
    runs: list[Evidence],
    batches: list[datetime],
    observed_at: datetime,
    overdue: bool = False,
) -> Signal | None:
    step = cadence_of(batches)
    if step is None or not batches:
        return None
    calendar = learn(batches, step)
    expected = calendar.next_after(batches[-1])
    grace = timedelta(minutes=0 if overdue else ctx.settings.observe.stall_grace_min)
    due = expected + start_delay(runs) + grace
    if observed_at < due:
        return None
    ids = [r.evidence_id for r in runs if batch_of(r) == batches[-1]]
    derivation = ctx.derive(
        "expected_run",
        ids,
        "cadence from the median spacing of recorded batches; next batch expected one cadence after the latest, due at its usual start time plus the grace period",
        {"resource": name, "grace_minutes": grace.total_seconds() / 60},
        {
            "cadence_minutes": step.total_seconds() / 60,
            "latest_batch": iso(batches[-1]),
            "expected_batch": iso(expected),
            "due_at": iso(due),
            "observed_at": iso(observed_at),
            "absent": True,
            **({"runs_only": calendar.described()} if calendar.described() else {}),
        },
    )
    return Signal(
        "stalled_run",
        Verdict.real,
        f"expected run for the {iso(expected)} batch is absent {int((observed_at - due).total_seconds() // 60)} min past cadence and grace ({derivation.derivation_id})",
        "not_recovered",
        [derivation.derivation_id, *ids[-1:]],
        expected,
        due,
        True,
    )


async def learn_schedule(ctx: RunContext, handle: HandleView, observed_at: datetime) -> None:
    """Reads more runs when a daily job looks late, since one week cannot show which days it skips."""
    name = handle.display_name
    batches = sorted(
        {
            b
            for r in ctx.book.of_type("task_run")
            if name in (r.values.get("task"), r.values.get("pipeline"))
            and (b := batch_of(r))
            and b <= observed_at
        }
    )
    step = cadence_of(batches)
    if step is None or step < timedelta(hours=20) or step > timedelta(hours=28):
        return
    if observed_at - batches[-1] > step and batches[-1] - batches[0] < timedelta(days=FULL_WEEKS):
        await ctx.read(
            "runs.list",
            handle,
            question=f"On which days does {name} run?",
            reason="A gap is only a missed run if the job usually runs on that day.",
            window=TimeWindow(start=ctx.data_cutoff - BASELINE_WINDOW, end=ctx.data_cutoff),
        )


def planned_gap(
    ctx: RunContext, name: str, table: str, alert: Evidence | None, at: datetime
) -> Signal | None:
    """The table is only as old as the schedule of the job that writes it makes it."""
    if alert is None or not STALE.search(text_of(alert.values)):
        return None
    runs = [
        r
        for r in ctx.book.of_type("task_run")
        if r.values.get("task") == name and not r.values.get("backfill")
    ]
    batches = sorted({b for r in runs if (b := batch_of(r)) and b <= at})
    step = cadence_of(batches)
    if step is None:
        return None
    calendar = learn(batches, step)
    expected = calendar.next_after(batches[-1])
    last = [r for r in runs if batch_of(r) == batches[-1]]
    if not calendar.described() or expected == batches[-1] + step:
        return None
    if at >= expected + start_delay(runs) or attempts(last)[-1].state != "success":
        return None
    ended = max((parse_ts(str(r.values["ended_at"])) for r in last if r.values.get("ended_at")), default=None)
    claimed = AGE.search(text_of(alert.values))
    if (
        claimed
        and ended
        and at - ended
        < 0.9 * timedelta(hours=float(claimed[1]) * (24 if claimed[2][:1].lower() == "d" else 1))
    ):
        return None
    ids = [r.evidence_id for r in runs if batch_of(r) in batches[-FULL_WEEKS:]]
    derivation = ctx.derive(
        "expected_run",
        ids,
        "the days and hours on which the job has never run, from its recorded batches; the next batch is"
        " expected on the first turn that is not one of them",
        {"resource": name, "table": table},
        {
            "cadence_minutes": step.total_seconds() / 60,
            "runs_only": calendar.described(),
            "latest_batch": iso(batches[-1]),
            "expected_batch": iso(expected),
            "observed_at": iso(at),
            "absent": False,
        },
    )
    done = last[-1].evidence_id
    return Signal(
        "schedule",
        Verdict.false_alarm,
        f"{table} is not late: {name}, which writes it, runs only {calendar.described()}. Its"
        f" {iso(batches[-1])} batch succeeded ({done}) and the next one is not due until"
        f" {iso(expected)} ({derivation.derivation_id})",
        trigger_ids=[derivation.derivation_id, done],
        target_batch=batches[-1],
        verified=True,
    )


def series_of(ctx: RunContext, asset: str) -> dict[tuple[str, str], list[Evidence]]:
    grouped: dict[tuple[str, str], list[Evidence]] = defaultdict(list)
    for sample in ctx.book.of_type("metric_sample"):
        if sample.values.get("asset") == asset and isinstance(sample.values.get("value"), int | float):
            grouped[(str(sample.values.get("metric")), str(sample.values.get("column") or ""))].append(sample)
    return grouped


def metric_anomalies(
    ctx: RunContext, state: WorkflowState, asset: str, observed_at: datetime, reported: bool = False
) -> tuple[list[tuple[str, Evidence, str]], list[str], bool]:
    config = ctx.settings.anomaly
    flagged: list[tuple[str, Evidence, str]] = []
    normal: list[str] = []
    complete = True
    for (metric, column), samples in sorted(series_of(ctx, asset).items()):
        ordered = [s for s in samples if s.event_time and s.event_time <= observed_at]
        if len(ordered) < 2:
            complete = False
            continue
        latest = ordered[-1]
        history = [float(s.values["value"]) for s in ordered[:-1]]
        observed = float(latest.values["value"])
        floor = materiality_of(metric, config.materiality)
        result = detect(
            history,
            observed,
            floor,
            config.history,
            config.min_points,
            config.z_threshold,
            reported,
            config.least_share,
        )
        weekly = seasonal([(moment_of(s), float(s.values["value"])) for s in ordered], floor)
        if weekly is not None and weekly.flagged != result.flagged:
            result = weekly
        if result.coverage_gap:
            complete = False
            state.gap(f"baseline for {metric} on {asset}: {result.coverage_gap}")
            continue
        derivation = ctx.derive(
            "metric_anomaly",
            [s.evidence_id for s in ordered[-config.history - 1 :]],
            f"modified z-score of the latest {metric} against its recent history",
            {"asset": asset, "metric": metric, "column": column, "threshold": config.z_threshold},
            {
                "flagged": result.flagged,
                "observed": float(latest.values["value"]),
                "median": result.median,
                "modified_z": result.modified_z,
                "direction": "up"
                if result.median is not None and float(latest.values["value"]) > result.median
                else "down",
                "reason": result.reason,
                "points": len(history[-config.history :]),
            },
        )
        if result.flagged:
            flagged.append((metric, latest, derivation.derivation_id))
        else:
            normal.append(derivation.derivation_id)
    return flagged, normal, complete


def moment_of(sample: Evidence) -> datetime:
    return batch_of(sample) or sample.event_time or datetime.min.replace(tzinfo=UTC)


async def longer_history(ctx: RunContext, handle: HandleView) -> None:
    await ctx.read(
        "metrics.query",
        handle,
        question=f"What is the longer history of {handle.display_name}?",
        reason="The usual window holds too few points to say what is normal.",
        window=TimeWindow(start=ctx.data_cutoff - BASELINE_WINDOW, end=ctx.data_cutoff),
    )


async def table_signal(
    ctx: RunContext,
    state: WorkflowState,
    handle: HandleView,
    observed_at: datetime,
    alert: Evidence | None = None,
) -> Signal:
    known = list(state.coverage_gaps)
    flagged, normal, complete = metric_anomalies(ctx, state, handle.display_name, observed_at, True)
    if not complete and not flagged and series_of(ctx, handle.display_name):
        await longer_history(ctx, handle)
        state.coverage_gaps = known
        flagged, normal, complete = metric_anomalies(ctx, state, handle.display_name, observed_at, True)
    if flagged:
        metric, sample, derivation = flagged[0]
        if metric == "row_count":
            for task in await writer_tasks(ctx, state, handle, observed_at):
                await read_retry_log(ctx, task, sample)
        return Signal(
            "metric_anomaly",
            Verdict.real,
            f"{metric} of {handle.display_name} departs materially from its recent history ({derivation}, {sample.evidence_id})",
            "not_recovered",
            [derivation, sample.evidence_id],
            batch_of(sample) or sample.event_time,
            sample.event_time,
            True,
        )
    writers = await writer_tasks(ctx, state, handle, observed_at)
    disputed: Signal | None = None
    for task in writers:
        signal = runs_signal(ctx, task, observed_at)
        if signal.kind == "stalled_run":
            signal.reason = (
                f"the step that writes {handle.display_name} did not start when it was due: {signal.reason}"
            )
            return signal
        if signal.verdict in {Verdict.real, Verdict.recovered}:
            signal.kind = "load_failure"
            signal.reason = f"the step that writes {handle.display_name} failed: {signal.reason}"
            return signal
        disputed = disputed or (signal if signal.disputes else None)
        if not signal.disputes and (gap := planned_gap(ctx, task, handle.display_name, alert, observed_at)):
            return gap
    if disputed is not None:
        disputed.reason = f"the step that writes {handle.display_name} may have failed: {disputed.reason}"
        return disputed
    if normal and complete:
        return Signal(
            "metric_anomaly",
            Verdict.false_alarm,
            f"every recorded metric of {handle.display_name} is within its normal range ({', '.join(normal)})",
            trigger_ids=normal,
            verified=True,
        )
    return Signal(
        "metric_anomaly",
        reason=f"no metric history or writer run verifies the alert on {handle.display_name}",
    )


async def read_retry_log(ctx: RunContext, task: str, sample: Evidence) -> None:
    """When a batch took more than one attempt, its log says whether the first had stored its rows."""
    runs = [r for r in ctx.book.where("task_run", task=task) if r.event_time and sample.event_time]
    runs = [r for r in runs if r.event_time and sample.event_time and r.event_time <= sample.event_time]
    if not runs:
        return
    last = max(b for r in runs if (b := batch_of(r)))
    handle = ctx.book.handle_by_name(task)
    if handle and len([r for r in runs if batch_of(r) == last]) > 1:
        await ctx.read(
            "logs.query", handle, question=f"What had {task} stored when its first attempt failed?"
        )


PRELIMINARY = frozenset({"preliminary", "estimate", "estimated", "partial", "provisional", "draft"})
FINAL = frozenset({"final", "corrected", "authoritative", "revised", "restated", "verified"})


def reading_of(sample: Evidence) -> tuple[object, ...]:
    return (
        sample_unit(sample),
        sample.values.get("column"),
        sample.values.get("partition"),
        batch_of(sample),
        sample.event_time,
        float(sample.values["value"]),
    )


def revision_of(sample: Evidence) -> float | None:
    value = sample.values.get("revision")
    return float(value) if isinstance(value, int | float) and not isinstance(value, bool) else None


def authority(group: list[Evidence]) -> Evidence | None:
    named = {
        str(g.values.get(k)) for g in group for k in ("sample_id", "id", "reading_id") if g.values.get(k)
    }
    superseded = {str(g.values["supersedes"]) for g in group if g.values.get("supersedes")} & named
    if superseded:
        left = [
            g
            for g in group
            if not {str(g.values.get(k)) for k in ("sample_id", "id", "reading_id")} & superseded
        ]
        if len({float(g.values["value"]) for g in left}) == 1:
            return left[0]
    revisions = [revision_of(g) for g in group]
    if all(r is not None for r in revisions):
        top = max(r for r in revisions if r is not None)
        best = [g for g, r in zip(group, revisions, strict=True) if r == top]
        if len({float(g.values["value"]) for g in best}) == 1:
            return best[0]
    status = [str(g.values.get("status") or "").lower() for g in group]
    if any(x in PRELIMINARY for x in status):
        final = [
            g
            for g, x in zip(group, status, strict=True)
            if x in FINAL or g.values.get("authoritative") is True
        ]
        if final and len({float(g.values["value"]) for g in final}) == 1:
            return final[0]
    flagged = [g for g in group if g.values.get("authoritative") is True]
    if len({float(g.values["value"]) for g in flagged}) == 1 and len(flagged) < len(group):
        return flagged[0]
    return None


def settle(samples: list[Evidence]) -> tuple[Evidence | None, list[Evidence]]:
    timed = [s for s in samples if s.event_time is not None]
    if not timed:
        return None, []
    last = max(s.event_time for s in timed if s.event_time is not None)
    group = sorted(
        {
            reading_of(s): s for s in sorted(timed, key=lambda s: s.evidence_id) if s.event_time == last
        }.values(),
        key=lambda s: (float(s.values["value"]), s.evidence_id),
    )
    if len({float(g.values["value"]) for g in group}) <= 1 and len({reading_of(g)[:4] for g in group}) <= 1:
        return group[0], group
    chosen = authority(group)
    return chosen, group


def sample_unit(sample: Evidence) -> str | None:
    unit = sample.values.get("unit") or sample.units.get("value")
    return str(unit).lower().rstrip("s") if unit else None


def threshold_signal(
    ctx: RunContext, state: WorkflowState, asset: str, observed_at: datetime, rule: AlertRule
) -> Signal:
    signal = Signal("metric_anomaly")
    batch = f" for the {iso(rule.batch)} batch" if rule.batch else ""

    def undecided(reason: str, gap: str) -> Signal:
        signal.reason = reason
        state.gap(gap)
        return signal

    if rule.unsupported is not None:
        return undecided(
            f"the alert uses a comparison that is not supported ({rule.unsupported!r}), so its rule cannot be evaluated",
            f"the alert policy for {rule.metric} on {asset}: comparison {rule.unsupported!r} is not one of above,"
            " at_least, below or at_most",
        )
    if rule.threshold is None:
        return undecided(
            f"the alert names {rule.metric} but states no readable threshold",
            f"the alert policy for {rule.metric} on {asset}: threshold",
        )
    grouped = series_of(ctx, asset)
    series = [
        s
        for (metric, column), samples in grouped.items()
        if metric == rule.metric and (rule.column is None or column == rule.column)
        for s in samples
        if s.event_time
    ]
    if not series:
        recorded = sorted({metric for metric, _ in grouped})
        listed = f"; the evidence has {', '.join(recorded)} only" if recorded else ""
        return undecided(
            f"the alert is about {rule.metric} of {asset}, and no {rule.metric} observation was found{listed}",
            f"{rule.metric} of {asset}{batch}: needed to evaluate the alert, not in the evidence",
        )
    usable = sorted(
        (s for s in series if s.event_time and s.event_time <= observed_at),
        key=lambda s: s.event_time or observed_at,
    )
    late = [s for s in series if s.event_time and s.event_time > observed_at]

    def conflicted(group: list[Evidence], label: str) -> Signal:
        values = ", ".join(f"{float(g.values['value']):g} ({g.evidence_id})" for g in group)
        signal.trigger_ids = [g.evidence_id for g in group]
        signal.notes.append(f"conflicting {rule.metric} readings for {label}: {values}")
        return undecided(
            f"the {rule.metric} observations of {asset} for {label} disagree ({values}) and no record shows which one is authoritative",
            f"an authoritative {rule.metric} reading of {asset} for {label}, or a record that revises one of {', '.join(g.evidence_id for g in group)}",
        )

    if rule.batch is not None:
        target = [s for s in usable if batch_of(s) == rule.batch]
        if not target:
            after = [s for s in late if batch_of(s) == rule.batch]
            if after:
                return undecided(
                    f"the only {rule.metric} observation of the {iso(rule.batch)} batch ({after[0].evidence_id}) was"
                    " recorded after the evidence cutoff and is not used",
                    f"{rule.metric} of {asset}{batch} recorded before the evidence cutoff",
                )
            latest = usable[-1] if usable else None
            seen = (
                f"; the latest observed batch is {iso(batch_of(latest) or latest.event_time or observed_at)} ({latest.evidence_id})"
                if latest
                else ""
            )
            return undecided(
                f"no {rule.metric} observation of {asset} for the {iso(rule.batch)} batch{seen}",
                f"{rule.metric} of {asset}{batch}",
            )
        chosen, group = settle(target)
        if chosen is None:
            return conflicted(group, f"the {iso(rule.batch)} batch")
        sample = chosen
    elif rule.window is not None:
        start = observed_at - rule.window
        inside = [s for s in usable if s.event_time and s.event_time >= start]
        if not inside:
            latest = usable[-1] if usable else None
            seen = (
                f"; the latest is from {iso(latest.event_time or observed_at)} ({latest.evidence_id})"
                if latest
                else ""
            )
            return undecided(
                f"no {rule.metric} observation of {asset} falls inside the alert's window from {iso(start)} to {iso(observed_at)}{seen}",
                f"{rule.metric} of {asset} between {iso(start)} and {iso(observed_at)}",
            )
        chosen, group = settle(inside)
        if chosen is None:
            return conflicted(group, f"the window ending {iso(observed_at)}")
        sample = chosen
        signal.notes.append(
            f"the alert's window runs from {iso(start)} to {iso(observed_at)}; the latest {rule.metric} observation inside it ({sample.evidence_id}) was used"
        )
    else:
        if not usable:
            return undecided(
                f"every {rule.metric} observation of {asset} was recorded after the evidence cutoff",
                f"{rule.metric} of {asset} recorded before the evidence cutoff",
            )
        chosen, group = settle(usable)
        if chosen is None:
            return conflicted(group, f"{iso(group[0].event_time or observed_at)}")
        sample = chosen
        times = sorted({s.event_time for s in usable if s.event_time})
        gaps = [(b - a).total_seconds() for a, b in zip(times, times[1:], strict=False) if b > a]
        cadence = timedelta(seconds=statistics.median(gaps)) if gaps else None
        if cadence and sample.event_time and observed_at - sample.event_time > 2 * cadence:
            return undecided(
                f"the latest {rule.metric} observation of {asset} ({sample.evidence_id}) is older than two"
                " sampling intervals before the alert, so it cannot settle the alert",
                f"a current {rule.metric} observation of {asset}",
            )
        signal.notes.append(
            f"the alert names no batch; the latest {rule.metric} observation before the alert ({sample.evidence_id}) was used"
        )
    unit = sample_unit(sample)
    if rule.unit and unit and unit != rule.unit.lower().rstrip("s"):
        return undecided(
            f"the alert's threshold is in {rule.unit} and the observation ({sample.evidence_id}) is in {unit}",
            f"{rule.metric} of {asset} in {rule.unit}",
        )
    observed = float(sample.values["value"])
    breached = rule.breached(observed)
    earlier = [
        float(s.values["value"])
        for s in usable
        if s.event_time and sample.event_time and s.event_time < sample.event_time
    ]
    context = earlier[-ctx.settings.anomaly.history :]
    derivation = ctx.derive(
        "metric_threshold",
        [i for i in (rule.evidence_id, sample.evidence_id) if i],
        "the alert's own rule applied to the observation of the named measure for the named batch, recorded"
        " before the evidence cutoff; recent history is context only",
        {
            "asset": asset,
            "metric": rule.metric,
            "column": rule.column,
            "comparator": rule.comparator,
            "threshold": rule.threshold,
            "batch": iso(rule.batch) if rule.batch else None,
            "basis": rule.basis,
        },
        {
            "flagged": breached,
            "observed": observed,
            "sample": sample.evidence_id,
            "sample_batch": iso(sample_batch) if (sample_batch := batch_of(sample)) else None,
            "decision": f"{observed:g} is {'' if breached else 'not '}{rule.comparison()} {rule.threshold:g}",
            "recent_median": statistics.median(context) if context else None,
            "conflicts": list(rule.conflicts),
        },
    )
    signal.notes.extend(rule.conflicts)
    proof = [derivation.derivation_id, sample.evidence_id]
    if breached:
        signal.verdict, signal.recovery, signal.verified = Verdict.real, "not_recovered", True
        signal.reason = (
            f"{rule.metric} of {asset} was {observed:g}{batch}, {rule.comparison()} the alert's threshold of"
            f" {rule.threshold:g} ({', '.join(proof)})"
        )
    else:
        signal.verdict, signal.verified = Verdict.false_alarm, True
        signal.reason = (
            f"{rule.metric} of {asset} was {observed:g}{batch}, not {rule.comparison()} the alert's threshold of"
            f" {rule.threshold:g} ({', '.join(proof)})"
        )
    signal.trigger_ids = proof
    signal.target_batch = batch_of(sample) or sample.event_time
    signal.due_at = sample.event_time
    return signal


async def writer_tasks(
    ctx: RunContext, state: WorkflowState, handle: HandleView, observed_at: datetime
) -> list[str]:
    await ctx.read("lineage.list", handle, question=f"What writes {handle.display_name}?")
    merge_lineage(ctx.book, state)
    names = sorted({e["from"] for e in state.edges if e["to"] == handle.display_name})
    tasks = [h for n in names if (h := ctx.book.handle_by_name(n)) and h.resource_type == "task"]
    await ctx.read_many(
        [
            {"capability": "runs.list", "handle": h, "question": f"Did {h.display_name} write its batch?"}
            for h in tasks
        ]
    )
    for h in tasks:
        await learn_schedule(ctx, h, observed_at)
    return [h.display_name for h in tasks]


def calls_of(ctx: RunContext, name: str) -> list[Call]:
    records = ctx.book.where("service_log", service=name)
    return in_order(c for r in records for c in calls_in(r))


def status_matches(call: Call, statuses: str) -> bool:
    if not call.status:
        return call.severity in ERROR_LEVELS
    if statuses == "non_2xx":
        return not 200 <= call.status < 300
    if statuses.endswith("xx"):
        return call.status // 100 == int(statuses[0])
    if statuses != "default":
        return str(call.status) in statuses.split(",")
    return call.status >= 500 or call.status in {408, 429}


STATUS_LABEL = {
    "default": "a throttling, timeout or server error status",
    "non_2xx": "a non-2xx status",
}


def percentile_of(values: list[float], pct: float) -> float:
    ordered = sorted(values)
    return ordered[max(0, math.ceil(pct / 100 * len(ordered)) - 1)]


def status_counts(calls: list[Call]) -> dict[str, int]:
    counts: dict[str, int] = defaultdict(int)
    for call in calls:
        counts[str(call.status) if call.status else call.severity.lower() or "unknown"] += 1
    return dict(sorted(counts.items()))


def recovery_of(calls: list[Call], bad: list[Call], needed: int, good: Callable[[Call], bool]) -> Call | None:
    if not bad:
        return None
    last_bad = bad[-1].time
    after = [c for c in calls if c.time > last_bad]
    failed = {(c.request_id, c.trace_id, c.retry_of, c.batch): c for c in bad}
    if all(healed_by(c, after, good) for c in failed.values()):
        return next(c for c in reversed(after) if good(c))
    streak = 0
    for call in after:
        streak = streak + 1 if good(call) else 0
        if streak >= needed:
            return call
    return None


def logged_errors(
    ctx: RunContext, name: str, inside: list[Call], later: list[Call], notes: list[str]
) -> Signal | None:
    """A plain log holds no requests, so an error share says nothing: one error among many notes is an error."""
    errors = [c for c in inside if c.severity in ERROR_LEVELS]
    if not errors:
        return None
    ids = list(dict.fromkeys(c.evidence_id for c in errors))
    healed = recovery_of(
        [*inside, *later],
        errors,
        ctx.settings.observe.recovery_successes,
        lambda c: c.severity not in ERROR_LEVELS | DOUBTFUL_LEVELS,
    )
    derivation = ctx.derive(
        "logged_errors",
        ids,
        "entries logged at error severity in the alert window; the log holds no status codes, so no share of"
        " failed calls can be taken",
        {"service": name},
        {"errors": len(errors), "entries": len(inside), "normal_entries_after": healed is not None},
    )
    count = f"{name} logged {len(errors)} error entr{'y' if len(errors) == 1 else 'ies'}"
    span = f"the last at {iso(errors[-1].time)}"
    if healed is not None:
        return Signal(
            "service_errors",
            Verdict.recovered,
            f"{count}, {span} ({derivation.derivation_id}), and normal entries followed ({healed.evidence_id})",
            "recovered",
            [*ids[:3], healed.evidence_id],
            verified=True,
            notes=notes,
        )
    return Signal(
        "service_errors",
        Verdict.real,
        f"{count}, {span}, and no normal work is logged after that ({derivation.derivation_id})",
        "not_recovered",
        [derivation.derivation_id, *ids[:3]],
        verified=True,
        notes=notes,
    )


DOUBTFUL_LEVELS = frozenset({"WARN", "WARNING"})


def service_calls(ctx: RunContext, name: str, rule: AlertRule, observed_at: datetime) -> Signal:
    config = ctx.settings.observe
    window = rule.window or timedelta(minutes=config.window_min)
    start = observed_at - window
    calls = calls_of(ctx, name)
    inside = [c for c in calls if start < c.time <= observed_at]
    later = [c for c in calls if c.time > observed_at]
    metric = "latency" if rule.metric == "latency" else "error_share"
    statuses = rule.statuses
    threshold = (
        rule.threshold if rule.threshold is not None else (None if metric == "latency" else config.error_rate)
    )
    notes = (
        []
        if "window" in rule.basis
        else [
            f"the alert states no evaluation window; the configured {window.total_seconds() / 60:.0f} minutes before the alert were used"
        ]
    )
    if threshold is None:
        return Signal(
            "service_" + metric,
            reason=f"the alert on {name} states no latency threshold that can be read; the latency policy is needed",
            notes=notes,
        )
    if rule.threshold is None:
        notes.append(f"the alert states no threshold; the configured {threshold:.0%} error share was used")
    if not inside:
        later_note = (
            [f"{len(later)} calls to {name} were recorded after the alert time and are outside its window"]
            if later
            else []
        )
        return Signal(
            "service_" + metric,
            reason=f"no call to {name} is recorded between {iso(start)} and {iso(observed_at)}",
            notes=notes + later_note,
        )
    plain_log = not any(c.status for c in [*inside, *later])
    if metric == "error_share" and rule.threshold is None and plain_log:
        logged = logged_errors(ctx, name, inside, later, notes[:1])
        if logged is not None:
            return logged
    window_rule = replace(rule, threshold=threshold, window=window)
    if metric == "latency":
        timed = [c for c in inside if c.latency_ms is not None]
        pct = rule.percentile or 100.0
        if not timed:
            return Signal(
                "service_latency",
                reason=f"no call to {name} in the alert window records a latency",
                notes=notes,
            )
        observed = percentile_of([c.latency_ms for c in timed if c.latency_ms is not None], pct)

        def bad_call(c: Call) -> bool:
            return c.latency_ms is not None and window_rule.breached(c.latency_ms)

        label = f"p{pct:g} latency" if rule.percentile else "maximum latency"
        result: dict[str, Any] = {"calls": len(timed), "observed_ms": observed, "threshold_ms": threshold}
        method = f"{label} of the calls recorded in the alert window, compared with the alert's threshold"
        shown = f"{label} {observed:,.0f} ms over {len(timed)} calls"
        limit = f"{threshold:,.0f} ms"
    else:
        timed = inside
        errors = [c for c in inside if status_matches(c, statuses)]
        observed = len(errors) / len(inside)

        def bad_call(c: Call) -> bool:
            return status_matches(c, statuses)

        result = {"calls": len(inside), "errors": len(errors), "ratio": round(observed, 3)}
        predicate = STATUS_LABEL.get(statuses, "status " + " or ".join(statuses.split(",")))
        method = f"share of calls in the alert window with {predicate}, or logged at error severity without a status"
        shown = f"{len(errors)} of {len(inside)} calls had {predicate} ({observed:.0%})"
        limit = f"{threshold:.0%}"
    breached = window_rule.breached(observed)
    bad = [c for c in timed if bad_call(c)]
    denied = sum(1 for c in bad if c.status in {401, 403, 407})
    ids = sorted({c.evidence_id for c in inside}, key=lambda i: int(i[1:]) if i[1:].isdigit() else 0)
    result |= {
        "breached": breached,
        "window_start": iso(start),
        "window_end": iso(observed_at),
        "status_counts": status_counts(inside),
        "access_denied": denied,
        "later_calls": len(later),
        "later_matching": sum(1 for c in later if bad_call(c)),
        "samples_complete": all(
            ctx.book.items[i].values.get("samples_complete", True) is not False for i in ids
        ),
    }
    derivation = ctx.derive(
        "latency" if metric == "latency" else "error_rate",
        ids,
        method,
        {"service": name, **window_rule.describe()},
        result,
    )
    did = derivation.derivation_id
    if later and not breached and result["later_matching"]:
        notes.append(
            f"{result['later_matching']} matching calls to {name} came after the alert time; they belong to a later window"
        )
    if not breached:
        return Signal(
            "service_" + metric,
            Verdict.false_alarm,
            f"{shown} between {iso(start)} and {iso(observed_at)}; that is not {window_rule.comparison()} the {limit} threshold ({did})",
            trigger_ids=[did],
            verified=True,
            notes=notes,
        )
    if denied:
        notes.append(
            f"{denied} of the matching calls to {name} were refused for access (401, 403 or 407), not failed by the service"
        )
    healed = recovery_of(
        [*inside, *later],
        bad,
        config.recovery_successes,
        lambda c: not bad_call(c) and not status_matches(c, "default"),
    )
    if healed is not None:
        return Signal(
            "service_" + metric,
            Verdict.recovered,
            f"{shown} between {iso(start)} and {iso(observed_at)}, {window_rule.comparison()} the {limit} threshold ({did}); the failing calls later succeeded ({healed.evidence_id})",
            "recovered",
            [did, healed.evidence_id],
            verified=True,
            notes=notes,
        )
    after = [c for c in [*inside, *later] if bad and c.time > bad[-1].time and not bad_call(c)]
    if after:
        notes.append(
            f"{len(after)} successful calls followed the last matching call, fewer than the {config.recovery_successes} in a row needed to call it recovered"
        )
    return Signal(
        "service_" + metric,
        Verdict.real,
        f"{shown} between {iso(start)} and {iso(observed_at)}, {window_rule.comparison()} the {limit} threshold, with no sustained recovery ({did})",
        "not_recovered",
        [did],
        verified=True,
        notes=notes,
    )


def quota_signal(ctx: RunContext, name: str) -> Signal:
    quotas = [q for q in ctx.book.of_type("quota_usage") if q.values.get("service") == name]
    if not quotas:
        return Signal("quota", reason=f"no quota usage for {name}")
    latest = quotas[-1]
    limit, usage = float(latest.values.get("limit") or 0), float(latest.values.get("usage") or 0)
    if limit <= 0:
        return Signal("quota", reason="quota limit not recorded")
    ratio = usage / limit
    verdict = Verdict.real if ratio >= ctx.settings.observe.quota_ratio else Verdict.false_alarm
    return Signal(
        "quota",
        verdict,
        f"usage at {ratio:.0%} of the {latest.values.get('metric')} limit ({latest.evidence_id})",
        "not_recovered" if verdict is Verdict.real else "not_applicable",
        [latest.evidence_id],
        verified=True,
    )


def health_signal(ctx: RunContext, name: str, observed_at: datetime) -> Signal:
    active = [
        e
        for e in ctx.book.of_type("provider_incident")
        if e.values.get("service") == name
        and e.event_time
        and e.event_time <= observed_at
        and (not e.values.get("ended_at") or parse_ts(e.values["ended_at"]) >= observed_at)
    ]
    if not active:
        return Signal(
            "service_health",
            reason=f"no active provider incident for {name}; an empty feed cannot rule one out",
        )
    return Signal(
        "service_health",
        Verdict.real,
        f"provider incident active at the alert time ({active[-1].evidence_id})",
        "not_recovered",
        [active[-1].evidence_id],
        verified=True,
    )


async def service_signal(
    ctx: RunContext, state: WorkflowState, handle: HandleView, observed_at: datetime, rule: AlertRule
) -> Signal:
    name = handle.display_name
    await ctx.read_many(
        [
            {"capability": "logs.query", "handle": handle, "question": f"What did calls to {name} return?"},
            {"capability": "quota.get", "handle": handle, "question": f"How close is {name} to its quota?"},
            {
                "capability": "service_health.list",
                "handle": handle,
                "question": f"Is a provider incident open for {name}?",
            },
        ]
    )
    direct = (
        service_calls(ctx, name, rule, observed_at) if rule.metric in {"latency", "error_share"} else None
    )
    if direct is not None and direct.decided():
        return direct
    candidates = [
        *(
            [service_calls(ctx, name, AlertRule("error_share"), observed_at)]
            if rule.metric in {"quota", "health"}
            else []
        ),
        quota_signal(ctx, name),
        health_signal(ctx, name, observed_at),
    ]
    for wanted in (Verdict.real, Verdict.recovered):
        for candidate in candidates:
            if candidate.verdict is wanted:
                return candidate
    if direct is not None:
        return Signal(
            "service", reason="; ".join(c.reason for c in [direct, *candidates]), notes=direct.notes
        )
    if rule.metric == "unknown":
        return Signal(
            "service",
            reason=f"the measure the alert on {name} applies cannot be read from its rule or message; the alert policy is needed to verify it",
        )
    if candidates[0].decided():
        return candidates[0]
    return Signal("service", reason="; ".join(c.reason for c in candidates))

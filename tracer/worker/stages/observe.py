from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any

import networkx as nx

from tracer.common.timeutil import iso, parse_ts
from tracer.domain.base import Verdict
from tracer.domain.cases import HandleView
from tracer.domain.evidence import Evidence
from tracer.gateway.catalog import ASSET_TYPES, CAPABILITIES
from tracer.worker.analysis.alert_rule import AlertRule, read_rule
from tracer.worker.analysis.anomaly import detect
from tracer.worker.analysis.grouping import (
    AlertInfo,
    Grouping,
    failed_executions,
    group_alerts,
    verified_partitions,
    verified_runs,
)
from tracer.worker.analysis.runs import (
    attempts_for,
    batch_of,
    confirmed_elsewhere,
    failed_records,
    histories,
    status_of,
)
from tracer.worker.analysis.severity import criticality_of
from tracer.worker.analysis.traversal import build_graph
from tracer.worker.context import RunContext
from tracer.worker.gateway_client import GatewayRefused
from tracer.worker.stages.common import first_failed_attempt, merge_lineage, task_status_for_batch
from tracer.worker.stages.signals import (
    Signal,
    dispute,
    freshness,
    learn_schedule,
    longer_history,
    metric_anomalies,
    runs_signal,
    service_signal,
    stalled,
    table_signal,
    threshold_signal,
)
from tracer.worker.state import WorkflowState

OTHER_ALERTS, OTHER_HOPS, OTHER_READS = 3, 3, 6
PROCESS_TYPES = frozenset({"task", "pipeline", "service"})


def fired_at(alert: Evidence, state: WorkflowState) -> datetime:
    said = alert.values.get("fired_at")
    return parse_ts(str(said)) if said else state.data_cutoff


async def trace_other_alerts(ctx: RunContext, state: WorkflowState, others: list[AlertInfo]) -> None:
    graph = graph_of(state)
    asset = state.alerting_asset or ""
    known = {asset} | (
        set(nx.ancestors(graph, asset) | nx.descendants(graph, asset)) if asset in graph else set()
    )
    start = sorted({a.asset for a in others} - known)[:OTHER_ALERTS]
    seen, frontier = set(start), start
    for _ in range(OTHER_HOPS):
        handles = [
            h for n in frontier if (h := ctx.book.handle_by_name(n)) and h.resource_type in ASSET_TYPES
        ]
        if not handles or not ctx.budget.can_read():
            return
        reads = [
            {
                "capability": "lineage.list",
                "handle": h,
                "question": f"What does the other alert depend on at {h.display_name}?",
                "reason": "Check whether this alert shares a failed dependency with the primary alert.",
            }
            for h in handles
        ] + [
            {"capability": "runs.list", "handle": h, "question": f"Did {h.display_name} fail too?"}
            for h in handles
            if h.resource_type == "task"
        ]
        await ctx.read_many(reads[:OTHER_READS])
        merge_lineage(ctx.book, state)
        names = {h.display_name for h in handles}
        feeds = {e["from"] for e in state.edges if e["to"] in names and e["verification"] == "verified"}
        frontier = sorted(feeds - seen - known)
        seen.update(frontier)


def relate_alerts(
    ctx: RunContext, state: WorkflowState, primary: AlertInfo, others: list[AlertInfo]
) -> Grouping:
    graph = graph_of(state)
    component = state.locations.get("first_failing_component")

    def identified(alert: AlertInfo, batch: datetime | None = None) -> AlertInfo:
        record = ctx.book.items[alert.signal_id]
        named = batch_of(record) if batch is None else batch
        placed = replace(alert, environment=str(record.values.get("environment") or state.environment))
        return replace(
            placed,
            failures=failed_executions(ctx.book, graph, placed, named),
            run_ids=verified_runs(ctx.book, placed, str(record.values.get("origin_ref") or "")),
            partitions=verified_partitions(ctx.book, placed),
        )

    main = identified(primary, state.target_batch)
    diagnosed = frozenset(f for f in main.failures if f.component == component)
    delay = timedelta(minutes=ctx.settings.grouping.propagation_delay_min.get("default", 30))
    grouping = group_alerts(
        replace(main, failures=diagnosed or main.failures),
        [identified(a) for a in others],
        graph,
        delay,
        frozenset(state.healthy_nodes),
    )
    for alert, why in grouping.separate:
        state.separate_issues.append(
            {
                "text": f"The alert on {alert.asset} is a separate issue ({why.removeprefix('not grouped: ')}); this diagnosis does not explain it.",
                "evidence_ids": [alert.signal_id],
            }
        )
    for name in state.locations.get("additional_failing_components") or []:
        run = first_failed_attempt(ctx.book, name, state.target_batch) if state.target_batch else None
        state.separate_issues.append(
            {
                "text": f"{name} also failed on its own for the same batch; this diagnosis covers {component} only, so {name} needs its own investigation.",
                "evidence_ids": [run.evidence_id] if run else [],
            }
        )
    return grouping


def alert_infos(ctx: RunContext, state: WorkflowState, records: list[Evidence]) -> list[AlertInfo]:
    infos = []
    for record in records:
        v = record.values
        resource = v.get("resource") or {}
        fired = fired_at(record, state)
        infos.append(
            AlertInfo(
                signal_id=record.evidence_id,
                source_event_id=str(v.get("source_event_id") or v.get("alert_id")),
                asset=str(resource.get("name")),
                window_start=fired,
                window_end=fired,
                evidence_ids=(record.evidence_id,),
                origin_keys=frozenset({record.origin_key}),
            )
        )
    return infos


async def explore_upstream(ctx: RunContext, state: WorkflowState, start: str) -> None:
    limits = ctx.settings.traversal
    seen = {start}
    frontier = [start]
    hops = 0
    while frontier:
        handles = []
        for name in frontier:
            handle = ctx.book.handle_by_name(name)
            if handle is None or handle.resource_type not in ASSET_TYPES:
                state.gap(f"cannot trace {name}: resource type unknown")
                continue
            handles.append(handle)
        task_reads = [
            {
                "capability": "runs.list",
                "handle": h,
                "question": f"Did {h.display_name} succeed for the affected batch?",
                "reason": "Stop a branch where the output is proven healthy for the same batch.",
            }
            for h in handles
            if h.resource_type == "task"
        ]
        await ctx.read_many(task_reads)
        for handle in handles:
            if handle.resource_type == "task" and state.target_batch:
                run = task_status_for_batch(ctx.book, handle.display_name, state.target_batch)
                if run and status_of(run) == "success" and handle.display_name not in state.healthy_nodes:
                    state.healthy_nodes.append(handle.display_name)
        open_handles = [h for h in handles if h.display_name not in state.healthy_nodes]
        await ctx.read_many(
            [
                {
                    "capability": "lineage.list",
                    "handle": h,
                    "question": f"What feeds {h.display_name}?",
                    "reason": "Walk verified dependencies upstream from the alerting asset.",
                }
                for h in open_handles
            ]
        )
        merge_lineage(ctx.book, state)
        names = {h.display_name for h in open_handles}
        candidates = sorted(
            {e["from"] for e in state.edges if e["to"] in names and e["verification"] == "verified"} - seen
        )
        hops += any(h.resource_type in PROCESS_TYPES for h in handles)
        if candidates and hops >= limits.max_hops:
            state.gap(
                f"upstream traversal stopped at {limits.max_hops} hops; unexplored: {', '.join(candidates)}"
            )
            break
        if candidates and len(seen) + len(candidates) > limits.max_nodes:
            state.gap(f"upstream traversal stopped at {limits.max_nodes} nodes")
            break
        seen.update(candidates)
        frontier = candidates


def graph_of(state: WorkflowState) -> "nx.DiGraph[str]":
    return build_graph([(e["from"], e["to"], e["verification"]) for e in state.edges])


def on_path(state: WorkflowState, names: list[str]) -> list[str]:
    graph = graph_of(state)
    asset = state.alerting_asset
    if not asset or asset not in graph:
        return names
    related = nx.ancestors(graph, asset) | nx.descendants(graph, asset) | {asset}
    connected = [n for n in names if n in related]
    return connected or names


def latest_failed_batch(ctx: RunContext, observed_at: datetime) -> datetime | None:
    window = timedelta(minutes=ctx.settings.observe.window_min)
    batches = [
        batch
        for (batch, _), tried in histories(ctx.book.of_type("task_run")).items()
        for r in failed_records(tried)
        if r.event_time and observed_at - window <= r.event_time <= observed_at + window
    ]
    return max(batches) if batches else None


async def explore_downstream(ctx: RunContext, state: WorkflowState, start: str) -> None:
    seen, frontier = {start}, [start]
    for _ in range(ctx.settings.traversal.max_hops * 2):
        handles = [
            h for n in frontier if (h := ctx.book.handle_by_name(n)) and h.resource_type in ASSET_TYPES
        ]
        await ctx.read_many(
            [
                {"capability": "lineage.list", "handle": h, "question": f"What depends on {h.display_name}?"}
                for h in handles
            ]
        )
        merge_lineage(ctx.book, state)
        names = {h.display_name for h in handles}
        frontier = sorted(
            {e["to"] for e in state.edges if e["from"] in names and e["verification"] == "verified"} - seen
        )
        tasks = [h for n in frontier if (h := ctx.book.handle_by_name(n)) and h.resource_type == "task"]
        await ctx.read_many(
            [
                {"capability": "runs.list", "handle": h, "question": f"Did {h.display_name} succeed?"}
                for h in tasks
            ]
        )
        seen.update(frontier)
        if not frontier or len(seen) > ctx.settings.traversal.max_nodes:
            break


def locate_job_not_started(ctx: RunContext, state: WorkflowState, due_at: datetime | None) -> None:
    absent = [d for d in ctx.book.derivations.values() if d.kind == "expected_run" and d.result.get("absent")]
    if state.locations.get("first_failing_component") is not None or not absent:
        return
    name = str(absent[-1].parameters["resource"])
    if not any(ctx.book.handle_by_name(name, kind) for kind in ("task", "pipeline")):
        return
    state.locations.update(
        {
            "first_failing_component": name,
            "first_failing_time": iso(due_at) if due_at else None,
            "first_failing_evidence": absent[-1].inputs[-1],
            "ordering_note": "no run failed; the job did not start when its schedule called for it",
            "additional_failing_components": [],
        }
    )


def locate_work_not_started(ctx: RunContext, state: WorkflowState, observed_at: datetime) -> None:
    graph, batch = graph_of(state), state.target_batch
    if batch is None or state.alerting_asset not in graph:
        return
    waiting: list[tuple[str, list[Evidence], list[datetime]]] = []
    for name in sorted(nx.ancestors(graph, state.alerting_asset)):
        runs = [
            r for r in ctx.book.where("task_run", task=name) if r.event_time and r.event_time <= observed_at
        ]
        batches = sorted({b for r in runs if (b := batch_of(r))})
        if batches and batches[-1] < batch:
            waiting.append((name, runs, batches))
    names = {name for name, _, _ in waiting}
    first = [w for w in waiting if not names & set(nx.ancestors(graph, w[0]))]
    first.sort(
        key=lambda w: (min(r.event_time for r in w[1] if r.event_time and batch_of(r) == w[2][-1]), w[0])
    )
    for name, runs, batches in first:
        if (missed := stalled(ctx, name, runs, batches, observed_at, overdue=True)) is not None:
            locate_job_not_started(ctx, state, missed.due_at)
            state.locations["additional_failing_components"] = [n for n, _, _ in first if n != name]
            return


async def locate_absent_input(ctx: RunContext, state: WorkflowState) -> None:
    batch = state.target_batch
    tasks = ctx.book.handles_of_type("task")
    await ctx.read_many(
        [
            {"capability": "lineage.list", "handle": h, "question": f"What feeds {h.display_name}?"}
            for h in tasks
        ]
    )
    merge_lineage(ctx.book, state)
    task_names = {h.display_name for h in tasks}
    tables = sorted({e["from"] for e in state.edges if e["to"] in task_names})
    handles = [h for n in tables if (h := ctx.book.handle_by_name(n)) and h.resource_type == "table"]
    await ctx.read_many(
        [
            {
                "capability": "data.profile.get",
                "handle": h,
                "question": f"Did {h.display_name} receive the expected batch?",
            }
            for h in handles
        ]
    )
    graph = graph_of(state)
    absent = []
    for handle in handles:
        manifests = [
            m for m in ctx.book.of_type("batch_manifest") if m.values.get("asset") == handle.display_name
        ]
        if manifests and batch and not any(batch_of(m) == batch for m in manifests):
            absent.append((handle.display_name, manifests[-1]))
    roots = [
        (n, m) for n, m in absent if not any(o in nx.ancestors(graph, n) for o, _ in absent if n in graph)
    ]
    if roots:
        name, last = sorted(roots)[0]
        state.locations.update(
            {
                "first_failing_component": name,
                "first_failing_time": iso(batch) if batch else None,
                "first_failing_evidence": last.evidence_id,
                "ordering_note": None,
                "additional_failing_components": [n for n, _ in sorted(roots)[1:]],
            }
        )


async def walk_lineage_upstream(ctx: RunContext, state: WorkflowState, start: str) -> None:
    seen, frontier = {start}, [start]
    for _ in range(ctx.settings.traversal.max_hops * 2):
        handles = [
            h for n in frontier if (h := ctx.book.handle_by_name(n)) and h.resource_type in ASSET_TYPES
        ]
        await ctx.read_many(
            [
                {"capability": "lineage.list", "handle": h, "question": f"What feeds {h.display_name}?"}
                for h in handles
            ]
        )
        merge_lineage(ctx.book, state)
        names = {h.display_name for h in handles}
        frontier = sorted(
            {e["from"] for e in state.edges if e["to"] in names and e["verification"] == "verified"} - seen
        )
        seen.update(frontier)
        if not frontier or len(seen) > ctx.settings.traversal.max_nodes:
            break


async def locate_anomalous_origin(ctx: RunContext, state: WorkflowState, observed_at: datetime) -> None:
    asset = state.alerting_asset
    if not asset:
        return
    await walk_lineage_upstream(ctx, state, asset)
    graph = graph_of(state)
    upstream = sorted(nx.ancestors(graph, asset)) if asset in graph else []
    tables = [h for n in upstream if (h := ctx.book.handle_by_name(n)) and h.resource_type == "table"]
    await ctx.read_many(
        [
            {"capability": "metrics.query", "handle": h, "question": f"Is {h.display_name} abnormal too?"}
            for h in tables
        ]
    )
    flagged: dict[str, Evidence] = {}
    checked: set[str] = set()
    for name in [asset, *(h.display_name for h in tables)]:
        gaps = list(state.coverage_gaps)
        reported = name == asset or asset in flagged
        found, normal, complete = metric_anomalies(ctx, state, name, observed_at, reported)
        handle = ctx.book.handle_by_name(name, "table")
        if not complete and not found and name != asset and handle is not None:
            state.coverage_gaps = gaps
            await longer_history(ctx, handle)
            found, normal, _ = metric_anomalies(ctx, state, name, observed_at, reported)
        if found:
            flagged[name] = found[0][1]
        if found or normal:
            checked.add(name)
    if not flagged:
        return
    origins = [n for n in flagged if not any(o in nx.ancestors(graph, n) for o in flagged if n in graph)]
    origin = sorted(origins)[0]
    sample = flagged[origin]
    writers = (
        sorted(
            p
            for p in graph.predecessors(origin)
            if (h := ctx.book.handle_by_name(p)) and h.resource_type == "task"
        )
        if origin in graph
        else []
    )
    inputs = {i for w in writers for i in graph.predecessors(w)}
    component = writers[0] if writers and inputs else origin
    if component != origin:
        use_run_that_wrote(ctx, state, component, sample)
    state.locations.update(
        {
            "first_failing_component": component,
            "first_failing_time": iso(sample.event_time) if sample.event_time else None,
            "first_failing_evidence": sample.evidence_id,
            "ordering_note": None,
            "additional_failing_components": [],
            "anomalous_asset": origin,
        }
    )


def use_run_that_wrote(ctx: RunContext, state: WorkflowState, task: str, sample: Evidence) -> None:
    """A table is measured by partition and a job runs by schedule, so their batches need not be equal."""
    done = [
        r
        for r in ctx.book.where("task_run", task=task)
        if status_of(r) == "success"
        and batch_of(r)
        and sample.event_time
        and failed_at(r) <= sample.event_time
    ]
    if done and state.target_batch not in {batch_of(r) for r in done}:
        state.target_batch = batch_of(max(done, key=failed_at))


def failed_at(run: Evidence) -> datetime:
    for name in ("ended_at", "started_at"):
        if run.values.get(name):
            return parse_ts(run.values[name])
    return run.event_time or datetime.max.replace(tzinfo=UTC)


def note_dispute(ctx: RunContext, state: WorkflowState, task: str, confirmed: bool) -> Evidence | None:
    if state.target_batch is None:
        return None
    tried = attempts_for(ctx.book, task, state.target_batch)
    for attempt in [a for a in tried if a.state == "conflict"]:
        add_dispute(state, dispute(attempt, f"the {iso(state.target_batch)} batch"))
    run = confirmed_elsewhere(ctx.book, tried) if confirmed else None
    if run is not None:
        state.locations["disputed_failure"] = run.evidence_id
    return run


def add_dispute(state: WorkflowState, found: dict[str, Any]) -> None:
    if any(d["said"] == found["said"] for d in state.disputes):
        return
    state.disputes.append(found)
    state.gap(found["said"])
    state.gap(found["needed"])


def name_failing_component(ctx: RunContext, state: WorkflowState) -> None:
    if state.target_batch is None:
        return
    graph = graph_of(state)
    failed: list[Evidence] = []
    names = on_path(state, [h.display_name for h in ctx.book.handles_of_type("task")])
    confirmed = state.verdict in {Verdict.real, Verdict.recovered}
    for handle in [h for h in ctx.book.handles_of_type("task") if h.display_name in names]:
        run = first_failed_attempt(ctx.book, handle.display_name, state.target_batch)
        if run is None:
            run = note_dispute(ctx, state, handle.display_name, confirmed)
        if run is not None:
            failed.append(run)
    roots = []
    for run in failed:
        ancestors = nx.ancestors(graph, run.values["task"]) if run.values["task"] in graph else set()
        if not any(other.values["task"] in ancestors for other in failed):
            roots.append(run)
    roots.sort(key=lambda r: (failed_at(r), r.values["task"]))
    if not roots:
        state.gap("no failed component found on the dependency path for the affected batch")
        return
    first = roots[0]
    ties = [r for r in roots if failed_at(r) == failed_at(first)]
    state.locations.update(
        {
            "first_failing_component": first.values["task"],
            "first_failing_time": iso(failed_at(first)),
            "first_failing_evidence": first.evidence_id,
            "ordering_note": "equal-time ordering between "
            + ", ".join(sorted(r.values["task"] for r in ties))
            if len(ties) > 1
            else None,
            "additional_failing_components": [r.values["task"] for r in roots[1:]],
        }
    )
    if len(roots) > 1:
        state.gap(
            "more than one independent failing component; separate causal paths may be needed: "
            + ", ".join(r.values["task"] for r in roots[1:])
        )


async def locate_without_lineage(ctx: RunContext, state: WorkflowState) -> None:
    asset, stream = state.alerting_asset, ctx.book.handles.get(state.alert_stream or "")
    if (
        not asset
        or stream is None
        or state.target_batch is None
        or any(e["to"] == asset and e["verification"] == "verified" for e in state.edges)
    ):
        return
    await ctx.read(
        "asset.list",
        stream,
        question="Which tasks exist in this scope?",
        reason=f"No recorded lineage feeds {asset}, so look for tasks that failed for the same batch.",
    )
    unseen = [
        h for h in ctx.book.handles_of_type("task") if not ctx.book.where("task_run", task=h.display_name)
    ]
    await ctx.read_many(
        [
            {"capability": "runs.list", "handle": h, "question": f"Did {h.display_name} fail for the batch?"}
            for h in unseen
        ]
    )
    batch = state.target_batch
    for name in sorted(
        {h.display_name for h in unseen if first_failed_attempt(ctx.book, h.display_name, batch)}
    ):
        await walk_lineage_upstream(ctx, state, name)
    name_failing_component(ctx, state)
    component = state.locations.get("first_failing_component")
    if component is None:
        return
    note = f"no recorded lineage connects {component} to {asset}; {component} failed for the same batch"
    state.locations["ordering_note"] = note
    state.locations["lineage_unverified"] = True
    state.gap(f"lineage from {component} to {asset} is not recorded; the link rests on the shared batch only")


def profiled_tables(ctx: RunContext, state: WorkflowState) -> list[HandleView]:
    component = state.locations.get("first_failing_component")
    names = {component} if component else set()
    names |= {e["from"] for e in state.edges if e["to"] in names}
    if state.alerting_asset:
        names.add(state.alerting_asset)
    tables = [h for h in ctx.book.handles_of_type("table") if h.display_name in names]
    return tables or ctx.book.handles_of_type("table")[:2]


async def silent_failure_check(ctx: RunContext, state: WorkflowState) -> None:
    for handle in profiled_tables(ctx, state):
        await ctx.read(
            "data.profile.get",
            handle,
            question=f"Is the profile of {handle.display_name} healthy?",
            reason="Check available profiles for missing partitions, duplicates or distribution change.",
        )
        manifests = [
            m for m in ctx.book.of_type("batch_manifest") if ctx.book.name_of(m) == handle.display_name
        ]
        series = [
            float(m.values["partitions_arrived"])
            for m in manifests
            if m.values.get("partitions_arrived") is not None
        ]
        if len(series) > 1:
            result = detect(
                series[:-1],
                series[-1],
                ctx.settings.anomaly.materiality.get("row_count", 1.0),
                ctx.settings.anomaly.history,
                ctx.settings.anomaly.min_points,
                ctx.settings.anomaly.z_threshold,
            )
            if result.coverage_gap:
                state.gap(f"silent-failure baseline for {handle.display_name}: {result.coverage_gap}")
            ctx.derive(
                "modified_z",
                [m.evidence_id for m in manifests],
                "modified z-score on partitions_arrived",
                {
                    "asset": handle.display_name,
                    "metric": "partitions_arrived",
                    "history": ctx.settings.anomaly.history,
                    "min_points": ctx.settings.anomaly.min_points,
                    "threshold": ctx.settings.anomaly.z_threshold,
                },
                {
                    "flagged": result.flagged,
                    "modified_z": result.modified_z,
                    "reason": result.reason,
                    "median": result.median,
                    "observed": series[-1],
                },
            ) if not result.coverage_gap else None


def readable(capability: str, handle: HandleView) -> bool:
    return handle.resource_type in CAPABILITIES[capability].resource_types


def alert_rule(ctx: RunContext, primary: Evidence, kind: str, observed_at: datetime) -> AlertRule:
    rule = replace(read_rule(primary.values, observed_at), evidence_id=primary.evidence_id)
    if kind in {"task", "pipeline", "service"} or rule.explicit_table_rule():
        ctx.derive(
            "alert_rule",
            [primary.evidence_id],
            "the measure, comparison, threshold, window, status predicate and batch the alert states, read from its fields first and its wording second; anything it does not state falls back to configuration and is marked as such",
            {"resource_type": kind},
            {**rule.describe(), "batch": iso(rule.batch) if rule.batch else None},
        )
    return rule


async def verify_signal(
    ctx: RunContext, state: WorkflowState, handle: HandleView, observed_at: datetime, rule: AlertRule
) -> Signal:
    kind = handle.resource_type
    if kind in {"task", "pipeline"}:
        await ctx.read("runs.list", handle, question=f"Did {state.alerting_asset} run and succeed?")
        await learn_schedule(ctx, handle, observed_at)
        return runs_signal(ctx, handle.display_name, observed_at, rule.batch)
    if kind == "service":
        return await service_signal(ctx, state, handle, observed_at, rule)
    signal = (
        await freshness(ctx, state, handle, observed_at)
        if kind in {"dashboard", "extract"}
        else Signal("none")
    )
    if signal.decided() or kind not in {"table", "dashboard", "extract"}:
        return signal
    if rule.explicit_table_rule():
        return threshold_signal(ctx, state, handle.display_name, observed_at, rule)
    alert = ctx.book.items.get(rule.evidence_id or "")
    return await table_signal(ctx, state, handle, observed_at, alert)


async def observe(ctx: RunContext, state: WorkflowState) -> WorkflowState:
    ctx.trace.stage = "observe"
    ctx.trace.emit("stage_started", question="What fired, and is it real?")
    try:
        opened = await ctx.gateway.open(state.run_id)
    except GatewayRefused as error:
        state.verdict = Verdict.inconclusive
        state.verdict_reason = f"the affected resource could not be resolved: {error}"
        state.input_source = {"mode": "none"}
        state.gap(f"no evidence could be opened for this run: {error}")
        state.next_stage = "prepare"
        return state
    state.environment = opened.environment
    state.project = opened.project
    for note in opened.coverage_notes:
        state.gap(note)
    if opened.collection:
        state.input_source = opened.collection
        ctx.trace.emit(
            "source_collected",
            question="Where does this run's evidence come from?",
            detail=opened.collection,
        )
    state.primary_alert_id = opened.primary_alert_id
    for view in opened.handles:
        ctx.book.add_handle(view)
    state.alert_stream = opened.handles[0].handle
    stream = opened.handles[0]
    alerts = await ctx.read(
        "alert.get",
        stream,
        question="Which alerts fired for this scope?",
        reason="Collect the original alert list.",
    )
    alert_records = [e for e in alerts.records if e.source_type == "alert"]
    primary = next((e for e in alert_records if e.values.get("alert_id") == state.primary_alert_id), None)
    if primary is None:
        state.verdict, state.verdict_reason = Verdict.inconclusive, "the primary alert is not readable"
        state.gap("primary alert evidence unavailable")
        state.next_stage = "prepare"
        return state
    resource = primary.values.get("resource") or {}
    state.alerting_asset = str(resource.get("name") or "an unnamed resource")
    observed_at = fired_at(primary, state)
    if not primary.values.get("fired_at"):
        state.gap("the alert carries no readable time; the end of the evidence is used in its place")
    state.stated_severity = str(primary.values.get("severity") or "") or None
    handle = ctx.book.handle_by_name(state.alerting_asset)
    if handle is None:
        state.verdict, state.verdict_reason = Verdict.inconclusive, "alerting asset has no resolvable handle"
        state.next_stage = "prepare"
        return state
    await ctx.read_many(
        [
            {
                "capability": capability,
                "handle": handle,
                "question": f"{question} {state.alerting_asset}?",
            }
            for capability, question in (
                ("asset.get", "What is, and how critical is,"),
                ("policy.get", "What delivery policy applies to"),
                ("metrics.query", "What freshness and metric samples exist for"),
            )
            if readable(capability, handle)
        ]
    )
    catalog = [e for e in ctx.book.of_type("asset_catalog") if e.values.get("name") == state.alerting_asset]
    if catalog:
        state.alerting_criticality = criticality_of(catalog[-1].values.get("criticality"))
    rule = alert_rule(ctx, primary, handle.resource_type, observed_at)
    signal = await verify_signal(ctx, state, handle, observed_at, rule)
    for note in signal.notes:
        state.gap(note)
    for found in signal.disputes:
        add_dispute(state, found)
    verdict, reason, recovery = signal.verdict, signal.reason, signal.recovery
    state.signal_kind, state.signal_verified = signal.kind, signal.verified
    if verdict is Verdict.inconclusive:
        reason = f"unverified signal: {reason or 'no verifier applies to this alert'}"
        state.gap(
            f"the alert on {state.alerting_asset} could not be verified from the evidence read; the investigation continues from lineage"
        )
    trigger_ids = [primary.evidence_id, *signal.trigger_ids]
    state.target_batch = signal.target_batch
    due_at = signal.due_at or observed_at
    state.verdict, state.verdict_reason = verdict, reason
    state.recovery_status = recovery
    state.locations.update({"alerting_asset": state.alerting_asset, "trigger_evidence_ids": trigger_ids})
    state.failure_class_provisional = "data_pipeline"
    other_alerts = alert_infos(ctx, state, alert_records)
    primary_info = AlertInfo(
        primary.evidence_id,
        str(primary.values.get("source_event_id") or primary.values.get("alert_id")),
        state.alerting_asset,
        due_at if verdict in {Verdict.real, Verdict.recovered} else observed_at,
        observed_at,
        evidence_ids=(primary.evidence_id,),
        origin_keys=frozenset({primary.origin_key}),
    )
    await explore_upstream(ctx, state, state.alerting_asset)
    if verdict is not Verdict.false_alarm:
        if handle.resource_type in {"service", "table", "pipeline"} or verdict is Verdict.inconclusive:
            await explore_downstream(ctx, state, state.alerting_asset)
        if state.target_batch is None:
            state.target_batch = latest_failed_batch(ctx, observed_at)
        name_failing_component(ctx, state)
        if state.locations.get("first_failing_component") is None and state.target_batch is not None:
            await walk_lineage_upstream(ctx, state, state.alerting_asset)
            unseen = [
                h
                for h in ctx.book.handles_of_type("task")
                if not ctx.book.where("task_run", task=h.display_name)
            ]
            await ctx.read_many(
                [
                    {
                        "capability": "runs.list",
                        "handle": h,
                        "question": f"Did {h.display_name} fail for the batch?",
                    }
                    for h in unseen
                ]
            )
            name_failing_component(ctx, state)
        if state.locations.get("first_failing_component") is None and state.target_batch is not None:
            await locate_without_lineage(ctx, state)
        if state.locations.get("first_failing_component") is None:
            if signal.kind == "stalled_run":
                await locate_absent_input(ctx, state)
                locate_job_not_started(ctx, state, signal.due_at)
            elif signal.kind == "freshness" and signal.verdict is Verdict.real:
                locate_work_not_started(ctx, state, observed_at)
            elif signal.kind == "metric_anomaly" and signal.verdict in {Verdict.real, Verdict.recovered}:
                await locate_anomalous_origin(ctx, state, observed_at)
        if (
            state.locations.get("first_failing_component") is None
            and signal.verified
            and handle.resource_type == "service"
            and verdict in {Verdict.real, Verdict.recovered}
        ):
            state.locations.update(
                {
                    "first_failing_component": state.alerting_asset,
                    "first_failing_time": iso(observed_at),
                    "first_failing_evidence": signal.trigger_ids[0]
                    if signal.trigger_ids
                    else primary.evidence_id,
                    "ordering_note": "no dependent step failed; the verified abnormal component is the service itself",
                    "additional_failing_components": [],
                }
            )
        failing = state.locations.get("first_failing_component")
        if failing and failing != state.alerting_asset and handle.resource_type == "pipeline":
            await walk_lineage_upstream(ctx, state, str(failing))
        if state.locations.get("first_failing_component") is not None:
            state.coverage_gaps = [g for g in state.coverage_gaps if not g.startswith("no failed component")]
        await silent_failure_check(ctx, state)
    others = [a for a in other_alerts if a.evidence_ids != primary_info.evidence_ids]
    await trace_other_alerts(ctx, state, others)
    grouping = relate_alerts(ctx, state, primary_info, others)
    state.alerts = [
        {
            "signal_id": primary.evidence_id,
            "source_event_id": str(primary.values.get("source_event_id") or primary.values.get("alert_id")),
            "rule": str(primary.values.get("rule") or "unnamed alert"),
            "fired_at": iso(fired_at(primary, state)),
            "grouping_reason": "primary signal",
            "evidence_ids": [primary.evidence_id],
            "grouped": True,
        }
    ]
    for member, why in grouping.group.members:
        record = ctx.book.items[member.signal_id]
        state.alerts.append(
            {
                "signal_id": member.signal_id,
                "source_event_id": member.source_event_id,
                "rule": str(record.values.get("rule") or "unnamed alert"),
                "fired_at": iso(fired_at(record, state)),
                "grouping_reason": why,
                "evidence_ids": [member.signal_id],
                "grouped": True,
            }
        )
    apart = [(a, "duplicate event id collapsed") for a in grouping.duplicates] + grouping.separate
    for alert, label in apart:
        record = ctx.book.items[alert.signal_id]
        state.alerts.append(
            {
                "signal_id": alert.signal_id,
                "source_event_id": alert.source_event_id,
                "rule": str(record.values.get("rule") or "unnamed alert"),
                "fired_at": iso(fired_at(record, state)),
                "grouping_reason": label,
                "evidence_ids": [alert.signal_id],
                "grouped": False,
            }
        )
    ctx.trace.emit(
        "check_selected",
        question="Which alerts share verified dependencies?",
        detail={
            "excluded": [
                {"id": a["signal_id"], "reason": a["grouping_reason"]}
                for a in state.alerts
                if not a["grouped"]
            ]
        },
    )
    if verdict is Verdict.false_alarm:
        state.next_stage = "recommend"
    elif (
        verdict is Verdict.inconclusive
        and state.locations.get("first_failing_component") is None
        and not state.edges
    ):
        state.next_stage = "prepare"
    else:
        state.next_stage = "investigate"
    ctx.trace.emit(
        "stage_completed",
        next_step_reason=f"Verdict {verdict.value}: {reason}",
        detail={"verdict": verdict.value},
    )
    return state

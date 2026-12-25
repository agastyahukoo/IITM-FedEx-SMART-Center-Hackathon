from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime, timedelta

import networkx as nx

from tracer.common.timeutil import iso, parse_ts
from tracer.worker.analysis.runs import batch_of, failed_records, histories
from tracer.worker.analysis.traversal import connected, share_ancestor
from tracer.worker.book import EvidenceBook

MAX_SPAN = timedelta(hours=24)


@dataclass(frozen=True, order=True)
class Execution:
    """One execution that a record shows failed. A run id or a date alone does not name it."""

    environment: str
    component: str
    batch: datetime

    def describe(self) -> str:
        return f"{self.component} for batch {iso(self.batch)}"


@dataclass(frozen=True)
class AlertInfo:
    signal_id: str
    source_event_id: str
    asset: str
    window_start: datetime
    window_end: datetime
    run_ids: frozenset[str] = frozenset()
    partitions: frozenset[str] = frozenset()
    evidence_ids: tuple[str, ...] = ()
    origin_keys: frozenset[str] = frozenset()
    environment: str = ""
    failures: frozenset[Execution] = frozenset()

    @property
    def order(self) -> tuple[datetime, str, str, str, str]:
        return (self.window_start, self.source_event_id, self.environment, self.asset, self.signal_id)

    @property
    def event(self) -> tuple[str, str, str]:
        return (self.environment, self.asset, self.source_event_id)


@dataclass
class AlertGroup:
    primary: AlertInfo
    members: list[tuple[AlertInfo, str]] = field(default_factory=list)


@dataclass
class Grouping:
    group: AlertGroup
    duplicates: list[AlertInfo] = field(default_factory=list)
    separate: list[tuple[AlertInfo, str]] = field(default_factory=list)


def namespaced(environment: str, scope: str, value: str) -> str:
    return f"{environment}/{scope}/{value}"


def windows_overlap(a: AlertInfo, b: AlertInfo, delay: timedelta) -> bool:
    return a.window_start - delay <= b.window_end and b.window_start - delay <= a.window_end


def failed_executions(
    book: EvidenceBook, graph: "nx.DiGraph[str]", alert: AlertInfo, batch: datetime | None = None
) -> frozenset[Execution]:
    """The earliest failed executions that feed the alerting asset and that had failed by the time it fired."""
    feeds = {alert.asset} | (set(nx.ancestors(graph, alert.asset)) if alert.asset in graph else set())
    failed: dict[tuple[str, datetime], str] = {}
    for (when, task), tried in histories(book.of_type("task_run")).items():
        for record in failed_records(tried):
            if task not in feeds and record.values.get("pipeline") != alert.asset:
                continue
            if batch is not None and when != batch:
                continue
            seen = parse_ts(str(record.values["ended_at"])) if record.values.get("ended_at") else None
            at = seen or record.event_time
            if at is not None and alert.window_end - MAX_SPAN <= at <= alert.window_end:
                failed[(task, when)] = str(record.values.get("environment") or alert.environment)
    return frozenset(
        Execution(environment, task, when)
        for (task, when), environment in failed.items()
        if not any(
            (up, when) in failed for up in (nx.ancestors(graph, task) if task in graph else ()) if up != task
        )
    )


def verified_runs(book: EvidenceBook, alert: AlertInfo, origin_ref: str = "") -> frozenset[str]:
    """Failed runs that the alerting asset itself took part in, named by environment and pipeline."""
    parts = origin_ref.split(":") if origin_ref.startswith("run:") else []
    found = set()
    for record in failed_records(
        [a for tried in histories(book.of_type("task_run")).values() for a in tried]
    ):
        v = record.values
        own = alert.asset in {v.get("task"), v.get("pipeline")}
        named = len(parts) == 3 and v.get("run_id") == parts[1] and v.get("task") == parts[2]
        at = record.event_time
        if (
            (own or named)
            and v.get("run_id")
            and at
            and at <= alert.window_end
            and at >= alert.window_end - MAX_SPAN
        ):
            scope = str(v.get("pipeline") or v.get("task"))
            found.add(namespaced(str(v.get("environment") or alert.environment), scope, str(v["run_id"])))
    return frozenset(found)


def verified_partitions(book: EvidenceBook, alert: AlertInfo) -> frozenset[str]:
    """Batches of the alerting asset that a record reports as late, partial or missing."""
    found = set()
    for record in book.where("batch_manifest", asset=alert.asset):
        batch = batch_of(record)
        if batch and record.values.get("status") in {"late", "partial", "missing"}:
            found.add(namespaced(alert.environment, alert.asset, iso(batch)))
    return frozenset(found)


def conflict(a: AlertInfo, b: AlertInfo) -> str | None:
    if a.environment and b.environment and a.environment != b.environment:
        return f"it fired in {b.environment}, not in {a.environment}"
    if a.failures and b.failures and not a.failures & b.failures:
        own = min(b.failures).describe()
        return f"it comes from an independent failure of {own}"
    return None


def link_reason(
    a: AlertInfo,
    b: AlertInfo,
    graph: "nx.DiGraph[str]",
    delay: timedelta,
    healthy: frozenset[str] = frozenset(),
) -> str | None:
    if conflict(a, b) is not None:
        return None
    shared = a.failures & b.failures
    if shared and windows_overlap(a, b, MAX_SPAN):
        path = " through a verified dependency path" if connected(graph, a.asset, b.asset) else ""
        return f"shares the failed execution of {min(shared).describe()}{path}"
    if not windows_overlap(a, b, delay):
        return None
    if shared_run := a.run_ids & b.run_ids:
        return f"shared verified run {min(shared_run).rsplit('/', 1)[-1]}"
    if shared_partition := a.partitions & b.partitions:
        return f"shared incomplete batch {min(shared_partition).rsplit('/', 1)[-1]} of {a.asset}"
    if a.asset == b.asset:
        return f"a second alert on {a.asset} in the same window"
    if connected(graph, a.asset, b.asset, healthy):
        return f"verified dependency path between {a.asset} and {b.asset}"
    return None


def why_apart(primary: AlertInfo, alert: AlertInfo, graph: "nx.DiGraph[str]", delay: timedelta) -> str:
    if found := conflict(primary, alert):
        return f"not grouped: {found}"
    reason = "no shared verified run, partition or dependency within the propagation window"
    if share_ancestor(graph, primary.asset, alert.asset):
        reason += "; both only read from the same upstream asset, which no record shows failed"
    return f"not grouped: {reason}"


def group_alerts(
    primary: AlertInfo,
    others: Iterable[AlertInfo],
    graph: "nx.DiGraph[str]",
    propagation_delay: timedelta,
    healthy: frozenset[str] = frozenset(),
) -> Grouping:
    """Grow the group outwards from the primary alert.

    A member joins only by a verified link, and never when it conflicts with the primary, so an alert that
    depends on two failures cannot join them. The order of `others` does not matter.
    """
    result = Grouping(AlertGroup(primary))
    seen = {primary.event}
    open_alerts: list[AlertInfo] = []
    for alert in sorted(others, key=lambda a: a.order):
        if alert.event in seen:
            result.duplicates.append(alert)
            continue
        seen.add(alert.event)
        open_alerts.append(alert)
    candidates = [
        a for a in open_alerts if conflict(primary, a) is None and windows_overlap(primary, a, MAX_SPAN)
    ]
    layer = [primary]
    while layer and candidates:
        joined = [
            (alert, reason)
            for alert in candidates
            if (
                reason := next(
                    (r for m in layer if (r := link_reason(m, alert, graph, propagation_delay, healthy))),
                    None,
                )
            )
        ]
        result.group.members += joined
        layer = [alert for alert, _ in joined]
        candidates = [a for a in candidates if a not in layer]
    grouped = {a.signal_id for a, _ in result.group.members}
    result.group.members.sort(key=lambda m: m[0].order)
    result.separate = [
        (a, why_apart(primary, a, graph, propagation_delay))
        for a in open_alerts
        if a.signal_id not in grouped
    ]
    return result

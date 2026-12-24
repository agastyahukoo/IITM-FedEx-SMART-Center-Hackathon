from dataclasses import dataclass, field
from datetime import datetime, timedelta

import networkx as nx

from tracer.worker.analysis.traversal import connected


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


@dataclass
class AlertGroup:
    primary: AlertInfo
    members: list[tuple[AlertInfo, str]] = field(default_factory=list)


def windows_overlap(a: AlertInfo, b: AlertInfo, delay: timedelta) -> bool:
    return a.window_start - delay <= b.window_end and b.window_start - delay <= a.window_end


def link_reason(a: AlertInfo, b: AlertInfo, graph: "nx.DiGraph[str]", delay: timedelta) -> str | None:
    if not windows_overlap(a, b, delay):
        return None
    shared_run = a.run_ids & b.run_ids
    if shared_run:
        return f"shared verified run {sorted(shared_run)[0]}"
    shared_partition = a.partitions & b.partitions
    if shared_partition:
        return f"shared partition {sorted(shared_partition)[0]}"
    if connected(graph, a.asset, b.asset):
        return f"verified dependency path between {a.asset} and {b.asset}"
    return None


def group_alerts(
    primary: AlertInfo, others: list[AlertInfo], graph: "nx.DiGraph[str]", propagation_delay: timedelta
) -> tuple[AlertGroup, list[AlertInfo], list[AlertInfo]]:
    group = AlertGroup(primary)
    seen = {primary.source_event_id}
    duplicates: list[AlertInfo] = []
    separate: list[AlertInfo] = []
    for alert in sorted(others, key=lambda x: (x.window_start, x.source_event_id)):
        if alert.source_event_id in seen:
            duplicates.append(alert)
            continue
        seen.add(alert.source_event_id)
        reason = link_reason(primary, alert, graph, propagation_delay)
        if reason is None:
            for member, _ in group.members:
                reason = link_reason(member, alert, graph, propagation_delay)
                if reason:
                    break
        if reason:
            group.members.append((alert, reason))
        else:
            separate.append(alert)
    return group, duplicates, separate

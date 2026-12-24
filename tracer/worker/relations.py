from collections import Counter
from datetime import datetime, timedelta
from typing import Any

import networkx as nx

from tracer.common.timeutil import iso, parse_ts
from tracer.domain.base import Severity, Verdict
from tracer.domain.evidence import Evidence
from tracer.domain.package import Dependencies, Dependency, Knowledge, PropagationStep, Statement
from tracer.domain.reasoning import ClaimStatus
from tracer.worker.analysis.runs import attempts_for, histories
from tracer.worker.analysis.severity import Factor
from tracer.worker.analysis.traversal import build_graph, downstream, upstream
from tracer.worker.book import EvidenceBook
from tracer.worker.stages.common import first_failed_attempt, task_status_for_batch
from tracer.worker.state import WorkflowState

HOPS, NODES = 10, 200
REPEATED = 2
CRITICAL_ORDER = ("critical", "standard", "noncritical")
RUN_WORDS = {
    "failed": "failed",
    "timed_out": "timed out",
    "upstream_failed": "did not run, because an earlier step failed",
    "skipped": "was skipped",
    "running": "was still running",
    "success": "succeeded",
}


def verified_graph(state: WorkflowState) -> "nx.DiGraph[str]":
    return build_graph([(e["from"], e["to"], e["verification"]) for e in state.edges])


def centre_of(state: WorkflowState) -> str | None:
    return state.locations.get("first_failing_component") or state.alerting_asset


def failed_batches(book: EvidenceBook, component: str | None) -> list[Evidence]:
    runs = [r for r in book.of_type("task_run") if r.values.get("task") == component]
    known = histories(r for r in runs if component and not r.values.get("backfill"))
    last = [tried[-1] for tried in known.values()]
    return [a.record for a in last if a.state == "failed" and a.status in {"failed", "timed_out"}]


def period(span: timedelta) -> str:
    minutes = span.total_seconds() / 60
    if minutes < 60:
        return f"{minutes:.0f} minutes"
    return f"{minutes / 60:.0f} hours" if minutes < 48 * 60 else f"{minutes / 1440:.0f} days"


def criticality_factor(state: WorkflowState, book: EvidenceBook) -> Factor:
    known = [i for i in state.impact if i.status != "healthy" and i.criticality != "unknown"]
    if known:
        top = min(known, key=lambda i: CRITICAL_ORDER.index(i.criticality))
        said = f"{top.asset} counts as {top.criticality}"
        return Factor("Criticality", said, top.criticality == "critical", True, tuple(top.evidence_ids))
    if state.alerting_criticality != "unknown":
        ids = book.ids(
            e for e in book.of_type("asset_catalog") if e.values.get("name") == state.alerting_asset
        )
        said = f"{state.alerting_asset} counts as {state.alerting_criticality}"
        return Factor("Criticality", said, state.alerting_criticality == "critical", True, tuple(ids))
    return Factor("Criticality", "no record says how critical the affected components are", recorded=False)


def dependency_factor(state: WorkflowState) -> Factor:
    centre, graph = centre_of(state), verified_graph(state)
    if centre is None or centre not in graph:
        return Factor("Affected dependencies", "no lineage is recorded for this component", recorded=False)
    reached = downstream(graph, centre, HOPS, NODES).reached
    hit = [i for i in state.impact if i.status == "confirmed_affected"]
    risk = [i for i in state.impact if i.status == "at_risk"]
    if not reached:
        return Factor("Affected dependencies", f"no recorded component reads from {centre}")
    ids = [k for e in state.edges if e["from"] in {centre, *reached} for k in e["evidence_ids"]]
    one = len(reached) == 1
    said = f"{len(reached)} component{'' if one else 's'} depend{'s' if one else ''} on {centre}"
    if hit or risk:
        parts = [f"{len(hit)} confirmed affected"] * bool(hit) + [f"{len(risk)} at risk"] * bool(risk)
        said += f". Of the reports and extracts among them, {' and '.join(parts)}"
    return Factor("Affected dependencies", said, bool(hit or risk), True, tuple(dict.fromkeys(ids)))


def business_factor(state: WorkflowState) -> Factor:
    hit = [i for i in state.impact if i.status == "confirmed_affected"]
    risk = [i for i in state.impact if i.status == "at_risk"]
    if not hit and not risk:
        said = "no report, extract or other business consumer is recorded behind this failure"
        return Factor("Business impact", said, recorded=False)
    shown = [f"{i.asset_type} {i.asset} is {'affected' if i in hit else 'at risk'}" for i in [*hit, *risk]]
    more = f" and {len(shown) - 3} more" if len(shown) > 3 else ""
    ids = tuple(dict.fromkeys(k for i in [*hit, *risk] for k in i.evidence_ids))
    return Factor("Business impact", f"{', '.join(shown[:3])}{more}", bool(hit), True, ids)


def data_factor(state: WorkflowState, book: EvidenceBook, failed: list[Evidence]) -> Factor:
    wrong = [d for d in book.derivations.values() if d.kind == "metric_anomaly" and d.result.get("flagged")]
    if wrong and state.signal_kind == "metric_anomaly":
        said = "an unusual measurement shows that wrong or incomplete data was already written"
        return Factor("Data availability", said, True, True, (wrong[0].derivation_id,))
    if failed:
        task = failed[-1].values.get("task")
        said = f"the output of {task} for batch {failed[-1].values.get('batch')} is missing"
        return Factor("Data availability", said, False, True, (failed[-1].evidence_id,))
    if state.lateness.get("late"):
        said = f"{state.alerting_asset} still shows an older batch than the one that was due"
        return Factor("Data availability", said, False, True, (str(state.lateness["derivation_id"]),))
    return Factor("Data availability", "no record shows missing or wrong data", recorded=False)


def deadline_factor(state: WorkflowState) -> Factor:
    late = state.lateness
    ids = (str(late["derivation_id"]),) if late.get("derivation_id") else ()
    if late.get("late"):
        said = f"the delivery deadline was missed by {float(late['minutes_past_deadline']):.0f} minutes"
        return Factor("Agreed deadline", said, True, True, ids)
    if late:
        return Factor("Agreed deadline", "the delivery deadline has not been missed", False, True, ids)
    due = [i for i in state.impact if i.status == "at_risk" and i.reason.startswith("next scheduled run")]
    if due:
        said = (
            f"{due[0].asset} is due next, {due[0].reason.split(' will ')[0].split('next scheduled run ')[1]}"
        )
        return Factor("Agreed deadline", said, False, True, tuple(due[0].evidence_ids))
    return Factor("Agreed deadline", "no delivery deadline is recorded", recorded=False)


def extent_factor(state: WorkflowState, book: EvidenceBook, failed: list[Evidence]) -> Factor:
    shares = [d for d in book.derivations.values() if d.kind == "error_rate" and d.result.get("ratio")]
    if shares:
        share = float(shares[-1].result["ratio"])
        said = f"{share:.0%} of the calls in the alert window failed"
        return Factor("Duration and extent", said, share >= 0.5, True, (shares[-1].derivation_id,))
    if len(failed) >= REPEATED:
        since = parse_ts(failed[0].values["batch"])
        said = f"{len(failed)} batches failed, the first for {iso(since)}"
        return Factor("Duration and extent", said, True, True, tuple(book.ids(failed)))
    began = state.locations.get("first_failing_time")
    if not began:
        return Factor("Duration and extent", "no record shows when it began", recorded=False)
    span = state.data_cutoff - parse_ts(str(began))
    said = f"one batch so far, first seen at {iso(parse_ts(str(began)))}"
    if span >= timedelta(minutes=1):
        said += f", {period(span)} before the last record that was read"
    ids = tuple(book.ids(failed)) or tuple(state.locations.get("trigger_evidence_ids", []))
    return Factor("Duration and extent", said, False, True, ids)


def severity_factors(state: WorkflowState, book: EvidenceBook) -> list[Factor]:
    failed = failed_batches(book, state.locations.get("first_failing_component"))
    return [
        criticality_factor(state, book),
        dependency_factor(state),
        business_factor(state),
        data_factor(state, book, failed),
        deadline_factor(state),
        extent_factor(state, book, failed),
    ]


def settled_severity(state: WorkflowState) -> dict[str, Any]:
    if state.severity:
        return state.severity
    if state.verdict is Verdict.false_alarm:
        return {
            "level": Severity.none.value,
            "rule": "false alarm: the records show no incident, so nothing is rated",
        }
    if state.verdict is Verdict.inconclusive:
        rule = "no incident is confirmed yet, so nothing is rated until the missing evidence is read"
        return {"level": Severity.unassessed.value, "rule": rule}
    return {"level": Severity.unassessed.value, "rule": "the run ended before the impact was read"}


class Conditions:
    def __init__(self, state: WorkflowState, book: EvidenceBook) -> None:
        self.state, self.book = state, book
        self.impact = {i.asset: i for i in state.impact}

    def kind(self, name: str) -> str:
        view = self.book.handle_by_name(name)
        if view and view.resource_type != "unknown":
            return view.resource_type
        return self.impact[name].asset_type if name in self.impact else "unknown"

    def run(self, name: str) -> Evidence | None:
        batch = self.state.target_batch
        if batch is None:
            return None
        return first_failed_attempt(self.book, name, batch) or task_status_for_batch(self.book, name, batch)

    def of(self, name: str) -> tuple[str, datetime | None, list[str]]:
        state = self.state
        at_centre = name == state.locations.get("first_failing_component")
        if (run := self.run(name)) is not None:
            status = str(run.values.get("status"))
            word = RUN_WORDS.get(status, status)
            ended = run.values.get("ended_at") or run.values.get("started_at")
            first = ", the first component to fail" if at_centre and status == "failed" else ""
            return f"{word}{first}", parse_ts(ended) if ended else run.event_time, [run.evidence_id]
        if (disputed := self.disputed(name)) is not None:
            return disputed
        if name == state.alerting_asset and state.lateness.get("late"):
            due = state.lateness.get("due_at")
            ids = [str(state.lateness["derivation_id"])]
            return "has not received the batch that was due", parse_ts(due) if due else None, ids
        if (known := self.changed_shape(name) or self.measured(name)) is not None:
            return known
        if name in state.healthy_nodes:
            ids = self.impact[name].evidence_ids if name in self.impact else []
            return "is healthy for this batch", None, ids
        if at_centre:
            began = state.locations.get("first_failing_time")
            ids = list(state.locations.get("trigger_evidence_ids", []))
            return "is the first abnormal component", parse_ts(str(began)) if began else None, ids
        if name in self.impact:
            item = self.impact[name]
            return f"is {item.status.replace('_', ' ')}: {item.reason}", None, list(item.evidence_ids)
        return self.arrived(name) or self.last_run(name) or ("has no recorded state for this batch", None, [])

    def disputed(self, name: str) -> tuple[str, datetime | None, list[str]] | None:
        tried = attempts_for(self.book, name, self.state.target_batch)
        if not tried or tried[-1].state != "conflict":
            return None
        return "has records that disagree on how its run ended", tried[-1].began, tried[-1].ids

    def last_run(self, name: str) -> tuple[str, datetime | None, list[str]] | None:
        runs = [r for r in self.book.of_type("task_run") if r.values.get("task") == name]
        if not runs:
            return None
        word = str(runs[-1].values.get("status"))
        return (
            f"{RUN_WORDS.get(word, word)} in its last recorded run",
            runs[-1].event_time,
            [runs[-1].evidence_id],
        )

    def changed_shape(self, name: str) -> tuple[str, datetime | None, list[str]] | None:
        shots = [e for e in self.book.of_type("schema_snapshot") if e.values.get("table") == name]
        if len(shots) < 2:
            return None
        old, new = (
            {c["name"]: c.get("type") for c in s.values.get("columns") or [] if c.get("name")}
            for s in shots[-2:]
        )
        words = [
            *(f"{c} removed" for c in old if c not in new),
            *(f"{c} added" for c in new if c not in old),
            *(f"{c} now {new[c]}" for c in new if c in old and new[c] != old[c]),
        ]
        if not old or not new or not words:
            return None
        more = f" and {len(words) - 4} more" if len(words) > 4 else ""
        ids = [s.evidence_id for s in shots[-2:]]
        return f"changed shape: {', '.join(words[:4])}{more}", shots[-1].event_time, ids

    def measured(self, name: str) -> tuple[str, datetime | None, list[str]] | None:
        for found in self.book.derivations.values():
            if found.kind == "metric_anomaly" and found.result.get("flagged"):
                last = max(
                    (r for i in found.inputs if (r := self.book.items.get(i)) and r.event_time),
                    key=lambda r: r.event_time or datetime.min,
                    default=None,
                )
                if last is not None and last.values.get("asset") == name:
                    said = f"shows an unusual {str(last.values.get('metric')).replace('_', ' ')} of {last.values.get('value')}"
                    return said, last.event_time, [found.derivation_id, last.evidence_id]
        return None

    def arrived(self, name: str) -> tuple[str, datetime | None, list[str]] | None:
        for row in reversed(self.book.of_type("batch_manifest")):
            batch = row.values.get("batch")
            if row.values.get("asset") != name or not batch or parse_ts(batch) != self.state.target_batch:
                continue
            got, due = row.values.get("partitions_arrived"), row.values.get("partitions_expected")
            if got is None or due is None:
                return "received data for this batch", row.event_time, [row.evidence_id]
            whole = "all" if got == due else f"{got} of"
            return f"received {whole} {due} parts of this batch", row.event_time, [row.evidence_id]
        return None


def dependencies_of(state: WorkflowState, book: EvidenceBook) -> Dependencies:
    centre, graph, conditions = centre_of(state), verified_graph(state), Conditions(state, book)
    if centre is None:
        return Dependencies(note="No component is identified, so no dependency can be followed.")
    broken = state.diagnosable()
    if centre not in graph:
        return Dependencies(
            centre=centre,
            propagation=propagation(state, conditions, [centre]) if broken else [],
            note=f"No verified dependency of {centre} is recorded.",
        )
    before = upstream(graph, centre, HOPS, NODES).reached
    after = downstream(graph, centre, HOPS, NODES).reached

    def listed(reached: dict[str, int]) -> list[Dependency]:
        found = []
        for name, hops in sorted(reached.items(), key=lambda item: (item[1], item[0])):
            condition, _, ids = conditions.of(name)
            found.append(
                Dependency(
                    component=name,
                    component_type=conditions.kind(name),
                    distance=hops,
                    condition=condition,
                    evidence_ids=ids or edge_ids(state, name),
                )
            )
        return found

    alerting, path, note = state.alerting_asset, [centre], ""
    source = changed_component(state, book)
    if source and source in graph and nx.has_path(graph, source, centre):
        path = list(map(str, nx.shortest_path(graph, source, centre)))
    if alerting and alerting != centre:
        if alerting in graph and nx.has_path(graph, centre, alerting):
            path += list(map(str, nx.shortest_path(graph, centre, alerting)))[1:]
        elif broken:
            note = f"No verified path connects {centre} to {alerting}, where the alert was raised."
    return Dependencies(
        centre=centre,
        upstream=listed(before),
        downstream=listed(after),
        propagation=propagation(state, conditions, path) if broken else [],
        note=note,
    )


def edge_ids(state: WorkflowState, name: str) -> list[str]:
    return list(
        dict.fromkeys(k for e in state.edges if name in {e["from"], e["to"]} for k in e["evidence_ids"])
    )


def changed_component(state: WorkflowState, book: EvidenceBook) -> str | None:
    begun = next((c for c in state.claims if c.relation == "initiated" and c.on_chain), None)
    records = [r for i in begun.supporting_ids if (r := book.items.get(i))] if begun else []
    return next((str(r.values["target"]) for r in records if r.values.get("target")), None)


def propagation(state: WorkflowState, conditions: Conditions, path: list[str]) -> list[PropagationStep]:
    steps = []
    begun = next((c for c in state.claims if c.relation == "initiated" and c.on_chain), None)
    if begun is not None:
        target = changed_component(state, conditions.book) or "recorded change"
        steps.append(
            PropagationStep(
                order=1,
                component=target,
                what=begun.statement.removeprefix(f"{target} "),
                time=begun.cause_time,
                evidence_ids=begun.supporting_ids,
            )
        )
    if begun is not None and len(path) > 1 and path[0] == steps[0].component != centre_of(state):
        path, first = path[1:], path[0]
    else:
        first = None
    for before, name in zip([first, *path], path, strict=False):
        what, at, ids = conditions.of(name)
        link = [k for e in state.edges if e["from"] == before and e["to"] == name for k in e["evidence_ids"]]
        if name == state.alerting_asset:
            unknown = what.startswith("has no recorded state")
            what = "raised the alert" if unknown else f"{what}, where the alert was raised"
        steps.append(
            PropagationStep(
                order=len(steps) + 1,
                component=name,
                what=what,
                time=at,
                evidence_ids=list(dict.fromkeys([*ids, *link])),
            )
        )
    return steps


def knowledge_of(state: WorkflowState, book: EvidenceBook) -> Knowledge:
    def said(status: ClaimStatus) -> list[Statement]:
        return [
            Statement(text=c.statement, evidence_ids=c.supporting_ids)
            for c in state.claims
            if c.status is status and c.statement
        ]

    advice = state.recommendation.assumptions if state.recommendation else []
    assumed = [*(a for c in state.claims for a in c.assumptions), *advice]
    if state.locations.get("ordering_note"):
        assumed.append(str(state.locations["ordering_note"]))
    missing = [*state.cause.get("missing", []), *state.coverage_gaps, *state.severity.get("missing", [])]
    return Knowledge(
        confirmed=said(ClaimStatus.established),
        inferred=said(ClaimStatus.inferred),
        assumed=list(dict.fromkeys(assumed)),
        evidence_available=dict(sorted(Counter(e.source_type for e in book.items.values()).items())),
        evidence_unavailable=list(dict.fromkeys(missing)),
    )

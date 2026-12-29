import json
import re
import tempfile
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from itertools import combinations
from pathlib import Path
from typing import Any

import networkx as nx

from tracer.common.readings import timestamp
from tracer.common.settings import Settings
from tracer.common.timeutil import iso, parse_ts
from tracer.gateway.collect import environment_of, stage
from tracer.gateway.scope import SourceScope, scope_name
from tracer.ingest.convert import convert
from tracer.worker.analysis.anomaly import detect, materiality_of
from tracer.worker.analysis.errors import read_error
from tracer.worker.analysis.lateness import DeliveryPolicy, compute_lateness
from tracer.worker.analysis.runs import authoritative

Row = dict[str, Any]
FAILED = {"failed", "failure", "error", "timed_out"}
BAD_STATUS = 500
REFUSED = {401, 403, 429}


@dataclass(frozen=True)
class Finding:
    rule: str
    asset: str
    kind: str
    at: datetime
    message: str
    extra: dict[str, Any] = field(default_factory=dict)
    about: frozenset[str] = frozenset()

    @property
    def key(self) -> str:
        return f"{self.rule}:{self.asset}"

    def alert(self, project: str, seen: datetime) -> Row:
        event = f"watch:{project}:{self.key}:{iso(self.at)}"
        return {
            "alert_id": event,
            "source_event_id": event,
            "rule": self.rule,
            "fired_at": iso(max(self.at, seen)),
            "resource": {"name": self.asset, "type": self.kind},
            "message": self.message,
            "source": "monitor",
            **self.extra,
        }


@dataclass
class Snapshot:
    files: dict[str, list[Row]]
    seen: datetime

    def rows(self, name: str) -> list[Row]:
        return self.files.get(name, [])


def when(row: Row, *names: str) -> datetime | None:
    return next((parse_ts(s) for n in names if (s := timestamp(row.get(n)))), None)


def load(folder: Path) -> Snapshot:
    files: dict[str, list[Row]] = {}
    for path in folder.iterdir():
        if path.suffix == ".json" and path.name != "manifest.json":
            data = json.loads(path.read_text())
            for key, rows in data.items() if isinstance(data, dict) else []:
                if isinstance(rows, list):
                    files[f"{path.stem}.{key}"] = [r for r in rows if isinstance(r, dict)]
        elif path.suffix == ".jsonl":
            body = path.read_text()
            whole = body.lstrip().startswith("[")
            files[path.stem] = json.loads(body) if whole else [json.loads(x) for x in body.splitlines() if x]
    seen = parse_ts(json.loads((folder / "manifest.json").read_text())["data_cutoff"])
    return Snapshot(files, seen)


def named_in(error: Any) -> frozenset[str]:
    text = str(error.get("message") or "") if isinstance(error, dict) else str(error or "")
    read = read_error(text)
    named = {*read.names, *read.tables, *read.objects}
    plain = " ".join(re.sub(r"\d+", "", text).lower().split())
    return frozenset(named or ({plain} if plain else set()))


def failed_runs(snap: Snapshot) -> list[Finding]:
    by_task: dict[str, list[Row]] = defaultdict(list)
    for run in snap.rows("pipeline_runs.runs"):
        if run.get("task") and when(run, "started_at", "ended_at") and not run.get("backfill"):
            by_task[str(run["task"])].append(run)
    found = []
    for task, runs in by_task.items():

        def place(run: Row) -> tuple[datetime, int, datetime]:
            started = when(run, "started_at", "ended_at") or snap.seen
            return when(run, "batch", "started_at") or snap.seen, int(run.get("attempt") or 1), started

        newest = max(place(r) for r in runs)

        same, _ = authoritative([r for r in runs if place(r) == newest], dict)
        same.sort(
            key=lambda r: (str(r.get("status") or "").lower() not in FAILED, json.dumps(r, sort_keys=True))
        )
        last = same[0]
        if str(last.get("status") or "").lower() in FAILED:
            at = when(last, "ended_at", "started_at") or snap.seen
            batch = timestamp(last.get("batch"))
            words = f"{task} failed" + (f" for the {batch} batch" if batch else "")
            extra = {"batch": batch} if batch else {}
            found.append(Finding("task_failed", task, "task", at, words, extra, named_in(last.get("error"))))
    return found


def late_deliveries(snap: Snapshot, now: datetime) -> list[Finding]:
    kinds = {str(a.get("name")): str(a.get("type") or "unknown") for a in snap.rows("catalog.assets")}
    windows: dict[str, list[tuple[datetime, datetime]]] = defaultdict(list)
    for row in snap.rows("policy.maintenance"):
        start, end = when(row, "start"), when(row, "end")
        if start and end:
            windows[str(row.get("asset"))].append((start, end))
    found = []
    for policy in snap.rows("policy.policies"):
        asset, cadence = str(policy.get("asset")), policy.get("cadence_minutes")
        samples = [s for s in snap.rows("freshness.samples") if s.get("asset") == asset]
        if not samples or not isinstance(cadence, int | float) or cadence <= 0:
            continue
        published = max((b for s in samples if (b := when(s, "latest_published_batch"))), default=None)
        rule = DeliveryPolicy(
            str(policy.get("policy_id")),
            int(cadence),
            int(policy.get("grace_minutes") or 0),
            str(policy.get("timezone") or "UTC"),
            str(policy.get("anchor") or "00:00"),
            tuple(windows[asset]),
        )
        late = compute_lateness(rule, now, published)
        if late.late and late.due_at and late.expected_batch:
            found.append(
                Finding(
                    "delivery_late",
                    asset,
                    kinds.get(asset, "dashboard"),
                    late.due_at,
                    f"{asset} has not published the {iso(late.expected_batch)} batch, which was due at {iso(late.due_at)}",
                    about=frozenset({iso(late.expected_batch)}),
                )
            )
    return found


def unusual_measurements(snap: Snapshot, settings: Settings) -> list[Finding]:
    series: dict[tuple[str, str, str], list[Row]] = defaultdict(list)
    for sample in snap.rows("metrics.samples"):
        if isinstance(sample.get("value"), int | float) and when(sample, "sampled_at"):
            key = (str(sample.get("asset")), str(sample.get("metric")), str(sample.get("column") or ""))
            series[key].append(sample)
    config, found = settings.anomaly, []
    for (asset, metric, column), samples in series.items():
        ordered = sorted(samples, key=lambda s: when(s, "sampled_at") or snap.seen)
        *history, last = [float(s["value"]) for s in ordered]
        result = detect(
            history,
            last,
            materiality_of(metric, config.materiality),
            config.history,
            config.min_points,
            config.z_threshold,
            least_share=config.least_share,
        )
        if result.flagged:
            at = when(ordered[-1], "sampled_at") or snap.seen
            of = f"{metric} of {column}" if column else metric
            words = f"{of} on {asset} is {last:g}, far from its usual {result.median:g}"
            found.append(Finding("unusual_measurement", asset, "table", at, words))
    return found


def failing_calls(snap: Snapshot, settings: Settings) -> list[Finding]:
    calls: dict[str, list[tuple[datetime, int]]] = defaultdict(list)
    for row in snap.rows("api_attempts"):
        at, status = when(row, "ts"), row.get("status")
        if at and isinstance(status, int):
            calls[str(row.get("service"))].append((at, status))
    found = []
    for service, made in calls.items():
        since = snap.seen - timedelta(minutes=settings.observe.window_min)
        recent = sorted(c for c in made if c[0] >= since)
        bad = [c for c in recent if c[1] >= BAD_STATUS or c[1] in REFUSED]
        tail = recent[-settings.observe.recovery_successes :]
        if len(recent) < settings.monitor.min_calls or not bad or any(c not in bad for c in tail):
            continue
        if len(bad) / len(recent) >= settings.observe.error_rate:
            codes = Counter(c[1] for c in bad).most_common(1)[0][0]
            words = (
                f"{service} error rate is {len(bad)} of its last {len(recent)} calls, mostly status {codes}"
            )
            found.append(Finding("error_rate_high", service, "service", bad[-1][0], words))
    return found


def same_cause(a: Finding, b: Finding, graph: "nx.DiGraph[str]", findings: list[Finding]) -> bool:
    if a.rule != b.rule:
        return False
    if a.rule == "task_failed":
        shared = set(graph.predecessors(a.asset)) & set(graph.predecessors(b.asset))
        return bool(shared and a.about & b.about)
    if a.rule == "delivery_late":
        above, over = nx.ancestors(graph, a.asset), nx.ancestors(graph, b.asset)
        abnormal = {f.asset for f in findings}
        return bool(above & over) and a.about == b.about and not (above | over) & abnormal
    return False


def grouped(findings: list[Finding], edges: list[Row]) -> list[list[Finding]]:
    graph: nx.DiGraph[str] = nx.DiGraph()
    graph.add_nodes_from(f.asset for f in findings)
    graph.add_edges_from((str(e.get("from")), str(e.get("to"))) for e in edges)
    linked: nx.Graph[str] = nx.Graph()
    linked.add_nodes_from(f.key for f in findings)
    below = {f.key: nx.descendants(graph, f.asset) for f in findings}
    for a in findings:
        for b in findings:
            if a is not b and (b.asset in below[a.key] or a.asset == b.asset):
                linked.add_edge(a.key, b.key)
    for a, b in combinations(findings, 2):
        if same_cause(a, b, graph, findings):
            linked.add_edge(a.key, b.key)
    by_key = {f.key: f for f in findings}
    groups = [[by_key[k] for k in part] for part in nx.connected_components(linked)]
    for group in groups:
        group.sort(key=lambda f: (sum(f.asset in below[o.key] for o in group), f.at, f.key))
    return sorted(groups, key=lambda g: (g[0].at, g[0].key))


def signature(root: Path) -> tuple[int, float]:
    stats = [p.stat() for p in root.rglob("*") if p.is_file()]
    return len(stats), max((s.st_mtime for s in stats), default=0.0)


def copied(root: Path, settings: Settings, work: Path) -> Snapshot:
    copy, bundle = work / "copy", work / "bundle"
    copy.mkdir()
    stage(root, copy, settings.live)
    convert(copy, bundle, watching=True)
    return load(bundle)


def records_end(root: Path, settings: Settings) -> datetime:
    with tempfile.TemporaryDirectory(prefix="tracer-watch-") as work:
        return copied(root, settings, Path(work)).seen


@dataclass
class Look:
    environment: str
    seen: datetime
    groups: list[list[Finding]]


def look(root: Path, settings: Settings, now: datetime, project: str | None = None) -> Look:
    with tempfile.TemporaryDirectory(prefix="tracer-watch-") as work:
        folder = Path(work)
        snap = copied(root, settings, folder)
        manifest = json.loads((folder / "bundle" / "manifest.json").read_text())
        aliases = {
            "project": settings.gateway.project_aliases,
            "environment": settings.gateway.environment_aliases,
        }
        configured = settings.live.source_environments.get(project or "")
        mounted = folder / "copy" / "manifest.json"
        recorded = json.loads(mounted.read_text()) if mounted.is_file() else {}
        scope = SourceScope(
            scope_name(project or manifest.get("project"), aliases["project"]),
            scope_name(
                environment_of(folder / "bundle", configured or recorded.get("environment")),
                aliases["environment"],
            ),
        )
        files = {}
        for name, rows in snap.files.items():
            mixed = scope.mixed_dimensions(rows, aliases)
            files[name] = [row for row in rows if scope.exclusion(row, aliases, mixed) is None]
        snap = Snapshot(files, snap.seen)

    clock = now if now - snap.seen < timedelta(hours=settings.monitor.recent_h) else snap.seen
    findings = [
        *failed_runs(snap),
        *late_deliveries(snap, clock),
        *unusual_measurements(snap, settings),
        *failing_calls(snap, settings),
    ]
    return Look(
        scope.environment or "unknown", max(snap.seen, clock), grouped(findings, snap.rows("lineage.edges"))
    )

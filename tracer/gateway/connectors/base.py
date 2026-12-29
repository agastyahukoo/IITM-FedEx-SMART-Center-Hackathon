from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, ClassVar

from pydantic import BaseModel, ConfigDict, ValidationError

from tracer.common.timeutil import iso, parse_ts, utcnow
from tracer.domain.base import SourceOutcome
from tracer.gateway.adapters.base import AdapterResult, RawRecord, ReadQuery
from tracer.gateway.connectors.client import Operation, ReadOnlyClient, Reply
from tracer.gateway.connectors.faults import (
    BudgetSpent,
    Malformed,
    SourceFault,
)
from tracer.gateway.connectors.registry import RegistryError, Source
from tracer.ingest.formats import Collected

Row = dict[str, Any]

SOURCE_TYPES: dict[str, str] = {
    "pipeline_runs.json": "task_run",
    "warehouse_jobs.json": "warehouse_job",
    "schema_snapshots.json": "schema_snapshot",
    "deployments.json": "deployment_event",
    "lineage.json": "lineage_edge",
    "catalog.json": "asset_catalog",
    "api_attempts.jsonl": "service_log",
    "history.json": "past_incident",
    "references.json": "reference",
}
FILE_OF = {kind: name for name, kind in SOURCE_TYPES.items()}
FILE_KEYS: dict[str, str] = {
    "pipeline_runs.json": "runs",
    "warehouse_jobs.json": "jobs",
    "schema_snapshots.json": "snapshots",
    "deployments.json": "deployments",
    "lineage.json": "edges",
    "catalog.json": "assets",
    "api_attempts.jsonl": "",
    "history.json": "incidents",
    "references.json": "references",
}
CAPABILITIES_OF: dict[str, tuple[str, ...]] = {
    "task_run": ("runs.list", "runs.get"),
    "warehouse_job": ("warehouse.job.get",),
    "schema_snapshot": ("warehouse.schema.get",),
    "deployment_event": ("deploy.get",),
    "lineage_edge": ("lineage.list",),
    "asset_catalog": ("asset.get", "asset.list"),
    "service_log": ("logs.query",),
    "past_incident": ("incidents.search",),
    "reference": ("incidents.search",),
    "repo_file": ("repo.file_at_revision",),
}
EVENT_TIME = {
    "task_run": "started_at",
    "warehouse_job": "created_at",
    "schema_snapshot": "captured_at",
    "deployment_event": "deployed_at",
    "lineage_edge": "observed_at",
    "service_log": "ts",
    "past_incident": "closed_at",
    "reference": "updated_at",
}
SCOPED = {"task_run", "warehouse_job", "past_incident"}
SAFE_ID = 400
UNEXPECTED = (KeyError, TypeError, ValueError, AttributeError, IndexError)


class Resources(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


@dataclass(frozen=True)
class Place:
    operation: str
    resource: str
    id: str
    url: str = ""
    revision: str | None = None


@dataclass
class Part:
    name: str
    kinds: tuple[str, ...]
    run: Callable[[], None]
    after: str = ""
    outcome: SourceOutcome = SourceOutcome.empty
    done: bool = False

    @property
    def capabilities(self) -> set[str]:
        return {c for kind in self.kinds for c in CAPABILITIES_OF[kind]}


@dataclass
class Window:
    start: datetime
    end: datetime

    def holds(self, stamp: str | None) -> bool:
        return stamp is not None and self.start <= parse_ts(stamp) <= self.end


@dataclass
class Gathering:
    records: list[RawRecord] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    seen: set[tuple[str, ...]] = field(default_factory=set)
    after_cutoff: int = 0
    repeated: int = 0
    unreadable: int = 0


def items_of(data: Any, key: str | None, operation: Operation) -> list[Row]:
    if key is not None:
        if not isinstance(data, dict):
            raise Malformed(f"{operation.name}: the answer is not an object")
        data = data.get(key, [])
    if data is None:
        return []
    if not isinstance(data, list):
        raise Malformed(f"{operation.name}: the answer holds no list")
    return [row for row in data if isinstance(row, dict)]


class Connector:
    provider: ClassVar[str]
    versions: ClassVar[tuple[str, ...]] = ("",)
    resources: ClassVar[type[Resources]] = Resources

    def __init__(self, source: Source, client: ReadOnlyClient, window: Window) -> None:
        self.source = source
        self.client = client
        self.window = window
        self.held = Gathering()
        self.closed = False
        self.faults: list[SourceOutcome] = []
        self.version = source.api_version or self.versions[0]
        self.asked: Any = check_resources(type(self), source)
        self.plan = self.parts()

    def parts(self) -> list[Part]:
        raise NotImplementedError

    @property
    def kinds(self) -> set[str]:
        return {kind for part in self.plan for kind in part.kinds}

    @property
    def capabilities(self) -> list[str]:
        return sorted({c for part in self.plan for c in part.capabilities})

    def read(self, query: ReadQuery) -> AdapterResult:
        parts = [p for p in self.plan if query.capability in p.capabilities]
        if not parts:
            return AdapterResult(
                SourceOutcome.unsupported, notes=[f"{self.source.name} does not serve {query.capability}"]
            )
        before = len(self.held.notes)
        for part in parts:
            self.perform(part)
        kinds = {k for k in self.kinds if query.capability in CAPABILITIES_OF[k]}
        records = [r for r in self.held.records if r.source_type in kinds]
        page = records[query.offset : query.offset + query.limit]
        more = query.offset + query.limit < len(records)
        return AdapterResult(
            self.combined([p.outcome for p in parts], bool(records)),
            records=page,
            notes=self.held.notes[before:],
            truncated=more or any(p.outcome is SourceOutcome.pagination_incomplete for p in parts),
            next_offset=query.offset + query.limit if more else None,
            bytes_read=self.client.spent.bytes,
        )

    @staticmethod
    def combined(outcomes: list[SourceOutcome], found: bool) -> SourceOutcome:
        clean = {SourceOutcome.ok, SourceOutcome.empty}
        poor = [o for o in outcomes if o not in clean]
        if not poor:
            return SourceOutcome.ok if found else SourceOutcome.empty
        if found:
            only = set(poor) == {SourceOutcome.pagination_incomplete}
            return SourceOutcome.pagination_incomplete if only else SourceOutcome.partial
        return poor[0]

    def perform(self, part: Part) -> None:
        if part.done:
            return
        part.done = True
        known = len(self.held.records)
        self.faults = [p.outcome for p in self.plan if p.name == part.after]
        try:
            part.run()
        except SourceFault as fault:
            self.note(f"{part.name}: {fault.reason}")
            self.faults.append(fault.outcome)
            if fault.ends_source:
                self.stop_with(fault)
        except UNEXPECTED as error:
            self.note(f"{part.name}: an answer had an unexpected layout ({type(error).__name__})")
            self.faults.append(SourceOutcome.unavailable)
        part.outcome = self.combined(self.faults, len(self.held.records) > known)

    def stop_with(self, fault: SourceFault) -> None:
        self.closed = True
        for part in self.plan:
            if not part.done:
                part.done = True
                part.outcome = fault.outcome
                self.note(f"{part.name}: not read, because the source stopped answering earlier")

    def attempt(self, what: str, action: Callable[..., None], *given: Any) -> bool:
        try:
            action(*given)
        except SourceFault as fault:
            if fault.ends_source:
                raise
            self.note(f"{what}: {fault.reason}")
            self.faults.append(fault.outcome)
            return False
        except UNEXPECTED as error:
            self.note(f"{what}: an answer had an unexpected layout ({type(error).__name__})")
            self.faults.append(SourceOutcome.unavailable)
            return False
        return True

    def note(self, text: str) -> None:
        said = f"{self.source.name}: {text}"
        if said not in self.held.notes:
            self.held.notes.append(said)

    def convert(self, place: Place, reply: Reply, fill: Callable[[Collected], Any]) -> None:
        into = Collected()
        try:
            fill(into)
        except UNEXPECTED:
            self.held.unreadable += 1
            return
        found: list[tuple[str, Row]] = [
            *(("task_run", r) for r in into.runs),
            *(("warehouse_job", r) for r in into.jobs),
            *(("deployment_event", r) for r in into.deployments),
            *(("lineage_edge", r) for r in into.edges.values()),
            *(
                ("asset_catalog", {"name": n, "type": t} | into.details.get(n, {}))
                for n, t in into.assets.items()
            ),
            *(("service_log", r) for r in into.logs),
        ]
        for kind, row in found:
            self.add(kind, row, place, reply)

    def add(self, kind: str, row: Row, place: Place, reply: Reply) -> None:
        when = row.get(EVENT_TIME.get(kind, ""))
        event = parse_ts(when) if isinstance(when, str) else None
        if kind not in {"asset_catalog", "lineage_edge", "reference"} and event is None:
            self.held.unreadable += 1
            return
        if event is not None and event > self.window.end:
            self.held.after_cutoff += 1
            return
        row = as_of(row, self.window.end) if kind in {"task_run", "warehouse_job"} else row
        if kind in SCOPED:
            row = {**row, "project": self.source.project, "environment": self.source.environment}
        elif kind == "deployment_event":
            row = {**row, "environment": self.source.environment}
        key = identity(kind, row)
        if key in self.held.seen:
            self.held.repeated += kind not in {"asset_catalog", "lineage_edge"}
            return
        if len(self.held.records) >= self.source.limits.records:
            raise BudgetSpent(f"the limit of {self.source.limits.records} records was reached")
        self.held.seen.add(key)
        self.held.records.append(
            RawRecord(
                source_type=kind,
                locator=self.locator(place, reply.observed_at),
                fields=row,
                allow=list(row),
                text_fields=[],
                origin_key=":".join(key),
                event_time=event,
                observation_time=reply.observed_at,
                revision=place.revision,
            )
        )

    def add_file(self, repo: str, path: str, revision: str, place: Place, reply: Reply) -> None:
        self.held.records.append(
            RawRecord(
                source_type="repo_file",
                locator=self.locator(place, reply.observed_at),
                fields={"repo": repo, "path": path, "revision": revision, "text": reply.text},
                allow=["repo", "path", "revision", "text"],
                text_fields=[],
                origin_key=f"repo:{repo}:{path}:{revision}",
                observation_time=reply.observed_at,
                revision=revision,
                injection_profile="code",
            )
        )

    def locator(self, place: Place, at: datetime) -> dict[str, Any]:
        return {
            "connector": self.source.name,
            "provider": self.provider,
            "operation": place.operation,
            "resource": place.resource[:SAFE_ID],
            "id": place.id[:SAFE_ID],
            **({"revision": place.revision} if place.revision else {}),
            **({"url": place.url} if place.url else {}),
            "observed_at": iso(at),
            "window": [iso(self.window.start), iso(self.window.end)],
        }

    def link(self, path: str) -> str:
        return f"{self.source.web_url or self.source.base_url}{path}"

    def finish(self) -> None:
        if self.held.after_cutoff:
            self.note(f"{self.held.after_cutoff} records are later than the alert and were left out")
        if self.held.repeated:
            self.note(f"{self.held.repeated} repeated records were kept once")
        if self.held.unreadable:
            self.note(f"{self.held.unreadable} records had no usable time or layout and were left out")

    def newest(self) -> datetime | None:
        kinds = {"task_run", "warehouse_job", "service_log", "deployment_event"}
        times = [r.event_time for r in self.held.records if r.event_time and r.source_type in kinds]
        return max(times, default=None)

    def summary(self) -> dict[str, Any]:
        newest, allowed = self.newest(), self.source.stale_after_min
        stale = bool(allowed and newest is not None and self.window.end - newest > timedelta(minutes=allowed))
        outcomes = [p.outcome for p in self.plan]
        return {
            "name": self.source.name,
            "provider": self.provider,
            "outcome": self.combined(outcomes, bool(self.held.records)).value,
            "observed_at": iso(utcnow()),
            "records": len(self.held.records),
            "requests": self.client.spent.requests,
            "retries": self.client.spent.retries,
            "newest_record_at": iso(newest) if newest else None,
            "stale": stale,
        }

    def answered(self) -> Iterator[tuple[str, SourceOutcome]]:
        for part in self.plan:
            for capability in part.capabilities:
                yield capability, part.outcome


def check_resources(kind: type[Connector], source: Source) -> Any:
    if source.api_version and source.api_version not in kind.versions:
        raise RegistryError(
            f"{source.name}: version {source.api_version!r} is not one of {', '.join(kind.versions)}"
        )
    try:
        return kind.resources.model_validate(source.resources)
    except ValidationError as error:
        said = "; ".join(f"{'.'.join(str(p) for p in e['loc'])}: {e['msg']}" for e in error.errors())
        raise RegistryError(f"{source.name}: its resources are not valid: {said}") from error


def as_of(row: Row, cutoff: datetime) -> Row:
    ended = row.get("ended_at")
    if not isinstance(ended, str) or parse_ts(ended) <= cutoff:
        return row
    state = {"state": "RUNNING"} if "state" in row else {"status": "running"}
    return {**row, "ended_at": None, "error": None, **state}


def identity(kind: str, row: Row) -> tuple[str, ...]:
    fields = {
        "task_run": ("run_id", "task", "attempt"),
        "warehouse_job": ("job_id",),
        "schema_snapshot": ("table", "captured_at"),
        "deployment_event": ("deploy_id",),
        "lineage_edge": ("from", "to"),
        "asset_catalog": ("name",),
        "service_log": ("service", "request_id", "attempt"),
        "past_incident": ("incident_id",),
        "reference": ("reference_id",),
    }[kind]
    return (kind, *(str(row.get(name)) for name in fields))


def millis(value: datetime) -> int:
    return int(value.timestamp() * 1000)

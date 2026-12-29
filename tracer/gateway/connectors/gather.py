import hashlib
import json
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import httpx

from tracer.common.logging import get_logger
from tracer.common.settings import ConnectorsConfig
from tracer.domain.base import SourceOutcome
from tracer.gateway.adapters.base import RawRecord, ReadQuery
from tracer.gateway.adapters.bundle import PROVENANCE
from tracer.gateway.connectors.airflow import Airflow
from tracer.gateway.connectors.base import (
    FILE_KEYS,
    FILE_OF,
    SOURCE_TYPES,
    Connector,
    Row,
    Window,
    check_resources,
    identity,
)
from tracer.gateway.connectors.client import Breaker, ReadOnlyClient, Session
from tracer.gateway.connectors.credentials import ACCEPTED, token_hosts
from tracer.gateway.connectors.dbt import Dbt
from tracer.gateway.connectors.google import BigQuery, CloudLogging
from tracer.gateway.connectors.registry import Registry, RegistryError, Source, load_registry
from tracer.gateway.connectors.repositories import GitHub, GitLab, RepositoryConnector
from tracer.gateway.connectors.tickets import Jira, PagerDuty, ServiceNow
from tracer.gateway.connectors.warehouses import Databricks, Snowflake
from tracer.ingest.convert import settle_jobs
from tracer.ingest.files import settle_targets
from tracer.ingest.formats import Collected

log = get_logger("gateway")

PROVIDERS: dict[str, type[Connector]] = {
    c.provider: c
    for c in (
        Airflow,
        BigQuery,
        CloudLogging,
        Databricks,
        Dbt,
        GitHub,
        GitLab,
        Jira,
        PagerDuty,
        ServiceNow,
        Snowflake,
    )
}
STREAM = {"type": "alert_scope", "name": "alert-stream"}
FILES_PER_CHANGE = 10


def checked(registry: Registry) -> Registry:
    for source in registry.sources:
        check_resources(PROVIDERS[source.provider], source)
        if not isinstance(source.credential, ACCEPTED[source.provider]):
            raise RegistryError(
                f"{source.name}: {source.provider} does not accept a {source.credential.kind} credential"
            )
    return registry


def destinations(registry: Registry) -> list[str]:
    return sorted({h for s in registry.sources if s.enabled for h in {s.host, *token_hosts(s)}})


@dataclass
class Gathered:
    records: list[RawRecord] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    sources: list[Row] = field(default_factory=list)
    capabilities: dict[str, dict[str, str]] = field(default_factory=dict)

    @property
    def rows(self) -> dict[str, list[tuple[Row, Row]]]:
        found: dict[str, list[tuple[Row, Row]]] = {}
        for record in self.records:
            if name := FILE_OF.get(record.source_type):
                found.setdefault(name, []).append((record.fields, record.locator))
        return found


class Connectors:
    def __init__(
        self,
        config: ConnectorsConfig,
        transport: httpx.BaseTransport | None = None,
        wait: Callable[[float], bool] | None = None,
    ) -> None:
        self.config = config
        self.wait = wait
        self.transport = transport
        self.registry = checked(load_registry(config.registry))
        self.breakers = {
            s.name: Breaker(config.breaker_failures, config.breaker_cool_s) for s in self.registry.sources
        }
        self.stopping = threading.Event()

    @property
    def projects(self) -> list[str]:
        return self.registry.projects()

    def serving(self, project: str, environment: str | None) -> list[Source]:
        return self.registry.serving(project, environment)

    def stop(self) -> None:
        self.stopping.set()

    def open(self, source: Source, cutoff: datetime, deadline: float) -> Connector:
        session = Session(
            min(deadline, time.monotonic() + source.limits.deadline_s), self.stopping, wait=self.wait
        )
        client = ReadOnlyClient(
            source,
            session,
            self.breakers[source.name],
            self.transport,
            self.config.proxy,
            self.config.authority,
        )
        window = Window(cutoff - timedelta(hours=source.lookback_h), cutoff)
        return PROVIDERS[source.provider](source, client, window)

    def gather(self, sources: list[Source], cutoff: datetime) -> Gathered:
        deadline = time.monotonic() + self.config.deadline_s
        held = [self.open(source, cutoff, deadline) for source in sources]
        try:
            with ThreadPoolExecutor(max_workers=max(1, min(len(held), self.config.at_once))) as pool:
                list(pool.map(self.records_of, held))
                self.settle(held)
                keepers = [c for c in held if isinstance(c, RepositoryConnector)]
                list(pool.map(lambda c: self.files_of(c, held), keepers))
        finally:
            for connector in held:
                connector.client.close()
        found = Gathered()
        for connector in held:
            self.close(connector, found)
        found.records = unique(found.records, found.notes)
        return found

    @staticmethod
    def records_of(connector: Connector) -> None:
        window, limit = connector.window, connector.source.limits.records
        for capability in connector.capabilities:
            connector.read(ReadQuery(capability, STREAM, window.start, window.end, window.end, limit))

    @staticmethod
    def settle(held: list[Connector]) -> None:
        records = [r for c in held for r in c.held.records]
        into = Collected()
        into.runs = [r.fields for r in records if r.source_type == "task_run"]
        into.jobs = [r.fields for r in records if r.source_type == "warehouse_job"]
        into.deployments = [r.fields for r in records if r.source_type == "deployment_event"]
        settle_jobs(into)
        settle_targets(into)

    @staticmethod
    def files_of(keeper: RepositoryConnector, held: list[Connector]) -> None:
        for connector in held:
            for record in list(connector.held.records):
                row = record.fields
                if record.source_type == "deployment_event" and row.get("repo"):
                    for path in (row.get("files") or [])[:FILES_PER_CHANGE]:
                        for revision in (row.get("revision"), row.get("previous_revision")):
                            if revision and not keeper.closed:
                                keeper.fetch(str(row["repo"]), str(path), str(revision))
                elif record.source_type == "task_run" and row.get("status") == "failed":
                    told = row.get("code_file") or {}
                    if told and row.get("code_revision") and not keeper.closed:
                        keeper.fetch(str(told["repo"]), str(told["path"]), str(row["code_revision"]))

    @staticmethod
    def close(connector: Connector, found: Gathered) -> None:
        connector.finish()
        summary = connector.summary()
        if summary["stale"]:
            connector.note(
                f"its newest record is from {summary['newest_record_at']}, older than the allowed"
                f" {connector.source.stale_after_min} minutes"
            )
        found.records += connector.held.records
        found.notes += connector.held.notes
        found.sources.append(summary)
        for capability, outcome in connector.answered():
            of = found.capabilities.setdefault(capability, {})
            of[connector.source.name] = worst(of.get(connector.source.name), outcome.value)
        if summary["stale"]:
            for capability in ("runs.list", "logs.query", "warehouse.job.get"):
                of = found.capabilities.get(capability, {})
                if of.get(connector.source.name) in {"ok", "empty"}:
                    of[connector.source.name] = SourceOutcome.partial.value
        log.info("source_read", **{k: v for k, v in summary.items() if k != "observed_at"})


def worst(one: str | None, other: str) -> str:
    order = ["empty", "ok", "pagination_incomplete", "partial", "unavailable", "timeout", "denied"]
    return other if one is None or order.index(other) > order.index(one) else one


def unique(records: list[RawRecord], notes: list[str]) -> list[RawRecord]:
    kept: dict[tuple[str, ...], RawRecord] = {}
    merged = 0
    for record in records:
        key = (
            ("repo_file", record.origin_key)
            if record.source_type == "repo_file"
            else identity(record.source_type, record.fields)
        )
        first = kept.setdefault(key, record)
        if first is not record:
            merged += record.source_type not in {"asset_catalog", "lineage_edge"}
            if record.source_type == "asset_catalog":
                first.fields = {**record.fields, **{k: v for k, v in first.fields.items() if v}}
    if merged:
        notes.append(f"{merged} records were served by two sources and kept once")
    return list(kept.values())


def native_rows(path: Path) -> list[Any]:
    key = FILE_KEYS[path.name]
    text = path.read_text(encoding="utf-8")
    if not key:
        return [json.loads(line) for line in text.splitlines() if line.strip()]
    data = json.loads(text)
    rows = data.get(key) if isinstance(data, dict) else data
    if not isinstance(rows, list):
        raise ValueError(f"{path.name} holds no {key}")
    return rows


def write_rows(path: Path, rows: list[Any]) -> None:
    key = FILE_KEYS[path.name]
    if key:
        path.write_text(json.dumps({key: rows}, indent=1, default=str) + "\n", newline="\n")
    else:
        path.write_text("".join(json.dumps(row, default=str) + "\n" for row in rows), newline="\n")


def place_rows(staging: Path, found: Gathered) -> None:
    for name, pairs in found.rows.items():
        path = staging / name
        kind = SOURCE_TYPES[name]
        mounted: list[Any] = []
        if path.is_file():
            try:
                mounted = native_rows(path)
            except (ValueError, UnicodeDecodeError):
                found.notes.append(f"{name} in the project folder is not readable, so it was not used")
        served = {identity(kind, row) for row, _ in pairs}
        kept = [r for r in mounted if not (isinstance(r, dict) and identity(kind, r) in served)]
        if len(kept) < len(mounted):
            found.notes.append(
                f"{name}: {len(mounted) - len(kept)} records of the project folder were also served by a"
                " connected source, and the connected copy was kept"
            )
        write_rows(path, [*kept, *(row for row, _ in pairs)])


def attach(building: Path, found: Gathered) -> str:
    files: dict[str, dict[str, Row]] = {}
    for name, pairs in found.rows.items():
        kind = SOURCE_TYPES[name]
        places = {identity(kind, row): place for row, place in pairs}
        path = building / name
        rows = native_rows(path) if path.is_file() else []
        held = {
            str(n): places[key]
            for n, row in enumerate(rows)
            if isinstance(row, dict) and (key := identity(kind, row)) in places
        }
        if len(held) < len(places):
            found.notes.append(f"{name}: {len(places) - len(held)} connected records could not be placed")
        files[name] = held
    repo: dict[str, Row] = {}
    for record in found.records:
        if record.source_type != "repo_file":
            continue
        row = record.fields
        relative = f"repo/{row['repo']}/{row['revision']}/{row['path']}"
        target = building / relative
        if building.resolve() not in target.resolve().parents:
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(str(row["text"]), newline="\n")
        repo[relative] = record.locator
    body = {"files": files, "repo": repo, "capabilities": found.capabilities}
    text = json.dumps(body, indent=1, sort_keys=True) + "\n"
    (building / PROVENANCE).write_text(text, newline="\n")
    return hashlib.sha256(text.encode()).hexdigest()

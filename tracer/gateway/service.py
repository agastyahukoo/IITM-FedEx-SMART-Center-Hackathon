import asyncio
import contextlib
import json
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from pydantic import ValidationError
from sqlalchemy import Engine, text
from sqlalchemy.exc import SQLAlchemyError

from tracer.common.canonical import canonical_hash, canonical_json
from tracer.common.ids import new_handle
from tracer.common.logging import get_logger
from tracer.common.recent import Recent
from tracer.common.settings import Settings
from tracer.common.timeutil import parse_ts, utcnow
from tracer.db.access import intake_key, intake_scope
from tracer.db.health import memory_mb, schema_problem
from tracer.domain.base import SourceOutcome
from tracer.domain.cases import HandleView
from tracer.domain.evidence import (
    Evidence,
    GatewayRequest,
    GatewayResponse,
    ReadCost,
    SourceStatus,
    TimeWindow,
)
from tracer.gateway.adapters.base import AdapterResult, RawRecord, ReadQuery, SourceAdapter
from tracer.gateway.adapters.bundle import BundleAdapter, BundleError, load_mappings, scan_bundles
from tracer.gateway.collect import CollectionError, collect, collection_of, projects, source_for
from tracer.gateway.connectors.gather import Connectors
from tracer.gateway.connectors.registry import RegistryError
from tracer.gateway.evidence_writer import EvidenceWriter
from tracer.gateway.models import OpenResponse
from tracer.gateway.sanitise.aliases import AliasStore, DbAliasStore
from tracer.gateway.sanitise.pipeline import Sanitiser
from tracer.gateway.scope import HandleScope, PolicyDenied, RunScope, SourceScope, check_scope
from tracer.gateway.snapshot import Snapshots, bundle_handle_of
from tracer.gateway.watch import Finding, look, records_end, signature
from tracer.ingest.convert import IngestError

log = get_logger("gateway")
ANSWERS_KEPT = 20000
ADAPTERS_KEPT = 32
PREPARED_AT_ONCE = 64
PREPARED_FOR_S = 120.0
PAGES_KEPT = 8
AdapterFactory = Callable[[str], SourceAdapter]


def answer_key(request: GatewayRequest, run: RunScope, identity: dict[str, Any], window: TimeWindow) -> str:
    return canonical_hash(
        {
            "i": request.incident_id,
            "s": [run.bundle_handle, run.snapshot, identity.get("source_scope")],
            "c": request.capability,
            "h": request.resource_handle,
            "w": [window.start.isoformat(), window.end.isoformat()],
            "r": request.known_revision,
            "p": request.parameters,
            "t": request.page_token,
            "l": request.limit,
            "cut": run.data_cutoff.isoformat(),
        }
    )


def same_question(one: GatewayRequest, other: GatewayRequest) -> bool:
    return one.model_copy(update={"attempt_id": ""}) == other.model_copy(update={"attempt_id": ""})


@dataclass
class Prepared:
    request: GatewayRequest
    started: float
    work: "asyncio.Task[Fetched]"


@dataclass
class Fetched:
    result: AdapterResult
    attempts: int
    seconds: float


class GatewayService:
    def __init__(
        self,
        settings: Settings,
        engine: Engine,
        adapter_factory: AdapterFactory | None = None,
        aliases: AliasStore | None = None,
        clock: Callable[[], datetime] = utcnow,
        connectors: Connectors | None = None,
    ) -> None:
        self.settings = settings
        self.engine = engine
        self.clock = clock
        self.mappings = load_mappings(settings.bundles.mappings_dir)
        self.adapter_factory = adapter_factory or self.bundle_adapter
        self.writer = EvidenceWriter(engine)
        self.sanitiser = Sanitiser(aliases or DbAliasStore(engine), settings.gateway.max_record_bytes)
        self.cache: Recent[str, GatewayResponse] = Recent(ANSWERS_KEPT, lambda r: 1 + len(r.records))
        self.adapters: Recent[str, tuple[str, SourceAdapter]] = Recent(ADAPTERS_KEPT)
        self.snapshots = Snapshots()
        self.read_projects: dict[str, tuple[int, float] | None] = {}
        self.slots = asyncio.Semaphore(settings.budget.in_flight)
        self.connectors = connectors or Connectors(settings.connectors)
        self.opening: dict[str, threading.Lock] = {}
        self.ready: dict[str, Prepared] = {}
        self.outstanding: dict[str, int] = {}
        self.reserving = asyncio.Lock()

    def bundle_path(self, bundle_handle: str) -> Path | None:
        with self.engine.begin() as connection:
            path = connection.execute(
                text("select path from bundles where bundle_handle = :h"), {"h": bundle_handle}
            ).scalar_one_or_none()
        return Path(path) if path else None

    def scope_aliases(self) -> dict[str, dict[str, str]]:
        return {
            "project": self.settings.gateway.project_aliases,
            "environment": self.settings.gateway.environment_aliases,
        }

    def bundle_adapter(self, bundle_handle: str) -> SourceAdapter:
        path = self.bundle_path(bundle_handle)
        if path is None:
            raise BundleError("unknown bundle")
        return BundleAdapter(
            path,
            self.mappings,
            self.settings.gateway.max_record_bytes,
            self.scope_aliases(),
            collected=path.parent == self.settings.live.snapshots,
        )

    def adapter_for(self, bundle_handle: str, snapshot: str = "") -> SourceAdapter:
        held = self.adapters.get(bundle_handle)
        if held is not None and held[0] == snapshot:
            return held[1]
        adapter = self.adapter_factory(bundle_handle)
        self.adapters.put(bundle_handle, (snapshot, adapter))
        return adapter

    def snapshot_of(self, bundle_handle: str) -> str:
        path = self.bundle_path(bundle_handle)
        if path is None:
            return ""
        try:
            return self.snapshots.digest(path)
        except OSError:
            return ""

    def bundle_of_run(self, run_id: str, scope: dict[str, Any]) -> str | None:
        if scope.get("bundle_handle"):
            return str(scope["bundle_handle"])
        return bundle_handle_of(self.settings.live.snapshots / run_id) if scope.get("live") else None

    def register_bundles(self) -> list[str]:
        registered: list[str] = []
        roots = dict.fromkeys([self.settings.bundles.root, self.settings.bundles.imports])
        for path in [p for root in roots for p in scan_bundles(root)]:
            try:
                adapter = BundleAdapter(
                    path, self.mappings, self.settings.gateway.max_record_bytes, self.scope_aliases()
                )
            except BundleError as error:
                log.warning("bundle_rejected", bundle=path.name, reason=str(error))
                continue
            handle = bundle_handle_of(path)
            meta = self.bundle_meta(adapter)
            if self.register_source(handle, path, meta):
                registered.append(handle)
        return registered

    def register_source(self, handle: str, path: Path, meta: dict[str, Any]) -> bool:
        with self.engine.begin() as connection:
            return bool(
                connection.scalar(
                    text("select tracer_register_source(:h, :p, :l, cast(:m as jsonb))"),
                    {"h": handle, "p": str(path), "l": path.name, "m": json.dumps(meta)},
                )
            )

    def register_projects(self) -> list[str]:
        names = projects(self.settings.live)
        connected = [n for n in self.connectors.projects if n not in names]
        for name in [*names, *connected]:
            root = source_for(self.settings.live, name)
            stamp = signature(root) if root else None
            if name in self.read_projects and self.read_projects[name] == stamp:
                continue
            try:
                end = records_end(root, self.settings) if root else None
            except (CollectionError, IngestError, OSError, ValueError, KeyError) as error:
                log.warning("project_unreadable", project=name, reason=type(error).__name__)
                end = None
            with self.engine.begin() as connection:
                known = connection.scalar(text("select tracer_register_live(:p, :e)"), {"p": name, "e": end})
            if known:
                self.read_projects[name] = stamp
        return [*names, *connected]

    def watch(self) -> list[str]:
        with self.engine.connect() as connection:
            enforced = connection.scalar(text("select tracer_enforced()"))
        if not enforced:
            return self.watch_projects()
        project = self.settings.webhook.project
        if not project:
            return []
        with intake_scope(project, intake_key(self.engine, self.settings, project)):
            return self.watch_projects(project)

    def watch_projects(self, only: str | None = None) -> list[str]:
        fresh: list[str] = []
        for project in self.register_projects():
            if only is not None and project != only:
                continue
            root = source_for(self.settings.live, project)
            if root is None:
                continue
            try:
                seen = look(root, self.settings, self.clock(), project)
            except (CollectionError, IngestError, OSError, ValueError, KeyError) as error:
                note = f"the last check could not read the records ({type(error).__name__})"
                log.warning("watch_failed", project=project, reason=type(error).__name__)
                self.checked(project, note)
                continue
            fresh += self.record_findings(project, seen.environment, seen.seen, seen.groups)
            count = sum(len(g) for g in seen.groups)
            self.checked(
                project, f"{count} abnormal signal{'s' * (count > 1)}" if count else "nothing abnormal"
            )
        return fresh

    def checked(self, project: str, note: str) -> None:
        with self.engine.begin() as connection:
            connection.execute(
                text("update live_projects set checked_at = :t, note = :n where project = :p"),
                {"t": self.clock(), "n": note, "p": project},
            )

    def record_findings(
        self, project: str, environment: str, seen: datetime, groups: list[list[Finding]]
    ) -> list[str]:
        present = {f.key for group in groups for f in group}
        fresh: list[str] = []
        with self.engine.begin() as connection:
            open_rows = connection.execute(
                text(
                    "select key, group_id from findings where project = :p and environment = :e and resolved_at is null"
                ),
                {"p": project, "e": environment},
            ).all()
            known = {row[0]: row[1] for row in open_rows}
            if gone := sorted(set(known) - present):
                connection.execute(
                    text(
                        "update findings set resolved_at = :t where project = :p and environment = :e"
                        " and resolved_at is null and key = any(:k)"
                    ),
                    {"t": self.clock(), "p": project, "e": environment, "k": gone},
                )
            for group in groups:
                raised = next((known[f.key] for f in group if f.key in known), None)
                lead = f"{project}:{environment}:{group[0].key}:{group[0].at.isoformat()}"
                for number, finding in enumerate(group):
                    if finding.key in known:
                        continue
                    status = "joined" if raised else "related" if number else "new"
                    alert = self.clean_alert(
                        finding.alert(f"{project}:{environment}", seen if status == "new" else finding.at)
                    )
                    connection.execute(
                        text(
                            "insert into findings (project, key, group_id, environment, alert, status)"
                            " values (:p, :k, :g, :e, cast(:a as jsonb), :s)"
                        ),
                        {
                            "p": project,
                            "k": finding.key,
                            "g": raised or lead,
                            "e": environment,
                            "a": json.dumps(alert),
                            "s": status,
                        },
                    )
                    fresh.append(finding.key)
        return fresh

    def clean_alert(self, alert: dict[str, Any]) -> dict[str, Any]:
        record = RawRecord(
            source_type="alert",
            locator={},
            origin_key="monitor",
            fields={"message": alert["message"]},
            allow=["message"],
            text_fields=["message"],
        )
        return {**alert, "message": self.sanitiser.run("registry", record).values["message"]}

    def bundle_meta(self, adapter: BundleAdapter) -> dict[str, Any]:
        manifest = adapter.manifest
        meta: dict[str, Any] = {
            "environment": adapter.scope.environment or "unknown",
            "project": adapter.scope.project or "unknown",
            "data_cutoff": manifest.get("data_cutoff"),
            "schema": manifest.get("schema"),
            "mapping_available": adapter.mapping is not None,
        }
        probe = adapter.read(
            ReadQuery(
                "alert.get",
                {"type": "alert_scope", "name": "alert-stream"},
                parse_ts("2000-01-01T00:00:00Z"),
                parse_ts(manifest["data_cutoff"]) if manifest.get("data_cutoff") else utcnow(),
                parse_ts(manifest["data_cutoff"]) if manifest.get("data_cutoff") else utcnow(),
                50,
            )
        )
        primary = manifest.get("primary_alert")
        for record in probe.records:
            if record.fields.get("alert_id") == primary:
                clean = self.sanitiser.run("registry", record)
                meta["primary_alert"] = {
                    "alert_id": primary,
                    "source_event_id": clean.values.get("source_event_id"),
                    "fired_at": clean.values.get("fired_at"),
                    "rule": clean.values.get("rule"),
                    "threshold": clean.values.get("threshold"),
                    "reporting_interval": clean.values.get("reporting_interval"),
                    "resource": clean.values.get("resource"),
                }
        return meta

    def open_run(self, run_id: str) -> OpenResponse:
        with self.engine.begin() as connection:
            run = connection.execute(
                text(
                    "select r.incident_id, r.status, s.scope from runs r left join run_scopes s using (run_id) where r.run_id = :r"
                ),
                {"r": run_id},
            ).first()
            if run is None or run[1] != "running":
                raise PolicyDenied("run is not running")
            scope = run[2] or {}
            if scope.get("live") and connection.scalar(text("select tracer_enforced()")):
                project = connection.scalar(text("select tracer_leased_project()"))
                if not project or scope.get("project") != project:
                    raise PolicyDenied("the live source does not belong to this run")
        bundle_handle = scope.get("bundle_handle") or (
            self.collect_live(run_id, scope) if scope.get("live") else None
        )
        if not bundle_handle:
            raise PolicyDenied("run has no resolvable source scope")
        with self.engine.begin() as connection:
            meta = connection.execute(
                text("select meta from bundles where bundle_handle = :h"), {"h": bundle_handle}
            ).scalar_one_or_none()
        if meta is None:
            raise PolicyDenied("unknown bundle")
        handle = self.ensure_handle(
            run[0],
            "alert_scope",
            "alert stream",
            {
                "kind": "bundle",
                "bundle_handle": bundle_handle,
                "snapshot": self.snapshot_of(bundle_handle),
                "name": "alert-stream",
                "type": "alert_scope",
                "source_scope": {key: meta.get(key) for key in ("project", "environment")},
            },
            None,
        )
        return OpenResponse(
            incident_id=run[0],
            environment=meta.get("environment", "unknown"),
            project=meta.get("project", "unknown"),
            coverage_notes=[
                f"the mounted source has no verified {key}"
                for key in ("project", "environment")
                if meta.get(key) in (None, "", "unknown")
            ],
            primary_alert_id=(meta.get("primary_alert") or {}).get("alert_id"),
            handles=[handle],
            collection=meta.get("collection"),
        )

    def collect_live(self, run_id: str, scope: dict[str, Any]) -> str:
        with self.opening.setdefault(run_id, threading.Lock()):
            try:
                return self.collect_once(run_id, scope)
            finally:
                self.opening.pop(run_id, None)

    def collect_once(self, run_id: str, scope: dict[str, Any]) -> str:
        try:
            folder = collect(self.settings.live, run_id, scope, self.scope_aliases(), self.connectors)
            adapter = BundleAdapter(
                folder,
                self.mappings,
                self.settings.gateway.max_record_bytes,
                self.scope_aliases(),
                collected=True,
            )
        except (CollectionError, BundleError, RegistryError) as error:
            raise PolicyDenied(str(error)) from error
        handle = bundle_handle_of(folder)
        meta = self.bundle_meta(adapter) | {"collection": collection_of(folder)}
        if not self.register_source(handle, folder, meta):
            raise PolicyDenied("the collected source has no registered project")
        log.info("live_collection", run_id=run_id, files=meta["collection"]["files"])
        return handle

    def ensure_handle(
        self,
        incident_id: str,
        resource_type: str,
        display_name: str,
        identity: dict[str, Any],
        discovered_in: str | None,
    ) -> HandleView:
        key = canonical_hash({"type": resource_type, "identity": identity})
        with self.engine.begin() as connection:
            connection.execute(
                text("select pg_advisory_xact_lock(hashtext(:k))"), {"k": f"handle:{incident_id}"}
            )
            row = connection.execute(
                text(
                    "select handle, resource_type, display_name, discovered_in from resource_handles"
                    " where incident_id = :i and identity_key = :k"
                ),
                {"i": incident_id, "k": key},
            ).first()
            if row is None:
                handle = new_handle()
                connection.execute(
                    text(
                        "insert into resource_handles (handle, incident_id, resource_type, display_name,"
                        " native_identity, identity_key, snapshot, discovered_in) values (:h, :i, :t, :d,"
                        " cast(:n as jsonb), :k, :s, :e)"
                    ),
                    {
                        "h": handle,
                        "i": incident_id,
                        "t": resource_type,
                        "d": display_name,
                        "n": canonical_json(identity).decode(),
                        "k": key,
                        "s": f"{identity.get('bundle_handle')}:{identity.get('snapshot', '')}",
                        "e": discovered_in,
                    },
                )
                return HandleView(
                    handle=handle,
                    resource_type=resource_type,
                    display_name=display_name,
                    discovered_in=discovered_in,
                )
            return HandleView(handle=row[0], resource_type=row[1], display_name=row[2], discovered_in=row[3])

    def load_scope(
        self, request: GatewayRequest
    ) -> tuple[RunScope | None, HandleScope | None, int, dict[str, Any] | None]:
        with self.engine.begin() as connection:
            run = connection.execute(
                text(
                    "select r.run_id, r.incident_id, r.status, r.data_cutoff, r.deadline, s.scope from runs r"
                    " left join run_scopes s using (run_id) where r.run_id = :r"
                ),
                {"r": request.run_id},
            ).first()
            handle = connection.execute(
                text(
                    "select handle, incident_id, resource_type, native_identity from resource_handles where handle = :h"
                ),
                {"h": request.resource_handle},
            ).first()
            used = connection.execute(
                text("select coalesce(sum(physical), 0) from attempts where run_id = :r"),
                {"r": request.run_id},
            ).scalar_one()
        identity = handle[3] if handle else None
        bundle = self.bundle_of_run(run[0], run[5] or {}) if run else None
        if bundle and identity and not identity.get("source_scope"):
            with self.engine.connect() as connection:
                meta = connection.scalar(
                    text("select meta from bundles where bundle_handle = :h"), {"h": bundle}
                )
            if meta is not None:
                identity = identity | {
                    "source_scope": {key: meta.get(key) for key in ("project", "environment")}
                }
        run_scope = (
            RunScope(
                run[0], run[1], run[2], run[3], run[4], bundle, self.snapshot_of(bundle) if bundle else ""
            )
            if run
            else None
        )
        handle_scope = (
            HandleScope(
                handle[0], handle[1], handle[2], identity.get("bundle_handle"), identity.get("snapshot")
            )
            if handle and identity
            else None
        )
        return run_scope, handle_scope, int(used), identity

    def log_attempt(
        self,
        request: GatewayRequest | dict[str, Any],
        outcome: str,
        physical: int,
        cache_hit: bool,
        duration_ms: int,
        size: int,
        reason: str | None,
    ) -> None:
        data = request.model_dump(mode="json") if isinstance(request, GatewayRequest) else request
        run_id, incident_id = data.get("run_id"), data.get("incident_id")
        if not (isinstance(run_id, str) and isinstance(incident_id, str)):
            return
        attempt_id = str(data.get("attempt_id") or "att_unknown")
        with self.engine.begin() as connection:
            known = connection.execute(
                text("select 1 from runs where run_id = :r and incident_id = :i"),
                {"r": run_id, "i": incident_id},
            ).first()
            if known is None:
                return
            connection.execute(
                text(
                    "insert into attempts (attempt_id, run_id, incident_id, capability, resource_handle, outcome,"
                    " physical, cache_hit, duration_ms, bytes, denial_reason) values (:a, :r, :i, :c, :h, :o, :p,"
                    " :ch, :d, :b, :x) on conflict (attempt_id) do nothing"
                ),
                {
                    "a": attempt_id,
                    "r": run_id,
                    "i": incident_id,
                    "c": str(data.get("capability"))[:80],
                    "h": str(data.get("resource_handle"))[:80],
                    "o": outcome,
                    "p": physical,
                    "ch": cache_hit,
                    "d": duration_ms,
                    "b": size,
                    "x": reason,
                },
            )

    def denied(self, capability: str, reason: str) -> GatewayResponse:
        return GatewayResponse(
            source_status=SourceStatus(
                capability=capability, outcome=SourceOutcome.denied, coverage_note=reason
            ),
            denial_reason=reason,
        )

    async def read(self, payload: dict[str, Any]) -> GatewayResponse:
        capability = str(payload.get("capability", "unknown"))
        try:
            request = GatewayRequest.model_validate(payload)
        except ValidationError as error:
            reason = "policy_denied: malformed request, unknown or invalid fields " + ",".join(
                sorted({str(e["loc"][0]) if e["loc"] else "body" for e in error.errors()})
            )
            await asyncio.to_thread(self.log_attempt, payload, "denied", 0, False, 0, 0, reason)
            return self.denied(capability, reason)
        run, handle, used, identity = await asyncio.to_thread(self.load_scope, request)
        held = self.reserved(request)
        if held is None:
            used += self.outstanding.get(request.run_id, 0)
        try:
            window = check_scope(request, run, handle, used, self.settings, self.clock())
        except PolicyDenied as error:
            reason = f"policy_denied: {error.reason}"
            await asyncio.to_thread(self.log_attempt, request, "denied", 0, False, 0, 0, reason)
            log.warning("policy_denied", capability=request.capability, reason=error.reason)
            return self.denied(request.capability, reason)
        assert run is not None and handle is not None and identity is not None
        cache_key = answer_key(request, run, identity, window)
        if (known := self.cache.get(cache_key)) is not None:
            hit = known.model_copy(deep=True)
            hit.cost = ReadCost(cache_hit=True)
            hit.records = await asyncio.to_thread(
                self.writer.reread,
                hit.records,
                request.run_id,
                request.attempt_id,
                request.resource_handle,
                self.clock(),
            )
            await asyncio.to_thread(
                self.log_attempt, request, hit.source_status.outcome.value, 0, True, 0, 0, None
            )
            return hit
        held = self.ready.pop(cache_key, None)
        try:
            response = await self.perform(request, run, identity, window.start, window.end, held)
        finally:
            if held:
                self.settle(held.request.run_id)
        if response.source_status.outcome not in {SourceOutcome.timeout, SourceOutcome.unavailable}:
            self.cache.put(cache_key, response)
        return response

    async def fetch(
        self,
        request: GatewayRequest,
        run: RunScope,
        identity: dict[str, Any],
        start: datetime,
        end: datetime,
    ) -> Fetched:
        offset = int(request.page_token[1:]) if request.page_token and request.page_token[1:].isdigit() else 0
        query = ReadQuery(
            capability=request.capability,
            identity=identity,
            window_start=start,
            window_end=end,
            cutoff=run.data_cutoff,
            limit=request.limit,
            offset=offset,
            known_revision=request.known_revision,
            parameters=request.parameters,
        )
        began = time.monotonic()
        attempts = 0
        result = AdapterResult(SourceOutcome.unavailable)
        async with self.slots:
            for _ in range(2):
                attempts += 1
                try:
                    adapter = self.adapter_for(str(identity.get("bundle_handle", "")), run.snapshot)
                    if (
                        isinstance(adapter, BundleAdapter)
                        and (declared := identity.get("source_scope"))
                        and adapter.scope != SourceScope.bind(declared, self.scope_aliases())
                    ):
                        raise BundleError(
                            "the mounted source disagrees with the registered project or environment"
                        )
                    result = await asyncio.wait_for(
                        asyncio.to_thread(adapter.read, query), self.settings.budget.request_timeout_s
                    )
                    break
                except TimeoutError:
                    result = AdapterResult(SourceOutcome.timeout, notes=["source did not answer in time"])
                    if (
                        run.deadline is not None
                        and (run.deadline - self.clock()).total_seconds()
                        < self.settings.budget.request_timeout_s + self.settings.budget.reserve_s
                    ):
                        break
                except (BundleError, KeyError) as error:
                    result = AdapterResult(SourceOutcome.unavailable, notes=[f"source rejected: {error}"])
                    break
                except Exception as error:
                    log.error("adapter_error", capability=request.capability, error=type(error).__name__)
                    result = AdapterResult(
                        SourceOutcome.unavailable, notes=[f"adapter error: {type(error).__name__}"]
                    )
                    break
        return Fetched(result, attempts, time.monotonic() - began)

    def reserved(self, request: GatewayRequest) -> Prepared | None:
        return next((held for held in self.ready.values() if same_question(held.request, request)), None)

    def settle(self, run_id: str) -> None:
        left = self.outstanding.get(run_id, 0) - 1
        if left > 0:
            self.outstanding[run_id] = left
        else:
            self.outstanding.pop(run_id, None)

    async def abandon(self, run_id: str) -> int:
        unused = [(key, held) for key, held in self.ready.items() if held.request.run_id == run_id]
        for key, held in unused:
            del self.ready[key]
            self.settle(run_id)
            fetched = await held.work
            await asyncio.to_thread(
                self.log_attempt,
                held.request,
                "unused",
                fetched.attempts,
                False,
                int(fetched.seconds * 1000),
                fetched.result.bytes_read,
                None,
            )
        return len(unused)

    def load(self) -> dict[str, Any]:
        return {
            "reads_ahead": len(self.ready),
            "replies_kept": self.cache.total,
            "snapshots_open": len(self.adapters),
            "memory_mb": memory_mb(),
        }

    def unready(self) -> list[str]:
        failed = []
        try:
            if schema_problem(self.engine):
                failed.append("schema")
        except SQLAlchemyError:
            failed.append("database")
        if self.settings.mode == "live" and self.settings.live.root and not self.settings.live.root.is_dir():
            failed.append("sources")
        return failed

    def forget_stale(self) -> None:
        limit = time.monotonic() - PREPARED_FOR_S
        for key in [k for k, held in self.ready.items() if held.started < limit]:
            held = self.ready.pop(key)
            held.work.cancel()
            self.settle(held.request.run_id)
            log.warning("prepared_read_never_used", capability=held.request.capability)

    async def prepare(self, payloads: list[dict[str, Any]]) -> int:
        self.forget_stale()
        requests = []
        for payload in payloads[:PREPARED_AT_ONCE]:
            with contextlib.suppress(ValidationError):
                requests.append(GatewayRequest.model_validate(payload))
        run_ids = {request.run_id for request in requests}
        if len(run_ids) != 1:
            return 0
        await self.abandon(run_ids.pop())
        started = 0
        for request in requests:
            async with self.reserving:
                run, handle, used, identity = await asyncio.to_thread(self.load_scope, request)
                reserved = used + self.outstanding.get(request.run_id, 0)
                if reserved + PAGES_KEPT >= self.settings.budget.source_attempts:
                    break
                try:
                    window = check_scope(request, run, handle, reserved, self.settings, self.clock())
                except PolicyDenied:
                    continue
                assert run is not None and identity is not None
                key = answer_key(request, run, identity, window)
                if key in self.ready or self.cache.get(key) is not None:
                    continue
                self.outstanding[request.run_id] = self.outstanding.get(request.run_id, 0) + 1
                work = asyncio.create_task(self.fetch(request, run, identity, window.start, window.end))
                self.ready[key] = Prepared(request, time.monotonic(), work)
                started += 1
        return started

    async def perform(
        self,
        request: GatewayRequest,
        run: RunScope,
        identity: dict[str, Any],
        start: datetime,
        end: datetime,
        held: Prepared | None = None,
    ) -> GatewayResponse:
        fetched = await (held.work if held else self.fetch(request, run, identity, start, end))
        result, attempts = fetched.result, fetched.attempts
        if declared := identity.get("source_scope"):
            aliases = self.scope_aliases()
            scope = SourceScope.bind(declared, aliases)
            mixed = scope.mixed_dimensions((raw.fields for raw in result.records), aliases)
            excluded: dict[str, int] = {}
            allowed = []
            for raw in result.records:
                if reason := scope.exclusion(raw.fields, aliases, mixed):
                    excluded[reason] = excluded.get(reason, 0) + 1
                else:
                    allowed.append(raw)
            if excluded:
                result.records = allowed
                result.notes.extend(
                    f"scope excluded {count} record(s): {reason}"
                    for reason, count in sorted(excluded.items())
                )
                if result.outcome is SourceOutcome.ok:
                    result.outcome = SourceOutcome.partial
        records, new_handles, redactions, injection = await asyncio.to_thread(
            self.store_records, request, run, result, self.clock()
        )
        duration = int(fetched.seconds * 1000)
        notes = list(result.notes)
        outcome = result.outcome
        dropped = sorted({name for _, names in records for name in names})
        if dropped:
            notes.append(f"fields outside the allowlist were dropped: {', '.join(dropped)}")
        await asyncio.to_thread(
            self.log_attempt, request, outcome.value, attempts, False, duration, result.bytes_read, None
        )
        return GatewayResponse(
            source_status=SourceStatus(
                capability=request.capability, outcome=outcome, coverage_note="; ".join(notes) or None
            ),
            coverage_notes=notes,
            records=[evidence for evidence, _ in records],
            new_handles=new_handles,
            cost=ReadCost(duration_ms=duration, attempts=attempts, bytes=result.bytes_read),
            truncated=result.truncated,
            redaction_count=redactions,
            injection_flags=injection,
            next_page_token=f"p{result.next_offset}" if result.next_offset is not None else None,
        )

    def clean_locator(self, incident_id: str, locator: dict[str, Any]) -> dict[str, Any]:
        place = locator.get("source")
        if not isinstance(place, dict):
            return locator
        clean = self.sanitiser.mask_place(incident_id, place)
        if clean == place:
            return locator
        clean.pop("url", None)
        rest = {k: v for k, v in locator.items() if k != "sources"}
        return {**rest, "source": clean}

    def store_records(
        self, request: GatewayRequest, run: RunScope, result: AdapterResult, now: datetime
    ) -> tuple[list[tuple[Evidence, list[str]]], list[HandleView], int, list[str]]:
        stored: list[tuple[Evidence, list[str]]] = []
        handles: dict[str, HandleView] = {}
        redactions = 0
        injection: list[str] = []
        identity_base: dict[str, Any] = {}
        with self.engine.begin() as connection:
            row = connection.execute(
                text("select native_identity from resource_handles where handle = :h"),
                {"h": request.resource_handle},
            ).first()
            identity_base = row[0] if row else {}
        for raw in result.records:
            clean = self.sanitiser.run(request.incident_id, raw)
            raw.locator = self.clean_locator(request.incident_id, raw.locator)
            evidence = self.writer.write(
                request.incident_id,
                request.run_id,
                request.attempt_id,
                request.capability,
                request.resource_handle,
                raw,
                clean,
                now,
            )
            stored.append((evidence, clean.dropped_fields))
            redactions += clean.redaction_count
            injection.extend(f"{evidence.evidence_id}:{flag}" for flag in clean.injection_flags)
            for found in raw.discovered:
                identity = {
                    "kind": "bundle",
                    **found.identity,
                    "bundle_handle": identity_base.get("bundle_handle"),
                    "snapshot": identity_base.get("snapshot", ""),
                    "source_scope": identity_base.get("source_scope"),
                }
                view = self.ensure_handle(
                    request.incident_id,
                    found.resource_type,
                    found.display_name,
                    identity,
                    evidence.evidence_id,
                )
                handles.setdefault(view.handle, view)
        return stored, list(handles.values()), redactions, injection

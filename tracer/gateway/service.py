import asyncio
import json
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any

from pydantic import ValidationError
from sqlalchemy import Engine, text

from tracer.common.canonical import canonical_hash, canonical_json
from tracer.common.ids import new_handle
from tracer.common.logging import get_logger
from tracer.common.settings import Settings
from tracer.common.timeutil import parse_ts, utcnow
from tracer.domain.base import SourceOutcome
from tracer.domain.cases import HandleView
from tracer.domain.evidence import Evidence, GatewayRequest, GatewayResponse, ReadCost, SourceStatus
from tracer.gateway.adapters.base import AdapterResult, RawRecord, ReadQuery, SourceAdapter
from tracer.gateway.adapters.bundle import BundleAdapter, BundleError, load_mappings, scan_bundles
from tracer.gateway.collect import CollectionError, collect, collection_of, projects, source_for
from tracer.gateway.evidence_writer import EvidenceWriter
from tracer.gateway.models import OpenResponse
from tracer.gateway.sanitise.aliases import AliasStore, DbAliasStore
from tracer.gateway.sanitise.pipeline import Sanitiser
from tracer.gateway.scope import HandleScope, PolicyDenied, RunScope, check_scope
from tracer.gateway.snapshot import Snapshots, bundle_handle_of
from tracer.gateway.watch import Finding, look, records_end, signature
from tracer.ingest.convert import IngestError

log = get_logger("gateway")
AdapterFactory = Callable[[str], SourceAdapter]


class GatewayService:
    def __init__(
        self,
        settings: Settings,
        engine: Engine,
        adapter_factory: AdapterFactory | None = None,
        aliases: AliasStore | None = None,
        clock: Callable[[], datetime] = utcnow,
    ) -> None:
        self.settings = settings
        self.engine = engine
        self.clock = clock
        self.mappings = load_mappings(settings.bundles.mappings_dir)
        self.adapter_factory = adapter_factory or self.bundle_adapter
        self.writer = EvidenceWriter(engine)
        self.sanitiser = Sanitiser(aliases or DbAliasStore(engine), settings.gateway.max_record_bytes)
        self.cache: dict[str, GatewayResponse] = {}
        self.adapters: dict[str, SourceAdapter] = {}
        self.opened: dict[str, str] = {}
        self.snapshots = Snapshots()
        self.read_projects: dict[str, tuple[int, float] | None] = {}
        self.slots = asyncio.Semaphore(settings.budget.in_flight)

    def bundle_path(self, bundle_handle: str) -> Path | None:
        with self.engine.begin() as connection:
            path = connection.execute(
                text("select path from bundles where bundle_handle = :h"), {"h": bundle_handle}
            ).scalar_one_or_none()
        return Path(path) if path else None

    def bundle_adapter(self, bundle_handle: str) -> SourceAdapter:
        path = self.bundle_path(bundle_handle)
        if path is None:
            raise BundleError("unknown bundle")
        return BundleAdapter(path, self.mappings, self.settings.gateway.max_record_bytes)

    def adapter_for(self, bundle_handle: str, snapshot: str = "") -> SourceAdapter:
        if self.opened.get(bundle_handle, snapshot) != snapshot:
            self.adapters.pop(bundle_handle, None)
        if bundle_handle not in self.adapters:
            self.adapters[bundle_handle] = self.adapter_factory(bundle_handle)
        self.opened[bundle_handle] = snapshot
        return self.adapters[bundle_handle]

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
                adapter = BundleAdapter(path, self.mappings, self.settings.gateway.max_record_bytes)
            except BundleError as error:
                log.warning("bundle_rejected", bundle=path.name, reason=str(error))
                continue
            handle = bundle_handle_of(path)
            meta = self.bundle_meta(adapter)
            with self.engine.begin() as connection:
                connection.execute(
                    text(
                        "insert into bundles (bundle_handle, path, label, meta) values (:h, :p, :l, cast(:m as jsonb))"
                        " on conflict (bundle_handle) do nothing"
                    ),
                    {"h": handle, "p": str(path), "l": path.name, "m": json.dumps(meta)},
                )
            registered.append(handle)
        return registered

    def register_projects(self) -> list[str]:
        names = projects(self.settings.live)
        for name in names:
            root = source_for(self.settings.live, name)
            stamp = signature(root) if root else None
            if root is None or self.read_projects.get(name) == stamp:
                continue
            try:
                end = records_end(root, self.settings)
            except (CollectionError, IngestError, OSError, ValueError, KeyError) as error:
                log.warning("project_unreadable", project=name, reason=type(error).__name__)
                end = None
            with self.engine.begin() as connection:
                connection.execute(
                    text(
                        "insert into live_projects (project, records_end) values (:p, :e)"
                        " on conflict (project) do update set records_end = excluded.records_end"
                    ),
                    {"p": name, "e": end},
                )
            self.read_projects[name] = stamp
        return names

    def watch(self) -> list[str]:
        fresh: list[str] = []
        for project in self.register_projects():
            root = source_for(self.settings.live, project)
            if root is None:
                continue
            try:
                seen = look(root, self.settings, self.clock())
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
                text("select key, group_id from findings where project = :p and resolved_at is null"),
                {"p": project},
            ).all()
            known = {row[0]: row[1] for row in open_rows}
            if gone := sorted(set(known) - present):
                connection.execute(
                    text(
                        "update findings set resolved_at = :t where project = :p and resolved_at is null"
                        " and key = any(:k)"
                    ),
                    {"t": self.clock(), "p": project, "k": gone},
                )
            for group in groups:
                raised = next((known[f.key] for f in group if f.key in known), None)
                lead = f"{project}:{group[0].key}:{group[0].at.isoformat()}"
                for number, finding in enumerate(group):
                    if finding.key in known:
                        continue
                    status = "joined" if raised else "related" if number else "new"
                    alert = self.clean_alert(finding.alert(project, seen if status == "new" else finding.at))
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
            "environment": manifest.get("environment", "unknown"),
            "project": manifest.get("project", "unknown"),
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
            },
            None,
        )
        return OpenResponse(
            incident_id=run[0],
            environment=meta.get("environment", "unknown"),
            primary_alert_id=(meta.get("primary_alert") or {}).get("alert_id"),
            handles=[handle],
            collection=meta.get("collection"),
        )

    def collect_live(self, run_id: str, scope: dict[str, Any]) -> str:
        try:
            folder = collect(self.settings.live, run_id, scope)
            adapter = BundleAdapter(folder, self.mappings, self.settings.gateway.max_record_bytes)
        except (CollectionError, BundleError) as error:
            raise PolicyDenied(str(error)) from error
        handle = bundle_handle_of(folder)
        meta = self.bundle_meta(adapter) | {"collection": collection_of(folder)}
        with self.engine.begin() as connection:
            connection.execute(
                text(
                    "insert into bundles (bundle_handle, path, label, meta) values (:h, :p, :l, cast(:m as jsonb))"
                    " on conflict (bundle_handle) do nothing"
                ),
                {"h": handle, "p": str(folder), "l": folder.name, "m": json.dumps(meta)},
            )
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
        try:
            window = check_scope(request, run, handle, used, self.settings, self.clock())
        except PolicyDenied as error:
            reason = f"policy_denied: {error.reason}"
            await asyncio.to_thread(self.log_attempt, request, "denied", 0, False, 0, 0, reason)
            log.warning("policy_denied", capability=request.capability, reason=error.reason)
            return self.denied(request.capability, reason)
        assert run is not None and handle is not None and identity is not None
        cache_key = canonical_hash(
            {
                "i": request.incident_id,
                "s": [run.bundle_handle, run.snapshot],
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
        if cache_key in self.cache:
            hit = self.cache[cache_key].model_copy(deep=True)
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
        response = await self.perform(request, run, handle, identity, window.start, window.end)
        if response.source_status.outcome not in {SourceOutcome.timeout, SourceOutcome.unavailable}:
            self.cache[cache_key] = response
        return response

    async def perform(
        self,
        request: GatewayRequest,
        run: RunScope,
        handle: HandleScope,
        identity: dict[str, Any],
        start: datetime,
        end: datetime,
    ) -> GatewayResponse:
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
        began = self.clock()
        attempts = 0
        result = AdapterResult(SourceOutcome.unavailable)
        async with self.slots:
            for _ in range(2):
                attempts += 1
                try:
                    adapter = self.adapter_for(str(identity.get("bundle_handle", "")), run.snapshot)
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
        records, new_handles, redactions, injection = await asyncio.to_thread(
            self.store_records, request, run, result, self.clock()
        )
        duration = int((self.clock() - began).total_seconds() * 1000)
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

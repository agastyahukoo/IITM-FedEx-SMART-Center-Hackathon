import json
import os
import subprocess
import sys
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import Engine, create_engine, text

from tracer.common.ids import new_incident_id, new_run_id
from tracer.common.settings import Settings
from tracer.common.timeutil import parse_ts
from tracer.db.queue import ClaimedRun
from tracer.domain.evidence import GatewayRequest, GatewayResponse
from tracer.gateway.models import OpenResponse
from tracer.gateway.sanitise.aliases import MemoryAliasStore
from tracer.gateway.scope import PolicyDenied
from tracer.gateway.service import GatewayService
from tracer.model.client import DisabledModelClient, ModelClient
from tracer.model.prompts import PromptLibrary
from tracer.playbooks.registry import PlaybookRegistry
from tracer.worker.deps import Deps
from tracer.worker.gateway_client import GatewayRefused
from tracer.worker.main import execute

ROOT = Path(__file__).resolve().parent.parent


def password(user: str) -> str:
    return os.environ.get(f"TRACER_PASSWORD_{user.upper()}", user)


ADMIN_URL = os.environ.get(
    "TRACER_TEST_ADMIN_URL", f"postgresql+psycopg://migrator:{password('migrator')}@localhost/postgres"
)


def role_url(user: str, database: str) -> str:
    return f"postgresql+psycopg://{user}:{password(user)}@localhost/{database}"


def keep_earlier(output: Path) -> None:
    if output.exists():
        written = time.strftime("%Y%m%dT%H%M%S", time.gmtime(output.stat().st_mtime))
        kept = output.with_name(f"{output.name}-{written}")
        output.rename(kept)
        print(f"kept the earlier results as {kept}", file=sys.stderr)


@dataclass
class Engines:
    migrator: Engine
    gateway: Engine
    worker: Engine


def prepare_database(database: str) -> Engines:
    admin = create_engine(ADMIN_URL, isolation_level="AUTOCOMMIT")
    with admin.connect() as connection:
        connection.execute(text(f"drop database if exists {database} with (force)"))
        connection.execute(text(f"create database {database}"))
        env = {**os.environ, "TRACER_MIGRATE_URL": role_url("migrator", database)}

        connection.execute(text("select pg_advisory_lock(7270117)"))
        subprocess.run(
            [sys.executable, "-m", "alembic", "upgrade", "head"],
            cwd=ROOT,
            env=env,
            check=True,
            capture_output=True,
        )
    admin.dispose()
    return Engines(
        create_engine(role_url("migrator", database)),
        create_engine(role_url("app_gateway", database)),
        create_engine(role_url("app_worker", database)),
    )


@contextmanager
def own_database(prefix: str) -> Iterator[Engines]:
    database = f"{prefix}_{os.getpid()}"
    engines = prepare_database(database)
    try:
        yield engines
    finally:
        for engine in (engines.migrator, engines.gateway, engines.worker):
            engine.dispose()
        admin = create_engine(ADMIN_URL, isolation_level="AUTOCOMMIT")
        with admin.connect() as connection:
            connection.execute(text(f"drop database if exists {database} with (force)"))
        admin.dispose()


class InProcessGateway:
    def __init__(self, service: GatewayService) -> None:
        self.service = service

    async def open(self, run_id: str) -> OpenResponse:
        try:
            return self.service.open_run(run_id)
        except PolicyDenied as error:
            raise GatewayRefused(error.reason) from error

    async def read(self, request: GatewayRequest) -> GatewayResponse:
        return await self.service.read(request.model_dump(mode="json"))

    async def prepare(self, requests: list[GatewayRequest]) -> None:
        await self.service.prepare([request.model_dump(mode="json") for request in requests])


def settings_for(bundles_root: Path, runs_dir: Path, **overrides: Any) -> Settings:
    base: dict[str, Any] = {
        "playbooks_dir": ROOT / "playbooks",
        "prompts_dir": ROOT / "prompts",
        "runs_dir": runs_dir,
    }
    return Settings(
        bundles={"root": bundles_root, "mappings_dir": ROOT / "config/source_mappings"}, **(base | overrides)
    )


@dataclass
class CaseRun:
    label: str
    package: dict[str, Any]
    events: list[dict[str, Any]]
    seconds: float


class Runner:
    def __init__(self, engines: Engines, settings: Settings, model: ModelClient | None = None) -> None:
        self.engines = engines
        self.settings = settings
        self.service = GatewayService(settings, engines.gateway, aliases=MemoryAliasStore())
        self.registered = set(self.service.register_bundles())
        self.deps = Deps(
            PlaybookRegistry.load(settings.playbooks_dir),
            model or DisabledModelClient(),
            PromptLibrary(settings.prompts_dir),
        )

    def bundles(self) -> dict[str, tuple[str, dict[str, Any]]]:
        with self.engines.migrator.connect() as connection:
            rows = connection.execute(text("select label, bundle_handle, meta from bundles")).all()
        return {row[0]: (row[1], row[2]) for row in rows if row[1] in self.registered}

    async def run(self, label: str) -> CaseRun:
        handle, meta = self.bundles()[label]
        cutoff = parse_ts(meta["data_cutoff"]) if meta.get("data_cutoff") else datetime.now(UTC)
        incident_id, run_id = new_incident_id(), new_run_id()
        deadline = datetime.now(UTC) + timedelta(minutes=15)
        with self.engines.migrator.begin() as connection:
            connection.execute(
                text("insert into incidents (incident_id, environment, project_scope) values (:i, :e, :p)"),
                {
                    "i": incident_id,
                    "e": meta.get("environment", "unknown"),
                    "p": meta.get("project", "unknown"),
                },
            )
            connection.execute(
                text(
                    "insert into runs (run_id, incident_id, data_cutoff, deadline, status, lease_token, lease_expires_at)"
                    " values (:r, :i, :c, :d, 'running', 'tok', now() + interval '1 hour')"
                ),
                {"r": run_id, "i": incident_id, "c": cutoff, "d": deadline},
            )
            connection.execute(
                text("insert into run_scopes (run_id, scope) values (:r, cast(:s as jsonb))"),
                {"r": run_id, "s": json.dumps({"bundle_handle": handle})},
            )
        claimed = ClaimedRun(run_id, incident_id, cutoff, deadline, "tok", None, {}, {}, None, None, False)
        started = time.perf_counter()
        await execute(self.settings, self.engines.worker, InProcessGateway(self.service), self.deps, claimed)
        seconds = time.perf_counter() - started
        with self.engines.migrator.connect() as connection:
            package = connection.execute(
                text("select content from packages where incident_id = :i order by revision desc limit 1"),
                {"i": incident_id},
            ).scalar_one()
            events = [
                {"type": row[0], "stage": row[1], "payload": row[2], "at": row[3].isoformat()}
                for row in connection.execute(
                    text("select type, stage, payload, ts from run_events where run_id = :r order by seq"),
                    {"r": run_id},
                ).all()
            ]
        return CaseRun(label, package, events, seconds)

import json
import shutil
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import Engine, text

from eval.generator.scenarios import Scenario, variants, write_case
from tracer.common.ids import new_attempt_id, new_incident_id, new_run_id
from tracer.common.settings import Settings
from tracer.domain.cases import HandleView
from tracer.domain.evidence import GatewayRequest, GatewayResponse
from tracer.gateway.catalog import CAPABILITIES
from tracer.gateway.models import OpenResponse
from tracer.gateway.sanitise.aliases import MemoryAliasStore
from tracer.gateway.scope import PolicyDenied
from tracer.gateway.service import GatewayService
from tracer.worker.book import EvidenceBook
from tracer.worker.budget import BudgetManager
from tracer.worker.context import RunContext
from tracer.worker.gateway_client import GatewayRefused
from tracer.worker.state import WorkflowState
from tracer.worker.trace import TraceWriter

ROOT = Path(__file__).resolve().parent.parent
CUTOFF = datetime(2026, 12, 14, 9, 35, tzinfo=UTC)


def scenario_named(name: str) -> Scenario:
    return next(s for s in variants() if s.case_id == name)


def make_settings(bundles_root: Path, **overrides: Any) -> Settings:
    return Settings(
        bundles={"root": bundles_root, "mappings_dir": ROOT / "config/source_mappings"},
        playbooks_dir=ROOT / "playbooks",
        prompts_dir=ROOT / "prompts",
        runs_dir=bundles_root / "runs",
        **overrides,
    )


@dataclass
class Case:
    incident_id: str
    run_id: str
    bundle_handle: str
    service: GatewayService
    engine: Engine
    handles: dict[str, HandleView]

    async def read(self, capability: str, name: str, **kwargs: Any) -> GatewayResponse:
        handle = self.handles[name]
        payload: dict[str, Any] = {
            "incident_id": self.incident_id,
            "run_id": self.run_id,
            "attempt_id": new_attempt_id(),
            "capability": capability,
            "resource_handle": handle.handle,
            "limit": kwargs.pop("limit", min(CAPABILITIES[capability].limit_cap, 20)),
            **kwargs,
        }
        response = await self.service.read(payload)
        for view in response.new_handles:
            self.handles[view.display_name] = view
        return response


def write_bundle(root: Path, name: str, mutate: Any = None) -> Path:
    scenario = scenario_named(name)
    write_case(scenario, root, root / "_answers")
    shutil.rmtree(root / "_answers", ignore_errors=True)
    path = root / name
    if mutate:
        mutate(path)
    return path


def make_case(
    root: Path,
    name: str,
    migrator: Engine,
    gateway_engine: Engine,
    settings: Settings | None = None,
    mutate: Any = None,
    adapter_factory: Any = None,
    status: str = "running",
    deadline: datetime | None = None,
) -> Case:
    bundle_path = write_bundle(root, name, mutate)
    settings = settings or make_settings(root)
    service = GatewayService(
        settings, gateway_engine, adapter_factory=adapter_factory, aliases=MemoryAliasStore()
    )
    service.register_bundles()
    with migrator.connect() as connection:
        bundle_handle = connection.execute(
            text("select bundle_handle from bundles where path = :p"), {"p": str(bundle_path)}
        ).scalar_one()
    incident_id, run_id = new_incident_id(), new_run_id()
    with migrator.begin() as connection:
        connection.execute(
            text(
                "insert into incidents (incident_id, environment, project_scope) values (:i, 'production', 'p')"
            ),
            {"i": incident_id},
        )
        connection.execute(
            text(
                "insert into runs (run_id, incident_id, data_cutoff, deadline, status, lease_token, lease_expires_at)"
                " values (:r, :i, :c, :d, :s, 'tok', now() + interval '1 hour')"
            ),
            {
                "r": run_id,
                "i": incident_id,
                "c": CUTOFF,
                "d": deadline or (datetime.now(UTC) + timedelta(minutes=15)),
                "s": status,
            },
        )
        connection.execute(
            text("insert into run_scopes (run_id, scope) values (:r, cast(:s as jsonb))"),
            {"r": run_id, "s": json.dumps({"bundle_handle": bundle_handle})},
        )
    opened = service.open_run(run_id)
    return Case(
        incident_id,
        run_id,
        bundle_handle,
        service,
        gateway_engine,
        {h.display_name: h for h in opened.handles},
    )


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


def make_context(case: Case, worker_engine: Engine, settings: Settings | None = None) -> RunContext:
    settings = settings or case.service.settings
    budget = BudgetManager.start(settings.budget, settings.budget.wall_clock_s)
    book = EvidenceBook()
    return RunContext(
        settings,
        worker_engine,
        InProcessGateway(case.service),
        budget,
        TraceWriter(worker_engine, case.run_id, "tok"),
        book,
        case.incident_id,
        case.run_id,
        CUTOFF,
    )


def make_state(case: Case) -> WorkflowState:
    return WorkflowState(
        incident_id=case.incident_id,
        run_id=case.run_id,
        data_cutoff=CUTOFF,
        deadline=CUTOFF + timedelta(hours=1),
    )

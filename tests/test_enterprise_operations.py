import json
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, create_engine, text
from sqlalchemy.exc import DBAPIError

from eval.inprocess import Engines, own_database, role_url
from tests.helpers import make_settings
from tests.test_api_core import login
from tracer.api.app import create_app
from tracer.api.deps import ensure_reviewer
from tracer.common.settings import Settings
from tracer.db.health import operations, report_health, schema_problem
from tracer.db.queue import claim_run, close_run
from tracer.gateway.app import create_app as create_gateway
from tracer.gateway.service import GatewayService
from tracer.worker.trace import TraceWriter

TOKEN = "metrics-" + "t" * 32
PRIVATE = "acme-merger-orders"


@pytest.fixture(scope="module")
def deployed() -> Iterator[tuple[Engines, Engine]]:
    with own_database("tracer_operations_test") as engines:
        name = str(engines.migrator.url.database)
        api = create_engine(role_url("app_api", name))
        ensure_reviewer(api, "rita", "correct horse", "reviewer")
        ensure_reviewer(api, "root", "correct horse", "admin")
        with engines.migrator.begin() as connection:
            for number in range(4):
                connection.execute(
                    text(
                        "insert into incidents (incident_id, environment, project_scope) values (:i, 'production', :p)"
                    ),
                    {"i": f"INC-{number}", "p": PRIVATE if number < 3 else "other"},
                )
                connection.execute(
                    text(
                        "insert into runs (run_id, incident_id, data_cutoff, accepted_at, wall_clock_s, status)"
                        " values (:r, :i, now(), now() - interval '100 seconds', 900, 'queued')"
                    ),
                    {"r": f"run-{number}", "i": f"INC-{number}"},
                )
        run = claim_run(engines.worker)
        assert run is not None
        trace = TraceWriter(engines.worker, run.run_id, run.lease_token)
        trace.emit("model_call", outcome="ok", duration_ms=1200, tokens={"input": 900, "output": 50})
        trace.emit("model_call", outcome="failed", duration_ms=3000)
        trace.emit("budget_limit", detail={"limit": "source attempt budget exhausted"})
        with engines.gateway.begin() as connection:
            for number, (outcome, physical) in enumerate(
                (("ok", 1), ("ok", 2), ("timeout", 2), ("denied", 0))
            ):
                connection.execute(
                    text(
                        "insert into attempts (attempt_id, run_id, incident_id, capability, outcome, physical,"
                        " duration_ms) values (:a, :r, :i, 'alert.get', :o, :p, 20)"
                    ),
                    {
                        "a": f"att-{number}",
                        "r": run.run_id,
                        "i": run.incident_id,
                        "o": outcome,
                        "p": physical,
                    },
                )
        close_run(engines.worker, run.run_id, run.lease_token, "completed", "awaiting_review")
        report_health(engines.worker, "worker-host:1", {"slots": 2, "active": 0, "memory_mb": 210.5})
        yield engines, api
        api.dispose()


def client_for(tmp_path: Path, api: Engine, **overrides: str) -> TestClient:
    return TestClient(create_app(make_settings(tmp_path, **overrides), api))


def test_the_aggregates_count_what_happened(deployed: tuple[Engines, Engine]) -> None:
    told = operations(deployed[1], 1)
    assert told["queue"] | {"oldest_queued_s": 0} == {
        "queued": 3,
        "running": 0,
        "stalled": 0,
        "oldest_queued_s": 0,
    }
    assert 100 <= told["queue"]["oldest_queued_s"] < 160
    assert {p["project"]: p["queued"] for p in told["projects"]} == {PRIVATE: 2, "other": 1}
    assert told["runs"]["completed"] == 1 and 100 <= told["runs"]["queue_wait_s"][0] < 160
    assert told["runs"]["execution_s"][2] < 60
    assert told["reads"]["attempts"] == 5 and told["reads"]["retries"] == 2
    assert told["reads"]["outcomes"] == {"ok": 2, "timeout": 1, "denied": 1}
    assert told["model"]["calls"] == 2 and told["model"]["failed"] == 1
    assert told["model"]["input_tokens"] == 900 and told["model"]["latency_ms"][0] == 2100
    assert told["budget_limited_runs"] == 1 and told["calls_per_incident"]["calls"][0] == 5
    [service] = [s for s in told["services"] if s["service"] == "worker"]
    assert service["instance"] == "worker-host:1" and service["seen_s"] < 60


def test_only_an_administrator_reads_the_operations_view(
    tmp_path: Path, deployed: tuple[Engines, Engine]
) -> None:
    with client_for(tmp_path, deployed[1]) as client:
        assert client.get("/api/v1/operations").status_code == 401
        login(client)
        assert client.get("/api/v1/operations").status_code == 403
        login(client, "root")
        assert client.get("/api/v1/operations").json()["queue"]["queued"] == 3
        assert client.get("/api/v1/operations", params={"hours": 721}).status_code == 422


def test_metrics_need_their_own_token_and_name_no_project_or_incident(
    tmp_path: Path, deployed: tuple[Engines, Engine]
) -> None:
    with client_for(tmp_path, deployed[1]) as client:
        assert client.get("/api/v1/metrics").status_code == 404
    with client_for(tmp_path, deployed[1], metrics_token=TOKEN) as client:
        assert client.get("/api/v1/metrics").status_code == 401
        assert client.get("/api/v1/metrics", headers={"Authorization": "Bearer nope"}).status_code == 401
        body = client.get("/api/v1/metrics", headers={"Authorization": f"Bearer {TOKEN}"}).text
    values = dict(line.rsplit(" ", 1) for line in body.splitlines() if not line.startswith("#"))
    assert values["tracer_queue_depth"] == "3" and values["tracer_window_model_calls_failed"] == "1"
    assert float(values['tracer_window_model_latency_milliseconds{quantile="0.5"}']) == 2100
    assert values['tracer_window_source_reads{outcome="timeout"}'] == "1"
    assert values['tracer_service_memory_megabytes{service="worker",instance="worker-host:1"}'] == "210.5"
    assert not any(word in body for word in (PRIVATE, "INC-", "run-", "budget exhausted"))


def test_readiness_names_the_failed_dependency_and_nothing_else(
    tmp_path: Path, deployed: tuple[Engines, Engine], monkeypatch: pytest.MonkeyPatch
) -> None:
    engines, api = deployed
    with client_for(tmp_path, api) as client:
        assert client.get("/api/v1/readyz").json() == {"status": "ready", "failed": []}
        monkeypatch.setattr("tracer.db.health.REVISION", "9999")
        answer = client.get("/api/v1/readyz")
        assert (answer.status_code, answer.json()) == (503, {"status": "unready", "failed": ["schema"]})
        monkeypatch.undo()
        client.app.state.engine = create_engine("postgresql+psycopg://app_api:x@localhost:1/none")  # type: ignore[attr-defined]
        answer = client.get("/api/v1/readyz")
        assert (answer.status_code, answer.json()["failed"]) == (503, ["database"])
        assert client.get("/api/v1/healthz").status_code == 200
    settings = make_settings(tmp_path)
    gone = settings.model_copy(
        update={"mode": "live", "live": settings.live.model_copy(update={"root": tmp_path / "gone"})}
    )
    with TestClient(create_gateway(gone, GatewayService(gone, engines.gateway))) as client:
        assert client.get("/readyz").json()["failed"] == ["sources"]
        assert client.get("/healthz").status_code == 200
        assert client.post("/v1/prepare", json={"reads": []}).status_code == 401
        token = {"Authorization": f"Bearer {Settings().gateway_token.get_secret_value()}"}
        assert client.post("/v1/prepare", json={"reads": []}, headers=token).json() == {"started": 0}
        assert client.post("/v1/prepare", json={"reads": "x"}, headers=token).status_code == 400


def test_the_code_and_the_migrations_agree_on_the_schema(deployed: tuple[Engines, Engine]) -> None:
    assert schema_problem(deployed[1]) is None


def test_the_aggregates_stay_behind_their_functions(deployed: tuple[Engines, Engine]) -> None:
    engines, api = deployed
    for engine, statement in (
        (engines.worker, "select tracer_operations(1)"),
        (engines.gateway, "select tracer_operations(1)"),
        (api, "select * from service_health"),
        (engines.worker, "select * from service_health"),
        (api, "select tracer_report_health('x', '{}')"),
        (api, "select tracer_operations(0)"),
        (engines.worker, f"select tracer_report_health('x', '{json.dumps({'a': 'b' * 4100})}')"),
    ):
        with pytest.raises(DBAPIError), engine.begin() as connection:
            connection.exec_driver_sql(statement)

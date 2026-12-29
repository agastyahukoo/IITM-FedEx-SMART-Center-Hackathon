import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, create_engine, text
from sqlalchemy.exc import DBAPIError

from eval.inprocess import Engines, own_database, role_url
from tests.helpers import make_settings
from tests.test_api_core import login
from tests.test_tracer_project_access import MAPPING, PROJECTS
from tracer.api.app import create_app
from tracer.api.deps import ensure_reviewer
from tracer.db.access import as_run, as_session
from tracer.db.queue import claim_run
from tracer.db.tenant_access import configure

ENVIRONMENTS = ("production", "staging")
ROLES = {"north-read": "viewer", "north-ops": "operator", "north-review": "reviewer", "north": "owner"}
CAN_QUEUE = {"operator", "reviewer", "owner"}
CAN_REVIEW = {"reviewer", "owner"}
SCOPED = (
    "incidents",
    "signals",
    "incident_signals",
    "runs",
    "run_events",
    "run_scopes",
    "evidence",
    "evidence_reads",
    "resource_handles",
    "attempts",
    "derivations",
    "assets",
    "edges",
    "hypotheses",
    "claims",
    "claim_evidence",
    "packages",
    "usage",
    "review_events",
    "past_incidents",
    "aliases",
    "bundles",
    "live_projects",
    "findings",
)
CASES = [(project, environment) for project in PROJECTS for environment in ENVIRONMENTS]


def ident(project: str, environment: str) -> str:
    return f"{project}-{environment}"


def seed(engine: Engine) -> None:
    package = json.loads(Path("docs/example/package.json").read_text())
    package["fingerprint"] = "fp"
    with engine.begin() as connection:
        for project, environment in CASES:
            name = ident(project, environment)
            package["identity"] |= {"run_id": f"run-{name}", "incident_id": name, "revision": 1}
            values = {
                "i": name,
                "e": environment,
                "p": project,
                "r": f"run-{name}",
                "s": f"sig-{name}",
                "c": json.dumps(package),
            }
            for statement in (
                "insert into incidents (incident_id, environment, project_scope, status, current_revision)"
                " values (:i, :e, :p, 'awaiting_review', 1)",
                "insert into runs (run_id, incident_id, data_cutoff, status, lease_token, lease_expires_at)"
                " values (:r, :i, now(), 'running', 'seed', now() + interval '1 hour')",
                "select set_config('tracer.lease_token', 'seed', true)",
                "insert into packages (incident_id, revision, run_id, fingerprint, content)"
                " values (:i, 1, :r, 'fp', cast(:c as jsonb))",
                "update runs set status = 'completed', lease_token = null where run_id = :r",
                "insert into signals (signal_id, source, source_event_id, environment, project_scope, fired_at, rule,"
                " resource_ref) values (:s, 'monitor', 'same-event', :e, :p, now(), 'late', '{}')",
                "insert into incident_signals (incident_id, signal_id, grouping_reason)"
                " values (:i, :s, 'primary signal')",
                "insert into evidence (incident_id, evidence_id, run_id, capability, source_type, locator, locator_key,"
                " origin_key, retrieval_time, sha256) values (:i, 'E1', :r, 'x', 'x', '{}', 'same', 'same', now(), 'same')",
                "insert into run_events (run_id, seq, ts, stage, type, payload)"
                " values (:r, 1, now(), 'observe', 'note', '{}')",
                "insert into usage (run_id, data) values (:r, '{}')",
            ):
                connection.execute(text(statement), values)
            if environment == "production":
                for statement in (
                    "insert into bundles (bundle_handle, path, label, meta)"
                    " values ('bdl-' || cast(:i as text), :s, :s, jsonb_build_object('project', cast(:p as text)))",
                    "insert into live_projects (project) values (:p)",
                    "insert into findings (project, key, group_id, alert, status) values (:p, 'k', 'g', '{}', 'raised')",
                ):
                    connection.execute(text(statement), values)


@pytest.fixture(scope="module")
def tenants() -> Iterator[tuple[Engines, Engine]]:
    with own_database("tracer_matrix_test") as engines:
        name = engines.migrator.url.database
        assert name
        api = create_engine(role_url("app_api", name), pool_size=1, max_overflow=0)
        for org in MAPPING.organizations:
            for project in org.projects:
                for user in project.members:
                    ensure_reviewer(api, user, "correct horse")
        ensure_reviewer(api, "root", "correct horse", "admin")
        seed(engines.migrator)
        configure(engines.migrator, MAPPING, apply=True)
        yield engines, api
        api.dispose()


@pytest.fixture
def client(tenants: tuple[Engines, Engine], tmp_path: Path) -> TestClient:
    return TestClient(create_app(make_settings(tmp_path), tenants[1]))


def reads(incident: str) -> list[str]:
    return [
        f"incidents/{incident}",
        f"incidents/{incident}/packages/1",
        f"incidents/{incident}/evidence/E1",
        f"runs/run-{incident}/events",
        f"runs/run-{incident}/trace",
        f"runs/run-{incident}/usage",
    ]


@pytest.mark.parametrize("user", [*ROLES, "north-other", "root"])
def test_each_role_reads_only_its_projects(client: TestClient, user: str) -> None:
    login(client, user)
    mine = {"north-other": "north-inventory", "root": None}.get(user, "north-orders")
    expected = {ident(p, e) for p, e in CASES if p == mine}
    page = client.get("/api/v1/incidents/page").json()
    assert {r["incident_id"] for r in page["items"]} == expected
    assert (page["all_count"], page["pending_count"]) == (len(expected), len(expected))
    for project, environment in CASES:
        name = ident(project, environment)
        for path in reads(name):
            assert client.get(f"/api/v1/{path}").status_code == (200 if name in expected else 404), path
    assert [p["project"] for p in client.get("/api/v1/projects").json()] == ([mine] if mine else [])
    assert len(client.get("/api/v1/bundles").json()) == (1 if mine else 0)
    for environment in ENVIRONMENTS:
        rows = client.get("/api/v1/incidents", params={"environment": environment}).json()
        assert {r["environment"] for r in rows} == ({environment} if mine else set())


@pytest.mark.parametrize("user", ROLES)
def test_each_role_acts_only_as_its_membership_allows(
    client: TestClient, tenants: tuple[Engines, Engine], user: str
) -> None:
    csrf, role = login(client, user), ROLES[user]
    report = {"text": "the orders table is late today", "project": "north-orders"}
    allowed = client.post("/api/v1/reports", headers=csrf, json=report).status_code
    assert allowed == (202 if role in CAN_QUEUE else 404)
    for foreign in ("north-inventory", "south-orders"):
        answer = client.post("/api/v1/reports", headers=csrf, json=report | {"project": foreign})
        assert answer.status_code == 404
    decision = {
        "fingerprint": "fp",
        "expected_revision": 1,
        "idempotency_key": f"matrix-{user}",
        "decision": "request_more",
        "question": "Which run wrote the table?",
    }
    draft = {"evidence_id": "E1", "text": "select 1"}
    for project in ("north-inventory", "south-orders"):
        trial = f"/api/v1/incidents/{ident(project, 'production')}/packages/1/trial"
        answer = client.post(trial, headers=csrf, json=draft)
        assert answer.status_code == 404
    environment = "staging" if role == "owner" else "production"
    own = f"/api/v1/incidents/{ident('north-orders', environment)}/packages/1/review"
    assert client.post(own, headers=csrf, json=decision).status_code == (200 if role in CAN_REVIEW else 403)
    for project in ("north-inventory", "south-orders"):
        other = f"/api/v1/incidents/{ident(project, 'production')}/packages/1/review"
        assert client.post(other, headers=csrf, json=decision).status_code == 404
    with tenants[0].migrator.connect() as connection:
        touched = connection.scalars(
            text(
                "select distinct i.project_scope from review_events join incidents i using (incident_id)"
                " union select project_scope from incidents join runs using (incident_id) where runs.status = 'queued'"
            )
        ).all()
    assert set(touched) <= {"north-orders"}


def test_one_pooled_connection_never_carries_a_scope_between_sessions(
    client: TestClient, tenants: tuple[Engines, Engine], tmp_path: Path
) -> None:
    _, api = tenants
    other = TestClient(create_app(make_settings(tmp_path), api))
    login(client, "north-read")
    login(other, "south-read")
    tokens = [client.cookies["tracer_session"], other.cookies["tracer_session"]]
    for _ in range(3):
        for token, side in zip(tokens, ("north", "south"), strict=True):
            with as_session(api, token).connect() as connection:
                seen = connection.scalars(text("select distinct project_scope from incidents")).all()
            assert seen == [f"{side}-orders"]
            with api.connect() as connection:
                assert connection.scalar(text("select count(*) from incidents")) == 0


def test_every_scoped_table_is_closed_to_unscoped_service_roles(tenants: tuple[Engines, Engine]) -> None:
    engines, api = tenants
    name = engines.migrator.url.database
    assert name
    models = create_engine(role_url("app_models", name))
    with engines.migrator.connect() as connection:
        protected = set(
            connection.scalars(
                text(
                    "select relname from pg_class where relrowsecurity and relnamespace = 'public'::regnamespace"
                )
            )
        )
    assert set(SCOPED) <= protected
    try:
        for engine in (api, engines.worker, engines.gateway, models):
            for table in SCOPED:
                with engine.connect() as connection:
                    try:
                        assert connection.scalar(text(f"select count(*) from {table}")) == 0, table
                    except DBAPIError as error:
                        assert "permission denied" in str(error.orig)
    finally:
        models.dispose()


def test_a_lease_opens_one_run_and_nothing_else(tenants: tuple[Engines, Engine]) -> None:
    engines, _ = tenants
    with engines.migrator.begin() as connection:
        connection.execute(
            text(
                "insert into runs (run_id, incident_id, data_cutoff, deadline, status, created_at)"
                " values ('leased', 'south-orders-staging', now(), now(), 'queued', '2020-01-01')"
            )
        )
    lease = claim_run(engines.worker)
    assert lease and lease.run_id == "leased"
    for engine in (engines.worker, engines.gateway):
        with as_run(engine, "leased", lease.lease_token).connect() as connection:
            assert connection.scalars(text("select run_id from runs")).all() == ["leased"]
        with as_run(engine, "leased", "guessed-token").connect() as connection:
            assert connection.scalar(text("select count(*) from runs")) == 0
        with as_run(engine, "run-north-orders-production", lease.lease_token).connect() as connection:
            assert connection.scalar(text("select count(*) from runs")) == 0
    writes: list[tuple[str, dict[str, Any]]] = [
        ("update incidents set status = 'approved' where incident_id = 'north-orders-production'", {}),
        ("update runs set status = 'failed' where run_id = 'run-north-orders-production'", {}),
    ]
    with as_run(engines.worker, "leased", lease.lease_token).begin() as connection:
        for statement, values in writes:
            assert connection.execute(text(statement), values).rowcount == 0

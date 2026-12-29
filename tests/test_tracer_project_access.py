import hashlib
import json
import os
import subprocess
import sys
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, create_engine, text

from eval.generator.scenarios import Names, Scenario, build
from eval.inprocess import ADMIN_URL, Engines, InProcessGateway, own_database, role_url
from tests.helpers import make_settings
from tests.repair_kit import write_files
from tests.test_api_core import login, signed
from tests.test_investigate import make_deps
from tests.test_review import body
from tracer.api.app import create_app
from tracer.api.deps import ensure_reviewer
from tracer.common.timeutil import iso, utcnow
from tracer.db.access import as_run, as_session
from tracer.db.engine import make_engine
from tracer.db.queue import claim_run
from tracer.db.tenant_access import AccessMap, configure
from tracer.gateway.sanitise.aliases import MemoryAliasStore
from tracer.gateway.service import GatewayService
from tracer.worker.main import execute, finish

PROJECTS = ("north-orders", "north-inventory", "south-orders", "south-inventory")
MAPPING = AccessMap.model_validate(
    {
        "organizations": [
            {
                "key": side,
                "name": side,
                "projects": [
                    {
                        "key": project,
                        "name": project.split("-")[1],
                        "members": {
                            side: "owner",
                            f"{side}-ops": "operator",
                            f"{side}-read": "viewer",
                            f"{side}-review": "reviewer",
                        }
                        if project.endswith("orders")
                        else {f"{side}-other": "owner"},
                    }
                    for project in PROJECTS
                    if project.startswith(side)
                ],
            }
            for side in ("north", "south")
        ],
    }
)


@pytest.fixture
def tenant_db() -> Iterator[tuple[Engines, Engine]]:
    with own_database("tracer_project_test") as engines:
        database = engines.migrator.url.database
        assert database
        api = make_engine(role_url("app_api", database))
        for org in MAPPING.organizations:
            for project in org.projects:
                for user in project.members:
                    ensure_reviewer(api, user, "correct horse")
        yield engines, api
        api.dispose()


async def test_projects_scope_real_runs_review_and_database_roles(
    tenant_db: tuple[Engines, Engine], tmp_path: Path
) -> None:
    engines, api = tenant_db
    bundles = tmp_path / "bundles"
    names = Names()
    for project in PROJECTS:
        files = build(Scenario(project, names=replace(names, project=project), documented=True))
        if project.startswith("south"):
            files["manifest.json"]["environment"] = "staging"
            for row in files["alerts.json"]["alerts"] + files["pipeline_runs.json"]["runs"]:
                row["environment"] = "staging"
        write_files(bundles, project, files)
    settings = make_settings(bundles)
    configure(engines.migrator, MAPPING, apply=True)
    gateway = GatewayService(settings, engines.gateway, aliases=MemoryAliasStore())
    assert len(gateway.register_bundles()) == 4
    app = create_app(settings, api)
    started = {}
    handles = {}
    with TestClient(app) as client:
        for side in ("north", "south"):
            csrf = login(client, side)
            [bundle] = client.get("/api/v1/bundles").json()
            assert bundle["label"] == f"{side}-orders"
            handles[side] = bundle["bundle_handle"]
            result = client.post(f"/api/v1/bundles/{handles[side]}/runs", headers=csrf)
            assert result.status_code == 202, result.text
            started[side] = result.json()
        with api.connect() as connection:
            assert connection.scalar(text("select count(*) from incidents")) == 0
            assert connection.scalar(text("select count(*) from bundles")) == 0
        for side in ("north", "south"):
            lease = claim_run(engines.worker)
            assert lease and lease.run_id == started[side]["run_id"]
            with as_run(engines.worker, lease.run_id, lease.lease_token).connect() as connection:
                assert connection.scalars(text("select incident_id from incidents")).all() == [
                    lease.incident_id
                ]
            with engines.gateway.connect() as connection:
                assert connection.scalar(text("select count(*) from runs")) == 0
            with as_run(engines.gateway, lease.run_id, lease.lease_token).connect() as connection:
                assert connection.scalars(text("select run_id from runs")).all() == [lease.run_id]
            await execute(settings, engines.worker, InProcessGateway(gateway), make_deps(None), lease)
            finish(engines.worker, lease, "completed")
        for side, other in (("north", "south"), ("south", "north")):
            csrf = login(client, f"{side}-read")
            incident, run = started[side]["incident_id"], started[side]["run_id"]
            foreign, foreign_run = started[other]["incident_id"], started[other]["run_id"]
            assert {r["incident_id"] for r in client.get("/api/v1/incidents").json()} == {incident}
            assert client.get(f"/api/v1/incidents/{incident}/packages/1/report.html").status_code == 200
            package = client.get(f"/api/v1/incidents/{incident}/packages/1").json()
            assert package["observation"]["verdict"] == "REAL"
            assert client.get(f"/api/v1/runs/{run}/usage").status_code == 200
            assert client.get(f"/api/v1/runs/{run}/trace").status_code == 200
            for path in (
                f"incidents/{foreign}",
                f"incidents/{foreign}/packages/1",
                f"incidents/{foreign}/packages/1/report.md",
                f"incidents/{foreign}/evidence/E1",
                f"runs/{foreign_run}/trace",
                f"runs/{foreign_run}/events",
                f"runs/{foreign_run}/usage",
            ):
                assert client.get(f"/api/v1/{path}").status_code == 404, path
            assert client.post(f"/api/v1/bundles/{handles[other]}/runs", headers=csrf).status_code == 404
            assert client.post(f"/api/v1/bundles/{handles[side]}/runs", headers=csrf).status_code == 404
            review = f"/api/v1/incidents/{incident}/packages/1/review"
            assert client.post(review, headers=csrf, json=body(package, "review-same-key")).status_code == 403
            csrf = login(client, f"{side}-review")
            assert client.post(review, headers=csrf, json=body(package, "review-same-key")).status_code == 200
        csrf = login(client, "north-ops")
        assert client.post(f"/api/v1/bundles/{handles['north']}/runs", headers=csrf).status_code == 202
        token = client.cookies.get("tracer_session")
        assert token
        with as_session(api, token).connect() as connection:
            assert connection.scalar(text("select count(*) from incidents")) == 2
        with engines.migrator.begin() as connection:
            connection.execute(
                text(
                    "delete from project_memberships where reviewer_id ="
                    " (select reviewer_id from reviewers where username = 'north-ops')"
                )
            )
        assert client.get("/api/v1/incidents").json() == []
        assert client.get("/api/v1/models/active").status_code == 403


def test_filters_and_cursor_see_old_critical_incident_without_foreign_counts(
    tenant_db: tuple[Engines, Engine], tmp_path: Path
) -> None:
    engines, api = tenant_db
    with engines.migrator.begin() as connection:
        connection.execute(
            text(
                "insert into incidents (incident_id, environment, project_scope, status, created_at, summary)"
                " values ('urgent-old', 'production','north-orders','awaiting_review','2020-01-01',"
                ' \'{"severity":"S1","asset":"orders old critical"}\')'
            )
        )
        connection.execute(
            text(
                "insert into incidents (incident_id, environment, project_scope, status, created_at, summary)"
                " select 'later-' || n,'production','north-orders','approved','2022-01-01','{\"severity\":\"S3\"}'"
                " from generate_series(1, 230) n"
            )
        )
        connection.execute(
            text(
                "insert into incidents (incident_id, environment, project_scope, status)"
                " values ('foreign','production','north-inventory','awaiting_review')"
            )
        )
    configure(engines.migrator, MAPPING, apply=True)
    with TestClient(create_app(make_settings(tmp_path), api)) as client:
        login(client, "north")
        page = client.get("/api/v1/incidents/page?view=pending&search=critical").json()
        assert page["all_count"] == 231 and page["pending_count"] == 1
        assert [row["incident_id"] for row in page["items"]] == ["urgent-old"]
        first = client.get("/api/v1/incidents/page?limit=4").json()
        second = client.get(
            "/api/v1/incidents/page", params={"limit": 4, "cursor": first["next_cursor"]}
        ).json()
        assert [r["incident_id"] for r in first["items"]] == [
            "urgent-old",
            "later-1",
            "later-10",
            "later-100",
        ]
        assert [r["incident_id"] for r in second["items"]] == [
            "later-101",
            "later-102",
            "later-103",
            "later-104",
        ]
        assert client.get("/api/v1/incidents/page?cursor=invalid").status_code == 422


def test_activation_rejects_unmapped_legacy_incidents_atomically(tenant_db: tuple[Engines, Engine]) -> None:
    engines, _ = tenant_db
    with engines.migrator.begin() as connection:
        connection.execute(
            text(
                "insert into incidents (incident_id, environment, project_scope)"
                " values ('legacy','production','unmapped')"
            )
        )
    with pytest.raises(ValueError, match="explicit project mapping"):
        configure(engines.migrator, MAPPING, apply=True)
    with engines.migrator.connect() as connection:
        assert not connection.scalar(text("select tracer_enforced()"))
        assert not connection.scalar(text("select count(*) from projects"))


def test_upgrade_preserves_legacy_package_and_review_history(tenant_db: tuple[Engines, Engine]) -> None:
    engines, api = tenant_db
    database = engines.migrator.url.database
    assert database
    env = {**os.environ, "TRACER_MIGRATE_URL": role_url("migrator", database)}
    subprocess.run([sys.executable, "-m", "alembic", "downgrade", "0005"], check=True, env=env)
    with engines.migrator.begin() as connection:
        connection.execute(
            text(
                "insert into incidents (incident_id, project_scope, environment) values ('legacy','north-orders','production')"
            )
        )
        connection.execute(
            text(
                "insert into runs (run_id, incident_id, data_cutoff, status, lease_token, lease_expires_at)"
                " values ('old-run','legacy',now(),'running','old-lease',now() + interval '1 hour')"
            )
        )
        connection.execute(text("select set_config('tracer.lease_token', 'old-lease', true)"))
        connection.execute(
            text(
                "insert into packages (incident_id, revision, run_id, fingerprint, content)"
                " values ('legacy',1,'old-run','legacy-fingerprint','{\"evidence\": [], \"report\": \"legacy\"}')"
            )
        )
        reviewer = connection.scalar(text("select reviewer_id from reviewers where username = 'north'"))
        connection.execute(
            text(
                "insert into review_events (incident_id, revision, fingerprint, decision, reviewer_id, idempotency_key)"
                " values ('legacy',1,'legacy-fingerprint','approve',:reviewer,'legacy-key')"
            ),
            {"reviewer": reviewer},
        )
        old_package = connection.execute(text("select fingerprint, content::text from packages")).one()
        old_review = connection.execute(
            text("select decision, fingerprint, idempotency_key from review_events")
        ).one()
    subprocess.run([sys.executable, "-m", "alembic", "upgrade", "head"], check=True, env=env)
    backup = f"{database}_backup"
    engines.migrator.dispose()
    api.dispose()
    admin = create_engine(ADMIN_URL, isolation_level="AUTOCOMMIT")
    with admin.connect() as connection:
        connection.exec_driver_sql(f'create database "{backup}" template "{database}"')
    recovered = create_engine(role_url("migrator", backup))
    try:
        configure(engines.migrator, MAPPING, apply=True)
        rollback = subprocess.run(
            [sys.executable, "-m", "alembic", "downgrade", "0005"], env=env, capture_output=True
        )
        assert rollback.returncode != 0 and b"pre-activation backup" in rollback.stderr
        for engine, activated in ((engines.migrator, True), (recovered, False)):
            with engine.connect() as connection:
                assert connection.scalar(text("select tracer_enforced()")) is activated
                assert (
                    connection.execute(text("select fingerprint, content::text from packages")).one()
                    == old_package
                )
                assert (
                    connection.execute(
                        text("select decision, fingerprint, idempotency_key from review_events")
                    ).one()
                    == old_review
                )
                assert connection.scalar(text("select count(*) from workspace_access_events")) == int(
                    activated
                )
    finally:
        recovered.dispose()
        with admin.connect() as connection:
            connection.exec_driver_sql(f'drop database "{backup}"')
        admin.dispose()


def test_signed_intake_cannot_select_another_project(
    tenant_db: tuple[Engines, Engine], tmp_path: Path
) -> None:
    engines, api = tenant_db
    mapping = MAPPING.model_copy(deep=True)
    secret = "dev-webhook-secret"
    mapping.organizations[0].projects[0].intake_digest = hashlib.sha256(secret.encode()).hexdigest()
    configure(engines.migrator, mapping, apply=True)
    settings = make_settings(tmp_path, webhook={"project": "north-orders"})
    with TestClient(create_app(settings, api)) as client:
        event = {
            "source_event_id": "project-bound-event",
            "fired_at": "2026-12-14T09:30:00Z",
            "rule": "task_failed",
            "resource": {"name": "load_orders", "type": "task"},
            "environment": "production",
        }
        for project, expected in (("south-orders", 404), ("north-orders", 202)):
            payload = json.dumps({**event, "project": project}).encode()
            response = client.post(
                "/api/v1/alerts", content=payload, headers=signed(secret, payload, iso(utcnow()))
            )
            assert response.status_code == expected, response.text
    with engines.migrator.connect() as connection:
        assert connection.scalars(text("select project_scope from incidents")).all() == ["north-orders"]

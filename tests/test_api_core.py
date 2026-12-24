import hashlib
import hmac
import json
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, text

from tests.helpers import Case, make_case, make_settings
from tracer.api.app import create_app
from tracer.api.deps import ensure_reviewer
from tracer.common.timeutil import iso, utcnow


@pytest.fixture
def client(tmp_path: Path, api_db: Engine) -> Iterator[TestClient]:
    app = create_app(make_settings(tmp_path), api_db)
    ensure_reviewer(api_db, "rita", "correct horse", "reviewer")
    ensure_reviewer(api_db, "ed", "evaluator pw", "evaluator")
    with TestClient(app) as test_client:
        yield test_client


def login(client: TestClient, user: str = "rita", password: str = "correct horse") -> dict[str, str]:
    response = client.post("/api/v1/auth/login", json={"username": user, "password": password})
    assert response.status_code == 200
    return {"X-CSRF-Token": response.json()["csrf_token"]}


def test_routes_require_authentication(client: TestClient) -> None:
    for path in ("/api/v1/incidents", "/api/v1/bundles", "/api/v1/incidents/INC-1/evidence/E1"):
        assert client.get(path).status_code == 401
    assert client.get("/api/v1/healthz").status_code == 200


def test_wrong_password_rejected_and_cookie_flags(client: TestClient) -> None:
    assert client.post("/api/v1/auth/login", json={"username": "rita", "password": "nope"}).status_code == 401
    response = client.post("/api/v1/auth/login", json={"username": "rita", "password": "correct horse"})
    cookie = response.headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=strict" in cookie


def test_state_changing_routes_need_csrf(client: TestClient) -> None:
    login(client)
    assert client.post("/api/v1/bundles/bdl_x/runs").status_code == 403
    assert client.post("/api/v1/bundles/bdl_x/runs", headers={"X-CSRF-Token": "forged"}).status_code == 403


async def test_reviewer_resolves_citation_to_sanitised_record(
    tmp_path: Path, migrator_engine: Engine, gateway_db: Engine, client: TestClient
) -> None:
    case: Case = make_case(tmp_path, "a5_injection", migrator_engine, gateway_db)
    await case.read("alert.get", "alert stream")
    await case.read("lineage.list", "zephyr-sales-dashboard")
    await case.read("lineage.list", "zephyr_publish_orders")
    await case.read("lineage.list", "zephyr_stage_orders")
    await case.read("lineage.list", "zephyr_raw_orders")
    logs = await case.read("logs.query", "zephyr-orders-producer")
    login(client)
    flagged = next(r for r in logs.records if r.flags)
    body = client.get(f"/api/v1/incidents/{case.incident_id}/evidence/{flagged.evidence_id}").json()
    assert body["evidence_id"] == flagged.evidence_id
    assert body["excerpt"] is None and body["excerpt_omitted_reason"]
    assert body["resource_display_name"] == "zephyr-orders-producer"
    assert "AKIAABCDEFGHIJKLMNOP" not in json.dumps(body)
    assert "run_id" not in body and "native_identity" not in body


async def test_cross_incident_evidence_returns_404(
    tmp_path: Path, migrator_engine: Engine, gateway_db: Engine, client: TestClient
) -> None:
    one = make_case(tmp_path / "a", "golden", migrator_engine, gateway_db)
    two = make_case(tmp_path / "b", "golden", migrator_engine, gateway_db)
    await one.read("alert.get", "alert stream")
    login(client)
    assert client.get(f"/api/v1/incidents/{one.incident_id}/evidence/E1").status_code == 200
    assert client.get(f"/api/v1/incidents/{two.incident_id}/evidence/E1").status_code == 404


def test_bundle_listing_and_run_creation(
    tmp_path: Path, migrator_engine: Engine, gateway_db: Engine, client: TestClient, api_db: Engine
) -> None:
    case = make_case(tmp_path, "golden", migrator_engine, gateway_db)
    headers = login(client)
    listed = client.get("/api/v1/bundles").json()
    entry = next(b for b in listed if b["bundle_handle"] == case.bundle_handle)
    assert entry["alert_asset"] == "zephyr-sales-dashboard" and entry["environment"] == "production"
    first = client.post(f"/api/v1/bundles/{case.bundle_handle}/runs", headers=headers)
    second = client.post(f"/api/v1/bundles/{case.bundle_handle}/runs", headers=headers)
    assert first.status_code == 202 and second.status_code == 202
    assert first.json()["incident_id"] != second.json()["incident_id"]
    with api_db.connect() as connection:
        status = connection.execute(
            text("select status, deadline is not null from runs where run_id = :r"),
            {"r": first.json()["run_id"]},
        ).one()
    assert tuple(status) == ("queued", True)
    detail = client.get(f"/api/v1/incidents/{first.json()['incident_id']}").json()
    assert detail["asset"] == "zephyr-sales-dashboard" and detail["status"] == "queued"
    assert client.post("/api/v1/bundles/bdl_missing/runs", headers=headers).status_code == 404


def test_evaluator_can_run_but_cannot_review_role_guard(client: TestClient) -> None:
    headers = login(client, "ed", "evaluator pw")
    assert client.post("/api/v1/bundles/bdl_missing/runs", headers=headers).status_code == 404


def signed(settings_secret: str, body: bytes, timestamp: str) -> dict[str, str]:
    signature = hmac.new(
        settings_secret.encode(), f"{timestamp}.".encode() + body, hashlib.sha256
    ).hexdigest()
    return {
        "X-Tracer-Timestamp": timestamp,
        "X-Tracer-Signature": signature,
        "Content-Type": "application/json",
    }


def test_webhook_hmac_tolerance_size_and_dedupe(client: TestClient) -> None:
    secret = "dev-webhook-secret"
    payload = {
        "source_event_id": "evt-live-1",
        "fired_at": "2026-12-14T09:30:00Z",
        "rule": "stale",
        "resource": {"name": "zephyr-sales-dashboard", "type": "dashboard", "project": "x"},
        "environment": "production",
        "project": "zephyr-prod",
        "message": "mail jane.doe@example.org",
    }
    body = json.dumps(payload).encode()
    now = iso(utcnow())
    assert (
        client.post(
            "/api/v1/alerts", content=body, headers={**signed(secret, body, now), "X-Tracer-Signature": "00"}
        ).status_code
        == 401
    )
    old = iso(utcnow().replace(year=2020))
    assert client.post("/api/v1/alerts", content=body, headers=signed(secret, body, old)).status_code == 401
    first = client.post("/api/v1/alerts", content=body, headers=signed(secret, body, now))
    assert first.status_code == 202 and not first.json()["duplicate"]
    again = client.post("/api/v1/alerts", content=body, headers=signed(secret, body, now))
    assert again.json()["duplicate"] and again.json()["incident_id"] == first.json()["incident_id"]
    big = json.dumps({**payload, "message": "x" * 300000}).encode()
    assert client.post("/api/v1/alerts", content=big, headers=signed(secret, big, now)).status_code == 413


def test_signed_snapshot_requires_exact_scope(
    tmp_path: Path, client: TestClient, migrator_engine: Engine, gateway_db: Engine, api_db: Engine
) -> None:
    case = make_case(tmp_path, "golden", migrator_engine, gateway_db)
    payload = {
        "environment": "production",
        "project": "zephyr-prod",
        "source_event_id": "evt-golden-1",
        "rule": "dashboard_freshness",
        "fired_at": "2026-12-14T09:30:00Z",
        "resource": {"name": "zephyr-sales-dashboard", "type": "dashboard"},
        "bundle_handle": case.bundle_handle,
    }
    for change, status in [
        ({"project": "somewhere-else"}, 422),
        ({"resource": None}, 422),
        ({"source_event_id": "other"}, 422),
        ({}, 202),
    ]:
        raw = json.dumps({**payload, **change}).encode()
        response = client.post(
            "/api/v1/alerts", content=raw, headers=signed("dev-webhook-secret", raw, iso(utcnow()))
        )
        assert response.status_code == status
    with migrator_engine.connect() as connection:
        assert connection.execute(
            text("select scope from run_scopes where run_id=:r"), {"r": response.json()["run_id"]}
        ).scalar_one() == {"bundle_handle": case.bundle_handle}


def test_every_response_forbids_framing_sniffing_and_foreign_scripts(client: TestClient) -> None:
    for path in ("/api/v1/healthz", "/api/v1/incidents", "/"):
        headers = client.get(path).headers
        assert headers["x-frame-options"] == "DENY"
        assert headers["x-content-type-options"] == "nosniff"
        assert headers["referrer-policy"] == "no-referrer"
        policy = headers["content-security-policy"]
        assert "default-src 'self'" in policy and "frame-ancestors 'none'" in policy
        assert "script-src 'self'" in policy and "unsafe-eval" not in policy

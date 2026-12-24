import hashlib
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, text

from tests.helpers import ROOT, make_settings
from tests.test_api_core import login
from tests.test_review import body, published
from tracer.api.app import create_app
from tracer.api.deps import ensure_reviewer

SOURCE = ROOT / "eval/cases/golden_documented"


def digest(folder: Path) -> str:
    h = hashlib.sha256()
    for path in sorted(p for p in folder.rglob("*") if p.is_file()):
        h.update(str(path.relative_to(folder)).encode() + path.read_bytes())
    return h.hexdigest()


@pytest.fixture
def client(tmp_path: Path, api_db: Engine) -> Iterator[TestClient]:
    ensure_reviewer(api_db, "rita", "correct horse", "reviewer")
    with TestClient(create_app(make_settings(tmp_path), api_db)) as test_client:
        yield test_client


@pytest.mark.parametrize(
    ("decision", "extra", "state"),
    [
        ("approve", {}, "approved"),
        ("reject", {"reason": "the evidence does not support the change"}, "rejected"),
        ("request_more", {"question": "Was the reader deployed before the failure?"}, "more_requested"),
    ],
)
async def test_each_level2_decision_on_its_own_copy_leaves_the_fix_unapplied_and_inputs_unchanged(
    tmp_path: Path,
    client: TestClient,
    migrator_engine: Engine,
    gateway_db: Engine,
    worker_db: Engine,
    decision: str,
    extra: dict[str, str],
    state: str,
) -> None:
    before = digest(SOURCE)
    content = await published(tmp_path, migrator_engine, gateway_db, worker_db)
    incident = content["identity"]["incident_id"]
    url = f"/api/v1/incidents/{incident}/packages/1/review"
    assert content["review"]["decision_state"] == "awaiting_review"
    assert content["recommendation"]["status"] == "proposed_not_applied"
    assert client.post(url, json=body(content, f"key-{decision}-anon", decision, **extra)).status_code == 401
    csrf = login(client)
    assert (
        client.post(url, json=body(content, f"key-{decision}-nocsrf", decision, **extra)).status_code == 403
    )
    stale = {**body(content, f"key-{decision}-stale", decision, **extra), "fingerprint": "1" * 64}
    assert client.post(url, json=stale, headers=csrf).status_code == 409
    first = client.post(url, json=body(content, f"key-{decision}-0001", decision, **extra), headers=csrf)
    assert first.status_code == 200, first.text
    again = client.post(url, json=body(content, f"key-{decision}-0001", decision, **extra), headers=csrf)
    assert again.json()["replayed"] is True
    other = "reject" if decision != "reject" else "approve"
    conflicting = body(content, f"key-{decision}-0002", other, reason="changed my mind")
    assert client.post(url, json=conflicting, headers=csrf).status_code == 409
    package = client.get(f"/api/v1/incidents/{incident}/packages/1").json()
    assert package["review"]["decision_state"] == state
    with migrator_engine.connect() as connection:
        statuses = {r[0] for r in connection.execute(text("select distinct status from incidents"))}
        linked = connection.execute(
            text("select count(*) from runs where incident_id = :i and parent_run_id is not null"),
            {"i": incident},
        ).scalar_one()
    assert "applied" not in statuses
    assert linked == (1 if decision == "request_more" else 0)
    assert digest(SOURCE) == before

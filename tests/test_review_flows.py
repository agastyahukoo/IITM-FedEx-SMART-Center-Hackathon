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


async def test_an_edited_file_is_tried_for_an_editor_and_nothing_is_stored(
    tmp_path: Path, client: TestClient, migrator_engine: Engine, gateway_db: Engine, worker_db: Engine
) -> None:
    before = digest(SOURCE)
    content = await published(tmp_path, migrator_engine, gateway_db, worker_db)
    incident = content["identity"]["incident_id"]
    url = f"/api/v1/incidents/{incident}/packages/1/trial"
    change = content["recommendation"]["proposed_change"]
    code = next(e for e in content["evidence"]["records"] if e["source_type"] == "repo_file")
    lines = sorted(code["values"]["lines"].items(), key=lambda pair: int(pair[0]))
    edits = [line for line in change["diff"].splitlines() if not line.startswith(("---", "+++"))]
    was, now = (next(line[1:] for line in edits if line.startswith(sign)) for sign in "-+")
    draft = "\n".join(line for _, line in lines).replace(was, now)
    sent = {"evidence_id": code["evidence_id"], "text": draft}
    assert client.post(url, json=sent).status_code == 401
    csrf = login(client)
    assert client.post(url, json=sent).status_code == 403

    def stored() -> list[int]:
        with migrator_engine.connect() as connection:
            return [
                connection.execute(text(f"select count(*) from {table}")).scalar_one()
                for table in ("packages", "runs", "review_events")
            ]

    held, shown = stored(), client.get(f"/api/v1/incidents/{incident}/packages/1").json()
    answer = client.post(url, json=sent, headers=csrf)
    assert answer.status_code == 200, answer.text
    assert answer.json()["status"] == "confirmed", answer.text
    missing = client.post(url.replace("packages/1/", "packages/9/"), json=sent, headers=csrf)
    assert missing.status_code == 404
    assert client.post(url, json={**sent, "text": "x" * 200_001}, headers=csrf).status_code == 422
    assert stored() == held
    assert client.get(f"/api/v1/incidents/{incident}/packages/1").json() == shown
    assert digest(SOURCE) == before

import json
import shutil
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, text

from eval.inprocess import InProcessGateway
from tests.helpers import make_settings, write_bundle
from tests.test_api_core import signed
from tests.test_investigate import make_deps
from tracer.api.app import create_app
from tracer.common.settings import Settings
from tracer.common.timeutil import iso, utcnow
from tracer.db.queue import claim_run
from tracer.gateway.collect import CollectionError, collect, source_for
from tracer.gateway.sanitise.aliases import MemoryAliasStore
from tracer.gateway.service import GatewayService
from tracer.worker.main import execute

PROJECT = "zephyr-prod"
ALERT = {
    "environment": "production",
    "project": PROJECT,
    "source": "monitoring",
    "rule": "task_failed",
    "fired_at": "2026-12-14T09:03:00Z",
    "resource": {"name": "zephyr_stage_orders", "type": "task"},
    "message": "task zephyr_stage_orders failed for batch 09:00",
}


@pytest.fixture
def platform(tmp_path: Path) -> Path:
    bundle = write_bundle(tmp_path / "recorded", "golden")
    source = tmp_path / "platform"
    shutil.copytree(bundle, source)
    (source / "manifest.json").unlink()
    return source


def live_settings(tmp_path: Path, sources: dict[str, Path]) -> Settings:
    return make_settings(tmp_path / "bundles", live={"sources": sources, "snapshots": tmp_path / "snapshots"})


def send(settings: Settings, api_db: Engine, migrator: Engine, alert: dict[str, Any]) -> str:
    with migrator.begin() as connection:
        connection.execute(text("update runs set status = 'completed' where status in ('queued', 'running')"))
    raw = json.dumps(alert).encode()
    with TestClient(create_app(settings, api_db)) as client:
        response = client.post(
            "/api/v1/alerts", content=raw, headers=signed("dev-webhook-secret", raw, iso(utcnow()))
        )
    assert response.status_code == 202
    return str(response.json()["run_id"])


async def investigate(
    settings: Settings, worker_db: Engine, gateway_db: Engine, migrator: Engine
) -> dict[str, Any]:
    run = claim_run(worker_db)
    assert run is not None
    service = GatewayService(settings, gateway_db, aliases=MemoryAliasStore())
    await execute(settings, worker_db, InProcessGateway(service), make_deps(None), run)
    with migrator.connect() as connection:
        return dict(
            connection.execute(
                text("select content from packages where incident_id = :i"), {"i": run.incident_id}
            ).scalar_one()
        )


async def test_alert_without_a_snapshot_collects_its_evidence_and_is_diagnosed(
    tmp_path: Path,
    platform: Path,
    api_db: Engine,
    worker_db: Engine,
    gateway_db: Engine,
    migrator_engine: Engine,
) -> None:
    settings = live_settings(tmp_path, {PROJECT: platform})
    run_id = send(
        settings, api_db, migrator_engine, {**ALERT, "source_event_id": f"evt-live-{utcnow().timestamp()}"}
    )
    package = await investigate(settings, worker_db, gateway_db, migrator_engine)
    source = package["identity"]["input_source"]
    assert source["mode"] == "live_collection" and source["snapshot"] == run_id
    assert source["files"] > 5 and len(source["digest"]) == 64
    assert package["observation"]["verdict"] == "REAL"
    assert package["observation"]["locations"]["first_failing_component"] == "zephyr_stage_orders"
    assert sum(package["run_declaration"]["source_calls"].values()) > 10
    snapshot = tmp_path / "snapshots" / run_id
    assert all(not p.stat().st_mode & 0o222 for p in snapshot.rglob("*") if p.is_file())
    recorded = json.loads((snapshot / "collection.json").read_text())
    assert {f["path"] for f in recorded["files"]} == {
        str(p.relative_to(platform)) for p in platform.rglob("*") if p.is_file()
    }
    with migrator_engine.connect() as connection:
        types = (
            connection.execute(text("select type from run_events where run_id = :r"), {"r": run_id})
            .scalars()
            .all()
        )
    assert "source_collected" in types


async def test_alert_for_a_project_without_a_source_stays_inconclusive_and_says_why(
    tmp_path: Path,
    platform: Path,
    api_db: Engine,
    worker_db: Engine,
    gateway_db: Engine,
    migrator_engine: Engine,
) -> None:
    settings = live_settings(tmp_path, {"another-project": platform})
    send(settings, api_db, migrator_engine, {**ALERT, "source_event_id": f"evt-none-{utcnow().timestamp()}"})
    package = await investigate(settings, worker_db, gateway_db, migrator_engine)
    assert package["observation"]["verdict"] == "INCONCLUSIVE"
    assert package["identity"]["input_source"]["mode"] == "none"
    assert any(
        f"no live source is configured for project {PROJECT}" in g
        for g in package["investigation"]["coverage_gaps"]
    )


def test_collection_reads_only_regular_files_and_respects_its_limits(tmp_path: Path, platform: Path) -> None:
    (platform / "linked.json").symlink_to(platform / "alerts.json")
    (platform / ".hidden").write_text("{}")
    scope = {"project": PROJECT, "environment": "production", "alert": {**ALERT, "source_event_id": "evt-x"}}
    config = live_settings(tmp_path, {PROJECT: platform}).live
    folder = collect(config, "run_limits", scope)
    paths = {f["path"] for f in json.loads((folder / "collection.json").read_text())["files"]}
    assert "linked.json" not in paths and ".hidden" not in paths
    manifest = json.loads((folder / "manifest.json").read_text())
    alerts = json.loads((folder / "alerts.json").read_text())["alerts"]
    assert manifest["primary_alert"] == alerts[-1]["alert_id"] and alerts[-1]["source_event_id"] == "evt-x"
    assert collect(config, "run_limits", scope) == folder
    tight = config.model_copy(update={"max_files": 2})
    with pytest.raises(CollectionError, match="more than 2 files"):
        collect(tight, "run_other", scope)


def test_project_names_cannot_leave_the_source_root(tmp_path: Path, platform: Path) -> None:
    config = make_settings(tmp_path, live={"root": platform.parent}).live
    assert source_for(config, "platform") == platform
    assert source_for(config, "../platform") is None
    assert source_for(config, "missing") is None


LIVE = Path(__file__).resolve().parent.parent / "eval/repair/live"


def metrics_alert(threshold: object) -> dict[str, Any]:
    alert = json.loads((LIVE / "metrics_alert.json").read_text())
    alert["threshold"] = threshold
    alert["source_event_id"] = f"evt-metrics-{threshold}-{utcnow().timestamp()}"
    return dict(alert)


@pytest.mark.parametrize("threshold", ["below 50", 50])
async def test_one_signed_metrics_alert_seeds_collection_and_finds_the_drop(
    tmp_path: Path,
    api_db: Engine,
    worker_db: Engine,
    gateway_db: Engine,
    migrator_engine: Engine,
    threshold: object,
) -> None:
    source = LIVE / "sources" / "north"
    before = {p.name: p.read_bytes() for p in source.iterdir()}
    settings = live_settings(tmp_path, {"north": source})
    alert = metrics_alert(threshold)
    run_id = send(settings, api_db, migrator_engine, alert)
    package = await investigate(settings, worker_db, gateway_db, migrator_engine)
    assert {p.name: p.read_bytes() for p in source.iterdir()} == before
    assert not (source / "alerts.json").exists()
    assert package["identity"]["input_source"]["mode"] == "live_collection"
    assert package["identity"]["input_source"]["snapshot"] == run_id
    assert package["observation"]["verdict"] == "REAL"
    [check] = [d for d in package["evidence"]["derivations"] if d["kind"] == "metric_threshold"]
    assert check["parameters"]["comparator"] == "below" and check["parameters"]["threshold"] == 50
    assert check["result"]["observed"] == 0 and check["result"]["flagged"] is True
    [primary] = [
        r
        for r in package["evidence"]["records"]
        if r["capability"] == "alert.get" and r["values"].get("source_event_id") == alert["source_event_id"]
    ]
    assert primary["values"]["metric"] == "row_count" and primary["values"]["comparator"] == "below"
    with migrator_engine.connect() as connection:
        stored = connection.execute(
            text("select payload_sanitised from signals where source_event_id = :e"),
            {"e": alert["source_event_id"]},
        ).scalar_one()
    assert stored["metric"] == "row_count" and stored["comparator"] == "below"
    assert stored["threshold"] == threshold


async def test_an_unreadable_source_gives_a_reviewable_inconclusive_package(
    tmp_path: Path, api_db: Engine, worker_db: Engine, gateway_db: Engine, migrator_engine: Engine
) -> None:
    source = tmp_path / "unreadable"
    source.mkdir()
    (source / "notes.bin").write_bytes(b"\x00\x01 not an export")
    settings = live_settings(tmp_path, {"north": source})
    send(settings, api_db, migrator_engine, metrics_alert("below 50"))
    package = await investigate(settings, worker_db, gateway_db, migrator_engine)
    assert package["observation"]["verdict"] == "INCONCLUSIVE"
    assert package["identity"]["input_source"]["mode"] in {"none", "live_collection"}
    assert package["investigation"]["coverage_gaps"]
    assert package["review"]["decision_state"] == "awaiting_review"

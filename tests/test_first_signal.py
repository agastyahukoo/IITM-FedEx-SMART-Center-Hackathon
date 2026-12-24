import json
import shutil
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, text

from tests.helpers import ROOT, make_settings
from tests.test_api_core import login, signed
from tests.test_live_collection import investigate
from tracer.api.app import create_app
from tracer.api.deps import hasher
from tracer.api.intake import raise_findings
from tracer.common.settings import Settings
from tracer.common.timeutil import iso, parse_ts, utcnow
from tracer.gateway.service import GatewayService
from tracer.gateway.watch import look
from tracer.ingest.convert import convert
from tracer.ingest.formats import Collected
from tracer.ingest.told import subject, ticket

GOLDEN = ROOT / "eval/cases/golden"
NAMES = {
    "orion-sales-dashboard": "dashboard",
    "orion_stage_orders": "task",
    "orion_publish_orders": "task",
    "orion_orders_pipeline": "pipeline",
    "orion-stock-dashboard": "dashboard",
}


@pytest.mark.parametrize(
    ("words", "expected"),
    [
        ("orion_stage_orders keeps failing", "orion_stage_orders"),
        ("The Orion sales dashboard has not refreshed", "orion-sales-dashboard"),
        ("our sales dashboard is stale", "orion-sales-dashboard"),
        ("the orders pipelines stopped", "orion_orders_pipeline"),
        ("a dashboard looks wrong", None),
        ("orion is slow today", None),
        ("people see odd numbers", None),
    ],
)
def test_words_point_at_one_component_or_at_none(words: str, expected: str | None) -> None:
    assert subject(words, NAMES, set()) == expected


@pytest.mark.parametrize(
    "data",
    [
        {
            "key": "OPS-7",
            "fields": {
                "summary": "Sales dashboard is stale",
                "description": "Shows old data",
                "created": "2026-12-14T09:31:00Z",
                "priority": {"name": "High"},
                "components": [{"name": "orion-sales-dashboard"}],
            },
        },
        {
            "result": {
                "number": "INC001",
                "short_description": "Sales dashboard is stale",
                "opened_at": "2026-12-14 09:31:00",
                "priority": "High",
                "cmdb_ci": {"display_value": "orion-sales-dashboard"},
            }
        },
    ],
)
def test_a_ticket_is_read_as_words_with_a_time(data: dict[str, Any]) -> None:
    into = Collected()
    assert ticket(data, into)
    assert "orion-sales-dashboard" in into.readme and into.told_severity == "High"
    assert into.told_at == ["2026-12-14T09:31:00Z"]


@pytest.mark.parametrize(
    "data",
    [
        {"title": "Fix rounding", "body": "x", "merged_at": "2026-12-14T09:31:00Z", "sha": "abc"},
        {"summary": "closed one", "description": "x", "closed_at": "2026-12-14T09:31:00Z"},
        {"title": "no detail and no time"},
        [1, 2],
    ],
)
def test_changes_and_closed_incidents_are_not_tickets(data: Any) -> None:
    assert not ticket(data, Collected())


def evidence_without_alert(tmp_path: Path) -> Path:
    folder = tmp_path / "evidence"
    folder.mkdir()
    for item in GOLDEN.iterdir():
        if item.name not in {"manifest.json", "alerts.json"}:
            (shutil.copytree if item.is_dir() else shutil.copyfile)(item, folder / item.name)
    return folder


def imported(folder: Path, tmp_path: Path, **options: Any) -> tuple[dict[str, Any], dict[str, Any]]:
    manifest = convert(folder, tmp_path / "bundle", **options)
    alerts = json.loads((tmp_path / "bundle/alerts.json").read_text())["alerts"]
    return next(a for a in alerts if a["alert_id"] == manifest["primary_alert"]), manifest


def test_a_description_beside_the_records_becomes_the_first_signal(tmp_path: Path) -> None:
    folder = evidence_without_alert(tmp_path)
    (folder / "incident.txt").write_text("Finance say the sales dashboard shows old numbers")
    alert, manifest = imported(folder, tmp_path)
    assert alert["rule"] == "reported"
    assert alert["resource"] == {"name": "zephyr-sales-dashboard", "type": "dashboard"}
    assert any("gives no date" in n for n in manifest["import_notes"])


def test_words_that_name_nothing_known_lead_to_the_latest_failure_and_say_so(tmp_path: Path) -> None:
    folder = evidence_without_alert(tmp_path)
    alert, manifest = imported(folder, tmp_path, said="People get wrong numbers, please check")
    assert alert["rule"] == "task_failed" and alert["resource"]["type"] == "task"
    assert any("names no component" in n for n in manifest["import_notes"])


def test_words_replace_the_alert_of_a_bundle_when_a_person_describes_the_problem(tmp_path: Path) -> None:
    alert, _ = imported(GOLDEN, tmp_path, said="zephyr_publish_orders did not run")
    assert alert["resource"]["name"] == "zephyr_publish_orders" and alert["rule"] == "reported"


def test_words_without_any_record_still_give_a_bundle(tmp_path: Path) -> None:
    folder = tmp_path / "words"
    folder.mkdir()
    (folder / "incident.txt").write_text("The nightly load failed")
    alert, manifest = imported(folder, tmp_path)
    assert alert["resource"]["name"] == "unknown" and manifest["import_notes"]


@pytest.fixture(autouse=True)
def empty_queue(migrator_engine: Engine) -> None:
    with migrator_engine.begin() as connection:
        connection.execute(text("update runs set status = 'cancelled' where status in ('queued', 'running')"))
        connection.execute(text("update findings set status = 'raised' where status = 'new'"))


def live_project(tmp_path: Path) -> Settings:
    root = tmp_path / "live"
    root.mkdir()
    evidence_without_alert(tmp_path).rename(root / f"shop-{tmp_path.name}")
    return make_settings(
        tmp_path / "none", live={"root": root, "snapshots": tmp_path / "snapshots"}, monitor={"interval_s": 1}
    )


def test_the_check_finds_the_failed_run_and_the_late_delivery_as_one_group(tmp_path: Path) -> None:
    settings = live_project(tmp_path)
    [root] = (tmp_path / "live").iterdir()
    before = {p: p.read_bytes() for p in root.rglob("*") if p.is_file()}
    seen = look(root, settings, utcnow())
    [group] = seen.groups
    assert [f.rule for f in group][0] == "task_failed" and group[0].asset == "zephyr_stage_orders"
    assert {f.rule for f in group} == {"task_failed", "delivery_late"}
    assert seen.environment == "production"
    assert {p: p.read_bytes() for p in root.rglob("*") if p.is_file()} == before


def test_a_healthy_project_gives_no_signal(tmp_path: Path) -> None:
    settings = live_project(tmp_path)
    [root] = (tmp_path / "live").iterdir()
    runs = json.loads((root / "pipeline_runs.json").read_text())["runs"]
    samples = json.loads((root / "freshness.json").read_text())["samples"]
    for run in runs:
        run["status"] = "success"
    for sample in samples:
        sample["latest_published_batch"] = "2026-12-14T09:00:00Z"
    (root / "pipeline_runs.json").write_text(json.dumps({"runs": runs}))
    (root / "freshness.json").write_text(json.dumps({"samples": samples}))
    (root / "api_attempts.jsonl").unlink()
    assert look(root, settings, utcnow()).groups == []


async def test_a_noticed_failure_is_raised_once_and_investigated_without_any_alert(
    tmp_path: Path, api_db: Engine, worker_db: Engine, gateway_db: Engine, migrator_engine: Engine
) -> None:
    settings = live_project(tmp_path)
    gateway = GatewayService(settings, gateway_db)
    fresh = gateway.watch()
    assert "task_failed:zephyr_stage_orders" in fresh
    assert gateway.watch() == []
    incidents = raise_findings(api_db, settings)
    assert len(set(incidents)) == 1
    assert raise_findings(api_db, settings) == []
    with migrator_engine.connect() as connection:
        reasons = (
            connection.execute(
                text("select grouping_reason from incident_signals where incident_id = :i"),
                {"i": incidents[0]},
            )
            .scalars()
            .all()
        )
    assert len(reasons) == len(fresh)
    package = await investigate(settings, worker_db, gateway_db, migrator_engine)
    assert package["identity"]["incident_id"] == incidents[0]
    assert package["identity"]["environment"] == "production"
    assert package["observation"]["locations"]["first_failing_component"] == "zephyr_stage_orders"
    assert package["diagnosis"]["cause_grade"] == "High"
    assert len(package["observation"]["alerts"]) >= 2


def test_a_cleared_failure_can_be_raised_again_later(
    tmp_path: Path, api_db: Engine, gateway_db: Engine
) -> None:
    settings = live_project(tmp_path)
    [root] = (tmp_path / "live").iterdir()
    gateway = GatewayService(settings, gateway_db)
    first = gateway.watch()
    broken = (root / "pipeline_runs.json").read_text()
    fresh = (root / "freshness.json").read_text()
    (root / "pipeline_runs.json").write_text(broken.replace('"failed"', '"success"'))
    (root / "freshness.json").write_text(fresh.replace("T08:30:00Z", "T09:00:00Z"))
    assert gateway.watch() == []
    (root / "pipeline_runs.json").write_text(broken.replace("09:02", "09:03"))
    (root / "freshness.json").write_text(fresh)
    assert set(gateway.watch()) <= set(first) and gateway.watch() == []


@pytest.fixture()
def client(tmp_path: Path, api_db: Engine, migrator_engine: Engine) -> TestClient:
    with migrator_engine.begin() as connection:
        connection.execute(
            text(
                "insert into reviewers (reviewer_id, username, password_hash, role) values"
                " ('rev_words', 'wendy', :h, 'reviewer'), ('rev_look', 'lou', :h, 'none') on conflict do nothing"
            ),
            {"h": hasher.hash("words pw")},
        )
    return TestClient(create_app(live_project(tmp_path), api_db))


async def test_a_person_reports_a_problem_in_words(
    tmp_path: Path,
    client: TestClient,
    worker_db: Engine,
    gateway_db: Engine,
    migrator_engine: Engine,
) -> None:
    application: Any = client.app
    settings: Settings = application.state.settings
    GatewayService(settings, gateway_db).register_projects()
    headers = login(client, "wendy", "words pw")
    project = f"shop-{tmp_path.name}"
    assert project in {p["project"] for p in client.get("/api/v1/projects").json()}
    said = "The sales dashboard is out of date, mail me at jane.doe@example.org"
    bad = client.post("/api/v1/reports", json={"project": "elsewhere", "text": said}, headers=headers)
    assert bad.status_code == 404
    sent = client.post("/api/v1/reports", json={"project": project, "text": said}, headers=headers)
    assert sent.status_code == 202
    package = await investigate(settings, worker_db, gateway_db, migrator_engine)
    assert package["identity"]["incident_id"] == sent.json()["incident_id"]
    assert package["observation"]["locations"]["alerting_asset"] == "zephyr-sales-dashboard"
    assert package["diagnosis"]["cause_grade"] == "High"
    assert "jane.doe" not in json.dumps(package)


def test_a_read_only_user_cannot_start_a_run_with_words(client: TestClient) -> None:
    headers = login(client, "lou", "words pw")
    answer = client.post("/api/v1/reports", json={"project": "x", "text": "it is broken"}, headers=headers)
    assert answer.status_code == 403


def test_a_signed_alert_may_be_plain_words_but_not_empty(client: TestClient) -> None:
    now = iso(utcnow())
    for body, status in (
        ({"source_event_id": f"evt-w-{now}", "fired_at": now, "project": "p", "text": "load is late"}, 202),
        ({"source_event_id": f"evt-x-{now}", "fired_at": now, "project": "p"}, 422),
        ([1], 422),
    ):
        raw = json.dumps(body).encode()
        sent = client.post("/api/v1/alerts", content=raw, headers=signed("dev-webhook-secret", raw, now))
        assert sent.status_code == status


def test_an_old_recording_is_judged_at_its_own_time(tmp_path: Path) -> None:
    settings = live_project(tmp_path)
    [root] = (tmp_path / "live").iterdir()
    seen = look(root, settings, utcnow()).seen
    assert seen < parse_ts("2026-12-14T10:00:00Z") + timedelta(hours=1)

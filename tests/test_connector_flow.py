import json
from pathlib import Path
from typing import Any

import httpx
import pytest
from sqlalchemy import Engine, text

from eval.inprocess import InProcessGateway
from tests.connector_kit import SECRET, VENDORS, Vendor, config, together
from tests.helpers import make_settings
from tests.test_enterprise_production import production
from tests.test_investigate import make_deps
from tests.test_live_collection import send
from tracer.common.production import problems
from tracer.common.settings import Settings
from tracer.common.timeutil import parse_ts, utcnow
from tracer.db.queue import claim_run
from tracer.exports.render import render_html, render_markdown
from tracer.gateway.collect import CollectionError, collect, collection_of
from tracer.gateway.connectors.gather import Connectors
from tracer.gateway.connectors.registry import RegistryError
from tracer.gateway.sanitise.aliases import MemoryAliasStore
from tracer.gateway.service import GatewayService
from tracer.worker.main import execute
from tracer.worker.privacy import WITHHELD, screen

ALERT = {
    "environment": "production",
    "project": "orders",
    "source": "monitoring",
    "rule": "task_failed",
    "fired_at": "2026-07-14T03:00:00Z",
    "resource": {"name": "load_orders", "type": "task"},
    "message": "task load_orders failed",
}
SCOPE = {
    "live": True,
    "project": "orders",
    "environment": "production",
    "alert": {k: ALERT[k] for k in ("fired_at", "rule", "resource", "message", "environment")},
}
NAMES = ("airflow", "bigquery", "github", "pagerduty")


def vendors(*names: str) -> list[Vendor]:
    return [VENDORS[n]() for n in names]


def connected(folder: Path, held: list[Vendor], **live: Any) -> tuple[Settings, Connectors]:
    given = config(folder, *(v.source for v in held))
    settings = make_settings(
        folder / "bundles",
        live={"snapshots": folder / "snapshots", **live},
        connectors=given.model_dump(),
    )
    return settings, Connectors(given, together(held), lambda seconds: False)


async def investigate(
    settings: Settings, connectors: Connectors, worker_db: Engine, gateway_db: Engine, migrator: Engine
) -> dict[str, Any]:
    run = claim_run(worker_db)
    assert run is not None
    service = GatewayService(settings, gateway_db, aliases=MemoryAliasStore(), connectors=connectors)
    service.register_projects()
    await execute(settings, worker_db, InProcessGateway(service), make_deps(None), run)
    with migrator.connect() as connection:
        found = connection.scalar(
            text("select content from packages where incident_id = :i"), {"i": run.incident_id}
        )
    return dict(found)


async def test_an_alert_is_investigated_from_connected_sources_alone(
    tmp_path: Path, api_db: Engine, worker_db: Engine, gateway_db: Engine, migrator_engine: Engine
) -> None:
    held = vendors(*NAMES)
    settings, connectors = connected(tmp_path, held)
    run_id = send(
        settings, api_db, migrator_engine, {**ALERT, "source_event_id": f"evt-src-{utcnow().timestamp()}"}
    )
    package = await investigate(settings, connectors, worker_db, gateway_db, migrator_engine)
    source = package["identity"]["input_source"]
    assert source["mode"] == "live_collection" and source["snapshot"] == run_id and source["files"] == 0
    assert {s["name"]: s["outcome"] for s in source["sources"]} == {v.source["name"]: "ok" for v in held}
    assert package["observation"]["verdict"] == "REAL"
    assert package["observation"]["locations"]["first_failing_component"] == "load_orders"
    records = package["evidence"]["records"]
    placed = [r["locator"]["source"] for r in records if "source" in r["locator"]]
    assert {p["provider"] for p in placed} >= {"airflow", "bigquery"}
    assert all(p["url"].startswith("https://") for p in placed if p.get("url"))
    assert any(p.get("url") for p in placed)
    text_of = json.dumps(package)
    assert SECRET not in text_of and "someone@example.com" not in text_of
    page = render_html(package)
    assert "open the original record" in page and "airflow-prod (airflow)" in page
    assert "## Connected sources" in render_markdown(package)
    frozen = tmp_path / "snapshots" / run_id
    assert SECRET not in "".join(p.read_text(errors="replace") for p in frozen.rglob("*") if p.is_file())


async def test_a_denied_source_is_a_gap_and_not_a_finding(
    tmp_path: Path, api_db: Engine, worker_db: Engine, gateway_db: Engine, migrator_engine: Engine
) -> None:
    held = vendors("airflow", "github")
    held[1].trouble = lambda request, count: httpx.Response(403)
    settings, connectors = connected(tmp_path, held)
    send(settings, api_db, migrator_engine, {**ALERT, "source_event_id": f"evt-no-{utcnow().timestamp()}"})
    package = await investigate(settings, connectors, worker_db, gateway_db, migrator_engine)
    gaps = " ".join([*package["investigation"]["coverage_gaps"], *package["investigation"]["coverage_notes"]])
    assert "github-prod" in gaps and "may not read" in gaps
    outcomes = {s["name"]: s["outcome"] for s in package["identity"]["input_source"]["sources"]}
    assert outcomes == {"airflow-prod": "ok", "github-prod": "denied"}


def test_the_snapshot_never_changes_after_collection(tmp_path: Path) -> None:
    held = vendors("airflow")
    settings, connectors = connected(tmp_path, held)
    first = collect(settings.live, "run_one", SCOPE, connectors=connectors)
    before = {p.name: p.read_bytes() for p in first.iterdir() if p.is_file()}
    asked = len(held[0].seen)
    held[0].lists[next(iter(held[0].lists))].rows = []
    again = collect(settings.live, "run_one", SCOPE, connectors=connectors)
    assert {p.name: p.read_bytes() for p in again.iterdir() if p.is_file()} == before
    assert len(held[0].seen) == asked


def test_connected_records_join_the_project_folder_once(tmp_path: Path) -> None:
    folder = tmp_path / "mounted"
    folder.mkdir()
    copy = {
        "run_id": "scheduled__2026-07-13T02:00:00+00:00",
        "task": "load_orders",
        "attempt": 2,
        "status": "success",
        "environment": "production",
        "started_at": "2026-07-14T02:20:00Z",
        "ended_at": "2026-07-14T02:30:00Z",
    }
    own = {**copy, "run_id": "mounted-run", "task": "audit_orders", "attempt": 1}
    (folder / "pipeline_runs.json").write_text(json.dumps({"runs": [copy, own]}))
    held = vendors("airflow")
    settings, connectors = connected(
        tmp_path, held, sources={"orders": folder}, source_environments={"orders": "production"}
    )
    built = collect(settings.live, "run_two", SCOPE, connectors=connectors)
    rows = json.loads((built / "pipeline_runs.json").read_text())["runs"]
    mine = [r for r in rows if r["task"] == "load_orders" and r["attempt"] == 2]
    assert [r["status"] for r in mine] == ["failed"]
    assert any(r["task"] == "audit_orders" for r in rows)
    notes = json.loads((built / "manifest.json").read_text())["import_notes"]
    assert any("the connected copy was kept" in n for n in notes)
    assert collection_of(built)["files"] == 1


def test_a_folder_cannot_claim_the_provenance_of_a_connector(tmp_path: Path) -> None:
    folder = tmp_path / "mounted"
    folder.mkdir()
    (folder / "sources.json").write_text(
        json.dumps({"files": {}, "capabilities": {"runs.list": {"x": "ok"}}})
    )
    (folder / "pipeline_runs.json").write_text(json.dumps({"runs": []}))
    settings = make_settings(
        tmp_path / "bundles", live={"snapshots": tmp_path / "snapshots", "sources": {"orders": folder}}
    )
    built = collect(settings.live, "run_three", SCOPE)
    assert not (built / "sources.json").exists()


def test_an_alert_of_another_environment_reads_nothing(tmp_path: Path) -> None:
    held = vendors("airflow")
    settings, connectors = connected(tmp_path, held)
    other = {**SCOPE, "environment": "staging", "alert": {**SCOPE["alert"], "environment": "staging"}}
    with pytest.raises(CollectionError, match="no live source"):
        collect(settings.live, "run_four", other, connectors=connectors)
    assert held[0].seen == []


def test_records_after_the_alert_stay_out(tmp_path: Path) -> None:
    held = vendors("airflow", "pagerduty")
    settings, connectors = connected(tmp_path, held)
    early = {**SCOPE, "alert": {**SCOPE["alert"], "fired_at": "2026-07-14T02:16:00Z"}}
    built = collect(settings.live, "run_five", early, connectors=connectors)
    rows = json.loads((built / "pipeline_runs.json").read_text())["runs"]
    assert {(r["task"], r["attempt"]) for r in rows} == {("extract_orders", 1), ("load_orders", 1)}
    assert all(parse_ts(r["started_at"]) <= parse_ts("2026-07-14T02:16:00Z") for r in rows)


def test_a_source_place_is_masked_before_it_is_stored(tmp_path: Path, gateway_db: Engine) -> None:
    held = vendors("airflow")
    settings, connectors = connected(tmp_path, held)
    service = GatewayService(settings, gateway_db, aliases=MemoryAliasStore(), connectors=connectors)
    place = {
        "connector": "a",
        "id": "for someone@example.com",
        "url": "https://a.example.com/someone@example.com",
    }
    clean = service.clean_locator("inc_1", {"file": "x.json", "index": 1, "source": place})
    assert "someone@example.com" not in json.dumps(clean) and "url" not in clean["source"]
    plain = {"file": "x.json", "index": 1, "source": {**place, "id": "7", "url": "https://a.example.com/7"}}
    assert service.clean_locator("inc_1", plain) == plain


def test_registry_faults_stop_the_gateway_at_start(tmp_path: Path) -> None:
    given = config(tmp_path, {**VENDORS["airflow"]().source, "base_url": "http://airflow.example.com"})
    with pytest.raises(RegistryError, match="https"):
        Connectors(given)


def test_a_source_link_is_screened_part_by_part() -> None:
    link = "https://airflow.example.com/dags/orders_daily/runs/scheduled__2026-07-13T02%3A00%3A00/tasks/load_orders"
    secret = "https://airflow.example.com/dags/Zx9Qm2Lp7Rt4Vb8Nc3Kd6Hs1Wf5Jg0Ty"
    found: list[str] = []

    def record(url: str) -> dict[str, Any]:
        return {"locator": {"source": {"url": url}}}

    assert screen(record(link), found) == record(link) and found == []
    assert screen(record(secret), found) == record(WITHHELD) and found == ["locator.source.url"]
    person = "https://airflow.example.com/users/someone@example.com"
    assert screen(record(person), []) == record(WITHHELD)


async def test_personal_data_and_secrets_in_a_source_never_reach_the_evidence(
    tmp_path: Path, api_db: Engine, worker_db: Engine, gateway_db: Engine, migrator_engine: Engine
) -> None:
    held = vendors("airflow")
    leaked = "column amount is missing, contact priya.raman@example.com password=Tr0ub4dor&3xyz"
    for path, answer in held[0].objects.items():
        if "/logs/" in path:
            answer["content"][-1]["event"] = leaked
    settings, connectors = connected(tmp_path, held)
    run_id = send(
        settings, api_db, migrator_engine, {**ALERT, "source_event_id": f"evt-pii-{utcnow().timestamp()}"}
    )
    package = json.dumps(
        await investigate(settings, connectors, worker_db, gateway_db, migrator_engine), ensure_ascii=False
    )
    collected = (tmp_path / "snapshots" / run_id / "api_attempts.jsonl").read_text()
    assert "Tr0ub4dor" in collected and "column amount is missing" in package
    assert "priya.raman@example.com" not in package and "Tr0ub4dor" not in package


@pytest.mark.parametrize(
    ("given", "expected"),
    [
        ({}, "connectors.proxy"),
        ({"proxy": "http://egress:3128", "direct_egress": True}, "connectors.proxy"),
        ({"proxy": "http://egress:3128"}, None),
        ({"direct_egress": True}, None),
    ],
)
def test_production_needs_one_stated_way_out(
    tmp_path: Path, given: dict[str, Any], expected: str | None
) -> None:
    registry = config(tmp_path, VENDORS["airflow"]().source).registry
    found = problems(production(tmp_path, connectors={"registry": registry, **given}), "gateway")
    assert [p for p in found if expected and expected in p] == found and bool(found) == bool(expected)


def test_production_needs_a_readable_registry(tmp_path: Path) -> None:
    given = {"registry": tmp_path / "missing.toml", "direct_egress": True}
    assert any(
        "connectors.registry" in p for p in problems(production(tmp_path, connectors=given), "gateway")
    )

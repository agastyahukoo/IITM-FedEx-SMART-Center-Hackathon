from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import Engine, text

from tests.test_investigate import run_investigate
from tests.test_worker_e2e import run_case
from tracer.domain.base import Severity, Verdict
from tracer.exports.render import render_html, render_markdown
from tracer.worker.analysis.severity import Factor, ImpactAsset, assess_severity
from tracer.worker.budget import BudgetManager
from tracer.worker.relations import dependencies_of, settled_severity
from tracer.worker.resources import machine, used

QUIET = Factor("Agreed deadline", "none recorded", recorded=False)
LATE = Factor("Agreed deadline", "missed", raises=True)
WRONG = Factor("Data availability", "wrong data", raises=True)


@pytest.mark.parametrize(
    ("factors", "recovered", "level"),
    [
        ([QUIET], False, Severity.s3),
        ([LATE], False, Severity.s3),
        ([LATE, WRONG], False, Severity.s2),
        ([LATE, WRONG], True, Severity.s3),
        ([QUIET], True, Severity.s4),
    ],
)
def test_without_a_recorded_criticality_the_failure_itself_is_rated(
    factors: list[Factor], recovered: bool, level: Severity
) -> None:
    found = assess_severity(False, [], factors=factors, recovered=recovered)
    assert found.level is level and found.provisional and "no criticality is recorded" in found.rule


def test_verified_impact_and_a_stated_level_come_before_the_provisional_one() -> None:
    known = [ImpactAsset("a", "critical", True, missed_deadline=True)]
    verified = assess_severity(False, known, factors=[QUIET])
    assert verified.level is Severity.s2 and not verified.provisional
    stated = assess_severity(False, [], stated=Severity.s1, factors=[QUIET])
    assert stated.level is Severity.s1 and stated.provisional
    assert assess_severity(True, [], factors=[LATE, WRONG]).level is Severity.none


async def traced(name: str, tmp_path: Path, engines: tuple[Engine, ...]) -> tuple[dict[str, Any], list[Any]]:
    migrator, gateway, worker = engines
    package, _ = await run_case(tmp_path, name, migrator, gateway, worker)
    with migrator.connect() as connection:
        events = connection.execute(
            text("select type, payload from run_events where run_id = :r order by seq"),
            {"r": package["identity"]["run_id"]},
        ).all()
    return package, [tuple(e) for e in events]


@pytest.fixture()
def engines(migrator_engine: Engine, gateway_db: Engine, worker_db: Engine) -> tuple[Engine, ...]:
    return migrator_engine, gateway_db, worker_db


async def test_the_failure_is_followed_from_the_change_to_the_alert(
    tmp_path: Path, engines: tuple[Engine, ...]
) -> None:
    package, events = await traced("golden", tmp_path, engines)
    dependencies = package["investigation"]["dependencies"]
    assert [s["component"] for s in dependencies["propagation"]] == [
        "zephyr-orders-producer",
        "zephyr_raw_orders",
        "zephyr_stage_orders",
        "zephyr_publish_orders",
        "zephyr-sales-dashboard",
    ]
    assert all(s["evidence_ids"] for s in dependencies["propagation"])
    assert {n["component"] for n in dependencies["upstream"]} == {
        "zephyr_raw_orders",
        "zephyr-orders-producer",
    }
    assert "zephyr-finance-extract" in {n["component"] for n in dependencies["downstream"]}
    known = package["knowledge"]
    assert (
        known["confirmed"] and known["evidence_available"]["task_run"] > 0 and known["evidence_unavailable"]
    )
    severity = package["observation"]["severity"]
    assert severity["level"] == "S2" and not severity["provisional"]
    assert [f["name"] for f in severity["factors"]] == [
        "Criticality",
        "Affected dependencies",
        "Business impact",
        "Data availability",
        "Agreed deadline",
        "Duration and extent",
    ]
    kinds = [kind for kind, _ in events]
    opened = [p["hypothesis_id"] for kind, p in events if kind == "hypothesis_opened"]
    assert sorted(opened) == sorted(h["hypothesis_id"] for h in package["investigation"]["hypotheses"])
    changes = [
        (p["hypothesis_id"], p.get("status_change"), str(p)) for k, p in events if k == "hypothesis_updated"
    ]
    assert len(changes) == len(set(changes))
    [last] = [p for kind, p in events if kind == "conclusion"]
    assert kinds.index("conclusion") < kinds.index("package_published")
    assert last["detail"]["root_cause"] == package["diagnosis"]["root_cause_statement"]
    assert last["detail"]["confidence"] == "High" and last["detail"]["severity"] == "S2"
    page, words = render_html(package), render_markdown(package)
    for step in dependencies["propagation"]:
        assert step["component"] in page and step["component"] in words
    assert "Confirmed, inferred, assumed and missing" in page and "How the failure travelled" in words


async def test_suspicious_text_is_named_in_the_trace_without_its_words(
    tmp_path: Path, engines: tuple[Engine, ...]
) -> None:
    package, events = await traced("a5_injection", tmp_path, engines)
    flagged = {
        r["evidence_id"]
        for r in package["evidence"]["records"]
        if any(f["kind"] == "possible_injection" for f in r["flags"])
    }
    said = [p for kind, p in events if kind == "suspicious_text"]
    assert flagged and {i for p in said for i in p["evidence_ids"]} == flagged
    assert len(said) == len(flagged)
    isolated = [
        f["isolated_text"] for r in package["evidence"]["records"] for f in r["flags"] if "isolated_text" in f
    ]
    assert all(t not in str(p) for t in isolated for p in said)


async def test_a_false_alarm_has_no_severity_and_no_failure_path(
    tmp_path: Path, engines: tuple[Engine, ...]
) -> None:
    ctx, state = await run_investigate(tmp_path, "golden", *engines)
    state.verdict, state.severity, state.locations = Verdict.false_alarm, {}, {}
    severity = settled_severity(state)
    assert severity["level"] == "None" and "no incident" in severity["rule"]
    seen = dependencies_of(state, ctx.book)
    assert seen.centre == state.alerting_asset and seen.upstream and seen.propagation == []
    state.verdict = Verdict.inconclusive
    assert settled_severity(state)["level"] == "Unassessed"


async def test_the_cost_of_a_run_is_measured(tmp_path: Path, engines: tuple[Engine, ...]) -> None:
    package, _ = await traced("golden", tmp_path, engines)
    resources = package["run_declaration"]["resources"]
    assert resources["worker_cpu_seconds"] > 0 and resources["worker_peak_memory_mb"] > 50
    with engines[0].connect() as connection:
        usage = connection.execute(
            text("select data from usage where run_id = :r"), {"r": package["identity"]["run_id"]}
        ).scalar_one()
    assert usage["resources"] == resources
    assert usage["hardware_profile"]["cpus"] >= 1 and usage["hardware_profile"]["memory_mb"] > 100
    assert "gpu" in machine()


def test_model_memory_is_reported_beside_the_worker() -> None:
    from tracer.common.settings import BudgetConfig

    found = used(
        BudgetManager.start(BudgetConfig(), 10), {"model_memory_mb": 2600.0, "model_gpu_memory_mb": 0.0}
    )
    assert found["model_memory_mb"] == 2600.0 and found["worker_cpu_seconds"] >= 0

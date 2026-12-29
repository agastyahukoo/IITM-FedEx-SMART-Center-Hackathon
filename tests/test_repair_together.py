import json
from pathlib import Path
from typing import Any

import pytest

from eval.validate import CHECKS
from tests.fakes import RoleScriptedClient
from tests.repair_kit import HARBOR, Files, Investigated, Lab, files_for
from tests.test_repair_meaning import documented

TASK, OLD, NEW, PRODUCER = HARBOR.stage, HARBOR.old_field, HARBOR.new_field, HARBOR.producer
PIN = 918273645
FALSE_LINES = {
    "sentences": [
        {"cites": ["C1"], "text": f"{TASK} did not fail."},
        {"cites": ["C1"], "text": f"{TASK} failed because dep-9001 changed the unit from pounds to pence."},
    ]
}


def everything(files: Files) -> None:
    files["contracts.json"] = {"contracts": documented()}
    runs = files["pipeline_runs.json"]["runs"]
    failed = next(r for r in runs if r["status"] == "failed")
    runs.append(json.loads(json.dumps(failed)))
    calls = files["api_attempts.jsonl"]

    calls += [
        {
            "ts": "2026-12-14T08:59:30Z",
            "service": PRODUCER,
            "batch": "08:30",
            "status": 200,
            "attempt": 1,
            "message": "ok",
            "request_id": "other-1",
        },
        {
            "ts": "2026-12-14T09:02:30Z",
            "service": PRODUCER,
            "batch": "09:00",
            "status": 200,
            "attempt": 1,
            "message": json.dumps({"db_password": PIN, "retries": 3}),
            "request_id": "late-1",
        },
    ]

    for release in files["deployments.json"]["deployments"]:
        release["environment"] = "production"
    files["deployments.json"]["deployments"].append(
        {
            "deploy_id": "dep-9001",
            "target": PRODUCER,
            "kind": "producer",
            "environment": "staging",
            "revision": "v9.9.9",
            "deployed_at": "2026-12-14T08:58:00Z",
            "summary": f"emit {NEW}; db_password={PIN}",
        }
    )


def published(lab: Lab, level: int, model: RoleScriptedClient | None = None) -> Investigated:
    name = f"together-{level}"
    return lab.investigate(files_for("contract_drift", name, everything), name, model, milestone=level)


def problems(seen: Investigated, folder: Path) -> list[str]:
    folder.mkdir(parents=True)
    for name in ("package.json", "report.html", "trace.ndjson", "usage.json"):
        (folder / name).write_text(seen.surfaces[name])
    return [f"{name}: {p}" for name, check in CHECKS.items() for p in check(folder, seen.package)]


def as_reported(seen: Investigated) -> None:
    found, observed = seen.diagnosis, seen.package["observation"]
    assert observed["verdict"] == "REAL" and observed["locations"]["first_failing_component"] == TASK
    assert found["failure_class"] == "schema_contract" and found["cause_grade"] == "High"
    [trigger] = seen.claims("initiated")
    named = {seen.record(i)["values"].get("deploy_id") for i in trigger["supporting_ids"] if i[0] == "E"}
    assert "dep-9001" not in named and trigger["status"] == "established"
    assert "v9.9.9" not in found["root_cause_statement"]
    said = json.dumps(found["narrative"])
    assert "did not fail" not in said and "pounds" not in said
    for name, text in seen.surfaces.items():
        assert str(PIN) not in text, name
    html, md = seen.surfaces["report.html"], seen.surfaces["report.md"]
    for view in (html, md):
        assert TASK in view and found["cause_grade"] in view and observed["severity"]["level"] in view


@pytest.mark.parametrize("model", [False, True], ids=["rules", "misleading_model"])
def test_level_one_explains_and_proposes_nothing(lab: Lab, tmp_path: Path, model: bool) -> None:
    client = RoleScriptedClient({"narrator": [FALSE_LINES]}) if model else None
    seen = published(lab, 1, client)
    as_reported(seen)
    advice = seen.advice
    assert advice["status"] == "none" and advice["proposed_change"] is None and not advice["before_after"]
    assert f"src.{NEW}" not in seen.surfaces["report.html"] + seen.surfaces["report.md"]
    assert problems(seen, tmp_path / "out") == []


@pytest.mark.parametrize("model", [False, True], ids=["rules", "misleading_model"])
def test_level_two_advises_with_all_a_reviewer_needs(lab: Lab, tmp_path: Path, model: bool) -> None:
    client = RoleScriptedClient({"narrator": [FALSE_LINES]}) if model else None
    seen = published(lab, 2, client)
    as_reported(seen)
    advice = seen.advice
    assert advice["status"] == "proposed_not_applied"
    changed = [
        line
        for line in advice["proposed_change"]["diff"].splitlines()
        if line[:1] in "+-" and line[:3] not in {"+++", "---"}
    ]
    assert changed == [f"-    src.{OLD} as {OLD},", f"+    src.{NEW} as {OLD},"]
    assert advice["risks"] and advice["rollback"] and advice["prerequisites"] and advice["evidence_ids"]
    checks = " ".join(advice["validation"]).lower()

    for word in ("gbp pence", "null", "duplicate", "key"):
        assert word in checks, word
    assert all(line.startswith("Proposed check") for line in advice["validation"])
    assert seen.package["review"]["decision_state"] == "awaiting_review"
    assert problems(seen, tmp_path / "out") == []


def test_both_levels_tell_the_same_story(lab: Lab) -> None:
    def story(seen: Investigated) -> Any:
        found, observed = seen.diagnosis, seen.package["observation"]
        return (
            observed["verdict"],
            observed["severity"]["level"],
            [(c["relation"], c["statement"], c["status"]) for c in found["claims"]],
            [link["statement"] for link in found["causal_links"]],
            found["cause_grade"],
            found["root_cause_statement"],
            [event.get("label", event) for event in seen.package["investigation"]["timeline"]],
        )

    assert story(published(lab, 1)) == story(published(lab, 2))

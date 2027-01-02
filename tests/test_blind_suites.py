import asyncio
import json
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import Engine

from eval.claimcheck import unsupported
from eval.inprocess import ROOT, Engines, Runner, settings_for
from eval.run_blind import SUITES, bundles_of, judge
from eval.semantic import semantic_issues
from tracer.ingest.convert import convert

EXPECTED = {name: json.loads((root / "expected.json").read_text())["cases"] for name, root in SUITES.items()}
RAW = {
    "f_api": ("infra_config", "429 Client Error", "max_parallel_requests on fx_rates_fetch back to 2"),
    "f_code": ("framework_defect", "KeyError", "whether to return to revision 91ab3c4"),
    "f_dq": ("data_quality", "null rate of email", "reconciled with its source"),
    "f_iam": ("auth_permissions", "roles/bigquery.dataEditor", "Restore the binding"),
    "f_oom": ("infra_config", "spark.executor.memory", "back to 8g"),
    "f_schema": ("schema_contract", "customer_ref", "customer_reference"),
}


@pytest.fixture(scope="module")
def engines(migrator_engine: Engine, gateway_db: Engine, worker_db: Engine) -> Engines:
    return Engines(migrator_engine, gateway_db, worker_db)


@pytest.fixture(scope="module")
def workspace(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return tmp_path_factory.mktemp("blind")


def run(engines: Engines, bundles: Path, workspace: Path, label: str) -> dict[str, Any]:
    return asyncio.run(Runner(engines, settings_for(bundles, workspace / "runs")).run(label)).package


@pytest.mark.parametrize(
    ("suite", "label"), [(suite, label) for suite, cases in EXPECTED.items() for label in cases]
)
def test_independent_case(suite: str, label: str, engines: Engines, workspace: Path) -> None:
    package = run(engines, bundles_of(suite, [label], workspace)[0], workspace, label)
    fields = judge(package, EXPECTED[suite][label])
    assert [name for name, ok in fields.items() if not ok] == []
    assert unsupported(package) == [] and semantic_issues(package) == []


@pytest.mark.parametrize("label", sorted(RAW))
def test_raw_folder(label: str, engines: Engines, workspace: Path) -> None:
    failure_class, why, fix = RAW[label]
    convert(ROOT / "tests/data/raw" / label, workspace / "raw" / label)
    package = run(engines, workspace / "raw", workspace, label)
    assert package["observation"]["verdict"] == "REAL"
    assert package["diagnosis"]["failure_class"] == failure_class
    assert why in package["diagnosis"]["root_cause_statement"]
    assert fix in package["recommendation"]["description"]
    assert unsupported(package) == []


def test_the_first_run_of_each_later_suite_is_kept_as_it_was() -> None:
    for suite, passed in (
        ("folders", "17/20"),
        ("exports", "2/12"),
        ("handover", "4/12"),
        ("tools", "4/12"),
        ("kit", "5/12"),
        ("kit2", "7/12"),
        ("field", "1/8"),
        ("unseen", "4/14"),
    ):
        first = json.loads((SUITES[suite] / "first_run.json").read_text())
        assert first["summary"]["every_field"] == passed
        assert set(first["cases"]) == set(EXPECTED[suite])
    # The score on the first look after the rules were reworked, before its two misses were fixed.
    reworked = json.loads((SUITES["unseen"] / "after_changes.json").read_text())
    assert reworked["summary"]["every_field"] == "12/14"

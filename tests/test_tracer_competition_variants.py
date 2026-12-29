import re
from copy import deepcopy
from dataclasses import replace
from datetime import timedelta, timezone
from typing import Any

import pytest

from eval.generator.scenarios import Names, Scenario, build
from tests.repair_kit import Lab
from tracer.common.timeutil import parse_ts

STAMP = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?Z")


def shifted(value: Any) -> Any:
    if isinstance(value, dict):
        return {key: shifted(item) for key, item in value.items()}
    if isinstance(value, list):
        return [shifted(item) for item in value]
    if isinstance(value, str) and STAMP.fullmatch(value):
        return (
            (parse_ts(value) + timedelta(days=17))
            .astimezone(timezone(timedelta(hours=5, minutes=30)))
            .isoformat()
        )
    return value


@pytest.mark.parametrize("variant", ["compatible", "changed_definition", "missing_job"])
def test_shifted_renamed_incidents_preserve_edit_boundaries(lab: Lab, variant: str) -> None:
    label = f"competition-{variant}"
    names = replace(Names(), stage="calc_invoice_basis", old_field="amount_pence", new_field="settled_minor")
    files = build(Scenario(label, names=names, unrelated_deploy=True, documented=True, paraphrase=True))
    failing = next(row for row in files["pipeline_runs.json"]["runs"] if row["status"] == "failed")
    foreign = {**deepcopy(failing), "environment": "staging", "error": "foreign settlement marker"}
    files["pipeline_runs.json"]["runs"].insert(0, foreign)
    job = files["warehouse_jobs.json"]["jobs"][0]
    duplicate = {**deepcopy(job), "task": "archive_billing", "referenced_tables": ["archive_billing_income"]}
    files["warehouse_jobs.json"]["jobs"].insert(0, duplicate)
    if variant == "changed_definition":
        files["contracts.json"]["contracts"][-1]["migration_note"] = (
            "The new amount includes VAT. The prior amount excluded VAT."
        )
    elif variant == "missing_job":
        files.pop("warehouse_jobs.json")
    seen = lab.investigate(shifted(files), label)
    assert seen.verdict == "REAL"
    assert all("foreign settlement marker" not in value for value in seen.surfaces.values())
    assert (seen.advice["proposed_change"] is not None) == (variant == "compatible")

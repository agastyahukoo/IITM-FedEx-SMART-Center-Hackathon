from copy import deepcopy

import pytest

from tests.repair_kit import Lab
from tests.test_tracer_review import example


@pytest.mark.parametrize(
    "variant", ["offset", "delegation", "retry", "missing", "late_log", "duplicate", "duplicate_first"]
)
def test_job_links_use_execution_identity(lab: Lab, variant: str) -> None:
    files = example(f"job-{variant}")
    jobs = files["warehouse_jobs.json"]["jobs"]
    job = jobs[0]
    run = next(
        run for run in files["pipeline_runs.json"]["runs"] if run.get("warehouse_job_id") == job["job_id"]
    )
    if variant == "offset":
        job.update(created_at="2026-12-14T10:00:25+01:00", ended_at="2026-12-14T10:02:00+01:00")
    elif variant == "delegation":
        job.update(
            task="delegated_sql", parent_task=run["task"], parent_run_id=run["run_id"], parent_attempt=1
        )
    elif variant == "retry":
        job["attempt"] = 2
    elif variant == "missing":
        job.pop("ended_at")
    elif variant == "late_log":
        job["imported_at"] = "2026-12-14T09:18:00Z"
    else:
        duplicate = deepcopy(job)
        duplicate.update(task="unrelated_job", referenced_tables=["unrelated_input"])
        duplicate["error"]["message"] = "Unrelated ledger failure"
        jobs.insert(0 if variant == "duplicate_first" else 1, duplicate)
    seen = lab.investigate(files, f"job-{variant}")
    assert seen.verdict == "REAL"
    assert (seen.advice["proposed_change"] is not None) == (variant not in {"retry", "missing"})
    conflicts = {
        row["evidence_id"]
        for row in seen.records("warehouse_job")
        if row["values"].get("task") == "unrelated_job"
    }
    assert not any(conflicts.intersection(claim["supporting_ids"]) for claim in seen.claims("caused"))

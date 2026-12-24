import json
import shutil
from pathlib import Path
from typing import Any

from tracer.ingest.convert import convert

REPLACED = {"manifest.json", "pipeline_runs.json", "warehouse_jobs.json", "api_attempts.jsonl"}
AIRFLOW_STATE = {"success": "success", "failed": "failed", "skipped": "upstream_failed", "running": "running"}


def records(path: Path, key: str) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    if path.suffix == ".jsonl":
        return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]
    return list(json.loads(path.read_text()).get(key, []))


def task_instances(runs: list[dict[str, Any]], upstream: dict[str, list[str]]) -> list[dict[str, Any]]:
    return [
        {
            "dag_id": r["pipeline"],
            "task_id": r["task"],
            "run_id": r["run_id"],
            "state": AIRFLOW_STATE.get(r["status"], r["status"]),
            "try_number": r.get("attempt", 1),
            "logical_date": r["batch"],
            "start_date": r.get("started_at"),
            "end_date": r.get("ended_at"),
            "upstream_task_ids": upstream.get(r["task"], []),
            **({"error": r["error"]} if r.get("error") else {}),
            **(
                {"dag_version": {"bundle_name": r["pipeline"], "bundle_version": r["code_revision"]}}
                if r.get("code_revision")
                else {}
            ),
        }
        for r in runs
    ]


def job_rows(jobs: list[dict[str, Any]], pipelines: dict[str, str]) -> list[dict[str, Any]]:
    rows = []
    for job in jobs:
        error = job.get("error") or {}
        rows.append(
            {
                "job_id": job["job_id"],
                "creation_time": job.get("created_at"),
                "end_time": job.get("ended_at"),
                "state": "DONE",
                "error_result": {"reason": error.get("reason"), "message": error.get("message")}
                if error
                else None,
                "labels": [
                    {"key": "airflow-task", "value": job["task"]},
                    *(
                        [{"key": "dag_id", "value": pipelines[job["task"]]}]
                        if job["task"] in pipelines
                        else []
                    ),
                ],
                "referenced_tables": job.get("referenced_tables", []),
                **({"destination_table": job["destination_table"]} if job.get("destination_table") else {}),
            }
        )
    return rows


def log_entries(attempts: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        {
            "logName": f"projects/demo/logs/{a['service']}",
            "insertId": a.get("request_id") or f"entry-{index}",
            "timestamp": a["ts"],
            "severity": "ERROR" if int(a.get("status") or 0) >= 400 else "INFO",
            "resource": {"type": "cloud_run_revision", "labels": {"service_name": a["service"]}},
            "httpRequest": {
                "status": a.get("status"),
                **({"latency": f"{a['latency_ms'] / 1000}s"} if a.get("latency_ms") is not None else {}),
            },
            "jsonPayload": {"message": a.get("message", "")},
        }
        for index, a in enumerate(attempts)
    ]


def upstream_tasks(case: Path, tasks: set[str]) -> dict[str, list[str]]:
    edges = records(case / "lineage.json", "edges")
    feeds: dict[str, set[str]] = {}
    for edge in edges:
        feeds.setdefault(edge["to"], set()).add(edge["from"])

    def tasks_above(name: str, seen: set[str]) -> set[str]:
        found: set[str] = set()
        for parent in feeds.get(name, set()) - seen:
            found |= {parent} if parent in tasks else tasks_above(parent, seen | {parent})
        return found

    return {t: sorted(tasks_above(t, {t})) for t in tasks}


def render(case: Path, target: Path) -> Path:
    raw = target / "raw" / case.name
    shutil.rmtree(raw, ignore_errors=True)
    raw.mkdir(parents=True)
    for path in case.iterdir():
        if path.name in REPLACED:
            continue
        (shutil.copytree if path.is_dir() else shutil.copy2)(path, raw / path.name)
    runs = records(case / "pipeline_runs.json", "runs")
    tasks = {r["task"] for r in runs}
    exports = raw / "exports"
    exports.mkdir()
    if runs:
        rows = task_instances(runs, upstream_tasks(case, tasks))
        (exports / "task_instances.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    jobs = records(case / "warehouse_jobs.json", "jobs")
    if jobs:
        pipelines = {r["task"]: r["pipeline"] for r in runs}
        (exports / "jobs.json").write_text(json.dumps(job_rows(jobs, pipelines), indent=1))
    attempts = records(case / "api_attempts.jsonl", "")
    if attempts:
        (exports / "service_logs.json").write_text(json.dumps(log_entries(attempts), indent=1))
    bundle = target / "cases" / case.name
    shutil.rmtree(bundle, ignore_errors=True)
    convert(raw, bundle)
    return bundle


def build(suite: Path, target: Path) -> Path:
    for case in sorted(p for p in (suite / "cases").iterdir() if (p / "manifest.json").is_file()):
        render(case, target)
    shutil.rmtree(target / "answers", ignore_errors=True)
    shutil.copytree(suite / "answers", target / "answers")
    return target

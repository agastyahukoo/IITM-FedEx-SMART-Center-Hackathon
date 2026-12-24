import json
import shutil
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

HERE = Path(__file__).parent
FIRED = datetime(2026, 12, 3, 14, 30, tzinfo=UTC)
SERVICE = "berth-quote-api"
TASK = "yard_load_manifest"


def ts(minutes: float) -> str:
    return (FIRED + timedelta(minutes=minutes)).isoformat().replace("+00:00", "Z")


def alert(kind: str, name: str, **fields: Any) -> dict[str, Any]:
    return {
        "alerts": [
            {
                "alert_id": "sig-1",
                "source_event_id": f"evt-{kind}",
                "fired_at": ts(0),
                "resource": {"type": kind, "name": name},
                "environment": "staging",
                **fields,
            }
        ]
    }


def calls(spec: list[tuple[float, int, float, str]]) -> list[dict[str, Any]]:
    return [
        {
            "ts": ts(minute),
            "service": SERVICE,
            "status": status,
            "latency_ms": latency,
            "request_id": request,
            "attempt": 1,
            "severity": "ERROR" if status >= 400 else "INFO",
            "message": "ok" if status < 400 else "request failed",
        }
        for minute, status, latency, request in spec
    ]


def runs(spec: list[tuple[str, str, int]]) -> dict[str, Any]:
    return {
        "runs": [
            {
                "run_id": f"r-{i}",
                "pipeline": "yard",
                "task": TASK,
                "batch": batch,
                "status": status,
                "attempt": attempt,
                "started_at": batch,
                "environment": "staging",
                "backfill": False,
            }
            for i, (batch, status, attempt) in enumerate(spec)
        ]
    }


def service_case(alert_fields: dict[str, Any], spec: list[tuple[float, int, float, str]]) -> dict[str, Any]:
    return {"alerts.json": alert("service", SERVICE, **alert_fields), "api_attempts.jsonl": calls(spec)}


def task_case(alert_fields: dict[str, Any], spec: list[tuple[str, str, int]]) -> dict[str, Any]:
    return {"alerts.json": alert("task", TASK, **alert_fields), "pipeline_runs.json": runs(spec)}


def steady(
    count: int, status: int, latency: float, start: float = -8, prefix: str = "q"
) -> list[tuple[float, int, float, str]]:
    return [(start + i * 0.05, status, latency, f"{prefix}{i}") for i in range(count)]


CASES: dict[str, dict[str, Any]] = {
    "p99-structured-breach": service_case(
        {
            "rule": "svc_slo",
            "metric": "latency",
            "percentile": 99,
            "threshold": 800,
            "window": "PT15M",
            "message": "SLO burn",
        },
        steady(95, 200, 120, -9) + steady(5, 200, 2400, -1, "s"),
    ),
    "p50-structured-healthy": service_case(
        {
            "rule": "svc_slo",
            "metric": "latency",
            "percentile": 50,
            "threshold": 800,
            "window": "PT15M",
            "message": "SLO burn",
        },
        steady(95, 200, 120, -9) + steady(5, 200, 2400, -1, "s"),
    ),
    "5xx-only-client-errors": service_case(
        {"rule": "gateway_alarm", "message": f"{SERVICE}: 5xx responses above 10% in the last 15 minutes"},
        steady(10, 200, 50) + steady(10, 404, 30, -5, "n"),
    ),
    "codes-503-504": service_case(
        {
            "rule": "gateway_alarm",
            "message": f"{SERVICE}: share of HTTP 503 or 504 responses over 25% in the last 15 minutes",
        },
        steady(6, 200, 50) + steady(4, 504, 30000, -5, "t"),
    ),
    "failures-before-window": service_case(
        {"rule": "error_budget", "window": "PT15M", "message": f"{SERVICE} error rate above 5%"},
        steady(10, 503, 50, -40, "old") + steady(10, 200, 50, -6),
    ),
    "sustained-recovery": service_case(
        {"rule": "error_budget", "message": f"{SERVICE} error rate above 5% in the last 15 minutes"},
        steady(6, 503, 50, -8, "f") + steady(4, 200, 50, -2, "g"),
    ),
    "unreadable-measure": service_case(
        {"rule": "capacity", "message": f"{SERVICE} saturation above 80%"},
        steady(10, 200, 50),
    ),
    "task-queued": task_case(
        {"rule": "task_failed", "message": f"The 14:00 UTC batch of {TASK} failed"},
        [("2026-12-03T13:00:00Z", "success", 1), ("2026-12-03T14:00:00Z", "queued", 1)],
    ),
    "task-retry-in-flight": task_case(
        {"rule": "task_failed", "message": f"The 14:00 UTC batch of {TASK} failed"},
        [("2026-12-03T14:00:00Z", "failed", 1), ("2026-12-03T14:00:00Z", "running", 2)],
    ),
    "task-batch-field": task_case(
        {"rule": "task_failed", "batch": "2026-12-03T13:00:00Z", "message": f"{TASK} failed"},
        [("2026-12-03T13:00:00Z", "failed", 1), ("2026-12-03T14:00:00Z", "success", 1)],
    ),
    "task-no-batch-named": task_case(
        {"rule": "task_failed", "message": f"{TASK} reported a failure"},
        [("2026-12-03T13:00:00Z", "failed", 1), ("2026-12-03T14:00:00Z", "success", 1)],
    ),
    "task-unknown-status": task_case(
        {"rule": "task_failed", "message": f"The 14:00 UTC batch of {TASK} failed"},
        [("2026-12-03T14:00:00Z", "paused", 1)],
    ),
}


def write(root: Path, name: str, files: dict[str, Any]) -> None:
    folder = root / name
    folder.mkdir(parents=True)
    kind, asset = next(iter(files["alerts.json"]["alerts"]))["resource"].values()
    (folder / "catalog.json").write_text(
        json.dumps(
            {"assets": [{"name": asset, "type": kind, "criticality": "medium", "owner": "yard"}]}, indent=2
        )
    )
    (folder / "manifest.json").write_text(
        json.dumps(
            {
                "schema": "tracer-bundle/1",
                "scenario_id": name,
                "environment": "staging",
                "project": "quay",
                "primary_alert": "sig-1",
                "data_cutoff": ts(12),
            },
            indent=2,
        )
    )
    for file, body in files.items():
        text = (
            "\n".join(json.dumps(r) for r in body) + "\n"
            if file.endswith(".jsonl")
            else json.dumps(body, indent=2)
        )
        (folder / file).write_text(text)


def main(root: Path = HERE / "variants") -> None:
    shutil.rmtree(root, ignore_errors=True)
    for name, files in CASES.items():
        write(root, name, files)


if __name__ == "__main__":
    main()

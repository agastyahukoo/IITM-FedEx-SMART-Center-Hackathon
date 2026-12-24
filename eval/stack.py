import argparse
import json
import os
import secrets
import shutil
import subprocess
import sys
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import httpx

from eval.export_check import check_export
from eval.inprocess import ROOT, prepare_database, role_url
from eval.run_bundle import export_run, login
from tools.send_alert import headers

SERVICES = {
    "gateway": "from tracer.gateway.app import run; run()",
    "worker": "from tracer.worker.main import run; run()",
    "api": "from tracer.api.app import run; run()",
}
API = "http://127.0.0.1:8080/api/v1"


def model_environment() -> dict[str, str]:
    keys = ("URL", "NAME", "DIGEST", "PROFILE", "SEED", "TEMPERATURE", "NUM_CTX", "STARTUP_WAIT_S")
    found = {
        f"TRACER_MODEL__{k}": os.environ[f"TRACER_MODEL__{k}"]
        for k in keys
        if f"TRACER_MODEL__{k}" in os.environ
    }
    return found | {"TRACER_MODEL__ENABLED": "true"}


def environment(
    database: str,
    milestone: int,
    bundles: Path,
    sources: Path,
    output: Path,
    model: dict[str, str] | None = None,
) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith("TRACER_")}
    return (
        env
        | model_settings(model)
        | {
            "TRACER_MILESTONE": str(milestone),
            "TRACER_DB__API_URL": role_url("app_api", database),
            "TRACER_DB__WORKER_URL": role_url("app_worker", database),
            "TRACER_DB__GATEWAY_URL": role_url("app_gateway", database),
            "TRACER_DB__MIGRATOR_URL": role_url("migrator", database),
            "TRACER_BUNDLES__ROOT": str(bundles),
            "TRACER_BUNDLES__MAPPINGS_DIR": str(ROOT / "config/source_mappings"),
            "TRACER_LIVE__ROOT": str(sources),
            "TRACER_LIVE__SNAPSHOTS": str(output / "snapshots"),
            "TRACER_GATEWAY__URL": "http://127.0.0.1:8081",
            "TRACER_AUTH__LISTEN": os.environ.get("TRACER_STACK_LISTEN", "127.0.0.1"),
            "TRACER_GATEWAY_TOKEN": secrets.token_urlsafe(24),
            "TRACER_INTERNAL_TOKEN": secrets.token_urlsafe(24),
            "TRACER_SESSION_SECRET": secrets.token_urlsafe(32),
            "TRACER_WEBHOOK_SECRET": secrets.token_urlsafe(32),
            "TRACER_DEMO_REVIEWER": f"reviewer:{secrets.token_urlsafe(16)}",
            "TRACER_EVAL_LOCK": "false",
            "TRACER_RUNS_DIR": str(output / "runs"),
            "TRACER_PLAYBOOKS_DIR": str(ROOT / "playbooks"),
            "TRACER_PROMPTS_DIR": str(ROOT / "prompts"),
        }
    )


def model_settings(model: dict[str, str] | None) -> dict[str, str]:
    return model if model is not None else {"TRACER_MODEL__ENABLED": "false"}


@contextmanager
def stack(env: dict[str, str], logs: Path) -> Iterator[list[subprocess.Popen[bytes]]]:
    logs.mkdir(parents=True, exist_ok=True)
    user = os.environ.get("TRACER_STACK_USER") or None
    if user:
        env = env | {"HOME": "/tmp"}
        for key in ("TRACER_LIVE__SNAPSHOTS", "TRACER_RUNS_DIR"):
            Path(env[key]).mkdir(parents=True, exist_ok=True)
            shutil.chown(env[key], user, user)
    processes = []
    try:
        for name, code in SERVICES.items():
            log = (logs / f"{name}.log").open("wb")
            processes.append(
                subprocess.Popen(
                    [sys.executable, "-c", code], cwd=ROOT, env=env, stdout=log, stderr=log, user=user
                )
            )
        yield processes
    finally:
        for process in processes:
            process.terminate()
        for process in processes:
            try:
                process.wait(10)
            except subprocess.TimeoutExpired:
                process.kill()


def wait_ready(processes: list[subprocess.Popen[bytes]], seconds: int) -> None:
    deadline = time.monotonic() + seconds
    targets = ["http://127.0.0.1:8081/healthz", f"{API}/healthz"]
    while time.monotonic() < deadline:
        dead = [name for name, p in zip(SERVICES, processes, strict=True) if p.poll() is not None]
        if dead:
            sys.exit(f"service stopped during startup: {', '.join(dead)} (see the logs folder)")
        try:
            if all(httpx.get(url, timeout=2).status_code == 200 for url in targets):
                return
        except httpx.TransportError:
            pass
        time.sleep(1)
    sys.exit(f"services were not ready within {seconds} s")


def wait_package(client: httpx.Client, incident: str, seconds: int) -> dict[str, Any]:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        detail = client.get(f"/incidents/{incident}").raise_for_status().json()

        if detail.get("current_revision") and detail["status"] != "investigating":
            revision = detail["current_revision"]
            package = client.get(f"/incidents/{incident}/packages/{revision}").raise_for_status().json()
            return {"incident": incident, "package": package, "status": detail["status"]}
        if detail["status"] == "failed":
            raise RuntimeError(f"incident {incident} failed before publishing a package")
        time.sleep(1)
    raise TimeoutError(f"incident {incident} did not publish a package within {seconds} s")


def send(client: httpx.Client, secret: str, alert: dict[str, Any]) -> str:
    body = json.dumps(alert).encode()
    response = client.post("/alerts", content=body, headers=headers(secret, body))
    response.raise_for_status()
    return str(response.json()["incident_id"])


def summary(result: dict[str, Any], folder: Path, problems: list[str]) -> dict[str, Any]:
    p = result["package"]
    recommendation = p.get("recommendation") or {}
    source = p["identity"].get("input_source") or {}
    return {
        "incident": result["incident"],
        "status": result["status"],
        "milestone": p["identity"].get("milestone"),
        "verdict": p["observation"]["verdict"],
        "first_failing_component": p["observation"]["locations"].get("first_failing_component"),
        "cause_grade": p["diagnosis"].get("cause_grade"),
        "mechanism": p["diagnosis"].get("leading_mechanism"),
        "recommendation": recommendation.get("status"),
        "review": (p.get("review") or {}).get("decision_state"),
        "input": source.get("mode"),
        "files": source.get("files"),
        "digest": source.get("digest"),
        "model_calls": p["run_declaration"].get("model_calls"),
        "export": str(folder),
        "export_problems": problems,
    }


def run_alerts(
    alerts: list[dict[str, Any]],
    milestone: int,
    sources: Path,
    bundles: Path,
    output: Path,
    database: str,
    timeout: int,
    model: dict[str, str] | None = None,
    keep: bool = False,
    names: list[str] | None = None,
    concurrent: bool = False,
    retry: bool = False,
) -> dict[str, Any]:
    output.mkdir(parents=True, exist_ok=False)
    prepare_database(database)
    env = environment(database, milestone, bundles, sources, output, model)
    results = []
    started = time.monotonic()
    with stack(env, output / "logs") as processes:
        wait_ready(
            processes, 120 + (int(float(env.get("TRACER_MODEL__STARTUP_WAIT_S", "0"))) if model else 0)
        )
        ready = round(time.monotonic() - started, 1)
        with httpx.Client(base_url=API, timeout=30) as client:
            user, password = env["TRACER_DEMO_REVIEWER"].split(":", 1)
            login(client, user, password)
            prepared = [
                dict(alert)
                | {"source_event_id": f"{alert.get('source_event_id', 'alert')}-{secrets.token_hex(4)}"}
                for alert in alerts
            ]
            secret = env["TRACER_WEBHOOK_SECRET"]
            sent_at: dict[int, float] = {}
            incidents: dict[int, str] = {}
            retried: list[bool] = []
            for index, alert in enumerate(prepared):
                if concurrent or index == 0:
                    sent_at[index] = time.monotonic()
                    incidents[index] = send(client, secret, alert)
                    if retry:
                        retried.append(send(client, secret, alert) == incidents[index])
            for index, alert in enumerate(prepared):
                if index not in incidents:
                    sent_at[index] = time.monotonic()
                    incidents[index] = send(client, secret, alert)
                    if retry:
                        retried.append(send(client, secret, alert) == incidents[index])
                result = wait_package(client, incidents[index], timeout)
                elapsed = round(time.monotonic() - sent_at[index], 1)
                folder = export_run(client, output / "exports", result)
                label = names[index] if names else f"alert-{index + 1}"
                results.append(
                    {"alert": label, "end_to_end_s": elapsed} | summary(result, folder, check_export(folder))
                )
            report = {
                "milestone": milestone,
                "ready_s": ready,
                "model": bool(model),
                "concurrent": concurrent,
                "duplicate_deliveries_deduplicated": all(retried) if retry else None,
                "results": results,
            }
            (output / "stack.json").write_text(json.dumps(report, indent=1))
            if keep:
                print(json.dumps(report, indent=1))
                print(
                    f"Open http://127.0.0.1:8080 and sign in as {user} with password {password}. Ctrl-C stops."
                )
                try:
                    while all(p.poll() is None for p in processes):
                        time.sleep(2)
                except KeyboardInterrupt:
                    pass
    return report


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Start the gateway, worker and API as local processes on a throwaway database,"
        " send signed alerts, wait for their packages and validate the exports."
    )
    parser.add_argument("alerts", type=Path, nargs="+")
    parser.add_argument("--milestone", type=int, choices=(1, 2), default=2)
    parser.add_argument("--sources", type=Path, required=True)
    parser.add_argument("--bundles", type=Path, default=ROOT / "eval/cases")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--database", default="tracer_stack_tmp")
    parser.add_argument("--timeout", type=int, default=300)
    parser.add_argument("--model", choices=["rules", "local"], default="rules")
    parser.add_argument(
        "--keep", action="store_true", help="keep the stack running for review until interrupted"
    )
    args = parser.parse_args()
    if not args.database.startswith("tracer_") or not args.database.endswith("_tmp"):
        sys.exit("the database name must start with tracer_ and end with _tmp: it is dropped and recreated")
    report = run_alerts(
        [json.loads(p.read_text()) for p in args.alerts],
        args.milestone,
        args.sources.resolve(),
        args.bundles.resolve(),
        args.output.resolve(),
        args.database,
        args.timeout,
        model_environment() if args.model == "local" else None,
        args.keep,
        [p.name for p in args.alerts],
    )
    if not args.keep:
        print(json.dumps(report, indent=1))
    if any(r["export_problems"] for r in report["results"]):
        sys.exit(1)


if __name__ == "__main__":
    main()

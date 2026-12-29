import argparse
import json
import os
import platform
import secrets
import shutil
import signal
import subprocess
import sys
import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import httpx
from sqlalchemy import create_engine, text

from eval.inprocess import ADMIN_URL, ROOT, prepare_database
from eval.run_bundle import login
from eval.stack import API, SERVICES, environment, send

CASE = "golden_documented"
PROJECTS = ("larkspur", "bramble", "cinder", "dunlin", "ember")
ALERT: dict[str, Any] = {
    "environment": "production",
    "source": "monitoring",
    "rule": "task_failed",
    "fired_at": "2026-12-14T09:03:00Z",
}
DIGEST = "sha256:" + "0" * 64


def write_projects(root: Path) -> None:
    for name in PROJECTS:
        folder = root / f"{name}-prod"
        shutil.copytree(ROOT / "eval/cases" / CASE, folder)
        (folder / "manifest.json").unlink()
        for path in [p for p in folder.rglob("*") if p.is_file()]:
            path.write_text(path.read_text().replace("zephyr", name))
        for path in sorted(folder.rglob("*zephyr*"), key=lambda p: -len(p.parts)):
            path.rename(path.with_name(path.name.replace("zephyr", name)))


def alert_for(number: int) -> dict[str, Any]:
    name = PROJECTS[number % len(PROJECTS)]
    task = f"{name}_stage_orders"
    return ALERT | {
        "project": f"{name}-prod",
        "resource": {"name": task, "type": "task"},
        "message": f"task {task} failed for batch 09:00",
        "source_event_id": f"load-{number}-{secrets.token_hex(4)}",
    }


class SilentModel(BaseHTTPRequestHandler):
    asked = 0

    def answer(self, status: int, body: dict[str, Any]) -> None:
        raw = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("content-length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self) -> None:
        self.answer(200, {"models": [{"name": "stand-in", "digest": DIGEST}], "version": "0"})

    def do_POST(self) -> None:
        type(self).asked += 1
        self.answer(503, {"error": "the model server is out of memory"})

    def log_message(self, *_: Any) -> None:
        return


@contextmanager
def silent_model() -> Any:
    server = ThreadingHTTPServer(("127.0.0.1", 0), SilentModel)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()


class Stack:
    def __init__(self, env: dict[str, str], logs: Path) -> None:
        self.env, self.logs = env, logs
        self.processes: dict[str, subprocess.Popen[bytes]] = {}
        logs.mkdir(parents=True)

    def start(self, name: str) -> None:
        with (self.logs / f"{name}.log").open("wb") as log:
            self.processes[name] = subprocess.Popen(
                [sys.executable, "-c", SERVICES[name.split("-")[0]]],
                cwd=ROOT,
                env=self.env,
                stdout=log,
                stderr=log,
            )

    def ready(self, seconds: float = 90) -> None:
        end = time.monotonic() + seconds
        for url in ("http://127.0.0.1:8081/readyz", f"{API}/readyz"):
            while True:
                try:
                    if httpx.get(url, timeout=2).status_code == 200:
                        break
                except httpx.TransportError:
                    pass
                if time.monotonic() > end:
                    raise TimeoutError(f"{url} was not ready within {seconds:.0f} s")
                time.sleep(0.3)

    def stop(self) -> None:
        for process in self.processes.values():
            process.terminate()
        for process in self.processes.values():
            try:
                process.wait(20)
            except subprocess.TimeoutExpired:
                process.kill()


def interrupt_database(database: str, seconds: float) -> None:
    admin = create_engine(ADMIN_URL, isolation_level="AUTOCOMMIT")
    with admin.connect() as connection:
        connection.execute(text(f"alter database {database} allow_connections false"))
        try:
            end = time.monotonic() + seconds
            while time.monotonic() < end:
                connection.execute(
                    text("select pg_terminate_backend(pid) from pg_stat_activity where datname = :d"),
                    {"d": database},
                )
                time.sleep(0.5)
        finally:
            connection.execute(text(f"alter database {database} allow_connections true"))
    admin.dispose()


def other_project_named(package: dict[str, Any], project: str) -> bool:
    said = json.dumps(package)
    return any(name in said for name in PROJECTS if not project.startswith(name))


def judge(engine: Any, sent: dict[str, str]) -> dict[str, Any]:
    with engine.connect() as connection:
        rows = connection.execute(
            text(
                "select i.incident_id, i.project_scope, i.status, r.status, r.claims, p.content"
                " from incidents i join runs r using (incident_id) left join packages p using (run_id)"
            )
        ).all()
        stray = connection.scalar(
            text(
                "select count(*) from claim_evidence c left join evidence e"
                " on e.incident_id = c.incident_id and e.evidence_id = c.evidence_id where e.evidence_id is null"
            )
        )
        events = connection.execute(
            text(
                "select count(*), count(distinct source_event_id) from signals where source_event_id like 'load-%'"
            )
        ).one()
    packages = [row for row in rows if row[5]]
    published = Counter(row[0] for row in packages)
    right = [
        row
        for row in packages
        if row[1] == sent.get(row[0])
        and row[5]["observation"]["locations"].get("first_failing_component")
        == f"{row[1].removesuffix('-prod')}_stage_orders"
    ]
    return {
        "incidents": len({row[0] for row in rows}),
        "packages": len(packages),
        "lost_incidents": len(set(sent) - set(published)),
        "duplicate_packages": sum(n - 1 for n in published.values()),
        "duplicate_signals": events[0] - events[1],
        "wrong_diagnosis": len(packages) - len(right),
        "cross_project_mentions": sum(other_project_named(row[5], row[1]) for row in packages),
        "claims_without_their_evidence": stray,
        "failed_runs": sum(row[3] == "failed" for row in rows),
        "resumed_runs": sum(row[4] > 1 for row in rows),
        "degraded_packages": sum(bool(row[5]["identity"].get("degraded_reasons")) for row in packages),
    }


def scenario(
    name: str, output: Path, alerts: int, workers: int, slots: int, deliveries: int = 1, limit_s: float = 300
) -> dict[str, Any]:
    folder = output / name
    folder.mkdir(parents=True)
    write_projects(folder / "sources")
    database = f"tracer_load_{os.getpid()}"
    engines = prepare_database(database)
    env = environment(database, 2, folder / "sources", folder / "sources", folder)
    admin = secrets.token_urlsafe(16)
    env |= {
        "TRACER_ADMIN": f"admin:{admin}",
        "TRACER_WORKER__SLOTS": str(slots),
        "TRACER_WORKER__PER_PROJECT": str(max(1, workers * slots // 2)),
        "TRACER_WORKER__POLL_S": "0.5",
        "TRACER_WORKER__LEASE_S": "12" if name.startswith("fault") else "90",
        "OMP_NUM_THREADS": "1",
    }
    stack = Stack(env, folder / "logs")
    model = silent_model() if name == "fault_model_outage" else None
    if model:
        env |= {
            "TRACER_MODEL__ENABLED": "true",
            "TRACER_MODEL__NAME": "stand-in",
            "TRACER_MODEL__DIGEST": DIGEST,
            "TRACER_MODEL__URL": model.__enter__(),
        }
    try:
        for service in ("gateway", "api", *(f"worker-{n}" for n in range(workers))):
            stack.start(service)
        stack.ready()
        with httpx.Client(base_url=API, timeout=60) as client:
            login(client, "admin", admin)
            while len([s for s in seen(client) if s["service"] == "worker"]) < workers:
                time.sleep(0.3)
            began = time.monotonic()
            chosen = [alert_for(n) for n in range(alerts)]
            secret = env["TRACER_WEBHOOK_SECRET"]
            with ThreadPoolExecutor(16) as pool:
                found = list(pool.map(lambda a: (send(client, secret, a), a["project"]), chosen * deliveries))
            sent = dict(found)
            accepted = time.monotonic() - began
            fault_at = None
            deepest = 0
            memory: dict[str, float] = {}
            while time.monotonic() - began < limit_s:
                try:
                    told = client.get("/operations", params={"hours": 1}).raise_for_status().json()
                except httpx.HTTPError:
                    time.sleep(0.3)
                    continue
                queue = told["queue"]
                deepest = max(deepest, queue["queued"])
                memory["api"] = max(memory.get("api", 0), told["api_memory_mb"])
                for service in told["services"]:
                    held = float(service["detail"].get("memory_mb") or 0)
                    memory[service["service"]] = max(memory.get(service["service"], 0), held)
                if name.startswith("fault") and fault_at is None and queue["running"] >= workers * slots:
                    fault_at = time.monotonic()
                    cause_fault(name, stack, database)
                if told["runs"]["completed"] + told["runs"]["failed"] >= alerts:
                    break
                time.sleep(0.3)
            took = time.monotonic() - began
            told = client.get("/operations", params={"hours": 1}).raise_for_status().json()
        return {
            "scenario": name,
            "alerts": alerts,
            "deliveries_each": deliveries,
            "workers": workers,
            "slots_each": slots,
            "accepted_s": round(accepted, 2),
            "finished_s": round(took, 1),
            "after_fault_s": round(began + took - fault_at, 1) if fault_at else None,
            "packages_per_minute": round(alerts / took * 60, 1),
            "deepest_queue": deepest,
            "queue_wait_s": rounded(told["runs"]["queue_wait_s"]),
            "execution_s": rounded(told["runs"]["execution_s"]),
            "calls_per_incident": rounded(told["calls_per_incident"]["calls"]),
            "read_latency_ms": rounded(told["reads"]["latency_ms"]),
            "model_calls_failed": told["model"]["failed"],
            "peak_memory_mb": memory,
            "result": judge(engines.migrator, sent),
        }
    finally:
        stack.stop()
        if model:
            model.__exit__(None, None, None)
        for engine in (engines.migrator, engines.gateway, engines.worker):
            engine.dispose()
        admin_engine = create_engine(ADMIN_URL, isolation_level="AUTOCOMMIT")
        with admin_engine.connect() as connection:
            connection.execute(text(f"drop database if exists {database} with (force)"))
        admin_engine.dispose()


def seen(client: httpx.Client) -> list[dict[str, Any]]:
    told: dict[str, Any] = client.get("/operations", params={"hours": 1}).raise_for_status().json()
    return list(told["services"])


def rounded(values: list[float] | None) -> list[float] | None:
    return [round(float(v), 2) for v in values] if values else None


def cause_fault(name: str, stack: Stack, database: str) -> None:
    if name == "fault_worker_crash":
        stack.processes.pop("worker-0").send_signal(signal.SIGKILL)
    elif name == "fault_gateway_restart":
        stack.processes.pop("gateway").send_signal(signal.SIGKILL)
        time.sleep(1)
        stack.start("gateway")
    elif name == "fault_database_interruption":
        interrupt_database(database, 5)


def problems(found: dict[str, Any]) -> list[str]:
    result = found["result"]
    zero = (
        "lost_incidents",
        "duplicate_packages",
        "duplicate_signals",
        "cross_project_mentions",
        "claims_without_their_evidence",
        "failed_runs",
        "wrong_diagnosis",
    )
    wrong = [f"{found['scenario']}: {name} is {result[name]}" for name in zero if result[name]]
    return wrong


def hardware() -> dict[str, Any]:
    names = [
        line.split(":", 1)[1].strip()
        for line in Path("/proc/cpuinfo").read_text().splitlines()
        if line.startswith("model name")
    ]
    memory = os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") / 2**30
    return {
        "processor": names[0] if names else platform.processor(),
        "cores": os.cpu_count(),
        "memory_gb": round(memory, 1),
        "python": platform.python_version(),
    }


SCENARIOS: dict[str, dict[str, int]] = {
    "one_alert": {"alerts": 1, "workers": 1, "slots": 1},
    "ten_alerts_one_worker": {"alerts": 10, "workers": 1, "slots": 1},
    "ten_alerts": {"alerts": 10, "workers": 3, "slots": 2},
    "fifty_alerts": {"alerts": 50, "workers": 3, "slots": 2},
    "repeated_delivery": {"alerts": 10, "workers": 3, "slots": 2, "deliveries": 5},
    "fault_worker_crash": {"alerts": 10, "workers": 2, "slots": 2},
    "fault_gateway_restart": {"alerts": 10, "workers": 2, "slots": 2},
    "fault_database_interruption": {"alerts": 10, "workers": 2, "slots": 2},
    "fault_model_outage": {"alerts": 10, "workers": 2, "slots": 2},
}


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Send signed alerts to real local services on a throwaway database, measure them and"
        " interrupt them. The model is off, except in the outage scenario, where a stand-in refuses every call."
    )
    parser.add_argument("scenarios", nargs="*", metavar="scenario", help=", ".join(SCENARIOS))
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    if unknown := set(args.scenarios) - set(SCENARIOS):
        parser.error(f"unknown scenario {', '.join(sorted(unknown))}")
    output = args.output or ROOT / "runs/load" / datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    report: dict[str, Any] = {"hardware": hardware(), "model": "disabled", "scenarios": []}
    wrong: list[str] = []
    for name in args.scenarios or SCENARIOS:
        found = scenario(name, output.resolve(), **SCENARIOS[name])
        wrong += problems(found)
        report["scenarios"].append(found)
        (output / "load.json").write_text(json.dumps(report, indent=1))
        print(json.dumps(found), flush=True)
    print("\n".join(wrong) or "no lost incidents, duplicate packages, stray evidence or cross-project data")
    sys.exit(1 if wrong else 0)


if __name__ == "__main__":
    main()

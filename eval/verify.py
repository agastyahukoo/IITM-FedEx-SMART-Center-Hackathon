import argparse
import asyncio
import hashlib
import html
import json
import os
import platform
import shutil
import subprocess
import sys
import time
import traceback
import xml.etree.ElementTree as ElementTree
import zipfile
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx

from eval import capacity
from eval.inprocess import ROOT, prepare_database
from eval.semantic import semantic_issues

REGRESSION = {"repair": ROOT / "eval/repair/bundles", "review4": ROOT / "eval/review4/bundles"}
INPUTS = [
    ROOT / "eval/cases",
    ROOT / "eval/repair/bundles",
    ROOT / "eval/review4/bundles",
    ROOT / "eval/live_example",
]
REGRESSION_TESTS = ["tests/test_review4.py", "tests/test_repair_bundles.py", "tests/test_semantic.py"]
REVIEW_TESTS = [
    "tests/test_review_flows.py",
    "tests/test_review.py",
    "tests/test_api_core.py",
    "tests/test_auth.py",
]
PULL_RETRIES = 3


@dataclass
class Phase:
    name: str
    title: str
    mandatory: bool = True
    status: str = "PENDING"
    reason: str = ""
    seconds: float = 0.0
    details: dict[str, Any] = field(default_factory=dict)


def log(message: str) -> None:
    print(f"[{datetime.now(UTC).strftime('%H:%M:%S')}] {message}", flush=True)


def digest(folder: Path) -> str:
    h = hashlib.sha256()
    for path in sorted(p for p in folder.rglob("*") if p.is_file()):
        h.update(str(path.relative_to(folder)).encode())
        h.update(path.read_bytes())
    return h.hexdigest()


def run(
    command: list[str], logfile: Path, timeout: int, cwd: Path = ROOT, env: dict[str, str] | None = None
) -> int:
    logfile.parent.mkdir(parents=True, exist_ok=True)
    with logfile.open("w") as out:
        try:
            return subprocess.run(
                command, cwd=cwd, stdout=out, stderr=subprocess.STDOUT, timeout=timeout, env=env, check=False
            ).returncode
        except subprocess.TimeoutExpired:
            out.write(f"\nstopped after {timeout} s\n")
            return 124


def test_environment() -> dict[str, str]:
    return {
        k: v
        for k, v in os.environ.items()
        if not k.startswith(("TRACER_MODEL__", "TRACER_STACK_")) and k != "TRACER_VERIFY_MODE"
    }


def junit(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {"tests": 0, "failed": [], "skipped": 0}
    root = ElementTree.parse(path).getroot()
    cases = list(root.iter("testcase"))
    failed = [
        f"{c.get('classname', '')}::{c.get('name', '')}"
        for c in cases
        if c.find("failure") is not None or c.find("error") is not None
    ]
    skipped = sum(1 for c in cases if c.find("skipped") is not None)
    return {"tests": len(cases), "failed": failed, "skipped": skipped}


def memory_gb() -> float | None:
    return capacity.memory_gb()


class Verifier:
    def __init__(self, output: Path, offline: bool, repeats: int) -> None:
        self.output = output
        self.offline = offline
        self.repeats = repeats
        self.url = os.environ.get("TRACER_MODEL__URL", "http://ollama:11434")
        self.logs = output / "logs"
        self.logs.mkdir(parents=True, exist_ok=True)
        self.phases: list[Phase] = []
        self.inputs: dict[str, str] = {}
        self.model_choice: dict[str, Any] = {}
        self.skipped: list[str] = []

    def phase(self, name: str, title: str, action: Callable[[Phase], None], mandatory: bool = True) -> Phase:
        phase = Phase(name, title, mandatory)
        self.phases.append(phase)
        log(f"{title} ...")
        started = time.monotonic()
        try:
            action(phase)
        except Exception as error:
            phase.status, phase.reason = "FAIL", f"{type(error).__name__}: {str(error)[:300]}"
            (self.logs / f"{name}.error.txt").write_text(traceback.format_exc())
        phase.seconds = round(time.monotonic() - started, 1)
        if phase.status == "PENDING":
            phase.status = "PASS"
        log(f"{title}: {phase.status} {phase.reason}")
        self.write_summary()
        return phase

    def environment(self, phase: Phase) -> None:
        memory = memory_gb()
        free = shutil.disk_usage(self.output).free / 1e9
        phase.details = {
            "cpus": os.cpu_count(),
            "memory_available_gb": None if memory is None else round(memory, 1),
            "results_disk_free_gb": round(free, 1),
            "accelerator": os.environ.get("TRACER_VERIFY_ACCELERATOR", "cpu"),
            "python": platform.python_version(),
            "launcher": os.environ.get("TRACER_VERIFY_LAUNCHER", "unknown"),
            "docker": os.environ.get("TRACER_VERIFY_DOCKER", "unknown"),
            "compose": os.environ.get("TRACER_VERIFY_COMPOSE", "unknown"),
            "run_id": os.environ.get("TRACER_VERIFY_RUN_ID", "local"),
        }
        if free < 1:
            phase.status, phase.reason = "BLOCKED", f"only {free:.1f} GB free for results"
        elif memory is not None and memory < 4:
            phase.status, phase.reason = (
                "BLOCKED",
                f"only {memory:.1f} GB memory available to Docker; 6 GB or more is needed",
            )
        else:
            phase.reason = f"{phase.details['cpus']} CPUs, {phase.details['memory_available_gb']} GB memory, {phase.details['accelerator']}"

    def snapshot_inputs(self, phase: Phase) -> None:
        self.inputs = {str(p.relative_to(ROOT)): digest(p) for p in INPUTS}
        phase.details = {"inputs": self.inputs}
        phase.reason = f"{len(self.inputs)} input folders fingerprinted"

    def model_setup(self, phase: Phase) -> None:
        deadline = time.monotonic() + 180
        version = None
        while time.monotonic() < deadline:
            try:
                version = httpx.get(f"{self.url}/api/version", timeout=5).json().get("version")
                break
            except (httpx.HTTPError, ValueError):
                time.sleep(3)
        if version is None:
            phase.status, phase.reason = "BLOCKED", "the local model server did not start within 180 s"
            return
        memory = memory_gb()
        wanted = ["qwen3-4b"] + (
            ["qwen3-8b"] if memory is None or memory >= capacity.PROFILES["qwen3-8b"]["min_memory_gb"] else []
        )
        pulls: dict[str, str] = {}
        for profile in wanted:
            pulls[profile] = self.ensure(capacity.PROFILES[profile])
        choice = capacity.choose(self.url)
        self.model_choice = choice
        phase.details = {"server_version": version, "pulls": pulls, "choice": choice}
        (self.output / "model_choice.json").write_text(json.dumps(choice, indent=1))
        if not choice["profile"]:
            phase.status = "BLOCKED"
            phase.reason = f"no pinned model is usable: {json.dumps(pulls)[:240]}"
            return
        phase.reason = (
            f"{choice['profile']} {choice['digest'][:19]}... on Ollama {version}: {choice['reason']}"
        )

    def ensure(self, spec: dict[str, Any]) -> str:
        try:
            if capacity.pinned(spec, capacity.installed(self.url).get(spec["name"])):
                return "already present with the pinned digest"
        except httpx.HTTPError as error:
            return f"server error: {error}"
        if self.offline:
            return "not present and the run is offline"
        last = ""
        for attempt in range(1, PULL_RETRIES + 1):
            try:
                with httpx.stream(
                    "POST",
                    f"{self.url}/api/pull",
                    json={"model": spec["name"]},
                    timeout=httpx.Timeout(30, read=600),
                ) as response:
                    for line in response.iter_lines():
                        if line and '"error"' in line:
                            last = line[:200]
            except httpx.HTTPError as error:
                last = str(error)[:200]
            found = capacity.installed(self.url).get(spec["name"])
            if capacity.pinned(spec, found):
                return f"downloaded on attempt {attempt}"
            if found:
                return f"downloaded digest {found} does not match the pinned {spec['digest']}"
            time.sleep(5 * attempt)
        return f"download failed after {PULL_RETRIES} attempts: {last}"

    def regression(self, phase: Phase) -> None:
        from eval.submission import clear_work, export_suite

        cases: dict[str, dict[str, Any]] = {}
        for milestone in (1, 2):
            engines = prepare_database(f"tracer_verify_level{milestone}")
            for suite, folder in REGRESSION.items():
                target = self.output / "cases" / f"level{milestone}"
                _, problems, _ = asyncio.run(export_suite(suite, folder, engines, target, None, milestone))
                clear_work(target)
                for package_file in sorted((target / suite).glob("*/package.json")):
                    package = json.loads(package_file.read_text())
                    label = package_file.parent.name
                    issues = [f"{c}: {m}" for c, m in semantic_issues(package)]
                    issues += [p for p in problems if p.startswith(f"{suite}/{label}")]
                    cases[f"level{milestone}/{suite}/{label}"] = {
                        "verdict": package["observation"]["verdict"],
                        "first_failing_component": package["observation"]["locations"].get(
                            "first_failing_component"
                        ),
                        "grade": package["diagnosis"].get("cause_grade"),
                        "recommendation": package["recommendation"]["status"],
                        "review": package["review"]["decision_state"],
                        "issues": issues,
                    }
        report = self.logs / "regression-tests.xml"
        code = run(
            [
                sys.executable,
                "-m",
                "pytest",
                "-q",
                "-p",
                "no:cacheprovider",
                "--tb=short",
                f"--junitxml={report}",
                *REGRESSION_TESTS,
            ],
            self.logs / "regression-tests.log",
            1800,
            env=test_environment(),
        )
        tests = junit(report)
        labels = {k.split("/", 2)[2] for k in cases}
        broken = {k: v["issues"] for k, v in cases.items() if v["issues"]}
        pending = [k for k, v in cases.items() if v["review"] != "awaiting_review"]
        level1_fix = [
            k
            for k, v in cases.items()
            if k.startswith("level1") and v["recommendation"] == "proposed_not_applied"
        ]
        phase.details = {"cases": cases, "reference_tests": tests, "exit_code": code}
        (self.output / "cases" / "cases.json").write_text(json.dumps(cases, indent=1))
        for failed, reason in (
            (len(labels) < 38, f"only {len(labels)} distinct cases ran"),
            (
                bool(broken),
                f"{len(broken)} packages failed the semantic or export checks: {sorted(broken)[:3]}",
            ),
            (bool(pending), f"{len(pending)} packages are not awaiting review"),
            (bool(level1_fix), f"{len(level1_fix)} Level 1 packages propose a change"),
            (
                code != 0 or bool(tests["failed"]),
                f"{len(tests['failed'])} reference checks failed: {tests['failed'][:3]}",
            ),
        ):
            if failed:
                phase.status, phase.reason = "FAIL", reason
                return
        phase.reason = (
            f"{len(labels)} cases x 2 levels exported and checked; {tests['tests']} reference checks passed"
        )

    def pytest_suite(self, phase: Phase) -> None:
        report = self.logs / "python-tests.xml"
        code = run(
            [
                sys.executable,
                "-m",
                "pytest",
                "-q",
                "-p",
                "no:cacheprovider",
                "--tb=short",
                f"--junitxml={report}",
            ],
            self.logs / "python-tests.log",
            3600,
            env=test_environment(),
        )
        tests = junit(report)
        phase.details = tests | {"exit_code": code}
        if code != 0 or tests["failed"]:
            phase.status, phase.reason = (
                "FAIL",
                f"{len(tests['failed'])} of {tests['tests']} failed: {tests['failed'][:3]}",
            )
        else:
            phase.reason = f"{tests['tests']} passed, {tests['skipped']} skipped"

    def review(self, phase: Phase) -> None:
        report = self.logs / "review-tests.xml"
        code = run(
            [
                sys.executable,
                "-m",
                "pytest",
                "-q",
                "-p",
                "no:cacheprovider",
                "--tb=short",
                f"--junitxml={report}",
                *REVIEW_TESTS,
            ],
            self.logs / "review-tests.log",
            1200,
            env=test_environment(),
        )
        tests = junit(report)
        phase.details = tests | {"exit_code": code}
        if code != 0 or tests["failed"]:
            phase.status, phase.reason = "FAIL", f"{len(tests['failed'])} failed: {tests['failed'][:3]}"
        else:
            phase.reason = f"approve, reject and request-more on separate copies, auth, CSRF, stale and duplicate decisions: {tests['tests']} checks passed"

    def ui(self, phase: Phase) -> None:
        ui = ROOT / "ui"
        results = {}
        env = {**os.environ, "CI": "1"}
        for name, command in (
            ("typecheck", ["npm", "run", "-s", "typecheck"]),
            ("unit", ["npm", "test", "--silent"]),
            ("browser", ["npm", "run", "-s", "e2e"]),
            ("licences", ["npm", "run", "-s", "licences"]),
        ):
            results[name] = run(command, self.logs / f"ui-{name}.log", 1200, cwd=ui, env=env)
        phase.details = {"exit_codes": results}
        failed = [k for k, v in results.items() if v != 0]
        if failed:
            phase.status, phase.reason = "FAIL", f"UI checks failed: {', '.join(failed)} (see logs/ui-*.log)"
        else:
            phase.reason = "type check, unit tests, browser tests and licence check passed"

    def live(self, phase: Phase) -> None:
        from eval.stack import run_alerts
        from testplatform.scenario import SCENARIOS, fresh

        root = self.output / "live"
        sources = root / "sources"
        now = datetime.now(UTC)
        made = {s: fresh(s, sources, seed=int(time.time()) % 100000, now=now) for s in sorted(SCENARIOS)}
        before = digest(sources)
        alerts = [m.alert | {"source_event_id": f"platform-{n}"} for n, m in enumerate(made.values(), 1)]
        report = run_alerts(
            alerts,
            milestone=1,
            sources=sources,
            bundles=ROOT / "eval/cases",
            output=root / "stack",
            database="tracer_verify_live",
            timeout=900,
            names=[m.project for m in made.values()],
            concurrent=True,
            retry=True,
        )
        unchanged = digest(sources) == before
        rows, wrong = [], []
        for (scenario, m), result in zip(made.items(), report["results"], strict=True):
            package = json.loads((Path(result["export"]) / "package.json").read_text())
            ok = result["verdict"] == m.expected["verdict"] and (
                not m.expected.get("first_failing_component")
                or result["first_failing_component"] == m.expected["first_failing_component"]
            )
            issues = [f"{c}: {msg}" for c, msg in semantic_issues(package)] + result["export_problems"]
            rows.append(
                {
                    "project": m.project,
                    "input": result["input"],
                    "verdict": result["verdict"],
                    "first_failing_component": result["first_failing_component"],
                    "review": result["review"],
                    "end_to_end_s": result["end_to_end_s"],
                    "matches_the_platform": ok,
                    "issues": issues,
                }
            )
            if (
                not ok
                or issues
                or result["input"] != "live_collection"
                or result["review"] != "awaiting_review"
            ):
                wrong.append(scenario)
        shutil.rmtree(sources, ignore_errors=True)
        phase.details = {
            "incidents": rows,
            "concurrent": True,
            "duplicate_deliveries_deduplicated": report["duplicate_deliveries_deduplicated"],
            "sources_unchanged": unchanged,
        }
        for failed, reason in (
            (not unchanged, "the platform's sources changed during the investigation"),
            (not report["duplicate_deliveries_deduplicated"], "a repeated delivery opened a second incident"),
            (
                bool(wrong),
                f"{len(wrong)} of {len(made)} fresh incidents were not diagnosed as the platform produced them",
            ),
        ):
            if failed:
                phase.status, phase.reason = "FAIL", reason
                return
        phase.reason = f"{len(made)} fresh incidents sent together as signed alerts, collected live and diagnosed; repeats deduplicated"

    def model_proof(self, phase: Phase) -> None:
        from eval.model_proof import prove

        if not self.model_choice.get("profile"):
            phase.status, phase.reason = "BLOCKED", "no verified local model is available"
            return
        os.environ |= {
            "TRACER_MODEL__URL": self.url,
            "TRACER_MODEL__PROFILE": self.model_choice["profile"],
            "TRACER_MODEL__NAME": self.model_choice["name"],
            "TRACER_MODEL__DIGEST": self.model_choice["digest"],
        }
        code = prove(self.output / "model_proof", self.repeats, 1, None, 900, "configured", self.model_choice)
        report = json.loads((self.output / "model_proof" / "report.json").read_text())
        phase.details = {
            k: report.get(k) for k in ("status", "reason", "mode", "comparison", "totals", "repeats")
        }
        phase.details["capacity"] = self.model_choice
        phase.status = {0: "PASS", 3: "BLOCKED"}.get(code, "FAIL")
        phase.reason = report.get("reason", "")

    def privacy(self, phase: Phase) -> None:
        redacted = self.redact_logs()
        expected = json.loads((ROOT / "eval/review4/expected.json").read_text())
        markers = [m for case in expected["bundles"].values() for m in case.get("privacy_markers", [])]
        secrets = [
            v for k, v in os.environ.items() if k.startswith("TRACER_PASSWORD_") or k.endswith("_SECRET")
        ]
        secrets = [s for s in secrets if len(s) >= 12]
        found = []
        for path in self.output.rglob("*"):
            if not path.is_file() or path.suffix == ".zip" or path.stat().st_size > 20_000_000:
                continue
            text = path.read_text(errors="ignore")
            found += [f"{path.relative_to(self.output)}: canary" for m in markers if m in text]
            found += [f"{path.relative_to(self.output)}: generated secret" for s in secrets if s in text]
        phase.details = {
            "markers_checked": len(markers),
            "secrets_checked": len(secrets),
            "secrets_redacted_from_logs": redacted,
            "found": found[:20],
        }
        if found:
            phase.status, phase.reason = (
                "FAIL",
                f"{len(found)} raw markers or secrets reached the results: {found[:2]}",
            )
        else:
            phase.reason = f"no raw canary or generated secret in any result file ({len(markers)} canaries, {len(secrets)} secrets checked)"

    def redact_logs(self) -> int:
        secrets = [v for k, v in os.environ.items() if k.startswith("TRACER_PASSWORD_") and len(v) >= 12]
        count = 0
        for path in self.logs.rglob("*"):
            if path.is_file() and path.suffix in {".log", ".xml", ".txt"}:
                text = path.read_text(errors="ignore")
                cleaned = text
                for secret in secrets:
                    cleaned = cleaned.replace(secret, "[redacted]")
                if cleaned != text:
                    count += 1
                    path.write_text(cleaned)
        return count

    def integrity(self, phase: Phase) -> None:
        after = {str(p.relative_to(ROOT)): digest(p) for p in INPUTS}
        changed = [k for k, v in after.items() if self.inputs.get(k) != v]
        phase.details = {"changed": changed}
        if changed:
            phase.status, phase.reason = "FAIL", f"inputs changed: {changed}"
        else:
            phase.reason = "every evidence input is byte-identical after the run"

    def overall(self) -> tuple[str, str]:
        if self.skipped:
            return "BLOCKED", f"checks skipped by request: {', '.join(self.skipped)}"
        mandatory = [p for p in self.phases if p.mandatory]
        for status in ("FAIL", "BLOCKED"):
            hit = [p for p in mandatory if p.status == status]
            if hit:
                return status, f"{hit[0].title}: {hit[0].reason}"
        return "PASS", "every mandatory check passed, including the real local model proof"

    def write_summary(self) -> dict[str, Any]:
        status, reason = self.overall()
        summary = {
            "status": status,
            "reason": reason,
            "run_id": os.environ.get("TRACER_VERIFY_RUN_ID", "local"),
            "finished_at": datetime.now(UTC).isoformat(timespec="seconds"),
            "phases": [asdict(p) for p in self.phases],
        }
        (self.output / "summary.json").write_text(json.dumps(summary, indent=1, default=str))
        return summary

    def usage_totals(self) -> dict[str, Any]:
        def total(files: list[Path]) -> dict[str, Any]:
            usages = [json.loads(p.read_text()) for p in files]
            keys = (
                "model_calls",
                "model_calls_completed",
                "model_calls_failed",
                "input_tokens",
                "generated_tokens",
                "retries",
            )
            sums: dict[str, Any] = {k: sum(int(u.get(k) or 0) for u in usages) for k in keys}
            sums["packages"] = len(usages)
            sums["external_services"] = sorted({s for u in usages for s in u.get("external_services") or []})
            sums["models"] = sorted({u.get("model_name") for u in usages if u.get("model_name")})
            return sums

        groups = {
            "rules_only_regression": sorted((self.output / "cases").rglob("usage.json")),
            "rules_only_live": sorted((self.output / "live").rglob("usage.json")),
            "model_proof_rules_baseline": sorted((self.output / "model_proof" / "rules").rglob("usage.json")),
            "model_proof_model_runs": sorted((self.output / "model_proof" / "model").rglob("usage.json")),
        }
        totals = {name: total(files) for name, files in groups.items()}
        proof = self.output / "model_proof" / "report.json"
        if proof.exists():
            reported = json.loads(proof.read_text()).get("totals", {})
            model = totals["model_proof_model_runs"]
            totals["reconciled"] = (
                reported.get("model_calls_attempted") == model["model_calls"]
                and reported.get("input_tokens") == model["input_tokens"]
            )
        (self.output / "usage_totals.json").write_text(json.dumps(totals, indent=1))
        return totals

    def finish(self) -> int:
        summary = self.write_summary()
        totals = self.usage_totals()
        (self.output / "usage_declaration.md").write_text(declaration(summary, totals, self.model_choice))
        (self.output / "presentation_measured.html").write_text(measured(summary, totals))
        proof = self.output / "model_proof" / "report.md"
        if proof.exists():
            shutil.copy(proof, self.output / "model_vs_rules.md")
        (self.output / "index.html").write_text(dashboard(summary, totals, self.output))
        sums = []
        for path in sorted(self.output.rglob("*")):
            if path.is_file() and path.name not in {"checksums.sha256", "Tracer-final-evidence.zip"}:
                sums.append(
                    f"{hashlib.sha256(path.read_bytes()).hexdigest()}  {path.relative_to(self.output)}"
                )
        (self.output / "checksums.sha256").write_text("\n".join(sums) + "\n")
        with zipfile.ZipFile(self.output / "Tracer-final-evidence.zip", "w", zipfile.ZIP_DEFLATED) as archive:
            for path in sorted(self.output.rglob("*")):
                if (
                    path.is_file()
                    and path.name != "Tracer-final-evidence.zip"
                    and "/sources/" not in str(path)
                ):
                    archive.write(path, f"Tracer-final-evidence/{path.relative_to(self.output)}")
        status = summary["status"]
        (self.output / "RESULT.txt").write_text(f"{status} {summary['reason']}\n")
        print(f"RESULT {status}: {summary['reason']}", flush=True)
        return {"PASS": 0, "FAIL": 1}.get(status, 2)


def declaration(summary: dict[str, Any], totals: dict[str, Any], choice: dict[str, Any]) -> str:
    lines = [
        "# Usage declaration (measured by this verification run)",
        "",
        f"Run {summary['run_id']}, finished {summary['finished_at']}, overall {summary['status']}.",
        "",
        f"Local model: {choice.get('name') or 'none'} {choice.get('digest') or ''} ({choice.get('reason', 'not chosen')}).",
        "Sampling: seed 42, temperature 0.2, context 8192 tokens, thinking off. The model runs on this machine through Ollama; no hosted model or external service is called.",
        "",
        "Rules-only and model runs are counted separately and never added together.",
        "",
        "| Group | Packages | Model calls | Completed | Failed | Input tokens | Generated tokens | External services |",
        "|---|---:|---:|---:|---:|---:|---:|---|",
    ]
    for name, t in totals.items():
        if isinstance(t, dict):
            lines.append(
                f"| {name} | {t['packages']} | {t['model_calls']} | {t['model_calls_completed']} | {t['model_calls_failed']}"
                f" | {t['input_tokens']} | {t['generated_tokens']} | {', '.join(t['external_services']) or 'none'} |"
            )
    lines += ["", f"Model-run totals match the proof report: {totals.get('reconciled', 'not measured')}.", ""]
    return "\n".join(lines)


def measured(summary: dict[str, Any], totals: dict[str, Any]) -> str:
    rows = "".join(
        f"<tr><td>{html.escape(p['title'])}</td><td class='{p['status']}'>{p['status']}</td><td>{html.escape(p['reason'])}</td></tr>"
        for p in summary["phases"]
    )
    return (
        "<!doctype html><meta charset='utf-8'><title>Measured on the reviewer's machine</title>"
        "<style>body{font:15px system-ui;margin:2rem}td{padding:.3rem .6rem;border-bottom:1px solid #ddd}.PASS{color:#176b2c}.FAIL{color:#a11}.BLOCKED{color:#8a5a00}</style>"
        f"<h1>Measured results</h1><p>Run {html.escape(summary['run_id'])} at {summary['finished_at']}: <b>{summary['status']}</b></p>"
        f"<table>{rows}</table>"
    )


def dashboard(summary: dict[str, Any], totals: dict[str, Any], output: Path) -> str:
    colour = {"PASS": "#176b2c", "FAIL": "#a11", "BLOCKED": "#8a5a00"}[summary["status"]]
    rows = "".join(
        f"<tr><td>{html.escape(p['title'])}</td><td class='{p['status']}'>{p['status']}</td><td>{p['seconds']} s</td><td>{html.escape(p['reason'])}</td></tr>"
        for p in summary["phases"]
    )
    cases = output / "cases" / "cases.json"
    case_rows = ""
    if cases.exists():
        for name, c in json.loads(cases.read_text()).items():
            report = f"cases/{name}/report.html"
            case_rows += (
                f"<tr><td><a href='{html.escape(report)}'>{html.escape(name)}</a></td><td>{html.escape(str(c['verdict']))}</td>"
                f"<td>{html.escape(str(c['first_failing_component']))}</td><td>{html.escape(str(c['grade']))}</td>"
                f"<td>{html.escape(str(c['recommendation']))}</td><td>{'ok' if not c['issues'] else html.escape('; '.join(c['issues'])[:200])}</td></tr>"
            )
    links = "".join(
        f"<li><a href='{name}'>{name}</a></li>"
        for name in (
            "summary.json",
            "model_vs_rules.md",
            "usage_totals.json",
            "usage_declaration.md",
            "presentation_measured.html",
            "checksums.sha256",
            "Tracer-final-evidence.zip",
            "logs/",
        )
    )
    return f"""<!doctype html><html lang="en"><meta charset="utf-8"><title>Tracer verification: {summary["status"]}</title>
<style>body{{font:15px/1.45 system-ui,sans-serif;margin:2rem;max-width:1200px;color:#1b1b1b}}h1{{margin:0}}
.banner{{padding:1rem 1.25rem;border-radius:8px;color:#fff;background:{colour};margin:1rem 0}}
table{{border-collapse:collapse;width:100%;margin:1rem 0}}td,th{{text-align:left;padding:.35rem .6rem;border-bottom:1px solid #e3e3e3;vertical-align:top}}
.PASS{{color:#176b2c;font-weight:600}}.FAIL{{color:#a11;font-weight:600}}.BLOCKED{{color:#8a5a00;font-weight:600}}</style>
<h1>Tracer verification</h1>
<div class="banner"><b>{summary["status"]}</b> &mdash; {html.escape(summary["reason"])}</div>
<p>Run {html.escape(summary["run_id"])}, finished {summary["finished_at"]}. Every package below is awaiting human review; nothing was approved or applied automatically.</p>
<h2>Checks</h2><table><tr><th>Check</th><th>Result</th><th>Time</th><th>Detail</th></tr>{rows}</table>
<h2>Files</h2><ul>{links}</ul>
<h2>Regression packages</h2><table><tr><th>Case</th><th>Verdict</th><th>First failing component</th><th>Grade</th><th>Proposal</th><th>Checks</th></tr>{case_rows}</table>
</html>"""


def main() -> None:
    parser = argparse.ArgumentParser(description="Run every release check and write a results folder")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--offline", action="store_true")
    parser.add_argument("--repeats", type=int, default=3)
    parser.add_argument("--skip", nargs="*", default=[], help="phases to skip during development")
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    v = Verifier(args.output.resolve(), args.offline, args.repeats)
    steps: list[tuple[str, str, Callable[[Phase], None], bool]] = [
        ("environment", "Machine and Docker resources", v.environment, True),
        ("inputs", "Evidence inputs fingerprinted", v.snapshot_inputs, True),
        ("model", "Local model pinned, verified and sized", v.model_setup, True),
        ("regression", "38 regression cases at Level 1 and Level 2", v.regression, True),
        (
            "live",
            "Fresh incidents from the test platform through the real API, gateway and worker",
            v.live,
            True,
        ),
        ("model_proof", "Model proof: rules-only baseline and repeated model runs", v.model_proof, True),
        ("review", "Level 2 review decisions", v.review, True),
        ("python", "Full Python test suite", v.pytest_suite, True),
        ("ui", "UI type check, unit, browser and licence checks", v.ui, True),
        ("privacy", "No raw canaries or secrets in the results", v.privacy, True),
        ("integrity", "Evidence inputs unchanged", v.integrity, True),
    ]
    for name, title, action, mandatory in steps:
        if name in args.skip:
            v.skipped.append(name)
            continue
        phase = v.phase(name, title, action, mandatory)
        if name == "environment" and phase.status == "BLOCKED":
            break
    sys.exit(v.finish())


if __name__ == "__main__":
    main()

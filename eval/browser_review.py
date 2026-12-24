import argparse
import hashlib
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import httpx

from eval.export_check import check_export
from eval.inprocess import ROOT, prepare_database
from eval.run_bundle import export_run, login, run_bundle
from eval.stack import API, environment, stack, wait_ready

CASES = [
    ("golden_documented", "approve", None),
    ("au_positive", "reject", "The owner removed the permission on purpose; confirm with them first."),
    ("if_positive", "request_more", "Check whether the memory limit change was rolled back elsewhere."),
]


def digest(folder: Path) -> str:
    h = hashlib.sha256()
    for path in sorted(folder.rglob("*")):
        if path.is_file():
            h.update(str(path.relative_to(folder)).encode() + path.read_bytes())
    return h.hexdigest()


def wait_revision(client: httpx.Client, incident: str, revision: int, seconds: int) -> dict[str, Any]:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        detail = client.get(f"/incidents/{incident}").raise_for_status().json()
        if (detail.get("current_revision") or 0) >= revision:
            return dict(client.get(f"/incidents/{incident}/packages/{revision}").raise_for_status().json())
        time.sleep(1)
    raise TimeoutError(f"revision {revision} of {incident} was not published")


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Run fresh incidents on the real gateway, worker and API, then review them in a browser"
    )
    parser.add_argument("--output", type=Path, default=ROOT / "runs/browser")
    parser.add_argument("--database", default="tracer_browser_tmp")
    args = parser.parse_args()
    output = args.output.resolve()
    output.mkdir(parents=True, exist_ok=True)
    bundles = ROOT / "eval/cases"
    before = {name: digest(bundles / name) for name, _, _ in CASES}
    prepare_database(args.database)
    env = environment(args.database, 2, bundles, output / "sources", output) | {
        "TRACER_UI_DIR": str(ROOT / "ui/dist")
    }
    report: dict[str, Any] = {"cases": []}
    with stack(env, output / "logs") as processes:
        wait_ready(processes, 120)
        with httpx.Client(base_url=API, timeout=30) as client:
            user, password = env["TRACER_DEMO_REVIEWER"].split(":", 1)
            csrf = login(client, user, password)
            handles = {
                b["label"]: b["bundle_handle"] for b in client.get("/bundles").raise_for_status().json()
            }
            browser_cases = []
            for name, decision, note in CASES:
                result = run_bundle(client, csrf, handles[name], 300)
                package = result["package"]
                folder = export_run(client, output / "exports", result)
                problems = check_export(folder)
                assert package["review"]["decision_state"] == "awaiting_review", name
                report["cases"].append(
                    {"label": name, "incident": result["incident"], "export_problems": problems}
                )
                browser_cases.append(
                    {
                        "label": name,
                        "incident": result["incident"],
                        "decision": decision,
                        "note": note,
                        "root": package["diagnosis"]["root_cause_statement"],
                        "first": package["observation"]["locations"]["first_failing_component"],
                    }
                )
            node = subprocess.run(
                ["node", "e2e/live-review.mjs"],
                cwd=ROOT / "ui",
                env=os.environ
                | {
                    "BASE": API.removesuffix("/api/v1"),
                    "REVIEWER": user,
                    "PASSWORD": password,
                    "CASES": json.dumps(browser_cases),
                    "OUT": str(output / "screens"),
                },
                capture_output=True,
                text=True,
                timeout=300,
            )
            report["browser"] = {
                "exit": node.returncode,
                "output": node.stdout[-4000:],
                "errors": node.stderr[-2000:],
            }
            for item in browser_cases:
                package = client.get(f"/incidents/{item['incident']}/packages/1").raise_for_status().json()
                review = package["review"]
                entry = next(c for c in report["cases"] if c["label"] == item["label"])
                entry["review"] = {
                    k: review.get(k) for k in ("decision_state", "reviewer_reference", "reason", "question")
                }
                entry["recommendation_status_after"] = package["recommendation"]["status"]
                if item["decision"] == "request_more" and node.returncode == 0:
                    follow = wait_revision(client, item["incident"], 2, 300)
                    entry["follow_up"] = {
                        "revision": follow["identity"]["revision"],
                        "parent_revision": follow["identity"]["parent_revision"],
                        "decision_state": follow["review"]["decision_state"],
                        "follow_up_question": follow["identity"].get("follow_up_question"),
                        "parent_run_linked": follow["identity"]["run_id"] != package["identity"]["run_id"],
                        "follow_up_question_in_trace": item["note"][:30]
                        in client.get(f"/runs/{follow['identity']['run_id']}/trace").text,
                    }
    after = {name: digest(bundles / name) for name, _, _ in CASES}
    report["sources_unchanged"] = before == after
    (output / "browser_review.json").write_text(json.dumps(report, indent=1))
    print(json.dumps(report, indent=1))
    failed = (
        report["browser"]["exit"] != 0
        or not report["sources_unchanged"]
        or any(c["export_problems"] for c in report["cases"])
    )
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()

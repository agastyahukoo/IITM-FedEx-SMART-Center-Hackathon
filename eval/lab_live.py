import argparse
import shlex
import shutil
import sys
import time
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx

from eval.inprocess import ROOT, prepare_database
from eval.run_bundle import login
from eval.stack import API, environment, model_environment, stack, wait_package, wait_ready
from testplatform.lab.__main__ import TRUTH, make
from testplatform.lab.faults import FAULTS

LOOK_EVERY_S = 3
HELP = """
  break                        break something, chosen at random
  break <fault> [component]    break one part, for example: break rename_field booking-api
  list                         every fault, and the parts it can strike
  truth                        what was really broken
  repair                       run the platform again without a fault
  quit
"""


PAGE = "http://127.0.0.1:8080"
SAMPLES = {
    "renamed_field_with_an_agreed_meaning": "docs/examples/renamed_field",
    "renamed_field_with_a_new_meaning": "docs/examples/renamed_field_new_meaning",
    "access_denied_without_a_recorded_change": "eval/cases/au_missing",
    "incomplete_input_batch": "eval/cases/dp_positive",
    "abnormal_input_volume": "eval/cases/dq_positive",
    "memory_limit_lowered": "eval/cases/if_positive",
    "failure_that_cleared_itself": "eval/cases/a6_self_healed",
    "instruction_hidden_in_a_log": "eval/cases/a5_injection",
}


def known(client: httpx.Client) -> set[str]:
    return {str(i["incident_id"]) for i in client.get("/incidents").raise_for_status().json()}


def repaired(client: httpx.Client, sources: Path) -> None:
    make(sources)
    since, deadline = datetime.now(UTC), time.monotonic() + 30
    while time.monotonic() < deadline:
        for project in client.get("/projects").raise_for_status().json():
            seen = project["checked_at"] and datetime.fromisoformat(project["checked_at"]) > since
            if seen and project["note"] == "nothing abnormal":
                return
        time.sleep(0.5)


def told(client: httpx.Client, before: set[str], patience_s: int) -> list[dict[str, Any]]:
    deadline = time.monotonic() + patience_s
    while time.monotonic() < deadline:
        if new := known(client) - before:
            time.sleep(1)
            return [wait_package(client, i, 900)["package"] for i in sorted(known(client) - before or new)]
        time.sleep(0.5)
    return []


def summary(package: dict[str, Any], seconds: float) -> str:
    seen, found = package["observation"], package["diagnosis"]
    advice = package.get("recommendation") or {}
    return "\n".join(
        (
            f"\n  Tracer noticed it and finished in {seconds:.0f} s. No alert was sent.",
            f"    First failure  {seen['locations'].get('first_failing_component') or 'not located'}",
            f"    Why            {found['root_cause_statement']}",
            f"    Confidence     {found['cause_grade']}",
            f"    Proposal       {advice.get('description') or 'none'}",
        )
    )


def live(ask: Callable[[], str], milestone: int = 2, model: bool = False) -> None:
    output = ROOT / "runs/lab/live" / datetime.now(UTC).strftime("%Y%m%dT%H%M%S")
    sources = output / "sources"
    make(sources)
    prepare_database("tracer_lab_tmp")
    for name, source in SAMPLES.items():
        shutil.copytree(ROOT / source, output / "bundles" / name)
    settings = model_environment() if model else None
    env = environment("tracer_lab_tmp", milestone, output / "bundles", sources, output, settings)
    env |= {"TRACER_MONITOR__INTERVAL_S": str(LOOK_EVERY_S)}
    with stack(env, output / "logs") as processes:
        wait_ready(processes, 120)
        with httpx.Client(base_url=API, timeout=30) as client:
            user, password = env["TRACER_DEMO_REVIEWER"].split(":", 1)
            login(client, user, password)
            if httpx.get(PAGE).status_code != 200:
                print("\n  The review page is not built. Run: cd ui && npm run build")
            print(f"\n  Tracer runs at {PAGE} . Sign in as {user} with password {password}")
            print("  The parcel hub is healthy, and Tracer checks its records every few seconds.")
            print(HELP)
            while all(p.poll() is None for p in processes):
                try:
                    word, *rest = shlex.split(ask()) or [""]
                except (EOFError, KeyboardInterrupt):
                    return
                if word == "quit":
                    return
                if word == "list":
                    for fault in FAULTS.values():
                        print(f"  {fault.name:16} {fault.says:46} {', '.join(fault.components)}")
                elif word == "repair":
                    repaired(client, sources)
                    print("  The platform runs normally again.")
                elif word == "break":
                    repaired(client, sources)
                    before, began = known(client), time.monotonic()
                    try:
                        make(sources, *(rest[:2] or ["surprise"]))
                    except SystemExit as error:
                        print(f"  {error}")
                        continue
                    print("  Broken. Waiting for Tracer to notice ...")
                    packages = told(client, before, 20)
                    for package in packages:
                        print(summary(package, time.monotonic() - began))
                    if not packages:
                        print("  Tracer sees nothing that needs attention.")
                elif word == "truth":
                    print(TRUTH.read_text())
                elif word:
                    print(HELP)


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Tracer and the test platform running side by side. Break a part here and watch Tracer notice it by itself."
    )
    parser.add_argument("--milestone", type=int, choices=(1, 2), default=2)
    parser.add_argument("--model", action="store_true", help="use the verified local model")
    args = parser.parse_args()

    ask = (lambda: input("  lab> ")) if sys.stdin.isatty() else echoed
    live(ask, args.milestone, args.model)


def echoed() -> str:
    line = input()
    print(f"  lab> {line}", flush=True)
    return line


if __name__ == "__main__":
    main()

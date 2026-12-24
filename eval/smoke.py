import argparse
import os
import sys
import time
from pathlib import Path

import httpx

from eval.export_check import check_export
from eval.run_bundle import export_run, login, run_bundle, wait_for


def wait_healthy(client: httpx.Client, seconds: int) -> None:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        try:
            if client.get("/healthz").status_code == 200:
                return
        except httpx.TransportError:
            pass
        time.sleep(2)
    sys.exit(f"the API did not become healthy within {seconds} s")


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Run one bundle against a running stack and validate the export."
    )
    parser.add_argument("--api", default="http://localhost:8080/api/v1")
    parser.add_argument("--user", default=os.environ.get("SMOKE_USER", "reviewer"))
    parser.add_argument("--password", default=os.environ.get("SMOKE_PASSWORD"))
    parser.add_argument("--bundle", default="golden_documented")
    parser.add_argument("--output", type=Path, default=Path("runs/smoke"))
    parser.add_argument("--timeout", type=int, default=600)
    args = parser.parse_args()
    if not args.password:
        sys.exit("set SMOKE_PASSWORD or pass --password")
    with httpx.Client(base_url=args.api, timeout=30) as client:
        wait_healthy(client, 240)
        print("API healthy")
        page = client.get(str(httpx.URL(args.api).join("/")))
        if page.status_code != 200 or "<html" not in page.text:
            sys.exit(f"the review page is missing: {page.status_code}")
        csrf = login(client, args.user, args.password)
        bundles = wait_for(client, args.bundle, 60)
        handle = next((b["bundle_handle"] for b in bundles if b["label"] == args.bundle), None)
        if handle is None:
            sys.exit(f"no bundle named {args.bundle!r}; available: {[b['label'] for b in bundles]}")
        result = run_bundle(client, csrf, handle, args.timeout)
        folder = export_run(client, args.output, result)
    problems = check_export(folder)
    if not result["package"]["evidence"]["records"]:
        problems.append("the package cites no evidence; was the gateway running?")
    for problem in problems:
        print("FAIL", problem)
    if problems:
        sys.exit(1)
    package = result["package"]
    print(
        f"{args.bundle}: {package['observation']['verdict']}, {package['diagnosis']['failure_class']},"
        f" grade {package['diagnosis']['cause_grade']}; export valid in {folder}"
    )


if __name__ == "__main__":
    main()

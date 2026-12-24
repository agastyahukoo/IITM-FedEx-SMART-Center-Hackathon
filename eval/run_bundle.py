import argparse
import json
import re
import sys
import time
from pathlib import Path
from typing import Any

import httpx

from tracer.ingest.convert import IngestError, convert


def login(client: httpx.Client, user: str, password: str) -> dict[str, str]:
    response = client.post("/auth/login", json={"username": user, "password": password})
    response.raise_for_status()
    return {"X-CSRF-Token": response.json()["csrf_token"]}


def run_bundle(client: httpx.Client, csrf: dict[str, str], handle: str, timeout_s: int) -> dict[str, Any]:
    accepted = client.post(f"/bundles/{handle}/runs", headers=csrf)
    accepted.raise_for_status()
    incident = accepted.json()["incident_id"]
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        detail = client.get(f"/incidents/{incident}").raise_for_status().json()
        if detail["status"] in {"awaiting_review", "failed"} and detail.get("current_revision"):
            package = (
                client.get(f"/incidents/{incident}/packages/{detail['current_revision']}")
                .raise_for_status()
                .json()
            )
            return {"incident": incident, "package": package}
        if detail["status"] == "failed":
            raise RuntimeError(f"Incident {incident} failed before creating an approval package")
        time.sleep(2)
    raise TimeoutError(f"incident {incident} did not finish")


def export_run(client: httpx.Client, root: Path, result: dict[str, Any]) -> Path:
    package = result["package"]
    identity = package["identity"]
    run = identity["run_id"]
    revision = identity["revision"]
    incident = result["incident"]
    if (
        not re.fullmatch(r"run_[A-Z0-9]+", run)
        or not re.fullmatch(r"INC-[A-Z0-9]+", incident)
        or identity["incident_id"] != incident
        or not isinstance(revision, int)
        or revision < 1
    ):
        raise ValueError("Invalid run identity")
    path = f"/incidents/{incident}/packages/{revision}"
    documents = {
        "package.json": json.dumps(package, ensure_ascii=False, indent=2).encode(),
        "report.html": client.get(path + "/report.html").raise_for_status().content,
        "trace.ndjson": client.get(f"/runs/{run}/trace").raise_for_status().content,
        "usage.json": client.get(f"/runs/{run}/usage").raise_for_status().content,
    }
    output = root / run
    output.mkdir(mode=0o700, parents=True, exist_ok=False)
    for filename, data in documents.items():
        (output / filename).write_bytes(data)
    return output


def summarise(label: str, result: dict[str, Any]) -> str:
    package = result["package"]
    d, o = package["diagnosis"], package["observation"]
    impact = ", ".join(f"{i['asset']}:{i['status']}" for i in package["investigation"]["impact"]) or "none"
    return f"{label}: verdict={o['verdict']} severity={o['severity']['level']} cause={d['cause_grade']} class={d['failure_class']} impact=[{impact}]"


def imported(source: Path, imports: Path, resource: str | None) -> str:
    label = "import-" + (re.sub(r"[^a-z0-9]+", "-", source.resolve().name.lower()).strip("-") or "bundle")
    try:
        convert(source, imports / label, resource)
    except IngestError as error:
        sys.exit(f"cannot import {source}: {error}")
    print(f"Imported {source} as {label}; notes in {imports / label / 'manifest.json'}")
    return label


def wait_for(client: httpx.Client, label: str | None, seconds: int) -> list[dict[str, Any]]:
    deadline = time.monotonic() + seconds
    while True:
        bundles: list[dict[str, Any]] = client.get("/bundles").json()
        if any(b["label"] == label for b in bundles) or time.monotonic() >= deadline:
            return bundles
        time.sleep(2)


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Queue Tracer runs for mounted bundles and print the outcome."
    )
    parser.add_argument("--api", default="http://localhost:8080/api/v1")
    parser.add_argument("--user", required=True)
    parser.add_argument("--password", required=True)
    parser.add_argument("--bundle", help="bundle label, or a folder of exports to import first")
    parser.add_argument("--resource", help="affected resource when an imported folder holds no alert")
    parser.add_argument("--imports", type=Path, default=Path("runs/imports"))
    parser.add_argument("--all", action="store_true")
    parser.add_argument("--timeout", type=int, default=1200)
    parser.add_argument("--output", type=Path, help="Save JSON, HTML, trace and usage per run")
    args = parser.parse_args()
    with httpx.Client(base_url=args.api, timeout=30) as client:
        csrf = login(client, args.user, args.password)
        label = args.bundle
        if label and Path(label).is_dir():
            label = imported(Path(label), args.imports, args.resource)
        bundles = wait_for(client, label, 60 if label != args.bundle else 0)
        chosen = bundles if args.all else [b for b in bundles if b["label"] == label]
        if not chosen:
            sys.exit(f"no bundle named {args.bundle!r}; available: {[b['label'] for b in bundles]}")
        for bundle in chosen:
            result = run_bundle(client, csrf, bundle["bundle_handle"], args.timeout)
            print(summarise(bundle["label"], result))
            if args.output:
                print("Saved", export_run(client, args.output, result))


if __name__ == "__main__":
    main()

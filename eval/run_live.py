import argparse
import asyncio
import json
import sys
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text

from eval.inprocess import ROOT, InProcessGateway, prepare_database, role_url, settings_for
from eval.model_mode import ModelRequestFailed, add_argument, model_for
from tools.send_alert import headers
from tracer.api.app import create_app
from tracer.common.timeutil import iso, utcnow
from tracer.db.queue import claim_run
from tracer.exports.render import render_html
from tracer.gateway.sanitise.aliases import MemoryAliasStore
from tracer.gateway.service import GatewayService
from tracer.model.client import DisabledModelClient, ModelClient
from tracer.model.prompts import PromptLibrary
from tracer.playbooks.registry import PlaybookRegistry
from tracer.worker.deps import Deps
from tracer.worker.main import execute

DATABASE = "tracer_live_tmp"


async def investigate(
    sources: Path, alert: dict[str, Any], output: Path, model: ModelClient | None = None
) -> dict[str, Any]:
    engines = prepare_database(DATABASE)
    settings = settings_for(
        output / "bundles", output / "artifacts", live={"root": sources, "snapshots": output / "snapshots"}
    )
    secret = settings.webhook_secret.get_secret_value()
    raw = json.dumps(alert).encode()
    with TestClient(create_app(settings, create_engine(role_url("app_api", DATABASE)))) as client:
        response = client.post("/api/v1/alerts", content=raw, headers=headers(secret, raw))
    if response.status_code != 202:
        raise RuntimeError(f"the alert was refused: {response.status_code} {response.text[:200]}")
    run = claim_run(engines.worker)
    if run is None:
        raise RuntimeError("the accepted alert queued no run")
    service = GatewayService(settings, engines.gateway, aliases=MemoryAliasStore())
    deps = Deps(
        PlaybookRegistry.load(settings.playbooks_dir),
        model or DisabledModelClient(),
        PromptLibrary(settings.prompts_dir),
    )
    await execute(settings, engines.worker, InProcessGateway(service), deps, run)
    with engines.migrator.connect() as connection:
        return dict(
            connection.execute(
                text("select content from packages where incident_id = :i"), {"i": run.incident_id}
            ).scalar_one()
        )


def outcome(package: dict[str, Any], folder: Path) -> dict[str, Any]:
    identity, observation = package["identity"], package["observation"]
    source = identity.get("input_source") or {}
    return {
        "outcome": "package",
        "incident_id": identity.get("incident_id"),
        "verdict": observation.get("verdict"),
        "verdict_reason": observation.get("verdict_reason"),
        "input": source.get("mode"),
        "files": source.get("files"),
        "collected_at": source.get("collected_at"),
        "digest": source.get("digest"),
        "coverage_gaps": package["investigation"].get("coverage_gaps", []),
        "report": str(folder / "report.html"),
    }


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Send one signed alert with no snapshot and let the gateway collect its evidence from SOURCES/<project>."
    )
    parser.add_argument(
        "sources", type=Path, help="folder with one sub-folder of platform exports per project"
    )
    parser.add_argument(
        "alert", type=Path, help="alert JSON with project, environment, rule, fired_at and resource"
    )
    parser.add_argument("--output", type=Path, default=ROOT / "runs/live")
    add_argument(parser)
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    alert = json.loads(args.alert.read_text())
    alert.setdefault("source_event_id", f"live-{int(utcnow().timestamp())}")
    try:
        model, request = asyncio.run(model_for(args.model, args.allow_fallback))
    except ModelRequestFailed as error:
        (args.output / "result.json").write_text(
            json.dumps({"outcome": "model_verification_failed", "error": str(error)[:500]}, indent=1)
        )
        sys.exit(f"MODEL VERIFICATION FAILED: {error}")
    try:
        package = asyncio.run(investigate(args.sources.resolve(), alert, args.output, model))
    except Exception as error:
        result = {"outcome": "harness_error", "error": f"{type(error).__name__}: {error}"[:500]}
        (args.output / "result.json").write_text(json.dumps(result, indent=1))
        sys.exit(f"harness error, no package was produced: {result['error']}")
    folder = args.output / str(package["identity"]["incident_id"])
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "package.json").write_text(json.dumps(package, indent=2, ensure_ascii=False))
    (folder / "report.html").write_text(render_html(package))
    result = outcome(package, folder) | {"model_request": request}
    (args.output / "result.json").write_text(json.dumps(result, indent=1))
    if result["input"] == "live_collection" and result["digest"]:
        print(
            f"collected {result['files']} files at {result['collected_at']} (snapshot sha256 {str(result['digest'])[:12]})"
        )
    else:
        print(
            f"no live collection; input {result['input'] or 'none'}. Gaps: {'; '.join(result['coverage_gaps'][:3])}"
        )
    print(f"verdict={result['verdict']} reason={result['verdict_reason']}")
    print(f"report={result['report']} sent_at={iso(utcnow())}")


if __name__ == "__main__":
    main()

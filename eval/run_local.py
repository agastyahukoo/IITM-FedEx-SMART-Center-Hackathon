import argparse
import asyncio
import json
import re
import sys
from pathlib import Path
from typing import Any

from eval.inprocess import ROOT, Engines, Runner, own_database, settings_for
from eval.model_mode import ModelRequestFailed, add_argument, model_for
from tracer.common.settings import Settings
from tracer.exports.render import render_html
from tracer.exports.trace import trace_ndjson, usage_of
from tracer.ingest.convert import IngestError, convert, is_bundle


def summary(label: str, package: dict[str, Any], out: Path) -> str:
    d, o, r = package["diagnosis"], package["observation"], package["recommendation"]
    advice = r.get("description") or r.get("phase_note") or "none"
    lines = {
        "Signal": f"{o['verdict']}, severity {o['severity']['level']}, class {d['failure_class']}",
        "What broke": o["locations"]["first_failing_component"] or "not established",
        "Why": d["root_cause_statement"],
        "What should change": f"{advice} [{r['status']}]",
        "Confidence": d["cause_grade"],
        "Files": f"{out}/ (report.html, package.json, trace.ndjson, usage.json)",
    }
    return "\n".join([label, *(f"  {name + ':':20}{text}" for name, text in lines.items())])


async def investigate(
    engines: Engines, settings: Settings, label: str, mode: str, fallback: bool
) -> dict[str, Any]:
    model, _ = await model_for(mode, fallback)
    return (await Runner(engines, settings, model).run(label)).package


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Investigate one folder in process, without the Compose stack."
    )
    parser.add_argument("bundle", type=Path)
    parser.add_argument("--resource", help="affected resource when the folder holds no alert")
    parser.add_argument("--text", help="describe the problem in your own words; it becomes the first signal")
    parser.add_argument("--output", type=Path, default=ROOT / "runs/local")
    parser.add_argument("--milestone", type=int, choices=(1, 2), default=2)
    add_argument(parser)
    args = parser.parse_args()
    label = re.sub(r"[^a-z0-9]+", "-", args.bundle.resolve().name.lower()).strip("-") or "bundle"
    root = args.output / "bundles"
    try:
        convert(args.bundle, root / label, args.resource, said=args.text)
    except IngestError as error:
        sys.exit(f"cannot import {args.bundle}: {error}")
    if not is_bundle(root / label):
        sys.exit(f"{args.bundle} did not produce a bundle")
    settings = settings_for(root, args.output / "artifacts", milestone=args.milestone)
    out = args.output / label
    if args.model == "local":
        print(f"Investigating {label} with the local model. On a CPU this takes minutes.", file=sys.stderr)
    with own_database("tracer_local") as engines:
        try:
            package = asyncio.run(investigate(engines, settings, label, args.model, args.allow_fallback))
        except ModelRequestFailed as error:
            print(f"MODEL VERIFICATION FAILED: {error}", file=sys.stderr)
            sys.exit(3)
        out.mkdir(parents=True, exist_ok=True)
        run_id = package["identity"]["run_id"]
        with engines.migrator.connect() as connection:
            (out / "trace.ndjson").write_text(trace_ndjson(connection, run_id))
            (out / "usage.json").write_text(json.dumps(usage_of(connection, run_id) or {}, indent=1))
    (out / "package.json").write_text(json.dumps(package, indent=2, ensure_ascii=False))
    (out / "report.html").write_text(render_html(package))
    print(summary(label, package, out))


if __name__ == "__main__":
    main()

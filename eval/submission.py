import argparse
import asyncio
import html
import json
import multiprocessing
import shutil
import statistics
import sys
from collections import Counter
from dataclasses import dataclass
from importlib.metadata import version
from pathlib import Path
from typing import Any

from eval.export_check import check_export
from eval.inprocess import ROOT, Engines, Runner, keep_earlier, prepare_database, settings_for
from eval.lab import cases as lab_cases
from eval.lab import label_of, prepare
from eval.model_mode import ModelRequestFailed, add_argument, model_for
from tracer.exports.render import render_html, reviewed
from tracer.exports.trace import trace_ndjson, usage_of
from tracer.ingest.convert import convert
from tracer.model.client import ModelClient

SUITES = {
    "practice": ROOT / "eval/cases",
    "challenge": ROOT / "eval/challenge/cases",
    "independent": ROOT / "eval/blind/bundles",
    "raw_folders": ROOT / "eval/blind2/folders",
    "tool_exports": ROOT / "eval/blind3/folders",
    "handover_files": ROOT / "eval/blind4/folders",
    "nested_exports": ROOT / "eval/blind5/folders",
    "kit": ROOT / "eval/blind6/folders",
    "kit_two": ROOT / "eval/blind7/folders",
    "test_platform": ROOT / "testplatform/lab",
}
ABOUT = {
    "practice": "practice incidents in the bundle format",
    "challenge": "evaluation incidents, one or more per failure class, with traps",
    "independent": "evaluation incidents written and frozen before the agent first ran on them",
    "raw_folders": "evidence folders in layouts Tracer does not define, imported first",
    "tool_exports": "folders of what git, Kubernetes, dbt, Airflow and audit logs export",
    "handover_files": "folders as a team would hand them over: reports, spreadsheets, notes",
    "nested_exports": "folders with nested events, pull requests, measurement series and status pages",
    "kit": "synthetic evidence folders with varied layouts and field names",
    "kit_two": "more folders of that kit, with other failures",
    "test_platform": "parts of the running test platform, broken one at a time and noticed by the scheduled check",
}
LAB_SEED = 1200
COMPONENTS = [
    "## Models and tools in the product",
    "",
    "| Part | Version | Role |",
    "|---|---|---|",
    "| Qwen3 8B, 4-bit (`qwen3:8b-q4_K_M`), or Qwen3 4B without a GPU (`qwen3:4b-q4_K_M`) | digest in each package | optional language model, on this machine |",
    "| Ollama | 0.40.25 | serves the model |",
    *[
        f"| {name} | {version(package)} | {role} |"
        for name, package, role in (
            ("LangGraph", "langgraph", "runs the stages"),
            ("Presidio", "presidio-analyzer", "finds personal data"),
            ("spaCy with en_core_web_lg", "spacy", "names and places for Presidio"),
            ("detect-secrets", "detect-secrets", "finds credentials"),
            ("sqlglot", "sqlglot", "parses SQL"),
            ("NetworkX", "networkx", "walks the lineage graph"),
        )
    ],
    "| PostgreSQL | 16 or 17 | stores runs, evidence and packages |",
    "",
    "No hosted model, paid service or cloud account is used. The main libraries and their licences are in",
    "`docs/GUIDE.md`. That file also names the tools used to build the project.",
    "",
]
TOTALS = (
    "model_calls",
    "model_calls_completed",
    "model_calls_failed",
    "input_tokens",
    "generated_tokens",
    "retries",
    "repairs",
    "denials",
)


Exported = tuple[list[dict[str, Any]], list[str], list[dict[str, str]]]


def labels(cases: Path) -> list[str]:
    return sorted(p.name for p in cases.iterdir() if (p / "manifest.json").is_file())


def lab_bundles(work: Path, only: list[str]) -> list[str]:
    made = []
    for case in lab_cases(1, LAB_SEED):
        label = label_of(case)
        if only and label not in only:
            continue
        if prepare(work, case, work / "imported" / label).groups:
            made.append(label)
    return made


def ready(name: str, cases: Path, work: Path, only: list[str]) -> tuple[Path, list[str]]:
    if name in {"practice", "challenge", "independent"}:
        return cases, [x for x in labels(cases) if not only or x in only]
    if name == "test_platform":
        return work / "imported", lab_bundles(work, only)
    chosen = [p for p in sorted(cases.iterdir()) if p.is_dir() and (not only or p.name in only)]
    for folder in chosen:
        convert(folder, work / "imported" / folder.name)
    return work / "imported", [p.name for p in chosen]


def index_row(suite: str, label: str, package: dict[str, Any]) -> dict[str, str]:
    d, o, r = package["diagnosis"], package["observation"], package["recommendation"]
    return {
        "suite": suite,
        "incident": label,
        "verdict": o["verdict"],
        "first failure": o["locations"].get("first_failing_component") or "none",
        "class": (d.get("failure_class") or "none").replace("_", " "),
        "cause": d["root_cause_statement"],
        "confidence": d["cause_grade"],
        "change": r["status"].replace("_", " "),
    }


def write_index(output: Path, rows: list[dict[str, str]], milestone: int, model_on: bool) -> None:
    cell = html.escape
    heads = "".join(f"<th>{cell(k.capitalize())}</th>" for k in rows[0] if k != "suite")
    body = []
    for suite in dict.fromkeys(r["suite"] for r in rows):
        chosen = [r for r in rows if r["suite"] == suite]
        body.append(
            f"<h2>{cell(suite.replace('_', ' ').capitalize())} · {len(chosen)}</h2><p>{ABOUT[suite]}</p>"
        )
        body.append(f"<table><tr>{heads}</tr>")
        for r in chosen:
            link = f'<a href="{suite}/{cell(r["incident"])}/report.html">{cell(r["incident"])}</a>'
            cells = [link if k == "incident" else cell(v) for k, v in r.items() if k != "suite"]
            body.append("<tr>" + "".join(f"<td>{c}</td>" for c in cells) + "</tr>")
        body.append("</table>")
    style = (
        "body{font:15px/1.5 system-ui,sans-serif;margin:40px auto;max-width:1400px;padding:0 24px;color:#161616}"
        "h1{font-size:28px}h2{margin-top:40px}table{border-collapse:collapse;width:100%}"
        "td,th{border-bottom:1px solid #ddd;padding:8px 10px;text-align:left;vertical-align:top}"
        "td:nth-child(5){max-width:560px}a{color:#7a4a00}"
    )
    (output / "index.html").write_text(
        f'<!doctype html><html lang="en"><meta charset="utf-8"><title>Approval packages</title><style>{style}</style>'
        f"<h1>Approval packages, Level {milestone}, {'local model on' if model_on else 'rules only'}</h1>"
        "<p>Each incident opens its one-screen report. Beside each report are <code>package.json</code>,"
        " <code>trace.ndjson</code> and <code>usage.json</code>. No change was applied to anything.</p>"
        f"{''.join(body)}</html>"
    )


def clear_work(output: Path) -> None:
    for work in output.glob("work*"):
        shutil.rmtree(work, ignore_errors=True)


async def export_suite(
    name: str,
    cases: Path,
    engines: Engines,
    output: Path,
    model: ModelClient | None,
    milestone: int = 2,
    only: list[str] | None = None,
    number: int = 0,
    of: int = 1,
) -> Exported:
    work = output / f"work{number}" / name
    cases, everything = ready(name, cases, work, only or [])
    chosen = everything[number::of]
    runner = Runner(engines, settings_for(cases, work, milestone=milestone), model)
    usages, problems, rows = [], [], []
    for label in chosen:
        run = await runner.run(label)
        folder = output / name / label
        folder.mkdir(parents=True, exist_ok=True)
        run_id = run.package["identity"]["run_id"]
        with engines.migrator.connect() as connection:
            trace = trace_ndjson(connection, run_id)
            usage = usage_of(connection, run_id) or {}
        (folder / "package.json").write_text(json.dumps(reviewed(run.package), indent=1))
        (folder / "report.html").write_text(render_html(run.package))
        (folder / "trace.ndjson").write_text(trace)
        (folder / "usage.json").write_text(json.dumps(usage, indent=1))
        usages.append(usage)
        rows.append(index_row(name, label, run.package))
        problems += [f"{name}/{p}" for p in check_export(folder)]
        print(
            f"{name}/{label}: {rows[-1]['class']}, {rows[-1]['confidence']}, {usage.get('elapsed_s')} s",
            flush=True,
        )
    return usages, problems, rows


def declaration(
    counts: dict[str, int], usages: list[dict[str, Any]], model_on: bool, request: dict[str, Any]
) -> str:
    totals = {key: sum(int(u.get(key) or 0) for u in usages) for key in TOTALS}
    tools: Counter[str] = Counter()
    for u in usages:
        tools.update(u.get("source_calls") or {})
    totals["tool_calls"] = sum(tools.values())
    times = sorted(float(u.get("elapsed_s") or 0) for u in usages)
    cpu = sum(float((u.get("resources") or {}).get("worker_cpu_seconds") or 0) for u in usages)
    memory = max(
        (float((u.get("resources") or {}).get("worker_peak_memory_mb") or 0) for u in usages), default=0
    )
    names = Counter(u.get("model_name") or "none" for u in usages)
    services = sorted({s for u in usages for s in u.get("external_services") or []})
    lines = [
        "# Usage declaration",
        "",
        "## What was run",
        "",
        *[f"- {suite}: {n} incident{'s' if n != 1 else ''}" for suite, n in counts.items()],
        f"- Local model: {'on' if model_on else 'off (deterministic analysis only)'}",
        f"- Model mode requested: {request['mode']}; verification: {request['verification']}"
        + (f" ({request['reason']})" if request.get("reason") else ""),
        f"- Token counts: {', '.join(f'{k} ({v})' for k, v in sorted(Counter(u.get('token_counts') or 'none' for u in usages).items()))}",
        f"- Models recorded in usage.json: {', '.join(f'{k} ({v})' for k, v in sorted(names.items()))}",
        f"- External services contacted: {', '.join(services) or 'none'}",
        "",
        "## Totals across every incident",
        "",
        "| Measure | Total |",
        "|---|---:|",
        f"| investigation time, seconds | {sum(times):.0f} |",
        f"| longest investigation, seconds | {max(times, default=0):.1f} |",
        f"| median investigation, seconds | {statistics.median(times or [0]):.1f} |",
        f"| processor time of the worker, seconds | {cpu:.0f} |",
        f"| peak memory of the worker, MB | {memory:.0f} |",
        *[f"| {key.replace('_', ' ')} | {value} |" for key, value in totals.items()],
        "",
        "## Tool calls by kind",
        "",
        "Every tool is a read through the gateway.",
        "",
        "| Tool | Calls |",
        "|---|---:|",
        *[f"| {tool} | {n} |" for tool, n in sorted(tools.items())],
        "",
        *COMPONENTS,
        "## How the model is used",
        "",
        "Tracer can call a local open-weight model through Ollama on the reviewer's own machine, in four",
        "roles. The planner orders the checks the rules already permit. The diagnostician writes claims from",
        "the selected facts. The adviser may add risks and checks to the proposed response, whose action the",
        "rules fix. The narrator summarises validated claims. Every claim must cite evidence the gateway",
        "returned. The model may lower a grade, only for a stated doubt grounded in a cited record, and never",
        "raise one. With the model off, rules produce every result. Each package records the model name,",
        "digest, prompt hashes, seed and sampling under `run_declaration`, and each role's status under",
        "`ai_contribution`. No incident data leaves the machine and no hosted model is called.",
        "",
        "## Human control",
        "",
        "Every run ends at an approval package. Tracer has read-only access to sources and cannot apply a",
        "recommendation; a named reviewer records each decision.",
        "",
    ]
    return "\n".join(lines)


@dataclass(frozen=True)
class Part:
    output: Path
    database: str
    milestone: int
    only: list[str]
    number: int
    of: int


async def export_part(part: Part, model: ModelClient | None = None) -> dict[str, Exported]:
    engines = prepare_database(part.database)
    done = {}
    for name, cases in SUITES.items():
        found = await export_suite(
            name, cases, engines, part.output, model, part.milestone, part.only, part.number, part.of
        )
        if found[0]:
            done[name] = found
    return done


def rules_part(part: Part) -> dict[str, Exported]:
    return asyncio.run(export_part(part))


async def build(
    output: Path, database: str, mode: str, allow_fallback: bool, milestone: int, only: list[str], jobs: int
) -> int:
    try:
        model, request = await model_for(mode, allow_fallback)
    except ModelRequestFailed as error:
        print(f"MODEL VERIFICATION FAILED: {error}", file=sys.stderr)
        return 3
    if request["verification"] == "FAILED":
        print(
            f"MODEL VERIFICATION FAILED, exporting rules-only packages: {request['reason']}", file=sys.stderr
        )
    output = output / f"level{milestone}-{'model' if model else 'rules'}"
    keep_earlier(output)
    output.mkdir(parents=True)
    parts = [Part(output, f"{database}_{n}", milestone, only, n, jobs) for n in range(jobs)]
    if model or jobs == 1:
        done = [await export_part(Part(output, database, milestone, only, 0, 1), model)]
    else:
        with multiprocessing.get_context("spawn").Pool(jobs) as pool:
            done = pool.map(rules_part, parts)
    counts, usages, problems, rows = {}, [], [], []
    for name in SUITES:
        found = [part[name] for part in done if name in part]
        if not found:
            continue
        usages += [u for f in found for u in f[0]]
        problems += [p for f in found for p in f[1]]
        suite_rows = sorted((r for f in found for r in f[2]), key=lambda r: r["incident"])
        counts[name] = len(suite_rows)
        rows += suite_rows
    clear_work(output)
    write_index(output, rows, milestone, model is not None)
    (output / "usage_declaration.md").write_text(declaration(counts, usages, model is not None, request))
    (output / "model_request.json").write_text(json.dumps(request, indent=1))
    for problem in problems:
        print(problem, file=sys.stderr)
    print(f"wrote {sum(counts.values())} incidents to {output}; {len(problems)} problems")
    return 1 if problems else 3 if request["verification"] == "FAILED" else 0


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Export every practice and challenge incident for submission."
    )
    parser.add_argument("--output", type=Path, default=ROOT / "runs/submission")
    parser.add_argument("--database", default="tracer_submission")
    parser.add_argument("--milestone", type=int, choices=[1, 2], default=2)
    parser.add_argument("--only", nargs="*", default=[], help="incident names; every incident when left out")
    add_argument(parser)
    parser.add_argument("--jobs", type=int, default=2, help="processes; with the model there is always one")
    parser.add_argument("--with-model", action="store_true", help="same as --model local")
    args = parser.parse_args()
    mode = "local" if args.with_model else args.model
    sys.exit(
        asyncio.run(
            build(
                args.output,
                args.database,
                mode,
                args.allow_fallback,
                args.milestone,
                args.only,
                args.jobs,
            )
        )
    )


if __name__ == "__main__":
    main()

"""Break every part of the test platform, let the scheduled check notice it, and compare the diagnosis with the truth.

No alert is sent: the agent has to notice, choose what to read, and explain. The truth is read only here, after
the package is finished.
"""

import argparse
import asyncio
import hashlib
import json
import multiprocessing
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from eval.inprocess import ROOT, Runner, own_database, settings_for
from testplatform.lab.__main__ import PROJECT, build
from testplatform.lab.faults import FAULTS
from tracer.common.settings import LiveConfig
from tracer.exports.render import render_html
from tracer.exports.trace import trace_ndjson, usage_of
from tracer.gateway.watch import Finding, look
from tracer.ingest.convert import convert

RIGHT: dict[str, tuple[set[str], set[str]]] = {
    "rename_field": ({"schema_contract"}, {"field_changed_at_source_reader_unchanged"}),
    "change_type": (
        {"schema_contract", "data_quality"},
        {"field_type_changed_at_source", "source_value_format_changed"},
    ),
    "null_keys": (
        {"data_quality", "schema_contract"},
        {"required_value_missing", "field_became_optional_at_source"},
    ),
    "provider_outage": ({"api_dependency"}, {"provider_incident"}),
    "expired_key": ({"auth_permissions"}, {"credential_rejected"}),
    "rate_limit": (
        {"api_dependency", "gcp_service"},
        {"local_quota_limit", "dependency_throttled", "retry_storm"},
    ),
    "partial_feed": ({"data_quality", "data_pipeline"}, {"abnormal_source_data", "input_incomplete"}),
    "duplicate_feed": ({"data_quality"}, {"abnormal_source_data"}),
    "missing_file": ({"data_pipeline", "data_quality"}, {"referenced_object_absent"}),
    "revoke_access": ({"auth_permissions"}, {"entitlement_missing_or_revoked"}),
    "broken_query": (
        {"sql_transformation"},
        {"reader_references_absent_name", "query_change_introduced_failure"},
    ),
    "wrong_join": ({"sql_transformation"}, {"query_change_altered_output"}),
    "lower_limit": ({"infra_config"}, {"configuration_regression"}),
    "full_storage": ({"infra_config"}, {"configuration_regression", "resource_limit_reached"}),
    "locked_table": ({"data_pipeline"}, {"conflicting_concurrent_work"}),
    "paused_schedule": ({"data_pipeline", "infra_config"}, {"scheduled_run_stopped_by_change"}),
}
START = datetime(2026, 12, 14, 8, 0, tzinfo=UTC)

WITHHELD = {"revoke_access": {"access_missing_without_recorded_change"}}
Case = tuple[str, str | None, int, tuple[str, ...]]


def cases(seeds: int, first: int) -> list[Case]:
    found: list[Case] = [("none", None, first - 1, ())]
    for seed in range(first, first + seeds):
        found += [(f.name, c, seed, ()) for f in FAULTS.values() for c in f.components]

    found += [
        (name, None, first + 100, ("deployments", "contracts"))
        for name in ("rename_field", "revoke_access", "broken_query", "lower_limit")
    ]
    return found


def label_of(case: Case) -> str:
    fault, component, seed, hide = case
    return (
        "-".join([fault, component or "any", str(seed), *(["hidden"] if hide else [])])
        .replace("_", "-")
        .lower()
    )


def judged(truth: dict[str, Any], package: dict[str, Any] | None, incidents: int) -> dict[str, Any]:
    if not truth["should_raise_an_incident"]:
        return {"noticed": package is None}
    if package is None:
        return {"noticed": False, "located": False, "class": False, "cause": False}
    seen, found = package["observation"], package["diagnosis"]
    classes, causes = RIGHT[truth["fault"]]
    held = found["leading_standing"] in {"established", "supported", "suspected"}
    withheld = bool(truth["hidden_records"])
    if withheld:
        causes = causes | WITHHELD.get(truth["fault"], set())
    right = found["leading_mechanism"] in causes
    return {
        "noticed": True,
        "one_incident": incidents == 1,
        "located": seen["locations"]["first_failing_component"] in truth["first_failing_components"],
        "class": None if withheld and not held else found["failure_class"] in classes,
        "cause": not held or right if withheld else held and right,
        "no_wrong_claim": right or not held,
    }


@dataclass(frozen=True)
class Broken:
    truth: dict[str, Any]
    groups: list[list[Finding]]


def label_and_project(case: Case) -> tuple[str, str]:
    label = label_of(case)
    return label, f"{PROJECT}-{hashlib.sha256(label.encode()).hexdigest()[:6]}"


def prepare(root: Path, case: Case, bundle: Path) -> Broken:
    fault, component, seed, hide = case
    source = root / "sources" / label_and_project(case)[1]
    now = START + timedelta(minutes=17 * seed)
    truth = build(source, seed, now, FAULTS.get(fault), component, hide)
    settings = settings_for(bundle.parent, root / "runs").model_copy(
        update={"live": LiveConfig(root=source.parent)}
    )
    noticed = look(source, settings, now + timedelta(minutes=1))
    if noticed.groups:
        first, *others = noticed.groups[0]
        alert = first.alert(source.name, noticed.seen) | {"environment": noticed.environment}
        convert(source, bundle, alert=alert, related=[f.alert(source.name, f.at) for f in others])
    return Broken(truth, noticed.groups)


async def one(root: Path, engines: Any, case: Case, out: Path) -> dict[str, Any]:
    label, project = label_and_project(case)
    bundles = root / "bundles" / project
    broken, package = prepare(root, case, bundles / project), None
    if broken.groups:
        run = await Runner(engines, settings_for(bundles, root / "runs")).run(project)
        package = run.package
        folder = out / label
        folder.mkdir(parents=True, exist_ok=True)
        with engines.migrator.connect() as connection:
            (folder / "trace.ndjson").write_text(trace_ndjson(connection, package["identity"]["run_id"]))
            usage = usage_of(connection, package["identity"]["run_id"]) or {}
            (folder / "usage.json").write_text(json.dumps(usage, indent=1))
        (folder / "package.json").write_text(json.dumps(package, indent=2, ensure_ascii=False))
        (folder / "report.html").write_text(render_html(package))
    row = {
        "case": label,
        "what": broken.truth["what"],
        "truth": {k: broken.truth[k] for k in ("component", "first_failing_components")},
        "signals": [f.key for g in broken.groups for f in g],
        "incidents": len(broken.groups),
        "checks": judged(broken.truth, package, len(broken.groups)),
    }
    if package:
        d, o = package["diagnosis"], package["observation"]
        row["found"] = {
            "first_failing_component": o["locations"]["first_failing_component"],
            "class": d["failure_class"],
            "mechanism": d["leading_mechanism"],
            "standing": d["leading_standing"],
            "confidence": d["cause_grade"],
            "severity": o["severity"]["level"],
            "cause": d["root_cause_statement"],
            "advice": package["recommendation"]["status"],
        }
    return row


async def several(part: list[Case], root: Path, out: Path) -> list[dict[str, Any]]:
    with own_database("tracer_lab") as engines:
        return [await one(root, engines, case, out) for case in part]


def worker(job: tuple[list[Case], Path, Path]) -> list[dict[str, Any]]:
    return asyncio.run(several(*job))


def totals(rows: Iterable[dict[str, Any]]) -> dict[str, str]:
    kept = list(rows)
    names = ("noticed", "one_incident", "located", "class", "cause", "no_wrong_claim")
    scored = {n: [r["checks"][n] for r in kept if r["checks"].get(n) is not None] for n in names}
    return {n: f"{sum(v)}/{len(v)}" for n, v in scored.items()}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seeds", type=int, default=1, help="how many times each fault strikes each part")
    parser.add_argument("--first-seed", type=int, default=200)
    parser.add_argument("--jobs", type=int, default=4)
    parser.add_argument("--only", help="one fault")
    parser.add_argument("--output", type=Path, default=ROOT / "runs/lab/check")
    args = parser.parse_args()
    wanted = [c for c in cases(args.seeds, args.first_seed) if not args.only or c[0] == args.only]
    parts = [wanted[n :: args.jobs] for n in range(args.jobs)]
    work = args.output / "work"
    with multiprocessing.get_context("spawn").Pool(args.jobs) as pool:
        done = pool.map(worker, [(p, work, args.output / "packages") for p in parts if p])
    rows = sorted((r for part in done for r in part), key=lambda r: str(r["case"]))
    result = {"cases": len(rows), "totals": totals(rows), "rows": rows}
    (args.output / "results.json").write_text(json.dumps(result, indent=1) + "\n")
    for r in rows:
        bad = [k for k, v in r["checks"].items() if v is False]
        if bad:
            print("MISS" if bad else "ok  ", r["case"], bad, r.get("found", {}).get("cause", "")[:140])
    print(json.dumps({"cases": len(rows), **totals(rows)}))


if __name__ == "__main__":
    main()

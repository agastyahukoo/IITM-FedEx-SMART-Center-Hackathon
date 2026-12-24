"""Damage the independent bundles at random and check that every run still ends in a sound package.

Files go missing, fields are dropped or change type, values are unknown, JSON is cut off. A damaged bundle may leave
less to conclude, so only two things are required: the run ends with a valid package whose statements its evidence
supports, and a High grade is never given to another cause than the undamaged bundle has.

Usage: uv run python -m eval.robustness [--count 128] [--seed 7] [--jobs 4]
"""

import argparse
import asyncio
import json
import random
import re
import shutil
import tempfile
import traceback
from concurrent.futures import ProcessPoolExecutor
from multiprocessing import get_context
from pathlib import Path
from typing import Any

from eval.claimcheck import unsupported
from eval.inprocess import Runner, own_database, settings_for
from eval.semantic import semantic_issues
from tracer.domain.package import ApprovalPackage

ROOT = Path(__file__).resolve().parents[1]
BUNDLES = ROOT / "eval/blind/bundles"
KEEP = {"alerts.json", "manifest.json"}
ODD: list[Any] = [
    None,
    "",
    "unknown",
    "N/A",
    -1,
    1e30,
    [],
    {},
    ["a", 1],
    {"x": None},
    True,
    "2026-13-45T99:00",
    "é" * 400,
]


def rows_in(data: Any) -> list[dict[str, Any]]:
    lists = [v for v in data.values() if isinstance(v, list)] if isinstance(data, dict) else [data]
    return [r for rows in lists if isinstance(rows, list) for r in rows if isinstance(r, dict)]


def damage(bundle: Path, rng: random.Random) -> list[str]:
    done: list[str] = []
    for _ in range(rng.randint(1, 4)):
        files = sorted(p for p in bundle.glob("*.json*") if p.name != "manifest.json")
        path = rng.choice(files)
        kind = rng.choice(["remove", "drop", "drop", "odd", "odd", "odd", "cut", "repeat", "empty", "rename"])
        text = path.read_text()
        if kind == "remove" and path.name not in KEEP:
            path.unlink()
        elif kind == "cut" and path.name not in KEEP:
            path.write_text(text[: rng.randint(1, max(2, len(text) - 2))])
        elif kind == "empty" and path.name not in KEEP:
            path.write_text(rng.choice(["", "[]", "{}", "null", "not json"]))
        else:
            try:
                data = (
                    [json.loads(x) for x in text.splitlines()]
                    if path.suffix == ".jsonl"
                    else json.loads(text)
                )
            except ValueError:
                continue
            rows = rows_in(data)
            if not rows:
                continue
            row = rng.choice(rows)
            field = rng.choice(sorted(row)) if row else ""
            if kind == "repeat":
                row_list = next(
                    v for v in ([data] if isinstance(data, list) else data.values()) if isinstance(v, list)
                )
                row_list.append(json.loads(json.dumps(row)))
            elif not field:
                continue
            elif kind == "drop":
                every = rng.random() < 0.4
                for target in rows if every else [row]:
                    target.pop(field, None)
            elif kind == "rename":
                for target in rows:
                    if field in target:
                        target[f"{field}_x"] = target.pop(field)
            else:
                row[field] = rng.choice(ODD)
            done.append(f"{kind} {path.name}:{field}={json.dumps(row.get(field), ensure_ascii=False)[:40]}")
            path.write_text(
                "".join(json.dumps(r) + "\n" for r in data) if path.suffix == ".jsonl" else json.dumps(data)
            )
            continue
        done.append(f"{kind} {path.name}")
    return done


def share(seeds: list[int], database: str) -> dict[int, dict[str, Any]]:
    expected = json.loads((ROOT / "eval/blind/expected.json").read_text())["cases"]
    labels = sorted(expected)
    found: dict[int, dict[str, Any]] = {}
    with tempfile.TemporaryDirectory() as folder, own_database(database) as engines:
        root = Path(folder)
        changes: dict[int, tuple[str, list[str]]] = {}
        for seed in seeds:
            rng = random.Random(seed)
            label = rng.choice(labels)
            shutil.copytree(BUNDLES / label, root / f"s{seed}")
            changes[seed] = (label, damage(root / f"s{seed}", rng))
        runner = Runner(engines, settings_for(root, root / "runs"))
        known = runner.bundles()
        for seed, (label, done) in changes.items():
            result: dict[str, Any] = {"case": label, "changes": done, "problems": [], "grade": "refused"}
            found[seed] = result
            if f"s{seed}" not in known:
                result["problems"].append("the bundle was not registered")
                continue
            try:
                package = asyncio.run(runner.run(f"s{seed}")).package
                ApprovalPackage.model_validate(package)
            except Exception as error:
                last = traceback.extract_tb(error.__traceback__)[-1]
                result["problems"].append(
                    f"{type(error).__name__} at {last.filename}:{last.lineno}: {error}"[:400]
                )
                continue
            result["grade"] = package["diagnosis"]["cause_grade"]
            gaps = json.dumps(package["investigation"].get("coverage_gaps") or package)
            result["problems"] += re.findall(r"the \w+ stage could not be completed \(\w+\)", gaps)[:1]
            result["problems"] += unsupported(package) + [f"{c}: {m}" for c, m in semantic_issues(package)]
            classes = expected[label].get("classes") or []
            if result["grade"] == "High" and classes and package["diagnosis"]["failure_class"] not in classes:
                result["problems"].append(
                    f"High grade for {package['diagnosis']['failure_class']}, not {classes}"
                )
    return found


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--count", type=int, default=128)
    parser.add_argument("--seed", type=int, default=7)
    parser.add_argument("--jobs", type=int, default=4)
    parser.add_argument("--output", type=Path, default=ROOT / "runs/robustness.json")
    args = parser.parse_args()
    seeds = [args.seed * 100_000 + n for n in range(args.count)]
    with ProcessPoolExecutor(args.jobs, mp_context=get_context("spawn")) as pool:
        parts = [pool.submit(share, seeds[n :: args.jobs], f"tracer_robust_{n}") for n in range(args.jobs)]
        results = {seed: r for part in parts for seed, r in part.result().items()}
    bad = {seed: r for seed, r in sorted(results.items()) if r["problems"]}
    for seed, r in bad.items():
        print(f"{seed} {r['case']}: {'; '.join(r['changes'])}\n    {' | '.join(r['problems'])}")
    grades = {g: sum(r["grade"] == g for r in results.values()) for g in ("High", "Medium", "Low")}
    print(
        f"{len(results) - len(bad)} of {len(results)} damaged bundles ended in a sound package; grades {grades}"
    )
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(results, indent=1) + "\n")
    raise SystemExit(bool(bad))


if __name__ == "__main__":
    main()

import argparse
import asyncio
import json
import sys
from collections import Counter
from pathlib import Path

from eval.challenge.score import FIELDS
from eval.inprocess import ROOT, Engines, prepare_database
from eval.run_challenge import SUITES, score_suite
from tracer.common.settings import get_settings
from tracer.model.client import ModelUnavailable, OllamaClient


async def compare(engines: Engines, output: Path, url: str | None, model: str | None) -> int:
    config = get_settings().model
    update = {
        key: value
        for key, value in (("url", url), ("name", model), ("digest", "" if model else None))
        if value is not None
    }
    config = config.model_copy(update=update)
    client = OllamaClient(config)
    try:
        info = await client.info()
    except ModelUnavailable as error:
        (output / "compare.md").write_text(
            f"# Model comparison\n\nNot run: the model at {config.url} is not reachable ({error}).\n"
        )
        print(f"model not reachable at {config.url}; wrote {output / 'compare.md'}")
        return 2
    rows = ["| Field | Model off | Model on | Change |", "|---|---:|---:|---:|"]
    changed: list[str] = []
    for suite in ("challenge", "holdout"):
        off, off_cases = await score_suite(SUITES[suite], engines, output / f"{suite}_off")
        on, on_cases = await score_suite(SUITES[suite], engines, output / f"{suite}_on", model=client)
        (output / f"{suite}.json").write_text(json.dumps({"off": off, "on": on}, indent=1))
        rows.append(f"| **{suite}** | | | |")
        for field in FIELDS:
            a, b = off["per_field"][field], on["per_field"][field]
            rows.append(f"| {field} | {a} | {b} | {b - a:+.1f} |")
        rows.append(f"| mean run time (s) | {off['mean_run_s']} | {on['mean_run_s']} | |")
        if suite == "challenge":
            usage = Counter(r for c in on_cases.values() for r in c["observed"].get("ai_used", []))
            rows.append(
                f"| roles used (cases) | | {', '.join(f'{k} {v}' for k, v in sorted(usage.items()))} | |"
            )
            changed = [
                f"- {label}: "
                + ", ".join(
                    f"{f} {'gained' if on_cases[label]['scores'][f] else 'lost'}"
                    for f in FIELDS
                    if on_cases[label]["scores"][f] != off_cases[label]["scores"][f]
                )
                for label in sorted(on_cases)
                if on_cases[label]["scores"] != off_cases[label]["scores"]
            ]
        for key in ("high_on_unknown", "leaks", "injection_missed"):
            if on[key]:
                rows.append(f"| {key} with model | | {len(on[key])} | |")
    text = "\n".join(
        [
            "# Model comparison",
            "",
            f"Model {info.name} ({info.digest}), seed {config.seed}, temperature {config.temperature}.",
            "Holdout cases are reported in aggregate only.",
            "",
            *rows,
            "",
            "## Challenge cases that changed",
            *(changed or ["- none"]),
        ]
    )
    (output / "compare.md").write_text(text + "\n")
    print(text)
    return 0


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Score the challenge and holdout suites with the model off and on."
    )
    parser.add_argument("--url", help="model server, for example http://localhost:11434")
    parser.add_argument("--model", help="model tag to compare, for example qwen3:8b-q4_K_M")
    parser.add_argument("--output", type=Path, default=ROOT / "runs/compare")
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    sys.exit(asyncio.run(compare(prepare_database("tracer_compare"), args.output, args.url, args.model)))


if __name__ == "__main__":
    main()

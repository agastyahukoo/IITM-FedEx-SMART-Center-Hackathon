import argparse
import json
from pathlib import Path

from eval.pilot.measure import measure
from eval.pilot.records import PilotError
from eval.pilot.report import render
from eval.pilot.study import adjudicate, prepare, replay


def main(arguments: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m eval.pilot",
        description="Compare analysts with and without Tracer on blinded incidents.",
    )
    commands = parser.add_subparsers(dest="command", required=True)
    first = commands.add_parser("prepare", help="rename the incidents, assign them and lock the answer key")
    first.add_argument("incidents", type=Path, help="one folder of exports per incident")
    first.add_argument("key", type=Path, help="the labelled answers, outside that folder")
    first.add_argument("--analysts", nargs="+", required=True)
    first.add_argument("--seed", type=int, required=True)
    first.add_argument("--thresholds", type=Path, help="agreed with the customer before the study")
    second = commands.add_parser("replay", help="run Tracer on the blinded incidents")
    second.add_argument("--model", action="store_true", help="use the verified local model")
    third = commands.add_parser("adjudicate", help="mix all answers and write one sheet per adjudicator")
    third.add_argument("--adjudicators", nargs="+", required=True)
    last = commands.add_parser("report", help="measure the results and write the report")
    last.add_argument("--output", type=Path, required=True)
    for command in (first, second, third, last):
        command.add_argument("--study", type=Path, required=True)
    for command in (first, third, last):
        command.add_argument("--private", type=Path, required=True, help="only the evaluation owner opens it")
    given = parser.parse_args(arguments)
    try:
        if given.command == "prepare":
            study = prepare(
                given.incidents,
                given.key,
                given.study,
                given.private,
                given.analysts,
                given.seed,
                given.thresholds,
            )
            print(f"{len(study.cases)} incidents for {len(study.analysts)} analysts in {given.study}")
        elif given.command == "replay":
            print(json.dumps(replay(given.study, given.model), indent=1))
        elif given.command == "adjudicate":
            print(f"{adjudicate(given.study, given.private, given.adjudicators)} answers per adjudicator")
        else:
            told = measure(given.study, given.private, given.output)
            (given.output / "report.md").write_text(render(told))
            print(f"{told['decision']}: {given.output / 'report.md'}")
            return 1 if told["decision"] == "blocked" else 0
    except PilotError as error:
        parser.error(str(error))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

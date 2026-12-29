import argparse
import json
import random
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from testplatform.lab.faults import FAULTS, Fault
from testplatform.lab.platform import Platform, stamp

ROOT = Path(__file__).parents[2]
TRUTH = ROOT / "runs/lab/truth.json"
PROJECT = "parcel-hub"


def build(
    folder: Path,
    seed: int,
    now: datetime,
    fault: Fault | None,
    component: str | None,
    hide: tuple[str, ...] = (),
) -> dict[str, Any]:
    chosen = component or (random.Random(seed).choice(fault.components) if fault else None)
    if fault and chosen not in fault.components:
        raise SystemExit(f"{fault.name} can strike: {', '.join(fault.components)}")
    folder.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="parcel-hub-") as work:
        platform = Platform(seed, now, Path(work))
        platform.run((lambda p, at: fault.apply(p, at, str(chosen))) if fault else None)
        platform.write(folder, hide)
        failed = platform.first_failed()
    places = [failed] if failed else list(fault.silent(str(chosen))) if fault and fault.alarm else []
    return {
        "fault": fault.name if fault else "none",
        "what": fault.says if fault else "nothing is broken",
        "component": chosen,
        "first_failing_components": places,
        "should_raise_an_incident": bool(fault and fault.alarm),
        "hidden_records": list(hide),
        "seed": seed,
        "last_batch": stamp(platform.last),
    }


def make(
    sources: Path,
    name: str | None = None,
    component: str | None = None,
    hide: tuple[str, ...] = (),
    seed: int | None = None,
) -> dict[str, Any]:
    seed = seed if seed is not None else random.SystemRandom().randrange(10**6)
    if name not in {None, "surprise", *FAULTS}:
        raise SystemExit(f"There is no fault called {name}. Type list to see them all.")
    alarming = [f for f in FAULTS.values() if f.alarm]
    fault = random.Random(seed).choice(alarming) if name == "surprise" else FAULTS.get(str(name))
    truth = build(sources / PROJECT, seed, datetime.now(UTC), fault, component, hide)
    TRUTH.parent.mkdir(parents=True, exist_ok=True)
    TRUTH.write_text(json.dumps(truth, indent=1) + "\n", newline="\n")
    return truth


def main() -> None:
    parser = argparse.ArgumentParser(
        prog="testplatform.lab",
        description="Start the platform healthy, or break it. The truth is kept apart from the records the agent may read.",
    )
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("list", help="show every fault and the components it can strike")
    commands.add_parser("truth", help="show what was really broken")
    for name, text in (("start", "run the platform without a fault"), ("break", "run it and break one part")):
        command = commands.add_parser(name, help=text)
        command.add_argument("--sources", type=Path, default=ROOT / "runs/sources")
        command.add_argument("--seed", type=int, default=None)
        if name == "break":
            command.add_argument("--fault", choices=(*FAULTS, "surprise"), default="surprise")
            command.add_argument("--component", default=None)
            command.add_argument(
                "--hide", default="", help="records to leave out, such as deployments,contracts"
            )
    args = parser.parse_args()
    if args.command == "list":
        for fault in FAULTS.values():
            print(f"{fault.name:16} {fault.says:46} {', '.join(fault.components)}")
        return
    if args.command == "truth":
        print(TRUTH.read_text() if TRUTH.exists() else "Nothing has been broken yet.")
        return
    broken = args.command == "break"
    hide = tuple(h for h in args.hide.split(",") if h) if broken else ()
    make(args.sources, args.fault if broken else None, args.component if broken else None, hide, args.seed)
    said = "Something is now broken." if broken else "The platform runs normally."
    print(f"{said} Its records are in {args.sources / PROJECT}. `make lab-truth` tells what was done.")


if __name__ == "__main__":
    main()

import asyncio
import json
from pathlib import Path

from eval.inprocess import ROOT, Runner, prepare_database, settings_for
from tracer.domain.decision import with_subject

TARGET = ROOT / "ui/e2e/golden-package.json"


def main() -> None:
    runner = Runner(
        prepare_database("tracer_ui_fixture"), settings_for(ROOT / "eval/cases", Path("runs/ui_fixture"))
    )
    package = asyncio.run(runner.run("golden_documented")).package
    package["review"] = with_subject(package, package["review"])
    TARGET.write_text(json.dumps(package, indent=1, sort_keys=True) + "\n")


if __name__ == "__main__":
    main()

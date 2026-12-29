import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

from tracer.rehearsal import engine
from tracer.rehearsal.plan import Unready

SECONDS = 4
KEEP = ("SYSTEMROOT", "LD_LIBRARY_PATH")


def execute(worlds: list[dict[str, Any]]) -> list[dict[str, Any]]:
    environment = {k: os.environ[k] for k in KEEP if k in os.environ}
    try:
        done = subprocess.run(
            [sys.executable, "-I", str(Path(engine.__file__))],
            input=json.dumps({"worlds": worlds, "seconds": SECONDS}),
            capture_output=True,
            text=True,
            env=environment,
            timeout=SECONDS * 2,
            check=True,
        )
        return list(json.loads(done.stdout))
    except (subprocess.SubprocessError, OSError, ValueError) as error:
        raise Unready("the runs did not finish in the time set aside for them") from error

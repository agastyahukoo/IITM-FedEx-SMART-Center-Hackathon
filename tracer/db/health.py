import json
import os
import socket
import sys
from typing import Any

from sqlalchemy import Engine, text

from tracer.db.schema import REVISION

REPORT_S = 15.0


def memory_mb() -> float:
    if sys.platform == "win32":
        import ctypes

        counters = (ctypes.c_size_t * 10)()
        size = 8 + 8 * ctypes.sizeof(ctypes.c_size_t)
        counters[0] = size
        if not ctypes.windll.psapi.GetProcessMemoryInfo(ctypes.c_void_p(-1), ctypes.byref(counters), size):
            raise ctypes.WinError()
        return round(counters[8 // ctypes.sizeof(ctypes.c_size_t)] / 2**20, 1)
    import resource

    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return round(peak / (2**20 if sys.platform == "darwin" else 2**10), 1)


def instance_name() -> str:
    return f"{socket.gethostname()}:{os.getpid()}"


def report_health(engine: Engine, instance: str, detail: dict[str, Any]) -> None:
    with engine.begin() as connection:
        connection.execute(
            text("select tracer_report_health(:i, cast(:d as jsonb))"),
            {"i": instance, "d": json.dumps(detail)},
        )


def schema_problem(engine: Engine) -> str | None:
    with engine.connect() as connection:
        found = connection.scalar(text("select tracer_schema_revision()"))
    return None if found == REVISION else f"schema {found}, expected {REVISION}"


def operations(engine: Engine, hours: int) -> dict[str, Any]:
    with engine.connect() as connection:
        told: dict[str, Any] = connection.scalar(text("select tracer_operations(:h)"), {"h": hours})
    return told

"""Runs prepared queries on made-up rows, in a process of its own.

The queries come from evidence, so nothing here is trusted: the process starts without the worker's environment,
has no files, no extensions and no settings to change, and is stopped when it takes too long. It is started as a
plain file with `python -I`, so it imports nothing from Tracer.
"""

import json
import re
import sys
import threading
from typing import Any

MEMORY = "192MB"
MOST_ROWS = 200
CONFIG: dict[str, str | bool | int | float | list[str]] = {
    "enable_external_access": False,
    "autoinstall_known_extensions": False,
    "autoload_known_extensions": False,
    "allow_community_extensions": False,
    "memory_limit": MEMORY,
    "threads": 1,
    "lock_configuration": True,
}
KINDS = (
    (
        "missing_column",
        r'Referenced column "([^"]+)" not found|does not have a column named "([^"]+)"'
        r'|Column "([^"]+)" referenced that exists in the SELECT clause',
    ),
    ("division", r"division by zero"),
    ("grouping", r"must appear in the GROUP BY|GROUP BY clause cannot contain|cannot contain aggregates"),
    ("ambiguous", r"Ambiguous reference"),
    ("type", r"No function matches|Cannot compare values|explicit (?:type )?cast|Cannot mix values"),
    ("conversion", r"^Conversion Error"),
    ("syntax", r"^Parser Error"),
    ("unsupported", r"^(?:Catalog|Not implemented|Permission) Error"),
    ("limit", r"^(?:INTERRUPT|Out of Memory)"),
)


def limit_process(seconds: int) -> None:
    try:
        import resource
    except ImportError:  # Windows, where the parent's timeout is the only limit
        return
    resource.setrlimit(resource.RLIMIT_CPU, (seconds, seconds))
    resource.setrlimit(resource.RLIMIT_FSIZE, (0, 0))


def kind_of(message: str) -> tuple[str, str | None]:
    for kind, pattern in KINDS:
        if match := re.search(pattern, message):
            return kind, next((g for g in match.groups() if g), None) if match.groups() else None
    return "other", None


def run(world: dict[str, Any], seconds: float) -> dict[str, Any]:
    import duckdb

    base = duckdb.connect(":memory:", config=CONFIG)
    timer = threading.Timer(seconds, base.interrupt)
    timer.start()
    try:
        for table in world["tables"]:
            fields = ", ".join(f"{quoted(name)} {kind}" for name, kind in table["columns"])
            base.execute(f"create table {table['name']} ({fields})")
            marks = ", ".join("?" * len(table["columns"]))
            base.executemany(f"insert into {table['name']} values ({marks})", table["rows"])
        try:
            answer = base.execute(world["query"])
            columns = [[str(d[0]), str(d[1])] for d in answer.description or []]
            rows = [[None if v is None else plain(v) for v in row] for row in answer.fetchmany(MOST_ROWS)]
        except duckdb.Error as error:
            message = str(error).split("\n", 1)[0]
            kind, name = kind_of(str(error))
            return {"ok": False, "kind": kind, "name": name, "message": message[:300]}
        return {"ok": True, "columns": columns, "rows": rows}
    finally:
        timer.cancel()
        base.close()


def quoted(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def plain(value: Any) -> str:
    """One spelling for equal numbers, so that 2, 2.0 and 2.00 compare as equal."""
    if isinstance(value, bool):
        return str(value).lower()
    try:
        return f"{float(value):.9g}"
    except (TypeError, ValueError):
        return str(value)


def main() -> None:
    asked = json.load(sys.stdin)
    limit_process(int(asked["seconds"]) + 2)
    json.dump([run(world, asked["seconds"] / 2) for world in asked["worlds"]], sys.stdout)


if __name__ == "__main__":
    main()

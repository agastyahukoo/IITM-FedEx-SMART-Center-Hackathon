import re
from pathlib import Path

import sqlglot
from sqlglot import exp

from tracer.ingest.files import CODE_SUFFIXES, plain_sql, tables_read, typed
from tracer.ingest.formats import Collected
from tracer.ingest.reshape import plain

WROTE = re.compile(
    r"(?i)\b(?:insert(?:ed|ing)?|merged?|copy|copied|load(?:ed|ing)?|wrote|writ(?:ing|ten)|append(?:ed|ing)?"
    r"|upsert(?:ed|ing)?|replac(?:ed|ing)|creat(?:ed|ing)|commit(?:ted)?|publish(?:ed|ing)?)\b"
    r"[^.\n]{0,60}?\b(?:in)?to\s+(?:table\s+)?[`\"]?(?P<table>[A-Za-z_][\w$\-]*(?:\.[A-Za-z_][\w$\-]*)+)"
)
FILLS = re.compile(
    r"(?i)\b(?:fills?|writes?(?: to)?|loads?(?: into)?|builds?|populates?|refreshes|updates?|produces?|creates?)\b"
)


def measured(into: Collected) -> dict[str, str]:
    """Every table the records name, by its plain form and by its last part where that is unique."""
    names = {n for n, kind in into.assets.items() if kind == "table"}
    names |= {str(m["asset"]) for m in into.native.get("metrics.json", []) if m.get("asset")}
    for alert in into.native.get("alerts.json", []):
        resource = alert.get("resource") if isinstance(alert, dict) else None
        name = resource.get("name") if isinstance(resource, dict) else resource
        if isinstance(name, str) and "." in name:
            names.add(name)
    found = {plain(n): n for n in names}
    last: dict[str, set[str]] = {}
    for name in names:
        last.setdefault(plain(name.rsplit(".", 1)[-1]), set()).add(name)
    return {k: next(iter(v)) for k, v in last.items() if len(v) == 1} | found


def tables_written(text: str) -> set[str]:
    try:
        statements = [s for s in sqlglot.parse(plain_sql(text), read="bigquery") if s is not None]
    except sqlglot.errors.SqlglotError:
        return set()
    found: set[str] = set()
    for statement in statements:
        if not isinstance(statement, exp.Insert | exp.Create | exp.Merge):
            continue
        target = statement.this.find(exp.Table) if isinstance(statement.this, exp.Expression) else None
        if target is not None and target.name:
            found.add(f"{target.db}.{target.name}" if target.db else target.name)
    return found


def task_for(names: list[str], tasks: set[str]) -> str | None:
    """The one task whose name holds the name of the file, or of the table that the file writes."""
    for name in names:
        hit = {t for t in tasks if f"_{plain(name)}_" in f"_{plain(t)}_"}
        if len(hit) == 1:
            return hit.pop()
    return next(iter(tasks)) if len(tasks) == 1 else None


def from_queries(files: dict[str, str], into: Collected) -> None:
    known, tasks = measured(into), {r["task"] for r in into.runs}
    for relative, text in files.items():
        path = typed(relative)
        if path.suffix.lower() not in {".sql", ".sqlx"} or path.suffix.lower() not in CODE_SUFFIXES:
            continue
        written = {known.get(plain(t), t) for t in tables_written(text)}
        task = task_for([path.stem, *(t.rsplit(".", 1)[-1] for t in sorted(written))], tasks)
        if task is None or not written:
            continue
        for table in sorted(tables_read(text)):
            name = known.get(plain(table), table)
            into.asset(name, "table")
            into.edge(name, task, "data", None)
        for table in sorted(written):
            into.asset(table, "table")
            into.edge(task, table, "data", None)
        into.notes.append(f"{relative}: says what {task} reads and writes")


def from_logs(into: Collected) -> None:
    known, tasks = measured(into), {plain(r["task"]): r["task"] for r in into.runs}
    for entry in into.logs:
        task = tasks.get(plain(str(entry.get("service"))))
        if task is None:
            continue
        for match in WROTE.finditer(str(entry.get("message") or "")):
            if (table := known.get(plain(match.group("table")))) is not None:
                into.asset(table, "table")
                into.edge(task, table, "data", entry.get("ts"))


def from_description(into: Collected) -> None:
    """Reads "the DAG x fills table y" from the operator's own notes, when both are known by name."""
    known = {v: k for k, v in measured(into).items()}
    written = {target for _, target in into.edges}
    for sentence in re.split(r"(?<=[.!?])\s+|\n{2,}", into.readme):
        if not FILLS.search(sentence):
            continue
        tables = [t for t in known if re.search(rf"(?<![\w.]){re.escape(t)}(?![\w])", sentence)]
        runs = [
            r
            for r in into.runs
            if any(
                re.search(rf"(?<![\w.]){re.escape(r[k])}(?![\w.])", sentence) for k in ("task", "pipeline")
            )
        ]
        named = {r["task"] for r in runs if r["task"] in sentence} or {r["task"] for r in runs}
        if len(tables) == 1 and len(named) == 1 and tables[0] not in written:
            [task] = named
            into.asset(tables[0], "table")
            into.edge(task, tables[0], "data", None)
            into.notes.append(f"the description says that {task} writes {tables[0]}")


def settle_writers(files: dict[str, str], into: Collected) -> None:
    from_queries({k: v for k, v in files.items() if Path(k).suffix}, into)
    from_logs(into)
    from_description(into)

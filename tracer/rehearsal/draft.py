import re
from importlib.metadata import version
from typing import Any

from tracer.domain.reasoning import Rehearsal, RehearsalStep
from tracer.rehearsal.plan import Alike, Unparsed, Unready, family, read_statement, world
from tracer.rehearsal.run import execute
from tracer.worker.analysis.errors import read_error
from tracer.worker.analysis.rehearse import KINDS, TITLES, assumptions, rows_of, said_of, same_output
from tracer.worker.analysis.rewrite import SQL

MOST_TEXT = 200_000
WORD = re.compile(r"[A-Za-z_]\w*")
Record = dict[str, Any]


def lines_of(record: Record) -> list[str]:
    values = record["values"]
    numbered = sorted((int(k), str(v)) for k, v in (values.get("lines") or {}).items())
    total = values.get("line_count")
    if not numbered or [n for n, _ in numbered] != list(range(1, len(numbered) + 1)):
        raise Unready("only a part of the file was read")
    if total is not None and len(numbered) < int(total):
        raise Unready("only a part of the file was read")
    return [line for _, line in numbered]


def columns_of(record: Record) -> dict[str, str]:
    return {
        str(c["name"]): "RECORD"
        if str(c.get("mode") or "").upper() == "REPEATED"
        else str(c.get("type") or "STRING")
        for c in record["values"].get("columns") or []
        if c.get("name")
    }


def histories(records: list[Record], failed: str | None) -> dict[str, list[dict[str, str]]]:
    found: dict[str, list[dict[str, str]]] = {}
    known = [r for r in records if r["source_type"] == "schema_snapshot" and r["values"].get("table")]
    for record in sorted(known, key=lambda r: str(r.get("event_time") or "")):
        table, columns = str(record["values"]["table"]), columns_of(record)
        late = failed and str(record.get("event_time") or "") > failed
        if late and table in found:
            continue
        shapes = found.setdefault(table, [])
        if not shapes or shapes[-1] != columns:
            shapes.append(columns)
    return found


def earlier_text(records: list[Record], code: Record, used: list[str]) -> list[str] | None:
    for record in records:
        same_file = all(record["values"].get(k) == code["values"].get(k) for k in ("repo", "path"))
        if (
            record["source_type"] == "repo_file"
            and record["evidence_id"] in used
            and record["evidence_id"] != code["evidence_id"]
            and same_file
        ):
            return lines_of(record)
    return None


def replacement(package: Record) -> str | None:
    advice = package["recommendation"]
    change = advice.get("proposed_change") or {}
    if change.get("operation") != "rename_field" or (advice.get("rehearsal") or {}).get("status") not in {
        "confirmed",
        "runs",
    }:
        return None
    body = [line for line in change["diff"].splitlines() if not line.startswith(("--- ", "+++ "))]
    was, now = (
        {w.lower() for line in body if line.startswith(sign) for w in WORD.findall(line[1:])} for sign in "-+"
    )
    named = now - was
    return named.pop() if len(named) == 1 else None


def try_draft(package: Record, evidence_id: str, draft: str) -> Rehearsal:
    try:
        return tried(package, evidence_id, draft)
    except Unready as reason:
        return Rehearsal(status="unavailable", summary=f"Your draft could not be tried: {reason}.")
    except (RecursionError, ValueError, KeyError, TypeError, AttributeError):
        return Rehearsal(
            status="unavailable",
            summary="Your draft could not be tried: the query is of a form that Tracer cannot build.",
        )


def tried(package: Record, evidence_id: str, draft: str) -> Rehearsal:
    records: list[Record] = package["evidence"]["records"]
    code = next(
        (r for r in records if r["evidence_id"] == evidence_id and r["source_type"] == "repo_file"), None
    )
    if code is None:
        raise Unready("the file is not among the records of this investigation")
    if not str(code["values"].get("path") or "").lower().endswith(SQL):
        raise Unready("only a query file can be tried on made-up rows")
    advice = package["recommendation"]
    shown, change = advice.get("rehearsal") or {}, advice.get("proposed_change") or {}
    error = str(shown.get("recorded_error") or package["diagnosis"]["root_cause_statement"])
    reading = read_error(error)
    lines = lines_of(code)
    before = earlier_text(records, code, shown.get("evidence_ids") or [])
    texts = {
        "before": "\n".join(before or lines),
        "now": "\n".join(lines),
        "changed": draft.replace("\r\n", "\n"),
    }
    failed = package["observation"]["locations"].get("first_failing_time")
    shapes = histories(records, failed)
    failing = {table: found[-1] for table, found in shapes.items()}
    healthy = {table: found[-2] if len(found) > 1 else found[-1] for table, found in shapes.items()}
    gone: dict[str, str | None] = {n.lower(): None for n in reading.names}
    was: dict[str, str] = {}
    new = replacement(package)
    types: dict[str, str] = {}
    for table in shapes:
        if healthy[table] == failing[table]:
            continue
        left = sorted(set(healthy[table]) - set(failing[table]))
        gone |= {n.lower(): table for n in left}
        types |= {n.lower(): family(k) for n, k in healthy[table].items()}
        if new and new in {n.lower() for n in failing[table]} and len(left) == 1:
            was[new] = left[0].lower()
    alike = Alike(was, types)
    by_zero = re.search(r"(?i)divi(?:sion|de) by zero", error) is not None
    compared = healthy != failing or before is not None or by_zero
    line = change.get("line") or reading.line
    outcomes: dict[str, dict[str, Any]] = {}
    prepared: dict[str, dict[str, Any]] = {}
    guesses: dict[str, str] = {}
    assumed: list[str] = []
    recorded: set[bool] = set()
    steps = ("before", "now", "changed") if compared else ("now", "changed")
    for step in steps:
        tables = healthy if step == "before" else failing
        listed = {c.lower() for columns in tables.values() for c in columns}
        missing = {n: t for n, t in gone.items() if step != "before" and n not in listed}
        try:
            statement = read_statement(texts[step], line)
            zero = by_zero and (step != "before" or before is not None)
            prepared[step], built = world(statement, tables, missing, alike, zero, guesses, step != "changed")
        except Unparsed:
            outcomes[step] = {"ok": False, "kind": "syntax"}
            continue
        assumed += [a for a in built.assumed if a not in assumed]
        recorded |= {t.recorded for t in built.tables.values()}
    outcomes |= dict(zip(prepared, execute(list(prepared.values())) if prepared else [], strict=True))
    mine = outcomes["changed"]
    if mine.get("kind") in {"unsupported", "limit", "other"}:
        raise Unready("the query uses something that the local engine does not have")
    healthy_run = outcomes.get("before")
    kept = (
        same_output(healthy_run, mine, by_zero and before is None)
        if healthy_run and healthy_run["ok"] and mine["ok"]
        else None
    )
    status, summary = verdict(mine, kept)
    return Rehearsal(
        status=status,
        summary=summary,
        reproduced=not outcomes["now"]["ok"],
        recorded_error=shown.get("recorded_error"),
        steps=[
            RehearsalStep(
                step=step,
                title="With your draft" if step == "changed" else TITLES[step],
                ran=outcomes[step]["ok"],
                outcome=f"{said_of(outcomes[step])}, the same as before"
                if step == "changed" and kept and rows_of(mine)
                else said_of(outcomes[step]),
                columns=[c[0] for c in outcomes[step].get("columns", [])][:40],
                rows=len(outcomes[step]["rows"]) if outcomes[step]["ok"] else None,
            )
            for step in steps
        ],
        assumptions=[
            *unproven(healthy, failing, was, texts["changed"]),
            *assumptions(assumed, recorded, mine, healthy_run is None, "is_incremental" in texts["changed"]),
        ],
        evidence_ids=[evidence_id],
        engine=f"DuckDB {version('duckdb')}",
    )


def unproven(
    healthy: dict[str, dict[str, str]], failing: dict[str, dict[str, str]], was: dict[str, str], draft: str
) -> list[str]:
    words = {w.lower() for w in WORD.findall(draft)}
    fresh = sorted(
        name
        for table, columns in failing.items()
        for name in set(columns) - set(healthy[table])
        if name.lower() in words and name.lower() not in was
    )
    return [f"No record proves what {name} means, so its made-up values are its own." for name in fresh[:3]]


def verdict(mine: dict[str, Any], kept: bool | None) -> tuple[Any, str]:
    if not mine["ok"]:
        reason = KINDS.get(str(mine.get("kind")), "an error")
        name = f": {mine['name']}" if mine.get("name") else ""
        return "fails", f"Your draft does not run on made-up rows. It fails on {reason}{name}."
    if kept is False:
        return "differs", "Your draft runs, but its output differs from the output before the failure."
    if kept:
        return "confirmed", "Your draft runs and returns what the query returned before the failure."
    return "runs", "Your draft runs. There is no earlier output on record to compare it with."

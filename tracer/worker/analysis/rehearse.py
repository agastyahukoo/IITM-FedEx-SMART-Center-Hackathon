"""Tries a proposed query change on made-up rows before a person is asked to weigh it.

Three runs answer three questions: did the query work before, does it fail now in the way the records say, and does
the changed query work with the same output. The tables hold no real data and the runs touch no investigated system.
"""

import json
import os
import re
import subprocess
import sys
import time
from collections import Counter
from importlib.metadata import version
from pathlib import Path
from typing import Any

from tracer.domain.evidence import Evidence
from tracer.domain.reasoning import ChangeKind, Operation, ProposedChange, Rehearsal, RehearsalStep
from tracer.rehearsal import engine
from tracer.rehearsal.plan import Alike, Unparsed, Unready, family, read_statement, world
from tracer.worker.analysis.facts import FactContext, removed_fields, schema_pair
from tracer.worker.analysis.facts_changes import code_change, whole
from tracer.worker.analysis.rewrite import SQL

SECONDS = 4
TITLES = {
    "before": "Before the failure",
    "now": "As it failed",
    "changed": "With the change",
}
KINDS = {
    "missing_column": "a column that is not there",
    "division": "a division by zero",
    "grouping": "a column outside the grouping",
    "ambiguous": "an ambiguous name",
    "type": "types that do not fit",
    "conversion": "a value that cannot be converted",
    "syntax": "invalid SQL",
}
KEEP = ("SYSTEMROOT", "LD_LIBRARY_PATH")


def applied(lines: list[str], diff: str) -> list[str]:
    """The file after a unified diff. Every context line has to match, so a diff for another text is refused."""
    after: list[str] = []
    at = 0
    for line in diff.splitlines():
        if line.startswith(("--- ", "+++ ")) and not after and at == 0:
            continue
        if head := re.match(r"@@ -(\d+)(?:,(\d+))? \+", line):
            start = int(head[1]) - (0 if head[2] == "0" else 1)
            after += lines[at:start]
            at = start
        elif line.startswith("+"):
            after.append(line[1:])
        else:
            if at >= len(lines) or lines[at] != line[1:]:
                raise Unready("the change does not fit the text of the file that was read")
            if not line.startswith("-"):
                after.append(lines[at])
            at += 1
    return after + lines[at:]


def full_text(code: Evidence) -> list[str]:
    if not whole(code):
        raise Unready("only a part of the file was read")
    return [str(v) for _, v in sorted((int(k), v) for k, v in code.values["lines"].items())]


def columns_of(snapshot: Evidence) -> dict[str, str]:
    return {
        str(c["name"]): "RECORD"
        if str(c.get("mode") or "").upper() == "REPEATED"
        else str(c.get("type") or "STRING")
        for c in snapshot.values.get("columns") or []
        if c.get("name")
    }


def other_tables(fc: FactContext) -> dict[str, tuple[Evidence, dict[str, str]]]:
    failed, found = fc.failed_by(), {}
    for snapshot in fc.book.of_type("schema_snapshot"):
        name = fc.book.name_of(snapshot)
        late = failed and snapshot.event_time and snapshot.event_time > failed
        if name and not (late and name in found):
            found[name] = (snapshot, columns_of(snapshot))
    return found


def matches(step: dict[str, Any], fc: FactContext) -> bool:
    """Whether the failure on the made-up rows is of the kind that the records hold."""
    reading, kind = fc.reading(), step.get("kind")
    said = fc.error_text().lower()
    if kind == "missing_column":
        named = {n.lower() for n in reading.names}
        named |= {
            str(n).lower() for n in fc.other("failure_references_removed_field").detail.get("fields") or []
        }
        return str(step.get("name") or "").lower() in named
    if kind == "type":
        return "type" in reading.symptoms
    if kind == "syntax":
        return "malformed" in reading.symptoms
    if kind == "division":
        return re.search(r"divi(?:sion|de) by zero", said) is not None
    if kind == "grouping":
        return re.search(r"group(?:ed)?\b|aggregat", said) is not None
    if kind == "ambiguous":
        return "ambiguous" in said
    return kind == "conversion" and "value" in reading.symptoms


def rows_of(answer: dict[str, Any]) -> int:
    return len(answer.get("rows") or [])


def said_of(answer: dict[str, Any]) -> str:
    if answer["ok"]:
        n = len(answer["rows"])
        return f"runs and returns {n} row{'' if n == 1 else 's'}"
    kind = KINDS.get(str(answer.get("kind")))
    name = f": {answer['name']}" if answer.get("name") else ""
    return f"fails on {kind}{name}" if kind else "cannot run here"


def execute(worlds: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Run in a process that has no access to the worker's environment, and so to no address or password."""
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


def same_output(before: dict[str, Any], after: dict[str, Any], more_rows: bool) -> bool | None:
    """Column names, types and rows. None when the inputs differ too much to compare the rows."""
    if [c[0].lower() for c in before["columns"]] != [c[0].lower() for c in after["columns"]]:
        return False
    if [family(c[1]) for c in before["columns"]] != [family(c[1]) for c in after["columns"]]:
        return False
    was, now = (Counter(tuple(r) for r in a["rows"]) for a in (before, after))
    if more_rows:
        return True if was and not was - now else None
    return was == now


def subject_of(fc: FactContext, change: ProposedChange | None) -> str | None:
    if change is None or change.kind is not ChangeKind.code_patch:
        return None
    return change.file if str(change.file or "").lower().endswith(SQL) else None


def rehearse(fc: FactContext, change: ProposedChange) -> Rehearsal | None:
    """None when the change is not to a query. A rehearsal that cannot be made says why and decides nothing."""
    if subject_of(fc, change) is None:
        return None
    started = time.monotonic()
    try:
        found = rehearsed(fc, change)
    except Unready as reason:
        found = Rehearsal(status="unavailable", summary=f"The change could not be rehearsed: {reason}.")
    except (RecursionError, ValueError, KeyError, TypeError, AttributeError):
        found = Rehearsal(
            status="unavailable",
            summary="The change could not be rehearsed: the query is of a form it cannot build.",
        )
    found.runtime_ms = round((time.monotonic() - started) * 1000, 1)
    return found


def rehearsed(fc: FactContext, change: ProposedChange) -> Rehearsal:
    code = next(
        (
            e
            for i in change.evidence_ids
            if (e := fc.book.items.get(i)) and e.source_type == "repo_file" and e.revision == change.revision
        ),
        None,
    )
    if code is None:
        raise Unready("the file of the change was not read")
    lines = full_text(code)
    texts = {"now": "\n".join(lines), "changed": "\n".join(applied(lines, change.diff))}
    release = code_change(fc)
    earlier = release if release and release.failing.evidence_id == code.evidence_id else None
    texts["before"] = "\n".join(earlier.before) if earlier else texts["now"]

    schemas = other_tables(fc)
    healthy = {name: columns for name, (_, columns) in schemas.items()}
    failing, alike = dict(healthy), Alike()
    used = [code.evidence_id, *([earlier.earlier.evidence_id] if earlier else [])]
    pair, table = schema_pair(fc), fc.input_name()
    if pair and table:
        healthy[table], failing[table] = columns_of(pair[0]), columns_of(pair[1])
        used += [pair[0].evidence_id, pair[1].evidence_id]
        meaning = fc.other("semantics_verified")
        renamed = change.operation is Operation.rename_field and meaning.holds is True
        was = {str(meaning.detail["new"]).lower(): str(meaning.detail["old"]).lower()} if renamed else {}
        alike = Alike(was, {k.lower(): family(v) for k, v in healthy[table].items()})
    moved = healthy != failing
    by_zero = re.search(r"(?i)divi(?:sion|de) by zero", fc.error_text()) is not None
    compared = moved or earlier is not None or by_zero
    gone = {n.lower() for n in fc.reading().names} | {n.lower() for n in removed_fields(fc)[0]}

    order = ("before", "now", "changed") if compared else ("now", "changed")
    prepared: dict[str, dict[str, Any]] = {}
    answers: dict[str, dict[str, Any]] = {}
    guesses: dict[str, str] = {}
    assumed: list[str] = []
    recorded: set[bool] = set()
    line = change.line
    for step in order:
        tables = healthy if step == "before" else failing
        missing = gone - {c.lower() for t in tables.values() for c in t} if step != "before" else set()
        zero = by_zero and (step != "before" or earlier is not None)
        try:
            statement = read_statement(texts[step], line)
            prepared[step], built = world(statement, tables, missing, alike, zero, guesses, step != "changed")
        except Unparsed as error:
            answers[step] = {"ok": False, "kind": "syntax", "message": str(error)}
            continue
        assumed += [a for a in built.assumed if a not in assumed]
        recorded |= {t.recorded for t in built.tables.values()}
        used += [
            e.evidence_id
            for n, (e, _) in schemas.items()
            if n != table and any(n == ".".join(t.parts) for t in built.tables.values())
        ]
    if "malformed" in fc.reading().symptoms and {"now", "changed"} <= prepared.keys():
        prepared |= {
            f"{step} as written": {"tables": [], "query": texts[step]} for step in ("now", "changed")
        }
    ran = dict(zip(prepared, execute(list(prepared.values())) if prepared else [], strict=True))
    as_written = [ran.pop(f"{step} as written", {}).get("kind") for step in ("now", "changed")]
    rejected = any(a.get("kind") == "syntax" for a in ran.values())
    answers |= ran
    if as_written[0] == "syntax" != as_written[1]:
        # The reader of the text is more lenient than a warehouse, and puts clauses in order by itself.
        answers["now"] = {"ok": False, "kind": "syntax"}
    if rejected or any(a.get("kind") in {"unsupported", "limit", "other"} for a in answers.values()):
        raise Unready("the query uses something that the local engine does not have")

    if all(a.get("kind") == "syntax" for a in answers.values()):
        raise Unready("the text that was read is not a complete query, with or without the change")
    now, changed, before = answers["now"], answers["changed"], answers.get("before")
    if before is not None and not before["ok"] and not changed["ok"]:
        raise Unready("the query runs in no version on tables built from the records")
    reproduced = not now["ok"] and matches(now, fc)
    if before is None or not before["ok"]:
        kept = None
    else:
        kept = same_output(before, changed, by_zero and earlier is None) if changed["ok"] else None
    trusted = before is not None and before["ok"]
    if not changed["ok"] and not trusted:
        raise Unready("the query runs in no version on tables built from the records")
    status, summary = verdict(reproduced, changed, kept)
    return Rehearsal(
        status=status,
        summary=summary,
        reproduced=reproduced,
        recorded_error=fc.quote() or None,
        steps=[
            RehearsalStep(
                step=step,
                title=TITLES[step],
                ran=answers[step]["ok"],
                outcome=f"{said_of(answers[step])}, the same as before"
                if step == "changed" and kept and rows_of(answers[step])
                else said_of(answers[step]),
                columns=[c[0] for c in answers[step].get("columns", [])][:40],
                rows=len(answers[step]["rows"]) if answers[step]["ok"] else None,
            )
            for step in order
        ],
        assumptions=assumptions(assumed, recorded, changed, before is None, "is_incremental" in texts["now"]),
        evidence_ids=list(dict.fromkeys(used)),
        engine=f"DuckDB {version('duckdb')}",
    )


def verdict(reproduced: bool, changed: dict[str, Any], kept: bool | None) -> tuple[Any, str]:
    if not changed["ok"]:
        return "fails", f"With the change, the query still fails on made-up rows: it {said_of(changed)}."
    if kept is False:
        return (
            "differs",
            "With the change, the query runs, but its output is not what it was before the failure.",
        )
    if not reproduced:
        return (
            "not_reproduced",
            "The changed query runs, but the recorded failure did not come back on made-up rows.",
        )
    if kept:
        return (
            "confirmed",
            "On made-up rows the recorded failure comes back, and with the change the query returns what it did before.",
        )
    return "runs", "On made-up rows the recorded failure comes back, and with the change the query runs."


def assumptions(
    assumed: list[str], recorded: set[bool], changed: dict[str, Any], alone: bool, incremental: bool
) -> list[str]:
    found = [
        "The rows are made up. This tests the text of the query, not the real data, its volume or its cost."
    ]
    if assumed:
        names = ", ".join(assumed[:6]) + (f" and {len(assumed) - 6} more" if len(assumed) > 6 else "")
        whose = (
            "No schema of the table was read"
            if recorded == {False}
            else "The schema records do not list every column"
        )
        found.append(f"{whose}, so these were taken from the query, with their types guessed: {names}.")
    if changed["ok"] and not changed["rows"]:
        found.append("No made-up row passed the filters of the query, so only its columns were compared.")
    if incremental:
        found.append("The query ran as a full refresh, without its block for incremental runs.")
    if alone:
        found.append("No earlier version of the query or its table is on record to compare the output with.")
    found.append("The query ran in a local engine that follows most, not all, of the rules of the warehouse.")
    return found

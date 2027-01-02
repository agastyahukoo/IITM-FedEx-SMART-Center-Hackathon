import re
from collections.abc import Callable
from dataclasses import dataclass
from difflib import unified_diff

import sqlglot

from tracer.domain.evidence import Evidence
from tracer.domain.reasoning import ChangeKind, Operation, ProposedChange
from tracer.worker.analysis.attribution import elsewhere
from tracer.worker.analysis.errors import PLACEHOLDER
from tracer.worker.analysis.facts import FactContext, change_kind, mapped
from tracer.worker.analysis.facts_changes import CodeChange, Hunk, code_change, code_changed, words_in
from tracer.worker.analysis.rewrite import (
    DIALECT,
    SQL,
    Rewrite,
    Source,
    Unsafe,
    cast_column,
    guard_divisor,
    leave_out_columns,
    qualify_column,
    rename_column,
    without_templates,
)

CONTEXT = 3


def is_masked(text: str) -> bool:
    return bool(PLACEHOLDER.search(text)) or "WITHHELD" in text or bool(re.search(r"\[[A-Z]+-\d+\]", text))


def changed_lines(diff: list[str]) -> list[str]:
    return [line for line in diff if line[:1] in "+-" and not line.startswith(("+++", "---"))]


def render(path: str, before: list[str], after: list[str], first: int, max_changed: int) -> str | None:
    body = list(unified_diff(before, after, f"a/{path}", f"b/{path}", n=CONTEXT, lineterm=""))
    touched = changed_lines(body)
    if not touched or len(touched) > 2 * max_changed or any(is_masked(line) for line in body):
        return None
    if first > 1:
        body = [
            re.sub(
                r"^@@ -(\d+)((?:,\d+)?) \+(\d+)((?:,\d+)?) @@",
                lambda m: f"@@ -{int(m[1]) + first - 1}{m[2]} +{int(m[3]) + first - 1}{m[4]} @@",
                line,
            )
            for line in body
        ]
    return "\n".join(body)


def block_around(code: Evidence, line: int) -> tuple[list[str], int]:
    lines = {int(k): str(v) for k, v in code.values.get("lines", {}).items()}
    if line not in lines:
        return [], 0
    low = high = line
    while low - 1 in lines:
        low -= 1
    while high + 1 in lines:
        high += 1
    return [lines[n] for n in range(low, high + 1)], low


@dataclass(frozen=True)
class Plan:
    change: ProposedChange | None = None
    rewrite: Rewrite | None = None
    problem: str = ""


def reader_source(fc: FactContext, line: int) -> tuple[Evidence, Source]:
    code = fc.reader_code()
    if code is None:
        raise Unsafe("the file of the failing task was not read")
    if not str(code.values.get("path") or "").lower().endswith(SQL):
        raise Unsafe(
            f"{code.values.get('path')} is not a SQL file, so its output columns cannot be checked here"
        )
    read, first = block_around(code, line)
    if not read:
        raise Unsafe(f"line {line} is not in the part of the file that was read")
    total = code.values.get("line_count")
    return code, Source(read, first, int(total) if isinstance(total, int) else None)


def plan(
    fc: FactContext,
    line: int,
    make: Callable[[Source], Rewrite],
    operation: Operation,
    basis: str,
    max_changed: int,
    shown_by: str | None = None,
) -> Plan:
    try:
        code, source = reader_source(fc, line)
        rewrite = make(source)
    except Unsafe as reason:
        return Plan(problem=str(reason))
    path = str(code.values.get("path"))
    diff = render(path, source.lines, rewrite.lines, source.first, max_changed)
    if diff is None:
        return Plan(problem=f"the edit touches a masked value or more than {max_changed} lines")
    change = ProposedChange(
        kind=ChangeKind.code_patch,
        operation=operation,
        repository=code.values.get("repo"),
        file=path,
        revision=code.revision,
        line=line,
        diff=diff,
        basis=basis,
        evidence_ids=list(
            dict.fromkeys([code.evidence_id, *(fc.other(shown_by).evidence_ids if shown_by else [])])
        ),
    )
    return Plan(change, rewrite)


def recorded_columns(fc: FactContext) -> dict[str, set[str]]:
    found: dict[str, set[str]] = {}
    for snapshot in sorted(
        fc.book.of_type("schema_snapshot"), key=lambda e: (e.event_time is None, e.event_time)
    ):
        names = {str(c.get("name")).lower() for c in snapshot.values.get("columns") or [] if c.get("name")}
        if (table := fc.book.name_of(snapshot)) and names:
            found.setdefault(table, set()).update(names)
    return found


def plan_rename(fc: FactContext, line: int, old: str, new: str, max_changed: int) -> Plan:
    meaning = fc.other("semantics_verified")
    if not mapped(fc) or (old, new) != (meaning.detail.get("old"), meaning.detail.get("new")):
        return Plan(problem=meaning.note or "the replacement mapping has not been verified")
    table = fc.input_name()
    if not table:
        return Plan(problem="the table that lost the field is not known")
    return plan(
        fc,
        line,
        lambda source: rename_column(source, line, table, old, new, recorded_columns(fc)),
        Operation.rename_field,
        f"{new} replaced {old} in the input with the same verified meaning"
        if meaning.holds is True
        else f"{new} is documented as the replacement of {old}; its owner has not yet confirmed that both mean the same",
        max_changed,
        "semantics_verified",
    )


def rename_field(fc: FactContext, line: int, old: str, new: str, max_changed: int) -> ProposedChange | None:
    return plan_rename(fc, line, old, new, max_changed).change


def cast_field(fc: FactContext, line: int, name: str, to: str, max_changed: int) -> ProposedChange | None:
    if not re.fullmatch(r"[A-Za-z][\w() ,]{0,40}", to):
        return None
    basis = f"the reader was written for {name} as {to}"
    return plan(
        fc,
        line,
        lambda source: cast_column(source, line, name, to),
        Operation.cast_field,
        basis,
        max_changed,
        "schema_field_type_changed",
    ).change


def guard_division(fc: FactContext, line: int, max_changed: int) -> ProposedChange | None:
    basis = "a zero divisor then gives a null instead of an error"
    guard = Operation.guard_division
    return plan(fc, line, lambda source: guard_divisor(source, line), guard, basis, max_changed).change


def qualify_name(fc: FactContext, line: int, name: str, table: str, max_changed: int) -> Plan:
    return plan(
        fc,
        line,
        lambda source: qualify_column(source, line, table, name, recorded_columns(fc)),
        Operation.qualify_name,
        f"{name} came from {table} before another input gained a column of the same name",
        max_changed,
        "joined_input_gained_same_name",
    )


def leave_out_field(fc: FactContext, line: int, names: list[str], max_changed: int) -> Plan:
    table = fc.input_name() or ""
    return plan(
        fc,
        line,
        lambda source: leave_out_columns(source, line, table, names),
        Operation.leave_out_field,
        f"the output had no {' or '.join(names)} before {table} gained it",
        max_changed,
        "input_gained_field",
    )


@dataclass(frozen=True)
class Restored:
    code: CodeChange | None = None
    change: ProposedChange | None = None
    problem: str = ""
    left: tuple[Hunk, ...] = ()


def pointed_at(fc: FactContext, code: CodeChange) -> list[Hunk]:
    hunks, line = code.hunks(), fc.failure_line()
    if line is not None and line.isdigit():
        at = int(line)
        if hit := [h for h in hunks if h.span[0] <= at <= h.span[1]]:
            return hit
        near = [h for h in hunks if "query" in fc.reading().symptoms and 0 < at - h.span[1] <= 2]
        return near[-1:]
    names = {n.lower() for n in fc.reading().names}
    if hit := [h for h in hunks if names & words_in("\n".join(code.text(h)))]:
        return hit
    files = code_changed(fc).detail.get("files") or []
    alone = len(hunks) == 1 and len(files) <= 1
    explained = any(
        fc.other(f).holds is True for f in ("output_anomaly_with_normal_input", "query_change_fits_anomaly")
    )
    return hunks if alone and explained else []


def reads_as_sql(lines: list[str]) -> bool:
    try:
        return bool(sqlglot.parse(without_templates("\n".join(lines))[0], read=DIALECT))
    except (sqlglot.errors.SqlglotError, RecursionError):
        return False


def restore_release(fc: FactContext, max_changed: int) -> Restored:
    code = code_change(fc)
    if code is None or code.before == code.after:
        return Restored(code, problem="the two revisions of the file were not both read in full")
    path, every = str(code.failing.values.get("path")), code.hunks()
    chosen = pointed_at(fc, code)
    if not chosen:
        count = f"{len(every)} edits" if len(every) > 1 else "one edit"
        return Restored(code, problem=f"the release holds {count} to {path}, and the failure points to none")
    edit = code.edit_around(chosen)
    left = tuple(h for h in every if h not in edit)
    lines = code.undone(edit)
    if left and path.lower().endswith(SQL) and reads_as_sql(code.before) and not reads_as_sql(lines):
        return Restored(code, problem=f"its edits to {path} cannot be taken apart: one needs the other")
    diff = render(path, code.after, lines, 1, max_changed)
    if diff is None:
        return Restored(code, problem=f"the edit touches a masked value or more than {max_changed} lines")
    told = [e.evidence_id for e, _ in fc.error_sources()]
    change = ProposedChange(
        kind=ChangeKind.code_patch,
        operation=Operation.restore_lines,
        repository=code.failing.values.get("repo"),
        file=path,
        revision=code.failing.revision,
        line=chosen[0].span[0],
        diff=diff,
        basis=f"these lines are as they were in revision {code.earlier.revision}, which last succeeded",
        evidence_ids=list(dict.fromkeys([code.failing.evidence_id, code.earlier.evidence_id, *told[:1]])),
    )
    return Restored(code, change, left=left)


def file_of(change: Evidence) -> tuple[str | None, str | None]:
    files = change.values.get("files") or []
    return (
        (change.values.get("repo"), str(files[0])) if len(files) == 1 else (change.values.get("repo"), None)
    )


def setting_back(change: Evidence) -> ProposedChange | None:
    values = change.values
    setting, before, now = values.get("setting"), values.get("previous_value"), values.get("new_value")
    if not setting or before is None or any(is_masked(str(v)) for v in (setting, before, now)):
        return None
    if change_kind(values) in {"runtime", "dependency"} and now is not None:
        return version_back(change)
    repository, path = file_of(change)
    minus = f"- {setting}: {now}\n" if now is not None else ""
    return ProposedChange(
        kind=ChangeKind.config_setting,
        operation=Operation.restore_setting,
        repository=repository,
        file=path,
        revision=values.get("revision"),
        resource=str(values.get("target") or ""),
        setting=str(setting),
        diff=f"{minus}+ {setting}: {before}",
        basis=f"{before} is the value recorded before change {values.get('deploy_id') or change.evidence_id}",
        evidence_ids=[change.evidence_id],
    )


def binding_back(change: Evidence) -> ProposedChange | None:
    values = change.values
    identity, permission = values.get("identity"), values.get("permission")
    if not identity or not permission or is_masked(str(permission)):
        return None
    resource = values.get("resource")
    lines = [f"+ role: {permission}", f"+ member: {identity}"]
    if resource:
        lines.insert(0, f"  resource: {resource}")
    repository, path = file_of(change)
    return ProposedChange(
        kind=ChangeKind.access_binding,
        operation=Operation.restore_binding,
        repository=repository,
        file=path,
        resource=str(resource or values.get("target") or ""),
        diff="\n".join(lines),
        basis=f"the binding that change {values.get('deploy_id') or change.evidence_id} removed",
        evidence_ids=[change.evidence_id],
    )


def version_back(change: Evidence) -> ProposedChange | None:
    values = change.values
    name, now, before = values.get("target"), values.get("revision"), values.get("previous_revision")
    resource, library = name, values.get("setting")
    if library:
        name, now, before = library, values.get("new_value"), values.get("previous_value")
    if not name or not now or not before or any(is_masked(str(v)) for v in (name, now, before)):
        return None
    repository, path = file_of(change)
    return ProposedChange(
        kind=ChangeKind.dependency_version,
        operation=Operation.restore_version,
        repository=repository,
        file=path,
        resource=str(resource or name),
        setting=str(library) if library else None,
        diff=f"- {name}: {now}\n+ {name}: {before}",
        basis=f"{before} is the version recorded before change {values.get('deploy_id') or change.evidence_id}",
        evidence_ids=[change.evidence_id],
    )


def with_file(change: ProposedChange | None, fc: FactContext) -> ProposedChange | None:
    if change is None or change.file or not change.setting:
        return change
    cited = [e for i in change.evidence_ids if (e := fc.book.items.get(i)) is not None]
    mine = next((e for e in cited if e.source_type == "deployment_event"), None)
    if mine is None:
        return change
    same = ("setting", "target", "previous_value", "new_value")
    found: dict[tuple[str, str], Evidence] = {}
    for record in fc.book.of_type("deployment_event"):
        v, files = record.values, record.values.get("files") or []
        if len(files) != 1 or elsewhere(fc, record) or any(v.get(k) != mine.values.get(k) for k in same):
            continue
        if any(v.get(k) and mine.values.get(k) and v[k] != mine.values[k] for k in ("repo", "revision")):
            continue
        if record.event_time != mine.event_time and v.get("deploy_id") != mine.values.get("deploy_id"):
            continue
        found.setdefault((str(v.get("repo") or mine.values.get("repo") or ""), str(files[0])), record)
    if len(found) != 1:
        return change
    [((repository, path), record)] = found.items()
    ids = list(dict.fromkeys([*change.evidence_ids, record.evidence_id]))
    return change.model_copy(
        update={"file": path, "repository": change.repository or repository or None, "evidence_ids": ids}
    )

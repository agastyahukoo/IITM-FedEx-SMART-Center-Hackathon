import re
from collections.abc import Callable
from dataclasses import dataclass
from difflib import unified_diff

from tracer.domain.evidence import Evidence
from tracer.domain.reasoning import ChangeKind, ProposedChange
from tracer.worker.analysis.errors import PLACEHOLDER
from tracer.worker.analysis.facts import FactContext
from tracer.worker.analysis.facts_changes import CodeChange, code_change
from tracer.worker.analysis.rewrite import (
    SQL,
    Rewrite,
    Source,
    Unsafe,
    cast_column,
    guard_divisor,
    rename_column,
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
    table = fc.input_name()
    if not table:
        return Plan(problem="the table that lost the field is not known")
    return plan(
        fc,
        line,
        lambda source: rename_column(source, line, table, old, new, recorded_columns(fc)),
        f"{new} replaced {old} in the input with the same verified meaning",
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
        basis,
        max_changed,
        "schema_field_type_changed",
    ).change


def guard_division(fc: FactContext, line: int, max_changed: int) -> ProposedChange | None:
    basis = "a zero divisor then gives a null instead of an error"
    return plan(fc, line, lambda source: guard_divisor(source, line), basis, max_changed).change


def restore_release(fc: FactContext, max_changed: int) -> tuple[CodeChange | None, ProposedChange | None]:
    change = code_change(fc)
    if change is None or change.before == change.after:
        return change, None
    path = str(change.failing.values.get("path"))
    diff = render(path, change.after, change.before, 1, max_changed)
    if diff is None:
        return change, None
    return change, ProposedChange(
        kind=ChangeKind.code_patch,
        repository=change.failing.values.get("repo"),
        file=path,
        revision=change.failing.revision,
        line=change.spans()[0][0],
        diff=diff,
        basis=f"these lines are as they were in revision {change.earlier.revision}, which last succeeded",
        evidence_ids=[change.failing.evidence_id, change.earlier.evidence_id],
    )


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
    repository, path = file_of(change)
    minus = f"- {setting}: {now}\n" if now is not None else ""
    return ProposedChange(
        kind=ChangeKind.config_setting,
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
    if not name or not now or not before:
        return None
    repository, path = file_of(change)
    return ProposedChange(
        kind=ChangeKind.dependency_version,
        repository=repository,
        file=path,
        resource=str(name),
        diff=f"- {name}: {now}\n+ {name}: {before}",
        basis=f"{before} is the version recorded before change {values.get('deploy_id') or change.evidence_id}",
        evidence_ids=[change.evidence_id],
    )

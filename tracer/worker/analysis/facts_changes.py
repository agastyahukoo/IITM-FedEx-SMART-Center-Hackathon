import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from difflib import SequenceMatcher
from typing import Any

from sqlglot.tokens import Tokenizer

from tracer.common.timeutil import parse_ts
from tracer.domain.evidence import Derivation, Evidence
from tracer.worker.analysis import attribution, rowchange
from tracer.worker.analysis.facts import (
    FactContext,
    FactResult,
    anomaly_text,
    change_kind,
    deployments_before_failure,
    fact,
    in_reach,
    schema_pair,
    upstream_of,
)
from tracer.worker.analysis.match import match_config
from tracer.worker.analysis.rewrite import SQL

SQL_WORDS = frozenset(w.lower() for key in Tokenizer.KEYWORDS for w in re.findall(r"[A-Za-z_]\w*", key))
LOOKBACK = timedelta(days=7)
SETTLED = 3
GOVERNING = {"config", "infrastructure", "runtime", "dependency"}


def same_revision(a: str | None, b: str | None) -> bool:
    if not a or not b:
        return False
    short, long = sorted((str(a).lower(), str(b).lower()), key=len)
    return short == long or (len(short) >= 7 and long.startswith(short))


def normal_after(fc: FactContext, change: Evidence) -> list[str]:
    asset = fc.state.locations.get("anomalous_asset")
    after: list[str] = []
    for d in fc.book.derivations.values():
        if d.kind != "metric_anomaly" or not d.result.get("flagged") or d.parameters.get("asset") != asset:
            continue
        taken = [(i, fc.book.items[i].event_time) for i in d.inputs[:-1] if i in fc.book.items]
        after = [i for i, at in taken if at and change.event_time and at > change.event_time]
        if len(after) < SETTLED:
            return []
    return after


def code_changes(fc: FactContext) -> list[Evidence]:
    run, workload = fc.failing_run(), fc.workload()
    feeding = {
        n
        for n in upstream_of(fc.state, str(fc.state.locations.get("first_failing_component") or ""))
        if (h := fc.book.handle_by_name(n)) and h.resource_type == "service"
    }
    found = []
    for change in deployments_before_failure(fc, {"code"}):
        target = str(change.values.get("target") or "")
        if target in feeding or normal_after(fc, change):
            continue
        ran = run is not None and same_revision(change.values.get("revision"), run.revision)
        if target not in workload and (is_other_work(fc, change) or is_other_service(fc, change)):
            continue
        commit_only = str(change.values.get("kind") or "").lower() == "commit" and not ran
        if ran or (target in workload and not commit_only and not (run and run.revision)):
            found.append(change)
    return found


@fact(
    "code_release_before_failure",
    "A code release reached the failing workload after the last healthy run.",
    (("deploy.get", "failing_pipeline"),),
)
def code_release_before_failure(fc: FactContext) -> FactResult:
    run, healthy = fc.failing_run(), fc.healthy_run()
    same = fc.other("reader_unchanged_between_runs")
    changes = code_changes(fc)
    if changes and same.holds is not True:
        ids = fc.book.ids(changes)
        ids += [e.evidence_id for e in (run, healthy) if e is not None and e.revision]
        detail = dict(changes[-1].values) | {"revision_unrecorded": run is None or not run.revision}
        return FactResult(True, ids, "a release reached the workload in the window", detail)
    if same.holds is False and run is not None and healthy is not None:
        return FactResult(
            True,
            [run.evidence_id, healthy.evidence_id],
            f"the healthy run used revision {healthy.revision} and the failing run {run.revision}",
            {"revision": run.revision, "previous_revision": healthy.revision},
        )
    if same.holds is True:
        return FactResult(False, same.evidence_ids, "both runs used the same code revision")
    if not any(e.source_type == "deployment_event" for e in fc.book.items.values()):
        return FactResult(None, note="no change records were read")
    return FactResult(False, note="no code release to the workload is recorded in the window")


@fact(
    "commit_before_failure",
    "A commit changed the code of the failing workload after the last healthy run; which revision ran is not recorded.",
    (("deploy.get", "failing_pipeline"),),
)
def commit_before_failure(fc: FactContext) -> FactResult:
    run = fc.failing_run()
    if fc.other("code_release_before_failure").holds is True:
        return FactResult(None, note="a release to the workload is recorded, which says more than a commit")
    commits = [
        c
        for c in deployments_before_failure(fc, {"code"})
        if str(c.values.get("kind") or "").lower() == "commit"
        and str(c.values.get("target") or "") in fc.workload()
    ]
    if not commits:
        return FactResult(False, note="no commit to the code of the workload is recorded in the window")
    if run is not None and run.revision:
        return FactResult(False, [run.evidence_id], "the run recorded its revision, which is not this commit")
    return FactResult(
        True, fc.book.ids(commits), "a commit is recorded in the window", dict(commits[-1].values)
    )


def code_changed(fc: FactContext) -> FactResult:
    release = fc.other("code_release_before_failure")
    return release if release.holds is True else fc.other("commit_before_failure")


def previous_revision(fc: FactContext) -> str | None:
    result = code_changed(fc)
    if result.holds is not True:
        return None
    run = fc.failing_run()
    before = result.detail.get("previous_revision") or ((h := fc.healthy_run()) and h.revision)
    return None if not before or (run and same_revision(str(before), run.revision)) else str(before)


@dataclass(frozen=True)
class Hunk:
    was: tuple[int, int]
    now: tuple[int, int]

    @property
    def span(self) -> tuple[int, int]:
        low, high = self.now
        return (low + 1, high) if high > low else (low, low + 1)


@dataclass(frozen=True)
class CodeChange:
    failing: Evidence
    earlier: Evidence
    before: list[str]
    after: list[str]
    first_line: int

    def hunks(self) -> list[Hunk]:
        matcher = SequenceMatcher(None, self.before, self.after, autojunk=False)
        return [Hunk((i1, i2), (j1, j2)) for op, i1, i2, j1, j2 in matcher.get_opcodes() if op != "equal"]

    def text(self, hunk: Hunk) -> set[str]:
        lines = [*self.before[slice(*hunk.was)], *self.after[slice(*hunk.now)]]
        return {" ".join(line.split()) for line in lines if line.strip()}

    def new_or_gone(self) -> set[str]:
        was, now = ("\n".join(lines) for lines in (self.before, self.after))
        sql = str(self.failing.values.get("path") or "").lower().endswith(SQL)
        calls = {m.lower() for m in re.findall(r"([A-Za-z_]\w*)\s*\(", f"{was}\n{now}")} if sql else set()
        return (words_in(was) ^ words_in(now)) - calls - (SQL_WORDS if sql else set())

    def together(self, a: Hunk, b: Hunk) -> bool:
        if self.text(a) & self.text(b):
            return True
        shared = words_in("\n".join(self.text(a))) & words_in("\n".join(self.text(b)))
        return bool(shared & self.new_or_gone())

    def edit_around(self, chosen: list[Hunk]) -> list[Hunk]:
        every, kept = self.hunks(), list(chosen)
        while more := [h for h in every if h not in kept and any(self.together(h, k) for k in kept)]:
            kept += more
        return sorted(kept, key=lambda h: h.now)

    def undone(self, chosen: list[Hunk]) -> list[str]:
        lines = list(self.after)
        for hunk in sorted(chosen, key=lambda h: h.now, reverse=True):
            lines[slice(*hunk.now)] = self.before[slice(*hunk.was)]
        return lines

    def touches(self, line: int | None) -> bool:
        return line is not None and any(a <= line <= b for a, b in self.spans())

    def spans(self) -> list[tuple[int, int]]:
        return [hunk.span for hunk in self.hunks()]


def lines_of(code: Evidence) -> tuple[list[str], int]:
    numbered = sorted((int(k), str(v)) for k, v in code.values.get("lines", {}).items())
    return [text for _, text in numbered], numbered[0][0] if numbered else 1


def whole(code: Evidence) -> bool:
    numbers = sorted(int(k) for k in code.values.get("lines", {}))
    total = code.values.get("line_count")
    return numbers == list(range(1, len(numbers) + 1)) and (total is None or len(numbers) >= int(total))


def code_change(fc: FactContext) -> CodeChange | None:
    run, before = fc.failing_run(), previous_revision(fc)
    if run is None or before is None:
        return None
    files = fc.book.of_type("repo_file")
    ran_as = run.revision or code_changed(fc).detail.get("revision")
    pairs = [
        (new, old)
        for new in files
        for old in files
        if new.resource_handle == old.resource_handle
        and same_revision(new.revision, ran_as)
        and same_revision(old.revision, before)
        and whole(new)
        and whole(old)
    ]
    reader = fc.roles.get("reader_file")
    edited = [p for p in pairs if lines_of(p[0]) != lines_of(p[1])]
    if len({p[0].resource_handle for p in edited}) > 1:
        pairs = [p for p in edited if reader is not None and p[0].resource_handle == reader.handle]
    pairs = edited if len(edited) == 1 else pairs
    if not pairs:
        return None
    new, old = max(pairs, key=lambda p: len(p[0].values.get("lines", {})))
    return CodeChange(new, old, lines_of(old)[0], lines_of(new)[0], 1)


@fact(
    "failing_line_changed_in_release",
    "The release changed the code at the line the failure names.",
    (("repo.file_at_revision", "reader_file"),),
)
def failing_line_changed_in_release(fc: FactContext) -> FactResult:
    change = code_change(fc)
    if change is None:
        return FactResult(None, note="the code of both revisions was not read")
    ids = [change.failing.evidence_id, change.earlier.evidence_id]
    if change.before == change.after:
        return FactResult(False, ids, "the file is the same in both revisions")
    jobs = fc.failing_jobs()
    error = (jobs[0].values.get("error") if jobs else None) or {}
    named = (error.get("line") if isinstance(error, dict) else None) or fc.reading().line
    line = int(named) if named else None
    spans = change.spans()
    path = change.failing.values.get("path")
    if line is None:
        told = {n.lower() for n in fc.reading().names}
        hit = next((a for a, b in spans if told & words_in("\n".join(change.after[a - 1 : b]))), None)
        if hit is None:
            return FactResult(None, ids, "the failure names no line, so no edit of the release is tied to it")
        line = hit
    elif not change.touches(line):
        before = [b for _, b in spans if line and "query" in fc.reading().symptoms and 0 < line - b <= 2]
        if not before:
            return FactResult(False, ids, f"the release did not change line {line}")
        line = max(before)
    return FactResult(
        True,
        ids,
        f"line {line} differs between the two revisions",
        {"line": line, "path": path},
        f"Revision {change.failing.revision} changed {path} at line {line}.",
    )


ROWS = re.compile(r"(?i)(?:^|_)(?:row|record|event|order|line|item)s?(?:_(?:count|total))?$|^count$|^volume$")


@fact(
    "query_change_fits_anomaly",
    "The edit to the query makes it keep fewer or more rows, in the direction the output moved.",
    (("repo.file_at_revision", "reader_file"),),
)
def query_change_fits_anomaly(fc: FactContext) -> FactResult:
    origin = fc.state.locations.get("anomalous_asset")
    moved = [
        d
        for d in fc.book.derivations.values()
        if d.kind == "metric_anomaly" and d.result.get("flagged") and d.parameters.get("asset") == origin
    ]
    if not origin or not moved:
        return FactResult(False, note="no measure of an output departed from its history")
    change = code_change(fc)
    if change is None:
        return FactResult(None, note="the query before and after the change was not read")
    ids = [change.failing.evidence_id, change.earlier.evidence_id]
    before, after = "\n".join(change.before), "\n".join(change.after)
    path = change.failing.values.get("path")
    for d in reversed(moved):
        metric, direction = str(d.parameters.get("metric") or ""), str(d.result.get("direction"))
        cited = [d.derivation_id, *ids]
        if metric.startswith("null") and direction == "up":
            if more := rowchange.null_effects(before, after):
                said = f"The edit to {path} lets more nulls through: {more[0]}. {sentence_of(d)}"
                return FactResult(True, cited, more[0], {"what": more[0]}, said)
            continue
        if not ROWS.search(metric):
            continue
        effects = rowchange.effects(before, after)
        if effects is None:
            return FactResult(None, ids, "the two versions of the query could not be read as SQL")
        fitting = [e for e in effects if e.direction == direction]
        if fitting:
            less = "fewer" if direction == "down" else "more"
            said = f"The edit to {path} makes it keep {less} rows: {fitting[0].what}. {sentence_of(d)}"
            return FactResult(True, cited, fitting[0].what, {"what": fitting[0].what}, said)
        if effects:
            return FactResult(False, ids, f"the edit would move the rows the other way: {effects[0].what}")
    return FactResult(None, ids, "the edit has no known effect on what is abnormal")


def sentence_of(d: Derivation) -> str:
    text = anomaly_text(d)
    return f"{text[:1].upper()}{text[1:]}."


NULLABLE = {"nullable", "null", "optional", "yes", "true"}


def field_states(snapshot: Evidence) -> dict[str, tuple[str | None, bool | None]]:
    states: dict[str, tuple[str | None, bool | None]] = {}
    for column in snapshot.values.get("columns", []):
        mode = column.get("mode")
        nullable = column.get("nullable")
        if nullable is None and mode:
            nullable = str(mode).lower() in NULLABLE
        kind = column.get("type")
        states[str(column["name"])] = (str(kind) if kind else None, nullable)
    return states


def changed_fields(fc: FactContext) -> tuple[dict[str, tuple[str, str]], list[str], list[str]] | None:
    pair = schema_pair(fc)
    if pair is None:
        return None
    old, new = field_states(pair[0]), field_states(pair[1])
    types: dict[str, tuple[str, str]] = {}
    for name in sorted(set(old) & set(new)):
        before, after = old[name][0], new[name][0]
        if before and after and before.lower() != after.lower():
            types[name] = (before, after)
    optional = sorted(n for n in set(old) & set(new) if old[n][1] is False and new[n][1] is True)
    return types, optional, [pair[0].evidence_id, pair[1].evidence_id]


@fact(
    "schema_field_type_changed",
    "A field of the input has a different data type at the failure than at the healthy run.",
    (("warehouse.schema.get", "input_table"),),
)
def schema_field_type_changed(fc: FactContext) -> FactResult:
    found = changed_fields(fc)
    if found is None:
        return FactResult(None, note="schema snapshots for both runs are not available")
    types, _, ids = found
    listed = ", ".join(f"{n} from {a} to {b}" for n, (a, b) in types.items())
    return FactResult(
        bool(types),
        ids,
        f"type changes: {listed or 'none'}",
        {"fields": {n: list(t) for n, t in types.items()}},
        f"{fc.input_name()} changed the type of {listed}." if types else "",
    )


@fact(
    "schema_field_became_optional",
    "A field of the input that was required at the healthy run allows nulls at the failure.",
    (("warehouse.schema.get", "input_table"),),
)
def schema_field_became_optional(fc: FactContext) -> FactResult:
    found = changed_fields(fc)
    if found is None:
        return FactResult(None, note="schema snapshots for both runs are not available")
    _, optional, ids = found
    return FactResult(
        bool(optional),
        ids,
        f"now optional: {', '.join(optional) or 'none'}",
        {"fields": optional},
        f"{fc.input_name()} no longer requires {', '.join(optional)}." if optional else "",
    )


def words_in(text: str) -> set[str]:
    return {w.lower() for w in re.findall(r"[A-Za-z_][A-Za-z0-9_]*", text)}


@fact(
    "failure_involves_changed_field",
    "The failing error, or the code line it names, uses the field that changed.",
    (("repo.file_at_revision", "reader_file"), ("warehouse.job.get", "failing_job")),
)
def failure_involves_changed_field(fc: FactContext) -> FactResult:
    found = changed_fields(fc)
    text = fc.error_text()
    if found is None or not text:
        return FactResult(None, note="no schema comparison or no error text")
    types, optional, _ = found
    changed = {n.lower(): n for n in [*types, *optional]}
    if not changed:
        return FactResult(False, note="no field changed its type or became optional")
    run_ids = [e.evidence_id for e, _ in fc.error_sources()]
    if hit := sorted(changed[w] for w in words_in(text) & set(changed)):
        return FactResult(True, run_ids, f"the error names {', '.join(hit)}", {"fields": hit})
    code, line = fc.reader_code(), fc.reading().line
    if code is None or line is None or str(line) not in code.values.get("lines", {}):
        return FactResult(None, note="the failing line of the reader was not read")
    source = str(code.values["lines"][str(line)])
    hit = sorted(changed[w] for w in words_in(source) & set(changed))
    path = code.values.get("path")
    return FactResult(
        bool(hit),
        [*run_ids, code.evidence_id],
        f"line {line} uses {', '.join(hit) or 'no changed field'}",
        {"fields": hit, "line": line, "text": source.strip()},
        f"Line {line} of {path} uses {', '.join(hit)}." if hit else "",
    )


@dataclass(frozen=True)
class Candidate:
    record: Evidence
    reason: str
    doubt: str
    direct: bool = False
    outlived: bool = False


def is_other_work(fc: FactContext, change: Evidence) -> bool:
    handle = fc.book.handle_by_name(str(change.values.get("target") or ""))
    return handle is not None and handle.resource_type in {
        "pipeline",
        "task",
        "table",
        "dashboard",
        "extract",
    }


def is_other_service(fc: FactContext, change: Evidence) -> bool:
    handle = fc.book.handle_by_name(str(change.values.get("target") or ""))
    return handle is not None and handle.resource_type == "service"


def governs(fc: FactContext, change: Evidence, failed_at: datetime) -> str | None:
    signs, error = fc.reading().signs, fc.error_text()
    if change.values.get("setting"):
        match = match_config(change, signs, error, fc.workload(), failed_at)
        if match.state("mechanism") != "compatible" or match.state("time") == "contradicted":
            return None
        return next(d.reason for d in match.dimensions if d.name == "mechanism")
    if change_kind(change.values) in {"runtime", "dependency"} and "trace" in signs:
        return "a library or runtime was replaced and the failure is an exception in code"
    return None


def anomaly_changes(fc: FactContext) -> list[Candidate]:
    asset, seen = fc.state.locations.get("anomalous_asset"), fc.state.locations.get("first_failing_time")
    if fc.failing_run() is not None or not seen:
        return []
    asset, at = str(asset or fc.state.locations.get("first_failing_component")), parse_ts(str(seen))
    flagged = [d.parameters for d in fc.book.derivations.values() if d.result.get("flagged")]
    columns = {str(p.get("column") or "").lower() for p in flagged if p.get("asset") == asset} - {""}
    feeding, found = set(upstream_of(fc.state, asset)), []
    for change in fc.book.of_type("deployment_event"):
        if change.event_time is None or not at - timedelta(hours=24) <= change.event_time <= at:
            continue
        if attribution.elsewhere(fc, change):
            continue
        target = str(change.values.get("target") or "")
        said = " ".join(str(change.values.get(k) or "") for k in ("summary", "setting", "files"))
        named = sorted(columns & words_in(said))
        if target not in feeding and target != asset and not named:
            continue
        reasons = [f"{target} feeds {asset}"] if target in feeding else []
        reasons += [f"its record names {', '.join(named)}"] if named else []
        reason = " and ".join(reasons) or f"it was made to {asset}"
        doubt = "the records do not show the values the source sent before and after it"
        found.append((bool(named), Candidate(change, reason, doubt, target in feeding)))
    found.sort(key=lambda item: (item[0], item[1].record.event_time))
    return [c for _, c in found][-3:]


ARRIVED = {"shape", "type", "value", "null"}
FIELD_SAID = re.compile(r"(?i)\b(?:field|column)s?\W{1,3}([a-z_]\w*)")


def sender(fc: FactContext, change: Evidence, since: datetime, failed_at: datetime) -> Candidate | None:
    values, at = change.values, change.event_time
    if not ARRIVED & fc.reading().symptoms or change_kind(values) not in {"code", "producer"} or at is None:
        return None
    if not since <= at <= failed_at or in_reach(fc, change) or is_other_work(fc, change):
        return None
    if attribution.excluded_release(fc, change):
        return None
    fields = {n.lower() for n in [*fc.reading().names, *FIELD_SAID.findall(fc.error_text())]}
    told = {w.removesuffix("s") for w in words_in(str(values.get("summary") or ""))}
    named = sorted(n for n in fields if n.removesuffix("s") in told)
    reason = "the error is about what arrived, and this service was released after the last good run"
    if named:
        reason += f"; its record speaks of {', '.join(named)}"
    doubt = f"no record shows that {values.get('target')} feeds the failing work"
    return Candidate(change, reason, doubt, False)


def candidate_changes(fc: FactContext, kinds: set[str] = GOVERNING) -> list[Candidate]:
    run, healthy = fc.failing_run(), fc.healthy_run()
    if run is None or run.event_time is None:
        return anomaly_changes(fc)
    since = healthy.event_time if healthy is not None and healthy.event_time else run.event_time
    dated = {
        (e.values.get("setting"), str(e.values.get("new_value")))
        for e in fc.book.of_type("deployment_event")
        if e.event_time is not None and e.values.get("setting")
    }
    found: list[tuple[bool, Candidate]] = []
    for change in fc.book.of_type("deployment_event"):
        sent = sender(fc, change, since, run.event_time)
        if sent is not None:
            found.append((False, sent))
        if change_kind(change.values) not in kinds or attribution.elsewhere(fc, change):
            continue
        at = change.event_time
        if at is None and (change.values.get("setting"), str(change.values.get("new_value"))) in dated:
            continue
        if at is not None and not since - LOOKBACK <= at <= run.event_time:
            continue
        near = in_reach(fc, change)
        if not near and is_other_work(fc, change):
            continue
        earlier = healthy is not None and at is not None and at < since
        if at is not None and not earlier and near:
            continue
        reason = governs(fc, change, run.event_time)
        if reason is None:
            continue
        doubts = ["no record says when the setting changed"] if at is None else []
        if earlier and healthy is not None:
            doubts.append(f"run {healthy.values.get('run_id')} succeeded after it")
        if not near:
            doubts.append(f"no record shows that the failing work uses {change.values.get('target')}")
        found.append((near, Candidate(change, reason, " and ".join(doubts), near, earlier)))
    found.sort(
        key=lambda item: (item[0], item[1].record.event_time is not None, item[1].record.event_time or since)
    )
    return [c for _, c in found][-3:]


@fact(
    "changed_setting_governs_error",
    "The failure reports exactly what the changed setting governs.",
    (("deploy.get", "failing_pipeline"),),
)
def changed_setting_governs_error(fc: FactContext) -> FactResult:
    result = fc.other("config_change_before_failure")
    if result.holds is not True:
        return FactResult(None if result.holds is None else False, note=result.note)
    reasons = [
        d["reason"]
        for m in result.detail["matches"]
        if m["supports"]
        for name, d in m["dimensions"].items()
        if name == "mechanism" and d["state"] == "compatible"
    ]
    reported = [e.evidence_id for e, _ in fc.error_sources()]
    if not reasons or not reported:
        why = (
            "no recorded mechanism connects the setting to the error"
            if fc.reading().signs
            else "the error text carries no recognised symptom"
        )
        return FactResult(None, note=why)
    reason = reasons[-1]
    return FactResult(True, reported, reason, says=f"The error matches the changed setting: {reason}.")


def in_effect(fc: FactContext, change: Evidence) -> bool:
    new, old = change.values.get("new_value"), change.values.get("previous_value")
    text = fc.error_text().lower()
    if new is None or len(str(new)) < 2 or new == old:
        return False
    return bool(re.search(rf"(?<![\w.]){re.escape(str(new).lower())}(?!\w|\.\d)", text))


def initiating_detail(values: dict[str, Any]) -> str:
    files = values.get("files") or []
    return f", changing {', '.join(str(f) for f in files[:3])}" if files else ""

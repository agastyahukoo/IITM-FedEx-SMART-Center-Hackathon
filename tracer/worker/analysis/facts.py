import re
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

import sqlglot
from sqlglot import exp

from tracer.common.levels import ERROR_LEVELS
from tracer.common.settings import AnomalyConfig
from tracer.common.timeutil import iso, parse_ts
from tracer.domain.base import Verdict
from tracer.domain.cases import HandleView
from tracer.domain.evidence import Derivation, Evidence
from tracer.domain.reasoning import Hypothesis, HypothesisStatus
from tracer.worker.analysis.calls import (
    BatchCalls,
    batches_of,
    belongs,
    calls_in,
    described,
    exact,
    plural,
    select_calls,
)
from tracer.worker.analysis.errors import ErrorReading, exhausted, quote_error, read_error
from tracer.worker.analysis.match import (
    ChangeMatch,
    Dimension,
    denied_verb,
    match_config,
    match_entitlement,
    match_incident,
    runtime_identity,
    withdrawn,
)
from tracer.worker.analysis.resources import Ref, parse
from tracer.worker.analysis.rewrite import SQL
from tracer.worker.analysis.runs import JobLink, attempts_for, failing_record, job_links, moment, state_of
from tracer.worker.book import EvidenceBook
from tracer.worker.state import WorkflowState

LOG_MARGIN = timedelta(minutes=5)
LATE_EFFECT = timedelta(hours=1)


KIND_WORDS = {
    "config": {"config", "configuration", "setting", "parameter", "env", "environment", "variable", "flag"},
    "infrastructure": {
        "infrastructure",
        "infra",
        "terraform",
        "network",
        "firewall",
        "cluster",
        "resource",
        "scaling",
    },
    "identity": {"identity", "iam", "permission", "permissions", "access", "entitlement", "role", "binding"},
    "dependency": {"dependency", "library", "package", "requirements"},
    "runtime": {"runtime", "image", "framework", "base"},
    "code": {
        "code",
        "commit",
        "release",
        "deploy",
        "deployment",
        "application",
        "app",
        "merge",
        "rollout",
        "dag",
        "job",
        "pipeline",
        "model",
        "query",
        "sql",
        "hotfix",
        "rollback",
    },
    "producer": {"producer", "source", "schema", "upstream", "publisher"},
}


def change_kind(values: dict[str, Any]) -> str:
    raw = str(values.get("kind") or "").strip().lower()
    if raw in KIND_WORDS:
        return raw
    words = set(re.split(r"[^a-z]+", raw)) - {""}
    for kind, known in KIND_WORDS.items():
        if words & known:
            return kind
    if values.get("permission"):
        return "identity"
    if values.get("setting"):
        return "config"
    if values.get("files") or values.get("repo"):
        return "code"
    return raw or "unknown"


def upstream_of(state: WorkflowState, name: str, depth: int = 4) -> list[str]:
    found: list[str] = []
    frontier = [name]
    for _ in range(depth):
        frontier = [
            p
            for n in frontier
            for p in sorted(
                {e["from"] for e in state.edges if e["to"] == n and e["verification"] == "verified"}
            )
            if p not in found and p != name
        ]
        found.extend(dict.fromkeys(frontier))
        if not frontier:
            break
    return found


@dataclass
class FactResult:
    holds: bool | None
    evidence_ids: list[str] = field(default_factory=list)
    note: str = ""
    detail: dict[str, Any] = field(default_factory=dict)
    says: str = ""


@dataclass
class FactContext:
    book: EvidenceBook
    state: WorkflowState
    roles: dict[str, HandleView]
    results: dict[str, FactResult] = field(default_factory=dict)
    patch_limit: int = 10
    anomaly: AnomalyConfig | None = None
    chosen_calls: BatchCalls | None = None
    read_errors: tuple[object, list[tuple[Evidence, str]]] | None = None
    found_run: tuple[object, Evidence | None] | None = None

    def target_batch(self) -> datetime | None:
        return self.state.target_batch

    def failing_run(self) -> Evidence | None:
        name = self.state.locations.get("first_failing_component")
        batch = self.state.target_batch
        if not name or batch is None:
            return None
        disputed = self.state.locations.get("disputed_failure")
        known = (len(self.book.items), name, batch, disputed)
        if self.found_run is None or self.found_run[0] != known:
            self.found_run = known, failing_record(self.book, str(name), batch, disputed)
        return self.found_run[1]

    def service_failure(self) -> Evidence | None:
        name, at = (self.state.locations.get(k) for k in ("first_failing_component", "first_failing_time"))
        handle = self.book.handle_by_name(str(name)) if name else None
        if handle is None or handle.resource_type != "service" or not at or self.failing_run() is not None:
            return None
        seen = parse_ts(str(at))
        errors = [
            e
            for e in self.book.of_type("service_log")
            if e.values.get("service") == name
            and e.event_time is not None
            and seen - timedelta(hours=6) <= e.event_time <= seen + LOG_MARGIN
            and (
                str(e.values.get("severity") or "").upper() in ERROR_LEVELS
                or int(e.values.get("status") or 0) >= 400
            )
        ]
        return min(errors, key=lambda e: (e.event_time or seen, e.evidence_id)) if errors else None

    def failed_by(self) -> datetime | None:
        run = self.failing_run()
        if run is None:
            return None
        return moment(run, "ended_at") or run.event_time

    def settled_by(self) -> datetime | None:
        if self.state.verdict is Verdict.recovered:
            tried = attempts_for(
                self.book, self.state.locations.get("first_failing_component"), self.target_batch()
            )
            if tried and tried[-1].state == "success":
                return moment(tried[-1].record, "ended_at") or tried[-1].began
        return self.failed_by()

    def linked_service(self, service: str) -> bool:
        component = self.state.locations.get("first_failing_component")
        if not service or not component:
            return True
        near = {
            *self.workload(),
            str(self.state.alerting_asset),
            *(h.display_name for h in self.roles.values()),
        }
        frontier = [str(component), *near]
        while frontier:
            name = frontier.pop()
            for edge in self.state.edges:
                if edge["to"] == name and edge["from"] not in near:
                    near.add(edge["from"])
                    frontier.append(edge["from"])
        return service in near or named_in(service, self.error_text())

    def calls(self) -> BatchCalls:
        if self.chosen_calls is None:
            self.chosen_calls = BatchCalls()
            target = self.target_batch()
            batches = batches_of(self.book, target) if target and self.failing_run() is not None else None
            logs = [e for e in self.book.of_type("service_log") if e.values.get("status") is not None]
            self.chosen_calls = select_calls(logs, batches, self.settled_by(), self.linked_service)
        return self.chosen_calls

    def failure(self) -> Evidence | None:
        return self.failing_run() or self.service_failure()

    def healthy_run(self) -> Evidence | None:
        ident = self.state.comparison.get("healthy_evidence")
        return self.book.items.get(ident) if ident else None

    def error_sources(self) -> list[tuple[Evidence, str]]:
        known = (
            len(self.book.items),
            self.state.locations.get("first_failing_component"),
            self.target_batch(),
        )
        if self.read_errors is None or self.read_errors[0] != known:
            self.read_errors = known, self.find_errors()
        return self.read_errors[1]

    def find_errors(self) -> list[tuple[Evidence, str]]:
        run = self.failing_run()
        links = self.warehouse_links()
        disputed_messages = {
            str(error.get("message") if isinstance(error, dict) else error).strip().casefold()
            for link in links
            if link.status != "compatible" and (error := link.job.values.get("error"))
        }
        message = str(run.values.get("error") or "") if run else ""
        copied = any(fragment and fragment in message.strip().casefold() for fragment in disputed_messages)
        found = [(run, message)] if run and message and not copied else []
        for job in self.failing_jobs():
            error = job.values.get("error")
            job_message = error.get("message") if isinstance(error, dict) else error
            if job_message:
                found.append((job, str(job_message)))
        if any(read_error(text).familiar for _, text in found):
            return found

        return found + self.logged_errors()

    def logged_errors(self) -> list[tuple[Evidence, str]]:
        run = self.failure()
        if run is None or run.event_time is None:
            return []
        ended = run.values.get("ended_at")
        until = (parse_ts(str(ended)) if ended else run.event_time + timedelta(hours=6)) + LOG_MARGIN
        target = self.target_batch()
        batches = batches_of(self.book, target) if target and run.source_type == "task_run" else None
        found = []
        for entry in self.book.of_type("service_log"):
            if entry.values.get("service") not in self.workload() or entry.event_time is None:
                continue
            level = str(entry.values.get("severity") or "").upper()
            if level not in ERROR_LEVELS and int(entry.values.get("status") or 0) < 400:
                continue
            last = parse_ts(str(entry.values.get("last_time") or entry.event_time.isoformat()))
            if last < run.event_time - LOG_MARGIN or entry.event_time > until:
                continue
            if batches is not None and all(belongs(c, batches) == "other" for c in calls_in(entry)):
                continue
            said = entry.values.get("examples") or [
                entry.values.get("message") or entry.values.get("template")
            ]
            if said[-1]:
                found.append((entry, str(said[-1])))
        return found

    def error_text(self) -> str:
        return " | ".join(text for _, text in self.error_sources())

    def cite(self, category: str) -> tuple[list[str], dict[str, Any]]:
        run = self.failing_run()
        holders = [e for e, text in self.error_sources() if category in read_error(text).categories]
        if not holders:
            return ([run.evidence_id] if run else []), {}
        ids = [e.evidence_id for e in holders]
        provenance: dict[str, Any] = {"error_in": ids}
        if run is not None and run.evidence_id not in ids:
            ids.append(run.evidence_id)
            provenance["linked_by"] = (
                f"the log of {run.values.get('task')} during the failing run"
                if any(e.source_type == "service_log" for e in holders)
                else f"warehouse_job_id {run.values.get('warehouse_job_id')} on the failing run"
            )
        return ids, provenance

    def reading(self) -> ErrorReading:
        return read_error(self.error_text())

    def workload(self) -> set[str]:
        names = {str(v) for v in [self.state.locations.get("first_failing_component")] if v}
        if (run := self.failing_run()) is not None:
            names |= {str(run.values[k]) for k in ("pipeline", "task") if run.values.get(k)}
        return names

    def cite_symptom(self, symptom: str) -> tuple[list[str], dict[str, Any]]:
        run = self.failing_run()
        holders = [e for e, text in self.error_sources() if symptom in read_error(text).symptoms]
        if not holders:
            return ([run.evidence_id] if run else []), {}
        ids = [e.evidence_id for e in holders]
        if run is not None and run.evidence_id not in ids:
            ids.append(run.evidence_id)
        return ids, {"error_in": [e.evidence_id for e in holders]}

    def quote(self) -> str:
        texts = [text for _, text in self.error_sources()]
        texts.sort(key=lambda t: (len(read_error(t).signs), len(quote_error(t))))
        return quote_error(texts[-1]) if texts else ""

    def reader_code(self) -> Evidence | None:
        files, failing = self.book.of_type("repo_file"), self.failing_run()
        handle = self.roles.get("reader_file")
        files = [f for f in files if handle is None or f.resource_handle == handle.handle] or files
        ran = [
            f for f in files if failing is not None and failing.revision and f.revision == failing.revision
        ]

        line = self.failure_line()
        return max(
            ran or files,
            key=lambda f: (line in f.values.get("lines", {}), len(f.values.get("lines", {})), f.origin_key),
            default=None,
        )

    def failure_line(self) -> str | None:
        for job in self.failing_jobs():
            error = job.values.get("error")
            if isinstance(error, dict) and error.get("line"):
                return str(error["line"])
        found = self.reading().line
        return str(found) if found else None

    def warehouse_links(self) -> list[JobLink]:
        name = self.input_name()
        return job_links(self.book, self.failing_run(), {name} if name else None)

    def failing_jobs(self) -> list[Evidence]:
        return [link.job for link in self.warehouse_links() if link.status == "compatible"]

    def input_name(self) -> str | None:
        handle = self.roles.get("input_table")
        return handle.display_name if handle else None

    def other(self, fact_id: str) -> FactResult:
        if fact_id not in self.results:
            self.results[fact_id] = FACTS[fact_id].compute(self)
        return self.results[fact_id]


@dataclass(frozen=True)
class FactSpec:
    fact_id: str
    description: str
    needs: tuple[tuple[str, str], ...]
    compute: Callable[[FactContext], FactResult]


FACTS: dict[str, FactSpec] = {}
LOCATION_FACTS = frozenset(
    {
        "task_failed_for_batch",
        "failure_after_successful_upstream",
        "publish_skipped_by_upstream_failure",
        "batch_still_failing",
    }
)

CONTEXT_FACTS = LOCATION_FACTS | {
    "input_complete",
    "input_schema_unchanged",
    "reader_unchanged_between_runs",
    "target_at_deployed_revision",
}

CHANGE_FACTS = (
    "producer_change_before_failure",
    "identity_changed_before_failure",
    "config_change_before_failure",
    "runtime_or_dependency_changed",
    "code_release_before_failure",
    "commit_before_failure",
    "upstream_schedule_changed",
    "run_stopped_by_change",
)

TOLD_BY_FAILURE = frozenset(
    {
        "changed_setting_governs_error",
        "connection_failure_error",
        "dependency_rejected_request",
        "failure_involves_changed_field",
        "failure_names_field_absent_from_input",
        "failure_references_name_present_in_input",
        "failure_references_removed_field",
        "permission_denied_error",
        "program_error",
        "resource_limit_error",
        "unknown_field_error",
    }
)

FORM_FACTS = frozenset({"stack_trace_in_error"})

ABSENCE_FACTS = frozenset({"input_batch_absent"})
SECOND_HAND_FACTS = frozenset(
    {"throttling_error", "dependency_unavailable_error", "delivery_unanswered_error", "worker_lost_error"}
)


def own_observations(hypothesis: Hypothesis, facts: dict[str, FactResult]) -> list[str]:
    aside = {*CONTEXT_FACTS, *CHANGE_FACTS, *FORM_FACTS}
    return [
        f
        for f in (*hypothesis.expected_observations, *hypothesis.corroborating_observations)
        if f not in aside and (r := facts.get(f)) is not None and r.holds is True
    ]


def fact(
    fact_id: str, description: str, needs: tuple[tuple[str, str], ...] = ()
) -> Callable[[Callable[[FactContext], FactResult]], Callable[[FactContext], FactResult]]:
    def register(fn: Callable[[FactContext], FactResult]) -> Callable[[FactContext], FactResult]:
        FACTS[fact_id] = FactSpec(fact_id, description, needs, fn)
        return fn

    return register


NAME = r"[A-Za-z_][A-Za-z0-9_]*"
CODE_TOKEN = re.compile(
    r"""(?P<text>'(?:\\.|[^'\\])*'|"(?:\\.|[^"\\])*")|(?P<note>/\*.*?(?:\*/|$)|(?://|#|--).*)"""
)
QUERY_WORD = re.compile(r"(?i)\b(?:select|from|where|join|group by|order by|insert|merge|update)\b")


def sql_refs(line: str) -> tuple[set[str], set[str]]:
    cleaned = line.strip().rstrip(",")
    try:
        parsed = sqlglot.parse_one(f"select {cleaned}", read="bigquery")
        columns = {c.name for c in parsed.find_all(exp.Column)}
        aliases = {a.alias for a in parsed.find_all(exp.Alias)}
        return columns, aliases
    except sqlglot.errors.SqlglotError:
        return set(re.findall(NAME, CODE_TOKEN.sub(" ", cleaned))), set()


def code_refs(line: str) -> set[str]:
    found: set[str] = set()

    def text(match: re.Match[str]) -> str:
        inner = (match.group("text") or "")[1:-1]
        if re.fullmatch(NAME, inner) or QUERY_WORD.search(inner):
            found.update(re.findall(NAME, inner))
        return " "

    return found | set(re.findall(NAME, CODE_TOKEN.sub(text, line)))


def column_refs(line: str, path: str = "") -> tuple[set[str], set[str]]:
    if not path or path.lower().endswith(SQL):
        return sql_refs(line)
    return code_refs(line), set()


def snapshots_for(fc: FactContext) -> list[Evidence]:
    name = fc.input_name()
    return [e for e in fc.book.of_type("schema_snapshot") if name and fc.book.name_of(e) == name]


def in_force_since(fc: FactContext, snapshot: Evidence) -> tuple[datetime | None, list[str]]:
    end = fc.failed_by()
    if snapshot.event_time is None or end is None:
        return None, []
    if snapshot.event_time <= end:
        return snapshot.event_time, []
    manifest, version = manifest_for_batch(fc), snapshot.values.get("version")
    if manifest is not None and version and manifest.values.get("producer_revision") == version:
        sealed = manifest.event_time
        return (sealed if sealed and sealed <= end else end), [manifest.evidence_id]
    columns = {c.get("name") for c in snapshot.values.get("columns") or []}
    for contract in fc.book.of_type("data_contract"):
        fields = [f for f in contract.values.get("fields") or [] if f.get("replaces")]
        effective = contract.event_time
        same_table = fc.book.name_of(contract) == fc.book.name_of(snapshot)
        shown = all(f.get("name") in columns and f["replaces"] not in columns for f in fields)
        if fields and same_table and shown and effective and effective <= end:
            return effective, [contract.evidence_id]
    return None, []


def undated_snapshots(fc: FactContext) -> list[Evidence]:
    end = fc.failed_by()
    late = [s for s in snapshots_for(fc) if end and s.event_time and s.event_time > end]
    return [s for s in late if in_force_since(fc, s)[0] is None]


def schema_pair(fc: FactContext) -> tuple[Evidence, Evidence] | None:
    snapshots = snapshots_for(fc)
    healthy, failing = fc.healthy_run(), fc.failing_run()
    if len(snapshots) < 2 or failing is None or failing.event_time is None:
        return None
    before_failure = [s for s in snapshots if in_force_since(fc, s)[0] is not None]
    if not before_failure:
        return None
    newest = before_failure[-1]
    reference_time = healthy.event_time if healthy and healthy.event_time else None
    older = [
        s
        for s in snapshots
        if s.event_time
        and s is not newest
        and (reference_time is None or s.event_time <= reference_time + timedelta(minutes=5))
    ]
    return (older[-1], newest) if older else None


def removed_fields(fc: FactContext) -> tuple[set[str], set[str], list[str]]:
    pair = schema_pair(fc)
    if pair is None:
        return set(), set(), []
    old = {c["name"] for c in pair[0].values.get("columns", [])}
    new = {c["name"] for c in pair[1].values.get("columns", [])}
    return old - new, new - old, pair_ids(fc, pair)


def pair_ids(fc: FactContext, pair: tuple[Evidence, Evidence]) -> list[str]:
    return list(dict.fromkeys([pair[0].evidence_id, pair[1].evidence_id, *in_force_since(fc, pair[1])[1]]))


def manifest_candidates(fc: FactContext) -> list[Evidence]:
    name, batch = fc.input_name(), fc.state.target_batch
    found = [
        e
        for e in fc.book.of_type("batch_manifest")
        if name and fc.book.name_of(e) == name and batch and parse_ts(e.values["batch"]) == batch
    ]
    return resolve_manifests(found)


def resolve_manifests(records: list[Evidence]) -> list[Evidence]:
    from tracer.worker.analysis.runs import authoritative

    if not records:
        return []
    rows, _ = authoritative(
        records, lambda r: {**r.values, "record_id": r.values.get("record_id") or r.values.get("manifest_id")}
    )
    latest = max((r.event_time for r in rows if r.event_time), default=None)
    return [r for r in rows if r.event_time == latest]


def manifest_for_batch(fc: FactContext) -> Evidence | None:
    rows = manifest_candidates(fc)
    if not rows:
        return None
    if len(rows) == 1:
        return rows[0]
    shared = {
        k: v for k, v in rows[0].values.items() if all(k in r.values and r.values[k] == v for r in rows)
    }
    first = min(rows, key=lambda r: r.origin_key)
    return first.model_copy(update={"values": shared, "revision": shared.get("producer_revision")})


def in_reach(fc: FactContext, change: Evidence) -> bool:
    target = str(change.values.get("target") or "")
    if not target or change_kind(change.values) == "identity":
        return True
    if (run := fc.failing_run()) is not None and facts_changes.same_revision(change.revision, run.revision):
        return True
    failing = str(fc.state.locations.get("first_failing_component") or "")
    names = fc.workload() | {h.display_name for h in fc.roles.values()} | set(upstream_of(fc.state, failing))
    text = fc.error_text().lower()
    if withdrawn(change, text):
        return True
    return target in names or bool(re.search(rf"(?<![\w-]){re.escape(target.lower())}(?![\w-])", text))


def deployments_before_failure(fc: FactContext, kinds: set[str]) -> list[Evidence]:
    failing, healthy = fc.failure(), fc.healthy_run()
    if failing is None or failing.event_time is None:
        return []
    floor = healthy.event_time if healthy is not None else None
    return [
        e
        for e in fc.book.of_type("deployment_event")
        if change_kind(e.values) in kinds
        and in_reach(fc, e)
        and e.event_time is not None
        and e.event_time <= failing.event_time
        and (floor is None or e.event_time >= floor)
        and not attribution.elsewhere(fc, e)
    ]


@fact(
    "task_failed_for_batch",
    "The first failing component has a failed run for the affected batch, or is a service that logged errors.",
)
def task_failed_for_batch(fc: FactContext) -> FactResult:
    run = fc.failing_run()
    if run is None and (errors := fc.service_failure()) is not None:
        return FactResult(True, [errors.evidence_id], "the service logged errors before the alert")
    if run is None:
        return FactResult(None, note="no run record for the failing component")
    return FactResult(
        run.values.get("status") == "failed", [run.evidence_id], f"status {run.values.get('status')}"
    )


@fact(
    "input_missing_or_incomplete",
    "The input batch manifest shows missing partitions or a failed count check.",
    (("data.profile.get", "input_table"),),
)
def input_missing_or_incomplete(fc: FactContext) -> FactResult:
    manifest = manifest_for_batch(fc)
    if manifest is None:
        return FactResult(None, note="no batch manifest for the input")
    v = manifest.values
    arrived, due, check = v.get("partitions_arrived"), v.get("partitions_expected"), v.get("count_check")
    counted = arrived is not None and due is not None
    if not counted and check is None:
        return FactResult(
            None, [manifest.evidence_id], "the manifest records neither partitions nor a count check"
        )
    said = [f"{arrived} of {due} partitions arrived"] if counted else []
    said += [f"its count check is {check}"] if check is not None else []
    incomplete = (arrived is not None and due is not None and arrived < due) or check == "failed"
    return FactResult(
        incomplete,
        [manifest.evidence_id],
        ", ".join(said),
        says=f"The input batch of {fc.input_name()} was incomplete: {' and '.join(said)}."
        if incomplete
        else "",
    )


@fact(
    "input_complete",
    "The input batch was sealed complete and passed its count check.",
    (("data.profile.get", "input_table"),),
)
def input_complete(fc: FactContext) -> FactResult:
    result = fc.other("input_missing_or_incomplete")
    return FactResult(None if result.holds is None else not result.holds, result.evidence_ids, result.note)


@fact(
    "publish_skipped_by_upstream_failure",
    "A dependent task was skipped because the failing component failed.",
)
def publish_skipped_by_upstream_failure(fc: FactContext) -> FactResult:
    name = fc.state.locations.get("first_failing_component")
    skipped = [
        e
        for e in fc.book.of_type("task_run")
        if name in (e.values.get("upstream_failed") or []) and e.values.get("status") == "skipped"
    ]
    if not name:
        return FactResult(None)
    return FactResult(
        bool(skipped),
        fc.book.ids(skipped),
        "dependent task skipped" if skipped else "no dependent task skipped",
    )


@fact(
    "failure_after_successful_upstream",
    "Every upstream task succeeded for the batch and the failing component then failed.",
)
def failure_after_successful_upstream(fc: FactContext) -> FactResult:
    name = fc.state.locations.get("first_failing_component")
    run = fc.failing_run()
    if not name or run is None:
        return FactResult(None)
    upstream = [e["from"] for e in fc.state.edges if e["to"] == name and e["verification"] == "verified"]
    tasks = [u for u in upstream if (h := fc.book.handle_by_name(u)) and h.resource_type == "task"]
    if not tasks:
        return FactResult(None, note="no verified upstream task")
    tried = [attempts_for(fc.book, task, fc.target_batch(), backfill=True) for task in tasks]
    done = [t[-1].record for t in tried if t and t[-1].state != "conflict"]
    if len(done) < len(tasks):
        return FactResult(None, note="upstream task status unknown")
    late = fc.other("upstream_finished_after_start")
    return FactResult(
        all(state_of(r) == "success" for r in done)
        and run.values.get("status") == "failed"
        and late.holds is not True,
        fc.book.ids(done) + [run.evidence_id],
        late.note if late.holds else "",
    )


def ended(run: Evidence) -> datetime | None:
    raw = run.values.get("ended_at")
    return parse_ts(str(raw)) if raw else None


@fact(
    "upstream_finished_after_start",
    "An upstream task finished the batch only after the failing run had started.",
    (("runs.list", "failing_component"),),
)
def upstream_finished_after_start(fc: FactContext) -> FactResult:
    name, run, batch = fc.state.locations.get("first_failing_component"), fc.failing_run(), fc.target_batch()
    if not name or run is None or run.event_time is None or batch is None:
        return FactResult(None)
    tasks = set(upstream_of(fc.state, str(name)))
    same = [
        e
        for e in fc.book.of_type("task_run")
        if e.values.get("task") in tasks and parse_ts(e.values["batch"]) == batch
    ]
    if not same:
        return FactResult(None, note="no run of an upstream task is recorded for the batch")
    ready = {e.values["task"] for e in same if (end := ended(e)) and end <= run.event_time}
    late = [
        (end, e)
        for e in same
        if e.values["task"] not in ready
        and e.values.get("status") == "success"
        and (end := ended(e)) is not None
        and end > run.event_time
    ]
    if not late:
        return FactResult(False, fc.book.ids(same), "every upstream task had finished when the run started")
    end, last = max(late, key=lambda item: item[0])
    task = str(last.values["task"])
    return FactResult(
        True,
        [last.evidence_id, run.evidence_id],
        f"{task} finished at {end:%H:%M}, after the run started at {run.event_time:%H:%M}",
        {"upstream": task, "since": iso(run.event_time)},
        f"{task}, which {name} reads from, finished the batch at {end:%Y-%m-%d %H:%M} UTC, after {name} had started"
        f" at {run.event_time:%H:%M}.",
    )


SCHEDULE_WORDS = frozenset({"schedule", "cron", "interval", "trigger", "start", "crontab"})


@fact(
    "upstream_schedule_changed",
    "The schedule of an upstream task was changed before the failing run.",
    (("deploy.get", "producer"),),
)
def upstream_schedule_changed(fc: FactContext) -> FactResult:
    name, run, healthy = fc.state.locations.get("first_failing_component"), fc.failing_run(), fc.healthy_run()
    if not name or run is None or run.event_time is None:
        return FactResult(None)
    if not any(e.source_type == "deployment_event" for e in fc.book.items.values()):
        return FactResult(None, note="no change records were read")
    upstream = set(upstream_of(fc.state, str(name)))
    upstream |= {
        str(r.values.get("pipeline")) for r in fc.book.of_type("task_run") if r.values.get("task") in upstream
    }
    found = [
        e
        for e in fc.book.of_type("deployment_event")
        if str(e.values.get("target")) in upstream
        and not attribution.elsewhere(fc, e)
        and set(re.split(r"[^a-z]+", str(e.values.get("setting") or "").lower())) & SCHEDULE_WORDS
        and e.event_time is not None
        and e.event_time <= run.event_time
        and (healthy is None or healthy.event_time is None or e.event_time >= healthy.event_time)
    ]
    return FactResult(
        bool(found), fc.book.ids(found[-1:]), "" if found else "no schedule change is recorded upstream"
    )


def removal_text(table: str | None, removed: list[str], added: list[str]) -> str:
    gone, new = (", ".join(names[:4]) for names in (removed, added))
    verb = "were" if len(removed) > 1 else "was"
    return f"{gone} {verb} removed from {table or 'the input'}" + (
        f", which now has {new}." if added else "."
    )


@fact(
    "schema_field_removed",
    "A field present in the healthy input is absent from the failing input.",
    (("warehouse.schema.get", "input_table"),),
)
def schema_field_removed(fc: FactContext) -> FactResult:
    pair = schema_pair(fc)
    if pair is None:
        return FactResult(None, note="schema snapshots for both runs are not available")
    removed, added, ids = removed_fields(fc)
    return FactResult(
        bool(removed),
        ids,
        f"removed {sorted(removed)}, added {sorted(added)}",
        {"removed": sorted(removed), "added": sorted(added)},
        removal_text(fc.input_name(), sorted(removed), sorted(added)) if removed else "",
    )


def referenced_names(fc: FactContext) -> set[str]:
    jobs = fc.failing_jobs()
    error = (jobs[0].values.get("error") or {}) if jobs else {}
    return {str(error["field"])} if error.get("field") else set(fc.reading().names)


@fact(
    "failure_names_field_absent_from_input",
    "The failing error names a field that the input does not have at the failure.",
    (("warehouse.schema.get", "input_table"),),
)
def failure_names_field_absent_from_input(fc: FactContext) -> FactResult:
    pair, names = schema_pair(fc), referenced_names(fc)
    run = fc.failing_run()
    if not names and run is not None and fc.error_text():
        return FactResult(False, [run.evidence_id], "the error names no field")
    if pair is None or not names:
        return FactResult(None, note="no named field or no schema snapshot")
    columns = {str(c["name"]).lower() for c in pair[1].values.get("columns", [])}
    absent = sorted(n for n in names if n.lower() not in columns)
    changed = fc.other("reader_changed_between_runs").holds and fc.other("input_schema_unchanged").holds
    moved = " Its code changed after the last healthy run, and the input did not." if changed else ""
    return FactResult(
        bool(absent),
        [pair[1].evidence_id, *([run.evidence_id] if run else [])],
        f"absent {absent}",
        {"fields": absent},
        says=f"The failing work asks for {', '.join(absent)}, which its input {fc.input_name()} does not have.{moved}"
        if absent
        else "",
    )


@fact(
    "input_schema_unchanged",
    "The input schema is the same for the healthy and the failing run.",
    (("warehouse.schema.get", "input_table"),),
)
def input_schema_unchanged(fc: FactContext) -> FactResult:
    if schema_pair(fc) is None:
        return FactResult(None, note="schema snapshots for both runs are not available")
    removed, added, ids = removed_fields(fc)
    return FactResult(not removed and not added, ids)


@fact(
    "reader_changed_between_runs",
    "The failing run used a different reader code revision from the healthy run.",
)
def reader_changed_between_runs(fc: FactContext) -> FactResult:
    same = fc.other("reader_unchanged_between_runs")
    return FactResult(
        None if same.holds is None else not same.holds, same.evidence_ids, same.note, same.detail
    )


@fact(
    "reader_line_names_failing_field",
    "The reader code at the failing revision names the field the error reports.",
    (("repo.file_at_revision", "reader_file"),),
)
def reader_line_names_failing_field(fc: FactContext) -> FactResult:
    names, failing = {n.lower() for n in referenced_names(fc)}, fc.failing_run()
    files = [
        f
        for f in fc.book.of_type("repo_file")
        if failing is None or not failing.revision or f.revision == failing.revision
    ]
    if not files or not names:
        return FactResult(None, note="reader file at the failing revision not read")
    code = fc.reader_code() or files[-1]
    for number, line in sorted((int(k), str(v)) for k, v in code.values.get("lines", {}).items()):
        hit = sorted(n for n in mentioned_names(line) if n.lower() in names)
        if hit:
            return FactResult(
                True,
                [code.evidence_id],
                f"line {number} names {hit}",
                {"line": number, "fields": hit, "text": line.strip()},
            )
    return FactResult(False, [code.evidence_id], "the inspected lines do not name the reported field")


def mentioned_names(text: str) -> set[str]:
    return set(re.findall(r"[A-Za-z_][A-Za-z0-9_]*", text))


@fact(
    "unknown_field_error",
    "The failure reports a field that does not exist where the failing work looks for it.",
)
def unknown_field_error(fc: FactContext) -> FactResult:
    names, ids = (
        fc.reading().names,
        [e.evidence_id for e, text in fc.error_sources() if read_error(text).names],
    )
    if not fc.error_text():
        return FactResult(None, note="no error text for the failing run")
    if not names or not ids:
        return FactResult(False, note="the error text names no unknown field")
    return FactResult(
        True,
        ids[:2],
        says=f"The failure reports that the field {names[0]} does not exist.",
        detail={"fields": list(names)},
    )


@fact(
    "failure_references_removed_field",
    "The failing job or task error names a field that was removed.",
    (("warehouse.job.get", "failing_job"),),
)
def failure_references_removed_field(fc: FactContext) -> FactResult:
    jobs = fc.failing_jobs()
    run = fc.failing_run()
    cited = [j.evidence_id for j in jobs] or ([run.evidence_id] if run and run.values.get("error") else [])
    if not cited:
        return FactResult(None, note="no job diagnostic or error text for the failing run")
    removed, added, snapshots = removed_fields(fc)
    if schema_pair(fc) is None:
        return FactResult(None, cited, "schema comparison unavailable")
    error = (jobs[0].values.get("error") or {}) if jobs else {}
    reading = fc.reading()
    referenced = {error["field"]} if error.get("field") else set(reading.names)
    by_lower = {name.lower(): name for name in removed}
    hit = sorted({by_lower[r.lower()] for r in referenced if r.lower() in by_lower})
    return FactResult(
        bool(hit),
        [*cited[:1], *(snapshots if hit else [])],
        f"error references {sorted(referenced)}",
        {"fields": hit, "line": error.get("line") or reading.line, "referenced": sorted(referenced)},
        f"{removal_text(fc.input_name(), hit, sorted(added))} The failing work still asks for {', '.join(hit)}."
        if hit
        else "",
    )


@fact(
    "failure_references_name_present_in_input",
    "The failing error names a field that does exist in the failing input.",
    (("warehouse.job.get", "failing_job"),),
)
def failure_references_name_present_in_input(fc: FactContext) -> FactResult:
    jobs = fc.failing_jobs()
    pair = schema_pair(fc)
    if not jobs or pair is None:
        return FactResult(None)
    error = jobs[0].values.get("error") or {}
    field_name = error.get("field") or next(iter(fc.reading().names), None)
    new = {str(c["name"]).lower() for c in pair[1].values.get("columns", [])}
    return FactResult(
        field_name.lower() in new if field_name else None, [jobs[0].evidence_id, pair[1].evidence_id]
    )


@fact("reader_unchanged_between_runs", "Both runs used the same reader code revision.")
def reader_unchanged_between_runs(fc: FactContext) -> FactResult:
    failing, healthy = fc.failing_run(), fc.healthy_run()
    if failing is None or healthy is None:
        return FactResult(None, note="no comparable healthy run")
    a, b = failing.revision, healthy.revision
    if not a or not b:
        return FactResult(
            None, [failing.evidence_id, healthy.evidence_id], "deployed revision not recorded for both runs"
        )
    return FactResult(
        a == b, [failing.evidence_id, healthy.evidence_id], f"revisions {b} and {a}", {"revision": a}
    )


@fact(
    "reader_expects_removed_field",
    "The reader code at the deployed revision references the removed field.",
    (("repo.file_at_revision", "reader_file"),),
)
def reader_expects_removed_field(fc: FactContext) -> FactResult:
    removed, _, _ = removed_fields(fc)
    code = fc.reader_code()
    failing = fc.failing_run()
    if code is None or not removed or failing is None:
        return FactResult(None, note="reader file at the deployed revision not read")
    if failing.revision and code.revision != failing.revision:
        return FactResult(False, [code.evidence_id], "file revision differs from the deployed revision")
    named = fc.other("failure_references_removed_field").detail.get("line")
    by_lower = {name.lower(): name for name in removed}
    lines = sorted((int(k), v) for k, v in code.values.get("lines", {}).items())
    path = str(code.values.get("path") or "")

    for number, line in sorted(lines, key=lambda pair: str(pair[0]) != str(named)):
        columns, aliases = (
            {by_lower.get(n.lower(), n) for n in names} for names in column_refs(str(line), path)
        )
        hit = columns & removed
        if hit:
            return FactResult(
                True,
                [code.evidence_id],
                f"line {number} references {sorted(hit)}",
                {
                    "line": number,
                    "fields": sorted(hit),
                    "exposes_alias": sorted(aliases & removed),
                    "text": str(line).strip(),
                },
                f"Line {number} of {code.values.get('path')} still reads {', '.join(sorted(hit))}.",
            )
    if len(lines) < int(code.values.get("line_count") or 0):
        return FactResult(
            None, note="only a part of the reader file was read, and it does not name the removed field"
        )
    return FactResult(False, [code.evidence_id], "no reference to the removed field in the inspected lines")


@fact(
    "target_at_deployed_revision",
    "The reader file was read at the revision that ran in the failing batch.",
    (("repo.file_at_revision", "reader_file"),),
)
def target_at_deployed_revision(fc: FactContext) -> FactResult:
    code, failing = fc.reader_code(), fc.failing_run()
    if code is None or failing is None or not failing.revision:
        return FactResult(None)
    return FactResult(code.revision == failing.revision, [code.evidence_id, failing.evidence_id])


@fact(
    "producer_change_before_failure",
    "A producer deployment landed after the last healthy run and before the first failure.",
    (("deploy.get", "producer"),),
)
def producer_change_before_failure(fc: FactContext) -> FactResult:
    if not any(e.source_type == "deployment_event" for e in fc.book.items.values()):
        left_out = fc.book.left_out("deploy.get")
        note = (
            f"no deployment record could be used ({left_out})" if left_out else "no deployment evidence read"
        )
        return FactResult(None, note=note)
    found = attribution.producer_trigger(fc)
    detail: dict[str, Any] = {
        "times": [e.event_time.isoformat() for e in found.changes if e.event_time],
        "unconfirmed": found.unconfirmed,
        "brief": found.brief,
    }
    if found.late is not None:
        detail |= {"ordered_by": found.late.evidence_id, "clock_disagreement": True}
    return FactResult(found.holds, found.ids, found.note, detail)


@fact(
    "contract_documents_change",
    "A declared contract or migration note documents the field change.",
    (("contract.get", "input_table"),),
)
def contract_documents_change(fc: FactContext) -> FactResult:
    removed, added, _ = removed_fields(fc)
    contracts = equivalence.contracts_for(fc)
    if not contracts:
        return FactResult(None, note="no contract evidence")
    for contract in contracts:
        for item in equivalence.fields_of(contract):
            if item.get("replaces") in removed or item.get("name") in added:
                return FactResult(True, [contract.evidence_id], "contract documents the replacement")
    return FactResult(False, [c.evidence_id for c in contracts], "contract does not mention the change")


@fact(
    "semantics_verified",
    "The replacement preserves the documented business meaning and technical properties.",
    (("contract.get", "input_table"),),
)
def semantics_verified(fc: FactContext) -> FactResult:
    found = equivalence.equivalence(fc)
    detail = {
        "old": found.old,
        "new": found.new,
        "added": sorted(removed_fields(fc)[1]),
        "standing": found.standing,
        "properties": {
            p.name: {
                "standing": p.standing,
                "before": p.old,
                "now": p.new,
                "source_ids": list(p.source_ids),
                "reason": p.said(),
            }
            for p in found.properties
        },
        "reason": found.reason,
        "superseded_contract_ids": found.superseded_ids,
    }
    if found.standing == "equivalent":
        return FactResult(
            True, found.ids, "contract evidence verifies business meaning and technical compatibility", detail
        )
    return FactResult(False if found.standing == "incompatible" else None, found.ids, found.reason, detail)


def mapped(fc: FactContext) -> bool:
    return fc.other("semantics_verified").detail.get("standing") in {"equivalent", "lineage"}


@fact(
    "rate_limit_events_seen",
    "The source API returned rate-limit or availability errors for the batch.",
    (("logs.query", "producer"),),
)
def rate_limit_events_seen(fc: FactContext) -> FactResult:
    calls = fc.calls()
    if not calls.before:
        return FactResult(None, note=no_calls(calls))
    bad = [c for c in calls.errors if c.status in {429, 500, 502, 503, 504}]
    if not bad:
        return FactResult(
            False if calls.complete else None, note="no such status among the calls of the batch"
        )
    return FactResult(
        True,
        sorted({c.evidence_id for c in bad}, key=lambda i: int(i[1:])),
        described(bad, fc.target_batch()),
        {"calls": exact(bad)},
        f"{described(bad, fc.target_batch())}.",
    )


def no_calls(calls: BatchCalls) -> str:
    said = []
    if calls.after:
        said.append(f"its {plural(len(calls.after), 'recorded call')} came after the failure")
    if calls.other_batches:
        said.append(f"{plural(calls.other_batches, 'call')} belong to another batch")
    return "no service call for the failing batch is recorded up to the failure" + (
        f": {' and '.join(said)}" if said else ""
    )


@fact(
    "retry_succeeded",
    "The last failed call was tried again, and that same request succeeded.",
    (("logs.query", "producer"),),
)
def retry_succeeded(fc: FactContext) -> FactResult:
    calls = fc.calls()
    if not calls.before:
        return FactResult(None, note=no_calls(calls))
    if (pair := calls.healed()) is not None:
        return FactResult(
            True,
            [c.evidence_id for c in pair],
            f"the call that failed at {iso(pair[0].time)} succeeded when it was repeated at {iso(pair[1].time)}",
            {"calls": exact(list(pair))},
        )
    errors = sorted({c.evidence_id for c in calls.errors}, key=lambda i: int(i[1:]))
    if (loose := calls.unlinked()) is not None:
        said = f"a later call succeeded at {iso(loose.time)} ({loose.evidence_id})"
        return FactResult(None, note=f"{said}, but nothing links it to the failed one")
    if not calls.complete:
        return FactResult(None, errors, "the call log is longer than the sample read")
    return FactResult(False, errors, "no successful retry after the errors")


@fact("batch_still_failing", "The latest attempt of the failing component for the affected batch failed.")
def batch_still_failing(fc: FactContext) -> FactResult:
    name, batch = fc.state.locations.get("first_failing_component"), fc.state.target_batch
    tried = attempts_for(fc.book, name, batch, backfill=True)
    if not tried:
        return FactResult(None, note="no run record for the failing component")
    last = tried[-1]
    if last.state == "conflict":
        return FactResult(
            None, last.ids, f"the records of the latest attempt disagree: {last.disagreement()}"
        )
    return FactResult(last.status == "failed", [last.record.evidence_id], f"latest attempt {last.status}")


@fact(
    "retries_exhausted",
    "Retries kept failing until the end of the available history.",
    (("logs.query", "producer"),),
)
def retries_exhausted(fc: FactContext) -> FactResult:
    calls = fc.calls()
    if not calls.before:
        return FactResult(None, note=no_calls(calls))
    if not calls.errors:
        return FactResult(False if calls.complete else None, [calls.before[-1].evidence_id], "no call failed")
    last = calls.errors[-1]
    if (pair := calls.healed()) is not None:
        return FactResult(False, [pair[1].evidence_id], f"the repeated call succeeded at {iso(pair[1].time)}")
    if (loose := calls.unlinked()) is not None:
        return FactResult(
            None, [last.evidence_id, loose.evidence_id], "a later call succeeded; nothing links the two"
        )
    if not calls.complete:
        return FactResult(None, [last.evidence_id], "the call log is longer than the sample read")
    return FactResult(
        True,
        [last.evidence_id],
        "the last call recorded before the failure still failed",
        {"calls": exact([last])},
        f"The last call recorded before the failure, at {iso(last.time)}, still failed with status {last.status}.",
    )


MAKERS = re.compile(r"(?i)\b(?:google|cloud|gcp|amazon|aws|azure|microsoft|service|api)\b")


def named_in(service: str, text: str) -> bool:
    plain = [re.sub(r"[^a-z0-9]+", "", t.lower()) for t in (MAKERS.sub(" ", service), text)]
    return len(plain[0]) > 3 and plain[0] in plain[1] or len(service) > 2 and service.lower() in text.lower()


def outage(values: dict[str, Any]) -> str:
    parts = [
        f"incident {values['event_id']}" if values.get("event_id") else "incident",
        f"for {values['service']}" if values.get("service") else "for a service the record does not name",
        f"in {values['region']}" if values.get("region") else "",
    ]
    return " ".join(p for p in parts if p)


@fact(
    "provider_incident_overlaps_failure",
    "A provider incident overlaps the failure window.",
    (("service_health.list", "producer"),),
)
def provider_incident_overlaps_failure(fc: FactContext) -> FactResult:
    events = fc.book.of_type("provider_incident")
    failing = fc.failure()
    if not events or failing is None or failing.event_time is None:
        return FactResult(None, note="an empty status feed cannot rule out an outage")
    related = {str(v) for v in [fc.state.locations.get("first_failing_component")] if v}
    related |= {h.display_name for h in fc.roles.values()}
    related |= {str(e[k]) for e in fc.state.edges for k in ("from", "to") if e.get("to") in related}
    related |= {
        name
        for name in (str(e.values.get("service") or "") for e in events)
        if named_in(name, fc.error_text())
    }
    matches = [
        match_incident(
            e,
            failing.values.get("region"),
            related,
            parse_ts(e.values["ended_at"]) if e.values.get("ended_at") else None,
            failing.event_time,
        )
        for e in events
    ]
    detail = {"matches": [m.as_dict() for m in matches]}
    if supporting := [m.evidence_id for m in matches if m.supports]:
        v = fc.book.items[supporting[-1]].values
        return FactResult(
            True,
            supporting,
            "a provider incident covers the failing run",
            detail,
            f"Provider {outage(v)} began at {v.get('started_at')} and was open when the run failed.",
        )
    open_then = [m for m in matches if m.state("time") == "compatible"]
    reasons = (
        "; ".join(d.reason for m in open_then for d in m.contradicted)
        or "no incident was open when the run failed"
    )
    if not open_then or all(m.contradicted for m in open_then):
        return FactResult(
            False, fc.book.ids(events), f"no provider incident matches the failure: {reasons}", detail
        )
    return FactResult(
        None,
        [m.evidence_id for m in open_then],
        "an open incident cannot be tied to the failing work",
        detail,
    )


CLOUD_PRODUCT = re.compile(
    r"(?i)\b(?:google|gcp|gcs|gke|big ?query|big ?table|composer|airflow|data ?(?:flow|proc|form|stream|fusion)"
    r"|pub ?sub|spanner|fire ?(?:store|base)|vertex|looker|cloud (?:sql|storage|run|functions?|logging|monitoring"
    r"|composer|scheduler|build|dns|nat|kms|tasks)|secret manager|compute engine|kubernetes engine)\b"
)


@fact(
    "incident_of_called_service",
    "The recorded incident is one of a service that this work calls, not of the cloud platform it runs on.",
    (("service_health.list", "producer"),),
)
def incident_of_called_service(fc: FactContext) -> FactResult:
    overlap = fc.other("provider_incident_overlaps_failure")
    if overlap.holds is not True:
        return FactResult(None)
    name = str(fc.book.items[overlap.evidence_ids[-1]].values.get("service") or "")
    handle = fc.book.handle_by_name(name)
    called = handle is not None and handle.resource_type == "service"
    cloud = CLOUD_PRODUCT.search(re.sub(r"[-_/]+", " ", name)) is not None
    return FactResult(called and not cloud, overlap.evidence_ids, f"the incident is recorded for {name}")


@fact(
    "quota_exhausted",
    "Usage reached the limit of a quota for the failing service.",
    (("quota.get", "producer"),),
)
def quota_exhausted(fc: FactContext) -> FactResult:
    quotas = fc.book.of_type("quota_usage")
    if not quotas:
        return FactResult(None)
    full = [q for q in quotas if q.values.get("usage", 0) >= q.values.get("limit", 1)]
    v = full[-1].values if full else {}
    return FactResult(
        bool(full),
        fc.book.ids(full or quotas),
        says=f"{v.get('service')} had used {v.get('usage')} of its {v.get('metric')} limit of {v.get('limit')}."
        if full
        else "",
    )


@fact("permission_denied_error", "The failing operation was denied by authorisation.")
def permission_denied_error(fc: FactContext) -> FactResult:
    text = fc.error_text()
    if not text:
        return FactResult(None)
    reading = fc.reading()
    ids, provenance = fc.cite("permission")
    return FactResult(
        "permission" in reading.categories,
        ids,
        reading.evidence.get("permission", text[:120]),
        provenance
        | {"identity": reading.identity, "permission": reading.permission, "tables": list(reading.tables)},
    )


@fact("connection_failure_error", "The failing operation reports a connection or name-resolution failure.")
def connection_failure_error(fc: FactContext) -> FactResult:
    text = fc.error_text()
    if not text:
        return FactResult(None)
    reading = fc.reading()
    ids, provenance = fc.cite("connection")
    return FactResult(
        "connection" in reading.categories,
        ids,
        reading.evidence.get("connection", text[:120]),
        provenance | {"host": reading.host, "port": reading.port},
    )


@fact(
    "identity_changed_before_failure",
    "An identity or entitlement change preceded the failure.",
    (("deploy.get", "failing_pipeline"),),
)
def identity_changed_before_failure(fc: FactContext) -> FactResult:
    if not any(e.source_type == "deployment_event" for e in fc.book.items.values()):
        return FactResult(None, note="no change records were read")
    found = deployments_before_failure(fc, {"identity"})
    found.sort(key=lambda c: (c.event_time is None, c.event_time))
    matches = entitlement_matches(fc, found)
    if not any(m.supports for m in matches) and (late := late_removals(fc)):
        found, matches = [*found, *(e for e, _ in late)], [*matches, *(m for _, m in late)]
    if not found:
        return FactResult(
            False, note="no identity or entitlement change between the last healthy run and the failure"
        )
    detail = {"matches": [m.as_dict() for m in matches]}
    if supporting := [m.evidence_id for m in matches if m.supports]:
        return FactResult(True, supporting, "an entitlement change matches the denied access", detail)
    if all(m.contradicted for m in matches):
        reasons = "; ".join(d.reason for m in matches for d in m.contradicted)
        return FactResult(
            False, fc.book.ids(found), f"no recorded change matches the denial: {reasons}", detail
        )
    open_ = [m for m in matches if m.candidate]
    gaps = "; ".join(dict.fromkeys(d.reason for m in open_ for d in m.missing))
    if all(m.missing_effect for m in open_):
        return FactResult(
            None, [m.evidence_id for m in open_], f"a recorded removal fits the denial, but {gaps}", detail
        )
    return FactResult(
        None,
        [m.evidence_id for m in open_],
        f"the recorded changes cannot be matched to the denial: {gaps}"
        if gaps
        else "the recorded changes cannot be matched to the denial",
        detail,
    )


COLON_REF = re.compile(r"(?<![\w@/-])([a-z][\w-]*:[a-z_][\w-]*\.[a-z_][\w$-]*)", re.IGNORECASE)
RESOURCE_KEYS = frozenset(
    {"resource", "referenced_tables", "table", "tables", "destination_table", "asset", "name", "input_table"}
)


def strings(value: object, key: str = "") -> list[tuple[str, str]]:
    if isinstance(value, str):
        return [(key, value)]
    if isinstance(value, dict):
        return [pair for k, v in value.items() for pair in strings(v, str(k))]
    if isinstance(value, list):
        return [pair for v in value for pair in strings(v, key)]
    return []


def resource_context(fc: FactContext) -> tuple[Ref, ...]:
    found: list[Ref] = []
    for item in fc.book.items.values():
        for key, text in strings(item.values):
            found += [r for m in COLON_REF.findall(text) if (r := parse(m)) is not None]
            if key in RESOURCE_KEYS and (r := parse(text)) is not None and r.qualified:
                found.append(r)
    return tuple(found)


def denied_tables(fc: FactContext) -> tuple[list[str], str | None]:
    reads = {str(t) for j in fc.failing_jobs() for t in j.values.get("referenced_tables") or []}
    writes = {str(j.values.get("destination_table")) for j in fc.failing_jobs()}
    named = [
        holder if name not in reads and (holder := name.rsplit(".", 1)[0]) in reads else name
        for name in fc.reading().tables
    ]
    only_read = bool(named) and all(n in reads and n not in writes for n in named)
    return list(dict.fromkeys(named)), "read" if only_read else None


def entitlement_matches(fc: FactContext, changes: list[Evidence]) -> list[ChangeMatch]:
    reading, run = fc.reading(), fc.failing_run()
    records = [r for r in [run, *fc.failing_jobs()] if r is not None]
    runtime = runtime_identity(reading.identity, records)
    failed_at = run.event_time if run else None
    context = resource_context(fc)
    others = tuple(e for e in fc.book.of_type("deployment_event") if change_kind(e.values) == "identity")
    tables, access = denied_tables(fc)
    verb = denied_verb(fc.error_text()) or access
    return [
        match_entitlement(
            c,
            tables,
            reading.permission,
            runtime,
            failed_at,
            context,
            others,
            verb,
            reading.objects,
        )
        for c in changes
    ]


def late_removals(fc: FactContext) -> list[tuple[Evidence, ChangeMatch]]:
    failing, healthy = fc.failing_run(), fc.healthy_run()
    if failing is None or healthy is None or healthy.event_time is None:
        return []
    earlier = [
        e
        for e in fc.book.of_type("deployment_event")
        if change_kind(e.values) == "identity"
        and not attribution.elsewhere(fc, e)
        and e.event_time is not None
        and healthy.event_time - LATE_EFFECT <= e.event_time < healthy.event_time
    ]
    found = []
    for change, match in zip(earlier, entitlement_matches(fc, earlier), strict=True):
        if match.supports and change.event_time is not None:
            minutes = round((healthy.event_time - change.event_time).total_seconds() / 60)
            reason = f"run {healthy.values.get('run_id')} still succeeded {minutes} minutes after it"
            match.dimensions.append(Dimension("effect", "unknown", reason))
            found.append((change, match))
    return found


@fact(
    "config_change_before_failure",
    "A configuration or infrastructure change preceded the failure.",
    (("deploy.get", "failing_pipeline"),),
)
def config_change_before_failure(fc: FactContext) -> FactResult:
    if not any(e.source_type == "deployment_event" for e in fc.book.items.values()):
        return FactResult(None, note="no change records were read")
    found = deployments_before_failure(fc, {"config", "infrastructure"})
    if not found:
        return FactResult(False, note="no configuration change between the last healthy run and the failure")
    run, reading = fc.failing_run(), fc.reading()
    workload = fc.workload()
    matches = [
        match_config(c, reading.signs, fc.error_text(), workload, run.event_time if run else None)
        for c in found
    ]
    detail = {"matches": [m.as_dict() for m in matches]}
    if supporting := [m.evidence_id for m in matches if m.supports]:
        return FactResult(
            True, supporting, "a configuration change could produce the observed failure", detail
        )
    reasons = "; ".join(d.reason for m in matches for d in m.dimensions if d.state != "compatible")
    if all(m.contradicted for m in matches):
        return FactResult(
            False, fc.book.ids(found), f"no recorded change can produce the failure: {reasons}", detail
        )
    return FactResult(
        None, fc.book.ids(found), f"the recorded changes are not connected to the failure: {reasons}", detail
    )


@fact("resource_limit_error", "The failure reports exhausted memory, disk or compute.")
def resource_limit_error(fc: FactContext) -> FactResult:
    text = fc.error_text()
    reading = fc.reading()
    ids, provenance = fc.cite("resource_limit") if text else ([], {})
    return FactResult(
        "resource_limit" in reading.categories if text else None,
        ids,
        reading.evidence.get("resource_limit", ""),
        provenance | {"limit": reading.limit},
        says="" if (what := exhausted(text)) == "resource" else f"The failure reports that {what} ran out.",
    )


def named_libraries(fc: FactContext, changes: list[Evidence]) -> list[Evidence]:
    text = fc.error_text() or ""
    named = [
        e
        for e in changes
        if (name := str(e.values.get("setting") or ""))
        and re.search(rf"(?<![\w.-]){re.escape(name)}(?![\w-])", text, re.IGNORECASE)
    ]
    return named or changes


@fact(
    "runtime_or_dependency_changed",
    "A runtime or dependency version changed before the failure.",
    (("deploy.get", "failing_pipeline"),),
)
def runtime_or_dependency_changed(fc: FactContext) -> FactResult:
    if not any(e.source_type == "deployment_event" for e in fc.book.items.values()):
        return FactResult(None)
    kinds = {"runtime", "dependency"}
    found = named_libraries(fc, deployments_before_failure(fc, kinds))
    if not found and any(not c.direct for c in facts_changes.candidate_changes(fc, kinds)):
        return FactResult(
            None, note="a library or runtime did change, but no record ties it to the failing run"
        )
    return FactResult(bool(found), fc.book.ids(found))


@fact("stack_trace_in_error", "The failure carries a stack trace or exception from application code.")
def stack_trace_in_error(fc: FactContext) -> FactResult:
    text = fc.error_text()
    reading = fc.reading()
    ids, provenance = fc.cite("trace") if text else ([], {})
    return FactResult(
        "trace" in reading.categories if text else None,
        ids,
        reading.evidence.get("trace", ""),
        provenance | {"line": reading.line},
    )


@fact(
    "duplicate_keys_in_input",
    "The input profile reports duplicate keys.",
    (("data.profile.get", "input_table"),),
)
def duplicate_keys_in_input(fc: FactContext) -> FactResult:
    manifest = manifest_for_batch(fc)
    if manifest is None or "duplicate_keys" not in manifest.values:
        return FactResult(None)
    count = manifest.values["duplicate_keys"]
    return FactResult(
        count > 0,
        [manifest.evidence_id],
        says=f"The input batch of {fc.input_name()} holds {count} duplicate keys." if count else "",
    )


def amount(metric: str, value: Any) -> str:
    if isinstance(value, int | float) and metric.endswith(("rate", "ratio")) and 0 <= value <= 1:
        return f"{value * 100:.3g}%"
    return f"{value:g}" if isinstance(value, float) else str(value)


def anomaly_text(d: Derivation) -> str:
    metric, asset, result = str(d.parameters.get("metric") or "value"), d.parameters.get("asset"), d.result
    of = f"{d.parameters['column']} in {asset}" if d.parameters.get("column") else str(asset or "the input")
    name = "number of partitions" if metric == "partitions_arrived" else metric.replace("_", " ")
    if result.get("observed") is None or result.get("median") is None:
        return f"the {name} of {of} departs from its recent history"
    seen, usual = amount(metric, result["observed"]), amount(metric, result["median"])
    return f"the {name} of {of} was {seen}, against a usual {usual}"


@fact(
    "source_profile_anomaly",
    "The source profile departs from its recent history by a material amount.",
    (("data.profile.get", "input_table"),),
)
def source_profile_anomaly(fc: FactContext) -> FactResult:
    name = fc.input_name()
    origin = fc.state.locations.get("anomalous_asset")
    writers = [n for n in upstream_of(fc.state, str(name), 1) if name and name == origin]
    if read := sorted({t for w in writers for t in upstream_of(fc.state, w, 1)} - {str(name)}):
        return FactResult(
            None,
            note=f"{name} is written by {writers[0]}, and no record measures what that reads: {', '.join(read)}",
        )
    checked = [
        d
        for d in fc.book.derivations.values()
        if (d.kind == "modified_z" and fc.other("input_missing_or_incomplete").holds is not True)
        or (d.kind == "metric_anomaly" and d.parameters.get("asset") == name)
    ]
    flagged = [d for d in checked if d.result.get("flagged")]
    if flagged:
        named = [d for d in flagged if d.parameters.get("asset") == name] or flagged
        return FactResult(
            True,
            sorted({i for d in flagged for i in d.inputs}),
            "profile departs from history",
            says=(
                f"{name} itself is abnormal: {anomaly_text(named[-1])}."
                if name == fc.state.alerting_asset
                else f"The input was already abnormal: {anomaly_text(named[-1])}."
            )
            if name
            else "",
        )
    return FactResult(False if checked else None, sorted({i for d in checked for i in d.inputs}))


def written_by_retry(
    fc: FactContext,
    growth: Derivation,
    asset: str,
    task: str,
    same: list[Evidence],
    failed: Evidence,
    times: float,
) -> FactResult:
    """A failed attempt that had already stored its rows, followed by a retry that stored them again."""
    if not any(e.values.get("status") == "success" for e in same):
        return FactResult(False, fc.book.ids(same), "no attempt at the batch succeeded")
    stored = [
        e
        for e in fc.book.of_type("service_log")
        if e.values.get("service") == task
        and STORED.search(" ".join(str(x) for x in e.values.get("examples") or [e.values.get("message")]))
        and e.event_time
        and failed.event_time
        and e.event_time >= failed.event_time
    ]
    tried = [str(e.values.get("attempt") or n) for n, e in enumerate(same, 1)]
    attempt = failed.values.get("attempt") or 1
    when = f" at {end:%H:%M}" if (end := ended(failed)) else ""
    kept = (
        "its log shows that it had stored its rows by then"
        if stored
        else "the extra rows match an attempt that had stored its rows before it failed"
    )
    return FactResult(
        True,
        [growth.derivation_id, *fc.book.ids(same), *fc.book.ids(stored)[:2]],
        f"attempt {failed.values.get('attempt')} of {task} failed and a retry of the same batch succeeded",
        {
            "task": task,
            "runs": [f"attempt {t}" for t in tried],
            "asset": asset,
            "retry": True,
            "stored": bool(stored),
        },
        f"{task} ran the same batch more than once. Attempt {attempt} failed{when}, and {kept}; the retry then"
        f" stored them again. {held(growth, asset, times)}",
    )


def held(growth: Derivation, asset: str, times: float) -> str:
    rows, usual = (amount("row_count", growth.result.get(k)) for k in ("observed", "median"))
    return f"{asset} holds {rows} rows, {times:.1f} times its usual {usual}."


STORED = re.compile(
    r"(?i)\b(?:commit(?:ted)?|insert(?:ed)?|wrote|written|loaded|appended|copied|stored|upserted)\b.{0,80}\d"
)


@fact(
    "every_run_stored_its_rows",
    "Each run or attempt at the batch is recorded as having stored its rows.",
    (("logs.query", "producer"),),
)
def every_run_stored_its_rows(fc: FactContext) -> FactResult:
    twice = fc.other("batch_written_more_than_once")
    if twice.holds is not True:
        return FactResult(None)
    if twice.detail.get("stored") or not twice.detail.get("retry"):
        return FactResult(True, twice.evidence_ids)
    note = "no log shows that the failed attempt had stored its rows; only the count suggests it"
    return FactResult(None, twice.evidence_ids, note)


@fact(
    "batch_written_more_than_once",
    "The task that writes the table ran more than once for the abnormal batch, and the rows grew to match.",
    (("runs.list", "producer"),),
)
def batch_written_more_than_once(fc: FactContext) -> FactResult:
    counted = {
        str(d.parameters.get("asset")): d
        for d in fc.book.derivations.values()
        if d.kind == "metric_anomaly" and d.parameters.get("metric") == "row_count"
    }
    # A failed first attempt can be taken for the first failure, and then no table is marked as abnormal.
    tables = (fc.state.locations.get("anomalous_asset"), fc.input_name(), fc.state.alerting_asset)
    asset = next((str(t) for t in tables if t in counted), None)
    if asset is None:
        return FactResult(None, note="no row count history for the table")
    growth = counted[asset]
    usual, observed = growth.result.get("median"), growth.result.get("observed")
    measured = [e.event_time for i in growth.inputs if (e := fc.book.items.get(i)) and e.event_time]
    writers = {e["from"] for e in fc.state.edges if e["to"] == asset}
    done = [
        e
        for e in fc.book.of_type("task_run")
        if e.values.get("task") in writers
        and e.values.get("status") in {"success", "failed"}
        and measured
        and (end := ended(e)) is not None
        and end <= max(measured)
    ]
    if not done or not usual or observed is None:
        return FactResult(None, note="no runs of the task that writes the table were read")
    last = max(parse_ts(e.values["batch"]) for e in done)
    same = [e for e in done if parse_ts(e.values["batch"]) == last]
    times = float(observed) / float(usual)
    if len(same) < 2 or abs(times - len(same)) > 0.25:
        return FactResult(False, fc.book.ids(same), "the writer's runs do not account for the extra rows")
    task, runs = str(same[0].values["task"]), [str(e.values.get("run_id")) for e in same]
    if failed := [e for e in same if e.values.get("status") == "failed"]:
        return written_by_retry(fc, growth, asset, task, same, failed[0], times)
    return FactResult(
        True,
        [growth.derivation_id, *fc.book.ids(same)],
        f"{len(same)} successful runs of {task} for one batch",
        {"task": task, "runs": runs, "asset": asset},
        f"{task} loaded the batch of {last:%Y-%m-%d} more than once: {len(same)} runs succeeded"
        f" ({', '.join(runs)}). {held(growth, asset, times)}",
    )


@fact(
    "expected_run_absent",
    "The run expected for the affected batch did not start within its cadence and grace.",
)
def expected_run_absent(fc: FactContext) -> FactResult:
    found = [d for d in fc.book.derivations.values() if d.kind == "expected_run"]
    if not found and (run := fc.failing_run()) is not None:
        return FactResult(False, [run.evidence_id], "a run for the affected batch is recorded")
    if not found:
        return FactResult(None)
    last = found[-1]
    says = (
        f"{last.parameters.get('resource')} was due by {last.result.get('due_at')} and did not start; its last"
        f" recorded batch is {last.result.get('latest_batch')}."
    )
    return FactResult(bool(last.result.get("absent")), [last.derivation_id], says=says)


STOP_SWITCH = {"paused", "pause", "suspended", "suspend", "disabled", "disable"}
RUN_SWITCH = {"enabled", "enable", "active", "state", "status"}
YES, NO = {"true", "1", "yes", "on"}, {"false", "0", "no", "off"}
HALTED = {"paused", "disabled", "suspended", "stopped", "inactive", "none", "null", ""}


def stops_runs(values: dict[str, Any]) -> bool:
    words = set(re.split(r"[^a-z]+", str(values.get("setting") or "").lower()))
    new = str(values.get("new_value") if values.get("new_value") is not None else "").strip().lower()
    if words & STOP_SWITCH:
        return new in YES
    if words & (RUN_SWITCH | SCHEDULE_WORDS):
        return new in NO or new in HALTED
    return False


@fact(
    "run_stopped_by_change",
    "A recorded change paused, disabled or moved the job after its last run.",
    (("deploy.get", "failing_pipeline"),),
)
def run_stopped_by_change(fc: FactContext) -> FactResult:
    absent = fc.other("expected_run_absent")
    name = fc.state.locations.get("first_failing_component")
    if not absent.holds or not name:
        return FactResult(None)
    if not fc.book.of_type("deployment_event"):
        return FactResult(None, note="no change records were read")
    runs = [
        r for r in fc.book.of_type("task_run") if name in (r.values.get("task"), r.values.get("pipeline"))
    ]
    names = {str(name), *(str(r.values.get("pipeline")) for r in runs)}
    last = max((r.event_time for r in runs if r.event_time), default=None)
    found = [
        e
        for e in fc.book.of_type("deployment_event")
        if str(e.values.get("target")) in names
        and not attribution.elsewhere(fc, e)
        and e.event_time is not None
        and (last is None or e.event_time >= last)
        and (
            stops_runs(e.values)
            or set(re.split(r"[^a-z]+", str(e.values.get("setting") or "").lower())) & SCHEDULE_WORDS
        )
    ]
    return FactResult(
        bool(found),
        fc.book.ids(found[-1:]),
        "" if found else "no change that stops or moves the job is recorded",
    )


@fact(
    "input_batch_absent",
    "The input has no batch record for the affected batch although earlier batches are recorded.",
    (("data.profile.get", "input_table"),),
)
def input_batch_absent(fc: FactContext) -> FactResult:
    name, batch = fc.input_name(), fc.state.target_batch
    manifests = [e for e in fc.book.of_type("batch_manifest") if name and fc.book.name_of(e) == name]
    if not manifests or batch is None:
        return FactResult(None, note="no batch records for the input")
    current = [m for m in manifests if parse_ts(m.values["batch"]) == batch]
    if current:
        return FactResult(False, [current[-1].evidence_id])
    last = max(manifests, key=lambda m: parse_ts(m.values["batch"]))
    return FactResult(
        True,
        [last.evidence_id],
        f"latest recorded batch {last.values.get('batch')}",
        says=f"{name} has no record of the {iso(batch)} batch; the last one recorded is {last.values.get('batch')}.",
    )


@fact(
    "output_anomaly_with_normal_input",
    "The output of the failing component is abnormal while its input profile is within its normal range.",
)
def output_anomaly_with_normal_input(fc: FactContext) -> FactResult:
    origin = fc.state.locations.get("anomalous_asset")
    name = fc.input_name()
    if not origin or not name or origin == name:
        return FactResult(None)
    derivations = [d for d in fc.book.derivations.values() if d.kind == "metric_anomaly"]
    output = [d for d in derivations if d.parameters.get("asset") == origin and d.result.get("flagged")]
    source = [d for d in derivations if d.parameters.get("asset") == name]
    if not output or not source:
        return FactResult(None)
    holds = not any(d.result.get("flagged") for d in source)
    return FactResult(
        holds,
        sorted({i for d in output + source for i in d.inputs}),
        says=f"The output became abnormal while its input {name} stayed normal: {anomaly_text(output[-1])}."
        if holds
        else "",
    )


from tracer.worker.analysis import attribution, equivalence, facts_changes
from tracer.worker.analysis import facts_inputs as facts_inputs
from tracer.worker.analysis import facts_symptoms as facts_symptoms


def evaluate_all(fc: FactContext) -> dict[str, FactResult]:
    for fact_id in FACTS:
        fc.other(fact_id)
    return fc.results


@fact(
    "no_known_mechanism_explains",
    "No catalogued mechanism explains the established failure: the records rule every one of them out.",
)
def no_known_mechanism_explains(fc: FactContext) -> FactResult:
    others = [h for h in fc.state.hypotheses if h.source not in {"generic", "planner"}]
    run = fc.failing_run()
    if run is None or not others:
        return FactResult(None)
    left = [h for h in others if h.status is not HypothesisStatus.rejected]
    if not left:
        return FactResult(
            True,
            [e for h in others for e in h.evidence_against][:6],
            "all catalogued mechanisms were ruled out",
        )
    if any(h.status is HypothesisStatus.supported or own_observations(h, fc.results) for h in left):
        return FactResult(False)
    return FactResult(
        None,
        [run.evidence_id],
        f"no known mechanism has an observation of its own: {len(others) - len(left)} are ruled out and"
        f" {len(left)} cannot be settled from the records read",
    )

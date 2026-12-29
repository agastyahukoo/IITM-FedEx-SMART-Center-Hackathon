import re

from tracer.common.timeutil import parse_ts
from tracer.domain.cases import HandleView
from tracer.domain.evidence import Evidence
from tracer.worker.analysis.errors import read_error
from tracer.worker.analysis.facts import FactContext, upstream_of
from tracer.worker.analysis.facts_changes import code_changed, previous_revision
from tracer.worker.analysis.runs import failing_record, job_links
from tracer.worker.book import EvidenceBook
from tracer.worker.state import WorkflowState


def predecessors(state: WorkflowState, name: str, kind: str | None = None) -> list[str]:
    return sorted(
        {
            e["from"]
            for e in state.edges
            if e["to"] == name and e["verification"] == "verified" and (kind is None or e["kind"] == kind)
        }
    )


def runs_of(state: WorkflowState, book: EvidenceBook, component: str | None) -> list[Evidence]:
    runs = [e for e in book.of_type("task_run") if component and e.values.get("task") == component]
    if state.target_batch is None:
        return runs
    return [e for e in runs if parse_ts(e.values["batch"]) == state.target_batch] or runs


def abnormality(state: WorkflowState, book: EvidenceBook, table: str, error: str) -> int:
    score = 0
    manifests = [m for m in book.of_type("batch_manifest") if book.name_of(m) == table]
    current = [m for m in manifests if parse_ts(m.values["batch"]) == state.target_batch]
    for manifest in current[-1:]:
        v = manifest.values
        due = v.get("partitions_expected") or 0
        short = v.get("partitions_arrived", due) < due
        score += 4 * (short or v.get("count_check") == "failed" or bool(v.get("duplicate_keys")))
    if manifests and state.target_batch and not current:
        score += 4
    shapes = [
        {(c.get("name"), str(c.get("type")).lower(), str(c.get("mode")).lower()) for c in s.values["columns"]}
        for s in book.of_type("schema_snapshot")
        if book.name_of(s) == table and s.values.get("columns")
    ]
    if len(shapes) > 1 and shapes[-1] != shapes[-2]:
        gone = {str(name).lower() for name, _, _ in shapes[-2] - shapes[-1]}
        score += 3 + 2 * any(re.search(rf"\b{re.escape(name)}\b", error.lower()) for name in gone)
    if any(
        d.kind == "metric_anomaly" and d.parameters.get("asset") == table and d.result.get("flagged")
        for d in book.derivations.values()
    ):
        score += 4
    return score + (2 if re.search(rf"\b{re.escape(table.lower())}\b", error.lower()) else 0)


def same_table(a: str, b: str) -> bool:
    short, long = sorted((a.lower(), b.lower()), key=len)
    return long == short or long.endswith(f".{short}")


def tables_meant(book: EvidenceBook, reader: HandleView | None, error: str) -> set[str]:
    short = {a.lower() for a in re.findall(r"\b([A-Za-z_]\w*)\.[A-Za-z_]\w*", error)}
    code = " ".join(
        " ".join(
            re.split(r"--|#", str(text))[0] for _, text in sorted(lines.items(), key=lambda n: int(n[0]))
        )
        for e in book.of_type("repo_file")
        if reader and e.resource_handle == reader.handle and (lines := e.values.get("lines"))
    )
    named = re.findall(r"(?i)\b(?:from|join)\s+[`\"]?([\w.-]+)[`\"]?\s+(?:as\s+)?([a-z_]\w*)", code)
    return {table for table, alias in named if alias.lower() in short}


def choose_input(state: WorkflowState, book: EvidenceBook, component: str) -> HandleView | None:
    tables = [
        handle
        for name in predecessors(state, component)
        if (handle := book.handle_by_name(name)) and handle.resource_type == "table"
    ]
    if len(tables) < 2:
        return tables[0] if tables else None
    error = " ".join(str(r.values.get("error") or "") for r in runs_of(state, book, component))
    meant = tables_meant(book, choose_reader(state, book, component), error)
    return max(
        tables,
        key=lambda t: (
            any(same_table(t.display_name, name) for name in meant),
            abnormality(state, book, t.display_name, error),
        ),
    )


def choose_reader(state: WorkflowState, book: EvidenceBook, component: str | None) -> HandleView | None:
    runs = runs_of(state, book, component)
    inputs = {
        name
        for name in predecessors(state, component or "")
        if (handle := book.handle_by_name(name)) and handle.resource_type == "table"
    }
    links = [link for run in runs for link in job_links(book, run, inputs)]
    verified_files = {
        f"{query.get('repo')}:{query['path']}"
        for link in links
        if link.status == "compatible" and (query := link.job.values.get("query_file") or {}).get("path")
    }
    files = [
        handle
        for handle in book.handles_of_type("repo_file")
        if (source := book.items.get(handle.discovered_in or "")) is None
        or source.source_type != "warehouse_job"
        or handle.display_name in verified_files
    ]
    for link in (link for link in links if link.status == "compatible"):
        query = link.job.values.get("query_file") or {}
        if query.get("path"):
            name = f"{query.get('repo')}:{query['path']}"
            if found := next((f for f in files if f.display_name == name), None):
                return found
    for run in runs:
        code = run.values.get("code_file") or {}
        if code.get("path"):
            name = f"{code.get('repo')}:{code['path']}"
            if found := next((f for f in files if f.display_name == name), None):
                return found
    traced = [f for r in runs if (f := read_error(str(r.values.get("error") or "")).file)]
    for path in traced:
        parts = path.strip("/").split("/")
        for depth in range(len(parts)):
            tail = "/".join(parts[depth:])
            hits = [f for f in files if re.search(rf"(?:^|[:/]){re.escape(tail)}$", f.display_name)]
            if hits:
                return hits[0]
    return files[0] if files else None


def resolve_roles(state: WorkflowState, book: EvidenceBook) -> dict[str, HandleView]:
    roles: dict[str, HandleView] = {}

    def put(role: str, name: str | None, resource_type: str | None = None) -> None:
        if name and (handle := book.handle_by_name(name, resource_type)):
            roles[role] = handle

    if state.alert_stream:
        stream = book.handles.get(state.alert_stream)
        if stream:
            roles["alert_stream"] = stream
    put("alert_asset", state.alerting_asset)
    failing = state.locations.get("first_failing_component")
    put("failing_component", failing)
    pipelines = book.handles_of_type("pipeline")
    owner = next(
        (r.values.get("pipeline") for r in runs_of(state, book, failing) if r.values.get("pipeline")), None
    )
    if pipelines:
        roles["failing_pipeline"] = next((p for p in pipelines if p.display_name == owner), pipelines[0])
    failing_handle = book.handle_by_name(failing) if failing else None
    if failing_handle and failing_handle.resource_type == "table":
        roles["input_table"] = failing_handle
    elif failing:
        if chosen := choose_input(state, book, failing):
            roles["input_table"] = chosen

        failing_run = failing_record(
            book, failing, state.target_batch, state.locations.get("disputed_failure")
        )
        if failing_run is not None and failing_run.values.get("warehouse_job_id"):
            put("failing_job", failing_run.values["warehouse_job_id"], "warehouse_job")
        healthy_id = state.comparison.get("healthy_evidence")
        healthy = book.items.get(healthy_id) if healthy_id else None
        if healthy and healthy.values.get("warehouse_job_id"):
            put("healthy_job", healthy.values["warehouse_job_id"], "warehouse_job")
    table = roles.get("input_table")
    if table:
        for upstream in upstream_of(state, table.display_name):
            handle = book.handle_by_name(upstream)
            if handle and handle.resource_type == "service":
                roles["producer"] = handle
                break
    if reader := choose_reader(state, book, failing):
        roles["reader_file"] = reader
    return roles


def reader_line(fc: FactContext) -> str | None:
    if line := role_values(fc).get("failure_line"):
        return line
    code, names = fc.reader_code(), {n.lower() for n in fc.reading().names}
    if code is None or not names:
        return None
    hits = [
        number
        for number, text in code.values.get("lines", {}).items()
        if names & {w.lower() for w in re.findall(r"[A-Za-z_]\w*", re.split(r"--|#", str(text))[0])}
    ]
    return str(hits[0]) if len(hits) == 1 else None


def role_values(fc: FactContext) -> dict[str, str]:
    values: dict[str, str] = {}
    failing = fc.failing_run()
    jobs = fc.failing_jobs()
    if jobs:
        line = (jobs[0].values.get("error") or {}).get("line")
        revision = (jobs[0].values.get("query_file") or {}).get("revision")
        if line:
            values["failure_line"] = str(line)
        if revision:
            values["reader_revision"] = str(revision)
    if "failure_line" not in values and (line := fc.reading().line):
        values["failure_line"] = str(line)
    if "failure_line" not in values and (jobs or (failing and not failing.values.get("warehouse_job_id"))):
        values["failure_line"] = ""
    if failing and failing.revision:
        values["reader_revision"] = failing.revision
    if earlier := previous_revision(fc):
        values["previous_revision"] = earlier
        if "reader_revision" not in values and (released := code_changed(fc).detail.get("revision")):
            values["reader_revision"] = str(released)
    return values

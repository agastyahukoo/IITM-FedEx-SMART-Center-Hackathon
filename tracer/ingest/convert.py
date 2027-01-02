import csv
import hashlib
import json
import re
import shutil
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from itertools import pairwise
from pathlib import Path
from statistics import median
from typing import Any

from tracer.common.levels import ERROR_LEVELS
from tracer.common.readings import timestamp
from tracer.common.settings import get_settings
from tracer.common.timeutil import iso, parse_ts, utcnow
from tracer.gateway.adapters.bundle import (
    ARCHIVE_SUFFIXES,
    BLOCKED_NAME,
    MAX_FILE_BYTES,
    SUPPORTED_SCHEMAS,
    get_path,
    load_mappings,
)
from tracer.ingest.exports import (
    airflow_log,
    audit_changes,
    dbt_manifest,
    dbt_results,
    git_log,
    is_dbt_manifest,
    is_dbt_results,
    is_diff,
    is_openlineage,
    is_plan,
    openlineage,
    patch,
    terraform_plan,
)
from tracer.ingest.files import (
    CODE_SUFFIXES,
    CONFIG_SUFFIXES,
    code_files,
    config_pairs,
    document_parts,
    ordered_by_name,
    parsed,
    patched_code,
    pinned,
    settle_targets,
    side_of,
    typed,
)
from tracer.ingest.formats import (
    COMMIT,
    NATIVE_FILES,
    Collected,
    airflow,
    bigquery_jobs,
    cloud_logging,
    kind_of_rows,
    log_entries,
    rows_of,
    text_log,
)
from tracer.ingest.generic import generic
from tracer.ingest.opening import decoded, opened
from tracer.ingest.reshape import plain
from tracer.ingest.told import failed_names, known_names, subject
from tracer.ingest.warehouses import (
    databricks_lineage,
    snowflake_queries,
    snowflake_tasks,
    warehouse_kind,
)
from tracer.ingest.wrappers import settle_wrappers
from tracer.ingest.writers import settle_writers

TEXT_SUFFIXES = {".log", ".txt", ".out", ".err", ".diff", ".patch", ".tf", ""}
CONSUMER = re.compile(r"(?i)(?:^|[\W_])(?:dashboard|report|board|looker|tableau)s?(?:$|[\W_])")
NOTE_NAMES = ("readme", "ticket", "incident", "description", "notes", "summary", "alert", "page", "report")
SPOKEN_TIME = re.compile(
    r"\d{4}-\d{2}-\d{2}(?:[T ]\d{2}:\d{2}(?::\d{2})?(?:\.\d+)?(?:\s?(?:Z|UTC|[+-]\d{2}:\d{2}))?)?"
)


class IngestError(Exception):
    pass


def is_bundle(path: Path) -> bool:
    try:
        return json.loads((path / "manifest.json").read_text()).get("schema") in SUPPORTED_SCHEMAS
    except (OSError, ValueError, AttributeError):
        return False


def holds_revisions(root: Path) -> bool:
    native = root / "pipeline_runs.json"
    if not native.is_file() or not (root / "repo").is_dir():
        return False
    text = native.read_text(errors="replace")
    return any(p.is_dir() and f'"{p.name}"' in text for p in (root / "repo").glob("*/*"))


def candidates(root: Path, notes: list[str]) -> list[Path]:
    found: list[Path] = []
    bundled = holds_revisions(root)
    for path in sorted(root.rglob("*")):
        relative = path.relative_to(root)
        if any(part.startswith(".") for part in relative.parts) or (bundled and relative.parts[0] == "repo"):
            continue
        if path.is_symlink():
            notes.append(f"{relative}: symbolic link skipped")
        elif not path.is_file():
            continue
        elif BLOCKED_NAME.search(str(relative)) or path.suffix.lower() in ARCHIVE_SUFFIXES:
            notes.append(f"{relative}: file name or type not accepted, skipped")
        elif path.stat().st_size > MAX_FILE_BYTES:
            notes.append(f"{relative}: larger than {MAX_FILE_BYTES // 1048576} MiB, skipped")
        else:
            found.append(path)
    return found


def is_native(path: Path, text: str) -> bool:
    mapping = load_mappings(get_settings().bundles.mappings_dir).get(SUPPORTED_SCHEMAS[0])
    needed = [
        {str(f).split(".")[0] for f in [*source["match"], source.get("event_time")] if f}
        for source in (mapping.sources if mapping else [])
        if source["file"] == path.name
    ]
    try:
        rows = rows_of(path, text)
    except (ValueError, csv.Error):
        return False
    if isinstance(data := json.loads(text) if path.suffix == ".json" else None, dict):
        rows = [r for v in data.values() if isinstance(v, list) for r in v]
    first = next((r for r in rows or [] if isinstance(r, dict)), None)
    if first is None and rows:
        return False
    return first is None or any(fields & set(first) == fields for fields in needed)


@dataclass
class Held:
    root: Path
    queries: list[tuple[str, list[dict[str, Any]]]] = field(default_factory=list)
    deferred: list[tuple[Path, list[dict[str, Any]]]] = field(default_factory=list)
    plain: dict[str, str] = field(default_factory=dict)
    unread: dict[str, list[str]] = field(default_factory=dict)


def read_file(path: Path, relative: str, text: str, into: Collected, held: Held) -> None:
    suffix = typed(relative).suffix.lower()
    if suffix in {"", ".txt", ".log", ".md"} and airflow_log(text, relative, into):
        return
    if is_diff(text) and not COMMIT.search(text):
        patch(text, relative, into)
        return
    if is_plan(text) and suffix not in {".json", ".csv"}:
        terraform_plan(text, relative, into)
        return
    if suffix in {".md", ".markdown"}:
        written(text, path, into, held.plain)
        return
    if path.stem.lower().startswith(NOTE_NAMES) and suffix in {".txt", ""}:
        into.readme = f"{into.readme}\n{text}".strip()
        return
    if suffix in CODE_SUFFIXES or (side_of(relative) and (suffix in CONFIG_SUFFIXES or pinned(text))):
        held.plain[relative.removeprefix("repo/")] = text
        return
    if path.name in NATIVE_FILES and path.parent == held.root and is_native(path, text):
        data = (
            json.loads(text)
            if path.suffix == ".json"
            else [json.loads(x) for x in text.splitlines() if x.strip()]
        )
        key = (
            next((k for k, v in data.items() if isinstance(v, list)), None)
            if isinstance(data, dict)
            else None
        )
        into.native[path.name] = list(data[key]) if key else data if isinstance(data, list) else []
        into.native_keys[path.name] = key or ""
        return
    try:
        rows = rows_of(path, text)
    except (ValueError, csv.Error) as error:
        into.notes.append(f"{relative}: unreadable ({type(error).__name__}), skipped")
        return
    whole: Any = json.loads(text) if suffix == ".json" else None
    if whole and is_dbt_results(whole):
        dbt_results(whole, relative, into)
        return
    if whole and is_dbt_manifest(whole):
        dbt_manifest(whole, relative, into)
        return
    if rows and is_openlineage(rows):
        openlineage(rows, relative, into)
        return
    kind = (warehouse_kind(rows) or kind_of_rows(rows)) if rows else None
    if kind == "cloud_logging" and rows:
        cloud_logging(audit_changes(rows, relative, into), relative, into)
    elif kind == "airflow" and rows:
        airflow(rows, relative, into)
    elif kind == "snowflake_tasks" and rows:
        snowflake_tasks(rows, relative, into)
    elif kind == "databricks_lineage" and rows:
        databricks_lineage(rows, relative, into)
    elif kind == "snowflake_queries" and rows:
        held.queries.append((relative, rows))
    elif kind == "bigquery_jobs" and rows:
        held.deferred.append((path, rows))
    elif rows is None and COMMIT.search(text):
        git_log(text, path, into)
    elif (
        rows is None
        and suffix in TEXT_SUFFIXES
        and text_log(text, path, into)
        or (data := document(path, text, rows)) is not None
        and generic(data, path.stem, into)
    ):
        pass
    elif suffix in CONFIG_SUFFIXES or pinned(text):
        held.plain[relative] = text
        held.unread[relative] = [*into.unread]
        into.unread.clear()
    elif not into.unread:
        into.notes.append(f"{relative}: format not recognised, not read")
    into.notes += into.unread
    into.unread.clear()


def collect(root: Path) -> Collected:
    into = Collected()
    held = Held(root)
    deferred, plain_files, unread = held.deferred, held.plain, held.unread
    for path in candidates(root, into.notes):
        relative = str(path.relative_to(root))
        try:
            text = decoded(path.read_bytes())
        except UnicodeDecodeError:
            into.notes.append(f"{relative}: not UTF-8 text, skipped")
            continue
        if path.name == "manifest.json":
            continue
        path, text, note = opened(path, text)
        if note:
            into.notes.append(f"{relative}: {note}")
        into.reading = relative
        known = len(into.runs)
        try:
            read_file(path, relative, text, into, held)
        except (ValueError, TypeError, KeyError, IndexError, AttributeError, csv.Error) as error:
            into.unread.clear()
            into.notes.append(
                f"{relative}: read only in part, its layout is damaged ({type(error).__name__})"
            )
        for run in into.runs[known:]:
            run["read_from"] = relative
    for relative, rows in held.queries:
        snowflake_queries(rows, relative, into)
    settle_wrappers(into)
    settle_runs(into)
    airflow_tasks = {r["task"] for r in into.runs}
    for path, rows in deferred:
        bigquery_jobs(rows, str(path.relative_to(root)), into, airflow_tasks)
    compared = config_pairs(plain_files, into)
    for relative in plain_files:
        if Path(relative).suffix.lower() not in CODE_SUFFIXES and relative not in compared:
            into.reading = relative
            data = parsed(Path(relative), plain_files[relative])
            if relative in unread:
                into.notes += unread[relative] or [f"{relative}: format not recognised, not read"]
            elif not generic(data, Path(relative).stem, into):
                into.notes.append(f"{relative}: no matching earlier or later copy to compare, not read")
            into.unread.clear()
    into.code = code_files(plain_files, into)
    into.code |= {k: v for k, v in patched_code(into).items() if k not in into.code}
    settle_uses(into)
    settle_logs(into)
    settle_writers(plain_files, into)
    settle_schemas(into)
    settle_targets(into)
    settle_assets(into)
    settle_batches(into)
    settle_measures(into)
    settle_jobs(into)
    return into


def settle_jobs(into: Collected) -> None:
    for run in into.runs:
        if run.get("warehouse_job_id") or not run.get("started_at"):
            continue
        started, ended = parse_ts(run["started_at"]), parse_ts(run.get("ended_at") or run["started_at"])
        matching_jobs = {
            j["job_id"]
            for j in into.jobs
            if j["task"] == run["task"]
            and j.get("created_at")
            and started <= parse_ts(j["created_at"]) <= ended
            and all(j.get(key) is None or j.get(key) == run.get(key) for key in ("project", "environment"))
        }
        if len(matching_jobs) == 1:
            run["warehouse_job_id"] = matching_jobs.pop()


def written(text: str, path: Path, into: Collected, plain_files: dict[str, str]) -> None:
    prose, parts = document_parts(text)
    for number, (heading, language, body) in enumerate(parts):
        name = f"{path.stem}/{heading}"
        if language == "table":
            read = generic(body, heading, into)
        elif is_diff(body):
            patch(body, f"{name}.patch", into)
            read = True
        elif language in {"json", "yaml", "yml", "toml"}:
            read = generic(parsed(Path(f"{heading}.{language}"), body), heading, into)
        elif language in {"sql", "python", "py"}:
            plain_files[f"{heading}_{number}.{'sql' if language == 'sql' else 'py'}"] = body
            read = True
        else:
            read = airflow_log(body, name, into) or bool(text_log(body, Path(heading), into))
        if not read:
            into.notes.append(
                f"{path.name}, {heading.replace('_', ' ')}: not recognised as evidence, not read"
            )
        into.unread.clear()
    into.readme = f"{into.readme}\n{prose}".strip()


TABLE_SAID = re.compile(r"(?i)\btable\W{1,3}(?:[\w-]+[:.])?([a-z_]\w*\.[a-z_][\w$]*)")


def only_table(into: Collected) -> str | None:
    failed = [str(r.get("error") or "") for r in into.runs if r["status"] == "failed"]
    said = " ".join([*failed, *(str(e["message"]) for e in into.logs if e["severity"] in ERROR_LEVELS)])
    named = {m[1] for m in TABLE_SAID.finditer(said)}
    tables = named or {n for n, kind in into.assets.items() if kind == "table"}
    return tables.pop() if len(tables) == 1 else None


def settle_schemas(into: Collected) -> None:
    for relative, table, columns in into.undated:
        at = ordered_by_name(relative, into)
        table = table or only_table(into) or ""
        if not table:
            into.notes.append(f"{relative}: a list of columns, but no record says of which table, not used")
            continue
        known = {plain(n): n for n in into.assets}
        known |= {plain(n.split(".")[-1]): n for n in sorted(into.assets) if "." in n}
        name = known.get(plain(table), table)
        if at is None:
            into.notes.append(
                f"{relative}: schema of {name} has no capture time and cannot be ordered, not used"
            )
            continue
        into.asset(name, "table")
        into.native_keys.setdefault("schema_snapshots.json", "snapshots")
        into.native.setdefault("schema_snapshots.json", []).append(
            {"table": name, "captured_at": at, "version": Path(relative).stem, "columns": columns}
        )
        into.notes.append(f"{relative}: no capture time inside; ordered at {at} by its file name")


SAME_START = timedelta(seconds=90)


def settle_runs(into: Collected) -> None:
    kept: list[dict[str, Any]] = []
    for run in into.runs:
        twin = next(
            (
                k
                for k in kept
                if k["task"] == run["task"]
                and k["status"] == run["status"]
                and k["attempt"] == run["attempt"]
                and all(k.get(key) == run.get(key) for key in ("project", "environment", "batch", "backfill"))
                and k["read_from"] != run["read_from"]
                and k.get("started_at")
                and run.get("started_at")
                and abs(parse_ts(k["started_at"]) - parse_ts(run["started_at"])) <= SAME_START
            ),
            None,
        )
        if twin is None:
            kept.append(run)
            continue
        said = max((str(r.get("error") or "") for r in (twin, run)), key=len)
        whole = twin["pipeline"] if twin["pipeline"] != twin["task"] else run["pipeline"]
        for key, item in run.items():
            twin[key] = item if twin.get(key) is None else twin[key]
        twin |= {"error": said or None, "pipeline": whole}
        into.notes.append(
            f"{run['read_from']}: a run of {run['task']} is also in {twin['read_from']}, kept once"
        )
    for run in kept:
        run.pop("read_from", None)
    into.runs[:] = kept


PROCESS_LOG = re.compile(
    r"(?i)^(?:driver|executor|worker|stdout|stderr|std|out|err|errors?|failures?|logs?|main|output|console|app|application|job|run|task|pod|container)(?:[_\-.]?\d+)?$"
)


TOOL_LOG = re.compile(
    r"(?i)^(?:spark|yarn|flink|beam|dataflow|dataproc|emr|glue|databricks|k8s|kube|airflow|dbt|hadoop|hive|presto|trino|python|java)"
    r"(?:[_\-. ](?:driver|executor|worker|std(?:out|err)|application|app|job|task|run|pod|container|logs?|output))*(?:[_\-. ]?\d+)*$"
)


def tasks_named(lines: list[dict[str, Any]], into: Collected) -> set[str]:
    text = "\n".join(str(e["message"]) for e in lines)
    return {r["task"] for r in into.runs if re.search(rf"(?<![\w.\-]){re.escape(r['task'])}(?![\w\-])", text)}


def adopt(lines: list[dict[str, Any]], name: str, task: str, into: Collected, why: str) -> None:
    for entry in lines:
        entry["service"] = task
    into.assets.pop(name, None)
    into.notes.append(f"{name}: read as the log of {task}, because {why}")


def settle_logs(into: Collected) -> None:
    known = {plain(r[k]) for r in into.runs for k in ("task", "pipeline")}
    for name in {str(e["service"]) for e in into.logs}:
        lines = [e for e in into.logs if e["service"] == name]
        if plain(name) in known:
            continue
        if not PROCESS_LOG.match(name):
            named = tasks_named(lines, into)
            if len(named) == 1 and TOOL_LOG.match(name):
                adopt(lines, name, named.pop(), into, "the log's lines name only that task")
            continue
        first, last = min(str(e["ts"]) for e in lines), max(str(e["ts"]) for e in lines)
        during = {
            r["task"]
            for r in into.runs
            if r.get("started_at")
            and str(r["started_at"]) <= last
            and first <= str(r.get("ended_at") or last)
        }
        if len(during) != 1:
            continue
        [task] = during
        adopt(lines, name, task, into, f"the log names no job; it was written while {task} ran")


def settle_uses(into: Collected) -> None:
    tasks = {r["task"] for r in into.runs} | {r["pipeline"] for r in into.runs}
    changed = {str(d["target"]) for d in into.deployments if d.get("target")} - tasks
    for source, rows in into.relations:
        found = 0
        for row in rows:
            named = {v for v in row.values() if isinstance(v, str)}
            for user in sorted(tasks & named):
                for used in sorted(changed & named):
                    into.asset(used, "service")
                    into.edge(used, user, "control", None)
                    found += 1
        note = f"read as what each task uses, {found} links" if found else "no known kind of record, not read"
        into.notes.append(f"{source}: {note}")


def mentioned(text: str, into: Collected) -> str | None:
    failed = {r["task"] for r in into.runs if r["status"] == "failed"}
    tasks = {r["task"] for r in into.runs}
    for names in (failed, tasks, {r["pipeline"] for r in into.runs}, set(into.assets)):
        found = [n for n in names if re.search(rf"(?<![\w.\-]){re.escape(n)}(?![\w\-])", text)]
        if found:
            return max(found, key=lambda n: (len(n), n))
    return None


def document(path: Path, text: str, rows: list[Any] | None) -> Any:
    if path.suffix.lower() == ".json":
        return json.loads(text)
    if rows is not None:
        return rows
    return parsed(path, text) if path.suffix.lower() in {".yaml", ".yml", ".toml"} else None


def settle_batches(into: Collected) -> None:
    runs = into.runs
    if all(r.get("batch") for r in runs):
        return
    shift = timedelta(days=1) if dated_the_day_before(into) else timedelta(0)
    starts: dict[str, list[datetime]] = {}
    for run in runs:
        if run.get("started_at"):
            starts.setdefault(run["task"], []).append(parse_ts(run["started_at"]))
    gaps = [
        (b - a).total_seconds()
        for times_of in starts.values()
        for a, b in pairwise(sorted(times_of))
        if (b - a).total_seconds() >= 600
    ]
    usual = median(gaps) if gaps else 86400.0
    for run in runs:
        if run.get("batch") or not run.get("started_at"):
            continue
        begun = parse_ts(run["started_at"])
        if usual >= 72000:
            begun = begun.replace(hour=0, minute=0, second=0, microsecond=0) - shift
        elif usual >= 3000:
            begun = begun.replace(minute=0, second=0, microsecond=0)
        else:
            begun = begun.replace(second=0, microsecond=0)
        run["batch"] = iso(begun)


def dated_the_day_before(into: Collected) -> bool:
    days = [str(m["sampled_at"]) for m in into.native.get("metrics.json", [])]
    starts = [str(r["started_at"]) for r in into.runs if r.get("started_at")]
    if not days or not starts or not all(d.endswith("T00:00:00Z") for d in days):
        return False
    behind = parse_ts(max(starts)[:10]) - parse_ts(max(days))
    if behind != timedelta(days=1):
        return False
    into.notes.append(
        "the measurements are dated a day before the runs, so each run is given the day before as its batch"
    )
    return True


def settle_measures(into: Collected) -> None:
    taken = into.native.get("metrics.json", [])
    done = [r for r in into.runs if r["status"] == "success" and r.get("ended_at") and r.get("batch")]
    if not taken or not done or not all(str(m["sampled_at"]).endswith("T00:00:00Z") for m in taken):
        return
    day = timedelta(days=1)
    if any(parse_ts(r["started_at"]) - parse_ts(r["batch"]) < day for r in done if r.get("started_at")):
        return
    writers: dict[str, set[str]] = {}
    for writer, table in into.edges:
        writers.setdefault(table, set()).add(writer)
    for sample in taken:
        batch = str(sample["sampled_at"])[:10]
        ends = [
            str(r["ended_at"])
            for r in done
            if r["task"] in writers.get(sample["asset"], ()) and str(r["batch"])[:10] == batch
        ]
        sample["sampled_at"] = max(ends) if ends else iso(parse_ts(batch) + day)


def settle_assets(into: Collected) -> None:
    tasks, pipelines = {r["task"] for r in into.runs}, {r["pipeline"] for r in into.runs}
    services = {e["service"] for e in into.logs}
    into.assets |= {n: "pipeline" for n in pipelines - tasks} | {n: "task" for n in tasks}
    ends = {n for edge in into.edges for n in edge}
    sources = {before for before, _ in into.edges}
    for name in ends - set(into.assets):
        kind = "dashboard" if CONSUMER.search(name) and name not in sources else "table"
        into.asset(name, "service" if name in services else kind)
    known = {plain(n): n for n in into.assets}
    for alert in into.native.get("alerts.json", []):
        resource = alert.get("resource")
        if not isinstance(resource, dict) or resource.get("type"):
            continue
        stated = str(resource.get("name") or "")
        name = (
            known.get(plain(stated))
            or mentioned(f"{stated} {alert.get('message')}", into)
            or stated
            or "unknown"
        )
        alert["resource"] = {"name": name, "type": into.assets.get(name, "unknown")}


def latest_failure(into: Collected) -> dict[str, Any] | None:
    failed = [r for r in into.runs if r["status"] == "failed" and (r.get("ended_at") or r.get("started_at"))]
    if failed:
        run = max(failed, key=lambda r: r.get("ended_at") or r["started_at"])
        when = run.get("ended_at") or run["started_at"]
        return {
            "rule": "task_failed",
            "resource": {"name": run["task"], "type": "task"},
            "fired_at": when,
            "message": f"{run['task']} run {run['run_id']} ended with status failed",
        }
    errors = Counter(
        e["service"]
        for e in into.logs
        if e.get("ts") and (e.get("severity") in ERROR_LEVELS or (e.get("status") or 0) >= 500)
    )
    if errors:
        service = errors.most_common(1)[0][0]
        last = max(e["ts"] for e in into.logs if e["service"] == service and e.get("ts"))
        return {
            "rule": "error_logs",
            "resource": {"name": service, "type": "service"},
            "fired_at": last,
            "message": f"{service} logged {errors[service]} error entries",
        }
    return None


def native_failure(into: Collected) -> dict[str, Any] | None:
    rows = [r for r in into.native.get("pipeline_runs.json", []) if isinstance(r, dict)]
    failed = [r for r in rows if r.get("status") == "failed" and r.get("task") and instant(r)]
    if not failed:
        return None
    run = max(failed, key=lambda r: parse_ts(str(instant(r))))
    return {
        "rule": "task_failed",
        "resource": {"name": str(run["task"]), "type": "task"},
        "fired_at": str(instant(run)),
        "message": f"{run['task']} run {run.get('run_id')} ended with status failed",
    }


def instant(run: dict[str, Any]) -> str | None:
    return next((s for k in ("ended_at", "started_at") if (s := timestamp(run.get(k)))), None)


def reported(into: Collected, latest_record: str | None = None) -> dict[str, Any] | None:
    if not into.readme:
        return None
    entries, _ = log_entries(into.readme)
    said = SPOKEN_TIME.search(into.readme)
    fired = entries[0]["ts"] if entries else timestamp(said.group()) if said else None
    fired = fired or (into.told_at[-1] if into.told_at else None)
    if fired is None and latest_record:
        fired = latest_record
        into.notes.append("the description gives no date, so the time of the latest record is used")
    if fired is None:
        return None
    names = known_names(into)
    name = mentioned(into.readme, into) or subject(into.readme, names, failed_names(into))
    title = next((line.strip("# ").strip() for line in into.readme.splitlines() if line.strip("# ")), "")
    return {
        "rule": "reported",
        "resource": {"name": name or "unknown", "type": names.get(name or "", "unknown")},
        "fired_at": fired,
        "message": title,
        **({"severity": into.told_severity} if into.told_severity else {}),
    }


def reported_or_failed(into: Collected, latest_record: str) -> dict[str, Any] | None:
    told, failure = reported(into, latest_record), native_failure(into)
    if told is None or failure is None:
        return told or failure
    if told["resource"]["name"] != "unknown":
        return told
    into.notes.append(
        "the description names no component that the records know, so the latest failure in the records is"
        " investigated instead"
    )
    return failure


def placed(alert: dict[str, Any], into: Collected) -> dict[str, Any]:
    resource = alert.get("resource") or {}
    if resource.get("name") not in (None, "", "unknown"):
        return alert
    names, failed = known_names(into), failed_names(into)
    name = subject(str(alert.get("message") or ""), names, failed)
    if name:
        into.notes.append(f"the report was matched to {name} by its words")
        return {**alert, "resource": {"name": name, "type": names[name]}}
    failure = latest_failure(into) or native_failure(into)
    if failure is None:
        into.notes.append("the report names no component that the records know, and no failure is on record")
        return alert
    into.notes.append(
        "the report names no component that the records know, so the latest failure in the records is"
        " investigated instead"
    )
    return {**alert, "resource": failure["resource"]}


def alert_for(into: Collected, resource: str | None, cutoff: str, said: bool = False) -> dict[str, Any]:
    if resource:
        found: dict[str, Any] = {
            "rule": "operator_report",
            "resource": {"name": resource, "type": into.assets.get(resource, "unknown")},
            "fired_at": cutoff,
            "message": f"operator reported a problem with {resource}",
        }
    else:
        chosen = (None if said else latest_failure(into)) or reported_or_failed(into, cutoff)
        if chosen is None:
            raise IngestError(
                "no alert, failed run or error log found; name the affected resource with --resource"
            )
        found = chosen
    notes = " ".join(into.readme.split())[:1500]
    return {
        "alert_id": "imported-1",
        "source_event_id": "import",
        "threshold": "reported at import",
        "environment": "unknown",
        **found,
        "message": found["message"] + (f". Operator notes: {notes}" if notes else ""),
    }


def times(into: Collected) -> list[str]:
    values = [r.get(k) for r in into.runs for k in ("started_at", "ended_at")]
    values += [j.get(k) for j in into.jobs for k in ("created_at", "ended_at")]
    values += [e.get("ts") for e in into.logs] + [d.get("deployed_at") for d in into.deployments]
    mapping = load_mappings(get_settings().bundles.mappings_dir).get(SUPPORTED_SCHEMAS[0])
    for source in mapping.sources if mapping else []:
        for row in into.native.get(source["file"], []):
            values += [get_path(row, source[k]) for k in ("event_time", "observed_time") if k in source]
    return [v for v in values if isinstance(v, str)]


def latest(stamps: list[str]) -> str:
    return iso(max(parse_ts(s) for s in stamps))


def write_json(path: Path, key: str, rows: list[Any]) -> None:
    if path.suffix == ".jsonl":
        path.write_text("".join(json.dumps(row, default=str) + "\n" for row in rows), newline="\n")
        return
    path.write_text(json.dumps({key: rows} if key else rows, indent=1, default=str) + "\n", newline="\n")


def convert(
    source: Path,
    target: Path,
    resource: str | None = None,
    alert: dict[str, Any] | None = None,
    related: list[dict[str, Any]] | None = None,
    watching: bool = False,
    said: str | None = None,
) -> dict[str, Any]:
    source = source.resolve()
    if not source.is_dir():
        raise IngestError(f"{source} is not a folder")
    if target.exists():
        shutil.rmtree(target)
    if is_bundle(source) and not said:
        shutil.copytree(source, target, symlinks=False, ignore=shutil.ignore_patterns(".*"))
        if alert is not None:
            existing = json.loads((target / "alerts.json").read_text()).get("alerts", [])
            event = alert.get("source_event_id")
            kept = [a for a in existing if event is None or a.get("source_event_id") != event]
            write_json(target / "alerts.json", "alerts", [*kept, *(related or []), alert])
        return dict(json.loads((target / "manifest.json").read_text()))
    into = collect(source)
    stamps = times(into)
    native_alerts = into.native.pop("alerts.json", [])
    if said:
        native_alerts, into.readme = [], said.strip()
    if not stamps and alert is None and into.readme and not reported(into):
        into.told_at.append(iso(utcnow()))
        into.notes.append(
            "neither the description nor any record gives a time, so the time of import is used"
        )
    told = alert or reported(into)
    if not stamps and told is None:
        raise IngestError("no timestamped record found in any recognised file")
    cutoff = latest(stamps) if stamps else str(told["fired_at"]) if told else ""
    if watching:
        alerts = native_alerts
    elif alert is not None:
        event = alert.get("source_event_id")
        kept = [a for a in native_alerts if event is None or a.get("source_event_id") != event]
        alerts = [*kept, *(related or []), placed(alert, into)]
    else:
        alerts = native_alerts or [alert_for(into, resource, cutoff, bool(said))]
        named = alerts[-1].get("resource") or {}
        if native_alerts and named.get("type") == "unknown" and (failure := latest_failure(into)):
            into.notes.append(
                f"the alert names {named.get('name')}, which no other record mentions; the latest failure in the"
                " records is investigated instead"
            )
            alerts.append({**alert_for(into, None, cutoff), **failure})
            alerts[-1]["message"] += f". Reported alert: {alerts[-2].get('message')}"
    target.mkdir(parents=True)
    merged = {
        "pipeline_runs.json": ("runs", into.runs),
        "warehouse_jobs.json": ("jobs", into.jobs),
        "deployments.json": ("deployments", into.deployments),
        "lineage.json": ("edges", list(into.edges.values())),
        "catalog.json": (
            "assets",
            [
                {"name": n, "type": t, **{k: v for k, v in into.details.get(n, {}).items() if v}}
                for n, t in sorted(into.assets.items())
            ],
        ),
        "alerts.json": ("alerts", alerts),
        "api_attempts.jsonl": ("", into.logs),
    }
    for name, rows in into.native.items():
        key, extra = merged.get(name, (into.native_keys[name], []))
        merged[name] = (key or into.native_keys[name], [*rows, *extra])
    for name, (key, rows) in merged.items():
        if rows:
            write_json(target / name, key, rows)
    if holds_revisions(source):
        shutil.copytree(source / "repo", target / "repo", symlinks=False)
    for name, text in into.code.items():
        code_path = target / "repo" / name
        code_path.parent.mkdir(parents=True, exist_ok=True)
        code_path.write_text(text, newline="\n")
    environments = {str(a["environment"]) for a in alerts if a.get("environment") not in (None, "unknown")}
    manifest = {
        "schema": SUPPORTED_SCHEMAS[0],
        "scenario_id": "import-" + hashlib.sha256(str(source).encode()).hexdigest()[:10],
        "environment": next(iter(environments)) if len(environments) == 1 else "unknown",
        "project": ", ".join(sorted(into.projects)) or "unknown",
        "data_cutoff": latest([cutoff, *(a["fired_at"] for a in alerts)]),
        "primary_alert": alerts[-1].get("alert_id") if alerts else None,
        "import_notes": into.notes,
    }
    (target / "manifest.json").write_text(json.dumps(manifest, indent=1) + "\n", newline="\n")
    return manifest

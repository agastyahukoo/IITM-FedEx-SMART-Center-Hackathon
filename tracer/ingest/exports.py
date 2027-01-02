import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from tracer.common.levels import ERROR_LEVELS
from tracer.common.readings import outcome, timestamp
from tracer.ingest.formats import (
    COMMIT,
    GENERIC_LOG_NAMES,
    NAME_STATUS,
    Collected,
    git_date,
    log_entries,
)

Row = dict[str, Any]
Change = tuple[str, str | None, str | None]


def dbt_name(unique_id: str) -> str:
    parts = unique_id.split(".")
    return ".".join(parts[2:]) if parts[0] == "source" else parts[2] if len(parts) > 2 else parts[-1]


def is_dbt_results(data: Any) -> bool:
    rows = data.get("results") if isinstance(data, dict) else None
    return (
        isinstance(rows, list) and bool(rows) and all("unique_id" in r for r in rows if isinstance(r, dict))
    )


def dbt_results(data: Row, source: str, into: Collected) -> None:
    metadata = data.get("metadata") or {}
    written = timestamp(metadata.get("generated_at"))
    for index, row in enumerate(data["results"]):
        parts = str(row["unique_id"]).split(".")
        timing = [t for t in row.get("timing") or [] if isinstance(t, dict)]
        begun = [t for t in (timestamp(t.get("started_at")) for t in timing) if t]
        ended = [t for t in (timestamp(t.get("completed_at")) for t in timing) if t]
        name, status = dbt_name(str(row["unique_id"])), outcome(row.get("status"))
        if not begun and written is None:
            continue
        into.runs.append(
            {
                "run_id": f"{metadata.get('invocation_id') or source}:{index}",
                "pipeline": parts[1] if len(parts) > 2 else "dbt",
                "batch": None,
                "task": name,
                "status": status,
                "attempt": 1,
                "started_at": min(begun) if begun else written,
                "ended_at": max(ended) if ended else written,
                "error": str(row.get("message") or "") if status == "failed" else None,
                "ran_inside": "dbt",
            }
        )
        into.asset(name, "task")
    into.notes.append(f"{source}: read as dbt run results")


def is_dbt_manifest(data: Any) -> bool:
    nodes = data.get("nodes") if isinstance(data, dict) else None
    return isinstance(nodes, dict) and any("depends_on" in n for n in nodes.values() if isinstance(n, dict))


def dbt_manifest(data: Row, source: str, into: Collected) -> None:
    for unique_id, node in data["nodes"].items():
        for parent in (node.get("depends_on") or {}).get("nodes") or []:
            into.edge(dbt_name(str(parent)), dbt_name(str(unique_id)), "data", None)
    into.notes.append(f"{source}: dependencies read from the dbt manifest")


def is_openlineage(rows: list[Any]) -> bool:
    return bool(rows) and all(
        isinstance(r, dict)
        and isinstance(r.get("job"), dict)
        and isinstance(r.get("run"), dict)
        and "eventType" in r
        for r in rows
    )


def openlineage(rows: list[Row], source: str, into: Collected) -> None:
    runs: dict[str, Row] = {}
    for row in rows:
        name, at = str(row["job"].get("name")), timestamp(row.get("eventTime"))
        run_id = str(row["run"].get("runId"))
        run = runs.setdefault(
            run_id,
            {
                "run_id": run_id,
                "pipeline": name.split(".")[0],
                "task": name.split(".")[-1],
                "status": "running",
            }
            | {"batch": None, "attempt": 1, "started_at": at, "ended_at": None, "error": None},
        )
        kind = str(row["eventType"]).upper()
        if kind in {"COMPLETE", "FAIL", "ABORT"}:
            run |= {"status": "success" if kind == "COMPLETE" else "failed", "ended_at": at}
        message = ((row["run"].get("facets") or {}).get("errorMessage") or {}).get("message")
        run["error"] = message or run["error"]
        for table in row.get("inputs") or []:
            into.asset(str(table.get("name")), "table")
            into.edge(str(table.get("name")), run["task"], "data", at)
        for table in row.get("outputs") or []:
            into.asset(str(table.get("name")), "table")
            into.edge(run["task"], str(table.get("name")), "data", at)
    for run in runs.values():
        into.runs.append(run)
        into.asset(run["task"], "task")
    into.notes.append(f"{source}: read as OpenLineage events")


TASK_ID = re.compile(r"\btask_id=([\w.\-]+)")
DAG_ID = re.compile(r"\bdag_id=([\w.\-]+)")
INSTANCE = re.compile(r"TaskInstance:?\s+([\w\-]+)\.([\w.\-]+)")
MARKED = re.compile(r"(?i)marking task as (success|failed|up_for_retry|skipped)")
LOGICAL = re.compile(r"\b(?:execution_date|logical_date|run_id)=(\S+)")
ATTEMPT = re.compile(r"(?i)\battempt=(\d+)|\bstarting attempt (\d+) of")
RUNS_AS = re.compile(r"[\w.\-]+@[\w.\-]*\bgserviceaccount\.com\b")
EXCEPTION = re.compile(r"(?i)(?:task failed with exception|exception raised)\W*(?=\S)")


def airflow_log(text: str, relative: str, into: Collected) -> bool:
    named = f"{relative}\n{text}"
    instance = INSTANCE.search(text)
    task = TASK_ID.search(named)
    if task is None and instance is None:
        return False
    entries, naive = log_entries(text)
    if not entries:
        return False
    dag = DAG_ID.search(named)
    name = task.group(1).strip(",.") if task else instance.group(2) if instance else ""
    pipeline = dag.group(1).strip(",.") if dag else instance.group(1) if instance else name
    marked = MARKED.findall(text)
    errors = [e for e in entries if e["severity"] in ERROR_LEVELS]
    said = max((EXCEPTION.sub("", e["message"]) for e in errors), key=len, default=None)
    status = outcome(marked[-1]) if marked else "failed" if errors else "success"
    logical = LOGICAL.search(text)
    accounts = set(RUNS_AS.findall(text))
    into.runs.append(
        {
            "run_id": f"{pipeline}.{name}:{entries[0]['ts']}",
            "pipeline": pipeline,
            "batch": timestamp(logical.group(1).strip(",")) if logical else None,
            "task": name,
            "status": "failed" if status == "up_for_retry" else status,
            "attempt": int(tried.group(1) or tried.group(2)) if (tried := ATTEMPT.search(named)) else 1,
            "started_at": entries[0]["ts"],
            "ended_at": entries[-1]["ts"],
            "error": said if status != "success" else None,
            **({"identity": accounts.pop()} if len(accounts) == 1 else {}),
        }
    )
    into.asset(name, "task")
    for number, entry in enumerate(entries, 1):
        into.logs.append(entry | {"service": name, "request_id": f"{relative}:{number}"})
    into.notes.append(
        f"{relative}: read as an Airflow task log"
        + ("; times without an offset read as UTC" if naive else "")
    )
    return True


def policy_deltas(entry: Any) -> list[Row]:
    if isinstance(entry, dict):
        found = [d for d in entry.get("bindingDeltas") or [] if isinstance(d, dict)]
        return found + [d for item in entry.values() for d in policy_deltas(item)]
    return [d for item in entry for d in policy_deltas(item)] if isinstance(entry, list) else []


def resource_of(path: str) -> str:
    parts = [p for p in re.sub(r"^//[^/]+/", "", path).split("/") if p]
    named = dict(zip(parts[::2], parts[1::2], strict=False)) if len(parts) % 2 == 0 else {}
    if "datasets" in named:
        inside = ".".join(n for n in (named["datasets"], named.get("tables")) if n)
        return f"{named['projects']}:{inside}" if named.get("projects") else inside
    return parts[-1] if parts else path


def scope_of(path: str) -> str | None:
    """How much a policy covers, from the last kind of thing its path names: a project, a dataset, a table."""
    parts = [p for p in re.sub(r"^//[^/]+/", "", path).split("/") if p]
    kind = parts[-2].removesuffix("s") if len(parts) >= 2 and len(parts) % 2 == 0 else None
    return kind if kind in {"project", "folder", "organization", "dataset", "table"} else None


def audit_changes(rows: list[Row], source: str, into: Collected) -> list[Row]:
    rest: list[Row] = []
    for index, row in enumerate(rows):
        deltas = policy_deltas(row)
        at = timestamp(row.get("timestamp") or row.get("receiveTimestamp"))
        if not deltas or at is None:
            rest.append(row)
            continue
        payload = row.get("protoPayload") or {}
        path = str(payload.get("resourceName") or "")
        resource, scope = resource_of(path), scope_of(path)
        for number, delta in enumerate(deltas):
            member = str(delta.get("member") or "").split(":", 1)[-1]
            into.deployments.append(
                {
                    "deploy_id": f"{source}:{index}:{number}",
                    "target": resource or member,
                    "kind": "identity",
                    "deployed_at": at,
                    "files": [],
                    "summary": f"{payload.get('methodName') or 'policy change'} on {resource}",
                    "identity": member,
                    "permission": str(delta.get("role") or ""),
                    "resource": resource or None,
                    **({"scope": scope} if scope else {}),
                    "change": "removed" if str(delta.get("action")).upper() == "REMOVE" else "added",
                }
            )
    if len(rest) < len(rows):
        into.notes.append(f"{source}: {len(rows) - len(rest)} policy changes read from the audit log")
    return rest


DIFF = re.compile(r"^(?:diff --git a/\S+ b/(\S+)|\+\+\+ (?:b/)?(\S+))", re.MULTILINE)
HUNK = re.compile(r"^@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@ ?(.*)$")
SETTING = re.compile(r"^\s*(?:-\s+)?\"?([A-Za-z_][\w.\-]*)\"?\s*(?:[:=]|==)\s*(\S.*?)\s*,?\s*$")
PLAN = re.compile(
    r"^\s*(?:[~+\-]\s+)?\"?([\w.\-]+)\"?\s*[=:]\s*\"?([^\"\n]*?)\"?\s*->\s*\"?([^\"\n#]*?)\"?\s*(?:#.*)?$"
)
PLAN_RESOURCE = re.compile(r"^\s*#\s+(\S+)\s+(?:will|must) be ", re.MULTILINE)
PATCH_START = re.compile(r"^From ([0-9a-f]{7,40}) ", re.MULTILINE)
CODE = {".sql", ".sqlx", ".py", ".scala", ".java", ".kt", ".js", ".ts", ".go", ".sh"}


@dataclass
class FileChange:
    path: str
    settings: list[Change] = field(default_factory=list)
    old: dict[int, str] = field(default_factory=dict)
    new: dict[int, str] = field(default_factory=dict)
    context: str = ""

    @property
    def is_code(self) -> bool:
        return Path(self.path).suffix.lower() in CODE


def is_diff(text: str) -> bool:
    return bool(DIFF.search(text)) and bool(re.search(r"^@@ -\d+", text, re.MULTILINE))


def file_changes(text: str) -> list[FileChange]:
    found: list[FileChange] = []
    old_at = new_at = 0
    for line in text.splitlines():
        if line.startswith(("diff --git", "+++ ")) and (m := DIFF.match(line)):
            path = m.group(1) or m.group(2)
            if not found or found[-1].path != path:
                found.append(FileChange(path))
            old_at = new_at = 0
        elif found and (hunk := HUNK.match(line)):
            old_at, new_at = int(hunk.group(1)), int(hunk.group(2))
            found[-1].context += f"\n{hunk.group(3)}"
        elif not found or not old_at or line.startswith(("---", "\\", "index ")):
            continue
        elif line.startswith("-"):
            found[-1].old[old_at] = line[1:]
            old_at += 1
        elif line.startswith("+"):
            found[-1].new[new_at] = line[1:]
            new_at += 1
        elif line.startswith(" ") or not line:
            found[-1].old[old_at] = found[-1].new[new_at] = line[1:]
            found[-1].context += f"\n{line[1:]}"
            old_at, new_at = old_at + 1, new_at + 1
        else:
            old_at = new_at = 0
    for change in found:
        if not change.is_code:
            before, after = settings_in(change.old), settings_in(change.new)
            change.settings = [
                (key, before.get(key), after.get(key))
                for key in dict.fromkeys([*before, *after])
                if before.get(key) != after.get(key)
            ]
    return found


def settings_in(lines: dict[int, str]) -> dict[str, str]:
    return {
        m.group(1): m.group(2).strip("\"'")
        for line in lines.values()
        if (m := SETTING.match(line)) and not line.lstrip().startswith(("#", "//"))
    }


def padded(lines: dict[int, str]) -> str:
    return "\n".join(lines.get(n, "") for n in range(1, max(lines, default=0) + 1)) + "\n"


def patch(text: str, relative: str, into: Collected) -> None:
    starts = [m.start() for m in PATCH_START.finditer(text)] or [0]
    for start, end in zip(starts, [*starts[1:], len(text)], strict=True):
        block = text[start:end]
        header = PATCH_START.match(block)
        dated = re.search(r"^Date:\s*(.+)$", block, re.MULTILINE)
        subject = re.search(r"^Subject:\s*(?:\[[^\]]*\]\s*)?(.+)$", block, re.MULTILINE)
        record_changes(
            file_changes(block),
            sha=header.group(1)[:12] if header else None,
            parent=None,
            date=git_date(dated.group(1)) if dated else None,
            summary=subject.group(1).strip() if subject else "",
            source=relative,
            into=into,
        )
    into.notes.append(f"{relative}: read as a patch")


def record_changes(
    changes: list[FileChange],
    *,
    sha: str | None,
    parent: str | None,
    date: str | None,
    summary: str,
    source: str,
    into: Collected,
) -> None:
    for change in changes:
        for setting, old, new in change.settings[:20]:
            into.deployments.append(
                {
                    "deploy_id": f"{sha or source}:{setting}",
                    "target": None,
                    "about": f"{change.path}\n{change.context}\n{summary}",
                    "kind": "config",
                    "revision": sha,
                    "deployed_at": date,
                    "files": [change.path],
                    "setting": setting,
                    "previous_value": old,
                    "new_value": new,
                    "summary": summary or f"{setting} changed in {change.path}",
                }
            )
        if change.is_code and (change.old or change.new):
            into.patched.append((change.path, sha, parent, padded(change.old), padded(change.new)))


def git_log(text: str, path: Path, into: Collected) -> None:
    named = path.stem.lower() in GENERIC_LOG_NAMES or re.fullmatch(r"[0-9a-f]{7,40}", path.stem.lower())
    repo = "" if named else path.stem
    starts = [m.start() for m in COMMIT.finditer(text)]
    commits: list[Row] = []
    for start, end in zip(starts, [*starts[1:], len(text)], strict=True):
        block = text[start:end]
        lines = block.splitlines()
        sha = lines[0].split()[1]
        top = [line for line in lines[1:] if ":" in line and not line.startswith((" ", "\t"))]
        headers = {k.strip(): v for k, v in (line.split(":", 1) for line in top) if " " not in k.strip()}
        said = " ".join(line.strip() for line in lines[1:] if line.startswith("    ") and line.strip())
        listed = [m.group("path") or m.group("stat") for line in lines[1:] if (m := NAME_STATUS.match(line))]
        date = git_date(headers.get("CommitDate") or headers.get("Date") or "")
        if date is None:
            into.notes.append(f"{path.name}: commit {sha[:12]} has no readable date and was skipped")
            continue
        changed = file_changes(block) if is_diff(block) else []
        files = list(dict.fromkeys([*listed, *(c.path for c in changed)]))
        commits.append(
            {"sha": sha[:12], "date": date, "summary": said[:600], "files": files, "changed": changed}
        )
    for index, commit in enumerate(commits):
        parent = commits[index + 1]["sha"] if index + 1 < len(commits) else None
        into.deployments.append(
            {
                "deploy_id": f"commit-{commit['sha']}",
                "target": repo or None,
                "about": "\n".join([*commit["files"], commit["summary"]]),
                "kind": "commit",
                "repo": repo or None,
                "revision": commit["sha"],
                "previous_revision": parent,
                "deployed_at": commit["date"],
                "files": commit["files"],
                "summary": commit["summary"],
            }
        )
        record_changes(
            commit["changed"],
            sha=commit["sha"],
            parent=parent,
            date=commit["date"],
            summary=commit["summary"],
            source=path.name,
            into=into,
        )
    if repo:
        into.asset(repo, "repository")
    into.notes.append(
        f"{path.name}: {len(commits)} commits read, commit times are not deployment times, authors are not kept"
    )


def is_plan(text: str) -> bool:
    return bool(PLAN_RESOURCE.search(text)) and " -> " in text


def terraform_plan(text: str, relative: str, into: Collected) -> None:
    resource = Path(relative).stem
    for line in text.splitlines():
        if heading := PLAN_RESOURCE.match(line):
            resource = heading.group(1)
        elif " -> " in line and (m := PLAN.match(line)) and "known after apply" not in line:
            into.deployments.append(
                {
                    "deploy_id": f"{relative}:{resource}:{m.group(1)}",
                    "target": None,
                    "about": f"{resource}\n{text[:4000]}",
                    "kind": "config",
                    "deployed_at": None,
                    "files": [relative],
                    "setting": m.group(1),
                    "previous_value": m.group(2),
                    "new_value": m.group(3),
                    "summary": f"{m.group(1)} on {resource} changes in {relative}",
                }
            )
    into.notes.append(f"{relative}: read as a Terraform plan; no record says when it was applied")

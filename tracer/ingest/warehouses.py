from typing import Any

from tracer.common.readings import timestamp
from tracer.ingest.formats import Collected

Row = dict[str, Any]
TASK_STATES = {
    "SUCCEEDED": "success",
    "FAILED": "failed",
    "FAILED_AND_AUTO_SUSPENDED": "failed",
    "CANCELLED": "cancelled",
    "SKIPPED": "skipped",
    "EXECUTING": "running",
    "SCHEDULED": "scheduled",
}
QUERY_STATES = {"SUCCESS": "DONE", "FAIL": "FAILED", "FAILED_WITH_ERROR": "FAILED"}
TASK_COLUMNS = {"name", "state", "scheduled_time", "completed_time"}
QUERY_COLUMNS = {"query_id", "execution_status", "start_time"}
LINEAGE_COLUMNS = {"source_table_full_name", "target_table_full_name", "event_time"}


def lowered(row: Row) -> Row:
    return {str(k).strip().lower(): v if v not in ("", "NULL") else None for k, v in row.items()}


def warehouse_kind(rows: list[Any]) -> str | None:
    sample = [r for r in rows[:20] if isinstance(r, dict)]
    keys = {str(k).strip().lower() for r in sample for k in r}
    if keys >= TASK_COLUMNS and keys & {"query_id", "run_id", "graph_run_group_id"}:
        return "snowflake_tasks"
    if keys >= QUERY_COLUMNS:
        return "snowflake_queries"
    if keys >= LINEAGE_COLUMNS:
        return "databricks_lineage"
    return None


def whole(value: Any, default: int) -> int:
    text = str(value or "")
    return int(text) if text.isdigit() else default


def snowflake_tasks(rows: list[Row], source: str, into: Collected) -> None:
    waiting = 0
    for raw in rows:
        row = lowered(raw)
        state = str(row.get("state") or "").upper()
        scheduled = timestamp(row.get("scheduled_time"))
        started = timestamp(row.get("query_start_time")) or scheduled
        if state == "SCHEDULED" or not row.get("name") or not started:
            waiting += 1
            continue
        name = str(row["name"])
        status = TASK_STATES.get(state, state.lower())
        message, code = row.get("error_message"), row.get("error_code")
        into.runs.append(
            {
                "run_id": str(row.get("run_id") or row.get("graph_run_group_id") or row.get("query_id")),
                "pipeline": ".".join(str(row[k]) for k in ("database_name", "schema_name") if row.get(k))
                or "snowflake",
                "batch": scheduled,
                "task": name,
                "status": status,
                "attempt": whole(row.get("attempt_number"), 1),
                "started_at": started,
                "ended_at": timestamp(row.get("completed_time")),
                "upstream_failed": [],
                "error": " ".join(str(p) for p in (code, message) if p) if status == "failed" else None,
                **({"warehouse_job_id": str(row["query_id"])} if row.get("query_id") else {}),
            }
        )
        into.asset(name, "task")
    into.notes.append(f"{source}: read as Snowflake task history")
    if waiting:
        into.notes.append(f"{source}: {waiting} task rows had not started and were left out")


def snowflake_queries(rows: list[Row], source: str, into: Collected) -> None:
    tasks = {str(r["warehouse_job_id"]): str(r["task"]) for r in into.runs if r.get("warehouse_job_id")}
    unlinked = 0
    for raw in rows:
        row = lowered(raw)
        task = tasks.get(str(row.get("query_id")))
        if task is None:
            unlinked += 1
            continue
        said = str(row.get("execution_status") or "").upper()
        state = QUERY_STATES.get(said, said)
        started = timestamp(row.get("start_time"))
        into.jobs.append(
            {
                "job_id": str(row["query_id"]),
                "task": task,
                "state": state,
                "created_at": started,
                "started_at": started,
                "ended_at": timestamp(row.get("end_time")),
                "error": {
                    "reason": str(row["error_code"]) if row.get("error_code") else None,
                    "message": row.get("error_message"),
                    "location": None,
                }
                if state == "FAILED"
                else None,
                "referenced_tables": [],
                "destination_table": None,
            }
        )
    into.notes.append(f"{source}: read as Snowflake query history; query text and user names are not kept")
    if unlinked:
        into.notes.append(f"{source}: {unlinked} queries belong to no listed task and were left out")


def databricks_lineage(rows: list[Row], source: str, into: Collected) -> None:
    for raw in rows:
        row = lowered(raw)
        ends = [row.get("source_table_full_name"), row.get("target_table_full_name")]
        for table in ends:
            if table:
                into.asset(str(table), "table")
        if all(ends):
            into.edge(str(ends[0]), str(ends[1]), "data", timestamp(row.get("event_time")))
    into.notes.append(f"{source}: read as Databricks table lineage")

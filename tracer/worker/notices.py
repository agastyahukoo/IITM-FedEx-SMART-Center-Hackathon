"""Leaves a note for each notification channel when a report is ready. The model service sends it."""

import json
from typing import Any

from sqlalchemy import Engine, text
from sqlalchemy.exc import SQLAlchemyError

from tracer.common.logging import get_logger
from tracer.db.access import as_run

QUIET = {"FALSE_ALARM", "RECOVERED"}
log = get_logger("worker")


def told(package: dict[str, Any], project: str, environment: str) -> dict[str, Any]:
    """What a message may say. Every word comes from the report, which is already masked."""
    seen, found, advice = package["observation"], package["diagnosis"], package["recommendation"]
    return {
        "verdict": seen["verdict"],
        "component": seen["locations"].get("first_failing_component"),
        "severity": seen["severity"]["level"],
        "cause": found["root_cause_statement"],
        "confidence": found["cause_grade"],
        "next_step": advice.get("description") or "",
        "project": project,
        "environment": environment,
        "revision": package["identity"]["revision"],
    }


def leave_notices(engine: Engine, run_id: str, lease: str) -> int:
    """One note for each channel that wants this report. A problem here never fails the run."""
    try:
        with as_run(engine, run_id, lease).begin() as connection:
            row = connection.execute(
                text(
                    "select p.content, i.incident_id, i.project_scope, i.environment from packages p"
                    " join incidents i using (incident_id) where p.run_id = :r"
                ),
                {"r": run_id},
            ).first()
            if row is None:
                return 0
            body = told(row[0], row[2], row[3])
            wanted = [
                c
                for c in connection.execute(
                    text("select channel_id, project_scope, when_to_send from notify_channels")
                ).all()
                if c[1] in (None, row[2]) and (c[2] == "all" or body["verdict"] not in QUIET)
            ]
            for channel in wanted:
                connection.execute(
                    text(
                        "insert into notices (channel_id, run_id, incident_id, body)"
                        " values (:c, :r, :i, cast(:b as jsonb)) on conflict do nothing"
                    ),
                    {"c": channel[0], "r": run_id, "i": row[1], "b": json.dumps(body)},
                )
            return len(wanted)
    except (SQLAlchemyError, KeyError) as error:
        log.warning("notices_not_left", run_id=run_id, reason=type(error).__name__)
        return 0

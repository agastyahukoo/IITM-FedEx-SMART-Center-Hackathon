import json
import secrets
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import Connection, Engine, text

LEASE_SECONDS = 90


class LeaseLost(Exception):
    pass


@dataclass
class ClaimedRun:
    run_id: str
    incident_id: str
    data_cutoff: datetime
    deadline: datetime
    lease_token: str
    last_complete_stage: str | None
    state: dict[str, Any]
    budget_state: dict[str, Any]
    parent_run_id: str | None
    follow_up_question: str | None
    resumed: bool


def claim_run(engine: Engine, ttl: int = LEASE_SECONDS) -> ClaimedRun | None:
    token = secrets.token_urlsafe(16)
    with engine.begin() as connection:
        row = connection.execute(
            text(
                "update runs set status = 'running', lease_token = :t, lease_expires_at = now() + make_interval(secs => :ttl)"
                " where run_id = (select run_id from runs where status = 'queued'"
                " or (status = 'running' and lease_expires_at < now())"
                " order by created_at for update skip locked limit 1)"
                " returning run_id, incident_id, data_cutoff, deadline, last_complete_stage, state, budget_state,"
                " parent_run_id, follow_up_question, (last_complete_stage is not null) as resumed"
            ),
            {"t": token, "ttl": ttl},
        ).first()
        if row is None:
            return None
        connection.execute(
            text(
                "update incidents set status = 'investigating' where incident_id = :i and status in ('queued', 'awaiting_review', 'investigating')"
            ),
            {"i": row[1]},
        )
    return ClaimedRun(
        row[0],
        row[1],
        row[2],
        row[3],
        token,
        row[4],
        row[5] or {},
        row[6] or {},
        row[7],
        row[8],
        bool(row[9]),
    )


def renew_lease(engine: Engine, run_id: str, token: str, ttl: int = LEASE_SECONDS) -> None:
    with engine.begin() as connection:
        updated = connection.execute(
            text(
                "update runs set lease_expires_at = now() + make_interval(secs => :ttl)"
                " where run_id = :r and lease_token = :t and status = 'running' and lease_expires_at > now()"
            ),
            {"r": run_id, "t": token, "ttl": ttl},
        ).rowcount
    if updated != 1:
        raise LeaseLost(run_id)


def close_run(engine: Engine, run_id: str, token: str, status: str, incident_status: str) -> None:
    with engine.begin() as connection:
        connection.execute(
            text(
                "with closed as (update runs set status = :s, lease_token = null, lease_expires_at = null"
                " where run_id = :r and lease_token = :t returning incident_id)"
                " update incidents set status = :i where incident_id in (select incident_id from closed)"
            ),
            {"s": status, "r": run_id, "t": token, "i": incident_status},
        )


def assert_lease(connection: Connection, run_id: str, token: str) -> None:
    held = connection.execute(
        text("select 1 from runs where run_id = :r and lease_token = :t and lease_expires_at > now()"),
        {"r": run_id, "t": token},
    ).first()
    if held is None:
        raise LeaseLost(run_id)


def commit_stage(
    engine: Engine,
    run: ClaimedRun,
    stage: str,
    state: dict[str, Any],
    budget_state: dict[str, Any],
    event: dict[str, Any],
) -> None:
    with engine.begin() as connection:
        assert_lease(connection, run.run_id, run.lease_token)
        connection.execute(
            text(
                "update runs set state = cast(:s as jsonb), budget_state = cast(:b as jsonb), last_complete_stage = :g,"
                " stage = :g where run_id = :r and lease_token = :t"
            ),
            {
                "s": json.dumps(state, default=str),
                "b": json.dumps(budget_state),
                "g": stage,
                "r": run.run_id,
                "t": run.lease_token,
            },
        )
        next_seq = connection.execute(
            text("update runs set next_seq = next_seq + 1 where run_id = :r returning next_seq - 1"),
            {"r": run.run_id},
        ).scalar_one()
        connection.execute(
            text(
                "insert into run_events (run_id, seq, ts, stage, type, payload) values (:r, :q, now(), :g, 'stage_completed', cast(:p as jsonb))"
            ),
            {"r": run.run_id, "q": next_seq, "g": stage, "p": json.dumps(event, default=str)},
        )

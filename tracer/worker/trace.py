import json
from dataclasses import dataclass
from typing import Any

from sqlalchemy import Engine, text

from tracer.common.timeutil import utcnow
from tracer.db.queue import LeaseLost
from tracer.domain.trace import TRACE_EVENT_TYPES
from tracer.worker.privacy import screen


@dataclass
class TraceWriter:
    engine: Engine
    run_id: str
    lease_token: str
    stage: str = "observe"

    def emit(self, event_type: str, **fields: Any) -> int:
        if event_type not in TRACE_EVENT_TYPES:
            raise ValueError(f"unknown trace event type {event_type}")
        said = json.loads(json.dumps({k: v for k, v in fields.items() if v is not None}, default=str))
        payload = screen(said, [])
        with self.engine.begin() as connection:
            seq = connection.execute(
                text(
                    "update runs set next_seq = next_seq + 1 where run_id = :r and lease_token = :t"
                    " and lease_expires_at > now() returning next_seq - 1"
                ),
                {"r": self.run_id, "t": self.lease_token},
            ).scalar_one_or_none()
            if seq is None:
                raise LeaseLost(self.run_id)
            connection.execute(
                text(
                    "insert into run_events (run_id, seq, ts, stage, type, payload)"
                    " values (:r, :q, :ts, :s, :y, cast(:p as jsonb))"
                ),
                {
                    "r": self.run_id,
                    "q": seq,
                    "ts": utcnow(),
                    "s": self.stage,
                    "y": event_type,
                    "p": json.dumps(payload),
                },
            )
        return int(seq)

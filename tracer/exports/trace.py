import json
from typing import Any

from sqlalchemy import Connection, text


def trace_ndjson(connection: Connection, run_id: str) -> str:
    rows = connection.execute(
        text("select seq, ts, stage, type, payload from run_events where run_id = :r order by seq"),
        {"r": run_id},
    ).all()
    lines = [
        json.dumps({**r[4], "seq": r[0], "ts": r[1].isoformat(), "stage": r[2], "type": r[3]}) for r in rows
    ]
    return "\n".join(lines) + "\n"


def usage_of(connection: Connection, run_id: str) -> dict[str, Any] | None:
    row = connection.execute(text("select data from usage where run_id = :r"), {"r": run_id}).first()
    return None if row is None else dict(row[0])

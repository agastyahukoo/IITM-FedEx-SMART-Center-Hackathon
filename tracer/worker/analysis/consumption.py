from datetime import datetime
from typing import Any

from tracer.common.timeutil import parse_ts

BAD = frozenset({"stale", "failed"})


def consumed_at(values: dict[str, Any]) -> datetime | None:
    at = values.get("last_run_at")
    return parse_ts(str(at)) if at else None


def confirms(values: dict[str, Any], since: datetime | None) -> bool:
    at = consumed_at(values)
    return values.get("last_run_status") in BAD and at is not None and since is not None and at >= since


def earlier_failure(values: dict[str, Any], since: datetime | None) -> str | None:
    if values.get("last_run_status") not in BAD or confirms(values, since):
        return None
    at = values.get("last_run_at") or "an unrecorded time"
    return f"its last consumption was {values['last_run_status']} at {at}, before the affected batch, so it does not show this failure"

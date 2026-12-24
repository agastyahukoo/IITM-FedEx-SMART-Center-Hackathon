from dataclasses import dataclass, field
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo


@dataclass(frozen=True)
class DeliveryPolicy:
    policy_id: str
    cadence_minutes: int
    grace_minutes: int
    timezone: str = "UTC"
    anchor: str = "00:00"
    maintenance: tuple[tuple[datetime, datetime], ...] = field(default_factory=tuple)


@dataclass(frozen=True)
class Lateness:
    policy_id: str
    expected_batch: datetime | None
    due_at: datetime | None
    observed_at: datetime
    last_published_batch: datetime | None
    batches_behind: int
    data_age_minutes: float | None
    minutes_past_deadline: float
    late: bool
    excused_by_maintenance: bool


def batch_times_before(policy: DeliveryPolicy, upto: datetime) -> list[datetime]:
    zone = ZoneInfo(policy.timezone)
    hour, minute = (int(part) for part in policy.anchor.split(":"))
    local = upto.astimezone(zone)
    anchor = local.replace(hour=hour, minute=minute, second=0, microsecond=0)
    step = timedelta(minutes=policy.cadence_minutes)
    if anchor > local:
        anchor -= timedelta(days=1)
    offset = (local - anchor) // step
    newest = anchor + step * offset
    return [newest - step * k for k in range(0, 12)]


def in_maintenance(policy: DeliveryPolicy, moment: datetime) -> bool:
    return any(start <= moment <= end for start, end in policy.maintenance)


def compute_lateness(
    policy: DeliveryPolicy, observed_at: datetime, last_published_batch: datetime | None
) -> Lateness:
    grace = timedelta(minutes=policy.grace_minutes)
    excused = False
    expected: datetime | None = None
    for candidate in batch_times_before(policy, observed_at):
        if candidate + grace > observed_at:
            continue
        if in_maintenance(policy, candidate):
            excused = True
            continue
        expected = candidate
        break
    if expected is None:
        return Lateness(
            policy.policy_id, None, None, observed_at, last_published_batch, 0, None, 0.0, False, excused
        )
    due = expected + grace
    behind = 0
    if last_published_batch is not None and last_published_batch < expected:
        behind = int((expected - last_published_batch) / timedelta(minutes=policy.cadence_minutes))
    elif last_published_batch is None:
        behind = 1
    late = last_published_batch is None or last_published_batch < expected
    age = (observed_at - last_published_batch).total_seconds() / 60 if last_published_batch else None
    past = max(0.0, (observed_at - due).total_seconds() / 60) if late else 0.0
    return Lateness(
        policy.policy_id, expected, due, observed_at, last_published_batch, behind, age, past, late, excused
    )

import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, time, timedelta, timezone, tzinfo
from functools import lru_cache
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from tracer.common.timeutil import iso, parse_ts
from tracer.domain.evidence import Evidence
from tracer.worker.analysis.runs import histories, moment
from tracer.worker.book import EvidenceBook

CLOCK = re.compile(r"^(\d{1,2}):(\d{2})(?::(\d{2}))?\s*(Z|UTC|[+\-]\d{2}:?\d{2})?$", re.IGNORECASE)
DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
A_DAY = timedelta(days=1)
LINKS = ("request_id", "trace_id")


@dataclass(frozen=True)
class Call:
    time: datetime
    status: int
    severity: str
    evidence_id: str
    service: str = ""
    request_id: str | None = None
    trace_id: str | None = None
    retry_of: str | None = None
    attempt: int | None = None
    latency_ms: float | None = None
    batch: str | None = None
    offset: str | None = None
    line: int | None = None

    @property
    def failed(self) -> bool:
        return self.status >= 400

    @property
    def succeeded(self) -> bool:
        return 200 <= self.status < 300


def number(value: Any) -> float | None:
    try:
        return float(value) if value is not None and not isinstance(value, bool) else None
    except (TypeError, ValueError):
        return None


def said(value: Any) -> str | None:
    return str(value) if value not in (None, "") else None


def calls_in(record: Evidence) -> list[Call]:
    v = record.values
    if record.event_time is None:
        return []
    samples = v.get("samples") if isinstance(v.get("samples"), list) else None
    lines = record.locator.get("indices") or []
    rows = samples or [{k: v.get(k) for k in (*LINKS, "retry_of", "attempt", "latency_ms")}] * int(
        number(v.get("count")) or 1
    )
    found = []
    for position, row in enumerate(rows):
        tries = number(row.get("attempt"))
        found.append(
            Call(
                parse_ts(row["time"]) if row.get("time") else record.event_time,
                int(number(v.get("status")) or 0),
                str(v.get("severity") or "").upper(),
                record.evidence_id,
                str(v.get("service") or ""),
                said(row.get("request_id")),
                said(row.get("trace_id")),
                said(row.get("retry_of")),
                int(tries) if tries is not None else None,
                number(row.get("latency_ms")),
                said(row.get("batch")) or said(v.get("batch")),
                record.original_offset,
                lines[position] if position < len(lines) else None,
            )
        )
    return found


def complete(record: Evidence) -> bool:
    return record.values.get("samples_complete", True) is not False


def in_order(calls: Iterable[Call]) -> list[Call]:
    return sorted(calls, key=lambda c: (c.time, c.line if c.line is not None else -1, c.evidence_id))


def same_batch(one: Call, other: Call) -> bool:
    return one.batch is None or other.batch is None or one.batch == other.batch


def repeats(later: Call, earlier: Call) -> bool:
    if later.service != earlier.service or not same_batch(later, earlier):
        return False
    if any(getattr(later, k) is not None and getattr(later, k) == getattr(earlier, k) for k in LINKS):
        return True
    if later.retry_of is None:
        return False
    return later.retry_of in {earlier.request_id, earlier.trace_id, earlier.retry_of} - {None}


def healed_by(failed: Call, calls: list[Call], good: Callable[[Call], bool]) -> Call | None:
    chain = [failed]
    for call in calls:
        if call.time > failed.time and any(repeats(call, c) for c in chain):
            if good(call):
                return call
            chain.append(call)
    return None


@lru_cache(maxsize=256)
def zone(text: str | None) -> tzinfo | None:
    if not text:
        return None
    if text.upper() in {"Z", "UTC"}:
        return UTC
    if match := re.fullmatch(r"([+\-])(\d{2}):?(\d{2})", text):
        if int(match[2]) > 23 or int(match[3]) > 59:
            return None
        minutes = int(match[2]) * 60 + int(match[3])
        return timezone(timedelta(minutes=-minutes if match[1] == "-" else minutes))
    try:
        return ZoneInfo(text)
    except (ZoneInfoNotFoundError, ValueError):
        return None


@dataclass(frozen=True)
class Batches:
    target: datetime
    known: frozenset[datetime]
    zones: tuple[tzinfo, ...]
    finished: dict[datetime, datetime]

    def previous(self) -> datetime | None:
        return max((b for b in self.known if b < self.target), default=None)


def batches_of(book: EvidenceBook, target: datetime) -> Batches:
    dated = [*book.of_type("task_run"), *book.of_type("batch_manifest")]
    zones: list[tzinfo] = [UTC]
    for text in [
        *(str(p.values.get("timezone") or "") for p in book.of_type("delivery_policy")),
        *(str(r.values.get("batch") or "")[-6:] for r in dated),
    ]:
        if (found := zone(text)) is not None and str(found) not in {str(z) for z in zones}:
            zones.append(found)
    finished: dict[datetime, datetime] = {}
    open_batches: set[datetime] = set()
    for (batch, _), tried in histories(book.of_type("task_run")).items():
        end = moment(tried[-1].record, "ended_at")
        if tried[-1].state == "success" and end is not None:
            finished[batch] = max(end, finished.get(batch, end))
        else:
            open_batches.add(batch)
    known = {b for r in dated if (b := moment(r, "batch"))} | {target}
    done = {b: end for b, end in finished.items() if b not in open_batches}
    return Batches(target, frozenset(known), tuple(zones), done)


def readings(label: str, call: Call, batches: Batches) -> set[datetime]:
    text = label.strip()
    own = [z for z in (zone(call.offset),) if z is not None]
    zones = [*batches.zones, *own]
    if (clock := CLOCK.match(text)) is not None:
        hour, minute, second = int(clock[1]), int(clock[2]), int(clock[3] or 0)
        if hour > 23 or minute > 59 or second > 59:
            return set()
        if clock[4] and zone(clock[4]) is None:
            return set()
        zones = [z] if (z := zone(clock[4])) else zones
        days = [call.time + timedelta(days=d) for d in (-1, 0, 1)]
        meant = {
            datetime.combine(day.astimezone(z).date(), time(hour, minute, second), z).astimezone(UTC)
            for z in zones
            for day in days
        }
        return {b for b in meant if abs(b - call.time) <= A_DAY} & batches.known
    if DATE.match(text):
        return {b for b in batches.known if any(b.astimezone(z).date().isoformat() == text for z in zones)}
    try:
        stated = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return set(batches.known)
    if stated.tzinfo is not None:
        return {stated.astimezone(UTC)}
    return {stated.replace(tzinfo=z).astimezone(UTC) for z in zones} & batches.known


def belongs(call: Call, batches: Batches) -> str:
    if call.batch is None:
        return "unstated"
    meant = readings(call.batch, call, batches)
    if batches.target not in meant:
        return "other"

    left = {b for b in meant if b == batches.target or batches.finished.get(b, call.time) >= call.time}
    return "this" if left == {batches.target} else "unstated"


@dataclass
class BatchCalls:
    before: list[Call] = field(default_factory=list)
    after: list[Call] = field(default_factory=list)
    other_batches: int = 0
    unrelated: dict[str, int] = field(default_factory=dict)
    invalid_labels: int = 0
    by_time: int = 0
    complete: bool = True

    @property
    def errors(self) -> list[Call]:
        return [c for c in self.before if c.failed]

    def healed(self) -> tuple[Call, Call] | None:
        if not self.complete:
            return None
        pending: dict[tuple[str, str, str], set[int]] = {}
        open_errors: dict[int, Call] = {}
        last_pair = None
        for i, call in enumerate(self.before):
            keys = {(call.service, key, value) for key in LINKS if (value := getattr(call, key))}
            lookup = keys.copy()
            if call.retry_of:
                lookup.update((call.service, key, call.retry_of) for key in LINKS)
            prior = set().union(*(pending.get(k, set()) for k in lookup))
            linked = {
                j
                for j in prior
                if j in open_errors and open_errors[j].time < call.time and same_batch(call, open_errors[j])
            }
            if call.failed:
                open_errors[i] = call
                for key in keys:
                    pending.setdefault(key, set()).update(linked | {i})
            elif call.succeeded and linked:
                last_pair = (open_errors[max(linked)], call)
                for j in linked:
                    del open_errors[j]
                for key in lookup:
                    if key in pending:
                        pending[key].difference_update(linked)
        return None if open_errors else last_pair

    def unlinked(self) -> Call | None:
        if not self.errors or self.healed():
            return None
        last = self.errors[-1]
        return next((c for c in self.before if c.succeeded and c.time > last.time), None)

    def notes(self) -> list[str]:
        found = []
        if self.invalid_labels:
            found.append(
                f"{self.invalid_labels} service calls excluded because the batch clock or offset is invalid"
            )
        if self.by_time and self.errors:
            found.append(
                f"{plural(self.by_time, 'call')} name no batch that can be told apart, so they were matched to the"
                " failing batch by time only"
            )
        if self.errors and (loose := self.unlinked()):
            found.append(
                f"a call at {iso(loose.time)} succeeded ({loose.evidence_id}) after the failed ones, but no shared"
                " request id, trace id or retry link ties it to them, so neither a recovery nor lasting failure is"
                " shown; the client's retry log would tell"
            )
        if not self.complete and self.before:
            found.append("the call log is longer than the sample read, so calls outside it are unknown")
        for service, count in sorted(self.unrelated.items()):
            found.append(
                f"{plural(count, 'failed call')} of {service} left out: no record links it to the failing component"
            )
        return found


def plural(count: int, word: str) -> str:
    return f"{count} {word}{'' if count == 1 else 's'}"


def select_calls(
    records: list[Evidence],
    batches: Batches | None,
    until: datetime | None,
    related: Callable[[str], bool] = lambda service: True,
) -> BatchCalls:
    chosen = BatchCalls()
    since = batches.previous() if batches else None
    for record in records:
        calls = [c for c in calls_in(record) if c.status]
        if calls and not related(calls[0].service):
            if bad := sum(1 for c in calls if c.failed):
                chosen.unrelated[calls[0].service] = chosen.unrelated.get(calls[0].service, 0) + bad
            continue
        kept = 0
        for call in calls:
            if (
                call.batch
                and (m := CLOCK.match(call.batch.strip()))
                and (int(m[1]) > 23 or int(m[2]) > 59 or int(m[3] or 0) > 59 or (m[4] and zone(m[4]) is None))
            ):
                chosen.invalid_labels += 1
                continue
            place = belongs(call, batches) if batches else "this"
            if batches and place == "this":
                call = replace(call, batch=iso(batches.target))
            if place == "other" or (place == "unstated" and since is not None and call.time <= since):
                chosen.other_batches += 1
                continue
            kept += 1
            chosen.by_time += place == "unstated"
            (chosen.before if until is None or call.time <= until else chosen.after).append(call)
        if kept and not complete(record):
            chosen.complete = False
    chosen.before, chosen.after = in_order(chosen.before), in_order(chosen.after)
    return chosen


def described(calls: list[Call], batch: datetime | None) -> str:
    service = calls[0].service or "the service"
    statuses = sorted({c.status for c in calls})
    words = " or ".join(str(s) for s in statuses) if len(statuses) < 3 else f"{statuses[0]} to {statuses[-1]}"
    start, end = iso(calls[0].time), iso(calls[-1].time)
    span = f"at {start}" if start == end else f"between {start} and {end}"
    about = f" for the {iso(batch)} batch" if batch else ""
    return f"{service} answered {plural(len(calls), 'call')}{about} with status {words} {span}"


def exact(calls: list[Call]) -> list[dict[str, Any]]:
    return [
        {
            "evidence_id": c.evidence_id,
            "time": iso(c.time),
            "status": c.status,
            **({"line": c.line} if c.line is not None else {}),
            **({"request_id": c.request_id} if c.request_id else {}),
            **({"attempt": c.attempt} if c.attempt is not None else {}),
        }
        for c in calls
    ]

from collections import defaultdict
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

from tracer.common.canonical import canonical_json
from tracer.common.timeutil import iso, parse_ts
from tracer.domain.evidence import Evidence
from tracer.worker.book import EvidenceBook

SUCCEEDED = frozenset({"success", "succeeded", "ok", "completed", "done"})
FAILED = frozenset({"failed", "failure", "error", "errored", "upstream_failed", "timed_out", "timeout"})
PENDING = frozenset({"running", "queued", "scheduled", "pending", "started", "deferred", "restarting"})
UNSTATED = frozenset({"", "none", "null", "unknown"})
RECORD_ID = "record_id"
EARLIEST = datetime.min.replace(tzinfo=UTC)


def status_of(record: Evidence) -> str:
    return str(record.values.get("status") or "").lower()


def state_of(record: Evidence) -> str:
    status = status_of(record)
    for state, words in (("success", SUCCEEDED), ("failed", FAILED), ("pending", PENDING)):
        if status in words:
            return state
    return "other"


def attempt_of(record: Evidence) -> int:
    try:
        return int(record.values.get("attempt") or 1)
    except (TypeError, ValueError):
        return 1


def batch_of(record: Evidence) -> datetime | None:
    return moment(record, "batch")


def moment(record: Evidence, name: str) -> datetime | None:
    value = record.values.get(name)
    try:
        return parse_ts(str(value)) if value else None
    except ValueError:
        return None


def number_of(record: Evidence) -> int:
    digits = record.evidence_id[1:]
    return int(digits) if digits.isdigit() else 0


def content(record: Evidence) -> str:
    return canonical_json(record.values).decode()


def by_content(record: Evidence) -> tuple[str, int]:
    return content(record), number_of(record)


def in_order(records: Iterable[Evidence], key: Callable[[Evidence], Any]) -> list[Evidence]:
    found = list(records)
    return found if len(found) < 2 else sorted(found, key=key)


@dataclass(frozen=True)
class Attempt:
    state: str
    record: Evidence
    records: tuple[Evidence, ...]
    basis: str = ""

    @property
    def number(self) -> int:
        return attempt_of(self.record)

    @property
    def status(self) -> str:
        return status_of(self.record)

    @property
    def began(self) -> datetime | None:
        return min((r.event_time for r in self.records if r.event_time), default=None)

    @property
    def ids(self) -> list[str]:
        return [r.evidence_id for r in sorted(self.records, key=number_of)]

    def saying(self, state: str) -> list[Evidence]:
        return [r for r in self.records if state_of(r) == state]

    def label(self) -> str:
        v = self.record.values
        run = f"run {v['run_id']}, " if v.get("run_id") else ""
        return f"{run}task {v.get('task') or v.get('pipeline')}, attempt {self.number}"

    def disagreement(self) -> str:
        said = sorted({(status_of(r), r.evidence_id) for r in self.records if tells(r)})
        return ", ".join(f"{status} ({ident})" for status, ident in said)


def ranked(records: list[Evidence]) -> list[Evidence]:
    return in_order(
        records,
        lambda r: (not r.values.get("error"), -len(str(r.values.get("error") or "")), *by_content(r)),
    )


def authoritative[T](records: list[T], values: Callable[[T], dict[str, Any]]) -> tuple[list[T], str]:
    said = [values(r) for r in records]
    replaced = {str(v["supersedes"]) for v in said if v.get("supersedes")}
    if replaced:
        left = [r for r, v in zip(records, said, strict=True) if str(v.get(RECORD_ID) or "") not in replaced]
        if left and len(left) < len(records):
            return left, "a later record supersedes the others"
    revisions = [
        float(n)
        for v in said
        if isinstance(n := v.get("record_revision"), int | float) and not isinstance(n, bool)
    ]
    if len(revisions) == len(records) and len(set(revisions)) > 1:
        left = [r for r, n in zip(records, revisions, strict=True) if n == max(revisions)]
        return left, f"record revision {max(revisions):g} is the latest"
    marked = [r for r, v in zip(records, said, strict=True) if v.get("authoritative") is True]
    if marked and len(marked) < len(records):
        return marked, "the source marks one record as authoritative"
    return records, ""


def tells(record: Evidence) -> bool:
    return state_of(record) != "pending" and status_of(record) not in UNSTATED


def settle(records: list[Evidence]) -> Attempt:
    everything = tuple(in_order(records, by_content))
    ended = [r for r in records if tells(r)]
    if not ended:
        open_ones = [r for r in records if state_of(r) == "pending"] or records
        return Attempt(state_of(open_ones[0]), ranked(open_ones)[0], everything)
    basis = ""
    if len({state_of(r) for r in ended}) > 1:
        ended, basis = authoritative(ended, lambda r: r.values)
    if len({state_of(r) for r in ended}) > 1:
        return Attempt("conflict", ranked(ended)[0], everything)
    chosen = ranked(ended)[0]
    return Attempt(state_of(chosen), chosen, everything, basis)


def separate(records: list[Evidence]) -> list[list[Evidence]]:
    groups: list[list[Evidence]] = []
    until: datetime | None = None
    for record in in_order(records, lambda r: (r.event_time or EARLIEST, *by_content(r))):
        start, end = record.event_time, moment(record, "ended_at")
        if groups and (start is None or until is None or start <= until):
            groups[-1].append(record)
        else:
            groups.append([record])
            until = None
        reach = [t for t in (until, end, start) if t is not None]
        until = max(reach) if reach else None
    return groups


def by_run(records: Iterable[Evidence]) -> dict[str, dict[int, list[Evidence]]]:
    runs: dict[str, dict[int, list[Evidence]]] = defaultdict(lambda: defaultdict(list))
    nameless: list[Evidence] = []
    for record in records:
        run = str(record.values.get("run_id") or "")
        runs[run][attempt_of(record)].append(record) if run else nameless.append(record)
    for record in nameless:
        number = attempt_of(record)
        same = [
            run
            for run in sorted(runs)
            if run and any(r.event_time == record.event_time for r in runs[run].get(number, []))
        ]
        runs[same[0] if len(same) == 1 else ""][number].append(record)
    return runs


def attempts(records: Iterable[Evidence]) -> list[Attempt]:
    settled: list[tuple[Any, ...]] = []
    for run, numbered in by_run(records).items():
        chain = [settle(g) for number in sorted(numbered) for g in separate(numbered[number])]

        last = max((a.began for a in chain if a.began), default=EARLIEST)
        settled += [(last, chain[-1].state != "success", run, i, a) for i, a in enumerate(chain)]
    return [a for *_, a in sorted(settled, key=lambda item: item[:4])]


def histories(records: Iterable[Evidence]) -> dict[tuple[datetime, str], list[Attempt]]:
    grouped: dict[tuple[datetime, str], list[Evidence]] = defaultdict(list)
    for record in records:
        if (batch := batch_of(record)) is not None:
            grouped[(batch, str(record.values.get("task") or ""))].append(record)
    return {key: attempts(grouped[key]) for key in sorted(grouped)}


def attempts_for(
    book: EvidenceBook, task: str | None, batch: datetime | None, backfill: bool = False
) -> list[Attempt]:
    if not task or batch is None:
        return []
    return attempts(
        e
        for e in book.where("task_run", task=task)
        if batch_of(e) == batch and (backfill or not e.values.get("backfill"))
    )


def failed_records(tried: list[Attempt]) -> list[Evidence]:
    return [a.record for a in tried if a.state == "failed" and a.status == "failed"]


@dataclass(frozen=True)
class JobLink:
    job: Evidence
    status: Literal["compatible", "conflicting", "unproven"]
    reasons: tuple[str, ...] = ()


def clock_precision(record: Evidence) -> int:
    value = record.clock_uncertainty_ms
    if value is None:
        value = record.values.get("clock_uncertainty_ms")
    return value if isinstance(value, int) and not isinstance(value, bool) and 0 <= value <= 60_000 else 0


def job_link(run: Evidence, job: Evidence, inputs: set[str] | None = None) -> JobLink:
    attempt, query = run.values, job.values
    conflicts: list[str] = []
    missing: list[str] = []
    if not attempt.get("warehouse_job_id") or attempt["warehouse_job_id"] != query.get("job_id"):
        return JobLink(job, "conflicting", ("job identity differs",))
    task = attempt.get("task")
    delegated = (
        query.get("parent_task") == task
        and bool(task)
        and bool(attempt.get("run_id"))
        and query.get("parent_run_id") == attempt["run_id"]
        and query.get("parent_attempt") is not None
        and str(query["parent_attempt"]) == str(attempt_of(run))
    )
    if query.get("task") and task and query["task"] != task and not delegated:
        conflicts.append("task differs and delegation is unverified")
    for key in ("project", "environment", "run_id", "attempt", "destination_table"):
        a, b = attempt.get(key), query.get(key)
        if a is not None and b is not None and str(a).strip().casefold() != str(b).strip().casefold():
            conflicts.append(f"{key.replace('_', ' ')} differs")
    if batch_of(run) and batch_of(job) and batch_of(run) != batch_of(job):
        conflicts.append("logical batch differs")
    revision = query.get("code_revision") or (query.get("query_file") or {}).get("revision")
    if run.revision and revision and run.revision != revision:
        conflicts.append("code revision differs")

    references = query.get("referenced_tables") or []
    expected = set(inputs or ()) | set(attempt.get("referenced_tables") or [])
    if attempt.get("input_table"):
        expected.add(str(attempt["input_table"]))
    if (
        references
        and expected
        and not any(
            str(ref).casefold() == name.casefold()
            or ("." not in name and str(ref).casefold().endswith("." + name.casefold()))
            for name in expected
            for ref in references
        )
    ):
        conflicts.append("referenced inputs do not match the attempt")

    started, ended = moment(run, "started_at"), moment(run, "ended_at")
    created, began, finished = moment(job, "created_at"), moment(job, "started_at"), moment(job, "ended_at")
    own = timedelta(milliseconds=clock_precision(job))
    if created and began and created > began + own:
        conflicts.append(f"the warehouse job was created at {iso(created)}, after it started at {iso(began)}")
    if created and finished and created > finished + own:
        conflicts.append(
            f"the warehouse job was created at {iso(created)}, after it ended at {iso(finished)}"
        )
    uncertainty = timedelta(milliseconds=clock_precision(run) + clock_precision(job))
    if (started and ended and ended < started) or (began and finished and finished + own < began):
        conflicts.append("recorded execution interval is inverted")
    began = began or created
    if began and ended and began > ended + uncertainty:
        conflicts.append("warehouse execution began after the attempt ended")
    if finished and started and finished + uncertainty < started:
        conflicts.append("warehouse execution ended before the attempt began")
    if (
        finished
        and ended
        and finished > ended + uncertainty
        and not (delegated and query.get("async_submission") is True)
    ):
        conflicts.append("warehouse execution ended after the attempt")
    if not (started and ended and began and finished):
        missing.append("complete execution timestamps are missing")
    if not (task and query.get("task")) and not delegated:
        missing.append("task identity is missing")
    if conflicts:
        return JobLink(job, "conflicting", tuple(conflicts))
    if missing:
        return JobLink(job, "unproven", tuple(missing))
    return JobLink(job, "compatible")


def job_links(book: EvidenceBook, run: Evidence | None, inputs: set[str] | None = None) -> list[JobLink]:
    job_id = run.values.get("warehouse_job_id") if run is not None else None
    if run is None or not job_id:
        return []
    links = [
        job_link(run, job, inputs) for job in in_order(book.where("warehouse_job", job_id=job_id), by_content)
    ]
    compatible = [link for link in links if link.status == "compatible"]
    signatures = {
        canonical_json({key: link.job.values.get(key) for key in ("state", "error", "query_file")})
        for link in compatible
    }
    if len(signatures) > 1:
        return [
            JobLink(link.job, "conflicting", ("compatible execution records disagree about the job result",))
            if link.status == "compatible"
            else link
            for link in links
        ]
    return links


def corroborating(book: EvidenceBook, attempt: Attempt) -> list[Evidence]:
    values = attempt.record.values
    broken = [
        link.job
        for link in job_links(book, attempt.record)
        if link.status == "compatible" and str(link.job.values.get("state") or "").lower() in FAILED
    ]
    skipped = [
        r
        for r in book.of_type("task_run")
        if values.get("task") in (r.values.get("upstream_failed") or [])
        and r.values.get("run_id") == values.get("run_id")
        and batch_of(r) == batch_of(attempt.record)
    ]
    return [*broken, *skipped]


def confirmed_elsewhere(book: EvidenceBook, tried: list[Attempt]) -> Evidence | None:
    for attempt in tried:
        said = [r for r in attempt.saying("failed") if status_of(r) == "failed"]
        if attempt.state == "conflict" and said and corroborating(book, attempt):
            return ranked(said)[0]
    return None


def disputing(tried: list[Attempt], record: Evidence) -> list[str]:
    for attempt in tried:
        if attempt.state == "conflict" and record.evidence_id in attempt.ids:
            others = [r for r in attempt.records if tells(r) and state_of(r) != state_of(record)]
            return [r.evidence_id for r in sorted(others, key=number_of)]
    return []


def failing_record(
    book: EvidenceBook, task: str | None, batch: datetime | None, disputed: str | None = None
) -> Evidence | None:
    tried = attempts_for(book, task, batch)
    if failed := failed_records(tried):
        return failed[0]
    if disputed and any(disputed in a.ids for a in tried):
        return book.items[disputed]
    return next((a.record for a in reversed(tried) if a.state != "conflict"), None)

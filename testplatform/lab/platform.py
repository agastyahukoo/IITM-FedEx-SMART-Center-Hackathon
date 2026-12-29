import csv
import json
import random
import shutil
import sqlite3
import tempfile
import time
from collections.abc import Callable
from contextlib import closing
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from testplatform.lab.services import PAGES, Host, Service, drop_vehicles

Row = dict[str, Any]
CADENCE = timedelta(minutes=30)
HEALTHY = 12
SETTLED = timedelta(minutes=26)
REPO, REVISION = "hub-models", "rev-hub-41"
PIPELINE = "hub_pipeline"
LOADER, READER = "svc-hub-loader", "svc-hub-transform"
SCANS, BOOKINGS, DROP = "scan-events-api", "booking-api", "vehicle-drop"
MODELS = Path(__file__).parent / "models"

CURATED = {
    "parcel_status": "batch text not null, parcel_id text not null, customer_ref text not null,"
    " weight_g integer not null, service_level text, last_scan_at text, scans integer",
    "route_load": "batch text not null, route_code text not null, vehicle text, parcels integer, capacity integer",
    "delivery_summary": "batch text not null, service_level text, parcels integer not null, weight_g integer,"
    " busiest_route text",
}
LOADS = {
    "load_scans": (SCANS, "raw_scans"),
    "load_bookings": (BOOKINGS, "raw_bookings"),
    "load_vehicles": (DROP, "raw_vehicles"),
}
TRANSFORMS = {
    "build_parcels": (("raw_scans", "raw_bookings"), "parcel_status"),
    "build_routes": (("raw_scans", "raw_vehicles"), "route_load"),
    "publish_delivery": (("parcel_status", "route_load"), "delivery_summary"),
}

CONTRACTS = {BOOKINGS: [{"name": "weight_g", "type": "integer", "unit": "grams", "nullable": False}]}
WRITER = {table: task for task, (_, table) in {**LOADS, **TRANSFORMS}.items()}
CONSUMERS = {
    "delivery-dashboard": ("dashboard", "delivery_summary", "high"),
    "route-planner": ("dashboard", "route_load", "medium"),
    "billing-extract": ("extract", "parcel_status", "high"),
}
KEYS = {"raw_scans": "scan_id", "raw_bookings": "parcel_id", "raw_vehicles": "route_code"}


def stamp(at: datetime) -> str:
    return at.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


@dataclass
class Settings:
    http_attempts: int = 3
    task_attempts: int = 2
    max_query_steps: dict[str, int] = field(default_factory=dict)
    storage_pages: int | None = None
    paused: bool = False


def move(folder: Path, target: Path) -> None:
    for _ in range(50):
        try:
            folder.rename(target)
            return
        except PermissionError:
            time.sleep(0.1)
    folder.rename(target)


class Platform:
    def __init__(self, seed: int, last: datetime, work: Path) -> None:
        self.seed, self.work = seed, work
        self.rng = random.Random(f"lab:{seed}")

        self.last = (last.astimezone(UTC) - SETTLED).replace(second=0, microsecond=0)
        self.batches = [self.last - CADENCE * n for n in range(HEALTHY, -1, -1)]
        self.services = {SCANS: Service(SCANS, "scans", seed), BOOKINGS: Service(BOOKINGS, "bookings", seed)}
        self.releases = {SCANS: "v3.8.0", BOOKINGS: "v5.2.1"}
        self.settings = Settings()
        self.grants = {
            LOADER: set(KEYS),
            READER: {*KEYS, *CURATED},
        }
        self.code = {task: (MODELS / f"{task}.sql").read_text() for task in TRANSFORMS}
        self.revision = {task: REVISION for task in TRANSFORMS}
        self.revisions = {REVISION: dict(self.code)}
        self.database = work / "hub.db"
        self.missing_files: set[str] = set()
        self.locker: Callable[[str, datetime], sqlite3.Connection | None] | None = None
        self.files: dict[str, list[Row]] = {
            k: []
            for k in (
                "pipeline_runs.runs",
                "warehouse_jobs.jobs",
                "schema_snapshots.snapshots",
                "batch_manifests.manifests",
                "metrics.samples",
                "freshness.samples",
                "deployments.deployments",
                "contracts.contracts",
                "service_health.events",
                "quota.quotas",
            )
        }
        self.calls: list[Row] = []
        self.published: dict[str, datetime] = {}
        self.latest: dict[str, datetime] = {}
        with closing(sqlite3.connect(self.database)) as db, db:
            for table, columns in CURATED.items():
                db.execute(f"create table {table} ({columns}) strict")
        for name, revision in self.releases.items():
            self.record_change(
                self.batches[0] - timedelta(days=2),
                target=name,
                kind="producer",
                revision=revision,
                summary="routine release",
            )
            if name in CONTRACTS:
                self.add(
                    "contracts.contracts",
                    {
                        "contract_id": f"ct-{name}-{revision}",
                        "asset": next(table for source, table in LOADS.values() if source == name),
                        "version": revision,
                        "effective": stamp(self.batches[0] - timedelta(days=2)),
                        "fields": CONTRACTS[name],
                        "migration_note": "",
                    },
                )
        self.record_change(
            self.batches[0] - timedelta(days=3),
            target=PIPELINE,
            kind="reader",
            repo=REPO,
            revision=REVISION,
            files=[f"models/{t}.sql" for t in TRANSFORMS],
            summary="models release",
        )

    def add(self, name: str, row: Row) -> None:
        self.files[name].append({k: v for k, v in row.items() if v is not None})

    def record_change(self, at: datetime, **fields: Any) -> None:
        number = len(self.files["deployments.deployments"]) + 1
        self.add(
            "deployments.deployments", {"deploy_id": f"chg-{number:03d}", "deployed_at": stamp(at), **fields}
        )

    def run(self, fault: Callable[["Platform", datetime], None] | None = None) -> None:
        with Host(self.services) as host:
            self.url = host.url
            for batch in self.batches:
                self.clock = batch
                if batch == self.last and fault is not None:
                    fault(self, batch)
                if batch == self.last and self.settings.paused:
                    self.clock = batch + timedelta(minutes=22)
                else:
                    self.run_batch(batch)
                self.sample_consumers(batch)

    def spend(self, low: float, high: float) -> datetime:
        self.clock += timedelta(seconds=self.rng.uniform(low, high))
        return self.clock

    def run_batch(self, batch: datetime) -> None:
        self.clock = batch + timedelta(seconds=20)
        if stamp(batch) not in self.missing_files:
            drop_vehicles(self.work / "drop", stamp(batch), self.seed)
        failed: set[str] = set()
        for task in [*LOADS, *TRANSFORMS]:
            needs = {WRITER[t] for t in TRANSFORMS[task][0]} if task in TRANSFORMS else set()
            if blocked := sorted(needs & failed):
                failed.add(task)
                now = stamp(self.clock)
                self.record_run(task, batch, 1, "upstream_failed", now, now, upstream_failed=blocked)
                continue
            for attempt in range(1, self.settings.task_attempts + 1):
                started = self.spend(4, 15)
                job = f"job-{batch:%m%d%H%M}-{task}-{attempt}"
                error = self.attempt(task, batch, job, started)
                ended = self.spend(15, 90)
                self.record_run(
                    task,
                    batch,
                    attempt,
                    "failed" if error else "success",
                    stamp(started),
                    stamp(ended),
                    error=error,
                    warehouse_job_id=job if task in TRANSFORMS else None,
                )
                if not error:
                    self.measure(task, batch)
                    break
                self.spend(40, 60)
            else:
                failed.add(task)

    def record_run(
        self, task: str, batch: datetime, attempt: int, status: str, start: str, end: str, **more: Any
    ) -> None:
        self.add(
            "pipeline_runs.runs",
            {
                "run_id": f"sched-{batch:%m%d%H%M}",
                "pipeline": PIPELINE,
                "batch": stamp(batch),
                "task": task,
                "status": status,
                "attempt": attempt,
                "started_at": start,
                "ended_at": end,
                "environment": "production",
                "code_revision": self.revision.get(task),
                "identity": LOADER if task in LOADS else READER,
                **more,
            },
        )

    def attempt(self, task: str, batch: datetime, job: str, started: datetime) -> str | None:
        lock = self.locker(task, batch) if self.locker else None
        try:
            if task in LOADS:
                self.load(task, batch)
                return None
            return self.transform(task, batch, job, started)
        except (sqlite3.Error, OSError, HTTPError) as error:
            return f"{type(error).__name__}: {error}"
        finally:
            if lock is not None:
                lock.rollback()
                lock.close()

    def connect(self, identity: str) -> sqlite3.Connection:
        db = sqlite3.connect(self.database, timeout=0.05)
        if self.settings.storage_pages is not None:
            db.execute(f"pragma max_page_count = {self.settings.storage_pages}")
        allowed = self.grants[identity]
        tables = {*KEYS, *CURATED}

        def rule(action: int, table: str | None, *_: object) -> int:
            reads = action == sqlite3.SQLITE_READ and table in tables and table not in allowed
            return sqlite3.SQLITE_DENY if reads else sqlite3.SQLITE_OK

        if identity == READER:
            db.set_authorizer(rule)
        return db

    def fetch(self, service: str, batch: datetime, page: int) -> list[Row]:
        last: HTTPError | None = None
        for attempt in range(1, self.settings.http_attempts + 1):
            request = Request(f"{self.url}/{service}?batch={stamp(batch)}&page={page}")
            before = self.clock
            try:
                with urlopen(request, timeout=5) as response:
                    status, body = response.status, json.loads(response.read())
            except HTTPError as error:
                status, body, last = error.code, json.loads(error.read()), error
            self.spend(0.2, 1.5)
            self.calls.append(
                {
                    "ts": stamp(before),
                    "service": service,
                    "batch": stamp(batch),
                    "status": status,
                    "severity": "ERROR" if status >= 400 else "INFO",
                    "attempt": attempt,
                    "message": body.get("error", "ok"),
                    "request_id": f"{batch:%H%M}-{service}-{page}",
                    "latency_ms": round((self.clock - before).total_seconds() * 1000),
                }
            )
            if status == 200:
                rows: list[Row] = body["rows"]
                return rows
            self.spend(2, 8)
        assert last is not None
        said = f"HTTP {last.code} {self.calls[-1]['message']} from {service} after {self.settings.http_attempts} attempts"
        raise ConnectionError(said)

    def load(self, task: str, batch: datetime) -> None:
        source, table = LOADS[task]
        arrived = PAGES
        if source == DROP:
            path = self.work / "drop" / stamp(batch).replace(":", "") / "vehicles.csv"
            with path.open() as handle:
                rows: list[Row] = [{**r, "capacity": int(r["capacity"])} for r in csv.DictReader(handle)]
            arrived = expected = 1
        else:
            pages = [self.fetch(source, batch, n) for n in range(PAGES)]
            rows, arrived, expected = [r for p in pages for r in p], sum(1 for p in pages if p), PAGES
        names = list(dict.fromkeys(k for r in rows for k in r))
        kinds = {n: next((type(r[n]) for r in rows if r.get(n) is not None), str) for n in names}
        shape = ", ".join(f"{n} {'integer' if kinds[n] is int else 'text'}" for n in names)
        db = self.connect(LOADER)
        try:
            with db:
                db.execute(f"drop table if exists {table}")
                db.execute(f"create table {table} ({shape})")
                marks = ", ".join("?" for _ in names)
                db.executemany(
                    f"insert into {table} values ({marks})", [[r.get(n) for n in names] for r in rows]
                )
                repeated = db.execute(
                    f"select count(*) - count(distinct {KEYS[table]}) from {table}"
                ).fetchone()[0]
                columns = db.execute(f"pragma table_info({table})").fetchall()
        finally:
            db.close()
        now = self.spend(1, 4)
        self.add(
            "batch_manifests.manifests",
            {
                "manifest_id": f"mf-{batch:%m%d%H%M}-{table}",
                "asset": table,
                "batch": stamp(batch),
                "sealed_at": stamp(now),
                "partitions_expected": expected,
                "partitions_arrived": arrived,
                "count_check": "passed" if arrived == expected else "failed",
                "duplicate_keys": repeated,
                "producer_revision": self.releases.get(source),
                "run_id": f"sched-{batch:%m%d%H%M}",
            },
        )
        self.add(
            "schema_snapshots.snapshots",
            {
                "table": table,
                "captured_at": stamp(now),
                "version": self.releases.get(source, "1"),
                "columns": [{"name": c[1], "type": c[2].upper()} for c in columns],
            },
        )

    def transform(self, task: str, batch: datetime, job: str, started: datetime) -> str | None:
        inputs, table = TRANSFORMS[task]
        limit = self.settings.max_query_steps.get(task)
        db, error = self.connect(READER), None
        if limit is not None:
            db.set_progress_handler(lambda: 1, limit)
        try:
            with db:
                db.execute(f"delete from {table} where batch = ?", (stamp(batch),))
                rows = db.execute(self.code[task], {"batch": stamp(batch)}).fetchall()
                marks = ", ".join("?" for _ in range(len(rows[0]) + 1)) if rows else "?"
                db.executemany(f"insert into {table} values ({marks})", [(stamp(batch), *r) for r in rows])
        except sqlite3.Error as raised:
            error = f"{type(raised).__name__}: {raised}"
            if limit is not None and "interrupted" in error:
                error += f", the query needed more than max_query_steps={limit}"
        finally:
            db.close()
        self.add(
            "warehouse_jobs.jobs",
            {
                "job_id": job,
                "task": task,
                "state": "FAILED" if error else "DONE",
                "created_at": stamp(started),
                "ended_at": stamp(self.spend(3, 20)),
                "error": {"reason": error.split(":")[0], "message": error.split(": ", 1)[1]}
                if error
                else None,
                "query_file": {"repo": REPO, "path": f"models/{task}.sql", "revision": self.revision[task]},
                "referenced_tables": list(inputs),
                "destination_table": table,
                "identity": READER,
            },
        )
        return error

    def measure(self, task: str, batch: datetime) -> None:
        table = {**LOADS, **TRANSFORMS}[task][1]
        with closing(sqlite3.connect(self.database)) as db, db:
            where = " where batch = ?" if table in CURATED else ""
            count = db.execute(
                f"select count(*) from {table}{where}", (stamp(batch),) if where else ()
            ).fetchone()
        at = stamp(self.spend(1, 3))
        self.add(
            "metrics.samples",
            {
                "asset": table,
                "metric": "row_count",
                "value": count[0],
                "sampled_at": at,
                "batch": stamp(batch),
            },
        )
        self.latest[table], self.published[table] = batch, self.clock

    def sample_consumers(self, batch: datetime) -> None:
        at = max(self.clock, batch + timedelta(minutes=21)) + timedelta(seconds=30)
        self.clock = at
        for name, (kind, table, _) in CONSUMERS.items():
            if kind != "dashboard" or table not in self.latest:
                continue
            fresh = self.latest[table] == batch
            self.add(
                "freshness.samples",
                {
                    "asset": name,
                    "sampled_at": stamp(at),
                    "latest_published_batch": stamp(self.latest[table]),
                    "latest_published_at": stamp(self.published[table]),
                    "state": "fresh" if fresh else "stale",
                },
            )

    def first_failed(self) -> str | None:
        runs = [r for r in self.files["pipeline_runs.runs"] if r["batch"] == stamp(self.last)]
        final = {r["task"]: r["status"] for r in runs if r["pipeline"] == PIPELINE}
        return next((task for task in [*LOADS, *TRANSFORMS] if final.get(task) == "failed"), None)

    def standing(self) -> dict[str, dict[str, list[Row]]]:
        day = self.last.replace(hour=0, minute=0)
        began = stamp(self.batches[0] - timedelta(days=1))
        links = [(s, t, "data") for t, (s, _) in LOADS.items()] + [
            (t, o, "data") for t, (_, o) in LOADS.items()
        ]
        links += [(i, t, "data") for t, (inputs, _) in TRANSFORMS.items() for i in inputs]
        links += [(t, o, "data") for t, (_, o) in TRANSFORMS.items()]
        links += [(table, name, "data") for name, (_, table, _) in CONSUMERS.items()]
        assets = [(n, "service", "medium") for n in self.services] + [(DROP, "file", "medium")]
        assets += [(t, "task", "medium") for t in (*LOADS, *TRANSFORMS)]
        assets += [(t, "table", "medium") for t in WRITER] + [(n, k, c) for n, (k, _, c) in CONSUMERS.items()]
        return {
            "catalog.json": {
                "assets": [
                    {
                        "name": n,
                        "type": k,
                        "criticality": c,
                        "owner": "team-hub-analytics" if n in CONSUMERS else "team-hub-data",
                        "policy_id": f"pol-{n}" if k == "dashboard" else None,
                    }
                    for n, k, c in assets
                ]
            },
            "lineage.json": {
                "edges": [
                    {"from": a, "to": b, "kind": k, "verified": True, "observed_at": began}
                    for a, b, k in links
                ]
            },
            "policy.json": {
                "policies": [
                    {
                        "policy_id": f"pol-{n}",
                        "asset": n,
                        "kind": "delivery",
                        "cadence_minutes": 30,
                        "grace_minutes": 20,
                        "timezone": "UTC",
                        "anchor": f"{self.last:%H:%M}",
                    }
                    for n, (k, _, _) in CONSUMERS.items()
                    if k == "dashboard"
                ],
                "maintenance": [],
            },
            "consumers.json": {
                "consumers": [
                    {
                        "asset": "billing-extract",
                        "type": "extract",
                        "schedule": "daily 23:45 UTC",
                        "next_due": stamp(day + timedelta(hours=23, minutes=45)),
                        "last_run_status": "success",
                        "last_run_at": stamp(day - timedelta(minutes=15)),
                    }
                ]
            },
        }

    def write(self, folder: Path, hide: tuple[str, ...] = ()) -> None:
        fresh = Path(tempfile.mkdtemp(prefix=f".{folder.name}-", dir=folder.parent))
        fresh.chmod(0o755)
        for name, body in self.standing().items():
            (fresh / name).write_text(json.dumps(body, indent=1) + "\n", newline="\n")
        for name, rows in self.files.items():
            file, key = name.split(".")
            if rows:
                (fresh / f"{file}.json").write_text(json.dumps({key: rows}, indent=1) + "\n", newline="\n")
        (fresh / "api_attempts.jsonl").write_text(
            "".join(json.dumps(c) + "\n" for c in self.calls), newline="\n"
        )
        for revision, files in self.revisions.items():
            for task, text in files.items():
                path = fresh / "repo" / REPO / revision / "models" / f"{task}.sql"
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(text, newline="\n")
        for name in hide:
            for path in fresh.glob(f"{name}.json*"):
                path.unlink()
            if name == "repo":
                shutil.rmtree(fresh / "repo")
        old = folder.with_name(f".{folder.name}-old")
        shutil.rmtree(old, ignore_errors=True)
        if folder.exists():
            move(folder, old)
        move(fresh, folder)
        shutil.rmtree(old, ignore_errors=True)

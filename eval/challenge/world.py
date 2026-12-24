import hashlib
import json
import random
import shutil
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class Vocabulary:
    domains: tuple[str, ...]
    entities: tuple[str, ...]
    fields: tuple[tuple[str, str], ...]
    identities: tuple[str, ...]
    hosts: tuple[str, ...]
    style: str


CHALLENGE = Vocabulary(
    ("kestrel", "marlin", "tundra", "sorrel", "halcyon", "quarry", "juniper", "osprey"),
    ("ledger", "parcel", "invoice", "sensor", "voyage", "refund", "tariff", "cargo"),
    (
        ("gross_pennies", "gross_minor"),
        ("weight_g", "weight_grams"),
        ("cust_id", "customer_key"),
        ("ts_event", "event_ts"),
    ),
    ("sa-etl-runner", "svc-loader", "wf-ingest-bot"),
    ("db-replica-7.internal", "api.partner-feed.net", "objstore.eu-west.local"),
    "a",
)
HOLDOUT = Vocabulary(
    ("vireo", "cobalt", "larch", "pelican", "saffron", "ember", "drift", "granite"),
    ("shipment", "payout", "meter", "fleet", "rebate", "claimline", "depot", "freight"),
    (
        ("qty", "quantity_units"),
        ("price_pence", "price_minor"),
        ("site_code", "site_ref"),
        ("evt_time", "event_time_utc"),
    ),
    ("robot-batch-02", "sa-transform", "pipeline-identity-9"),
    ("pg-main.corp.lan", "vendor-gateway.io", "files.store.internal"),
    "b",
)


def stamp(value: datetime, zone: timezone | None = UTC, naive: bool = False) -> str:
    if naive:
        return value.astimezone(UTC).replace(tzinfo=None).isoformat()
    local = value.astimezone(zone or UTC)
    text = local.isoformat()
    return text.replace("+00:00", "Z") if zone in (None, UTC) else text


@dataclass
class World:
    case_id: str
    rng: random.Random
    vocab: Vocabulary
    tasks_count: int = 2
    cadence: int = 60
    zone: timezone = UTC
    naive: bool = False
    files: dict[str, Any] = field(default_factory=dict)
    repo_files: dict[str, str] = field(default_factory=dict)
    truth: dict[str, Any] = field(default_factory=dict)
    identifiers: set[str] = field(default_factory=set)

    def __post_init__(self) -> None:
        rng, v = self.rng, self.vocab
        self.domain = rng.choice(v.domains)
        self.entity = rng.choice(v.entities)
        day = datetime(2026, rng.choice([10, 11, 12]), rng.randint(2, 26), tzinfo=UTC)
        hour = rng.randint(5, 17)
        self.target = day + timedelta(hours=hour)
        self.old_field, self.new_field = rng.choice(v.fields)
        self.identity = rng.choice(v.identities)
        self.host = rng.choice(v.hosts)
        self.line = rng.randint(9, 41)
        self.whole_query = False
        self.col = rng.randint(5, 30)
        d, e = self.domain, self.entity
        if v.style == "a":
            self.service = f"{d}-{e}-feed"
            self.pipeline = f"{d}_{e}_dag"
            self.tables = [f"{d}_raw_{e}"] + [f"{d}_{n}_{e}" for n in ("stg", "int", "core", "mart", "agg")]
            self.task_names = [f"{d}_{n}_{e}" for n in ("stage", "enrich", "conform", "publish", "rollup")]
            self.dashboard = f"{d}-{e}-board"
            self.extract = f"{d}-{e}-export"
            self.repo = f"{d}-transforms"
            self.reader_rev = f"r{rng.randint(100, 999)}"
            self.producer_rev = f"v{rng.randint(2, 6)}.{rng.randint(0, 9)}.{rng.randint(0, 9)}"
        else:
            self.service = f"svc-{d}-{e}"
            self.pipeline = f"{d}-{e}-flow"
            self.tables = [f"src_{d}_{e}"] + [
                f"{n}_{d}_{e}" for n in ("base", "joined", "clean", "final", "summary")
            ]
            self.task_names = [f"build_{d}_{e}_{i}" for i in range(1, 6)]
            self.dashboard = f"{d}_{e}_report"
            self.extract = f"{d}_{e}_feed_file"
            self.repo = f"{d}-sql"
            self.reader_rev = f"{rng.randrange(16**7):07x}"
            self.producer_rev = f"{d}-{rng.randint(10, 99)}"
        self.tasks = self.task_names[: self.tasks_count]
        self.outputs = self.tables[: self.tasks_count + 1]
        self.columns = ["id", self.old_field, "status", "updated_at"]
        self.batches = [self.target - timedelta(minutes=self.cadence * i) for i in range(9, -1, -1)]
        self.job_prefix = f"job{rng.randint(10, 99)}"
        self.failures: dict[str, dict[str, Any]] = {}
        self.skipped: set[str] = set()
        self.identifiers.update(
            {
                self.service,
                self.pipeline,
                self.dashboard,
                self.extract,
                self.repo,
                self.old_field,
                self.new_field,
            }
        )
        self.identifiers.update(
            self.tables + self.task_names + [self.identity, self.reader_rev, self.producer_rev]
        )

    def ts(self, value: datetime) -> str:
        return stamp(value, self.zone, self.naive)

    def job_id(self, task: str, batch: datetime) -> str:
        return f"{self.job_prefix}-{batch:%d%H%M}-{self.tasks.index(task) + 1}"

    def input_of(self, task: str) -> str:
        return self.outputs[self.tasks.index(task)]

    def output_of(self, task: str) -> str:
        return self.outputs[self.tasks.index(task) + 1]

    def start_of(self, task: str, batch: datetime) -> datetime:
        return batch + timedelta(minutes=2 + 6 * self.tasks.index(task))

    def build(self) -> None:
        self.build_catalog()
        self.build_lineage()
        self.build_runs()
        self.build_jobs()
        self.build_profile()
        self.files.setdefault("deployments.json", {"deployments": []})["deployments"] += [
            {
                "deploy_id": f"dep-{self.rng.randint(1000, 4999)}",
                "target": self.service,
                "kind": "producer",
                "revision": self.producer_rev,
                "deployed_at": self.ts(self.target - timedelta(days=3)),
                "summary": "routine release",
            },
            {
                "deploy_id": f"dep-{self.rng.randint(5000, 9999)}",
                "target": self.pipeline,
                "kind": "reader",
                "repo": self.repo,
                "revision": self.reader_rev,
                "deployed_at": self.ts(self.target - timedelta(days=2)),
                "files": [f"models/{t}.sql" for t in self.tasks],
                "summary": "reader release",
            },
        ]
        self.files.setdefault("contracts.json", {"contracts": []})
        self.files.setdefault("service_health.json", {"events": []})
        self.files.setdefault("history.json", {"incidents": []})
        self.files.setdefault(
            "quota.json",
            {
                "quotas": [
                    {
                        "service": self.service,
                        "metric": "requests_per_minute",
                        "limit": 1200,
                        "usage": self.rng.randint(200, 500),
                        "sampled_at": self.ts(self.target),
                    }
                ]
            },
        )
        self.files.setdefault("api_attempts.jsonl", self.healthy_calls())
        for task in self.tasks:
            self.repo_files.setdefault(
                f"repo/{self.repo}/{self.reader_rev}/models/{task}.sql", self.sql_for(task)
            )

    def build_catalog(self) -> None:
        assets = [
            {
                "name": self.dashboard,
                "type": "dashboard",
                "criticality": "critical",
                "owner": "team-insights",
                "policy_id": "pol-1",
            },
            {
                "name": self.extract,
                "type": "extract",
                "criticality": "standard",
                "owner": "team-finance",
                "policy_id": "pol-2",
            },
            {
                "name": self.service,
                "type": "service",
                "criticality": "standard",
                "owner": "team-source",
                "policy_id": None,
            },
            {
                "name": self.pipeline,
                "type": "pipeline",
                "criticality": "standard",
                "owner": "team-platform",
                "policy_id": None,
            },
        ]
        assets += [
            {
                "name": t,
                "type": "task",
                "criticality": "standard",
                "owner": "team-platform",
                "policy_id": None,
            }
            for t in self.tasks
        ]
        assets += [
            {
                "name": t,
                "type": "table",
                "criticality": "standard",
                "owner": "team-platform",
                "policy_id": None,
            }
            for t in self.outputs
        ]
        self.files["catalog.json"] = {"assets": assets}
        self.files["policy.json"] = {
            "policies": [
                {
                    "policy_id": "pol-1",
                    "asset": self.dashboard,
                    "kind": "delivery",
                    "cadence_minutes": self.cadence,
                    "grace_minutes": 30,
                    "timezone": "UTC",
                    "anchor": "00:00",
                },
                {
                    "policy_id": "pol-2",
                    "asset": self.extract,
                    "kind": "delivery",
                    "cadence_minutes": 1440,
                    "grace_minutes": 0,
                    "timezone": "UTC",
                    "anchor": "23:00",
                },
            ],
            "maintenance": [],
        }

    def build_lineage(self) -> None:
        observed = self.ts(self.target - timedelta(hours=6))
        edges = [(self.service, self.outputs[0])]
        for task in self.tasks:
            edges += [(self.input_of(task), task), (task, self.output_of(task))]
        edges += [(self.outputs[-1], self.dashboard), (self.outputs[-1], self.extract)]
        self.files["lineage.json"] = {
            "edges": [
                {"from": a, "to": b, "kind": "data", "verified": True, "observed_at": observed}
                for a, b in edges
            ]
        }
        self.files["consumers.json"] = {
            "consumers": [
                {
                    "asset": self.dashboard,
                    "type": "dashboard",
                    "schedule": f"every {self.cadence} minutes",
                    "next_due": self.ts(self.target + timedelta(minutes=self.cadence)),
                    "last_run_status": "success",
                    "last_run_at": self.ts(
                        self.target - timedelta(minutes=self.cadence) + timedelta(minutes=30)
                    ),
                },
                {
                    "asset": self.extract,
                    "type": "extract",
                    "schedule": "daily 23:00 UTC",
                    "next_due": self.ts(self.target.replace(hour=23, minute=0)),
                    "last_run_status": "success",
                    "last_run_at": self.ts(self.target.replace(hour=23, minute=0) - timedelta(days=1)),
                },
            ]
        }

    def run_record(
        self, task: str, batch: datetime, status: str = "success", attempt: int = 1, **extra: Any
    ) -> dict[str, Any]:
        start = self.start_of(task, batch) + timedelta(minutes=4 * (attempt - 1))
        end = start + timedelta(minutes=3)
        record = {
            "run_id": f"sch-{batch:%m%d%H%M}",
            "pipeline": self.pipeline,
            "batch": self.ts(batch),
            "task": task,
            "status": status,
            "attempt": attempt,
            "started_at": self.ts(start),
            "ended_at": self.ts(end),
            "warehouse_job_id": self.job_id(task, batch) + ("" if attempt == 1 else f"-a{attempt}"),
            "upstream_failed": [],
            "environment": "production",
            "region": "eu",
            "partition_type": "hourly",
            "backfill": False,
            "code_revision": self.reader_rev,
        }
        record.update(extra)
        return record

    def build_runs(self) -> None:
        runs = []
        for batch in self.batches:
            for task in self.tasks:
                if batch == self.target and task in self.failures:
                    runs.append(self.run_record(task, batch, "failed", **self.failures[task]))
                elif batch == self.target and task in self.skipped:
                    upstream = [t for t in self.failures if self.tasks.index(t) < self.tasks.index(task)]
                    record = self.run_record(task, batch, "skipped", upstream_failed=upstream[-1:])
                    record["warehouse_job_id"] = None
                    runs.append(record)
                elif batch == self.target and task in getattr(self, "absent", set()):
                    continue
                else:
                    runs.append(self.run_record(task, batch))
        self.files["pipeline_runs.json"] = {"runs": runs + getattr(self, "extra_runs", [])}

    def fail(self, task: str, error: str | None = None, cascade: bool = True) -> None:
        self.failures[task] = {"error": error} if error is not None else {}
        if cascade:
            self.skipped.update(t for t in self.tasks if self.tasks.index(t) > self.tasks.index(task))

    def build_jobs(self) -> None:
        jobs = []
        for batch in self.batches[-2:]:
            for task in self.tasks:
                if batch == self.target and task in self.skipped:
                    continue
                failing = batch == self.target and task in self.failures
                jobs.append(
                    {
                        "job_id": self.job_id(task, batch),
                        "task": task,
                        "state": "FAILED" if failing else "DONE",
                        "created_at": self.ts(self.start_of(task, batch) + timedelta(seconds=10)),
                        "ended_at": self.ts(self.start_of(task, batch) + timedelta(minutes=3)),
                        "error": getattr(self, "job_errors", {}).get(task) if failing else None,
                        "query_file": {
                            "repo": self.repo,
                            "path": f"models/{task}.sql",
                            "revision": self.reader_rev,
                        },
                        "referenced_tables": [self.input_of(task)],
                    }
                )
        self.files["warehouse_jobs.json"] = {"jobs": jobs}

    def build_profile(self) -> None:
        raw = self.outputs[0]
        manifests = []
        for batch in self.batches:
            manifests.append(
                {
                    "manifest_id": f"mf-{batch:%d%H%M}",
                    "asset": raw,
                    "batch": self.ts(batch),
                    "sealed_at": self.ts(batch + timedelta(minutes=1)),
                    "partitions_expected": 8,
                    "partitions_arrived": 8,
                    "count_check": "passed",
                    "producer_revision": self.producer_rev,
                    "run_id": f"sch-{batch:%m%d%H%M}",
                }
            )
        self.files["batch_manifests.json"] = {"manifests": manifests}
        snap_columns = [
            {"name": c, "type": "STRING" if c != self.old_field else "INT64"} for c in self.columns
        ]
        self.files["schema_snapshots.json"] = {
            "snapshots": [
                {
                    "table": raw,
                    "captured_at": self.ts(b + timedelta(seconds=40)),
                    "version": self.producer_rev,
                    "columns": snap_columns,
                }
                for b in self.batches[-2:]
            ]
        }
        samples = []
        for batch in self.batches:
            for table in self.outputs:
                base = 10000 + 37 * self.outputs.index(table)
                samples.append(
                    {
                        "asset": table,
                        "metric": "row_count",
                        "value": base + self.rng.randint(-120, 120),
                        "sampled_at": self.ts(batch + timedelta(minutes=29)),
                        "batch": self.ts(batch),
                    }
                )
                samples.append(
                    {
                        "asset": table,
                        "metric": "null_rate",
                        "column": self.old_field,
                        "value": round(self.rng.uniform(0.001, 0.004), 4),
                        "sampled_at": self.ts(batch + timedelta(minutes=29)),
                        "batch": self.ts(batch),
                    }
                )
        self.files["metrics.json"] = {"samples": samples}
        previous = self.target - timedelta(minutes=self.cadence)
        self.files["freshness.json"] = {
            "samples": [
                {
                    "asset": self.dashboard,
                    "sampled_at": self.ts(previous + timedelta(minutes=40)),
                    "latest_published_batch": self.ts(previous),
                    "latest_published_at": self.ts(previous + timedelta(minutes=30)),
                    "state": "fresh",
                }
            ]
        }

    def healthy_calls(self) -> list[dict[str, Any]]:
        return [
            {
                "ts": self.ts(self.target - timedelta(minutes=3) + timedelta(seconds=7 * i)),
                "service": self.service,
                "batch": f"{self.target:%H:%M}",
                "status": 200,
                "attempt": 1,
                "message": "ok",
                "request_id": f"rq-{i}",
                "latency_ms": self.rng.randint(80, 160),
            }
            for i in range(3)
        ]

    def sql_for(self, task: str) -> str:
        lines = [f"-- model {task}", "with source as (", f"  select * from {self.input_of(task)}", "),"]

        if self.whole_query:
            lines[-1:] = [")", "select"]
        while len(lines) < self.line - 1:
            name = f"id_{len(lines)}" if self.whole_query else "id"
            lines.append(f"  -- step {len(lines)}" if len(lines) % 3 else f"  cast(id as string) as {name},")
        lines += [f"  {self.old_field},", "  status,", "  updated_at", "from source where status != 'void'"]
        return "\n".join(lines) + "\n"

    def alert(
        self, rule: str, resource: str, rtype: str, fired: datetime, message: str, **extra: Any
    ) -> dict[str, Any]:
        alerts = self.files.setdefault("alerts.json", {"alerts": []})["alerts"]
        record = {
            "alert_id": f"al-{len(alerts) + 1:03d}",
            "source_event_id": f"ev-{self.rng.randrange(16**8):08x}",
            "fired_at": self.ts(fired),
            "rule": rule,
            "threshold": extra.pop("threshold", None),
            "reporting_interval": "PT5M",
            "resource": {"name": resource, "type": rtype},
            "environment": "production",
            "message": message,
            **extra,
        }
        alerts.append(record)
        return record

    def stale_dashboard(self) -> None:
        self.files["freshness.json"]["samples"].append(
            {
                "asset": self.dashboard,
                "sampled_at": self.ts(self.alert_time()),
                "latest_published_batch": self.ts(self.target - timedelta(minutes=self.cadence)),
                "latest_published_at": self.ts(self.target - timedelta(minutes=self.cadence - 30)),
                "state": "stale",
            }
        )
        self.files["consumers.json"]["consumers"][0]["last_run_status"] = "stale"

    def alert_time(self) -> datetime:
        return self.target + timedelta(minutes=40)

    def write(self, cases_dir: Path, cutoff: datetime, primary: str) -> Path:
        root = cases_dir / self.case_id
        shutil.rmtree(root, ignore_errors=True)
        root.mkdir(parents=True)
        manifest = {
            "schema": "tracer-bundle/1",
            "scenario_id": f"{self.vocab.style}-{hashlib.sha256(self.case_id.encode()).hexdigest()[:8]}",
            "environment": "production",
            "project": f"{self.domain}-prod",
            "data_cutoff": stamp(cutoff),
            "primary_alert": primary,
        }
        (root / "manifest.json").write_text(json.dumps(manifest, indent=1))
        for name, payload in self.files.items():
            if payload is None:
                continue
            if name.endswith(".jsonl"):
                (root / name).write_text("".join(json.dumps(row) + "\n" for row in payload))
            else:
                (root / name).write_text(json.dumps(payload, indent=1))
        for relative, body in self.repo_files.items():
            path = root / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(body)
        return root

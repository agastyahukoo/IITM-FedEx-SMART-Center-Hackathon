import random
from datetime import datetime, timedelta, timezone
from typing import Any

from eval.challenge.world import Vocabulary, World

FINAL = Vocabulary(
    ("calder", "nimbus", "tamarind", "wicker", "fjord", "obsidian", "lantern", "meadow"),
    ("manifest", "waybill", "toll", "return", "settlement", "pallet", "route", "customs"),
    (
        ("duty_amt", "duty_amount_minor"),
        ("gross_kg", "gross_weight_kg"),
        ("hub_cd", "hub_reference"),
        ("scan_at", "scanned_at_utc"),
    ),
    ("etl-runner-blue", "loader-identity-4", "svc-warehouse-write"),
    ("ledger-primary.svc", "carrier-edge.example", "bucket-gw.region-b.local"),
    "c",
)
IST = timezone(timedelta(hours=5, minutes=30))


class FinalWorld(World):
    """A pipeline whose every task runs a complete, readable query."""

    alias = "src"

    def __init__(
        self, label: str, seed: int, tasks: int = 2, zone: timezone | None = None, cadence: int = 60
    ):
        super().__init__(label, random.Random(f"{seed}:{label}"), FINAL, tasks_count=tasks, cadence=cadence)
        if zone is not None:
            self.zone = zone

    def __post_init__(self) -> None:
        super().__post_init__()
        old = {self.service, self.pipeline, self.dashboard, self.extract, self.repo, self.reader_rev}
        old |= {self.producer_rev, *self.tables, *self.task_names}
        d, e = self.domain, self.entity
        self.service = f"{e}-gateway-{d}"
        self.pipeline = f"{d}.{e}.nightly"
        self.tables = [f"landing_{e}_{d}"] + [f"{e}_{d}_{n}" for n in ("l1", "l2", "l3", "l4", "l5")]
        self.task_names = [f"load_{e}_{d}"] + [f"{n}_{e}_{d}" for n in ("clean", "price", "sum", "ship")]
        self.dashboard = f"{e}-{d}-overview"
        self.extract = f"{e}-{d}-dispatch-file"
        self.repo = f"warehouse-{d}"
        self.reader_rev = f"{self.rng.randrange(16**8):08x}"
        self.producer_rev = f"2026.{self.rng.randint(1, 9)}.{self.rng.randint(1, 30)}"
        self.tasks = self.task_names[: self.tasks_count]
        self.outputs = self.tables[: self.tasks_count + 1]
        self.line = 4
        self.col = 3
        self.failed_revision: str | None = None
        self.identifiers -= old
        self.identifiers |= {self.service, self.pipeline, self.dashboard, self.extract, self.repo}
        self.identifiers |= {self.reader_rev, self.producer_rev, *self.tables, *self.task_names}

    def path_of(self, task: str) -> str:
        return f"models/{task}.sql"

    def columns_of(self, task: str) -> list[str]:
        a = self.alias
        return [f"{a}.id", f"{a}.status", f"{a}.{self.old_field}", f"{a}.updated_at"]

    def sql_for(self, task: str) -> str:
        columns = ",\n".join(f"  {c}" for c in self.columns_of(task))
        return f"select\n{columns}\nfrom {self.input_of(task)} as {self.alias}\nwhere {self.alias}.status <> 'void'\n"

    def at(self, minutes: float) -> datetime:
        return self.target + timedelta(minutes=minutes)

    def change(self, minutes: float, **record: Any) -> dict[str, Any]:
        item = {
            "deploy_id": f"chg-{self.rng.randint(10000, 99999)}",
            "deployed_at": self.ts(self.at(minutes)),
            **record,
        }
        self.files["deployments.json"]["deployments"].append(item)
        for key in ("revision", "previous_revision"):
            if item.get(key):
                self.identifiers.add(str(item[key]))
        return item

    def release(self, task: str, body: str, minutes: float, summary: str) -> str:
        """Deploy a new version of one query, and let the failing batch run it."""
        revision = f"{self.rng.randrange(16**8):08x}"
        self.repo_files[f"repo/{self.repo}/{revision}/{self.path_of(task)}"] = body
        self.change(
            minutes,
            target=self.pipeline,
            kind="reader",
            repo=self.repo,
            revision=revision,
            previous_revision=self.reader_rev,
            files=[self.path_of(task)],
            summary=summary,
        )
        for run in self.files["pipeline_runs.json"]["runs"]:
            if run["batch"] == self.ts(self.target):
                run["code_revision"] = revision
        for job in self.files["warehouse_jobs.json"]["jobs"]:
            if job["job_id"] == self.job_id(job["task"], self.target) and job["task"] == task:
                job["query_file"]["revision"] = revision
        return revision

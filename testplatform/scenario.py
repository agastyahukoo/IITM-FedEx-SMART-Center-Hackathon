import json
import random
import shutil
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from eval.challenge.cases import SPECS
from eval.challenge.world import Vocabulary, World

PLATFORM = Vocabulary(
    ("aurora", "basalt", "cinder", "delta", "fjord", "harbor", "lagoon", "mesa"),
    ("booking", "telemetry", "settlement", "manifest", "pallet", "route", "receipt", "slot"),
    (
        ("amount_cents", "amount_minor"),
        ("dock_id", "dock_ref"),
        ("route_no", "route_number"),
        ("scan_ts", "scanned_at"),
    ),
    ("sa-platform-loader", "svc-ingest-7", "etl-runner-blue"),
    ("warehouse-pg.lab.internal", "carrier-api.example.net", "blob.lab.local"),
    "b",
)
SCENARIOS = {
    "schema_change": "schema_task_pg_free",
    "permission_removed": "permission_load_free",
    "memory_change": "memory_config_freshness",
    "provider_outage": "provider_task",
    "false_alarm": "false_alarm_task",
    "unfamiliar": "unknown_deadlock",
}


@dataclass
class Fresh:
    project: str
    folder: Path
    alert: dict[str, Any]
    expected: dict[str, Any]


def fresh(scenario: str, root: Path, seed: int, now: datetime | None = None) -> Fresh:
    spec = next(s for s in SPECS if s.name == SCENARIOS[scenario])
    rng = random.Random(f"platform:{seed}:{scenario}")
    world = World(f"p{seed}", rng, PLATFORM, tasks_count=spec.tasks, cadence=spec.cadence, naive=spec.naive)
    moment = (now or datetime.now(UTC)).astimezone(UTC)
    target = moment.replace(minute=0, second=0, microsecond=0) - timedelta(hours=2)
    world.target = target
    world.batches = [target - timedelta(minutes=world.cadence * i) for i in range(9, -1, -1)]
    built = spec.builder(world)
    staging = root / ".staging" / world.case_id
    world.write(staging.parent, built.cutoff, built.primary)
    project = f"{world.domain}-lab-{rng.randrange(16**6):06x}"
    folder = root / project
    shutil.rmtree(folder, ignore_errors=True)
    shutil.move(str(staging), folder)
    shutil.rmtree(root / ".staging", ignore_errors=True)
    (folder / "manifest.json").unlink()
    alerts = json.loads((folder / "alerts.json").read_text())["alerts"]
    alert = next(
        a for a in alerts if a.get("alert_id") == built.primary or a.get("source_event_id") == built.primary
    )
    alert = {k: v for k, v in alert.items() if k not in {"source_event_id"}} | {
        "project": project,
        "environment": "production",
    }
    return Fresh(
        project, folder, alert, built.answer | {"scenario": scenario, "cutoff": built.cutoff.isoformat()}
    )

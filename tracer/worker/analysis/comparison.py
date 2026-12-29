from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

MATCH_KEYS = ("project", "environment", "region", "partition_type", "backfill")
DIFF_KEYS = (
    "code_revision",
    "producer_revision",
    "config_revision",
    "identity",
    "contract_version",
    "schema_version",
    "input_table",
    "referenced_tables",
    "destination_table",
    "policy_id",
    "runtime",
)


@dataclass(frozen=True)
class TaskRun:
    evidence_id: str
    run_id: str
    task: str
    batch: datetime
    status: str
    attributes: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class Comparison:
    failing: TaskRun
    healthy: TaskRun | None
    differences: list[dict[str, Any]]
    note: str


def comparable(failing: TaskRun, candidate: TaskRun) -> bool:
    return (
        candidate.task == failing.task
        and candidate.status == "success"
        and candidate.batch < failing.batch
        and all(candidate.attributes.get(k) == failing.attributes.get(k) for k in MATCH_KEYS)
    )


def diff_attributes(
    failing: dict[str, Any], healthy: dict[str, Any], keys: tuple[str, ...] = DIFF_KEYS
) -> list[dict[str, Any]]:
    changes = []
    for key in keys:
        if (key in failing or key in healthy) and failing.get(key) != healthy.get(key):
            changes.append(
                {
                    "attribute": key,
                    "healthy": healthy.get(key),
                    "failing": failing.get(key),
                    "standing": "unknown"
                    if healthy.get(key) is None or failing.get(key) is None
                    else "different",
                }
            )
    return changes


def select_comparison(failing: TaskRun, runs: list[TaskRun]) -> Comparison:
    candidates = sorted((r for r in runs if comparable(failing, r)), key=lambda r: r.batch, reverse=True)
    if not candidates:
        return Comparison(
            failing, None, [], "no comparable success; relying on contracts and failure diagnostics"
        )
    healthy = candidates[0]
    return Comparison(
        failing, healthy, diff_attributes(failing.attributes, healthy.attributes), "comparable success found"
    )

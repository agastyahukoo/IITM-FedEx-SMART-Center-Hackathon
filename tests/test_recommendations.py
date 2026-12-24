import json
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import Engine

from eval.run_eval import ANSWERS
from tests.test_worker_e2e import run_case

GENERIC = (
    "review the verified mechanism",
    "escalate to the owner of",
    "with the owner of",
    "review the entitlement of the identity",
    "the upstream source is late or throttled",
)
CASES = sorted(path.stem for path in ANSWERS.glob("*.json"))


async def recommendation(
    name: str, tmp_path: Path, migrator: Engine, gateway: Engine, worker: Engine
) -> dict[str, Any]:
    content, _ = await run_case(tmp_path, name, migrator, gateway, worker)
    return content["recommendation"]


def mentions(rec: dict[str, Any], *terms: str) -> None:
    text = json.dumps(rec)
    assert all(term in text for term in terms), (terms, rec["description"])


@pytest.mark.parametrize("name", CASES)
async def test_no_case_produces_generic_advice(
    name: str, tmp_path: Path, migrator_engine: Engine, gateway_db: Engine, worker_db: Engine
) -> None:
    rec = await recommendation(name, tmp_path, migrator_engine, gateway_db, worker_db)
    assert not any(phrase in rec["description"].lower() for phrase in GENERIC)
    assert len(rec["description"]) > 40


@pytest.mark.parametrize(
    ("name", "terms"),
    [
        ("au_positive", ("sa-orchid-ingest", "bigquery.tables.getData", "orchid_booking_events", "dep-4502")),
        ("au_reworded", ("sa-quillon-intake", "bigquery.tables.getData")),
        ("if_positive", ("worker_memory_limit", "8Gi", "2Gi", "cfg-12", "dep-4510")),
        ("if_reworded", ("worker_memory_limit", "8Gi", "cfg-12")),
        ("fw_positive", ("tabular-lib 4.2.0", "tabular-lib 4.1.9")),
        ("gc_positive", ("hv-2210",)),
        ("dp_positive", ("sched-0900", "9 of 12 partitions")),
        ("ap_positive", ("503", "429")),
        ("dq_positive", ("zephyr_raw_orders", "profile departs")),
        ("sq_positive", ("duplicate keys",)),
        ("sc_positive", (".sql", "fare_minor", "fare_cents")),
    ],
)
async def test_recommendations_name_the_specifics(
    name: str,
    terms: tuple[str, ...],
    tmp_path: Path,
    migrator_engine: Engine,
    gateway_db: Engine,
    worker_db: Engine,
) -> None:
    rec = await recommendation(name, tmp_path, migrator_engine, gateway_db, worker_db)
    mentions(rec, *terms)


async def test_access_advice_names_identity_and_permission_even_without_a_change_record(
    tmp_path: Path, migrator_engine: Engine, gateway_db: Engine, worker_db: Engine
) -> None:
    rec = await recommendation("au_missing", tmp_path, migrator_engine, gateway_db, worker_db)
    assert rec["status"] == "withheld_pending_evidence"
    mentions(rec, "sa-orchid-ingest", "bigquery.tables.getData")


async def test_config_advice_withheld_when_no_change_record_names_the_setting(
    tmp_path: Path, migrator_engine: Engine, gateway_db: Engine, worker_db: Engine
) -> None:
    rec = await recommendation("if_lookalike", tmp_path, migrator_engine, gateway_db, worker_db)
    assert rec["status"] == "withheld_pending_evidence"
    assert "setting" in rec["withheld_reason"]


async def test_code_advice_names_file_and_line(
    tmp_path: Path, migrator_engine: Engine, gateway_db: Engine, worker_db: Engine
) -> None:
    rec = await recommendation("sc_lookalike", tmp_path, migrator_engine, gateway_db, worker_db)
    assert rec["status"] == "withheld_pending_evidence"
    mentions(rec, "line", ".sql")
    verified = await recommendation("golden", tmp_path / "golden", migrator_engine, gateway_db, worker_db)
    assert verified["target"]["file"].endswith(".sql") and verified["target"]["line"] == 16

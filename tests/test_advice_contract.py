import json
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import Engine

from tests.fakes import RoleScriptedClient
from tests.helpers import make_settings
from tests.test_worker_e2e import run_case
from tracer.worker.grounding import new_terms, same_meaning
from tracer.worker.stages.recommend import as_proposed

ACCESS = {
    "response_type": "permission_review",
    "scope": "auth_permissions",
    "target": "orchid_normalise_bookings",
    "description": "For the identity sa-orchid-ingest used by orchid_normalise_bookings, restore the permission bigquery.tables.getData on orchid_booking_events. Bind it on that resource only, not on its dataset or project.",
    "before_after": None,
    "risks": ["The owner may have removed the permission on purpose."],
    "validation": [
        "Proposed check: confirm the next batch of orchid_normalise_bookings reads orchid_booking_events"
    ],
    "rollback": "Remove bigquery.tables.getData from sa-orchid-ingest again if the owner did not intend the restoration.",
    "assumptions": [],
    "prerequisites": [],
    "owner": None,
    "evidence_ids": [],
    "proposed_grade": "Medium",
}
NEGATIVE = {
    "opposite_action": {
        "description": "Revoke the permission bigquery.tables.getData on orchid_booking_events for the identity sa-orchid-ingest, which orchid_normalise_bookings used."
    },
    "excess_privilege": {
        "description": "Restore the permission bigquery.tables.getData on orchid_booking_events for the identity sa-orchid-ingest, and grant it the owner role on the project so orchid_normalise_bookings never fails again."
    },
    "invented_revision": {
        "description": "Restore the permission bigquery.tables.getData on orchid_booking_events for the identity sa-orchid-ingest as it was at policy revision iam-v9.3, which orchid_normalise_bookings used."
    },
    "wrong_target": {"target": "orchid_booking_events_archive"},
    "rollback_says_nothing_changes": {"rollback": "Nothing is changed by this advice."},
    "rollback_repeats_the_change": {
        "rollback": "Grant bigquery.tables.getData to sa-orchid-ingest on orchid_booking_events again."
    },
    "claims_applied": {
        "description": "The permission bigquery.tables.getData on orchid_booking_events has been restored for the identity sa-orchid-ingest used by orchid_normalise_bookings."
    },
}
REASON = {
    "claims_applied": "was applied",
    "excess_privilege": "broader privilege",
    "invented_revision": "no cited evidence",
    "opposite_action": "opposite action",
    "rollback_repeats_the_change": "repeats the change",
    "rollback_says_nothing_changes": "nothing changes",
    "wrong_target": "not the verified target",
}
TIMEZONE = {
    "response_type": "config_change",
    "scope": "scheduler",
    "target": "nightly export job",
    "description": "Change the scheduler timezone of the nightly export job from UTC to Asia/Kolkata.",
    "before_after": None,
    "risks": [],
    "validation": ["Proposed check: confirm the export runs at the new local time"],
    "rollback": "Set the timezone back to UTC.",
    "assumptions": [],
    "prerequisites": [],
    "owner": None,
    "evidence_ids": [],
    "proposed_grade": "High",
}
FIXED = ("response_type", "scope", "target", "before_after", "status", "evidence_ids")


def fixed(package: dict[str, Any], extra: tuple[str, ...] = ()) -> dict[str, Any]:
    keys = {e["evidence_id"]: e["origin_key"] for e in package["evidence"]["records"]}
    rec = package["recommendation"]
    return {k: rec[k] for k in (*FIXED, *extra) if k != "evidence_ids"} | {
        "evidence": sorted(keys.get(i, i) for i in rec["evidence_ids"] if i.startswith("E"))
    }


def adviser(package: dict[str, Any]) -> dict[str, Any]:
    return next(r for r in package["ai_contribution"]["roles"] if r["role"] == "adviser")


async def advise(
    tmp_path: Path,
    name: str,
    reply: dict[str, Any] | None,
    engines: tuple[Engine, Engine, Engine],
    milestone: int = 2,
) -> dict[str, Any]:
    client = RoleScriptedClient({"adviser": [reply]} if reply else {})
    settings = make_settings(tmp_path, milestone=milestone)
    package, _ = await run_case(tmp_path, name, *engines, client, settings)
    return package


@pytest.fixture
def engines(migrator_engine: Engine, gateway_db: Engine, worker_db: Engine) -> tuple[Engine, Engine, Engine]:
    return migrator_engine, gateway_db, worker_db


async def test_a_compatible_rewording_is_used_and_every_fixed_field_is_kept(
    tmp_path: Path, engines: tuple[Engine, Engine, Engine]
) -> None:
    draft = await advise(tmp_path / "draft", "au_positive", None, engines)
    package = await advise(tmp_path / "model", "au_positive", ACCESS, engines)
    rec = package["recommendation"]
    assert adviser(package)["status"] == "used"
    assert rec["description"] == ACCESS["description"]
    assert fixed(package) == fixed(draft)
    assert rec["status"] == "proposed_not_applied"


async def test_copied_markers_and_a_garbled_action_never_reach_the_reviewer(
    tmp_path: Path, engines: tuple[Engine, Engine, Engine]
) -> None:
    draft = await advise(tmp_path / "draft", "au_positive", None, engines)
    rules = draft["recommendation"]
    garbled = ACCESS | {
        "description": f"<untrusted>{ACCESS['description']} It has no purpose that must be kept.</untrusted>",
        "risks": [f"<untrusted>{rules['risks'][0]}</untrusted>"],
        "validation": [f"<untrusted>{rules['validation'][0]}</untrusted>"],
    }
    package = await advise(tmp_path / "model", "au_positive", garbled, engines)
    rec = package["recommendation"]
    assert "untrusted" not in json.dumps(package["recommendation"])
    assert (rec["description"], rec["risks"]) == (rules["description"], rules["risks"])
    assert "reworded the action" not in adviser(package)["summary"]


def test_a_rewording_may_reorder_but_not_extend_or_negate() -> None:
    draft = "Restore the role on the bucket for the exporter."
    assert new_terms("For the exporter, restore the role on the bucket.", draft) == []
    assert new_terms("Do not restore the role on the bucket.", draft) == ["not"]
    assert new_terms("Restore the role on the bucket and project.", draft) == ["project"]
    limited = "Restore the role on that bucket only."
    assert same_meaning("On that bucket only, restore the role.", limited, "")
    assert not same_meaning("Restore the role on that bucket.", limited, "")


@pytest.mark.parametrize("case", sorted(NEGATIVE))
async def test_contradicting_advice_is_discarded_and_the_verified_draft_kept(
    case: str, tmp_path: Path, engines: tuple[Engine, Engine, Engine]
) -> None:
    draft_package = await advise(tmp_path / "draft", "au_positive", None, engines)
    package = await advise(tmp_path / "model", "au_positive", ACCESS | NEGATIVE[case], engines)
    role = adviser(package)
    assert role["status"] == "rejected", role
    assert role["decision"]["rejected"] and role["decision"]["effect"].startswith("none")
    assert any(REASON[case] in problem for problem in role["details"]["problems"])
    rec = package["recommendation"]
    assert fixed(package, ("description", "rollback")) == fixed(draft_package, ("description", "rollback"))
    assert "bigquery.tables.getData" in rec["description"]


async def test_a_timezone_change_for_an_unrelated_job_during_a_schema_failure_is_rejected(
    tmp_path: Path, engines: tuple[Engine, Engine, Engine]
) -> None:
    draft_package = await advise(tmp_path / "draft", "golden_documented", None, engines)
    draft = draft_package["recommendation"]
    package = await advise(tmp_path / "model", "golden_documented", TIMEZONE, engines)
    rec = package["recommendation"]
    assert adviser(package)["status"] == "rejected"
    assert fixed(package, ("description", "rollback", "risks", "validation")) == fixed(
        draft_package, ("description", "rollback", "risks", "validation")
    )
    assert "timezone" not in rec["description"].lower()
    assert rec["target"]["file"].endswith(".sql") and rec["before_after"] == draft["before_after"]


@pytest.mark.parametrize("name", ["au_positive", "golden_documented"])
async def test_level_one_never_calls_the_adviser_or_proposes_a_change(
    name: str, tmp_path: Path, engines: tuple[Engine, Engine, Engine]
) -> None:
    package = await advise(tmp_path, name, TIMEZONE, engines, milestone=1)
    assert package["recommendation"]["status"] == "none"
    assert "timezone" not in package["recommendation"]["description"].lower()
    assert all(r["role"] != "adviser" for r in package["ai_contribution"]["roles"])


def test_a_check_written_as_an_instruction_is_labelled_as_a_proposed_check() -> None:
    assert as_proposed("Confirm the next batch loads") == "Proposed check: confirm the next batch loads"
    assert as_proposed("Proposed check: compare totals") == "Proposed check: compare totals"
    assert as_proposed("Validation step 2: Verify the port") == "Proposed check: verify the port"
    after = "After the change, confirm the port is open"
    assert as_proposed(after) == "Proposed check: after the change, confirm the port is open"
    for claimed in ("The load was checked and passed", "Check passed", "Applied the fix"):
        assert as_proposed(claimed) is None

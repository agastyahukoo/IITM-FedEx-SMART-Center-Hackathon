"""What the model adds where the rules stop: leads to check, kept apart from the conclusion."""

import json
from pathlib import Path
from typing import Any

from sqlalchemy import Engine

from tests.fakes import RoleScriptedClient
from tests.helpers import make_settings
from tests.test_ai_contribution import role
from tests.test_worker_e2e import run_case
from tracer.domain.evidence import Evidence
from tracer.exports.render import render_html, render_markdown
from tracer.model.schemas import SuggestedLead
from tracer.worker.leads import checked

OPEN_CASE = "gc_missing"


def lead(**changes: Any) -> dict[str, Any]:
    return {
        "explanation": "The storage service was briefly unavailable to zephyr_stage_orders.",
        "reason": "zephyr_stage_orders reported backend error 503.",
        "supporting_ids": ["E1"],
        "check": "Read the log of zephyr_stage_orders around the failure.",
    } | changes


async def test_a_lead_is_kept_only_with_records_behind_it_and_changes_no_conclusion(
    tmp_path: Path, migrator_engine: Engine, gateway_db: Engine, worker_db: Engine
) -> None:
    engines = (migrator_engine, gateway_db, worker_db)
    plain, _ = await run_case(tmp_path / "a", OPEN_CASE, *engines)
    said = next(r["evidence_id"] for r in plain["evidence"]["records"] if "503" in (r["excerpt"] or ""))
    replies = [
        lead(supporting_ids=[said]),
        lead(supporting_ids=["E999"]),
        lead(explanation="Zephyrine the vendor changed 918273 files overnight."),
    ]
    model = RoleScriptedClient({"lead": [{"leads": replies}]})
    package, _ = await run_case(tmp_path / "b", OPEN_CASE, *engines, model)
    [kept] = package["diagnosis"]["leads"]
    assert kept["explanation"] == replies[0]["explanation"] and kept["evidence_ids"] == [said]
    for held in ("cause_grade", "root_cause_statement", "failure_class"):
        assert package["diagnosis"][held] == plain["diagnosis"][held]
    assert package["recommendation"]["response_type"] == plain["recommendation"]["response_type"]
    entry = role(package, "lead")
    assert (entry["status"], entry["accepted"], entry["rejected"]) == ("used", 1, 2)
    assert plain["diagnosis"]["leads"] == []
    for shown in (render_markdown(package), render_html(package)):
        assert replies[0]["explanation"] in shown and replies[0]["check"] in shown


async def test_no_lead_is_asked_for_when_the_rules_found_the_cause(
    tmp_path: Path, migrator_engine: Engine, gateway_db: Engine, worker_db: Engine
) -> None:
    model = RoleScriptedClient({"lead": [{"leads": [lead()]}]})
    package, _ = await run_case(tmp_path, "golden_documented", migrator_engine, gateway_db, worker_db, model)
    assert "lead" not in model.roles and package["diagnosis"]["leads"] == []


async def test_focused_use_spends_model_time_only_where_the_rules_are_stuck(
    tmp_path: Path, migrator_engine: Engine, gateway_db: Engine, worker_db: Engine
) -> None:
    engines = (migrator_engine, gateway_db, worker_db)
    settled = RoleScriptedClient({})
    settings = make_settings(tmp_path / "a", model={"use": "focused", "enabled": True})
    package, _ = await run_case(tmp_path / "a", "golden_documented", *engines, settled, settings)
    assert settled.roles == [] and package["diagnosis"]["cause_grade"] == "High"
    plain, _ = await run_case(tmp_path / "plain", OPEN_CASE, *engines)
    said = next(r["evidence_id"] for r in plain["evidence"]["records"] if "503" in (r["excerpt"] or ""))
    stuck = RoleScriptedClient({"planner": [], "lead": [{"leads": [lead(supporting_ids=[said])]}]})
    settings = make_settings(tmp_path / "b", model={"use": "focused", "enabled": True})
    package, _ = await run_case(tmp_path / "b", OPEN_CASE, *engines, stuck, settings)
    assert set(stuck.roles) <= {"planner", "lead"} and "lead" in stuck.roles
    assert package["diagnosis"]["leads"] and json.dumps(package["ai_contribution"])


def test_a_record_the_lead_names_but_does_not_cite_is_added() -> None:
    def record(number: int, kind: str, excerpt: str) -> Evidence:
        return Evidence.model_construct(
            evidence_id=f"E{number}", source_type=kind, excerpt=excerpt, values={}, event_time=None
        )

    offered = {
        "E1": record(1, "service_log", "load_orders: disk quota reached"),
        "E2": record(2, "deployment_event", "storage-agent v3 was released, 21 nodes"),
    }

    def read(reason: str) -> tuple[list[str], str | None]:
        return checked(
            SuggestedLead(**lead(reason=reason, explanation="A full disk.", check="Read the log.")), offered
        )

    assert read("The service_log of load_orders says the disk quota was reached.") == (["E1"], None)
    assert read("load_orders reached its disk quota after storage-agent was released.") == (
        ["E1", "E2"],
        None,
    )
    assert read("load_orders reached its disk quota on 21 nodes.")[1] is not None
    assert read("load_orders reached its disk quota because of mail-relay.")[1] is not None

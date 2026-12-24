from pathlib import Path

from sqlalchemy import Engine

from tests.fakes import ScriptedModelClient
from tests.helpers import ROOT, make_case, make_context, make_state
from tracer.domain.reasoning import HypothesisStatus
from tracer.model.client import ModelClient
from tracer.model.prompts import PromptLibrary
from tracer.playbooks.registry import PlaybookRegistry
from tracer.worker.deps import Deps
from tracer.worker.stages.diagnose import diagnose
from tracer.worker.stages.investigate import investigate
from tracer.worker.stages.observe import observe


def make_deps(model: ModelClient | None = None) -> Deps:
    return Deps(
        PlaybookRegistry.load(ROOT / "playbooks"),
        model or ScriptedModelClient(unavailable=True),
        PromptLibrary(ROOT / "prompts"),
    )


async def run_investigate(tmp_path: Path, name: str, migrator: Engine, gateway: Engine, worker: Engine):
    case = make_case(tmp_path, name, migrator, gateway)
    ctx = make_context(case, worker)
    state = await observe(ctx, make_state(case))
    deps = make_deps()
    for _ in range(3):
        state = await investigate(ctx, state, deps)
        if state.next_stage != "investigate":
            break
    return ctx, state


def statuses(state) -> dict[str, HypothesisStatus]:
    return {h.mechanism: h.status for h in state.hypotheses}


async def test_golden_supports_removed_field_and_rejects_rate_limit(
    tmp_path: Path, migrator_engine: Engine, gateway_db: Engine, worker_db: Engine
) -> None:
    ctx, state = await run_investigate(tmp_path, "golden", migrator_engine, gateway_db, worker_db)
    found = statuses(state)
    assert HypothesisStatus.supported in found.values()
    supported = [
        h for h in state.hypotheses if h.status is HypothesisStatus.supported and h.source != "generic"
    ]
    assert len(supported) == 1 and supported[0].failure_class == "schema_contract"
    assert state.comparison["healthy_evidence"] and state.observed_differences == []
    assert state.timeline and any(t.kind == "schema_change" for t in state.timeline)
    assert state.next_stage == "diagnose"


async def test_identical_symptoms_different_causes(
    tmp_path: Path, migrator_engine: Engine, gateway_db: Engine, worker_db: Engine
) -> None:
    _, golden = await run_investigate(tmp_path / "g", "golden", migrator_engine, gateway_db, worker_db)
    _, refresh = await run_investigate(
        tmp_path / "r", "a3_refresh_failed", migrator_engine, gateway_db, worker_db
    )
    assert golden.locations["first_failing_component"] != refresh.locations["first_failing_component"]
    assert {h.mechanism for h in golden.hypotheses if h.status is HypothesisStatus.supported} != {
        h.mechanism for h in refresh.hypotheses if h.status is HypothesisStatus.supported
    }


async def test_every_round_is_traced(
    tmp_path: Path, migrator_engine: Engine, gateway_db: Engine, worker_db: Engine
) -> None:
    ctx, state = await run_investigate(tmp_path, "golden", migrator_engine, gateway_db, worker_db)
    assert state.checks_done
    assert ctx.budget is not None


async def diagnosed(tmp_path: Path, name: str, migrator: Engine, gateway: Engine, worker: Engine):
    ctx, state = await run_investigate(tmp_path, name, migrator, gateway, worker)
    return ctx, await diagnose(ctx, state, make_deps())


async def test_golden_diagnosis_is_high_s2_with_impact(
    tmp_path: Path, migrator_engine: Engine, gateway_db: Engine, worker_db: Engine
) -> None:
    _, state = await diagnosed(tmp_path, "golden", migrator_engine, gateway_db, worker_db)
    assert state.cause["grade"] == "High" and state.severity["level"] == "S2"
    assert {(i.asset, i.status) for i in state.impact} == {
        ("zephyr-sales-dashboard", "confirmed_affected"),
        ("zephyr-finance-extract", "at_risk"),
    }
    assert all(c.status.value == "established" for c in state.claims if c.on_chain)


async def test_thin_evidence_is_low_and_lists_missing_checks(
    tmp_path: Path, migrator_engine: Engine, gateway_db: Engine, worker_db: Engine
) -> None:
    _, state = await diagnosed(tmp_path, "a2_thin", migrator_engine, gateway_db, worker_db)
    assert state.cause["grade"] == "Low" and state.cause["missing"]
    assert state.stop_reason and state.loops[-1].stop_reason == state.stop_reason


async def test_removing_the_reader_evidence_lowers_the_grade(
    tmp_path: Path, migrator_engine: Engine, gateway_db: Engine, worker_db: Engine
) -> None:
    _, golden = await diagnosed(tmp_path / "g", "golden", migrator_engine, gateway_db, worker_db)
    _, thin = await diagnosed(tmp_path / "t", "a2_thin", migrator_engine, gateway_db, worker_db)
    assert golden.cause["grade"] != thin.cause["grade"]


async def test_other_cause_classes_are_diagnosed_differently(
    tmp_path: Path, migrator_engine: Engine, gateway_db: Engine, worker_db: Engine
) -> None:
    _, late = await diagnosed(tmp_path / "l", "a4_late_source", migrator_engine, gateway_db, worker_db)
    _, refresh = await diagnosed(tmp_path / "r", "a3_refresh_failed", migrator_engine, gateway_db, worker_db)
    assert late.failure_class_final == "api_dependency"
    assert refresh.cause["mechanism"] == "downstream_step_failed_after_upstream_success"


async def test_model_cannot_raise_grade_or_cite_unknown_evidence(
    tmp_path: Path, migrator_engine: Engine, gateway_db: Engine, worker_db: Engine
) -> None:
    ctx, state = await run_investigate(tmp_path, "a2_thin", migrator_engine, gateway_db, worker_db)
    bad = {
        "claims": [
            {
                "subject": "x",
                "relation": "caused",
                "object": "y",
                "kind": "inferred",
                "supporting_ids": ["E9999"],
            }
        ],
        "open_questions": [],
        "proposed_grade": "High",
    }
    state = await diagnose(ctx, state, make_deps(ScriptedModelClient([bad])))
    assert state.cause["grade"] == "Low"
    assert not any(c.origin == "model" for c in state.claims)

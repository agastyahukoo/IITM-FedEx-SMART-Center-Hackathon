from datetime import timedelta
from pathlib import Path

from sqlalchemy import Engine

from tests.test_investigate import diagnosed
from tracer.domain.base import Grade
from tracer.domain.reasoning import Claim, ClaimKind, ClaimStatus
from tracer.worker.analysis.facts import evaluate_all
from tracer.worker.analysis.traversal import build_graph
from tracer.worker.grading import grade_advice, lower_only
from tracer.worker.stages.investigate import fact_context
from tracer.worker.validator import ValidationContext, validate_claim


async def golden_context(tmp_path: Path, migrator: Engine, gateway: Engine, worker: Engine):
    ctx, state = await diagnosed(tmp_path, "golden", migrator, gateway, worker)
    fc = fact_context(ctx, state)
    evaluate_all(fc)
    graph = build_graph([(e["from"], e["to"], e["verification"]) for e in state.edges])
    vc = ValidationContext(
        ctx.book,
        fc.results,
        state.hypotheses,
        graph,
        state.locations["first_failing_component"],
        state.open_questions,
    )
    return state, vc


def claim(**fields) -> Claim:
    base = {
        "claim_id": "CX",
        "relation": "observed",
        "object": "x",
        "kind": ClaimKind.observed,
        "supporting_ids": ["E1"],
    }
    return Claim(**{**base, **fields})


async def test_fabricated_quote_is_rejected(
    tmp_path: Path, migrator_engine: Engine, gateway_db: Engine, worker_db: Engine
) -> None:
    _, vc = await golden_context(tmp_path, migrator_engine, gateway_db, worker_db)
    result = validate_claim(claim(quoted=["this sentence appears in no record"]), vc)
    assert result.status is ClaimStatus.rejected
    assert result.validator_results["citation_integrity"].startswith("fail")


async def test_unknown_and_cross_incident_ids_are_rejected(
    tmp_path: Path, migrator_engine: Engine, gateway_db: Engine, worker_db: Engine
) -> None:
    _, vc = await golden_context(tmp_path, migrator_engine, gateway_db, worker_db)
    assert validate_claim(claim(supporting_ids=["E9999"]), vc).status is ClaimStatus.rejected
    assert validate_claim(claim(supporting_ids=[]), vc).status is ClaimStatus.rejected


async def test_trigger_after_failure_fails_temporal_order(
    tmp_path: Path, migrator_engine: Engine, gateway_db: Engine, worker_db: Engine
) -> None:
    state, vc = await golden_context(tmp_path, migrator_engine, gateway_db, worker_db)
    mechanism = next(c for c in state.claims if c.relation == "caused")
    late = mechanism.model_copy(update={"cause_time": mechanism.effect_time + timedelta(hours=1)})
    assert validate_claim(late, vc).validator_results["temporal_order"].startswith("fail")


async def test_timing_alone_never_establishes_cause(
    tmp_path: Path, migrator_engine: Engine, gateway_db: Engine, worker_db: Engine
) -> None:
    state, vc = await golden_context(tmp_path, migrator_engine, gateway_db, worker_db)
    mechanism = next(c for c in state.claims if c.relation == "caused")
    result = validate_claim(mechanism.model_copy(update={"mechanism_fact": None}), vc)
    assert result.status is not ClaimStatus.established and result.validator_results["mechanism"].startswith(
        "fail"
    )
    assert result.validator_results["grounding"].startswith("fail")


async def test_current_file_cannot_prove_earlier_revision(
    tmp_path: Path, migrator_engine: Engine, gateway_db: Engine, worker_db: Engine
) -> None:
    state, vc = await golden_context(tmp_path, migrator_engine, gateway_db, worker_db)
    reader = next(c for c in state.claims if c.revision)
    result = validate_claim(reader.model_copy(update={"revision": "another-revision"}), vc)
    assert result.validator_results["relevance"].startswith("fail")


async def test_reachability_alone_is_not_confirmed_impact(
    tmp_path: Path, migrator_engine: Engine, gateway_db: Engine, worker_db: Engine
) -> None:
    state, vc = await golden_context(tmp_path, migrator_engine, gateway_db, worker_db)
    affected = next(c for c in state.claims if c.relation == "affected")
    catalogue = next(
        i
        for i in affected.supporting_ids
        if vc.book.items.get(i) and vc.book.items[i].source_type == "asset_catalog"
    )
    only_catalogue = affected.model_copy(update={"supporting_ids": [catalogue]})
    assert validate_claim(only_catalogue, vc).validator_results["propagation"].startswith("fail")
    unreachable = affected.model_copy(update={"subject": "not-in-graph"})
    assert validate_claim(unreachable, vc).validator_results["propagation"].startswith("fail")


def test_model_can_only_lower_a_grade() -> None:
    assert lower_only(Grade.medium, Grade.high) is Grade.medium
    assert lower_only(Grade.high, Grade.low) is Grade.low
    assert lower_only(Grade.low, None) is Grade.low


def test_advice_grade_needs_verified_target_and_semantics() -> None:
    assert grade_advice(Grade.high, True, True) is Grade.high
    assert grade_advice(Grade.high, True, False) is Grade.medium
    assert grade_advice(Grade.low, True, True) is Grade.low
    assert grade_advice(Grade.high, True, True, Grade.medium) is Grade.medium


async def test_counterevidence_cannot_support_a_claim(
    tmp_path: Path, migrator_engine: Engine, gateway_db: Engine, worker_db: Engine
) -> None:
    state, vc = await golden_context(tmp_path, migrator_engine, gateway_db, worker_db)
    ident = next(iter(vc.book.items))
    result = validate_claim(claim(supporting_ids=[ident], conflicting_ids=[ident]), vc)
    assert result.status is ClaimStatus.rejected
    assert "counterevidence" in result.validator_results["citation_integrity"]


async def test_circular_and_dangling_derivations_are_rejected(
    tmp_path: Path, migrator_engine: Engine, gateway_db: Engine, worker_db: Engine
) -> None:
    _, vc = await golden_context(tmp_path, migrator_engine, gateway_db, worker_db)
    base = next(iter(vc.book.derivations.values()))
    vc.book.derivations["D90"] = base.model_copy(update={"derivation_id": "D90", "inputs": ["D91"]})
    vc.book.derivations["D91"] = base.model_copy(update={"derivation_id": "D91", "inputs": ["D90"]})
    vc.book.derivations["D92"] = base.model_copy(update={"derivation_id": "D92", "inputs": ["E9999"]})
    circular = validate_claim(claim(supporting_ids=["D90"]), vc)
    dangling = validate_claim(claim(supporting_ids=["D92"]), vc)
    assert "circular" in circular.validator_results["citation_integrity"]
    assert "not retrieved" in dangling.validator_results["citation_integrity"]
    shared = base.model_copy(
        update={"derivation_id": "D93", "inputs": [base.derivation_id, base.derivation_id]}
    )
    vc.book.derivations["D93"] = shared
    assert validate_claim(claim(supporting_ids=["D93"]), vc).validator_results["citation_integrity"] == "pass"


async def test_rule_claims_need_a_typed_predicate_not_an_existing_id(
    tmp_path: Path, migrator_engine: Engine, gateway_db: Engine, worker_db: Engine
) -> None:
    state, vc = await golden_context(tmp_path, migrator_engine, gateway_db, worker_db)
    failing = state.locations["first_failing_component"]
    healthy = state.comparison["healthy_evidence"]
    run = vc.book.items[healthy]
    wrong = claim(
        relation="failed",
        subject=failing,
        object=f"failed for batch {run.values['batch']}",
        supporting_ids=[healthy],
    )
    assert validate_claim(wrong, vc).status is ClaimStatus.rejected
    held = next(f for f, r in vc.facts.items() if r.holds is True and r.evidence_ids)
    unrelated = next(i for i in vc.book.items if i not in vc.facts[held].evidence_ids)
    cause = claim(
        relation="caused", subject="x", object="failure", mechanism_fact=held, supporting_ids=[unrelated]
    )
    result = validate_claim(cause, vc)
    assert result.validator_results["grounding"].startswith("fail")
    assert result.status is ClaimStatus.rejected
    bare = claim(relation="caused", subject="x", object="failure", supporting_ids=[unrelated])
    assert validate_claim(bare, vc).status is ClaimStatus.rejected

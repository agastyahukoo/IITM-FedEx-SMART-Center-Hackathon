import asyncio
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import Engine

from eval.model_mode import ModelRequestFailed, model_for
from tests.fakes import RoleScriptedClient
from tests.helpers import make_settings
from tests.test_worker_e2e import run_case
from tracer.common.settings import BudgetConfig, ModelConfig
from tracer.model.client import ModelResult, ModelTimeout, ModelUnavailable
from tracer.worker.budget import BudgetManager

PLANNER = {"check_order": ["K1"], "hypotheses": []}


def role(package: dict[str, Any], name: str) -> dict[str, Any]:
    return next(r for r in package["ai_contribution"]["roles"] if r["role"] == name)


class TimeoutClient(RoleScriptedClient):
    async def complete(
        self, system: str, user: str, schema: dict[str, Any], max_output_tokens: int, timeout_s: float
    ) -> ModelResult:
        raise ModelTimeout(f"no answer within {timeout_s:.0f} s")


class DownClient(RoleScriptedClient):
    async def complete(
        self, system: str, user: str, schema: dict[str, Any], max_output_tokens: int, timeout_s: float
    ) -> ModelResult:
        raise ModelUnavailable("connection refused")


class SilentCounts(RoleScriptedClient):
    async def complete(
        self, system: str, user: str, schema: dict[str, Any], max_output_tokens: int, timeout_s: float
    ) -> ModelResult:
        result = await super().complete(system, user, schema, max_output_tokens, timeout_s)
        return ModelResult(result.text, None, None, result.seconds)


async def test_a_timed_out_model_is_reported_as_timed_out_and_the_rules_conclusion_is_not_credited_to_it(
    tmp_path: Path, migrator_engine: Engine, gateway_db: Engine, worker_db: Engine
) -> None:
    package, _ = await run_case(tmp_path, "golden", migrator_engine, gateway_db, worker_db, TimeoutClient({}))
    statuses = {r["role"]: r["status"] for r in package["ai_contribution"]["roles"]}
    assert set(statuses.values()) == {"timed_out"}
    assert package["identity"]["degraded"] is True
    assert package["identity"]["reasoning"] == "rules_only"
    assert any("planner timed out" in r for r in package["identity"]["degraded_reasons"])
    assert role(package, "planner")["decision"]["effect"].startswith("none")
    assert package["observation"]["verdict"] == "REAL"


async def test_an_unreachable_model_is_unavailable_not_disabled(
    tmp_path: Path, migrator_engine: Engine, gateway_db: Engine, worker_db: Engine
) -> None:
    package, _ = await run_case(tmp_path, "golden", migrator_engine, gateway_db, worker_db, DownClient({}))
    assert role(package, "planner")["status"] == "unavailable"
    assert package["identity"]["degraded"] is True


async def test_a_role_without_budget_is_skipped(
    tmp_path: Path, migrator_engine: Engine, gateway_db: Engine, worker_db: Engine
) -> None:
    base = make_settings(tmp_path)
    tight = base.model_copy(update={"budget": base.budget.model_copy(update={"model_calls": 1})})
    client = RoleScriptedClient({"planner": [PLANNER]})
    package, _ = await run_case(tmp_path, "golden", migrator_engine, gateway_db, worker_db, client, tight)
    statuses = {r["role"]: r["status"] for r in package["ai_contribution"]["roles"]}
    assert statuses["planner"] == "used"
    assert statuses["diagnostician"] == statuses["narrator"] == "skipped"
    assert any(
        "diagnostician skipped: model call budget exhausted" in r
        for r in package["identity"]["degraded_reasons"]
    )


async def test_a_used_planner_records_its_checks_results_and_effect(
    tmp_path: Path, migrator_engine: Engine, gateway_db: Engine, worker_db: Engine
) -> None:
    client = RoleScriptedClient({"planner": [PLANNER]})
    package, _ = await run_case(tmp_path, "golden", migrator_engine, gateway_db, worker_db, client)
    decision = role(package, "planner")["decision"]
    evidence = {e["evidence_id"] for e in package["evidence"]["records"]}
    assert decision["checks"] and decision["effect"] and decision["reason"]
    assert decision["result_ids"] and set(decision["result_ids"]) <= evidence
    assert package["identity"]["reasoning"] == "model"
    assert package["run_declaration"]["token_counts"] == "reported"


async def test_missing_token_counts_are_marked_estimated(
    tmp_path: Path, migrator_engine: Engine, gateway_db: Engine, worker_db: Engine
) -> None:
    client = SilentCounts({"planner": [PLANNER]})
    package, _ = await run_case(tmp_path, "golden", migrator_engine, gateway_db, worker_db, client)
    assert package["run_declaration"]["token_counts"] == "partly_estimated"
    assert package["run_declaration"]["tokens"]["input"] > 0


def test_level_one_keeps_no_time_for_the_adviser() -> None:
    config = BudgetConfig(reserve_s=60)
    both = BudgetManager.start(config, 900, clock=lambda: 0.0)
    level_one = BudgetManager.start(config, 900, clock=lambda: 0.0)
    level_one.inactive = {"adviser"}
    assert level_one.role_wait("diagnostician") >= both.role_wait("diagnostician")
    available = 900 - config.reserve_s
    kept = sum(config.role_wait_s.get(r, 0) for r in ("narrator",))
    assert level_one.role_wait("diagnostician") == min(config.role_wait_s["diagnostician"], available - kept)


def test_rules_mode_needs_no_model() -> None:
    client, record = asyncio.run(model_for("rules"))
    assert client is None and record["mode"] == "rules_only"


def test_a_requested_model_that_cannot_be_verified_fails_visibly(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TRACER_MODEL__URL", "http://127.0.0.1:9")
    from tracer.common import settings

    settings.get_settings.cache_clear()
    try:
        with pytest.raises(ModelRequestFailed, match="FAILED"):
            asyncio.run(model_for("local"))
        client, record = asyncio.run(model_for("local", allow_fallback=True))
        assert client is None and record["verification"] == "FAILED"
    finally:
        settings.get_settings.cache_clear()
    assert ModelConfig().seed == 42

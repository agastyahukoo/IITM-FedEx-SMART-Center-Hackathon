import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

import httpx
import pytest
from sqlalchemy import Engine, text
from sqlalchemy.exc import DBAPIError

from tests.fakes import ScriptedModelClient
from tests.helpers import make_settings
from tracer.common.ids import new_incident_id, new_run_id
from tracer.model.client import DisabledModelClient, OllamaClient
from tracer.worker.deps import Deps
from tracer.worker.profiles import ModelRouter, active_profile


def activate(models_db: Engine, name: str, digest: str) -> str:
    stamp = datetime.now(UTC)
    verification, profile = f"ver_{digest[-6:]}{name[-3:]}", f"prof_{digest[-6:]}{name[-3:]}"
    with models_db.begin() as connection:
        connection.execute(
            text(
                "insert into model_verifications (verification_id, model_name, digest, passed, checks,"
                " created_by) values (:v, :n, :d, true, '[]', 'admin') on conflict do nothing"
            ),
            {"v": verification, "n": name, "d": digest},
        )
        connection.execute(
            text(
                "insert into model_profiles (profile_id, model_name, digest, verification_id, verified_at,"
                " created_by) values (:p, :n, :d, :v, :t, 'admin') on conflict do nothing"
            ),
            {"p": profile, "n": name, "d": digest, "v": verification, "t": stamp},
        )
        connection.execute(
            text(
                "insert into active_model (singleton, profile_id) values (true, :p)"
                " on conflict (singleton) do update set profile_id = excluded.profile_id, updated_at = now()"
            ),
            {"p": profile},
        )
    return profile


def queue_run(migrator: Engine) -> str:
    incident, run = new_incident_id(), new_run_id()
    with migrator.begin() as connection:
        connection.execute(
            text("insert into incidents (incident_id, environment, project_scope) values (:i, 'prod', 'p')"),
            {"i": incident},
        )
        connection.execute(
            text(
                "insert into runs (run_id, incident_id, data_cutoff, status) values (:r, :i, now(), 'queued')"
            ),
            {"r": run, "i": incident},
        )
    return run


def ollama_transport(models: dict[str, str]) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/tags":
            return httpx.Response(200, json={"models": [{"name": n, "digest": d} for n, d in models.items()]})
        return httpx.Response(200, json={"version": "0.9.6"})

    return httpx.MockTransport(handler)


def base_deps() -> Deps:
    return Deps(cast(Any, None), ScriptedModelClient([]), cast(Any, None))


async def test_worker_uses_the_active_profile_and_records_it(
    tmp_path: Path, models_db: Engine, worker_db: Engine, migrator_engine: Engine
) -> None:
    profile = activate(models_db, "alpha:4b", "sha256:aaaaaa111111")
    run = queue_run(migrator_engine)
    router = ModelRouter(
        make_settings(tmp_path), worker_db, ollama_transport({"alpha:4b": "sha256:aaaaaa111111"})
    )
    deps = await router.deps_for(base_deps(), run)
    assert isinstance(deps.model, OllamaClient) and deps.model.config.name == "alpha:4b"
    with migrator_engine.connect() as connection:
        recorded = connection.execute(
            text("select model_profile_id from runs where run_id = :r"), {"r": run}
        ).scalar_one()
    assert recorded == profile


async def test_activation_never_changes_a_run_already_started(
    tmp_path: Path, models_db: Engine, worker_db: Engine, migrator_engine: Engine
) -> None:
    activate(models_db, "alpha:4b", "sha256:aaaaaa111111")
    run = queue_run(migrator_engine)
    router = ModelRouter(
        make_settings(tmp_path),
        worker_db,
        ollama_transport({"alpha:4b": "sha256:aaaaaa111111", "beta:8b": "sha256:bbbbbb222222"}),
    )
    await router.deps_for(base_deps(), run)
    activate(models_db, "beta:8b", "sha256:bbbbbb222222")
    assert active_profile(worker_db).name == "beta:8b"
    resumed = await router.deps_for(base_deps(), run)
    assert isinstance(resumed.model, OllamaClient) and resumed.model.config.name == "alpha:4b"
    fresh = await router.deps_for(base_deps(), queue_run(migrator_engine))
    assert isinstance(fresh.model, OllamaClient) and fresh.model.config.name == "beta:8b"


async def test_a_changed_digest_degrades_the_run_instead_of_using_another_model(
    tmp_path: Path, models_db: Engine, worker_db: Engine, migrator_engine: Engine
) -> None:
    activate(models_db, "gamma:4b", "sha256:cccccc333333")
    router = ModelRouter(
        make_settings(tmp_path), worker_db, ollama_transport({"gamma:4b": "sha256:dddddd444444"})
    )
    deps = await router.deps_for(base_deps(), queue_run(migrator_engine))
    assert isinstance(deps.model, DisabledModelClient)


async def test_evaluation_lock_ignores_profiles(
    tmp_path: Path, models_db: Engine, worker_db: Engine, migrator_engine: Engine
) -> None:
    activate(models_db, "alpha:4b", "sha256:aaaaaa111111")
    settings = make_settings(tmp_path, eval_lock=True, model={"digest": "sha256:pinned"})
    assert settings.locked
    deps = await ModelRouter(settings, worker_db).deps_for(base_deps(), queue_run(migrator_engine))
    assert isinstance(deps.model, ScriptedModelClient)


def test_only_the_models_role_can_write_profiles_and_the_active_pointer(
    api_db: Engine, worker_db: Engine, gateway_db: Engine
) -> None:
    for engine in (api_db, worker_db, gateway_db):
        with pytest.raises(DBAPIError), engine.begin() as connection:
            connection.execute(text("update active_model set profile_id = profile_id"))
        with pytest.raises(DBAPIError), engine.begin() as connection:
            connection.execute(
                text(
                    "insert into model_profiles (profile_id, model_name, digest, verification_id, verified_at,"
                    " created_by) values ('x', 'x', 'x', 'x', now(), 'x')"
                )
            )


def test_profiles_and_verifications_are_immutable(models_db: Engine, migrator_engine: Engine) -> None:
    activate(models_db, "alpha:4b", "sha256:aaaaaa111111")
    for statement in ("update model_profiles set digest = 'x'", "delete from model_verifications"):
        with pytest.raises(DBAPIError), migrator_engine.begin() as connection:
            connection.execute(text(statement))


def test_checks_column_round_trips_json(models_db: Engine) -> None:
    activate(models_db, "alpha:4b", "sha256:aaaaaa111111")
    with models_db.connect() as connection:
        value = connection.execute(text("select checks from model_verifications limit 1")).scalar_one()
    assert json.loads(json.dumps(value)) == value

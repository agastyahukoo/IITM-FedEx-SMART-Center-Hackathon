import json

import pytest
from sqlalchemy import Engine, text

from tracer.common.ids import new_incident_id, new_run_id
from tracer.db.queue import LeaseLost, claim_run, commit_stage, renew_lease


def queue_run(migrator: Engine) -> tuple[str, str]:
    incident, run = new_incident_id(), new_run_id()
    with migrator.begin() as connection:
        connection.execute(text("update runs set status = 'completed' where status in ('queued', 'running')"))
        connection.execute(
            text(
                "insert into incidents (incident_id, environment, project_scope) values (:i, 'production', 'p')"
            ),
            {"i": incident},
        )
        connection.execute(
            text(
                "insert into runs (run_id, incident_id, data_cutoff, deadline, status)"
                " values (:r, :i, now(), now() + interval '15 minutes', 'queued')"
            ),
            {"r": run, "i": incident},
        )
    return incident, run


def test_only_one_worker_claims_a_run(migrator_engine: Engine, worker_db: Engine) -> None:
    _, run = queue_run(migrator_engine)
    first = claim_run(worker_db)
    assert first is not None and first.run_id == run and not first.resumed
    assert claim_run(worker_db) is None


def test_expired_lease_is_reclaimed_and_old_worker_is_fenced(
    migrator_engine: Engine, worker_db: Engine
) -> None:
    _, run = queue_run(migrator_engine)
    old = claim_run(worker_db)
    assert old is not None
    commit_stage(worker_db, old, "observe", {"next_stage": "investigate"}, {}, {})
    with migrator_engine.begin() as connection:
        connection.execute(
            text("update runs set lease_expires_at = now() - interval '1 second' where run_id = :r"),
            {"r": run},
        )
    new = claim_run(worker_db)
    assert new is not None and new.run_id == run and new.resumed
    assert new.last_complete_stage == "observe" and new.state == {"next_stage": "investigate"}
    with pytest.raises(LeaseLost):
        commit_stage(worker_db, old, "investigate", {}, {}, {})
    with pytest.raises(LeaseLost):
        renew_lease(worker_db, run, old.lease_token)
    renew_lease(worker_db, run, new.lease_token)


def test_stage_commit_is_atomic_with_its_trace_event(migrator_engine: Engine, worker_db: Engine) -> None:
    _, run = queue_run(migrator_engine)
    claimed = claim_run(worker_db)
    assert claimed is not None
    commit_stage(worker_db, claimed, "observe", {"a": 1}, {"b": 2}, {"next": "investigate"})
    with migrator_engine.connect() as connection:
        events = connection.execute(
            text("select type, payload from run_events where run_id = :r"), {"r": run}
        ).all()
    assert [e[0] for e in events] == ["stage_completed"] and json.loads(json.dumps(events[0][1])) == {
        "next": "investigate"
    }


def test_run_ids_are_never_reused_after_completion(migrator_engine: Engine, worker_db: Engine) -> None:
    queue_run(migrator_engine)
    assert claim_run(worker_db) is not None
    assert claim_run(worker_db) is None

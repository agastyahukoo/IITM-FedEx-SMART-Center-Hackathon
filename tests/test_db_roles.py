import pytest
from sqlalchemy import Engine, text
from sqlalchemy.exc import DBAPIError


def seed_incident(engine: Engine, incident_id: str) -> None:
    with engine.begin() as connection:
        connection.execute(
            text("insert into incidents (incident_id, environment, project_scope) values (:i, 'prod', 'p')"),
            {"i": incident_id},
        )
        connection.execute(
            text(
                "insert into runs (run_id, incident_id, data_cutoff, status) values (:r, :i, now(), 'queued')"
            ),
            {"r": f"run_{incident_id}", "i": incident_id},
        )


def test_api_can_insert_queued_run_only(api_db: Engine) -> None:
    seed_incident(api_db, "INC-A")
    with pytest.raises(DBAPIError), api_db.begin() as connection:
        connection.execute(
            text(
                "insert into runs (run_id, incident_id, data_cutoff, status) values ('run_bad', 'INC-A', now(), 'running')"
            )
        )


def test_worker_cannot_insert_evidence_or_review_events(api_db: Engine, worker_db: Engine) -> None:
    seed_incident(api_db, "INC-B")
    with pytest.raises(DBAPIError), worker_db.begin() as connection:
        connection.execute(
            text(
                "insert into evidence (incident_id, evidence_id, capability, source_type, locator, locator_key,"
                " origin_key, retrieval_time, sha256) values ('INC-B','E1','x','x','{}','k','o', now(), 'h')"
            )
        )
    with pytest.raises(DBAPIError), worker_db.begin() as connection:
        connection.execute(
            text(
                "insert into review_events (incident_id, revision, fingerprint, decision, reviewer_id,"
                " idempotency_key) values ('INC-B', 1, 'f', 'approve', 'agent', 'k1')"
            )
        )


def test_worker_cannot_read_native_identity(worker_db: Engine) -> None:
    with pytest.raises(DBAPIError), worker_db.begin() as connection:
        connection.execute(text("select native_identity from resource_handles"))


def test_gateway_cannot_touch_packages_or_reviews(gateway_db: Engine) -> None:
    for statement in ("select * from packages", "select * from review_events", "select * from signals"):
        with pytest.raises(DBAPIError), gateway_db.begin() as connection:
            connection.execute(text(statement))


def test_gateway_can_insert_evidence_but_not_change_it(api_db: Engine, gateway_db: Engine) -> None:
    seed_incident(api_db, "INC-C")
    with gateway_db.begin() as connection:
        connection.execute(
            text(
                "insert into evidence (incident_id, evidence_id, capability, source_type, locator, locator_key,"
                " origin_key, retrieval_time, sha256) values ('INC-C','E1','x','x','{}','k','o', now(), 'h')"
            )
        )
    with pytest.raises(DBAPIError), gateway_db.begin() as connection:
        connection.execute(text("update evidence set excerpt = 'x' where incident_id = 'INC-C'"))


def test_one_terminal_decision_per_revision(api_db: Engine) -> None:
    seed_incident(api_db, "INC-D")
    row = {"i": "INC-D", "r": 1, "f": "fp"}
    with api_db.begin() as connection:
        connection.execute(
            text(
                "insert into review_events (incident_id, revision, fingerprint, decision, reviewer_id,"
                " idempotency_key) values (:i, :r, :f, 'approve', 'rev1', 'idem-1')"
            ),
            row,
        )
    with pytest.raises(DBAPIError), api_db.begin() as connection:
        connection.execute(
            text(
                "insert into review_events (incident_id, revision, fingerprint, decision, reviewer_id,"
                " idempotency_key) values (:i, :r, :f, 'reject', 'rev2', 'idem-2')"
            ),
            row,
        )


def test_package_insert_needs_live_lease(api_db: Engine, worker_db: Engine) -> None:
    seed_incident(api_db, "INC-E")
    run_id = "run_INC-E"
    with worker_db.begin() as connection:
        connection.execute(
            text(
                "update runs set lease_token = 'tok', lease_expires_at = now() + interval '90 s' where run_id = :r"
            ),
            {"r": run_id},
        )
    insert = text(
        "insert into packages (incident_id, revision, run_id, fingerprint, content)"
        " values ('INC-E', :rev, :r, 'fp', '{}')"
    )
    with pytest.raises(DBAPIError), worker_db.begin() as connection:
        connection.execute(insert, {"rev": 1, "r": run_id})
    with worker_db.begin() as connection:
        connection.execute(text("select set_config('tracer.lease_token', 'tok', true)"))
        connection.execute(insert, {"rev": 1, "r": run_id})
    with worker_db.begin() as connection:
        connection.execute(
            text("update runs set lease_expires_at = now() - interval '1 s' where run_id = :r"), {"r": run_id}
        )
    with pytest.raises(DBAPIError), worker_db.begin() as connection:
        connection.execute(text("select set_config('tracer.lease_token', 'tok', true)"))
        connection.execute(insert, {"rev": 2, "r": run_id})


def test_packages_are_immutable(worker_db: Engine) -> None:
    with pytest.raises(DBAPIError), worker_db.begin() as connection:
        connection.execute(text("delete from packages"))


def test_cross_incident_claim_citation_rejected(
    api_db: Engine, gateway_db: Engine, worker_db: Engine
) -> None:
    seed_incident(api_db, "INC-F")
    seed_incident(api_db, "INC-G")
    with gateway_db.begin() as connection:
        connection.execute(
            text(
                "insert into evidence (incident_id, evidence_id, capability, source_type, locator, locator_key,"
                " origin_key, retrieval_time, sha256) values ('INC-G','E1','x','x','{}','k2','o', now(), 'h2')"
            )
        )
    with worker_db.begin() as connection:
        connection.execute(
            text(
                "insert into claims (incident_id, run_id, claim_id, status, data) values ('INC-F','run_INC-F','C1','inferred','{}')"
            )
        )
    with pytest.raises(DBAPIError), worker_db.begin() as connection:
        connection.execute(
            text(
                "insert into claim_evidence (incident_id, claim_id, evidence_id, role) values ('INC-F','C1','E1','support')"
            )
        )

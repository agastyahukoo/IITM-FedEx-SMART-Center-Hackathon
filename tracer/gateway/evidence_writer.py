from datetime import datetime
from typing import Any

from sqlalchemy import Connection, Engine, text

from tracer.common.canonical import canonical_hash, canonical_json
from tracer.db.records import row_to_evidence
from tracer.domain.evidence import Evidence
from tracer.gateway.adapters.base import RawRecord
from tracer.gateway.sanitise.pipeline import Sanitised


def read_by(
    connection: Connection,
    evidence: Evidence,
    run_id: str,
    attempt_id: str,
    resource_handle: str,
    at: datetime,
) -> Evidence:
    key = {"r": run_id, "e": evidence.evidence_id}
    connection.execute(
        text(
            "insert into evidence_reads (run_id, evidence_id, incident_id, attempt_id, resource_handle,"
            " retrieval_time) values (:r, :e, :i, :a, :h, :t) on conflict (run_id, evidence_id) do nothing"
        ),
        key | {"i": evidence.incident_id, "a": attempt_id, "h": resource_handle, "t": at},
    )
    first = connection.execute(
        text(
            "select attempt_id, resource_handle, retrieval_time from evidence_reads"
            " where run_id = :r and evidence_id = :e"
        ),
        key,
    ).one()
    return evidence.model_copy(
        update={
            "run_id": run_id,
            "retrieved_by_attempt": first[0],
            "resource_handle": first[1],
            "retrieval_time": first[2],
        }
    )


class EvidenceWriter:
    def __init__(self, engine: Engine) -> None:
        self.engine = engine

    def write(
        self,
        incident_id: str,
        run_id: str,
        attempt_id: str,
        capability: str,
        resource_handle: str,
        raw: RawRecord,
        clean: Sanitised,
        retrieved_at: datetime,
    ) -> Evidence:
        locator_key = canonical_json(
            {"capability": capability, "locator": raw.locator_key or raw.locator}
        ).decode()
        digest = canonical_hash({"values": clean.values, "excerpt": clean.excerpt, "revision": raw.revision})
        params: dict[str, Any] = {
            "incident_id": incident_id,
            "run_id": run_id,
            "capability": capability,
            "source_type": raw.source_type,
            "locator": canonical_json(raw.locator).decode(),
            "locator_key": locator_key,
            "origin_key": raw.origin_key,
            "origin_group": raw.source_type,
            "handle": resource_handle,
            "event_time": raw.event_time,
            "observation_time": raw.observation_time,
            "retrieval_time": retrieved_at,
            "original_offset": raw.original_offset,
            "revision": raw.revision,
            "units": canonical_json(raw.units).decode(),
            "values": canonical_json(clean.values).decode(),
            "excerpt": clean.excerpt,
            "omitted": clean.excerpt_omitted_reason,
            "sha": digest,
            "redactions": canonical_json(clean.redactions).decode(),
            "flags": canonical_json(clean.flags).decode(),
            "attempt": attempt_id,
        }
        with self.engine.begin() as connection:
            connection.execute(
                text("select pg_advisory_xact_lock(hashtext(:k))"), {"k": f"evidence:{incident_id}"}
            )
            existing = (
                connection.execute(
                    text(
                        "select * from evidence where incident_id = :i and locator_key = :l and sha256 = :s"
                    ),
                    {"i": incident_id, "l": locator_key, "s": digest},
                )
                .mappings()
                .first()
            )
            if existing is not None:
                return read_by(
                    connection, row_to_evidence(existing), run_id, attempt_id, resource_handle, retrieved_at
                )
            number = connection.execute(
                text("select count(*) + 1 from evidence where incident_id = :i"), {"i": incident_id}
            ).scalar_one()
            params["evidence_id"] = f"E{number}"
            row = (
                connection.execute(
                    text(
                        "insert into evidence (incident_id, evidence_id, run_id, capability, source_type, locator,"
                        " locator_key, origin_key, origin_group, resource_handle, event_time, observation_time,"
                        ' retrieval_time, original_offset, revision, units, "values", excerpt, excerpt_omitted_reason,'
                        " sha256, redactions, flags, retrieved_by_attempt) values (:incident_id, :evidence_id, :run_id,"
                        " :capability, :source_type, cast(:locator as jsonb), :locator_key, :origin_key, :origin_group,"
                        " :handle, :event_time, :observation_time, :retrieval_time, :original_offset, :revision,"
                        " cast(:units as jsonb), cast(:values as jsonb), :excerpt, :omitted, :sha,"
                        " cast(:redactions as jsonb), cast(:flags as jsonb), :attempt) returning *"
                    ),
                    params,
                )
                .mappings()
                .one()
            )
            return read_by(
                connection, row_to_evidence(row), run_id, attempt_id, resource_handle, retrieved_at
            )

    def reread(
        self, records: list[Evidence], run_id: str, attempt_id: str, handle: str, at: datetime
    ) -> list[Evidence]:
        with self.engine.begin() as connection:
            return [read_by(connection, record, run_id, attempt_id, handle, at) for record in records]

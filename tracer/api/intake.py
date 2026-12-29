import json
from datetime import datetime, timedelta
from typing import Any

from fastapi import HTTPException
from sqlalchemy import Engine, text

from tracer.api.schemas import RunAccepted
from tracer.common.ids import new_incident_id, new_run_id
from tracer.common.settings import Settings
from tracer.common.timeutil import iso, parse_ts, utcnow
from tracer.db.access import project_allowed
from tracer.gateway.adapters.base import RawRecord
from tracer.gateway.sanitise.aliases import MemoryAliasStore
from tracer.gateway.sanitise.pipeline import Sanitiser
from tracer.gateway.scope import scope_name

WORDS = ("message", "description", "text")
UNKNOWN = {"name": "unknown", "type": "unknown"}


def create_incident_with_run(
    engine: Engine,
    settings: Settings,
    environment: str,
    project: str,
    signal: dict[str, Any],
    scope: dict[str, Any],
    cutoff: Any,
    parent: dict[str, Any] | None = None,
) -> RunAccepted:
    incident_id, run_id, signal_id = new_incident_id(), new_run_id(), f"sig_{new_run_id()[4:]}"
    now = utcnow()
    with engine.begin() as connection:
        if not project_allowed(connection, project, "queue"):
            raise HTTPException(status_code=404, detail="project not found")
        connection.execute(
            text("select pg_advisory_xact_lock(hashtext(:key))"),
            {"key": json.dumps([project, environment, signal["source_event_id"]])},
        )
        existing = connection.execute(
            text(
                "select i.incident_id, r.run_id from signals s join incident_signals x using (signal_id)"
                " join incidents i on i.incident_id = x.incident_id join runs r on r.incident_id = i.incident_id"
                " where s.environment = :e and s.project_scope = :p and s.source_event_id = :s order by r.created_at limit 1"
            ),
            {"e": environment, "p": project, "s": signal["source_event_id"]},
        ).first()
        if existing is not None:
            return RunAccepted(incident_id=existing[0], run_id=existing[1], duplicate=True)
        connection.execute(
            text(
                "insert into incidents (incident_id, environment, project_scope, summary)"
                " values (:i, :e, :p, cast(:s as jsonb))"
            ),
            {
                "i": incident_id,
                "e": environment,
                "p": project,
                "s": json.dumps(
                    {
                        "asset": signal["resource_ref"].get("display_name"),
                        "signal_count": 1,
                        "first_observed": signal["fired_at"],
                        "stage": "queued",
                        "deadline": (now + timedelta(seconds=settings.budget.wall_clock_s)).isoformat(),
                    }
                ),
            },
        )
        connection.execute(
            text(
                "insert into signals (signal_id, source, source_event_id, environment, project_scope, fired_at, rule,"
                " threshold, reporting_interval, resource_ref, payload_sanitised) values (:id, :src, :eid, :e, :p, :f,"
                " :r, :t, :iv, cast(:ref as jsonb), cast(:pl as jsonb))"
            ),
            {
                "id": signal_id,
                "src": signal["source"],
                "eid": signal["source_event_id"],
                "e": environment,
                "p": project,
                "f": parse_ts(signal["fired_at"]),
                "r": signal["rule"],
                "t": signal.get("threshold"),
                "iv": signal.get("reporting_interval"),
                "ref": json.dumps(signal["resource_ref"]),
                "pl": json.dumps(signal.get("payload", {})),
            },
        )
        connection.execute(
            text(
                "insert into incident_signals (incident_id, signal_id, grouping_reason) values (:i, :s, 'primary signal')"
            ),
            {"i": incident_id, "s": signal_id},
        )
        connection.execute(
            text(
                "insert into runs (run_id, incident_id, data_cutoff, deadline, accepted_at, wall_clock_s, status)"
                " values (:r, :i, :c, :d, :a, :w, 'queued')"
            ),
            {
                "r": run_id,
                "i": incident_id,
                "c": cutoff,
                "d": now + timedelta(seconds=settings.budget.wall_clock_s),
                "a": now,
                "w": settings.budget.wall_clock_s,
            },
        )
        connection.execute(
            text("insert into run_scopes (run_id, scope) values (:r, cast(:s as jsonb))"),
            {"r": run_id, "s": json.dumps(scope)},
        )
    return RunAccepted(incident_id=incident_id, run_id=run_id)


RULE_FIELDS = (
    "metric",
    "comparator",
    "percentile",
    "status_class",
    "window",
    "batch",
    "partition",
    "logical_date",
)


def cleaned(body: dict[str, Any], resource: dict[str, Any], rule: str) -> dict[str, Any]:
    record = RawRecord(
        source_type="alert",
        locator={},
        origin_key="intake",
        fields={
            "message": next((str(body[k]) for k in WORDS if body.get(k)), ""),
            "resource": {k: str(resource.get(k, "unknown"))[:200] for k in ("name", "type")},
            "rule": rule[:200],
            "threshold": body.get("threshold"),
            "reporting_interval": body.get("reporting_interval"),
            **{k: body[k] for k in RULE_FIELDS if isinstance(body.get(k), str | int | float)},
        },
        allow=["message", "resource", "rule", "threshold", "reporting_interval", *RULE_FIELDS],
        text_fields=["message"],
    )
    return Sanitiser(MemoryAliasStore()).run("intake", record).values


def identity_of(body: dict[str, Any]) -> tuple[str, str, str, dict[str, Any]]:
    told = any(isinstance(body.get(k), str) and body[k].strip() for k in WORDS)
    resource = body.get("resource", UNKNOWN if told and "bundle_handle" not in body else None)
    required = (
        body.get("source_event_id"),
        body.get("fired_at"),
        body.get("rule", "reported" if told else None),
    )
    if not isinstance(resource, dict) or any(not isinstance(v, str) or not v.strip() for v in required):
        raise ValueError("missing alert identity")
    event, fired, rule = (str(v) for v in required)
    parse_ts(fired)
    return event, fired, rule, resource


def snapshot_scope(
    engine: Engine, body: dict[str, Any], environment: str, project: str, resource: dict[str, Any]
) -> tuple[dict[str, Any], datetime]:
    handle, cutoff = body["bundle_handle"], parse_ts(body["fired_at"])
    if not isinstance(handle, str):
        raise HTTPException(status_code=422, detail="invalid snapshot handle")
    with engine.connect() as conn:
        meta = (
            conn.execute(
                text("select meta from bundles where bundle_handle=:h"), {"h": handle}
            ).scalar_one_or_none()
            or {}
        )
    primary = meta.get("primary_alert") or {}
    if not (
        meta.get("mapping_available")
        and meta.get("environment") == environment
        and meta.get("project") == project
        and primary.get("source_event_id") == body["source_event_id"]
        and primary.get("rule") == body["rule"]
        and primary.get("resource") == resource
        and primary.get("fired_at")
        and parse_ts(primary["fired_at"]) == cutoff
        and meta.get("data_cutoff")
        and parse_ts(meta["data_cutoff"]) >= cutoff
    ):
        raise HTTPException(status_code=422, detail="snapshot does not match alert identity")
    return {"bundle_handle": handle}, parse_ts(meta["data_cutoff"])


def accept_signal(
    engine: Engine,
    settings: Settings,
    body: Any,
    related: list[dict[str, Any]] | None = None,
    link: str | None = None,
) -> RunAccepted:
    try:
        if not isinstance(body, dict):
            raise ValueError("an alert is an object")
        event, fired, rule, resource = identity_of(body)
    except (KeyError, ValueError, TypeError) as error:
        raise HTTPException(status_code=422, detail="malformed alert") from error
    clean = cleaned(body, resource, rule)
    resource = clean["resource"]
    environment = (scope_name(body.get("environment"), settings.gateway.environment_aliases) or "unknown")[
        :80
    ]
    project = (scope_name(body.get("project"), settings.gateway.project_aliases) or "unknown")[:200]
    cutoff = parse_ts(fired)
    scope: dict[str, Any] = {
        "native_identity": resource,
        "live": True,
        "project": project,
        "environment": environment,
        "alert": {**clean, "source_event_id": event[:200], "fired_at": fired},
    }
    if related:
        scope["related"] = related
    if body.get("bundle_handle") is not None:
        scope, cutoff = snapshot_scope(engine, body, environment, project, resource)
    signal = {
        "source": str(body.get("source", "webhook"))[:80],
        "source_event_id": event[:200],
        "fired_at": fired,
        "rule": clean["rule"],
        "threshold": clean.get("threshold"),
        "reporting_interval": clean.get("reporting_interval"),
        "resource_ref": {
            "display_name": str(resource.get("name", "unknown"))[:200],
            "resource_type": str(resource.get("type", "unknown"))[:80],
        },
        "payload": clean | ({"link": link} if link else {}),
    }
    return create_incident_with_run(engine, settings, environment, project, signal, scope, cutoff)


def accept_report(engine: Engine, settings: Settings, project: str, words: str) -> RunAccepted:
    with engine.connect() as connection:
        row = connection.execute(
            text("select records_end from live_projects where project = :p"), {"p": project}
        ).first()
    if row is None:
        raise HTTPException(status_code=404, detail="unknown project")
    now = utcnow()
    recent = row[0] is None or now - row[0] < timedelta(hours=settings.monitor.recent_h)
    body = {
        "source_event_id": f"report:{new_run_id()[4:]}",
        "fired_at": iso(now if recent else row[0]),
        "project": project,
        "source": "person",
        "text": words,
    }
    return accept_signal(engine, settings, body)


def raise_findings(engine: Engine, settings: Settings) -> list[str]:
    raised = []
    with engine.connect() as connection:
        rows = connection.execute(
            text(
                "select finding_id, project, group_id, environment, alert from findings"
                " where status = 'new' order by finding_id"
            )
        ).all()
        others = connection.execute(
            text(
                "select group_id, project, environment, alert from findings where status = 'related' order by finding_id"
            )
        ).all()
    for finding_id, project, group, environment, alert in rows:
        body = {**alert, "project": project, "environment": environment}
        related = [a for g, p, e, a in others if (g, p, e) == (group, project, environment)]
        accepted = accept_signal(engine, settings, body, related)
        with engine.begin() as connection:
            connection.execute(
                text(
                    "update findings set incident_id = :i, status = case when finding_id = :f then 'raised'"
                    " else status end where group_id = :g and project = :p and environment = :e"
                ),
                {"i": accepted.incident_id, "f": finding_id, "g": group, "p": project, "e": environment},
            )
        raised.append(accepted.incident_id)
    return raised + join_findings(engine)


def join_findings(engine: Engine) -> list[str]:
    joined = []
    with engine.begin() as connection:
        rows = connection.execute(
            text(
                "select f.finding_id, f.project, f.environment, f.alert, f.status, o.incident_id from findings f"
                " join findings o on o.group_id = f.group_id and o.project = f.project"
                " and o.environment = f.environment and o.status = 'raised' and o.incident_id is not null"
                " where f.status in ('related', 'joined') and not exists"
                " (select 1 from signals s where s.source_event_id = f.alert ->> 'source_event_id'"
                " and s.project_scope = f.project and s.environment = f.environment)"
            )
        ).all()
        for finding_id, project, environment, alert, status, incident in rows:
            signal = f"sig_{new_run_id()[4:]}"
            connection.execute(
                text(
                    "insert into signals (signal_id, source, source_event_id, environment, project_scope, fired_at,"
                    " rule, resource_ref, payload_sanitised) values (:id, 'monitor', :eid, :e, :p, :f, :r,"
                    " cast(:ref as jsonb), cast(:pl as jsonb)) on conflict do nothing"
                ),
                {
                    "id": signal,
                    "eid": alert["source_event_id"],
                    "e": environment,
                    "p": project,
                    "f": parse_ts(alert["fired_at"]),
                    "r": alert["rule"],
                    "ref": json.dumps(
                        {
                            "display_name": alert["resource"]["name"],
                            "resource_type": alert["resource"]["type"],
                        }
                    ),
                    "pl": json.dumps({"message": alert["message"], "rule": alert["rule"]}),
                },
            )
            why = "noticed together with" if status == "related" else "noticed later, depends on"
            connection.execute(
                text(
                    "insert into incident_signals (incident_id, signal_id, grouping_reason) values (:i, :s, :w)"
                ),
                {"i": incident, "s": signal, "w": f"{why} the primary signal through the recorded lineage"},
            )
            connection.execute(
                text("update findings set incident_id = :i where finding_id = :f"),
                {"i": incident, "f": finding_id},
            )
            joined.append(incident)
    return joined

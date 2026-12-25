import hashlib
import hmac
import json
from datetime import timedelta
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy import Engine, text

from tracer.api.deps import (
    Principal,
    current_principal,
    get_engine,
    get_settings_dep,
    require_run_access,
)
from tracer.api.intake import accept_report, accept_signal, create_incident_with_run
from tracer.api.schemas import (
    BundleOut,
    EventOut,
    EvidenceOut,
    IncidentDetail,
    IncidentRow,
    ProjectOut,
    ReportIn,
    RunAccepted,
)
from tracer.common.ids import new_run_id
from tracer.common.settings import Settings
from tracer.common.timeutil import parse_ts, utcnow

router = APIRouter()
Engines = Annotated[Engine, Depends(get_engine)]
Config = Annotated[Settings, Depends(get_settings_dep)]
Reader = Annotated[Principal, Depends(current_principal)]
Runner = Annotated[Principal, Depends(require_run_access)]


@router.get("/healthz")
def healthz() -> dict[str, str]:
    return {"status": "ok"}


@router.get("/bundles")
def list_bundles(engine: Engines, principal: Reader) -> list[BundleOut]:
    with engine.connect() as connection:
        rows = connection.execute(text("select bundle_handle, label, meta from bundles order by label")).all()
    return [
        BundleOut(
            bundle_handle=row[0],
            label=row[1],
            environment=row[2].get("environment", "unknown"),
            alert_rule=(row[2].get("primary_alert") or {}).get("rule"),
            alert_asset=((row[2].get("primary_alert") or {}).get("resource") or {}).get("name"),
        )
        for row in rows
    ]


@router.post("/bundles/{handle}/runs", status_code=202)
def run_bundle(handle: str, engine: Engines, settings: Config, principal: Runner) -> RunAccepted:
    with engine.connect() as connection:
        row = connection.execute(
            text("select meta from bundles where bundle_handle = :h"), {"h": handle}
        ).first()
    if row is None:
        raise HTTPException(status_code=404, detail="unknown bundle")
    meta = row[0]
    alert = meta.get("primary_alert")
    if not alert or not meta.get("data_cutoff") or not meta.get("mapping_available"):
        raise HTTPException(status_code=422, detail="bundle has no usable primary alert or cutoff")
    resource = alert.get("resource") or {}
    nonce = new_run_id()[-8:]
    signal = {
        "source": "bundle",
        "source_event_id": f"{alert.get('source_event_id')}#{nonce}",
        "fired_at": alert["fired_at"],
        "rule": alert.get("rule") or "unknown",
        "threshold": alert.get("threshold"),
        "reporting_interval": alert.get("reporting_interval"),
        "resource_ref": {"display_name": resource.get("name"), "resource_type": resource.get("type")},
    }
    return create_incident_with_run(
        engine,
        settings,
        meta.get("environment", "unknown"),
        meta.get("project", "unknown"),
        signal,
        {"bundle_handle": handle},
        parse_ts(meta["data_cutoff"]),
    )


@router.post("/alerts", status_code=202)
async def receive_alert(request: Request, engine: Engines, settings: Config) -> RunAccepted:
    raw = await request.body()
    if len(raw) > settings.webhook.max_body_bytes:
        raise HTTPException(status_code=413, detail="body too large")
    timestamp = request.headers.get("x-tracer-timestamp", "")
    signature = request.headers.get("x-tracer-signature", "")
    try:
        sent = parse_ts(timestamp) if "T" in timestamp else None
    except ValueError:
        sent = None
    if sent is None or abs((utcnow() - sent).total_seconds()) > settings.webhook.tolerance_s:
        raise HTTPException(status_code=401, detail="timestamp outside tolerance")
    expected = hmac.new(
        settings.webhook_secret.get_secret_value().encode(), f"{timestamp}.".encode() + raw, hashlib.sha256
    ).hexdigest()
    if not hmac.compare_digest(expected, signature):
        raise HTTPException(status_code=401, detail="bad signature")
    try:
        body = json.loads(raw)
    except ValueError as error:
        raise HTTPException(status_code=422, detail="malformed alert") from error
    return accept_signal(engine, settings, body)


@router.get("/projects")
def list_projects(engine: Engines, settings: Config, principal: Reader) -> list[ProjectOut]:
    with engine.connect() as connection:
        rows = connection.execute(
            text("select project, checked_at, note from live_projects order by project")
        ).all()
    fresh = timedelta(seconds=max(60.0, 4 * settings.monitor.interval_s))
    return [
        ProjectOut(
            project=r[0], monitored=r[1] is not None and utcnow() - r[1] < fresh, checked_at=r[1], note=r[2]
        )
        for r in rows
    ]


@router.post("/reports", status_code=202)
def report_problem(report: ReportIn, engine: Engines, settings: Config, principal: Runner) -> RunAccepted:
    return accept_report(engine, settings, report.project, report.text)


INCIDENT_SQL = (
    "select i.incident_id, i.environment, i.status, i.created_at, i.summary, i.current_revision,"
    " (select count(*) from incident_signals s where s.incident_id = i.incident_id) as signals,"
    " (select decision from review_events e where e.incident_id = i.incident_id and e.revision = i.current_revision limit 1) as review,"
    " (select content->'recommendation'->>'status' = 'proposed_not_applied' from packages p"
    " where p.incident_id = i.incident_id and p.revision = i.current_revision) as proposed"
    " from incidents i"
)


def incident_row(row: Any) -> IncidentRow:
    summary = row[4] or {}
    return IncidentRow(
        incident_id=row[0],
        environment=row[1],
        status=row[2],
        created_at=row[3],
        severity=summary.get("severity"),
        asset=summary.get("asset"),
        signal_count=summary.get("signal_count") or row[6] or 1,
        first_observed=parse_ts(summary["first_observed"]) if summary.get("first_observed") else None,
        deadline=parse_ts(summary["service_due"]) if summary.get("service_due") else None,
        stage=summary.get("stage"),
        failure_class=summary.get("failure_class"),
        review_status=row[7] or ("pending" if row[2] == "awaiting_review" else "none"),
        review_subject=None if row[8] is None else "recommendation" if row[8] else "assessment",
        current_revision=row[5],
    )


@router.get("/incidents")
def list_incidents(
    engine: Engines,
    principal: Reader,
    environment: str | None = None,
    review: str | None = None,
    failure_class: str | None = None,
) -> list[IncidentRow]:
    with engine.connect() as connection:
        rows = connection.execute(text(INCIDENT_SQL + " order by i.created_at desc limit 200")).all()
    result = [incident_row(r) for r in rows]
    result = [
        r
        for r in result
        if (not environment or r.environment == environment)
        and (not review or r.review_status == review)
        and (not failure_class or r.failure_class == failure_class)
    ]
    order = {"S1": 0, "S2": 1, "S3": 2, "S4": 3}
    result.sort(key=lambda r: (r.review_status != "pending", order.get(r.severity or "", 9)))
    return result


@router.get("/incidents/{incident_id}")
def get_incident(incident_id: str, engine: Engines, principal: Reader) -> IncidentDetail:
    with engine.connect() as connection:
        row = connection.execute(text(INCIDENT_SQL + " where i.incident_id = :i"), {"i": incident_id}).first()
        if row is None:
            raise HTTPException(status_code=404, detail="incident not found")
        run = connection.execute(
            text(
                "select run_id, coalesce((select max(seq) from run_events e where e.run_id = r.run_id), 0)"
                " from runs r where incident_id = :i order by created_at desc limit 1"
            ),
            {"i": incident_id},
        ).first()
        revisions = (
            connection.execute(
                text("select revision from packages where incident_id = :i order by revision"),
                {"i": incident_id},
            )
            .scalars()
            .all()
        )
        signals = connection.execute(
            text(
                "select s.signal_id, s.source_event_id, s.rule, s.fired_at, x.grouping_reason from incident_signals x"
                " join signals s using (signal_id) where x.incident_id = :i order by s.fired_at"
            ),
            {"i": incident_id},
        ).all()
    base = incident_row(row)
    return IncidentDetail(
        **base.model_dump(),
        latest_event_seq=run[1] if run else 0,
        active_run_id=run[0] if run else None,
        revisions=list(revisions),
        signals=[
            {
                "signal_id": s[0],
                "source_event_id": s[1],
                "rule": s[2],
                "fired_at": s[3].isoformat(),
                "grouping_reason": s[4],
            }
            for s in signals
        ],
    )


@router.get("/runs/{run_id}/events")
def run_events(
    run_id: str, engine: Engines, principal: Reader, after_seq: Annotated[int, Query(ge=0)] = 0
) -> list[EventOut]:
    with engine.connect() as connection:
        rows = connection.execute(
            text(
                "select seq, ts, stage, type, payload from run_events where run_id = :r and seq > :s order by seq limit 500"
            ),
            {"r": run_id, "s": after_seq},
        ).all()
    return [EventOut(seq=r[0], ts=r[1], stage=r[2], type=r[3], payload=r[4]) for r in rows]


@router.get("/incidents/{incident_id}/evidence/{evidence_id}")
def get_evidence(incident_id: str, evidence_id: str, engine: Engines, principal: Reader) -> EvidenceOut:
    with engine.connect() as connection:
        row = (
            connection.execute(
                text(
                    "select e.*, h.display_name as resource_display_name from evidence e"
                    " left join resource_handles h on h.handle = e.resource_handle"
                    " where e.incident_id = :i and e.evidence_id = :e"
                ),
                {"i": incident_id, "e": evidence_id},
            )
            .mappings()
            .first()
        )
    if row is None:
        raise HTTPException(status_code=404, detail="evidence not found")
    return EvidenceOut(**{k: row[k] for k in EvidenceOut.model_fields if k in row and k != "availability"})

import base64
import hashlib
import hmac
import json
from datetime import datetime, timedelta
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
    IncidentPage,
    IncidentRow,
    ProjectOut,
    ReportIn,
    RunAccepted,
)
from tracer.common.ids import new_run_id
from tracer.common.settings import Settings
from tracer.common.timeutil import parse_ts, utcnow
from tracer.db.access import as_intake, as_session, intake_key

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
    with as_session(engine, principal.session_token).connect() as connection:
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
    with as_session(engine, principal.session_token).connect() as connection:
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
        as_session(engine, principal.session_token),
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
    signed = f"{timestamp}.".encode() + raw
    expected = [
        hmac.new(key.encode(), signed, hashlib.sha256).hexdigest().encode()
        for key in settings.accepted("webhook_secret")
    ]
    if not any([hmac.compare_digest(value, signature.encode()) for value in expected]):
        raise HTTPException(status_code=401, detail="bad signature")
    try:
        body = json.loads(raw)
    except ValueError as error:
        raise HTTPException(status_code=422, detail="malformed alert") from error
    with engine.connect() as connection:
        enforced = connection.scalar(text("select tracer_enforced()"))
    if enforced:
        project = settings.webhook.project
        if not project or not isinstance(body, dict) or body.get("project") != project:
            raise HTTPException(status_code=404, detail="intake not configured for this project")
        engine = as_intake(engine, project, intake_key(engine, settings, project))
    return accept_signal(engine, settings, body)


@router.get("/projects")
def list_projects(engine: Engines, settings: Config, principal: Reader) -> list[ProjectOut]:
    with as_session(engine, principal.session_token).connect() as connection:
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
    return accept_report(as_session(engine, principal.session_token), settings, report.project, report.text)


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
        component=summary.get("component"),
        headline=summary.get("headline"),
        review_status=row[7] or ("pending" if row[2] == "awaiting_review" else "none"),
        review_subject=None if row[8] is None else "recommendation" if row[8] else "assessment",
        current_revision=row[5],
    )


INBOX_SQL = (
    "select listed.*, case when review_status = 'pending' then 0 else 1 end as review_rank,"
    " case s->>'severity' when 'S1' then 0 when 'S2' then 1 when 'S3' then 2 when 'S4' then 3 else 9 end as severity_rank"
    " from (select i.incident_id, i.environment, i.status, i.created_at as created, i.summary as s,"
    " i.current_revision, (select count(*) from incident_signals x where x.incident_id = i.incident_id),"
    " coalesce((select decision from review_events e where e.incident_id = i.incident_id"
    " and e.revision = i.current_revision and e.terminal limit 1),"
    " case when i.status = 'awaiting_review' then 'pending' else 'none' end) as review_status,"
    " (select content->'recommendation'->>'status' = 'proposed_not_applied' from packages p"
    " where p.incident_id = i.incident_id and p.revision = i.current_revision)"
    " from incidents i) listed"
)


def cursor_for(row: Any) -> str:
    return base64.urlsafe_b64encode(
        json.dumps([row[9], row[10], row[3].isoformat(), row[0]]).encode()
    ).decode()


def cursor_values(cursor: str) -> dict[str, Any]:
    try:
        review, severity, when, ident = json.loads(base64.b64decode(cursor, altchars=b"-_", validate=True))
        dt = datetime.fromisoformat(when)
        if review not in (0, 1) or severity not in (0, 1, 2, 3, 9) or not dt.tzinfo:
            raise ValueError
        if not isinstance(ident, str) or not ident or len(ident) > 200:
            raise ValueError
        return {"review_rank": review, "severity_rank": severity, "when": dt, "incident": ident}
    except (ValueError, TypeError, OverflowError) as error:
        raise HTTPException(status_code=422, detail="invalid incident cursor") from error


def fetch_incidents(
    engine: Engine,
    principal: Principal,
    environment: str | None,
    review: str | None,
    failure_class: str | None,
    view: str | None,
    search: str | None,
    cursor: str | None,
    limit: int,
) -> IncidentPage:
    where = []
    params: dict[str, Any] = {"limit": limit + 1}
    for name, column, value in (
        ("environment", "environment", environment),
        ("review", "review_status", review),
        ("failure_class", "s->>'failure_class'", failure_class),
    ):
        if value:
            where.append(f"{column} = :{name}")
            params[name] = value
    if view == "pending":
        where.append("review_status = 'pending'")
    if view == "active":
        where.append("status in ('queued', 'investigating', 'running')")
    if search and search.strip():
        where.append(
            "strpos(lower(concat_ws(' ', incident_id, environment, status, review_status,"
            " s->>'asset', s->>'component', s->>'headline', s->>'failure_class', s->>'severity')), :search) > 0"
        )
        params["search"] = search.strip().lower()
    if cursor:
        params.update(cursor_values(cursor))
        where.append(
            "(review_rank, severity_rank, -extract(epoch from created), incident_id)"
            " > (:review_rank, :severity_rank, -extract(epoch from cast(:when as timestamptz)), :incident)"
        )
    filters = " where " + " and ".join(where) if where else ""
    with as_session(engine, principal.session_token).connect() as connection:
        rows = connection.execute(
            text(
                f"select * from ({INBOX_SQL}) ranked{filters}"
                " order by review_rank, severity_rank, created desc, incident_id limit :limit"
            ),
            params,
        ).all()
        counts = connection.execute(
            text(
                "select count(*), count(*) filter (where status = 'awaiting_review'),"
                " count(*) filter (where status in ('queued','investigating','running')) from incidents"
            )
        ).one()
    return IncidentPage(
        items=[incident_row(row) for row in rows[:limit]],
        next_cursor=cursor_for(rows[limit - 1]) if len(rows) > limit else None,
        all_count=counts[0],
        pending_count=counts[1],
        active_count=counts[2],
    )


@router.get("/incidents")
def list_incidents(
    engine: Engines,
    principal: Reader,
    environment: str | None = None,
    review: str | None = None,
    failure_class: str | None = None,
) -> list[IncidentRow]:
    return fetch_incidents(engine, principal, environment, review, failure_class, None, None, None, 200).items


@router.get("/incidents/page")
def page_incidents(
    engine: Engines,
    principal: Reader,
    environment: str | None = None,
    review: str | None = None,
    failure_class: str | None = None,
    view: str | None = None,
    search: Annotated[str | None, Query(max_length=200)] = None,
    cursor: Annotated[str | None, Query(max_length=512)] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> IncidentPage:
    return fetch_incidents(engine, principal, environment, review, failure_class, view, search, cursor, limit)


@router.get("/incidents/{incident_id}")
def get_incident(incident_id: str, engine: Engines, principal: Reader) -> IncidentDetail:
    with as_session(engine, principal.session_token).connect() as connection:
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
                "select s.signal_id, s.source_event_id, s.rule, s.fired_at, x.grouping_reason,"
                " s.source, s.payload_sanitised ->> 'link' from incident_signals x"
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
                "source": s[5],
                "link": s[6],
            }
            for s in signals
        ],
    )


@router.get("/runs/{run_id}/events")
def run_events(
    run_id: str, engine: Engines, principal: Reader, after_seq: Annotated[int, Query(ge=0)] = 0
) -> list[EventOut]:
    with as_session(engine, principal.session_token).connect() as connection:
        if not connection.scalar(text("select 1 from runs where run_id = :r"), {"r": run_id}):
            raise HTTPException(status_code=404, detail="run not found")
        rows = connection.execute(
            text(
                "select seq, ts, stage, type, payload from run_events where run_id = :r and seq > :s order by seq limit 500"
            ),
            {"r": run_id, "s": after_seq},
        ).all()
    return [EventOut(seq=r[0], ts=r[1], stage=r[2], type=r[3], payload=r[4]) for r in rows]


@router.get("/incidents/{incident_id}/evidence/{evidence_id}")
def get_evidence(incident_id: str, evidence_id: str, engine: Engines, principal: Reader) -> EvidenceOut:
    with as_session(engine, principal.session_token).connect() as connection:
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

from sqlalchemy import text

from alembic import op
from tracer.db.schema import (
    organizations,
    project_memberships,
    projects,
    workspace_access,
    workspace_access_events,
)

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None

FUNCTIONS = (
    """
    create function tracer_enforced() returns boolean language sql stable security definer
    set search_path = pg_catalog, public as $$
        select coalesce((select enforced from public.workspace_access where singleton), false)
    $$
    """,
    """
    create function tracer_leased_project() returns varchar language sql stable security definer
    set search_path = pg_catalog, public as $$
        select i.project_scope from public.runs r join public.incidents i using (incident_id)
        where r.run_id = current_setting('tracer.run', true)
        and r.lease_token = nullif(current_setting('tracer.run_lease', true), '')
        and r.status = 'running' and r.lease_expires_at > statement_timestamp()
    $$
    """,
    """
    create function tracer_intake_allowed(project varchar) returns boolean
    language sql stable security definer set search_path = pg_catalog, public as $$
        select coalesce(project = current_setting('tracer.intake_project', true)
          and exists (select 1 from public.projects p where p.project_scope = project
            and p.intake_digest = encode(sha256(convert_to(
              nullif(current_setting('tracer.intake_key', true), ''), 'UTF8')), 'hex')), false)
    $$
    """,
    """
    create function tracer_register_source(handle varchar, folder varchar, label varchar, meta jsonb)
    returns boolean language plpgsql security definer set search_path = pg_catalog, public as $$
    begin
        if session_user <> 'app_gateway' then return false; end if;
        if public.tracer_enforced() and not exists (
            select 1 from public.projects where project_scope = meta->>'project'
        ) then return false; end if;
        insert into public.bundles (bundle_handle, path, label, meta)
          values (handle, folder, label, meta) on conflict (bundle_handle) do nothing;
        return true;
    end
    $$
    """,
    """
    create function tracer_register_live(project varchar, last_record timestamptz) returns boolean
    language plpgsql security definer set search_path = pg_catalog, public as $$
    begin
        if session_user <> 'app_gateway' then return false; end if;
        if public.tracer_enforced() and not exists (
            select 1 from public.projects where project_scope = project
        ) then return false; end if;
        insert into public.live_projects (project, records_end) values (project, last_record)
          on conflict on constraint live_projects_pkey do update set records_end = excluded.records_end;
        return true;
    end
    $$
    """,
    """
    create function tracer_project_allowed(project varchar, action text) returns boolean
    language sql stable security definer set search_path = pg_catalog, public as $$
        select case
          when not public.tracer_enforced() then true
          when session_user in ('app_worker', 'app_gateway') then
            coalesce(public.tracer_leased_project() = project, false)
          when session_user = 'app_api' then exists (
            select 1 from public.project_memberships m join public.sessions s using (reviewer_id)
            where m.project_scope = project and s.expires_at > statement_timestamp()
            and s.token_hash = encode(sha256(convert_to(nullif(current_setting('tracer.session', true), ''), 'UTF8')), 'hex')
            and (action = 'read' or (action = 'queue' and m.role in ('operator','reviewer','owner'))
              or (action = 'review' and m.role in ('reviewer','owner')))
          ) or (action in ('read', 'queue') and public.tracer_intake_allowed(project))
          else false
        end
    $$
    """,
    """
    create function tracer_workspace_member() returns boolean language sql stable security definer
    set search_path = pg_catalog, public as $$
        select not public.tracer_enforced() or exists (
          select 1 from public.sessions s join public.project_memberships m using (reviewer_id)
          where s.expires_at > statement_timestamp()
          and s.token_hash = encode(sha256(convert_to(
            nullif(current_setting('tracer.session', true), ''), 'UTF8')), 'hex'))
    $$
    """,
    """
    create function tracer_incident_allowed(id varchar, action text) returns boolean
    language sql stable security definer set search_path = pg_catalog, public as $$
        select not public.tracer_enforced() or exists (
          select 1 from public.incidents i where i.incident_id = id
          and public.tracer_project_allowed(i.project_scope, action))
    $$
    """,
    """
    create function tracer_run_allowed(id varchar, action text) returns boolean
    language sql stable security definer set search_path = pg_catalog, public as $$
        select not public.tracer_enforced() or exists (
          select 1 from public.runs r where r.run_id = id
          and public.tracer_incident_allowed(r.incident_id, action))
    $$
    """,
    """
    create function tracer_same_incident(run varchar, incident varchar) returns boolean
    language sql stable security definer set search_path = pg_catalog, public as $$
        select not public.tracer_enforced() or run is null or exists (
          select 1 from public.runs r where r.run_id = run and r.incident_id = incident)
    $$
    """,
    """
    create function tracer_signal_matches(incident varchar, signal varchar) returns boolean
    language sql stable security definer set search_path = pg_catalog, public as $$
        select not public.tracer_enforced() or exists (
          select 1 from public.incidents i join public.signals s using (project_scope, environment)
          where i.incident_id = incident and s.signal_id = signal)
    $$
    """,
    """
    create function tracer_claim_next(token varchar, ttl integer)
    returns setof public.runs language plpgsql security definer
    set search_path = pg_catalog, public as $$
    declare claimed public.runs;
    begin
        if session_user <> 'app_worker' or ttl < 1 or ttl > 600 or length(token) < 16 then
            raise exception 'worker lease required' using errcode = '42501';
        end if;
        update public.runs set status = 'running', lease_token = token,
            lease_expires_at = now() + make_interval(secs => ttl)
        where run_id = (select run_id from public.runs where status = 'queued'
            or (status = 'running' and lease_expires_at < now())
            order by created_at, run_id for update skip locked limit 1)
        returning * into claimed;
        if found then
            update public.incidents set status = 'investigating' where incident_id = claimed.incident_id
              and status in ('queued', 'awaiting_review', 'investigating');
            return next claimed;
        end if;
    end
    $$
    """,
)

BY_INCIDENT = (
    "incident_signals",
    "resource_handles",
    "evidence",
    "evidence_reads",
    "attempts",
    "derivations",
    "assets",
    "edges",
    "hypotheses",
    "claims",
    "claim_evidence",
    "packages",
    "review_events",
    "past_incidents",
    "aliases",
)
RUN_AND_INCIDENT = {
    "evidence",
    "evidence_reads",
    "attempts",
    "derivations",
    "hypotheses",
    "claims",
    "packages",
}


def policy(table: str, readable: str, writable: str | None = None) -> None:
    connection = op.get_bind()
    connection.execute(text(f"alter table {table} enable row level security"))
    connection.execute(text(f"create policy project_read on {table} for select using ({readable})"))
    check = writable or readable
    connection.execute(text(f"create policy project_insert on {table} for insert with check ({check})"))
    connection.execute(
        text(f"create policy project_update on {table} for update using ({readable}) with check ({check})")
    )


def upgrade() -> None:
    connection = op.get_bind()
    for table in (organizations, projects, project_memberships, workspace_access, workspace_access_events):
        table.create(connection, checkfirst=True)
    connection.execute(
        text("insert into workspace_access (singleton, enforced) values (true, false) on conflict do nothing")
    )
    connection.execute(
        text(
            "create trigger workspace_access_events_immutable before update or delete "
            "on workspace_access_events for each row execute function forbid_change()"
        )
    )
    for statement in FUNCTIONS:
        connection.execute(text(statement))
    connection.execute(text("revoke all on function tracer_claim_next(varchar, integer) from public"))
    connection.execute(text("grant execute on function tracer_claim_next(varchar, integer) to app_worker"))
    for name, args, roles in (
        ("tracer_workspace_member", "", "app_api"),
        ("tracer_intake_allowed", "varchar", "app_api, app_gateway"),
        ("tracer_register_source", "varchar, varchar, varchar, jsonb", "app_gateway"),
        ("tracer_register_live", "varchar, timestamptz", "app_gateway"),
        ("tracer_leased_project", "", "app_worker, app_gateway"),
        ("tracer_enforced", "", "app_api, app_worker, app_gateway"),
        ("tracer_project_allowed", "varchar, text", "app_api, app_worker, app_gateway"),
        ("tracer_incident_allowed", "varchar, text", "app_api, app_worker, app_gateway"),
        ("tracer_run_allowed", "varchar, text", "app_api, app_worker, app_gateway"),
        ("tracer_same_incident", "varchar, varchar", "app_api, app_worker, app_gateway"),
        ("tracer_signal_matches", "varchar, varchar", "app_api, app_worker, app_gateway"),
    ):
        connection.execute(text(f"revoke all on function {name}({args}) from public"))
        connection.execute(text(f"grant execute on function {name}({args}) to {roles}"))
    for table in ("incidents", "signals"):
        policy(
            table,
            "tracer_project_allowed(project_scope, 'read')",
            "tracer_project_allowed(project_scope, 'queue')"
            if table == "signals"
            else """tracer_project_allowed(project_scope, 'queue')
                    or tracer_project_allowed(project_scope, 'review')""",
        )
    policy(
        "runs",
        """tracer_incident_allowed(incident_id, 'read') and (
        not tracer_enforced() or session_user = 'app_api' or run_id = current_setting('tracer.run', true))""",
        """(tracer_incident_allowed(incident_id, 'queue') or tracer_incident_allowed(incident_id, 'review'))
           and tracer_same_incident(parent_run_id, incident_id)""",
    )
    for table in ("run_events", "usage", "run_scopes"):
        policy(
            table,
            "tracer_run_allowed(run_id, 'read')",
            "tracer_run_allowed(run_id, 'queue') or tracer_run_allowed(run_id, 'review')",
        )
    for table in BY_INCIDENT:
        read = "tracer_incident_allowed(incident_id, 'read')"
        write = read
        if table in RUN_AND_INCIDENT:
            write += " and tracer_same_incident(run_id, incident_id)"
        if table == "incident_signals":
            write += " and tracer_signal_matches(incident_id, signal_id)"
        if table in {"review_events", "past_incidents"}:
            write = "tracer_incident_allowed(incident_id, 'review')"
        if table == "review_events":
            write += " and tracer_same_incident(follow_up_run_id, incident_id)"
        policy(table, read, write)
    policy("bundles", "tracer_project_allowed(cast(meta->>'project' as varchar), 'read')")
    monitor = "case when session_user in ('app_api', 'app_gateway') then tracer_intake_allowed(project) else false end"
    policy("live_projects", f"tracer_project_allowed(project, 'read') or {monitor}")
    policy("findings", f"tracer_project_allowed(project, 'read') or {monitor}")
    connection.execute(text("revoke insert on bundles from app_gateway"))
    connection.execute(text("revoke insert on live_projects from app_gateway"))
    connection.execute(text("revoke select on bundles from app_api"))
    connection.execute(text("grant select (bundle_handle, label, meta) on bundles to app_api"))
    connection.execute(
        text("alter table review_events drop constraint if exists review_events_idempotency_key_key")
    )
    connection.execute(
        text(
            "alter table review_events add constraint review_case_idempotency unique (incident_id, idempotency_key)"
        )
    )
    connection.execute(
        text(
            "create index if not exists incidents_inbox_order on incidents (created_at desc, incident_id desc)"
        )
    )
    connection.execute(
        text(
            "create index if not exists incidents_project_inbox on incidents (project_scope, created_at desc, incident_id desc)"
        )
    )


def downgrade() -> None:
    connection = op.get_bind()
    if connection.scalar(text("select tracer_enforced() or exists (select 1 from workspace_access_events)")):
        raise RuntimeError("restore a pre-activation backup to roll back project access")
    for table in (
        *BY_INCIDENT,
        "incidents",
        "signals",
        "runs",
        "run_events",
        "usage",
        "run_scopes",
        "bundles",
        "live_projects",
        "findings",
    ):
        for name in ("project_read", "project_insert", "project_update"):
            connection.execute(text(f"drop policy {name} on {table}"))
        connection.execute(text(f"alter table {table} disable row level security"))
    connection.execute(text("alter table review_events drop constraint review_case_idempotency"))
    connection.execute(text("alter table review_events add unique (idempotency_key)"))
    for function in (
        "tracer_claim_next(varchar, integer)",
        "tracer_signal_matches(varchar, varchar)",
        "tracer_same_incident(varchar, varchar)",
        "tracer_run_allowed(varchar, text)",
        "tracer_incident_allowed(varchar, text)",
        "tracer_project_allowed(varchar, text)",
        "tracer_register_source(varchar, varchar, varchar, jsonb)",
        "tracer_register_live(varchar, timestamptz)",
        "tracer_intake_allowed(varchar)",
        "tracer_workspace_member()",
        "tracer_leased_project()",
        "tracer_enforced()",
    ):
        connection.execute(text(f"drop function {function}"))
    connection.execute(text("drop index incidents_inbox_order, incidents_project_inbox"))
    connection.execute(text("grant select on bundles to app_api"))
    connection.execute(text("grant insert on bundles, live_projects to app_gateway"))
    for table in (workspace_access_events, workspace_access, project_memberships, projects, organizations):
        table.drop(connection)

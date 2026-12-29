from sqlalchemy import text

from alembic import op
from tracer.common.secret_files import secret_from_environment
from tracer.db.schema import legal_holds, retention_events, retention_policies

revision = "0008"
down_revision = "0007"
branch_labels = None
depends_on = None

FORBID = """
create or replace function forbid_change() returns trigger language plpgsql as $$
begin
  {exemption}
  raise exception '% rows are immutable', tg_table_name using errcode = '42501';
end $$
"""
EXEMPTION = """if tg_op = 'DELETE' and session_user = 'app_retention' and current_user <> session_user
    and tg_table_name <> 'retention_events' then return old; end if;"""

FUNCTIONS = {
    "tracer_retention_actor(varchar)": """
    create function tracer_retention_actor(actor varchar) returns varchar language plpgsql stable
    set search_path = pg_catalog, public as $$
    begin
        if session_user <> 'app_retention' or coalesce(trim(actor), '') = '' then
            raise exception 'a named retention operator is required' using errcode = '42501';
        end if;
        return left(trim(actor), 200);
    end
    $$
    """,
    "tracer_set_retention(varchar, varchar, integer, integer, boolean)": """
    create function tracer_set_retention(actor varchar, project varchar, packages integer, snapshots integer,
      undecided boolean) returns void language plpgsql security definer
    set search_path = pg_catalog, public as $$
    declare who varchar := public.tracer_retention_actor(actor);
    begin
        perform pg_advisory_xact_lock(hashtext('retention:' || project));
        insert into public.retention_policies as p
          (project_scope, package_days, snapshot_days, expire_undecided, updated_by)
          values (project, packages, snapshots, undecided, who)
          on conflict (project_scope) do update set package_days = excluded.package_days,
            snapshot_days = excluded.snapshot_days, expire_undecided = excluded.expire_undecided,
            updated_by = excluded.updated_by, updated_at = now();
        insert into public.retention_events (actor, action, project_scope, subject, detail)
          values (who, 'policy_set', project, project, jsonb_build_object('package_days', packages,
            'snapshot_days', snapshots, 'expire_undecided', undecided));
    end
    $$
    """,
    "tracer_place_hold(varchar, varchar, varchar, varchar, text)": """
    create function tracer_place_hold(actor varchar, hold varchar, project varchar, incident varchar, why text)
    returns void language plpgsql security definer set search_path = pg_catalog, public as $$
    declare who varchar := public.tracer_retention_actor(actor);
    begin
        if coalesce(trim(why), '') = '' then
            raise exception 'a legal hold needs a reason' using errcode = '22023';
        end if;
        perform pg_advisory_xact_lock(hashtext('retention:' || project));
        if incident is not null and not exists (
            select 1 from public.incidents where incident_id = incident and project_scope = project
        ) then raise exception 'no such incident in this project' using errcode = '22023'; end if;
        insert into public.legal_holds (hold_id, project_scope, incident_id, reason, placed_by)
          values (hold, project, incident, why, who);
        insert into public.retention_events (actor, action, project_scope, subject, detail)
          values (who, 'hold_placed', project, coalesce(incident, project), jsonb_build_object('hold', hold));
    end
    $$
    """,
    "tracer_release_hold(varchar, varchar)": """
    create function tracer_release_hold(actor varchar, hold varchar) returns boolean
    language plpgsql security definer set search_path = pg_catalog, public as $$
    declare who varchar := public.tracer_retention_actor(actor); held public.legal_holds;
    begin
        update public.legal_holds set released_by = who, released_at = now()
          where hold_id = hold and released_at is null returning * into held;
        if not found then return false; end if;
        insert into public.retention_events (actor, action, project_scope, subject, detail)
          values (who, 'hold_released', held.project_scope, coalesce(held.incident_id, held.project_scope),
            jsonb_build_object('hold', hold));
        return true;
    end
    $$
    """,
    "tracer_retention_plan()": """
    create function tracer_retention_plan() returns table (kind text, project varchar, subject varchar,
      incident varchar, status varchar, last_activity timestamptz, due_at timestamptz, kept_by text)
    language sql stable security definer set search_path = pg_catalog, public as $$
        with activity as (
          select i.incident_id, i.project_scope, i.status, p.package_days, p.snapshot_days, p.expire_undecided,
            greatest(i.created_at,
              (select max(r.created_at) from public.runs r where r.incident_id = i.incident_id),
              (select max(k.created_at) from public.packages k where k.incident_id = i.incident_id),
              (select max(e.created_at) from public.review_events e where e.incident_id = i.incident_id)) as seen,
            exists (select 1 from public.runs r where r.incident_id = i.incident_id
              and r.status in ('queued', 'running')) as active,
            exists (select 1 from public.legal_holds h where h.project_scope = i.project_scope
              and h.released_at is null and (h.incident_id is null or h.incident_id = i.incident_id)) as held
          from public.incidents i join public.retention_policies p using (project_scope)
          where session_user = 'app_retention'
        )
        select 'incident', a.project_scope, a.incident_id, a.incident_id, a.status, a.seen,
          a.seen + make_interval(days => a.package_days),
          case when a.held then 'legal hold' when a.active then 'investigation in progress'
            when a.status not in ('approved', 'rejected') and not a.expire_undecided then 'no decision yet' end
        from activity a where a.package_days is not null
        union all
        select 'snapshot', a.project_scope, r.run_id, a.incident_id, r.status, r.created_at,
          r.created_at + make_interval(days => a.snapshot_days),
          case when a.held then 'legal hold' when r.status in ('queued', 'running')
            then 'investigation in progress' end
        from activity a join public.runs r using (incident_id)
          join public.bundles b on b.label = r.run_id and b.meta->'collection'->>'snapshot' = r.run_id
        where a.snapshot_days is not null
        order by 7, 3
    $$
    """,
    "tracer_expire(varchar, text, varchar)": """
    create function tracer_expire(actor varchar, wanted text, target varchar) returns setof varchar
    language plpgsql security definer set search_path = pg_catalog, public as $$
    declare
        who varchar := public.tracer_retention_actor(actor);
        scope varchar; found record; run_ids varchar[]; folders varchar[]; summary jsonb;
    begin
        select i.project_scope into scope from public.incidents i where i.incident_id = target
          or i.incident_id = (select r.incident_id from public.runs r where r.run_id = target);
        perform pg_advisory_xact_lock(hashtext('retention:' || coalesce(scope, '')));
        select * into found from public.tracer_retention_plan() p
          where p.kind = wanted and p.subject = target and p.due_at <= now() and p.kept_by is null;
        if found.subject is null then
            raise exception 'this record is not due for expiry' using errcode = '42501';
        end if;
        if wanted = 'snapshot' then
            delete from public.bundles where label = target and meta->'collection'->>'snapshot' = target;
            insert into public.retention_events (actor, action, project_scope, subject, detail)
              values (who, 'snapshot_expired', found.project, target,
                jsonb_build_object('incident_id', found.incident, 'due_at', found.due_at));
            return next target;
            return;
        end if;
        perform 1 from public.runs where incident_id = target for update;
        select coalesce(array_agg(run_id order by created_at, run_id), '{}') into run_ids
          from public.runs where incident_id = target;
        select coalesce(array_agg(label), '{}') into folders from public.bundles
          where label = any(run_ids) and meta->'collection'->>'snapshot' = label;
        select jsonb_build_object('due_at', found.due_at, 'last_activity', found.last_activity,
          'status', found.status, 'runs', to_jsonb(run_ids),
          'revisions', coalesce((select jsonb_agg(jsonb_build_object('revision', k.revision,
            'fingerprint', k.fingerprint, 'created_at', k.created_at) order by k.revision)
            from public.packages k where k.incident_id = target), '[]'),
          'decisions', coalesce((select jsonb_agg(jsonb_build_object('revision', e.revision,
            'decision', e.decision, 'reviewer_id', e.reviewer_id, 'at', e.created_at) order by e.id)
            from public.review_events e where e.incident_id = target), '[]')) into summary;
        delete from public.claim_evidence where incident_id = target;
        delete from public.claims where incident_id = target;
        delete from public.hypotheses where incident_id = target;
        delete from public.derivations where incident_id = target;
        delete from public.evidence_reads where incident_id = target;
        delete from public.evidence where incident_id = target;
        delete from public.attempts where incident_id = target;
        delete from public.assets where incident_id = target;
        delete from public.edges where incident_id = target;
        delete from public.aliases where incident_id = target;
        delete from public.resource_handles where incident_id = target;
        delete from public.review_events where incident_id = target;
        delete from public.packages where incident_id = target;
        delete from public.past_incidents where incident_id = target;
        delete from public.run_events where run_id = any(run_ids);
        delete from public.run_scopes where run_id = any(run_ids);
        delete from public.usage where run_id = any(run_ids);
        delete from public.bundles where label = any(folders);
        delete from public.runs where incident_id = target;
        with dropped as (delete from public.incident_signals where incident_id = target returning signal_id)
          select array_agg(signal_id) into run_ids from dropped;
        delete from public.signals s where s.signal_id = any(run_ids)
          and not exists (select 1 from public.incident_signals x where x.signal_id = s.signal_id);
        delete from public.findings where incident_id = target;
        delete from public.incidents where incident_id = target;
        insert into public.retention_events (actor, action, project_scope, subject, detail)
          values (who, 'incident_expired', found.project, target, summary);
        return query select unnest(folders);
    end
    $$
    """,
    "tracer_expire_sessions()": """
    create function tracer_expire_sessions() returns integer language plpgsql security definer
    set search_path = pg_catalog, public as $$
    declare removed integer; more integer;
    begin
        if session_user <> 'app_retention' then
            raise exception 'a retention operator is required' using errcode = '42501';
        end if;
        delete from public.sessions where expires_at < now();
        get diagnostics removed = row_count;
        delete from public.sign_ins where expires_at < now();
        get diagnostics more = row_count;
        return removed + more;
    end
    $$
    """,
}


def upgrade() -> None:
    connection = op.get_bind()
    for table in (retention_policies, legal_holds, retention_events):
        table.create(connection, checkfirst=True)
    password = secret_from_environment("TRACER_PASSWORD_APP_RETENTION").replace("'", "")
    known = connection.scalar(text("select 1 from pg_roles where rolname = 'app_retention'"))
    if password:
        verb = "alter" if known else "create"
        connection.execute(text(f"{verb} role app_retention login password '{password}'"))
    elif not known:
        connection.execute(text("create role app_retention nologin"))
    connection.execute(text(FORBID.format(exemption=EXEMPTION)))
    connection.execute(
        text(
            "create trigger retention_events_immutable before update or delete on retention_events"
            " for each row execute function forbid_change()"
        )
    )
    connection.execute(text("grant usage on schema public to app_retention"))
    connection.execute(
        text("grant select on retention_policies, legal_holds, retention_events to app_retention")
    )
    for name, body in FUNCTIONS.items():
        connection.execute(text(body.replace(":", "\\:")))
        connection.execute(text(f"revoke all on function {name} from public"))
        connection.execute(text(f"grant execute on function {name} to app_retention"))


def downgrade() -> None:
    connection = op.get_bind()
    if connection.scalar(text("select exists (select 1 from retention_events)")):
        raise RuntimeError("restore a pre-upgrade backup to remove recorded retention events")
    for name in reversed(FUNCTIONS):
        connection.execute(text(f"drop function {name}"))
    for table in (retention_events, legal_holds, retention_policies):
        table.drop(connection)
    connection.execute(text(FORBID.format(exemption="")))
    connection.execute(text("revoke usage on schema public from app_retention"))

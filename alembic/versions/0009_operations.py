from sqlalchemy import text

from alembic import op
from tracer.db.schema import service_health

revision = "0009"
down_revision = "0008"
branch_labels = None
depends_on = None

COLUMNS = {
    "claims": "integer not null default 0",
    "claimed_at": "timestamptz",
    "started_at": "timestamptz",
    "finished_at": "timestamptz",
}
EARLIER_CLAIM = """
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
"""

FUNCTIONS = {
    "tracer_claim_next(varchar, integer, integer, integer)": (
        "app_worker",
        """
    create function tracer_claim_next(token varchar, ttl integer, per_project integer, most_claims integer)
    returns setof public.runs language plpgsql security definer
    set search_path = pg_catalog, public as $$
    declare claimed public.runs; spent public.runs;
    begin
        if session_user <> 'app_worker' or ttl < 1 or ttl > 600 or length(token) < 16
            or per_project < 1 or most_claims < 1 then
            raise exception 'worker lease required' using errcode = '42501';
        end if;
        perform pg_advisory_xact_lock(hashtext('tracer:claim'));
        for spent in select * from public.runs where status = 'running' and lease_expires_at < now()
            and claims >= most_claims for update skip locked loop
            update public.runs set status = 'failed', lease_token = null, lease_expires_at = null,
                finished_at = now(), next_seq = next_seq + 1 where run_id = spent.run_id;
            update public.incidents set status = 'failed' where incident_id = spent.incident_id;
            insert into public.run_events (run_id, seq, ts, stage, type, payload)
              values (spent.run_id, spent.next_seq, now(), coalesce(spent.stage, 'observe'), 'run_stopped',
                jsonb_build_object('outcome', 'failed', 'detail', jsonb_build_object('claims', spent.claims,
                  'reason', format('interrupted %s times without finishing', spent.claims))));
        end loop;
        update public.runs as r set status = 'running', lease_token = token,
            lease_expires_at = now() + make_interval(secs => ttl),
            claims = r.claims + 1, claimed_at = now(), started_at = coalesce(r.started_at, now()),
            deadline = case
                when r.started_at is null and r.wall_clock_s is not null
                    then now() + make_interval(secs => r.wall_clock_s)
                when r.started_at is not null and r.lease_expires_at < now()
                    then r.deadline + (now() - r.lease_expires_at)
                else r.deadline end
        where r.run_id = (
            with live as (
                select i.project_scope as project, count(*) as running
                from public.runs a join public.incidents i using (incident_id)
                where a.status = 'running' and a.lease_expires_at >= now() group by 1),
            recent as (
                select i.project_scope as project, max(a.claimed_at) as served
                from public.runs a join public.incidents i using (incident_id)
                where a.claimed_at > now() - interval '1 day' group by 1)
            select w.run_id from public.runs w join public.incidents i using (incident_id)
            left join live on live.project = i.project_scope
            left join recent on recent.project = i.project_scope
            where (w.status = 'queued' or (w.status = 'running' and w.lease_expires_at < now()))
              and coalesce(live.running, 0) < per_project
            order by coalesce(live.running, 0), recent.served nulls first, w.created_at, w.run_id
            for update of w skip locked limit 1)
        returning r.* into claimed;
        if found then
            update public.incidents set status = 'investigating' where incident_id = claimed.incident_id
              and status in ('queued', 'awaiting_review', 'investigating');
            return next claimed;
        end if;
    end
    $$
    """,
    ),
    "tracer_report_health(varchar, jsonb)": (
        "app_worker, app_gateway, app_models",
        """
    create function tracer_report_health(instance_name varchar, told jsonb) returns void
    language plpgsql security definer set search_path = pg_catalog, public as $$
    begin
        if length(instance_name) not between 1 and 120 or length(told::text) > 4000 then
            raise exception 'unusable health report' using errcode = '22023';
        end if;
        insert into public.service_health as h (service, instance, seen_at, detail)
          values (substr(session_user, 5), instance_name, now(), told)
          on conflict (service, instance) do update set seen_at = now(), detail = excluded.detail;
        delete from public.service_health where seen_at < now() - interval '1 day';
    end
    $$
    """,
    ),
    "tracer_schema_revision()": (
        "app_api, app_worker, app_gateway",
        """
    create function tracer_schema_revision() returns varchar language sql stable security definer
    set search_path = pg_catalog, public as $$ select version_num from public.alembic_version $$
    """,
    ),
    "tracer_operations(integer)": (
        "app_api",
        """
    create function tracer_operations(hours integer) returns jsonb language plpgsql stable security definer
    set search_path = pg_catalog, public as $$
    declare since timestamptz := now() - make_interval(hours => hours);
    begin
        if hours not between 1 and 720 then
            raise exception 'the window must be between 1 and 720 hours' using errcode = '22023';
        end if;
        return jsonb_build_object(
          'window_hours', hours,
          'at', now(),
          'queue', (select jsonb_build_object(
              'queued', count(*) filter (where status = 'queued'),
              'running', count(*) filter (where status = 'running' and lease_expires_at >= now()),
              'stalled', count(*) filter (where status = 'running' and lease_expires_at < now()),
              'oldest_queued_s', coalesce(extract(epoch from now() - min(coalesce(accepted_at, created_at))
                filter (where status = 'queued')), 0))
            from public.runs where status in ('queued', 'running')),
          'projects', (select coalesce(jsonb_agg(jsonb_build_object('project', project, 'queued', queued,
              'running', running, 'oldest_queued_s', oldest) order by project), '[]') from (
            select i.project_scope as project, count(*) filter (where r.status = 'queued') as queued,
              count(*) filter (where r.status = 'running') as running,
              coalesce(extract(epoch from now() - min(coalesce(r.accepted_at, r.created_at))
                filter (where r.status = 'queued')), 0) as oldest
            from public.runs r join public.incidents i using (incident_id)
            where r.status in ('queued', 'running') group by 1) p),
          'runs', (select jsonb_build_object(
              'completed', count(*) filter (where status = 'completed'),
              'failed', count(*) filter (where status = 'failed'),
              'resumed', count(*) filter (where claims > 1),
              'queue_wait_s', to_jsonb(percentile_cont(array[0.5, 0.95, 0.99]) within group
                (order by extract(epoch from started_at - coalesce(accepted_at, created_at)))),
              'execution_s', to_jsonb(percentile_cont(array[0.5, 0.95, 0.99]) within group
                (order by extract(epoch from finished_at - started_at))))
            from public.runs where finished_at >= since and started_at is not null),
          'reads', (select jsonb_build_object(
              'attempts', coalesce(sum(physical), 0),
              'cache_hits', count(*) filter (where cache_hit),
              'retries', coalesce(sum(greatest(physical - 1, 0)), 0),
              'outcomes', (select coalesce(jsonb_object_agg(outcome, n), '{}') from (
                select outcome, count(*) as n from public.attempts where created_at >= since group by 1) o),
              'latency_ms', to_jsonb(percentile_cont(array[0.5, 0.95, 0.99]) within group (order by duration_ms)
                filter (where not cache_hit and physical > 0)))
            from public.attempts where created_at >= since),
          'calls_per_incident', (select jsonb_build_object('incidents', count(*), 'calls',
              to_jsonb(percentile_cont(array[0.5, 0.95, 0.99]) within group (order by calls))) from (
            select sum(physical) as calls from public.attempts where created_at >= since group by incident_id) c),
          'model', (select jsonb_build_object(
              'calls', count(*),
              'failed', count(*) filter (where payload->>'outcome' = 'failed'),
              'invalid', count(*) filter (where payload->>'outcome' = 'invalid_output'),
              'input_tokens', coalesce(sum((payload->'tokens'->>'input')::numeric), 0),
              'output_tokens', coalesce(sum((payload->'tokens'->>'output')::numeric), 0),
              'latency_ms', to_jsonb(percentile_cont(array[0.5, 0.95, 0.99]) within group
                (order by (payload->>'duration_ms')::numeric) filter (where payload ? 'duration_ms')))
            from public.run_events where ts >= since and type = 'model_call'),
          'budget_limited_runs', (select count(distinct run_id) from public.run_events
            where ts >= since and type = 'budget_limit'),
          'degraded_runs', (select count(distinct run_id) from public.run_events
            where ts >= since and type = 'degraded'),
          'services', (select coalesce(jsonb_agg(jsonb_build_object('service', service, 'instance', instance,
              'seen_s', extract(epoch from now() - seen_at), 'detail', detail) order by service, instance), '[]')
            from public.service_health));
    end
    $$
    """,
    ),
}


def upgrade() -> None:
    connection = op.get_bind()
    for name, kind in COLUMNS.items():
        connection.execute(text(f"alter table runs add column if not exists {name} {kind}"))
    connection.execute(text("create index if not exists runs_claimed on runs (claimed_at)"))
    connection.execute(text("create index if not exists runs_finished on runs (finished_at)"))
    connection.execute(text("create index if not exists attempts_created on attempts (created_at)"))
    connection.execute(text("create index if not exists run_events_kind on run_events (type, ts)"))
    service_health.create(connection, checkfirst=True)
    connection.execute(text("drop function tracer_claim_next(varchar, integer)"))
    for name, (roles, body) in FUNCTIONS.items():
        connection.execute(text(body.replace(":", "\\:")))
        connection.execute(text(f"revoke all on function {name} from public"))
        connection.execute(text(f"grant execute on function {name} to {roles}"))


def downgrade() -> None:
    connection = op.get_bind()
    for name in FUNCTIONS:
        connection.execute(text(f"drop function {name}"))
    connection.execute(text(EARLIER_CLAIM))
    connection.execute(text("revoke all on function tracer_claim_next(varchar, integer) from public"))
    connection.execute(text("grant execute on function tracer_claim_next(varchar, integer) to app_worker"))
    service_health.drop(connection)
    for name in ("runs_claimed", "runs_finished", "attempts_created", "run_events_kind"):
        connection.execute(text(f"drop index {name}"))
    for name in COLUMNS:
        connection.execute(text(f"alter table runs drop column {name}"))

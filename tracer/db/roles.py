from sqlalchemy import Connection, text

from tracer.common.secret_files import secret_from_environment
from tracer.common.settings import get_settings

ROLES = ("app_api", "app_worker", "app_gateway", "app_models")

IMMUTABLE_TABLES = (
    "evidence",
    "evidence_reads",
    "packages",
    "run_events",
    "review_events",
    "derivations",
    "claim_evidence",
    "model_profiles",
    "model_verifications",
)

TRIGGERS = """
create or replace function forbid_change() returns trigger language plpgsql as $$
begin raise exception '% rows are immutable', tg_table_name using errcode = '42501'; end $$;

create or replace function queued_runs_only() returns trigger language plpgsql as $$
begin
  if current_user = 'app_api' and new.status <> 'queued' then
    raise exception 'api may only insert queued runs' using errcode = '42501';
  end if;
  return new;
end $$;

create or replace function require_live_lease() returns trigger language plpgsql as $$
begin
  if not exists (
    select 1 from runs where run_id = new.run_id
      and lease_token is not null
      and lease_token = current_setting('tracer.lease_token', true)
      and lease_expires_at > now()
  ) then
    raise exception 'run lease is not held' using errcode = '42501';
  end if;
  return new;
end $$;

create trigger runs_queued_only before insert on runs for each row execute function queued_runs_only();
create trigger packages_need_lease before insert on packages for each row execute function require_live_lease();
"""

GRANTS = """
grant usage on schema public to app_api, app_worker, app_gateway, app_models;
grant select on incidents, signals, incident_signals, runs, run_events, evidence, evidence_reads, derivations,
  assets, edges,
  hypotheses, claims, claim_evidence, packages, review_events, usage, past_incidents, bundles, attempts,
  reviewers, run_scopes to app_api;
grant select (handle, incident_id, resource_type, display_name, discovered_in) on resource_handles to app_api;
grant insert on incidents, signals, incident_signals, runs, run_scopes, review_events, sessions, past_incidents
  to app_api;
grant select, delete on sessions to app_api;
grant update (last_seen_at, default_password) on sessions to app_api;
grant update (password_hash) on reviewers to app_api;
grant update (status, current_revision, summary) on incidents to app_api;
grant insert, select on reviewers to app_api;
grant select on model_profiles, model_verifications, active_model to app_api, app_worker;
grant select, insert, update on setup_state to app_api;
grant select, insert on model_profiles, model_verifications to app_models;
grant select, insert, update on active_model to app_models;
grant select on incidents, signals, incident_signals, runs, run_events, evidence, evidence_reads, derivations,
  assets, edges,
  hypotheses, claims, claim_evidence, packages, usage, past_incidents, attempts, review_events to app_worker;
grant select (handle, incident_id, resource_type, display_name, discovered_in, snapshot) on resource_handles
  to app_worker;
grant update on runs to app_worker;
grant update (status, current_revision, summary) on incidents to app_worker;
grant insert on run_events, derivations, assets, edges, hypotheses, claims, claim_evidence, packages, usage,
  incident_signals to app_worker;
grant update on hypotheses, claims, assets, edges, usage to app_worker;
grant insert, select on resource_handles to app_gateway;
grant insert, select on evidence, evidence_reads to app_gateway;
grant select, insert on attempts to app_gateway;
grant select on runs, run_scopes to app_gateway;
grant select, insert on bundles, aliases to app_gateway;
grant select, insert, update on live_projects to app_gateway;
grant select, insert on findings to app_gateway;
grant update (resolved_at) on findings to app_gateway;
grant select on live_projects, findings to app_api;
grant update (status, incident_id) on findings to app_api;
grant usage, select on all sequences in schema public to app_api, app_worker, app_gateway;
"""


def apply_triggers(connection: Connection) -> None:
    connection.execute(text(TRIGGERS))
    for table in IMMUTABLE_TABLES:
        connection.execute(
            text(
                f"create trigger {table}_immutable before update or delete on {table} "
                "for each row execute function forbid_change()"
            )
        )


def role_passwords() -> dict[str, str]:
    found = {role: secret_from_environment(f"TRACER_PASSWORD_{role.upper()}") for role in ROLES}
    missing = sorted(role for role, password in found.items() if not password)
    if missing and get_settings().deployment == "production":
        raise SystemExit(f"set a password or a password file for {', '.join(missing)}")
    return {role: password or role for role, password in found.items()}


def apply_roles(connection: Connection, passwords: dict[str, str]) -> None:
    for role in ROLES:
        exists = connection.execute(text("select 1 from pg_roles where rolname = :r"), {"r": role}).first()
        verb = "alter" if exists else "create"
        connection.execute(
            text(f"{verb} role {role} login password '{passwords[role].replace(chr(39), '')}'")
        )
    connection.execute(text(GRANTS))

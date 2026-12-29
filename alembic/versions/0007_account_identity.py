from sqlalchemy import text

from alembic import op
from tracer.db.schema import account_events, identities, intake_bindings, sign_ins

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None

INTAKE = """
create or replace function tracer_intake_allowed(project varchar) returns boolean
language sql stable security definer set search_path = pg_catalog, public as $$
    select coalesce(project = current_setting('tracer.intake_project', true)
      and exists (
        select 1 from (
          select p.intake_digest as digest from public.projects p where p.project_scope = project
          {bindings}
        ) held where held.digest = encode(sha256(convert_to(
          nullif(current_setting('tracer.intake_key', true), ''), 'UTF8')), 'hex')), false)
$$
"""
BINDINGS = "union all select b.digest from public.intake_bindings b where b.project_scope = project"

SESSION = """exists (
        select 1 from public.sessions s join public.reviewers a using (reviewer_id)
        {membership}
        where s.expires_at > statement_timestamp(){active}
        and s.token_hash = encode(sha256(convert_to(
          nullif(current_setting('tracer.session', true), ''), 'UTF8')), 'hex')
        {roles})"""

PROJECT = """
create or replace function tracer_project_allowed(project varchar, action text) returns boolean
language sql stable security definer set search_path = pg_catalog, public as $$
    select case
      when not public.tracer_enforced() then true
      when session_user in ('app_worker', 'app_gateway') then
        coalesce(public.tracer_leased_project() = project, false)
      when session_user = 'app_api' then {session}
        or (action in ('read', 'queue') and public.tracer_intake_allowed(project))
      else false
    end
$$
"""

MEMBER = """
create or replace function tracer_workspace_member() returns boolean language sql stable security definer
set search_path = pg_catalog, public as $$
    select not public.tracer_enforced() or {session}
$$
"""

MEMBERSHIP = "join public.project_memberships m using (reviewer_id)"
ROLES = """and m.project_scope = project and (action = 'read'
          or (action = 'queue' and m.role in ('operator','reviewer','owner'))
          or (action = 'review' and m.role in ('reviewer','owner')))"""


def define(active: str, bindings: str) -> None:
    connection = op.get_bind()
    connection.execute(text(INTAKE.format(bindings=bindings)))
    connection.execute(
        text(PROJECT.format(session=SESSION.format(membership=MEMBERSHIP, active=active, roles=ROLES)))
    )
    connection.execute(
        text(MEMBER.format(session=SESSION.format(membership=MEMBERSHIP, active=active, roles="")))
    )


def upgrade() -> None:
    connection = op.get_bind()
    connection.execute(text("alter table reviewers add column if not exists disabled_at timestamptz"))
    for table in (identities, sign_ins, account_events, intake_bindings):
        table.create(connection, checkfirst=True)
    for statement in (
        "create trigger account_events_immutable before update or delete on account_events"
        " for each row execute function forbid_change()",
        "grant select, insert on identities, account_events to app_api",
        "grant update (last_login_at) on identities to app_api",
        "grant select, insert, delete on sign_ins to app_api",
        "grant update (username, disabled_at) on reviewers to app_api",
        "grant usage, select on all sequences in schema public to app_api",
    ):
        connection.execute(text(statement))
    define(" and a.disabled_at is null", BINDINGS)


def downgrade() -> None:
    connection = op.get_bind()
    if connection.scalar(
        text("select exists (select 1 from identities) or exists (select 1 from account_events)")
    ):
        raise RuntimeError("restore a pre-upgrade backup to remove recorded identities")
    define("", "")
    for table in (intake_bindings, account_events, sign_ins, identities):
        table.drop(connection)
    connection.execute(text("alter table reviewers drop column disabled_at"))

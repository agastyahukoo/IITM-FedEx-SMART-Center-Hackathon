from sqlalchemy import text

from alembic import op
from tracer.db.schema import (
    allowed_domains,
    login_failures,
    model_servers,
    notices,
    notify_channels,
    questions,
)

revision = "0011"
down_revision = "0010"
branch_labels = None
depends_on = None

TABLES = (allowed_domains, login_failures, model_servers, notify_channels, notices, questions)
GRANTS = """
grant select, insert, delete on allowed_domains, model_servers to app_models;
grant update on model_servers to app_models;
grant select on allowed_domains, model_servers to app_worker;
grant select, insert, update, delete on notify_channels to app_models;
grant select (channel_id, project_scope, when_to_send, with_detail) on notify_channels to app_worker;
grant select, insert, update, delete on notices to app_models;
grant insert on notices to app_worker;
grant usage on sequence notices_notice_id_seq to app_models, app_worker;
grant select, insert on questions to app_api;
grant update (expires_at) on sessions to app_api;
grant select, insert, delete on login_failures to app_api;
"""
READ = "tracer_incident_allowed(incident_id, 'read')"


def upgrade() -> None:
    bind = op.get_bind()
    bind.execute(text("alter table sessions add column if not exists label varchar"))
    for table in TABLES:
        table.create(bind, checkfirst=True)
    for statement in filter(str.strip, GRANTS.split(";")):
        bind.execute(text(statement))
    bind.execute(text("alter table questions enable row level security"))
    bind.execute(text(f"create policy project_read on questions for select using ({READ})"))
    bind.execute(text(f"create policy project_insert on questions for insert with check ({READ})"))
    bind.execute(
        text(
            "create trigger questions_immutable before update on questions"
            " for each row execute function forbid_change()"
        )
    )


def downgrade() -> None:
    bind = op.get_bind()
    for table in reversed(TABLES):
        table.drop(bind)
    bind.execute(text("delete from sessions where label is not null"))
    bind.execute(text("alter table sessions drop column label"))

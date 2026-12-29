from sqlalchemy import text

from alembic import op
from tracer.db.schema import connection_events, connections

revision = "0010"
down_revision = "0009"
branch_labels = None
depends_on = None

GRANTS = """
grant select, insert, update on connections to app_models;
grant select, insert on connection_events to app_models;
grant usage on sequence connection_events_event_id_seq to app_models;
grant select on connections to app_worker;
"""


def upgrade() -> None:
    bind = op.get_bind()
    bind.execute(
        text("alter table model_profiles add column if not exists provider varchar not null default 'ollama'")
    )
    connections.create(bind, checkfirst=True)
    connection_events.create(bind, checkfirst=True)
    for statement in filter(str.strip, GRANTS.split(";")):
        bind.execute(text(statement))


def downgrade() -> None:
    bind = op.get_bind()
    connection_events.drop(bind)
    connections.drop(bind)
    bind.execute(
        text(
            "delete from active_model where profile_id in (select profile_id from model_profiles where provider <> 'ollama')"
        )
    )
    bind.execute(text("alter table model_profiles drop column provider"))

import os

from sqlalchemy import text

from alembic import op
from tracer.db.roles import ROLES, apply_roles
from tracer.db.schema import metadata

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None

NEW_IMMUTABLE = ("model_profiles", "model_verifications")


def upgrade() -> None:
    connection = op.get_bind()
    metadata.create_all(connection, checkfirst=True)
    connection.execute(text("alter table runs add column if not exists model_profile_id varchar"))
    for table in NEW_IMMUTABLE:
        present = connection.execute(
            text("select 1 from pg_trigger where tgname = :n"), {"n": f"{table}_immutable"}
        ).first()
        if present is None:
            connection.execute(
                text(
                    f"create trigger {table}_immutable before update or delete on {table} "
                    "for each row execute function forbid_change()"
                )
            )
    passwords = {role: os.environ.get(f"TRACER_PASSWORD_{role.upper()}", role) for role in ROLES}
    apply_roles(connection, passwords)


def downgrade() -> None:
    connection = op.get_bind()
    connection.execute(text("alter table runs drop column if exists model_profile_id"))
    for table in ("active_model", "model_profiles", "model_verifications", "setup_state"):
        connection.execute(text(f"drop table if exists {table} cascade"))

import os

from sqlalchemy import text

from alembic import op
from tracer.db.roles import ROLES, apply_roles

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    connection = op.get_bind()
    connection.execute(
        text("alter table sessions add column if not exists last_seen_at timestamptz not null default now()")
    )
    connection.execute(
        text("alter table sessions add column if not exists default_password boolean not null default false")
    )
    passwords = {role: os.environ.get(f"TRACER_PASSWORD_{role.upper()}", role) for role in ROLES}
    apply_roles(connection, passwords)


def downgrade() -> None:
    connection = op.get_bind()
    connection.execute(text("revoke update (password_hash) on reviewers from app_api"))
    connection.execute(text("alter table sessions drop column if exists default_password"))
    connection.execute(text("alter table sessions drop column if exists last_seen_at"))

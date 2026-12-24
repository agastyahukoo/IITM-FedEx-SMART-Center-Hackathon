import os

from sqlalchemy import text

from alembic import op
from tracer.db.roles import ROLES, apply_roles
from tracer.db.schema import metadata

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    connection = op.get_bind()
    metadata.create_all(connection, checkfirst=True)
    passwords = {role: os.environ.get(f"TRACER_PASSWORD_{role.upper()}", role) for role in ROLES}
    apply_roles(connection, passwords)


def downgrade() -> None:
    connection = op.get_bind()
    for table in ("findings", "live_projects"):
        connection.execute(text(f"drop table if exists {table} cascade"))

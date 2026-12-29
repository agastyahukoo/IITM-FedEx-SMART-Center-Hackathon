from sqlalchemy import text

from alembic import op
from tracer.db.roles import apply_roles, role_passwords
from tracer.db.schema import metadata

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    connection = op.get_bind()
    metadata.create_all(connection, checkfirst=True)
    apply_roles(connection, role_passwords())


def downgrade() -> None:
    connection = op.get_bind()
    for table in ("findings", "live_projects"):
        connection.execute(text(f"drop table if exists {table} cascade"))

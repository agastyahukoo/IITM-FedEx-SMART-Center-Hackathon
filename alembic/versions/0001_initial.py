import os

from alembic import op
from tracer.db.roles import ROLES, apply_roles, apply_triggers
from tracer.db.schema import metadata

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    connection = op.get_bind()
    metadata.create_all(connection)
    apply_triggers(connection)
    passwords = {role: os.environ.get(f"TRACER_PASSWORD_{role.upper()}", role) for role in ROLES}
    apply_roles(connection, passwords)


def downgrade() -> None:
    metadata.drop_all(op.get_bind())

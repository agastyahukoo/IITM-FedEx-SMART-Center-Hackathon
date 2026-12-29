from alembic import op
from tracer.db.roles import apply_roles, apply_triggers, role_passwords
from tracer.db.schema import metadata

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    connection = op.get_bind()
    metadata.create_all(connection)
    apply_triggers(connection)
    apply_roles(connection, role_passwords())


def downgrade() -> None:
    metadata.drop_all(op.get_bind())

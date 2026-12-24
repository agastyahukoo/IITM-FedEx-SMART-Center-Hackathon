import os

from sqlalchemy import text

from alembic import op
from tracer.db.roles import ROLES, apply_roles
from tracer.db.schema import metadata

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None

FIRST_READS = """
insert into evidence_reads (run_id, evidence_id, incident_id, attempt_id, resource_handle, retrieval_time)
  select run_id, evidence_id, incident_id, retrieved_by_attempt, resource_handle, retrieval_time from evidence
  where run_id is not null
  on conflict (run_id, evidence_id) do nothing
"""


def upgrade() -> None:
    connection = op.get_bind()
    metadata.create_all(connection, checkfirst=True)
    for statement in (
        "alter table resource_handles add column if not exists snapshot varchar",
        "update resource_handles set snapshot = native_identity->>'bundle_handle' where snapshot is null",
        "alter table derivations drop constraint if exists derivations_incident_id_derivation_id_key",
        "alter table derivations drop constraint if exists derivations_run_uq",
        "alter table derivations add constraint derivations_run_uq unique (incident_id, run_id, derivation_id)",
        FIRST_READS,
        "drop trigger if exists evidence_reads_immutable on evidence_reads",
        "create trigger evidence_reads_immutable before update or delete on evidence_reads"
        " for each row execute function forbid_change()",
    ):
        connection.execute(text(statement))
    passwords = {role: os.environ.get(f"TRACER_PASSWORD_{role.upper()}", role) for role in ROLES}
    apply_roles(connection, passwords)


def downgrade() -> None:
    connection = op.get_bind()
    connection.execute(text("drop table if exists evidence_reads cascade"))
    connection.execute(text("alter table resource_handles drop column if exists snapshot"))
    connection.execute(text("alter table derivations drop constraint if exists derivations_run_uq"))

import os

from sqlalchemy import create_engine

from alembic import context
from tracer.common.settings import get_settings
from tracer.db.schema import metadata

url = os.environ.get("TRACER_MIGRATE_URL") or get_settings().db.migrator_url.get_secret_value()
engine = create_engine(url)
with engine.connect() as connection:
    context.configure(connection=connection, target_metadata=metadata)
    with context.begin_transaction():
        context.run_migrations()

"""Alembic environment: runs only on a connection handed over by app.db.adopt."""

# Third party
from alembic import context

# Internal
from app.db.models import Base

connection = context.config.attributes.get("connection")
if connection is None:
    raise RuntimeError(
        "Run migrations through `python -m app.cli`, which checks an existing database first."
    )
context.configure(connection=connection, target_metadata=Base.metadata)
with context.begin_transaction():
    context.run_migrations()

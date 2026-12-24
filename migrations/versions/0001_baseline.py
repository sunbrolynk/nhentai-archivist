"""Baseline: the Rust 3.0.0 schema, plus sqlx's record of it so the Rust app still opens the file.

Revision ID: 0001
Revises:
Create Date: 2026-12-23
"""

# Third party
import sqlalchemy as sa
from alembic import op

# Internal
from app.db.rust_schema import (
    SQLX_CHECKSUM,
    SQLX_DESCRIPTION,
    SQLX_MIGRATIONS_DDL,
    SQLX_VERSION,
    TABLES_DDL,
)

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(SQLX_MIGRATIONS_DDL)
    for ddl in TABLES_DDL:
        op.execute(ddl)
    op.execute(
        sa.text(
            "INSERT INTO _sqlx_migrations (version, description, success, checksum,"
            " execution_time) VALUES (:version, :description, 1, :checksum, 0)"
        ).bindparams(version=SQLX_VERSION, description=SQLX_DESCRIPTION, checksum=SQLX_CHECKSUM)
    )


def downgrade() -> None:
    raise NotImplementedError("The baseline holds the library's data and is never dropped.")

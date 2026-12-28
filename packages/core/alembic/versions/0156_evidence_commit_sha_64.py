"""Widen evidence commit SHA columns to support SHA-256.

Revision ID: 0156
Revises: 0155
Create Date: 2026-11-29
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0156"
down_revision: str | None = "0155"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


# Only these evidence-specific columns need to support 64-character SHAs.
_COLUMNS = (
    ("evidence_runs", "commit_sha"),
    ("evidence_test_stats", "last_commit_sha"),
    ("symbol_hotness", "evidence_commit_sha"),
)


def upgrade() -> None:
    """Increase evidence commit SHA columns from 40 to 64 characters."""
    existing_tables = set(sa.inspect(op.get_bind()).get_table_names())

    for table_name, column_name in _COLUMNS:
        if table_name not in existing_tables:
            continue

        with op.batch_alter_table(table_name) as batch_op:
            batch_op.alter_column(
                column_name,
                existing_type=sa.String(length=40),
                type_=sa.String(length=64),
                existing_nullable=True,
                nullable=True,
            )


def downgrade() -> None:
    """Restore 40-character columns without silently truncating SHA-256."""
    connection = op.get_bind()
    existing_tables = set(sa.inspect(connection).get_table_names())

    # Refuse to downgrade if any column contains a SHA longer than 40.
    # This prevents data loss when reverting a database containing SHA-256.
    for table_name, column_name in _COLUMNS:
        if table_name not in existing_tables:
            continue

        statement = sa.text(f"SELECT 1 FROM {table_name} WHERE length({column_name}) > 40 LIMIT 1")

        if connection.execute(statement).first() is not None:
            raise RuntimeError(
                f"Cannot downgrade {table_name}.{column_name}: "
                "values longer than 40 characters exist. "
                "Remove or migrate those SHA-256 values before downgrading."
            )

    for table_name, column_name in _COLUMNS:
        if table_name not in existing_tables:
            continue

        with op.batch_alter_table(table_name) as batch_op:
            batch_op.alter_column(
                column_name,
                existing_type=sa.String(length=64),
                type_=sa.String(length=40),
                existing_nullable=True,
                nullable=True,
            )

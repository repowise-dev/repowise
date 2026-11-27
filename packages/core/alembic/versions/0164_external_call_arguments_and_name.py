"""Add ``argument_count``, ``name_line`` and ``name_column`` to ``external_call_sites``.

Local SQLite stores get the columns from ``init_db``; this migration covers Postgres.

Revision ID: 0164
Revises: 0163
Create Date: 2026-11-28
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers
revision: str = "0164"
down_revision: str | None = "0163"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _existing() -> set[str]:
    return {c["name"] for c in sa.inspect(op.get_bind()).get_columns("external_call_sites")}


_COLUMNS = ("argument_count", "name_line", "name_column")


def upgrade() -> None:
    existing = _existing()
    for name in _COLUMNS:
        if name not in existing:
            op.add_column("external_call_sites", sa.Column(name, sa.Integer(), nullable=True))


def downgrade() -> None:
    existing = _existing()
    with op.batch_alter_table("external_call_sites") as batch:
        for name in reversed(_COLUMNS):
            if name in existing:
                batch.drop_column(name)

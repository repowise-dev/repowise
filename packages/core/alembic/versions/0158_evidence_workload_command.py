"""``evidence_runs.workload_command`` and ``symbol_hotness.workload_command``: the command a run ran.

``evidence add --command`` (or the profile itself) names the command line that
produced the run, so an entry point's verify line runs it instead of a
placeholder. Nullable: runs stored before this carry no command, and their
verify reads as it did. ``symbol_hotness`` is rebuilt from the runs, so its
copy fills at the next rebuild.

Revision ID: 0158
Revises: 0157
Create Date: 2026-12-05
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0158"
down_revision: str | None = "0157"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_TABLES = ("evidence_runs", "symbol_hotness")
_COLUMN = "workload_command"


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    tables = set(inspector.get_table_names())
    for table in _TABLES:
        if table in tables and _COLUMN not in {c["name"] for c in inspector.get_columns(table)}:
            op.add_column(table, sa.Column(_COLUMN, sa.Text, nullable=True))


def downgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    tables = set(inspector.get_table_names())
    for table in _TABLES:
        if table in tables and _COLUMN in {c["name"] for c in inspector.get_columns(table)}:
            with op.batch_alter_table(table) as batch:
                batch.drop_column(_COLUMN)

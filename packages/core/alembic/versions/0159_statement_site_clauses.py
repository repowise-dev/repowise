"""``statement_sites.clauses_json``: what a PostgREST chain says beyond verb and columns.

The ``ORDER BY`` columns, an exact count, an upsert and ``return=minimal``, read
off the builder chain, so a statement several functions could send names the
one whose chain agrees. Nullable: rows stored before read as unknown, and
``STATEMENT_SITES_VERSION`` 2 re-reads the sites on the next update.

Revision ID: 0159
Revises: 0158
Create Date: 2026-12-05
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0159"
down_revision: str | None = "0158"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_TABLE = "statement_sites"


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    if _TABLE not in set(inspector.get_table_names()):
        return
    if "clauses_json" not in {c["name"] for c in inspector.get_columns(_TABLE)}:
        op.add_column(_TABLE, sa.Column("clauses_json", sa.Text, nullable=True))


def downgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    if _TABLE not in set(inspector.get_table_names()):
        return
    if "clauses_json" in {c["name"] for c in inspector.get_columns(_TABLE)}:
        with op.batch_alter_table(_TABLE) as batch:
            batch.drop_column("clauses_json")

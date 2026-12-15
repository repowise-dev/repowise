"""``evidence_statement_stats.site_line`` and ``.batched``: what a statement-level next step reads.

``site_line`` is the line of the one site in the issuing function that sends the
statement; ``batched`` says whether one call can carry many items, read from the
whole statement text at ingest (the stored text is cut short). Both are nullable:
rows stored before this read as unknown, never as per-item.

Revision ID: 0157
Revises: 0156
Create Date: 2026-12-04
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0157"
down_revision: str | None = "0156"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_TABLE = "evidence_statement_stats"


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    if _TABLE not in set(inspector.get_table_names()):
        return
    have = {c["name"] for c in inspector.get_columns(_TABLE)}
    if "site_line" not in have:
        op.add_column(_TABLE, sa.Column("site_line", sa.Integer, nullable=True))
    if "batched" not in have:
        op.add_column(_TABLE, sa.Column("batched", sa.Boolean, nullable=True))


def downgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    if _TABLE not in set(inspector.get_table_names()):
        return
    have = {c["name"] for c in inspector.get_columns(_TABLE)}
    drop = [name for name in ("site_line", "batched") if name in have]
    if drop:
        with op.batch_alter_table(_TABLE) as batch:
            for name in drop:
                batch.drop_column(name)

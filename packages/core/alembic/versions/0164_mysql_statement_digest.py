"""Store the full 64-character MySQL statement digest.

Revision ID: 0164
Revises: 0163
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0164"
down_revision: str | None = "0163"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _resize(old: int, new: int) -> None:
    with op.batch_alter_table("evidence_statement_stats") as batch:
        batch.alter_column(
            "statement_fp",
            existing_type=sa.String(old),
            type_=sa.String(new),
            existing_nullable=False,
        )


def upgrade() -> None:
    _resize(32, 64)


def downgrade() -> None:
    query = sa.text(
        "SELECT 1 FROM evidence_statement_stats WHERE length(statement_fp) > 32 LIMIT 1"
    )
    if op.get_bind().execute(query).first() is not None:
        raise RuntimeError("Cannot narrow statement fingerprints while MySQL digests are stored.")
    _resize(64, 32)

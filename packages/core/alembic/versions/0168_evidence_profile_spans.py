"""Keep Speedscope profile counts and spans on evidence runs.

Revision ID: 0168
Revises: 0167
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0168"
down_revision: str | None = "0167"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _existing() -> set[str]:
    return {c["name"] for c in sa.inspect(op.get_bind()).get_columns("evidence_runs")}


def upgrade() -> None:
    existing = _existing()
    if "profile_count" not in existing:
        op.add_column("evidence_runs", sa.Column("profile_count", sa.Integer, nullable=True))
    if "longest_profile_span" not in existing:
        op.add_column("evidence_runs", sa.Column("longest_profile_span", sa.Float, nullable=True))


def downgrade() -> None:
    existing = _existing()
    with op.batch_alter_table("evidence_runs") as batch:
        for name in ("longest_profile_span", "profile_count"):
            if name in existing:
                batch.drop_column(name)

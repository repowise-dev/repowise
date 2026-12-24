"""Add open_calls: the calls the index could not decide, packed per file.

Local SQLite stores get the table from the model through ``init_db``; this
migration exists for managed Postgres.

Revision ID: 0169
Revises: 0168
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0169"
down_revision: str | None = "0168"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # init_db may already have created it.
    if "open_calls" in sa.inspect(op.get_bind()).get_table_names():
        return
    op.create_table(
        "open_calls",
        sa.Column(
            "repository_id",
            sa.String(32),
            sa.ForeignKey("repositories.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("file_path", sa.Text, primary_key=True),
        sa.Column("version", sa.Integer, nullable=False),
        sa.Column("packed", sa.LargeBinary, nullable=False),
        sqlite_with_rowid=False,
    )


def downgrade() -> None:
    op.drop_table("open_calls")

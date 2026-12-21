"""Add change_summaries: a model-written summary per change head and prompt version.

Keyed by ``(repository_id, head_sha, prompt_version)`` rather than by change
row, so the summaries outlive a re-index that rebuilds ``changes``. Written in
the background after an index commits, only with a configured model. Local
SQLite stores get the table from the models through ``init_db``.

Revision ID: 0166
Revises: 0165
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0166"
down_revision: str | None = "0165"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    if sa.inspect(op.get_bind()).has_table("change_summaries"):
        return
    op.create_table(
        "change_summaries",
        sa.Column("id", sa.String(32), primary_key=True),
        sa.Column(
            "repository_id",
            sa.String(32),
            sa.ForeignKey("repositories.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("head_sha", sa.String(40), nullable=False),
        sa.Column("prompt_version", sa.Integer, nullable=False),
        sa.Column("summary_json", sa.Text, nullable=False),
        sa.Column("provider", sa.String(64), nullable=False, server_default=""),
        sa.Column("model", sa.String(128), nullable=False, server_default=""),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint(
            "repository_id", "head_sha", "prompt_version", name="uq_change_summary"
        ),
    )


def downgrade() -> None:
    op.drop_table("change_summaries")

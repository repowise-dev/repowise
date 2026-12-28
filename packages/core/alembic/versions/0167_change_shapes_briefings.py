"""Add change_shapes and change_briefings for the "what changed" briefing.

``change_shapes`` keeps each change's structure facts (files, dependencies,
links between components, public API) once read, by head sha and version, so
the ranking never reads the same change twice. ``change_briefings`` keeps a
model-written briefing per window of changes, depth and prompt version. Both
are keyed apart from ``changes`` so a re-index keeps them. Local SQLite stores
get the tables from the models through ``init_db``.

Revision ID: 0167
Revises: 0166
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0167"
down_revision: str | None = "0166"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _repo_column() -> sa.Column:
    return sa.Column(
        "repository_id",
        sa.String(32),
        sa.ForeignKey("repositories.id", ondelete="CASCADE"),
        nullable=False,
    )


def upgrade() -> None:
    have = sa.inspect(op.get_bind()).has_table
    if not have("change_shapes"):
        op.create_table(
            "change_shapes",
            sa.Column("id", sa.String(32), primary_key=True),
            _repo_column(),
            sa.Column("head_sha", sa.String(40), nullable=False),
            sa.Column("version", sa.Integer, nullable=False),
            sa.Column("shape_json", sa.Text, nullable=False),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.UniqueConstraint("repository_id", "head_sha", "version", name="uq_change_shape"),
        )
    if not have("change_briefings"):
        op.create_table(
            "change_briefings",
            sa.Column("id", sa.String(32), primary_key=True),
            _repo_column(),
            sa.Column("window_key", sa.String(64), nullable=False),
            sa.Column("depth", sa.String(16), nullable=False),
            sa.Column("prompt_version", sa.Integer, nullable=False),
            sa.Column("text", sa.Text, nullable=False),
            sa.Column("provider", sa.String(64), nullable=False, server_default=""),
            sa.Column("model", sa.String(128), nullable=False, server_default=""),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.UniqueConstraint(
                "repository_id",
                "window_key",
                "depth",
                "prompt_version",
                name="uq_change_briefing",
            ),
        )


def downgrade() -> None:
    op.drop_table("change_briefings")
    op.drop_table("change_shapes")

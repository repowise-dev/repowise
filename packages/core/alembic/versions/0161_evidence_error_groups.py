"""Production errors: ``evidence_error_groups``, one row per error group per run.

The row table of the ``error_event`` kind (``evidence.kinds``,
``evidence.error_groups``), keyed by run and group like every evidence row
table, with indexes on the function an error was raised in and the route's
handler. Local SQLite stores get it from the models through the reconciler.

Revision ID: 0161
Revises: 0160
Create Date: 2026-12-08
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0161"
down_revision: str | None = "0160"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_TABLE = "evidence_error_groups"
_INDEXED = ("raised_symbol_id", "handler_symbol_id")


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    # init_db may have created the table from the models before this ran.
    if _TABLE in set(inspector.get_table_names()):
        return
    op.create_table(
        _TABLE,
        sa.Column(
            "run_id",
            sa.String(32),
            sa.ForeignKey("evidence_runs.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("group_key", sa.Text, primary_key=True),
        sa.Column(
            "repository_id",
            sa.String(32),
            sa.ForeignKey("repositories.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("fingerprint", sa.String(64), nullable=False),
        sa.Column("exc_type", sa.Text, nullable=False),
        sa.Column("handled", sa.Boolean, nullable=True),
        sa.Column("level", sa.String(16), nullable=True),
        sa.Column("status", sa.String(40), nullable=True),
        sa.Column("count", sa.BigInteger, nullable=False),
        sa.Column("users", sa.BigInteger, nullable=True),
        sa.Column("first_seen", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_seen", sa.DateTime(timezone=True), nullable=True),
        sa.Column("seen_scope", sa.String(16), nullable=True),
        sa.Column("sample_event", sa.String(64), nullable=True),
        sa.Column("sample_commit", sa.String(64), nullable=True),
        sa.Column("method", sa.String(16), nullable=True),
        sa.Column("route", sa.Text, nullable=True),
        sa.Column("handler_symbol_id", sa.Text, nullable=True),
        sa.Column("raised_symbol_id", sa.Text, nullable=True),
        sa.Column("raised_line", sa.BigInteger, nullable=True),
        sa.Column("raised_reason", sa.String(40), nullable=True),
        sa.Column("frames_json", sa.Text, nullable=False),
        sqlite_with_rowid=False,
    )
    for column in _INDEXED:
        op.create_index(f"ix_{_TABLE}_{column}", _TABLE, [column])


def downgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    if _TABLE in set(inspector.get_table_names()):
        op.drop_table(_TABLE)

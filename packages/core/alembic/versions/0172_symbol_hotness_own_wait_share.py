"""Keep a function's wait share with its basis run.

Revision ID: 0172
Revises: 0171
"""

import sqlalchemy as sa
from alembic import op

revision = "0172"
down_revision = "0171"
branch_labels = None
depends_on = None

_TABLE = "symbol_hotness"
_COLUMN = "own_wait_share"


def _has_column() -> bool:
    return any(c["name"] == _COLUMN for c in sa.inspect(op.get_bind()).get_columns(_TABLE))


def upgrade() -> None:
    # The earlier Speedscope branch also stamped 0171, without wait_share.
    columns = sa.inspect(op.get_bind()).get_columns("workload_hotness")
    if not any(c["name"] == "wait_share" for c in columns):
        op.add_column("workload_hotness", sa.Column("wait_share", sa.Float(), nullable=True))
    if not _has_column():
        op.add_column(_TABLE, sa.Column(_COLUMN, sa.Float(), nullable=True))
    # Preserve known waits on databases already running 0171. Older basis runs
    # absent from workload_hotness get their share at the next rebuild.
    op.execute(
        """UPDATE symbol_hotness SET own_wait_share = (
            SELECT w.wait_share FROM workload_hotness AS w
            WHERE w.repository_id = symbol_hotness.repository_id
              AND w.run_id = symbol_hotness.run_id
              AND w.symbol_id = symbol_hotness.symbol_id
        ) WHERE own_wait_share IS NULL AND rank IS NOT NULL"""
    )


def downgrade() -> None:
    if _has_column():
        with op.batch_alter_table(_TABLE, table_kwargs={"sqlite_with_rowid": False}) as batch:
            batch.drop_column(_COLUMN)

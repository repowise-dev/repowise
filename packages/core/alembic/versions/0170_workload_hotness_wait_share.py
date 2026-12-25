"""Store the share of the run that earned a function its wait rank.

Existing rows keep NULL until the next hotness rebuild.

Revision ID: 0170
Revises: 0169
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0170"
down_revision: str | None = "0169"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_TABLE = "workload_hotness"
_COLUMN = "wait_share"


def _columns() -> set[str]:
    inspector = sa.inspect(op.get_bind())
    return {c["name"] for c in inspector.get_columns(_TABLE)}


def upgrade() -> None:
    # init_db may already have reconciled the table against the model.
    if _COLUMN not in _columns():
        op.add_column(_TABLE, sa.Column(_COLUMN, sa.Float(), nullable=True))


def downgrade() -> None:
    if _COLUMN in _columns():
        with op.batch_alter_table(_TABLE, table_kwargs={"sqlite_with_rowid": False}) as batch:
            batch.drop_column(_COLUMN)

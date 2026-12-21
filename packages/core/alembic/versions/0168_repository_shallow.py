"""Record whether Git history was shallow when repository totals were captured.

Older rows stay NULL until the next capture. Local SQLite stores pick up the
nullable column through the additive schema reconciler in init_db.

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


def upgrade() -> None:
    columns = sa.inspect(op.get_bind()).get_columns("repositories")
    if not any(column["name"] == "shallow" for column in columns):
        op.add_column("repositories", sa.Column("shallow", sa.Boolean(), nullable=True))


def downgrade() -> None:
    op.drop_column("repositories", "shallow")

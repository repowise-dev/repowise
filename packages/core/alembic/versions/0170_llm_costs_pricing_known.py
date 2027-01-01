"""Add llm_costs.pricing_known: mark calls whose model had no known price.

``cost_usd`` remains ``NOT NULL``. Unpriced calls store ``0.0`` with
``pricing_known = False``, known/local calls store ``True``, and existing
rows stay ``NULL`` (treated as known).

Local SQLite stores get the column from the model through ``init_db``; this
migration exists for managed Postgres.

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


def upgrade() -> None:
    columns = sa.inspect(op.get_bind()).get_columns("llm_costs")
    if not any(column["name"] == "pricing_known" for column in columns):
        with op.batch_alter_table("llm_costs") as batch_op:
            batch_op.add_column(sa.Column("pricing_known", sa.Boolean(), nullable=True))


def downgrade() -> None:
    columns = sa.inspect(op.get_bind()).get_columns("llm_costs")
    if any(column["name"] == "pricing_known" for column in columns):
        with op.batch_alter_table("llm_costs") as batch_op:
            batch_op.drop_column("pricing_known")

"""repositories: keep the function changes the hotspot bar is taken from.

``function_mod_p80`` holds the bar a full index measured. With the changes of each
file's functions beside it, an update puts in the files it blamed and moves the bar.
Nullable: an index without the counts keeps its bar until the next full index.

Local SQLite stores get the column through ``init_db``; this migration exists for
managed Postgres.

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
    # init_db may already have added it.
    columns = {c["name"] for c in sa.inspect(op.get_bind()).get_columns("repositories")}
    if "function_churn" not in columns:
        op.add_column("repositories", sa.Column("function_churn", sa.LargeBinary, nullable=True))


def downgrade() -> None:
    op.drop_column("repositories", "function_churn")

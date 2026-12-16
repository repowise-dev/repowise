"""Add external_call_sites.kind: how a row's reference into a package is written.

Java rows record imports, type names, annotations, superclasses, constructions
and static calls beside calls (``ingestion.external_calls.ExternalRefKind``).
Existing rows are all calls, so the column defaults to ``call``.

Local SQLite stores get the column from the model through ``init_db``; this
migration exists for managed Postgres.

Revision ID: 0164
Revises: 0163
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0164"
down_revision: str | None = "0163"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    columns = sa.inspect(op.get_bind()).get_columns("external_call_sites")
    if not any(column["name"] == "kind" for column in columns):
        with op.batch_alter_table("external_call_sites") as batch_op:
            batch_op.add_column(
                sa.Column("kind", sa.String(16), nullable=False, server_default="call")
            )


def downgrade() -> None:
    # Without the column every row reads as a call.
    op.execute("DELETE FROM external_call_sites WHERE kind <> 'call'")
    with op.batch_alter_table("external_call_sites") as batch_op:
        batch_op.drop_column("kind")
    # Rows without their kind no longer say what they are: refill on the next update.
    op.execute("DELETE FROM external_call_sites_stamp")

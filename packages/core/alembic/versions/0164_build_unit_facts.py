"""Add build_units.facts_json: the runtime and framework versions a unit declares.

One nullable JSON column on the existing unit rows (``UnitFacts``): the Java
level, .NET target frameworks, ``requires-python`` and ``engines.node``,
Spring versions, the ``global.json`` SDK pin and the .NET project style, each
with its file and line. A store written before it reads as no facts until the
next index collects its units. Local SQLite stores get the column from the
models through ``init_db``.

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
    columns = sa.inspect(op.get_bind()).get_columns("build_units")
    if not any(column["name"] == "facts_json" for column in columns):
        with op.batch_alter_table("build_units") as batch_op:
            batch_op.add_column(sa.Column("facts_json", sa.Text, nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("build_units") as batch_op:
        batch_op.drop_column("facts_json")

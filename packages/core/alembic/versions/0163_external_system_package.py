"""Add external_systems.package: the registry package behind an alias.

An npm alias (``"db": "npm:pg@^8"``) or a Cargo rename
(``pg = { package = "tokio-postgres" }``) declares a package under another
name. ``name`` keeps the manifest key, which imports link to; ``package`` holds
the registry package, and is NULL when ``name`` is the package.

Revision ID: 0163
Revises: 0162
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0163"
down_revision: str | None = "0162"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    columns = sa.inspect(op.get_bind()).get_columns("external_systems")
    if not any(column["name"] == "package" for column in columns):
        with op.batch_alter_table("external_systems") as batch_op:
            batch_op.add_column(sa.Column("package", sa.String(255), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("external_systems") as batch_op:
        batch_op.drop_column("package")

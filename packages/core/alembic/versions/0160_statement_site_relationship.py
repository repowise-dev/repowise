"""``statement_sites.relationship_json``: the ORM relationship a lazy-load site stands for.

Its key (``<file>::<Owner>::<attr>``), the key filter of its own load and the
functions that read the attribute, so a statement only that relationship's
load sends is attributed to it (``evidence_statement_stats.issuer =
'relationship'``). Nullable: rows stored before read as no relationship, and
``STATEMENT_SITES_VERSION`` 4 re-reads the sites on the next update.

Revision ID: 0160
Revises: 0159
Create Date: 2026-12-05
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0160"
down_revision: str | None = "0159"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_TABLE = "statement_sites"


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    if _TABLE not in set(inspector.get_table_names()):
        return
    if "relationship_json" not in {c["name"] for c in inspector.get_columns(_TABLE)}:
        op.add_column(_TABLE, sa.Column("relationship_json", sa.Text, nullable=True))


def downgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    if _TABLE not in set(inspector.get_table_names()):
        return
    if "relationship_json" in {c["name"] for c in inspector.get_columns(_TABLE)}:
        with op.batch_alter_table(_TABLE) as batch:
            batch.drop_column("relationship_json")

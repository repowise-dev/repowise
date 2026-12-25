"""Key ``wiki_pages`` by ``(repository_id, id)``.

A page id is the page's type and path, so two repositories in one database
overwrote each other's page for the same path. ``wiki_page_versions``
references both columns now. ``init_db`` calls the same functions, so a
database it already moved passes through unchanged.

Revision ID: 0168
Revises: 0167
"""

from collections.abc import Sequence

from alembic import op

from repowise.core.persistence.page_key import rekey_pages, restore_id_key

revision: str = "0168"
down_revision: str | None = "0167"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    rekey_pages(op.get_bind())


def downgrade() -> None:
    restore_id_key(op.get_bind())

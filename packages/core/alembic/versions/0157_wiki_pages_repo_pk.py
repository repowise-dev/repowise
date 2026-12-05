"""Scope ``wiki_pages`` primary key to ``(repository_id, id)``.

Two repositories sharing one store collided on ``wiki_pages.id`` whenever both
indexed a file at the same relative path (#6748). Making the primary key
``(repository_id, id)`` and updating ``wiki_page_versions``'s foreign key to
reference ``(repository_id, id)`` isolates each repository's pages while
keeping ``id`` in ``"{page_type}:{target_path}"`` form.

Revision ID: 0157
Revises: 0156
Create Date: 2026-12-03
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.schema import CreateIndex, CreateTable

revision: str = "0157"
down_revision: str | None = "0156"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _copied_column(col: dict) -> sa.Column:
    """Build a standalone ``sa.Column`` preserving type, nullability, and default."""
    kwargs: dict = {"nullable": col["nullable"]}
    if col.get("default") is not None:
        kwargs["server_default"] = sa.text(str(col["default"]))
    return sa.Column(col["name"], col["type"], **kwargs)


def _recreate_indexes(
    bind: sa.engine.Connection,
    table: sa.Table,
    indexes: list[dict],
    *,
    skip_names: frozenset[str] = frozenset(),
) -> set[str]:
    """Recreate recorded indexes on *table* and return the names created."""
    created: set[str] = set()
    for idx in indexes:
        name = idx["name"]
        if name in skip_names:
            continue
        cols = [table.c[c] for c in idx["column_names"] if c in table.c]
        if cols:
            bind.execute(CreateIndex(sa.Index(name, *cols, unique=bool(idx.get("unique")))))
            created.add(name)
    return created


def _stage_versions_table(
    bind: sa.engine.Connection, inspector: sa.Inspector
) -> tuple[list[dict], list[dict], str] | None:
    """Copy ``wiki_page_versions`` into a staging table and drop the live FK table."""
    if "wiki_page_versions" not in set(inspector.get_table_names()):
        return None
    version_cols = inspector.get_columns("wiki_page_versions")
    version_indexes = [
        idx for idx in inspector.get_indexes("wiki_page_versions") if idx.get("name")
    ]
    version_col_names = ", ".join(f'"{c["name"]}"' for c in version_cols)
    bind.execute(sa.text('DROP TABLE IF EXISTS "_stage_wiki_page_versions"'))
    bind.execute(
        sa.text(
            'CREATE TABLE "_stage_wiki_page_versions" AS '
            f'SELECT {version_col_names} FROM "wiki_page_versions"'
        )
    )
    bind.execute(sa.text('DROP TABLE "wiki_page_versions"'))
    return version_cols, version_indexes, version_col_names


def _rebuild_pages_table(
    bind: sa.engine.Connection,
    meta: sa.MetaData,
    inspector: sa.Inspector,
    *,
    composite: bool,
) -> None:
    """Rebuild ``wiki_pages`` with either ``(repository_id, id)`` or ``(id,)`` PK."""
    page_cols = inspector.get_columns("wiki_pages")
    page_indexes = [idx for idx in inspector.get_indexes("wiki_pages") if idx.get("name")]
    page_col_names = ", ".join(f'"{c["name"]}"' for c in page_cols)
    pk_cols = ("repository_id", "id") if composite else ("id",)

    sa.Table("repositories", meta, sa.Column("id", sa.String(32), primary_key=True))
    rebuild_pages = sa.Table(
        "_rebuild_wiki_pages",
        meta,
        *[_copied_column(c) for c in page_cols],
        sa.PrimaryKeyConstraint(*pk_cols, name="pk_wiki_pages" if composite else None),
        sa.ForeignKeyConstraint(["repository_id"], ["repositories.id"], ondelete="CASCADE"),
    )
    bind.execute(sa.text('DROP TABLE IF EXISTS "_rebuild_wiki_pages"'))
    bind.execute(CreateTable(rebuild_pages))
    bind.execute(
        sa.text(
            f'INSERT INTO "_rebuild_wiki_pages" ({page_col_names}) '
            f'SELECT {page_col_names} FROM "wiki_pages"'
        )
    )
    bind.execute(sa.text('DROP TABLE "wiki_pages"'))
    bind.execute(sa.text('ALTER TABLE "_rebuild_wiki_pages" RENAME TO "wiki_pages"'))

    final_pages = sa.Table("wiki_pages", meta, *[_copied_column(c) for c in page_cols])
    skip = frozenset({"ix_wiki_pages_id"}) if not composite else frozenset()
    recreated = _recreate_indexes(bind, final_pages, page_indexes, skip_names=skip)
    if composite and "ix_wiki_pages_id" not in recreated and "id" in final_pages.c:
        bind.execute(CreateIndex(sa.Index("ix_wiki_pages_id", final_pages.c["id"])))


def _restore_versions_table(
    bind: sa.engine.Connection,
    meta: sa.MetaData,
    staged: tuple[list[dict], list[dict], str],
    *,
    composite: bool,
) -> None:
    """Recreate ``wiki_page_versions`` with the matching FK and copy staged rows back."""
    version_cols, version_indexes, version_col_names = staged
    fk_constraint = (
        sa.ForeignKeyConstraint(
            ["repository_id", "page_id"],
            ["wiki_pages.repository_id", "wiki_pages.id"],
            name="fk_wiki_page_versions_page",
        )
        if composite
        else sa.ForeignKeyConstraint(["page_id"], ["wiki_pages.id"])
    )
    new_versions = sa.Table(
        "wiki_page_versions",
        meta,
        *[_copied_column(c) for c in version_cols],
        sa.PrimaryKeyConstraint("id"),
        fk_constraint,
    )
    bind.execute(CreateTable(new_versions))
    filter_sql = (
        'WHERE EXISTS (SELECT 1 FROM "wiki_pages" p '
        'WHERE p."repository_id" = s."repository_id" AND p."id" = s."page_id")'
        if composite
        else 'WHERE EXISTS (SELECT 1 FROM "wiki_pages" p WHERE p."id" = s."page_id")'
    )
    bind.execute(
        sa.text(
            f'INSERT INTO "wiki_page_versions" ({version_col_names}) '
            f'SELECT {version_col_names} FROM "_stage_wiki_page_versions" s {filter_sql}'
        )
    )
    bind.execute(sa.text('DROP TABLE "_stage_wiki_page_versions"'))
    _recreate_indexes(bind, new_versions, version_indexes)


def _sqlite_rebuild_wiki_tables(bind: sa.engine.Connection, *, composite: bool) -> None:
    """Rebuild ``wiki_pages`` and ``wiki_page_versions`` in place on SQLite.

    SQLite cannot alter primary keys or foreign keys in place, and connections
    may enforce ``PRAGMA foreign_keys = ON``. Staging ``wiki_page_versions``
    into an unreferenced table before dropping ``wiki_pages`` keeps the drop
    and recreate valid under enforced foreign keys.
    """
    inspector = sa.inspect(bind)
    staged = _stage_versions_table(bind, inspector)
    meta = sa.MetaData()
    _rebuild_pages_table(bind, meta, inspector, composite=composite)
    if staged is not None:
        _restore_versions_table(bind, meta, staged, composite=composite)


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    tables = set(inspector.get_table_names())
    if "wiki_pages" not in tables:
        return

    pk = inspector.get_pk_constraint("wiki_pages")
    pk_cols = pk.get("constrained_columns") or []
    already_composite = pk_cols == ["repository_id", "id"]
    if already_composite:
        if "ix_wiki_pages_id" not in {i.get("name") for i in inspector.get_indexes("wiki_pages")}:
            op.create_index("ix_wiki_pages_id", "wiki_pages", ["id"])
        return

    if bind.dialect.name == "sqlite":
        _sqlite_rebuild_wiki_tables(bind, composite=True)
        return

    has_versions = "wiki_page_versions" in tables
    if has_versions:
        bind.execute(
            sa.text(
                "DELETE FROM wiki_page_versions v "
                "WHERE NOT EXISTS ("
                "  SELECT 1 FROM wiki_pages p "
                "  WHERE p.repository_id = v.repository_id AND p.id = v.page_id"
                ")"
            )
        )
        for fk in inspector.get_foreign_keys("wiki_page_versions"):
            if fk.get("referred_table") == "wiki_pages" and fk.get("name"):
                op.drop_constraint(fk["name"], "wiki_page_versions", type_="foreignkey")

    if pk.get("name"):
        op.drop_constraint(pk["name"], "wiki_pages", type_="primary")
    op.create_primary_key("pk_wiki_pages", "wiki_pages", ["repository_id", "id"])
    if "ix_wiki_pages_id" not in {i.get("name") for i in inspector.get_indexes("wiki_pages")}:
        op.create_index("ix_wiki_pages_id", "wiki_pages", ["id"])
    if has_versions:
        op.create_foreign_key(
            "fk_wiki_page_versions_page",
            "wiki_page_versions",
            "wiki_pages",
            ["repository_id", "page_id"],
            ["repository_id", "id"],
        )


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    tables = set(inspector.get_table_names())
    if "wiki_pages" not in tables:
        return

    pk = inspector.get_pk_constraint("wiki_pages")
    if (pk.get("constrained_columns") or []) != ["repository_id", "id"]:
        return

    collision = bind.execute(
        sa.text("SELECT 1 FROM wiki_pages GROUP BY id HAVING COUNT(*) > 1 LIMIT 1")
    ).first()
    if collision is not None:
        raise RuntimeError(
            "Cannot downgrade wiki_pages primary key to (id): "
            "multiple repositories share at least one page id."
        )

    if bind.dialect.name == "sqlite":
        _sqlite_rebuild_wiki_tables(bind, composite=False)
        return

    has_versions = "wiki_page_versions" in tables
    if has_versions:
        for fk in inspector.get_foreign_keys("wiki_page_versions"):
            if fk.get("referred_table") == "wiki_pages" and fk.get("name"):
                op.drop_constraint(fk["name"], "wiki_page_versions", type_="foreignkey")

    if "ix_wiki_pages_id" in {i.get("name") for i in inspector.get_indexes("wiki_pages")}:
        op.drop_index("ix_wiki_pages_id", table_name="wiki_pages")
    if pk.get("name"):
        op.drop_constraint(pk["name"], "wiki_pages", type_="primary")
    op.create_primary_key("wiki_pages_pkey", "wiki_pages", ["id"])
    if has_versions:
        op.create_foreign_key(
            "wiki_page_versions_page_id_fkey",
            "wiki_page_versions",
            "wiki_pages",
            ["page_id"],
            ["id"],
        )

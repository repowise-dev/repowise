"""Data (app-to-database) contract extraction tests.

Table-name normalization is tested first and hardest: it is where the false
links would come from (quoting, schema prefixes, case). Then per-dialect
provider/consumer extraction, then the cross-repo end-to-end match.
"""

from __future__ import annotations

import time
from pathlib import Path

import pytest

from repowise.core.workspace.contracts import normalize_contract_id
from repowise.core.workspace.extractors.data import DataExtractor
from repowise.core.workspace.extractors.data.names import (
    is_system_table,
    normalize_table_name,
    split_qualified,
)
from repowise.core.workspace.matching import match_contracts
from repowise.core.workspace.origins import ContractOrigin
from repowise.core.workspace.system_graph import edge_kind_for_contract_type


class TestNormalizeTableName:
    def test_bare_lowercase_passthrough(self) -> None:
        assert normalize_table_name("users") == "users"

    def test_case_folds(self) -> None:
        assert normalize_table_name("Users") == "users"

    def test_double_quotes_stripped(self) -> None:
        assert normalize_table_name('"Users"') == "users"

    def test_backticks_stripped(self) -> None:
        assert normalize_table_name("`users`") == "users"

    def test_brackets_stripped(self) -> None:
        assert normalize_table_name("[Users]") == "users"

    def test_default_schema_dropped(self) -> None:
        assert normalize_table_name("public.users") == "users"
        assert normalize_table_name("dbo.Users") == "users"

    def test_named_schema_kept(self) -> None:
        assert normalize_table_name("analytics.events") == "analytics.events"

    def test_quoted_qualified(self) -> None:
        assert normalize_table_name('"public"."Users"') == "users"
        assert normalize_table_name("[dbo].[Orders]") == "orders"

    def test_three_part_name_keeps_last_two(self) -> None:
        assert normalize_table_name("mydb.analytics.events") == "analytics.events"

    def test_temp_table_rejected(self) -> None:
        assert normalize_table_name("#tmp_orders") is None

    def test_interpolation_rejected(self) -> None:
        assert normalize_table_name("{table}") is None
        assert normalize_table_name("${TABLE}") is None
        assert normalize_table_name("%s") is None

    def test_empty_rejected(self) -> None:
        assert normalize_table_name("") is None

    def test_split_qualified(self) -> None:
        assert split_qualified("a.b") == ("a", "b")
        assert split_qualified("b") == (None, "b")

    def test_is_system_table(self) -> None:
        for sys_tbl in (
            "pg_database",
            "pg_roles",
            "pg_class",
            "pg_catalog.pg_tables",
            "pg_catalog.custom_view",
            "information_schema.tables",
            "information_schema.columns",
            "alembic_version",
            "core.alembic_version",
            "sys.master_files",
            "sys.tables",
            "performance_schema.events_statements_summary_by_digest",
        ):
            assert is_system_table(sys_tbl), sys_tbl
        for user_tbl in (
            "users",
            "page_views",
            "pgadmin",
            "analytics.events",
            "sys_audit",
            "analytics.sys_events",
            "mysql.orders",
        ):
            assert not is_system_table(user_tbl), user_tbl


def _write(repo: Path, rel: str, content: str) -> None:
    path = repo / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


class TestDdlProviders:
    def test_create_table_and_view(self, tmp_path: Path) -> None:
        _write(
            tmp_path,
            "schema.sql",
            """
            CREATE TABLE users (id INT PRIMARY KEY, email TEXT);
            CREATE VIEW active_users AS SELECT * FROM users WHERE active;
            CREATE INDEX idx_users_email ON users(email);
            """,
        )
        contracts = DataExtractor().extract(tmp_path, "db")
        providers = {c.contract_id for c in contracts if c.role == "provider"}
        assert "data::users" in providers
        assert "data::active_users" in providers
        # INDEX attaches to a table; it declares none.
        assert not any("idx_users_email" in c for c in providers)

    def test_schema_qualified_and_quoted(self, tmp_path: Path) -> None:
        _write(
            tmp_path,
            "migrations/001_init.sql",
            'CREATE TABLE "public"."Orders" (id INT);\nCREATE TABLE analytics.events (id INT);\n',
        )
        contracts = DataExtractor().extract(tmp_path, "db")
        ids = {c.contract_id for c in contracts}
        assert "data::orders" in ids
        assert "data::analytics.events" in ids

    def test_alter_table_is_provider(self, tmp_path: Path) -> None:
        _write(tmp_path, "migrations/002_add.sql", "ALTER TABLE users ADD COLUMN age INT;")
        contracts = DataExtractor().extract(tmp_path, "db")
        assert any(c.contract_id == "data::users" and c.role == "provider" for c in contracts)

    def test_malformed_sql_yields_nothing(self, tmp_path: Path) -> None:
        _write(tmp_path, "broken.sql", "CREATE TABLE ((((( ;;; garbage !!")
        contracts = DataExtractor().extract(tmp_path, "db")
        assert contracts == []


class TestOrmProviders:
    def test_sqlalchemy_tablename(self, tmp_path: Path) -> None:
        _write(
            tmp_path,
            "app/models.py",
            'class User(Base):\n    __tablename__ = "users"\n',
        )
        contracts = DataExtractor().extract(tmp_path, "api")
        assert any(c.contract_id == "data::users" and c.role == "provider" for c in contracts)

    def test_sqlalchemy_table_providers(self, tmp_path: Path) -> None:
        _write(
            tmp_path,
            "models.py",
            'from app import db\n'
            'links = db.Table(\n    "order_items", db.Column("order_id"))\n'
            'class Order(db.Model):\n    __tablename__ = "orders"\n',
        )
        _write(tmp_path, "core.py", 'Table("invoices", metadata, Column("id"), schema="billing")')
        _write(tmp_path, "other.py", 'sa.Table("items", meta, sa.Column("id"))')
        rows = DataExtractor().extract(tmp_path, "api")
        assert {(c.contract_id, c.line) for c in rows} == {
            ("data::order_items", 2),
            ("data::orders", 5),
            ("data::billing.invoices", 1),
            ("data::items", 1),
        }
        for row in rows:
            assert row.role == "provider"
            assert row.origin == "explicit_table"
            assert "schema" not in row.meta

    @pytest.mark.parametrize(
        "source",
        [
            'Table("Title")',
            'Table("x", Column("id")',
            'Table("x", Column("id"), schema=None)',
            'Table(f"{prefix}_x", Column("id"))',
            'Other("x", Column("id"), schema="s")',
            'Table("x", metadata, autoload_with=engine)',
            'Table("x", metadata, wrapper(Column("id")))',
            'Table(name, metadata, Column("id"))',
            'Table("x", metadata, Column("id"), schema=tenant)',
            '# db.Table("x", db.Column("id"))',
        ],
    )
    def test_skip_non_declaring_tables(self, tmp_path: Path, source: str) -> None:
        _write(tmp_path, "models.py", source)
        assert DataExtractor().extract(tmp_path, "api") == []

    def test_alembic_create_table(self, tmp_path: Path) -> None:
        _write(
            tmp_path,
            "alembic/versions/abc_init.py",
            'def upgrade():\n    op.create_table("orders", sa.Column("id", sa.Integer))\n',
        )
        contracts = DataExtractor().extract(tmp_path, "api")
        (orders,) = [c for c in contracts if c.contract_id == "data::orders"]
        # A migration defines the schema, which marks the owning repo.
        assert orders.meta["schema"] == "create"

    def test_alembic_create_table_through_a_helper(self, tmp_path: Path) -> None:
        # A helper passes its parameter to `op.create_table`, so the table
        # is the literal at the helper's call site, positional or keyword.
        _write(
            tmp_path,
            "alembic/versions/abc_init.py",
            "from alembic import op\n"
            "\n"
            "def _make(name):\n"
            "    op.create_table(name)\n"
            "\n"
            "def upgrade():\n"
            '    _make("runs")\n'
            '    _make(name="jobs")\n',
        )
        contracts = DataExtractor().extract(tmp_path, "api")
        ids = {c.contract_id for c in contracts}
        assert {"data::runs", "data::jobs"} <= ids
        (runs,) = [c for c in contracts if c.contract_id == "data::runs"]
        assert runs.meta["schema"] == "create"

    def test_alembic_helper_create_table_keeps_the_schema_keyword(self, tmp_path: Path) -> None:
        _write(
            tmp_path,
            "alembic/versions/abc_init.py",
            "from alembic import op\n"
            "\n"
            "def _make(name):\n"
            '    op.create_table(name, schema="core")\n'
            "\n"
            "def upgrade():\n"
            '    _make("owners")\n',
        )
        contracts = DataExtractor().extract(tmp_path, "api")
        ids = {c.contract_id for c in contracts}
        assert "data::core.owners" in ids
        assert "data::owners" not in ids

    def test_alembic_untraceable_create_table_name_declares_nothing(self, tmp_path: Path) -> None:
        # A name that never reaches a literal at a same-file call site
        # stays skipped rather than guessed.
        _write(
            tmp_path,
            "alembic/versions/abc_init.py",
            "from alembic import op\n"
            "\n"
            "def _make(name):\n"
            "    op.create_table(name)\n"
            "\n"
            "def upgrade(table):\n"
            "    _make(table)\n"
            "    op.create_table(TABLE)\n",
        )
        contracts = DataExtractor().extract(tmp_path, "api")
        assert [c for c in contracts if c.contract_id.startswith("data::")] == []

    def test_alembic_helper_with_a_multi_line_signature(self, tmp_path: Path) -> None:
        # The closing ``):`` sits at the ``def`` indentation, as formatters
        # leave it; that line is still signature, not the end of the body.
        _write(
            tmp_path,
            "alembic/versions/abc_init.py",
            "from alembic import op\n"
            "\n"
            "def _make(\n"
            "    name,\n"
            "):\n"
            "    op.create_table(name)\n"
            "\n"
            "def upgrade():\n"
            '    _make("runs")\n',
        )
        contracts = DataExtractor().extract(tmp_path, "api")
        ids = {c.contract_id for c in contracts}
        assert "data::runs" in ids

    def test_alembic_helper_schema_parameter_is_traced(self, tmp_path: Path) -> None:
        # ``schema=schema`` is not a literal, so the qualifier has to come
        # from the same helper call site as the table name.
        _write(
            tmp_path,
            "alembic/versions/abc_init.py",
            "from alembic import op\n"
            "\n"
            "def _make(name, schema):\n"
            "    op.create_table(name, schema=schema)\n"
            "\n"
            "def upgrade():\n"
            '    _make("owners", "core")\n'
            '    _make(name="jobs", schema="audit")\n',
        )
        contracts = DataExtractor().extract(tmp_path, "api")
        ids = {c.contract_id for c in contracts}
        assert {"data::core.owners", "data::audit.jobs"} <= ids
        assert "data::owners" not in ids
        assert "data::jobs" not in ids

    def test_alembic_untraceable_helper_schema_declares_nothing(self, tmp_path: Path) -> None:
        # A schema that never reaches a literal at the call site must not
        # leave the table recorded unqualified.
        _write(
            tmp_path,
            "alembic/versions/abc_init.py",
            "from alembic import op\n"
            "\n"
            "def _make(name, schema):\n"
            "    op.create_table(name, schema=schema)\n"
            "\n"
            "def upgrade():\n"
            '    _make("owners", SCHEMA)\n',
        )
        contracts = DataExtractor().extract(tmp_path, "api")
        assert [c for c in contracts if c.contract_id.startswith("data::")] == []

    def test_alembic_create_table_with_schema_none(self, tmp_path: Path) -> None:
        _write(
            tmp_path,
            "alembic/versions/abc_init.py",
            "from alembic import op\n"
            "\n"
            "def upgrade():\n"
            '    op.create_table("owners", schema=None)\n',
        )
        contracts = DataExtractor().extract(tmp_path, "api")
        assert "data::owners" in {c.contract_id for c in contracts}

    def test_alembic_helper_schema_default_when_omitted(self, tmp_path: Path) -> None:
        _write(
            tmp_path,
            "alembic/versions/abc_init.py",
            "from alembic import op\n"
            "\n"
            'def _make(name, schema="core"):\n'
            "    op.create_table(name, schema=schema)\n"
            "\n"
            "def upgrade():\n"
            '    _make("owners")\n'
            '    _make("jobs", None)\n',
        )
        contracts = DataExtractor().extract(tmp_path, "api")
        ids = {c.contract_id for c in contracts}
        assert {"data::core.owners", "data::jobs"} <= ids
        assert "data::owners" not in ids

    def test_alembic_helper_column_zero_lines_keep_the_body(self, tmp_path: Path) -> None:
        _write(
            tmp_path,
            "alembic/versions/abc_init.py",
            "from alembic import op\n"
            "\n"
            "def _make(name):\n"
            "# a column-zero comment\n"
            '    text = """\n'
            "column-zero string content\n"
            '"""\n'
            "    op.create_table(name)\n"
            "\n"
            "def upgrade():\n"
            '    _make("runs")\n',
        )
        contracts = DataExtractor().extract(tmp_path, "api")
        assert "data::runs" in {c.contract_id for c in contracts}

    def test_alembic_create_table_schema_from_a_module_constant(self, tmp_path: Path) -> None:
        # `schema=SCHEMA` is a module constant, not a helper parameter:
        # read the string it holds in the same file.
        _write(
            tmp_path,
            "alembic/versions/abc_init.py",
            "from alembic import op\n"
            "\n"
            'SCHEMA = "core"\n'
            "\n"
            "def _make(name):\n"
            "    op.create_table(name, schema=SCHEMA)\n"
            "\n"
            "def upgrade():\n"
            '    op.create_table("orders", schema=SCHEMA)\n'
            '    _make("owners")\n',
        )
        contracts = DataExtractor().extract(tmp_path, "api")
        ids = {c.contract_id for c in contracts}
        assert {"data::core.orders", "data::core.owners"} <= ids
        assert "data::orders" not in ids
        assert "data::owners" not in ids

    def test_alembic_unreadable_schema_name_keeps_the_table(self, tmp_path: Path) -> None:
        # A schema name that cannot be read in the same file keeps the
        # unqualified table main recorded, rather than dropping it.
        _write(
            tmp_path,
            "alembic/versions/abc_init.py",
            "from alembic import op\n"
            "\n"
            "def upgrade():\n"
            '    op.create_table("orders", schema=SCHEMA)\n',
        )
        contracts = DataExtractor().extract(tmp_path, "api")
        assert "data::orders" in {c.contract_id for c in contracts}

    def test_alembic_helper_schema_constant_at_the_call_site(self, tmp_path: Path) -> None:
        _write(
            tmp_path,
            "alembic/versions/abc_init.py",
            "from alembic import op\n"
            "\n"
            'SCHEMA = "core"\n'
            "\n"
            "def _make(name, schema):\n"
            "    op.create_table(name, schema=schema)\n"
            "\n"
            "def upgrade():\n"
            '    _make("owners", SCHEMA)\n',
        )
        contracts = DataExtractor().extract(tmp_path, "api")
        ids = {c.contract_id for c in contracts}
        assert "data::core.owners" in ids
        assert "data::owners" not in ids

    def test_alembic_create_table_name_from_a_module_constant(self, tmp_path: Path) -> None:
        _write(
            tmp_path,
            "alembic/versions/abc_init.py",
            "from alembic import op\n"
            "\n"
            'TABLE = "orders"\n'
            "\n"
            "def upgrade():\n"
            "    op.create_table(TABLE)\n",
        )
        contracts = DataExtractor().extract(tmp_path, "api")
        assert "data::orders" in {c.contract_id for c in contracts}

    def test_alembic_module_constants_reassigned_later_do_not_rewrite_the_table(
        self, tmp_path: Path
    ) -> None:
        # The constants are read as they stood at the call: reassigning
        # them further down the file must not rename the earlier table.
        _write(
            tmp_path,
            "alembic/versions/abc_init.py",
            "from alembic import op\n"
            "\n"
            'TABLE = "orders"\n'
            'SCHEMA = "core"\n'
            "\n"
            "def upgrade():\n"
            "    op.create_table(TABLE, schema=SCHEMA)\n"
            "\n"
            'TABLE = "retired"\n'
            'SCHEMA = "archive"\n',
        )
        contracts = DataExtractor().extract(tmp_path, "api")
        ids = {c.contract_id for c in contracts}
        assert "data::core.orders" in ids
        assert "data::archive.retired" not in ids

    def test_alembic_helper_calls_in_strings_and_comments_do_not_count(
        self, tmp_path: Path
    ) -> None:
        # An example call in a docstring or comment creates nothing.
        _write(
            tmp_path,
            "alembic/versions/abc_init.py",
            "from alembic import op\n"
            "\n"
            "def _make(name):\n"
            "    op.create_table(name)\n"
            "\n"
            "def upgrade():\n"
            '    """Example: _make(\'retired\')"""\n'
            '    # _make("archived")\n'
            '    _make("orders")\n',
        )
        contracts = DataExtractor().extract(tmp_path, "api")
        ids = {c.contract_id for c in contracts}
        assert "data::orders" in ids
        assert "data::retired" not in ids
        assert "data::archived" not in ids

    def test_alembic_create_table_records_the_schema_keyword(self, tmp_path: Path) -> None:
        # `schema=` trails the column list, so the name has to come off the
        # call's argument list rather than the string right after the paren.
        _write(
            tmp_path,
            "alembic/versions/abc_init.py",
            "def upgrade():\n"
            "    op.create_table(\n"
            '        "owners",\n'
            '        sa.Column("id", sa.Integer, primary_key=True),\n'
            '        schema="core",\n'
            "    )\n",
        )
        contracts = DataExtractor().extract(tmp_path, "api")
        ids = {c.contract_id for c in contracts}
        assert "data::core.owners" in ids
        # The bare key must go: it is what let the two sides drift apart.
        assert "data::owners" not in ids

    def test_alembic_schema_keyword_matches_the_qualified_sql_consumer(
        self, tmp_path: Path
    ) -> None:
        # The end-to-end shape from the issue: a schema-qualified migration and
        # a schema-qualified consumer previously never met (2 of 48 consumers).
        backend = tmp_path / "backend"
        worker = tmp_path / "worker"
        _write(
            backend,
            "alembic/versions/abc_init.py",
            'def upgrade():\n    op.create_table("owners", sa.Column("id"), schema="core")\n',
        )
        _write(worker, "jobs/process.py", 'q = "SELECT id FROM core.owners WHERE done = 0"\n')

        contracts = DataExtractor().extract(backend, "backend")
        contracts += DataExtractor().extract(worker, "worker")
        links = match_contracts(contracts)

        assert len(links) == 1
        assert links[0].provider_repo == "backend"
        assert links[0].consumer_repo == "worker"

    def test_alembic_default_schema_keyword_still_normalizes_away(self, tmp_path: Path) -> None:
        _write(
            tmp_path,
            "alembic/versions/abc_init.py",
            'op.create_table("owners", sa.Column("id"), schema="public")\n',
        )
        contracts = DataExtractor().extract(tmp_path, "api")
        assert "data::owners" in {c.contract_id for c in contracts}

    def test_alembic_schema_keyword_does_not_leak_to_the_next_call(self, tmp_path: Path) -> None:
        _write(
            tmp_path,
            "alembic/versions/abc_init.py",
            "def upgrade():\n"
            '    op.create_table("owners", sa.Column("id"), schema="core")\n'
            '    op.create_table("visits", sa.Column("id"))\n',
        )
        contracts = DataExtractor().extract(tmp_path, "api")
        ids = {c.contract_id for c in contracts}
        assert {"data::core.owners", "data::visits"} <= ids

    def test_alembic_schema_in_another_statement_does_not_leak(self, tmp_path: Path) -> None:
        _write(
            tmp_path,
            "alembic/versions/abc_init.py",
            'op.create_table("owners", sa.Column("id"))\n'
            "op.execute(sa.text('ALTER TABLE x SET SCHEMA \"core\"'))\n",
        )
        contracts = DataExtractor().extract(tmp_path, "api")
        assert "data::owners" in {c.contract_id for c in contracts}

    @pytest.mark.parametrize(
        "arguments",
        [
            pytest.param(
                '"orders",\n        sa.Column("id"),  # the customer\'s order\n        schema="shop",',
                id="apostrophe",
            ),
            pytest.param(
                '"orders",\n        sa.Column("id"),  # 1) primary key\n        schema="shop",',
                id="closing-paren",
            ),
            pytest.param(
                '# one row per order\n        "orders",\n        sa.Column("id"),\n        schema="shop",',
                id="before-the-name",
            ),
            pytest.param(
                '"orders",\n        sa.Column("id"),\n        # beside the ledger\n        schema="shop",',
                id="before-the-schema",
            ),
        ],
    )
    def test_alembic_comment_inside_create_table_changes_nothing(
        self, tmp_path: Path, arguments: str
    ) -> None:
        _write(
            tmp_path,
            "alembic/versions/abc_init.py",
            f"def upgrade():\n    op.create_table(\n        {arguments}\n    )\n",
        )
        contracts = DataExtractor().extract(tmp_path, "api")
        assert [(c.contract_id, c.line) for c in contracts] == [("data::shop.orders", 2)]

    def test_alembic_comment_inside_op_execute_changes_nothing(self, tmp_path: Path) -> None:
        _write(
            tmp_path,
            "alembic/versions/abc_views.py",
            "def upgrade():\n"
            "    op.execute(\n"
            "        # the customer's open orders\n"
            '        "CREATE VIEW open_orders AS SELECT id FROM orders"\n'
            "    )\n",
        )
        contracts = DataExtractor().extract(tmp_path, "api")
        providers = [(c.contract_id, c.line) for c in contracts if c.role == "provider"]
        assert providers == [("data::open_orders", 2)]

    def test_alembic_op_execute_create_view_records_a_provider(self, tmp_path: Path) -> None:
        # `op.execute` carries raw DDL `op.create_table` never sees.
        _write(
            tmp_path,
            "alembic/versions/abc_views.py",
            "def upgrade():\n"
            '    op.execute("CREATE VIEW active_users AS SELECT id FROM users WHERE active")\n',
        )
        contracts = DataExtractor().extract(tmp_path, "api")
        (view,) = [
            c for c in contracts if c.contract_id == "data::active_users" and c.role == "provider"
        ]
        assert view.meta["schema"] == "create"

    def test_alembic_op_execute_sa_text_alter_table(self, tmp_path: Path) -> None:
        _write(
            tmp_path,
            "alembic/versions/abc_alter.py",
            'def upgrade():\n    op.execute(sa.text("ALTER TABLE users ADD COLUMN age INT"))\n',
        )
        contracts = DataExtractor().extract(tmp_path, "api")
        (users,) = [c for c in contracts if c.contract_id == "data::users" and c.role == "provider"]
        assert users.meta["schema"] == "alter"

    def test_alembic_op_execute_schema_qualified_create_table(self, tmp_path: Path) -> None:
        _write(
            tmp_path,
            "alembic/versions/abc_events.py",
            'def upgrade():\n    op.execute("""CREATE TABLE core.events (id INT PRIMARY KEY)""")\n',
        )
        contracts = DataExtractor().extract(tmp_path, "api")
        assert "data::core.events" in {c.contract_id for c in contracts}

    def test_alembic_op_execute_ignores_dml_and_index(self, tmp_path: Path) -> None:
        _write(
            tmp_path,
            "alembic/versions/abc_misc.py",
            "def upgrade():\n"
            '    op.execute("INSERT INTO audit_log (id) VALUES (1)")\n'
            '    op.execute("CREATE INDEX idx_users_email ON users(email)")\n',
        )
        contracts = DataExtractor().extract(tmp_path, "api")
        assert [c for c in contracts if c.role == "provider"] == []

    def test_alembic_op_execute_unparseable_sql_records_nothing(self, tmp_path: Path) -> None:
        _write(
            tmp_path,
            "alembic/versions/abc_broken.py",
            'def upgrade():\n    op.execute("not sql at all {{{")\n',
        )
        contracts = DataExtractor().extract(tmp_path, "api")
        assert [c for c in contracts if c.role == "provider"] == []

    def test_sqlmodel_table_true(self, tmp_path: Path) -> None:
        _write(
            tmp_path,
            "app/models.py",
            "class HeroTeam(SQLModel, table=True):\n    id: int\n",
        )
        contracts = DataExtractor().extract(tmp_path, "api")
        # SQLModel default table name is the class name lower-cased.
        assert any(c.contract_id == "data::heroteam" for c in contracts)

    def test_django_db_table(self, tmp_path: Path) -> None:
        _write(
            tmp_path,
            "app/models.py",
            "class Order(models.Model):\n    class Meta:\n        db_table = 'shop_orders'\n",
        )
        contracts = DataExtractor().extract(tmp_path, "shop")
        assert any(c.contract_id == "data::shop_orders" for c in contracts)

    def test_django_default_table_name_and_explicit_once(self, tmp_path: Path) -> None:
        _write(
            tmp_path,
            "orders/models.py",
            "from django.db import models\n"
            "\n"
            "\n"
            "class Order(models.Model):\n"
            "    number = models.CharField(max_length=20)\n"
            "\n"
            "\n"
            "class Invoice(models.Model):\n"
            "    class Meta:\n"
            '        db_table = "billing_invoices"\n',
        )
        providers = [c for c in DataExtractor().extract(tmp_path, "demo") if c.role == "provider"]
        by_id = {c.contract_id: c for c in providers}
        assert len(providers) == 2
        assert by_id["data::orders_order"].file_path == "orders/models.py"
        assert by_id["data::orders_order"].line == 4
        assert by_id["data::orders_order"].origin == ContractOrigin.NAME_CONVENTION
        assert by_id["data::orders_order"].meta.get("schema") is None
        assert by_id["data::billing_invoices"].file_path == "orders/models.py"
        assert by_id["data::billing_invoices"].line == 10
        assert by_id["data::billing_invoices"].origin == ContractOrigin.EXPLICIT_TABLE
        assert by_id["data::billing_invoices"].meta.get("schema") is None

    def test_django_app_config_label_and_meta_app_label(self, tmp_path: Path) -> None:
        _write(
            tmp_path,
            "orders/apps.py",
            "from django.apps import AppConfig\n"
            "\n"
            "class OrdersConfig(AppConfig):\n"
            '    label = "store"\n',
        )
        _write(
            tmp_path,
            "orders/models.py",
            "from django.db import models\n"
            "\n"
            "class Cart(models.Model):\n"
            "    total = models.IntegerField()\n"
            "\n"
            "class Ledger(models.Model):\n"
            "    class Meta:\n"
            '        app_label = "finance"\n',
        )
        providers = [c for c in DataExtractor().extract(tmp_path, "demo") if c.role == "provider"]
        assert {c.contract_id for c in providers} == {"data::store_cart", "data::finance_ledger"}
        assert all(c.origin == ContractOrigin.NAME_CONVENTION for c in providers)

    def test_django_app_config_uses_the_last_label_of_the_class(self, tmp_path: Path) -> None:
        _write(
            tmp_path,
            "orders/apps.py",
            "from django.apps import AppConfig\n"
            "\n"
            "class OrdersConfig(AppConfig):\n"
            '    label = "old"\n'
            '    label: str = "current"\n',
        )
        _write(
            tmp_path,
            "orders/models.py",
            "from django.db import models\n"
            "\n"
            "class Cart(models.Model):\n"
            "    total = models.IntegerField()\n",
        )
        providers = [c for c in DataExtractor().extract(tmp_path, "demo") if c.role == "provider"]
        assert [c.contract_id for c in providers] == ["data::current_cart"]

    def test_django_app_config_ignores_method_local_label_assignment(self, tmp_path: Path) -> None:
        _write(
            tmp_path,
            "accounts/apps.py",
            "from django.apps import AppConfig\n"
            "\n"
            "class AccountsConfig(AppConfig):\n"
            '    name = "accounts"\n'
            '    label = "accounts"\n'
            "\n"
            "    def ready(self):\n"
            "        label = self.get_label()\n"
            "        return label\n",
        )
        _write(
            tmp_path,
            "accounts/models.py",
            "from django.db import models\n"
            "\n"
            "class Profile(models.Model):\n"
            "    bio = models.TextField()\n",
        )
        providers = [c for c in DataExtractor().extract(tmp_path, "demo") if c.role == "provider"]
        assert [c.contract_id for c in providers] == ["data::accounts_profile"]
        assert providers[0].origin == ContractOrigin.NAME_CONVENTION

    def test_django_abstract_proxy_and_unmanaged_models(self, tmp_path: Path) -> None:
        _write(
            tmp_path,
            "orders/models.py",
            "from django.db import models\n"
            "\n"
            "class Timestamped(models.Model):\n"
            "    created = models.DateTimeField()\n"
            "    class Meta:\n"
            "        abstract = True\n"
            "\n"
            "class Order(Timestamped):\n"
            "    number = models.CharField(max_length=20)\n"
            "\n"
            "class PriorityOrder(Order):\n"
            "    class Meta:\n"
            "        proxy = True\n"
            "\n"
            "class LegacyView(models.Model):\n"
            "    code = models.CharField(max_length=10)\n"
            "    class Meta:\n"
            "        managed = False\n",
        )
        providers = [c for c in DataExtractor().extract(tmp_path, "demo") if c.role == "provider"]
        assert [c.contract_id for c in providers] == [
            "data::orders_order",
            "data::orders_legacyview",
        ]
        assert all("schema" not in c.meta for c in providers)

    def test_django_non_literal_meta_and_unknown_base_give_no_row(self, tmp_path: Path) -> None:
        _write(
            tmp_path,
            "dyn_apps/apps.py",
            "from django.apps import AppConfig\n"
            "\n"
            "class DynConfig(AppConfig):\n"
            "    label = DYNAMIC_LABEL\n",
        )
        _write(
            tmp_path,
            "dyn_apps/models.py",
            "from django.db import models\n"
            "\n"
            "class FromDynApp(models.Model):\n"
            "    name = models.CharField(max_length=20)\n",
        )
        _write(
            tmp_path,
            "orders/models.py",
            "from django.db import models\n"
            "\n"
            "TABLE_NAME = 'orders_custom'\n"
            "APP_LABEL = 'orders'\n"
            "\n"
            "class DynamicTable(models.Model):\n"
            "    class Meta:\n"
            "        db_table = TABLE_NAME\n"
            "\n"
            "class ConcatTable(models.Model):\n"
            "    class Meta:\n"
            '        db_table = "prefix_" + TABLE_NAME\n'
            "\n"
            "class DynamicLabel(models.Model):\n"
            "    class Meta:\n"
            "        app_label = APP_LABEL\n"
            "\n"
            "class NotAModel(UnknownBase):\n"
            "    pass\n",
        )
        providers = [c for c in DataExtractor().extract(tmp_path, "demo") if c.role == "provider"]
        assert providers == []

    def test_django_models_package(self, tmp_path: Path) -> None:
        _write(
            tmp_path,
            "orders/models/order.py",
            "from django.db import models\n"
            "\n"
            "class OrderItem(models.Model):\n"
            "    qty = models.IntegerField()\n",
        )
        providers = [c for c in DataExtractor().extract(tmp_path, "demo") if c.role == "provider"]
        assert [(c.contract_id, c.file_path, c.line, c.origin) for c in providers] == [
            ("data::orders_orderitem", "orders/models/order.py", 3, ContractOrigin.NAME_CONVENTION)
        ]

    def test_a_models_module_inside_the_models_package_keeps_the_app_label(
        self, tmp_path: Path
    ) -> None:
        _write(
            tmp_path,
            "shop/orders/models/models.py",
            "from django.db import models\n"
            "\n"
            "class Order(models.Model):\n"
            "    qty = models.IntegerField()\n",
        )
        providers = [c for c in DataExtractor().extract(tmp_path, "demo") if c.role == "provider"]
        assert [c.contract_id for c in providers] == ["data::orders_order"]

    def test_jpa_table_annotation(self, tmp_path: Path) -> None:
        _write(
            tmp_path,
            "src/main/java/User.java",
            '@Entity\n@Table(name = "app_users")\npublic class User {}\n',
        )
        contracts = DataExtractor().extract(tmp_path, "svc")
        assert any(c.contract_id == "data::app_users" for c in contracts)

    def test_jpa_entity_class_convention(self, tmp_path: Path) -> None:
        _write(
            tmp_path,
            "src/main/java/OrderItem.java",
            "@Entity\npublic class OrderItem {}\n",
        )
        contracts = DataExtractor().extract(tmp_path, "svc")
        match = [c for c in contracts if c.contract_id == "data::order_item"]
        assert match and match[0].confidence < 0.85

    def test_efcore_dbset_and_table_attr(self, tmp_path: Path) -> None:
        _write(
            tmp_path,
            "Data/AppDbContext.cs",
            "public class AppDbContext : DbContext {\n"
            "    public DbSet<User> Users { get; set; }\n"
            "}\n",
        )
        _write(tmp_path, "Models/Legacy.cs", '[Table("legacy_orders")]\npublic class Legacy {}\n')
        contracts = DataExtractor().extract(tmp_path, "svc")
        ids = {c.contract_id for c in contracts}
        assert "data::users" in ids
        assert "data::legacy_orders" in ids

    def _efcore_models(self, tmp_path: Path, **files: str) -> set[tuple[str, str]]:
        """Each table as ``(file, name)``; ``A__B`` is the file ``A/B.cs``."""
        for name, content in files.items():
            _write(tmp_path, f"{name.replace('__', '/')}.cs", content)
        found = DataExtractor().extract(tmp_path, "svc")
        return {(c.file_path, c.contract_id.removeprefix("data::")) for c in found}

    @pytest.mark.parametrize(
        ("naming", "table"),
        [
            ('[Table("IssueCategory")]\npublic class IssueCategories : Entity {}', "issuecategory"),
            ("[Table(nameof(Issue))]\n[Index(nameof(Id))]\nclass IssueCategories {}", "issue"),
            (
                "class C : IEntityTypeConfiguration<IssueCategories> {\n"
                '  void Configure(EntityTypeBuilder<IssueCategories> b) { b.ToTable("Issue"); } }',
                "issue",
            ),
            ('b.Entity<Domain.IssueCategories>(e => { e.ToTable("Issue", "ops"); });', "ops.issue"),
            (
                "var issue = b.Entity<IssueCategories>();\nvar other = b.Entity<Other>();\n"
                "issue.ToTable(nameof(Issue));",
                "issue",
            ),
            (
                'b.Entity<Other>(); b.Entity(typeof(IssueCategories)).ToTable(name: "Issue");',
                "issue",
            ),
            (
                "void OnModelCreating(ModelBuilder b) {\n"
                '  b.Entity("Domain.IssueCategories", e => { e.ToTable("Issue"); }); }',
                "issue",
            ),
            ('[Table("Issue", Schema = "ops")] class IssueCategories {}', "ops.issue"),
            (
                "b.Entity<Other>(); var i = b.Entity<IssueCategories>(); b.Entity<Last>();\n"
                'i.HasComment("c").ToTable("Issue");',
                "issue",
            ),
            ('[Table(name: "Issue")] public record struct IssueCategories(int Id);', "issue"),
            (
                "void Configure(EntityTypeBuilder<IssueCategories> b) {\n"
                "  b.OwnsOne(i => i.Address);\n"
                "  b.OwnsOne(i => i.Meta, m => {\n    // 1) don't index\n    m.WithOwner(); })\n"
                "    .ToTable(nameof(Issue)); }",
                "issue",
            ),
        ],
        ids=[
            "attribute",
            "nameof",
            "configuration",
            "fluent with schema",
            "variable",
            "typeof",
            "entity by string",
            "attribute with schema",
            "chain on a variable",
            "record struct",
            "after an owned part",
        ],
    )
    def test_efcore_entity_named_elsewhere_goes_by_that_name(
        self, tmp_path: Path, naming: str, table: str
    ) -> None:
        found = self._efcore_models(
            tmp_path,
            Context="class Db : DbContext {\n"
            '  void Log() => Write("public interface ready");\n'
            "  public DbSet<IssueCategories> Categories { get; set; }\n"
            "  public DbSet<Request> Requests => Set<Request>();\n}",
            Naming=naming,
        )
        assert found == {("Context.cs", "requests"), ("Context.cs", table), ("Naming.cs", table)}

    def test_efcore_table_of_a_part_or_a_join_does_not_rename_the_entity(
        self, tmp_path: Path
    ) -> None:
        found = self._efcore_models(
            tmp_path,
            Context="DbSet<Post> Posts { get; set; }\n"
            'b.Entity<Post>().HasMany(p => p.Tags).UsingEntity(j => j.ToTable("PostTags"));\n'
            "b.Entity<Post>().HasMany(p => p.Likes).UsingEntity<Like>(\n"
            '  l => l.HasOne<User>(), r => r.HasOne<Post>()).ToTable("PostLikes");\n'
            'b.Entity<Post>().OwnsOne(p => p.Meta, m => m.ToTable("PostMeta"));\n'
            'b.Entity<Post>().OwnsOne(p => p.Body).ToTable("PostBody");\n'
            'b.Entity<Post>(); b.Entity(type).ToTable("Any");',
        )
        assert found == {
            ("Context.cs", t)
            for t in ("posts", "posttags", "postmeta", "postlikes", "postbody", "any")
        }

    def test_efcore_variable_name_used_again_is_the_latest_entity(self, tmp_path: Path) -> None:
        found = self._efcore_models(
            tmp_path,
            Context="class Db : DbContext { public DbSet<A> As { get; set; }\n"
            "public DbSet<B> Bs { get; set; } public DbSet<C> Cs { get; set; }\n"
            "public DbSet<D> Ds { get; set; }\n"
            'void X() { var entity = m.Entity<A>(); entity.ToTable("tbl_a"); }\n'
            'void Y() { var entity = m.Entity<B>(); entity.ToTable("tbl_b"); }\n'
            'void Z() { m.Entity<C>(entity => { entity.ToTable("tbl_c"); }); }\n'
            'void W(EntityTypeBuilder<D> entity) { entity.ToTable("tbl_d"); } }',
        )
        assert found == {("Context.cs", f"tbl_{x}") for x in "abcd"}

    @pytest.mark.parametrize(
        "configuration",
        [
            'm.Entity<A>(Configure); m.Entity<B>().ToTable("tbl_b"); }\n'
            "void Configure(EntityTypeBuilder<A> m) { m.HasKey(a => a.Id); ",
            'm.Entity<B>(b => b.ToTable("tbl_b")); ',
            'm.Entity<A>(m => { m.HasKey(a => a.Id); }); m.Entity<B>(e => e.ToTable("tbl_b")); ',
            'm.Entity<B>().ToTable("tbl_b"); }\nvoid Part(OwnedNavigationBuilder<B, Address> b) {\n'
            '  b.ToTable("addresses"); ',
            'm.Entity<B>(b => { b.ToTable("tbl_b"); }); m.Entity(type, b => { b.ToTable("any"); }); ',
            'm.Entity<B>().ToTable("tbl_b"); Tables.For<Item>().ToTable("items"); ',
            'm.Entity<B>().ToTable("tbl_b"); (x ? y : z).ToTable("items"); ',
            'm.Entity<B>().HasKey(b => new { b.X, b.Y }).ToTable("tbl_b"); ',
            'm.Entity<B>().HasIndex(b => new { b.X }, "IX").ToTable("tbl_b"); ',
            "m.Entity<A>().OwnsOne(a => a.Part, p => { " + "p.Ignore(x => x.Y); " * 3000 + "});\n"
            'm.Entity<B>().ToTable("tbl_b"); ',
            'm.Entity<B>().OwnsOne(b => b.P, p => p.OwnsOne(x => x.Q)).ToTable("tbl_b"); ',
            "m.Entity<B>(b => { b.OwnsOne(x => x.Part, p => { "
            + "p.Ignore(x => x.Y); " * 3000
            + '}); b.ToTable("tbl_b"); }); ',
        ],
        ids=[
            "one name for two builders",
            "lambda",
            "both",
            "part in a method",
            "run-time type",
            "another builder",
            "no name at the start",
            "after a brace in the chain",
            "after a brace in an argument",
            "after a long part",
            "after a part in a part",
            "after its own long part",
        ],
    )
    def test_efcore_table_counts_for_the_entity_its_statement_names(
        self, tmp_path: Path, configuration: str
    ) -> None:
        found = self._efcore_models(
            tmp_path,
            Context="class Db : DbContext { public DbSet<A> As { get; set; }\n"
            "public DbSet<B> Bs { get; set; } }",
            Model="static class Model {\nvoid Early(EntityTypeBuilder<A> m) { m.HasKey(a => a.Id); }\n"
            f"void Create(ModelBuilder m) {{ {configuration}}} }}",
        )
        assert {t for path, t in found if path == "Context.cs"} == {"as", "tbl_b"}

    @pytest.mark.parametrize(
        "configuration",
        [
            'void M() { var e = this.mb.Entity<A>(); e.ToTable("t"); }',
            'void M() { var e = Builder().Entity<A>(); e.ToTable("t"); }',
            'void M() { mb.Entity<A>(static e => { e.ToTable("t"); }); }',
            'void M() { mb.Entity<A>((e) => { e.ToTable("t"); }); }',
            'void M() { mb.Entity<A>(buildAction: e => { e.ToTable("t"); }); }',
            'void M() { _ = mb.Entity<A>(e => { e.HasKey(a => a.Id); e.ToTable("t"); }); }',
            'EntityTypeBuilder<A> _e; void M() { this._e.ToTable("t"); }',
            'void M(EntityTypeBuilder<A> e) { _ = e.ToTable("t"); }',
            'void M(EntityTypeBuilder<A> e) { if (Db.IsNpgsql()) e.ToTable("t"); }',
            'void M(EntityTypeBuilder<A> e) { e.HasComment("a; b {c}").ToTable("t"); }',
            'void M(EntityTypeBuilder<A> e) {\n#if PG\n e.ToTable("t");\n#endif\n }',
            'void M(EntityTypeBuilder<A>? e) { e.ToTable("t"); }',
            'EntityTypeBuilder<A> _e; void M() { _e.ToTable("t"); }',
            'void M() { mb.Entity<A>(e => { e.ToTable("t"); }); '
            'mb.Entity(type.ClrType, e => { e.ToTable("any"); }); }',
        ],
    )
    def test_efcore_builder_goes_by_any_name(self, tmp_path: Path, configuration: str) -> None:
        found = self._efcore_models(
            tmp_path,
            Context="class Db : DbContext { public DbSet<A> As { get; set; } }",
            Model=f"class Model {{ ModelBuilder mb; {configuration} }}",
        )
        assert {t for path, t in found if path == "Context.cs"} == {"t"}

    def test_efcore_name_built_from_parts_keeps_the_property_name(self, tmp_path: Path) -> None:
        found = self._efcore_models(
            tmp_path,
            Context="class Db : DbContext { public DbSet<A> As { get; set; }\n"
            "public DbSet<B> Bs { get; set; }\n"
            'void M() { m.Entity<A>().ToTable("app_" + x); m.Entity<B>().ToTable(nameof(B) + "s"); } }',
        )
        assert found == {("Context.cs", "as"), ("Context.cs", "bs")}

    def test_efcore_name_counts_for_the_nearest_context(self, tmp_path: Path) -> None:
        context = "class Db : DbContext { public DbSet<User> Users { get; set; } }"
        found = self._efcore_models(
            tmp_path,
            shop__Db=context,
            blog__Db=context,
            shop__User='[Table("Customer")] public class User {}',
        )
        assert found == {
            ("blog/Db.cs", "users"),
            ("shop/Db.cs", "customer"),
            ("shop/User.cs", "customer"),
        }

    def test_efcore_name_as_near_to_two_contexts_renames_neither(self, tmp_path: Path) -> None:
        context = "class Db : DbContext { public DbSet<User> Users { get; set; } }"
        named = '[Table("Customer")] public class User {}'
        found = self._efcore_models(tmp_path, shop__Db=context, blog__Db=context, model__User=named)
        assert found == {
            ("blog/Db.cs", "users"),
            ("shop/Db.cs", "users"),
            ("model/User.cs", "customer"),
        }

    def test_efcore_name_in_a_context_file_is_that_contexts(self, tmp_path: Path) -> None:
        context = "class Db : DbContext { public DbSet<User>? Users { get; set; } }"
        found = self._efcore_models(
            tmp_path, Shop=context + '\n[Table("Customer")] class User {}', Blog=context
        )
        assert found == {("Blog.cs", "users"), ("Shop.cs", "customer")}

    def test_efcore_tests_and_production_name_their_own_contexts(self, tmp_path: Path) -> None:
        context = "class Db : DbContext { public DbSet<User> Users { get; set; } "
        context += "public DbSet<Post> Posts { get; set; } }"
        found = self._efcore_models(
            tmp_path,
            Shop__Db=context,
            Model__User='[Table("Customer")] public class User {}',
            **{
                "Shop.Tests__Db": context,
                "Shop.Tests__Post": '[Table("TestPost")] public class Post {}',
                "tests__Post": '[Table("OtherPost")] public class Post {}',
            },
        )
        assert {t for path, t in found if path.startswith(("Shop/", "Model/"))} == {
            "customer",
            "posts",
        }

    def test_efcore_reads_only_dbset_properties_of_entities(self, tmp_path: Path) -> None:
        found = self._efcore_models(
            tmp_path,
            Repository="class Repo<T> where T : class { DbSet<T> _db { get; } }",
            IContext="interface I { DbSet<TEntity> Set<TEntity>() where TEntity : class; }",
            IShop="class A {}\ninterface IShop { DbSet<Order> Orders { get; } }",
            Mock="DbSet<Order> BuildOrders(DbSet<Order> orders) { DbSet<Order> set = orders; }",
            DbModelSnapshot='class S : ModelSnapshot { void M(ModelBuilder b) { b.ToTable("Old"); } }',
            ForeignKeys='Create.ForeignKey().FromTable("A").ToTable("B");',
        )
        assert found == set()

    def test_efcore_default_schema_is_that_of_the_context(self, tmp_path: Path) -> None:
        found = self._efcore_models(
            tmp_path,
            Ordering__Ctx="public class Ctx : DbContext {\n"
            "  public DbSet<Order> Orders { get; set; } public DbSet<Item> Items { get; set; }\n"
            "  public DbSet<Buyer> Buyers { get; set; } public DbSet<Card> Cards { get; set; }\n"
            "  public DbSet<Tag> Tags { get; set; }\n"
            "  protected override void OnModelCreating(ModelBuilder b) {\n"
            '    b.HasDefaultSchema("ordering"); b.Entity<Item>().ToTable("items", "stock");\n'
            '    b.Entity<Tag>().ToTable("labels"); } }',
            Ordering__BuyerConfiguration="class BuyerConfiguration : IEntityTypeConfiguration<Buyer> {\n"
            '  void Configure(EntityTypeBuilder<Buyer> b) { b.ToTable("people");\n'
            '    b.OwnsOne(x => x.Address, a => { a.ToTable("addresses"); }); } }',
            Ordering__Card='[Table("cards", Schema = "pay")] class Card {}',
            Billing__Ctx="class Ctx : DbContext { DbSet<Invoice> Invoices { get; set; }\n"
            'void M() { b.Entity<Invoice>().ToTable("bills"); } }',
        )
        assert found == {
            ("Ordering/Ctx.cs", "ordering.orders"),
            ("Ordering/Ctx.cs", "stock.items"),
            ("Ordering/Ctx.cs", "ordering.people"),
            ("Ordering/Ctx.cs", "ordering.labels"),
            ("Ordering/Ctx.cs", "pay.cards"),
            ("Ordering/BuyerConfiguration.cs", "ordering.people"),
            ("Ordering/BuyerConfiguration.cs", "ordering.addresses"),
            ("Ordering/Card.cs", "pay.cards"),
            ("Billing/Ctx.cs", "bills"),
        }

    def test_efcore_default_schema_of_contexts_side_by_side(self, tmp_path: Path) -> None:
        def context(name: str, schema: str) -> str:
            return (
                f"class {name} : DbContext {{ public DbSet<User> Users {{ get; set; }}\n"
                f"  void OnModelCreating(ModelBuilder b) {{ {schema} }} }}\n"
            )

        a, b = context("A", 'b.HasDefaultSchema("a");'), context("B", 'b.HasDefaultSchema("b");')
        plain = context("C", "")
        assert self._efcore_models(tmp_path / "one", All=a + b + plain) == {
            ("All.cs", "a.users"),
            ("All.cs", "b.users"),
            ("All.cs", "users"),
        }
        user = '[Table("people")] class User {}'
        assert self._efcore_models(tmp_path / "many", A=a, B=b, C=plain, User=user) == {
            ("A.cs", "a.people"),
            ("B.cs", "b.people"),
            ("C.cs", "people"),
            ("User.cs", "a.people"),
            ("User.cs", "b.people"),
            ("User.cs", "people"),
        }

    @pytest.mark.parametrize("sales_first", [True, False])
    def test_efcore_name_in_one_of_two_contexts_side_by_side(
        self, tmp_path: Path, sales_first: bool
    ) -> None:
        sales = (
            "class Sales : DbContext { public DbSet<Order> Orders { get; set; }\n"
            '  void OnModelCreating(ModelBuilder b) { b.HasDefaultSchema("sales");\n'
            '    b.Entity<Order>().ToTable("purchases"); } }\n'
        )
        inventory = (
            "class Inventory : DbContext { public DbSet<Order> Orders { get; set; }\n"
            '  void OnModelCreating(ModelBuilder b) { b.HasDefaultSchema("inventory"); } }\n'
        )
        both = sales + inventory if sales_first else inventory + sales
        assert self._efcore_models(tmp_path / "own", All=both) == {
            ("All.cs", "sales.purchases"),
            ("All.cs", "inventory.orders"),
        }
        # Written in neither, a name counts for both.
        shared = (
            "class OrderConfiguration : IEntityTypeConfiguration<Order> {\n"
            '  void Configure(EntityTypeBuilder<Order> b) { b.ToTable("bought"); } }\n'
        )
        plain = both.replace('b.Entity<Order>().ToTable("purchases");', "")
        assert self._efcore_models(tmp_path / "shared", All=plain + shared) == {
            ("All.cs", "sales.bought"),
            ("All.cs", "inventory.bought"),
        }

    def test_efcore_name_in_a_context_without_a_set_of_the_entity(self, tmp_path: Path) -> None:
        def sales(declared: str) -> str:
            return (
                f"{declared} {{\n"
                '  void OnModelCreating(ModelBuilder b) { b.HasDefaultSchema("sales");\n'
                '    b.Entity<Order>().ToTable("purchases"); } }\n'
            )

        inventory = (
            "class Inventory : DbContext { public DbSet<Order> Orders { get; set; }\n"
            '  void OnModelCreating(ModelBuilder b) { b.HasDefaultSchema("inventory"); } }\n'
        )
        # The other context keeps its own name, in the same file or in the next one.
        own = sales("class Sales : DbContext")
        assert self._efcore_models(tmp_path / "one", All=own + inventory) == {
            ("All.cs", "sales.purchases"),
            ("All.cs", "inventory.orders"),
        }
        assert self._efcore_models(tmp_path / "two", Sales=own, Inventory=inventory) == {
            ("Sales.cs", "sales.purchases"),
            ("Inventory.cs", "inventory.orders"),
        }
        # The set can be in another part of the class, or in a class derived from it.
        orders = "{ public DbSet<Order> Orders { get; set; } }\n"
        for name, declared, other in (
            ("part", "partial class Sales : DbContext", "partial class Sales "),
            ("base", "class Sales : DbContext", "class Shop : Sales "),
        ):
            found = self._efcore_models(
                tmp_path / name, Sales=sales(declared), Orders=other + orders, Inventory=inventory
            )
            assert found == {
                ("Sales.cs", "sales.purchases"),
                ("Orders.cs", "sales.purchases"),
                ("Inventory.cs", "inventory.orders"),
            }

    @pytest.mark.parametrize(
        "nested",
        [
            "class Options { public string Name { get; set; } }",
            "record Key(int Id);",
            'class Options { string Open = "{"; char C = \'{\'; string S = $"{Name}"; }',
            "interface IPart { DbSet<Part> Parts { get; } }",
        ],
    )
    def test_efcore_default_schema_of_a_context_with_a_nested_type(
        self, tmp_path: Path, nested: str
    ) -> None:
        found = self._efcore_models(
            tmp_path,
            Ctx="class Ctx : DbContext { public DbSet<Order> Orders { get; set; }\n"
            f"{nested}\n"
            "public DbSet<Item> Items { get; set; }\n"
            'void OnModelCreating(ModelBuilder b) { b.HasDefaultSchema("ordering"); } }\n'
            "class Other : DbContext { public DbSet<Tag> Tags { get; set; } }",
        )
        assert found == {
            ("Ctx.cs", "ordering.orders"),
            ("Ctx.cs", "ordering.items"),
            ("Ctx.cs", "tags"),
        }

    @pytest.mark.parametrize(
        ("schema", "table"),
        [("null", "ordering.t"), ("Schemas.Stock", "t"), ('"stock"', "stock.t")],
    )
    def test_efcore_default_schema_and_the_one_of_an_attribute(
        self, tmp_path: Path, schema: str, table: str
    ) -> None:
        found = self._efcore_models(
            tmp_path,
            Ctx="class Ctx : DbContext { public DbSet<Order> Orders { get; set; }\n"
            'void OnModelCreating(ModelBuilder b) { b.HasDefaultSchema("ordering"); } }\n'
            f'[Table("t", Schema = {schema})] class Order {{}}',
        )
        assert found == {("Ctx.cs", table)}

    @pytest.mark.parametrize(
        ("schema", "table"),
        [
            ('b.HasDefaultSchema(schema: "ordering");', "ordering.orders"),
            ('b.HasDefaultSchema("dbo");', "orders"),
            ("b.HasDefaultSchema(Schemas.Ordering);", "orders"),
            ("b.HasDefaultSchema(null);", "orders"),
            ('b.HasDefaultSchema("ord" + suffix);', "orders"),
            ('b.HasDefaultSchema($"{tenant}");', "orders"),
            ('// b.HasDefaultSchema("ordering");', "orders"),
            ('if (x) b.HasDefaultSchema("a"); else b.HasDefaultSchema(other);', "orders"),
        ],
    )
    def test_efcore_default_schema_is_read_from_a_literal(
        self, tmp_path: Path, schema: str, table: str
    ) -> None:
        found = self._efcore_models(
            tmp_path,
            Ctx="class Ctx : DbContext { public DbSet<Order> Orders { get; set; }\n"
            f"void OnModelCreating(ModelBuilder b) {{\n{schema}\n}} }}",
        )
        assert found == {("Ctx.cs", table)}

    @pytest.mark.parametrize(
        ("argument", "table"),
        [
            ("Schemas.Stock", "t"),
            ("schema: Schemas.Stock", "t"),
            ("null", "ordering.t"),
            ("schema: null", "ordering.t"),
            ("x => x.HasTrigger(name)", "ordering.t"),
            ("buildAction: x => x.HasTrigger(name)", "ordering.t"),
        ],
    )
    def test_efcore_default_schema_yields_to_one_on_the_table(
        self, tmp_path: Path, argument: str, table: str
    ) -> None:
        found = self._efcore_models(
            tmp_path,
            Ctx="class Ctx : DbContext { public DbSet<Order> Orders { get; set; }\n"
            'void OnModelCreating(ModelBuilder b) { b.HasDefaultSchema("ordering");\n'
            f'b.Entity<Order>().ToTable("t", {argument}); }} }}',
        )
        assert found == {("Ctx.cs", table)}

    def test_efcore_migrations_declare_the_tables_they_leave(self, tmp_path: Path) -> None:
        def migration(name: str, up: str, down: str = "") -> None:
            _write(
                tmp_path,
                f"Data/Migrations/{name}.cs",
                "public partial class M : Migration {\n"
                "    protected override void Up(MigrationBuilder migrationBuilder) {\n"
                f"{up}\n    }}\n"
                "    protected override void Down(MigrationBuilder migrationBuilder) {\n"
                f"{down}\n    }}\n}}\n",
            )

        def create(table: str) -> str:
            return f"migrationBuilder.CreateTable(\n    name: {table},\n    columns: t => new {{ }});\n"

        migration(
            "20240101_First",
            create('"Users"')
            + create('"Drafts"')
            + create('"Buyers",\n    schema: "sales"')
            + '// migrationBuilder.CreateTable(name: "Old", columns: t => new { });',
            'migrationBuilder.DropTable(\n    name: "Users");',
        )
        migration(
            "20240202_Second",
            'migrationBuilder.DropTable(\n    name: "Drafts");\n'
            'migrationBuilder.RenameTable(\n    name: "Users",\n    newName: "Accounts");',
            create('"Drafts"'),
        )
        tables = {c.contract_id: c for c in DataExtractor().extract(tmp_path, "svc")}
        assert set(tables) == {"data::accounts", "data::sales.buyers"}
        assert {c.meta["schema"] for c in tables.values()} == {"create"}
        assert tables["data::sales.buyers"].file_path == "Data/Migrations/20240101_First.cs"

    @staticmethod
    def _efcore(tmp_path: Path, **files: str) -> list[tuple[str, str]]:
        for name, steps in files.items():
            path = f"{name.replace('__', '/')}.cs"
            _write(
                tmp_path,
                path,
                f"// Irreversible: void Down() throws.\nvoid Up(MigrationBuilder b) {{\n{steps}\n}}\n",
            )
        found = DataExtractor().extract(tmp_path, "svc")
        return sorted((c.file_path, c.contract_id) for c in found)

    def test_efcore_replays_each_migrations_directory_apart(self, tmp_path: Path) -> None:
        found = self._efcore(
            tmp_path,
            A__1='b.CreateTable(name: "Outbox");',
            B__1='b.CreateTable(name: "Outbox");',
            B__2='b.DropTable(name: "outbox", schema: "dbo");',
        )
        assert found == [("A/1.cs", "data::outbox")]

    def test_efcore_rename_to_an_unread_name_declares_neither(self, tmp_path: Path) -> None:
        found = self._efcore(
            tmp_path,
            M__1='b.CreateTable(name: "Users");\nb.CreateTable(name: "Plans");\n'
            'b.CreateTable(name: "Jobs");\nb.CreateTable(name: "Buyers", schema: Schemas.Sales);\n'
            'b.CreateTable(name: "app_" + Suffix, columns: t => new { });\n'
            'b.CreateTable(name: "Sellers", schema: $"{Prefix}_sales");\n'
            'b.CreateTable(name: "Files");',
            M__2='b.RenameTable(name: "Users", newName: Names.Accounts);\n'
            'b.RenameTable(name: "Jobs", newName: Names.Tasks, newSchema: "ops");\n'
            'b.RenameTable(name: "Plans", schema: null, newSchema: "billing");\n'
            'b.RenameTable(name: "Files", newName: "old_" + Suffix, newSchema: "ops");',
        )
        assert found == [("M/2.cs", "data::billing.plans")]

    def test_a_create_table_call_outside_a_migration_declares_nothing(self, tmp_path: Path) -> None:
        _write(
            tmp_path, "Store.cs", 'class S { void Up() { cloud.CreateTable(name: "events"); } }\n'
        )
        assert DataExtractor().extract(tmp_path, "svc") == []

    @pytest.mark.parametrize(
        ("columns", "engine"),
        [
            ('b.AddColumn(name: "Id").Annotation("Sqlite:Autoincrement", true);', "sqlite"),
            ('b.AddColumn(type: "TEXT"); b.AddColumn(type: "INTEGER");', "sqlite"),
            ('b.AddColumn(type: "TEXT"); b.AddColumn(type: "nvarchar(max)");', None),
            ('b.AddColumn(type: "text"); b.AddColumn(type: "integer");', None),
            ('b.X("Sqlite:Autoincrement", true).X("SqlServer:Identity", "1, 1");', None),
            ('b.AddColumn(type: "TEXT"); b.X("Sqlite:Autoincrement").X("MySql:Id");', "sqlite"),
            ('b.AddColumn(type: "TEXT").Annotation("SqlServer:Identity", "1, 1");', None),
        ],
        ids=[
            "annotation",
            "types",
            "other types",
            "postgres types",
            "two servers",
            "stray annotation",
            "server",
        ],
    )
    def test_efcore_migrations_for_sqlite_only_are_embedded(
        self, tmp_path: Path, columns: str, engine: str | None
    ) -> None:
        self._efcore(tmp_path, M__1='b.CreateTable(name: "BookTag");', M__2=columns)
        (table,) = DataExtractor().extract(tmp_path, "svc")
        assert table.meta.get("embedded") == engine

    def test_activerecord_convention_and_override(self, tmp_path: Path) -> None:
        _write(tmp_path, "app/models/blog_post.rb", "class BlogPost < ApplicationRecord\nend\n")
        _write(
            tmp_path,
            "app/models/legacy.rb",
            "class Legacy < ApplicationRecord\n  self.table_name = 'old_stuff'\nend\n",
        )
        contracts = DataExtractor().extract(tmp_path, "rails")
        ids = {c.contract_id for c in contracts}
        assert "data::blog_posts" in ids
        assert "data::old_stuff" in ids

    def test_eloquent_table_property(self, tmp_path: Path) -> None:
        _write(
            tmp_path,
            "app/Models/Order.php",
            "<?php\nclass Order extends Model {\n    protected $table = 'orders';\n}\n",
        )
        contracts = DataExtractor().extract(tmp_path, "shop")
        assert any(c.contract_id == "data::orders" for c in contracts)


class TestSqlStringConsumers:
    def test_parseable_select(self, tmp_path: Path) -> None:
        _write(
            tmp_path,
            "app/queries.py",
            'q = "SELECT id, email FROM users WHERE active = 1"\n',
        )
        contracts = DataExtractor().extract(tmp_path, "api")
        consumers = [c for c in contracts if c.role == "consumer"]
        assert [c.contract_id for c in consumers] == ["data::users"]
        assert consumers[0].meta["verb"] == "select"

    def test_quoted_table_inside_single_quoted_literal(self, tmp_path: Path) -> None:
        # The inner double quotes must stay part of the single-quoted literal;
        # lexing them as their own string turns the alias into a phantom
        # table (found live: data::u from JOIN "user" u).
        _write(
            tmp_path,
            "app/report.py",
            "q = 'SELECT i.id FROM item i JOIN \"user\" u ON i.owner_id = u.id'\n",
        )
        contracts = DataExtractor().extract(tmp_path, "api")
        ids = {c.contract_id for c in contracts if c.role == "consumer"}
        assert ids == {"data::item", "data::user"}

    def test_join_tables_all_captured(self, tmp_path: Path) -> None:
        _write(
            tmp_path,
            "app/queries.go",
            'var q = "SELECT o.id FROM orders o JOIN customers c ON o.cid = c.id"\n',
        )
        contracts = DataExtractor().extract(tmp_path, "api")
        ids = {c.contract_id for c in contracts if c.role == "consumer"}
        assert ids == {"data::orders", "data::customers"}

    def test_interpolated_query_falls_back_to_regex(self, tmp_path: Path) -> None:
        # %s placeholder breaks the sqlglot parse; the verb-anchored regex
        # still recovers the literal table token.
        _write(
            tmp_path,
            "app/db.py",
            'q = "UPDATE orders SET state = %s WHERE id = %s"\n',
        )
        contracts = DataExtractor().extract(tmp_path, "api")
        consumers = [c for c in contracts if c.role == "consumer"]
        assert [c.contract_id for c in consumers] == ["data::orders"]

    def test_interpolated_table_name_skipped(self, tmp_path: Path) -> None:
        _write(
            tmp_path,
            "app/db.py",
            'q = f"SELECT * FROM {table} WHERE id = 1"\n',
        )
        contracts = DataExtractor().extract(tmp_path, "api")
        assert [c for c in contracts if c.role == "consumer"] == []

    def test_prose_comment_not_matched(self, tmp_path: Path) -> None:
        _write(
            tmp_path,
            "app/notes.py",
            '"""Select the widest rows from users and update the cache."""\n'
            "# fetch data from the users service\n",
        )
        contracts = DataExtractor().extract(tmp_path, "api")
        assert contracts == []

    def test_insert_and_delete_verbs(self, tmp_path: Path) -> None:
        _write(
            tmp_path,
            "app/db.ts",
            "const a = `INSERT INTO audit_log (id) VALUES (1)`;\n"
            "const b = `DELETE FROM sessions WHERE expired = true`;\n",
        )
        contracts = DataExtractor().extract(tmp_path, "web")
        by_id = {c.contract_id: c for c in contracts if c.role == "consumer"}
        assert set(by_id) == {"data::audit_log", "data::sessions"}
        assert by_id["data::audit_log"].meta["verb"] == "insert"
        assert by_id["data::sessions"].meta["verb"] == "delete"

    def test_test_files_excluded_by_default(self, tmp_path: Path) -> None:
        from repowise.core.workspace.extractors.base import make_exclude_predicate

        _write(tmp_path, "tests/test_db.py", 'q = "SELECT id FROM users WHERE x = 1"\n')
        contracts = DataExtractor().extract(tmp_path, "api", make_exclude_predicate())
        assert contracts == []

    def test_jpql_skipped_in_java_and_kotlin(self, tmp_path: Path) -> None:
        # JPQL queries (@Query without nativeQuery = true, @NamedQuery, and
        # createQuery) target entity classes rather than database tables. They
        # must emit no consumers, while native queries (@Query with
        # nativeQuery = true, and createNativeQuery) still emit table targets.
        _write(
            tmp_path,
            "shipping/CityRepository.java",
            '@Query("select c from City c where c.active = true")\n'
            "List<City> findActive();\n"
            '@NamedQuery(name = "findAll", query = "SELECT c FROM City c")\n'
            "class CityRepo {\n"
            "    void find(EntityManager em) {\n"
            '        em.createQuery("SELECT c FROM City c", City.class);\n'
            "    }\n"
            "}\n",
        )
        _write(
            tmp_path,
            "catalog/ProductRepository.java",
            '@Query(value = "SELECT * FROM products WHERE sku = ?1", nativeQuery = true)\n'
            "Product findBySku(String sku);\n"
            "class ProductRepo {\n"
            "    void find(EntityManager em) {\n"
            '        em.createNativeQuery("SELECT * FROM products", Product.class);\n'
            "    }\n"
            "}\n",
        )
        _write(
            tmp_path,
            "shipping/CityRepository.kt",
            '@Query("SELECT c FROM City c")\nfun findCities(): List<City>\n',
        )
        contracts = DataExtractor().extract(tmp_path, "service")
        consumers = [c for c in contracts if c.role == "consumer"]
        assert {c.contract_id for c in consumers} == {"data::products"}

    def test_native_query_variations_and_jdbc_preserved(self, tmp_path: Path) -> None:
        _write(
            tmp_path,
            "app/NativeRepo.java",
            '@Query(nativeQuery = true, value = "SELECT id FROM orders WHERE active = true")\n'
            "List<Order> findActive();\n"
            '@Query("SELECT * FROM customers WHERE id = ?1", nativeQuery = true)\n'
            "Customer findCust(Long id);\n"
            "class JdbcWork {\n"
            "    void run(JdbcTemplate jdbc) {\n"
            '        jdbc.query("SELECT * FROM audit_log", mapper);\n'
            "    }\n"
            "}\n",
        )
        contracts = DataExtractor().extract(tmp_path, "app")
        consumers = [c for c in contracts if c.role == "consumer"]
        assert {c.contract_id for c in consumers} == {
            "data::orders",
            "data::customers",
            "data::audit_log",
        }

    def test_labels_are_no_consumers_and_lower_case_sql_is(self, tmp_path: Path) -> None:
        _write(
            tmp_path,
            "src/api.ts",
            'const a = "UPDATE must run inside a transaction";\n'
            'const b = "Select an item from the menu (or type one)";\n'
            'const c = "Delete from the list; this cannot be undone";\n'
            'const d = "delete from login_attempts";\n'
            'const e = "INSERT INTO hits (id, n) VALUES (?, 1) ON DUPLICATE KEY UPDATE n = n + 1";\n'
            'const f = "INSERT INTO hits (id, n) VALUES (?, 1) ON DUPLICATE KEY\\n UPDATE cnt = 1";\n'
            'const g = "delete from users: %w";\n',
        )
        contracts = DataExtractor().extract(tmp_path, "web")
        assert {(c.contract_id, c.meta["verb"]) for c in contracts if c.role == "consumer"} == {
            ("data::login_attempts", "delete"),
            ("data::hits", "insert"),
        }

    def test_system_catalogs_and_alembic_version_skipped(self, tmp_path: Path) -> None:
        _write(
            tmp_path,
            "scripts/promote.py",
            'q1 = "SELECT datname FROM pg_database WHERE datistemplate = false"\n'
            'q2 = "SELECT rolname FROM pg_roles WHERE rolcanlogin = true"\n'
            "q3 = \"SELECT relname FROM pg_class WHERE relkind = 'r'\"\n"
            "q4 = \"SELECT table_name FROM information_schema.tables WHERE table_schema = 'public'\"\n"
            'q5 = "SELECT version_num FROM alembic_version"\n'
            'q6 = "SELECT nspname FROM pg_catalog.pg_namespace"\n'
            'q7 = "SELECT id FROM orders WHERE promoted = true"\n',
        )
        contracts = DataExtractor().extract(tmp_path, "api")
        consumers = [c for c in contracts if c.role == "consumer"]
        assert [c.contract_id for c in consumers] == ["data::orders"]

    def test_sql_server_catalog_and_cursor_skipped(self, tmp_path: Path) -> None:
        # nopCommerce MsSqlDataProvider.cs at 7fcd89b reported data::sys.master_files and
        # data::cur_reindex: a catalog view and a cursor, neither a table any service owns.
        _write(
            tmp_path,
            "src/Libraries/Nop.Data/DataProviders/MsSqlDataProvider.cs",
            "public virtual async Task ReIndexTablesAsync()\n"
            "{\n"
            "    using var currentConnection = CreateDataConnection();\n"
            '    var commandText = $@"\n'
            "        DECLARE @TableName sysname \n"
            "        DECLARE cur_reindex CURSOR FOR\n"
            "        SELECT table_name\n"
            "        FROM [{GetConnectionStringBuilder().InitialCatalog}].INFORMATION_SCHEMA.TABLES\n"
            "        WHERE table_type = 'base table'\n"
            "        OPEN cur_reindex\n"
            "        FETCH NEXT FROM cur_reindex INTO @TableName\n"
            "        WHILE @@FETCH_STATUS = 0\n"
            "            BEGIN\n"
            "                exec('ALTER INDEX ALL ON [' + @TableName + '] REBUILD')\n"
            "                FETCH NEXT FROM cur_reindex INTO @TableName\n"
            "            END\n"
            "        CLOSE cur_reindex\n"
            '        DEALLOCATE cur_reindex";\n'
            "    await currentConnection.ExecuteAsync(commandText);\n"
            "}\n"
            "public virtual async Task<long> GetDatabaseSizeAsync()\n"
            "{\n"
            "    using var currentConnection = CreateDataConnection();\n"
            '    var result = await currentConnection.QueryToListAsync<long>("SELECT dbSize = '
            "SUM(size) * 8 FROM sys.master_files WITH(NOWAIT) WHERE database_id = DB_ID() "
            'GROUP BY database_id;");\n'
            "    return result.FirstOrDefault();\n"
            "}\n",
        )
        contracts = DataExtractor().extract(tmp_path, "nopcommerce")
        ids = {c.contract_id for c in contracts if c.role == "consumer"}
        assert "data::cur_reindex" not in ids
        assert "data::sys.master_files" not in ids

    def test_cursor_name_is_not_a_table(self, tmp_path: Path) -> None:
        _write(
            tmp_path,
            "src/Report.cs",
            'var sql = $"DECLARE c CURSOR FOR SELECT id FROM t WHERE region = {region} '
            'OPEN c FETCH NEXT FROM c INTO @id CLOSE c DEALLOCATE c";\n'
            'var scroll = $"DECLARE s INSENSITIVE SCROLL CURSOR FOR SELECT id FROM u WHERE k = {k} '
            'OPEN s FETCH ABSOLUTE 3 FROM s INTO @id";\n'
            'var global = $"DECLARE g CURSOR GLOBAL FOR SELECT id FROM v WHERE k = {k} '
            'OPEN GLOBAL g FETCH NEXT FROM GLOBAL g INTO @id";\n',
        )
        contracts = DataExtractor().extract(tmp_path, "api")
        ids = {c.contract_id for c in contracts if c.role == "consumer"}
        assert ids == {"data::t", "data::u", "data::v"}

    def test_cursor_skip_keeps_tables(self, tmp_path: Path) -> None:
        # Only the FETCH position of a declared cursor is skipped: a table that shares the
        # cursor's name is still read, also where a column named ``move`` precedes its FROM.
        _write(
            tmp_path,
            "src/Jobs.cs",
            'var sql = $"DECLARE orders CURSOR FOR SELECT id FROM orders WHERE day = {day} '
            'OPEN orders FETCH NEXT FROM orders INTO @id";\n'
            'var moves = $"DECLARE games CURSOR FOR SELECT id, move FROM games WHERE id = {id} '
            'OPEN games FETCH NEXT FROM games INTO @id, @move";\n'
            'var custom = $"SELECT id FROM sys_audit WHERE id = {id}";\n',
        )
        contracts = DataExtractor().extract(tmp_path, "api")
        ids = {c.contract_id for c in contracts if c.role == "consumer"}
        assert ids == {"data::orders", "data::games", "data::sys_audit"}

    def test_csharp_verbatim_sql(self, tmp_path: Path) -> None:
        _write(
            tmp_path,
            "src/Verbatim.cs",
            'const string sql = @"\n'
            "    SELECT *\n"
            "    FROM Orders o\n"
            "    JOIN Customers c ON o.CustomerId = c.Id\n"
            '";\n',
        )
        contracts = DataExtractor().extract(tmp_path, "api")
        ids = {c.contract_id for c in contracts if c.role == "consumer"}
        assert ids == {"data::orders", "data::customers"}


class TestMyBatisConsumers:
    def test_mybatis_mapper_xml(self, tmp_path: Path) -> None:
        _write(
            tmp_path,
            "src/main/resources/OrderMapper.xml",
            """<?xml version="1.0" encoding="UTF-8" ?>
            <!DOCTYPE mapper PUBLIC "-//mybatis.org//DTD Mapper 3.0//EN" "http://mybatis.org/dtd/mybatis-3-mapper.dtd">
            <mapper namespace="com.shop.mapper.OrderMapper">
                <select id="findOrders">
                    SELECT * FROM orders WHERE id = #{id}
                </select>
                <select id="findLines">
                    SELECT * FROM order_lines WHERE order_id = #{orderId}
                </select>
                <!--
                <select id="deletedOrders">
                    SELECT * FROM archived_orders
                </select>
                -->
            </mapper>
            """,
        )
        contracts = DataExtractor().extract(tmp_path, "api")
        ids = {c.contract_id for c in contracts if c.role == "consumer"}
        assert ids == {"data::orders", "data::order_lines"}

    def test_two_statements_on_one_table_are_two_rows(self, tmp_path: Path) -> None:
        """Each statement is its own row, named by the mapper method its id runs."""
        _write(
            tmp_path,
            "OrderMapper.xml",
            '<!DOCTYPE mapper PUBLIC "-//mybatis.org//DTD Mapper 3.0//EN" '
            '"http://mybatis.org/dtd/mybatis-3-mapper.dtd">\n'
            '<mapper namespace="com.shop.mapper.OrderMapper">\n'
            '  <select id="findOrder">SELECT * FROM orders WHERE id = #{id}</select>\n'
            "  <update id=\"cancel\">UPDATE orders SET state = 'x' WHERE id = #{id}</update>\n"
            "</mapper>\n",
        )
        rows = [c for c in DataExtractor().extract(tmp_path, "demo") if c.role == "consumer"]
        assert [(c.symbol_name, c.line) for c in rows] == [
            ("mybatis:select orders", 3),
            ("mybatis:update orders", 4),
        ]
        assert [(c.meta["namespace"], c.meta["id"]) for c in rows] == [
            ("com.shop.mapper.OrderMapper", "findOrder"),
            ("com.shop.mapper.OrderMapper", "cancel"),
        ]

    def test_sql_only_in_an_included_fragment_is_a_row_without_a_method(
        self, tmp_path: Path
    ) -> None:
        """A fragment a statement includes holds SQL of its own: a row at the
        fragment's line, with no method named."""
        _write(
            tmp_path,
            "OrderMapper.xml",
            '<!DOCTYPE mapper PUBLIC "-//mybatis.org//DTD Mapper 3.0//EN" '
            '"http://mybatis.org/dtd/mybatis-3-mapper.dtd">\n'
            '<mapper namespace="com.shop.mapper.OrderMapper">\n'
            '  <sql id="cols">SELECT * FROM orders</sql>\n'
            '  <sql id="unused">SELECT * FROM archived_orders</sql>\n'
            '  <select id="findOrder"><include refid="cols"/> WHERE id = #{id}</select>\n'
            "</mapper>\n",
        )
        rows = [c for c in DataExtractor().extract(tmp_path, "demo") if c.role == "consumer"]
        assert [(c.symbol_name, c.line) for c in rows] == [("mybatis:select orders", 3)]
        assert "namespace" not in rows[0].meta and "id" not in rows[0].meta

    def test_mybatis_array_annotation(self, tmp_path: Path) -> None:
        _write(
            tmp_path,
            "src/main/java/com/shop/mapper/CustomerMapper.java",
            """package com.shop.mapper;
            public interface CustomerMapper {
                @Update({
                    "UPDATE customers",
                    "SET name = #{name}",
                    "WHERE id = #{id}"
                })
                int update(Customer c);
            }
            """,
        )
        contracts = DataExtractor().extract(tmp_path, "api")
        ids = {c.contract_id for c in contracts if c.role == "consumer"}
        assert ids == {"data::customers"}


class TestDataMatching:
    def test_normalize_contract_id_lowercases(self) -> None:
        assert normalize_contract_id("data::Users") == "data::users"

    def test_edge_kind_is_db(self) -> None:
        assert edge_kind_for_contract_type("data") == "db"

    def test_cross_repo_link(self, tmp_path: Path) -> None:
        backend = tmp_path / "backend"
        worker = tmp_path / "worker"
        _write(backend, "migrations/001.sql", "CREATE TABLE orders (id INT);")
        _write(worker, "jobs/process.py", 'q = "SELECT id FROM orders WHERE done = 0"\n')

        contracts = DataExtractor().extract(backend, "backend")
        contracts += DataExtractor().extract(worker, "worker")
        links = match_contracts(contracts)

        assert len(links) == 1
        link = links[0]
        assert link.contract_type == "data"
        assert link.provider_repo == "backend"
        assert link.consumer_repo == "worker"
        assert link.match_type == "exact"

    def test_same_repo_not_linked(self, tmp_path: Path) -> None:
        repo = tmp_path / "app"
        _write(repo, "schema.sql", "CREATE TABLE orders (id INT);")
        _write(repo, "db.py", 'q = "SELECT id FROM orders WHERE done = 0"\n')
        contracts = DataExtractor().extract(repo, "app")
        assert match_contracts(contracts) == []

    def test_quoting_and_schema_survive_matching(self, tmp_path: Path) -> None:
        backend = tmp_path / "backend"
        worker = tmp_path / "worker"
        _write(backend, "schema.sql", 'CREATE TABLE "public"."Orders" (id INT);')
        _write(worker, "job.py", 'q = "SELECT id FROM orders WHERE x = 1"\n')
        contracts = DataExtractor().extract(backend, "backend")
        contracts += DataExtractor().extract(worker, "worker")
        assert len(match_contracts(contracts)) == 1

    def test_embedded_database_reader_not_linked_across_repos(self, tmp_path: Path) -> None:
        # A table name shared with another repo's server schema is a second
        # database when the reader opens a SQLite file of its own.
        backend = tmp_path / "backend"
        tool = tmp_path / "tool"
        _write(backend, "migrations/001.sql", "CREATE TABLE repos (id INT);")
        _write(
            tool,
            "store.py",
            'import sqlite3\nq = "SELECT id FROM repos WHERE x = 1"\n',
        )
        _write(
            tool,
            "web/db.ts",
            "import Database from 'better-sqlite3';\n"
            "const q = 'SELECT id FROM repos WHERE x = 1';\n",
        )
        consumers = DataExtractor().extract(tool, "tool")
        assert [c.meta.get("embedded") for c in consumers] == ["sqlite", "sqlite"]
        contracts = DataExtractor().extract(backend, "backend") + consumers
        assert match_contracts(contracts) == []

    def test_embedded_database_reader_linked_within_its_repo(self, tmp_path: Path) -> None:
        from repowise.core.workspace.matching.data import accepts

        repo = tmp_path / "app"
        _write(repo, "schema.sql", "CREATE TABLE repos (id INT);")
        _write(repo, "store.py", 'import sqlite3\nq = "SELECT id FROM repos WHERE x = 1"\n')
        contracts = DataExtractor().extract(repo, "app")
        (consumer,) = [c for c in contracts if c.role == "consumer"]
        (provider,) = [c for c in contracts if c.role == "provider"]
        assert consumer.meta.get("embedded") == "sqlite"
        assert accepts(provider, consumer)

    def test_server_database_reader_still_linked_across_repos(self, tmp_path: Path) -> None:
        backend = tmp_path / "backend"
        worker = tmp_path / "worker"
        _write(backend, "migrations/001.sql", "CREATE TABLE repos (id INT);")
        _write(
            worker,
            "job.py",
            'import psycopg\nURL = "postgresql://db/app"\nq = "SELECT id FROM repos WHERE x = 1"\n',
        )
        contracts = DataExtractor().extract(backend, "backend")
        contracts += DataExtractor().extract(worker, "worker")
        assert len(match_contracts(contracts)) == 1

    def test_repo_that_opens_sqlite_in_one_module_keeps_its_tables(self, tmp_path: Path) -> None:
        # The Flask tutorial shape: db.py opens SQLite, auth.py queries it,
        # schema.sql declares it. No other repo reads or owns those tables.
        app = tmp_path / "app"
        server = tmp_path / "server"
        _write(app, "app/db.py", "import sqlite3\n")
        _write(app, "app/auth.py", 'q = "SELECT id FROM user WHERE x = 1"\n')
        _write(app, "app/schema.sql", "CREATE TABLE post (id INT);")
        _write(server, "db/database.sql", "CREATE TABLE user (id INT);")
        _write(server, "db/db.go", 'import _ "github.com/lib/pq"\n')
        _write(server, "models/post.go", 'const q = "SELECT id FROM post WHERE x = 1"\n')
        app_contracts = DataExtractor().extract(app, "app")
        assert {c.meta.get("embedded") for c in app_contracts} == {"sqlite"}
        server_contracts = DataExtractor().extract(server, "server")
        assert len(server_contracts) == 2
        assert all("embedded" not in c.meta for c in server_contracts)
        assert match_contracts(app_contracts + server_contracts) == []

    def test_repo_naming_a_server_database_keeps_the_file_tag(self, tmp_path: Path) -> None:
        # SQLite only as a fallback to DATABASE_URL: the app may run on a shared server.
        app = tmp_path / "app"
        backend = tmp_path / "backend"
        _write(
            app,
            "config.py",
            "URI = os.environ.get('DATABASE_URL', '').replace('postgres://', 'postgresql://')"
            " or 'sqlite:///app.db'\n",
        )
        _write(app, "routes.py", 'q = "SELECT id FROM repos WHERE x = 1"\n')
        _write(backend, "migrations/001.sql", "CREATE TABLE repos (id INT);")
        contracts = DataExtractor().extract(app, "app") + DataExtractor().extract(
            backend, "backend"
        )
        assert len(match_contracts(contracts)) == 1

    def test_repo_engine_reads_server_tokens_in_any_case(self) -> None:
        from repowise.core.workspace.extractors.data.dialect import repo_embedded_engine

        db = "import sqlite3\n"
        assert repo_embedded_engine([db, "x = 1\n"]) == "sqlite"
        assert repo_embedded_engine([db, "'driver' => 'pgsql',\n"]) is None
        assert repo_embedded_engine([db, "const { Pool } = require('pg');\n"]) is None
        assert repo_embedded_engine([db, "# Works with MariaDB too\n"]) is None
        assert repo_embedded_engine(["x = 1\n"]) is None

    def test_embedded_model_not_shared_with_another_repos_schema(self, tmp_path: Path) -> None:
        _write(tmp_path / "api", "db/schema.sql", "CREATE TABLE refunds (id INT);")
        _write(tmp_path / "admin", "config.php", "<?php\n$db = new PDO('sqlite:app.db');\n")
        _write(
            tmp_path / "admin",
            "app/Models/Refund.php",
            _ELOQUENT_HEAD + "class Refund extends Model {}\n",
        )
        contracts = DataExtractor().extract(tmp_path / "api", "api")
        contracts += DataExtractor().extract(tmp_path / "admin", "admin")
        assert match_contracts(contracts) == []


_ELOQUENT_HEAD = "<?php\nnamespace App\\Models;\nuse Illuminate\\Database\\Eloquent\\Model;\n"


def _data(repo: Path, alias: str = "app") -> dict[tuple[str, str], dict]:
    """``(contract_id, framework or client) -> meta`` for *repo*'s data contracts."""
    return {
        (c.contract_id, c.meta.get("framework") or c.meta["client"]): c.meta
        for c in DataExtractor().extract(repo, alias)
    }


class TestLaravelData:
    def test_model_table_follows_the_naming_convention(self, tmp_path: Path) -> None:
        _write(
            tmp_path,
            "app/Models/GuestlistEntry.php",
            _ELOQUENT_HEAD + "class GuestlistEntry extends Model {}\n",
        )
        _write(
            tmp_path,
            "app/Models/User.php",
            "<?php\nuse Illuminate\\Foundation\\Auth\\User as Authenticatable;\n"
            "class User extends Authenticatable {}\n",
        )
        assert set(_data(tmp_path)) == {
            ("data::guestlist_entries", "eloquent"),
            ("data::users", "eloquent"),
        }

    def test_an_explicit_table_wins_over_the_convention(self, tmp_path: Path) -> None:
        _write(
            tmp_path,
            "app/Models/Table.php",
            _ELOQUENT_HEAD
            + "class Table extends Model {\n    protected $table = 'venue_tables';\n}\n",
        )
        assert set(_data(tmp_path)) == {("data::venue_tables", "eloquent")}

    def test_the_convention_needs_eloquent_and_a_concrete_class(self, tmp_path: Path) -> None:
        # Another library's `Model`, and an abstract base, name no table.
        _write(
            tmp_path, "src/Widget.php", "<?php\nuse Acme\\Model;\nclass Widget extends Model {}\n"
        )
        _write(
            tmp_path,
            "app/Models/Base.php",
            _ELOQUENT_HEAD + "abstract class Base extends Model {}\n",
        )
        assert _data(tmp_path) == {}

    def test_migrations_create_and_alter_with_schema_meta(self, tmp_path: Path) -> None:
        _write(
            tmp_path,
            "database/migrations/2024_01_01_000000_create_orders_table.php",
            "<?php\nreturn new class extends Migration {\n"
            "    public function up(): void {\n"
            "        Schema::create('orders', function (Blueprint $t) { $t->id(); });\n"
            "        Schema::connection('audit')->table('order_log', function (Blueprint $t) {});\n"
            "    }\n"
            "    public function down(): void { Schema::dropIfExists('orders'); }\n"
            "};\n",
        )
        found = _data(tmp_path)
        assert found[("data::orders", "laravel-migration")]["schema"] == "create"
        assert found[("data::order_log", "laravel-migration")]["schema"] == "alter"
        assert len(found) == 2

    def test_query_builder_reads_and_writes(self, tmp_path: Path) -> None:
        _write(
            tmp_path,
            "app/Services/Stats.php",
            "<?php\nclass Stats {\n    public function run() {\n"
            "        DB::table('tickets')->where('event_id', 1)->count();\n"
            "        DB::table('event_scan_stats')->updateOrInsert(['id' => 1], ['n' => 2]);\n"
            "        DB::table('audit as a')->insert(['x' => 1]);\n"
            "        DB::table('sessions')->where('old', true)->delete();\n"
            "        DB::table('counters')->increment('hits');\n"
            "    }\n}\n",
        )
        verbs = {cid: meta["verb"] for (cid, _), meta in _data(tmp_path).items()}
        assert verbs == {
            "data::tickets": "select",
            "data::event_scan_stats": "update",
            "data::audit": "insert",
            "data::sessions": "delete",
            "data::counters": "update",
        }

    def test_less_common_spellings(self, tmp_path: Path) -> None:
        _write(
            tmp_path, "app/Models/Seat.php", _ELOQUENT_HEAD + "final class Seat extends Model {}\n"
        )
        _write(
            tmp_path,
            "app/Jobs/Sync.php",
            "<?php\nclass Sync { public function run() {\n"
            "    DB::connection('reporting')->table('rollups')->upsert([], ['id']);\n"
            "    DB::table('scratch')->truncate();\n"
            "    Schema::connection('audit')->create('audit_log', function ($t) {});\n"
            "} }\n",
        )
        found = _data(tmp_path)
        assert ("data::seats", "eloquent") in found
        assert found[("data::rollups", "laravel-db")]["verb"] == "insert"
        assert found[("data::scratch", "laravel-db")]["verb"] == "delete"
        assert found[("data::audit_log", "laravel-migration")]["schema"] == "create"

    def test_a_semicolon_in_a_string_does_not_end_the_statement(self, tmp_path: Path) -> None:
        _write(
            tmp_path,
            "app/Jobs/Purge.php",
            "<?php\nDB::table('tokens')->where('note', 'a;b')->delete();\n",
        )
        assert _data(tmp_path)[("data::tokens", "laravel-db")]["verb"] == "delete"

    def test_a_write_inside_a_callback_is_not_the_outer_statement(self, tmp_path: Path) -> None:
        _write(
            tmp_path,
            "app/Jobs/Backfill.php",
            "<?php\nDB::table('orders')->orderBy('id')->each(function ($o) {\n"
            "    DB::table('ledger')->insert(['order' => $o->id]);\n});\n",
        )
        verbs = {cid: meta["verb"] for (cid, _), meta in _data(tmp_path).items()}
        assert verbs == {"data::orders": "select", "data::ledger": "insert"}

    @pytest.mark.parametrize(
        ("chain", "expected"),
        [
            ("join('users', 'a', '=', 'b')->get()", {("plays", "select"), ("users", "join")}),
            ("leftJoin('users', 'a', '=', 'b')->get()", {("plays", "select"), ("users", "join")}),
            ("rightJoin('users', 'a', '=', 'b')->get()", {("plays", "select"), ("users", "join")}),
            ("crossJoin('users')->get()", {("plays", "select"), ("users", "join")}),
            ("join('users as u', 'a', '=', 'b')->get()", {("plays", "select"), ("users", "join")}),
            (
                "join('users', 'a', 'b')->leftJoin('songs', 'c', 'd')->count()",
                {("plays", "select"), ("users", "join"), ("songs", "join")},
            ),
            (
                "join('users', function ($j) { $j->on('a', 'b'); })->update(['n' => 1])",
                {("plays", "update"), ("users", "join")},
            ),
            ("join('users', 'a', '=', 'b')->delete()", {("plays", "delete"), ("users", "join")}),
            ("join($table, 'a', '=', 'b')->get()", {("plays", "select")}),
            ("join(\"users_$id\", 'a', '=', 'b')->get()", {("plays", "select")}),
            ("join('users_' . $id, 'a', '=', 'b')->get()", {("plays", "select")}),
            ("join(DB::raw('users'), 'a', '=', 'b')->get()", {("plays", "select")}),
            ("joinSub($rows, 'users', 'a', '=', 'b')->get()", {("plays", "select")}),
            ("leftJoinSub($rows, 'users', 'a', '=', 'b')->get()", {("plays", "select")}),
            ("get()->join(', ')", {("plays", "select")}),
            ("pluck('name')->join('users', 'songs')", {("plays", "select")}),
            ("where('a', \"->join('users', 'b')\")->get()", {("plays", "select")}),
            ("get(); $other->join('users', 'a', '=', 'b')", {("plays", "select")}),
        ],
    )
    def test_query_builder_joins(
        self, tmp_path: Path, chain: str, expected: set[tuple[str, str]]
    ) -> None:
        for i, head in enumerate(("DB::table('plays')", "DB::connection('x')->table('plays as p')")):
            root = tmp_path / str(i)
            _write(root, "app/Stats.php", f"<?php\nreturn {head}\n    ->{chain};\n")
            found = DataExtractor().extract(root, "shop")
            assert {(c.meta["table"], c.meta["verb"]) for c in found} == expected

    def test_a_join_in_a_quoted_query_is_not_read(self, tmp_path: Path) -> None:
        _write(
            tmp_path,
            "app/Stats.php",
            "<?php\n$x = run(\"DB::table('plays')\")->join('users', 'a', '=', 'b');\n",
        )
        assert "data::users" not in {cid for cid, _ in _data(tmp_path)}

    def test_an_aliased_eloquent_base_is_missed_not_guessed(self, tmp_path: Path) -> None:
        # Deliberate ceiling: only the framework's own base-class names count.
        _write(
            tmp_path,
            "app/Models/Seat.php",
            "<?php\nuse Illuminate\\Database\\Eloquent\\Model as Eloquent;\nclass Seat extends Eloquent {}\n",
        )
        assert _data(tmp_path) == {}

    def test_a_ddl_create_carries_schema_meta(self, tmp_path: Path) -> None:
        _write(tmp_path, "schema.sql", "CREATE TABLE a (id INT);\nALTER TABLE b ADD COLUMN x INT;")
        found = _data(tmp_path)
        assert found[("data::a", "sql-ddl")]["schema"] == "create"
        assert found[("data::b", "sql-ddl")]["schema"] == "alter"


class TestSharedTables:
    def _extract(self, root: Path, *aliases: str) -> list:
        return [c for a in aliases for c in DataExtractor().extract(root / a, a)]

    def test_a_model_is_linked_to_the_service_owning_the_migration(self, tmp_path: Path) -> None:
        _write(
            tmp_path / "api",
            "database/migrations/2024_create_events.php",
            "<?php\nSchema::create('events', function ($t) {});\n",
        )
        _write(
            tmp_path / "api",
            "app/Models/Event.php",
            _ELOQUENT_HEAD + "class Event extends Model {}\n",
        )
        _write(
            tmp_path / "admin",
            "app/Models/Event.php",
            _ELOQUENT_HEAD + "class Event extends Model {}\n",
        )
        links = match_contracts(self._extract(tmp_path, "admin", "api"))
        assert [
            (k.consumer_repo, k.consumer_file, k.provider_repo, k.provider_file) for k in links
        ] == [
            ("admin", "app/Models/Event.php", "api", "database/migrations/2024_create_events.php")
        ]
        assert links[0].contract_type == "data"

    def test_models_alone_say_nothing(self, tmp_path: Path) -> None:
        # Nobody defines the schema, so nothing says whose table it is.
        for alias in ("a", "b"):
            _write(
                tmp_path / alias,
                "app/Models/Venue.php",
                _ELOQUENT_HEAD + "class Venue extends Model {}\n",
            )
        assert match_contracts(self._extract(tmp_path, "a", "b")) == []

    def test_two_apps_migrating_one_table_name_are_not_linked(self, tmp_path: Path) -> None:
        # Every stock Laravel app creates `users`; two of them are two databases.
        for alias in ("shop", "blog"):
            _write(
                tmp_path / alias,
                "database/migrations/0001_create_users_table.php",
                "<?php\nSchema::create('users', function ($t) {});\n",
            )
            _write(
                tmp_path / alias,
                "app/Models/User.php",
                _ELOQUENT_HEAD + "class User extends Model {}\n",
            )
        assert match_contracts(self._extract(tmp_path, "shop", "blog")) == []

    def test_an_alter_only_owner_still_owns(self, tmp_path: Path) -> None:
        _write(tmp_path / "api", "db/002.sql", "ALTER TABLE seats ADD COLUMN row INT;")
        _write(
            tmp_path / "admin",
            "app/Models/Seat.php",
            _ELOQUENT_HEAD + "class Seat extends Model {}\n",
        )
        links = match_contracts(self._extract(tmp_path, "admin", "api"))
        assert [(k.consumer_repo, k.provider_repo) for k in links] == [("admin", "api")]

    def test_one_service_declaring_twice_shares_nothing(self, tmp_path: Path) -> None:
        _write(tmp_path / "api", "db/schema.sql", "CREATE TABLE zones (id INT);")
        _write(
            tmp_path / "api",
            "app/Models/Zone.php",
            _ELOQUENT_HEAD + "class Zone extends Model {}\n",
        )
        assert match_contracts(self._extract(tmp_path, "api")) == []

    def test_readers_and_models_both_link(self, tmp_path: Path) -> None:
        # The shared-table pass adds to the exact pass; it does not replace it.
        _write(tmp_path / "api", "db/schema.sql", "CREATE TABLE refunds (id INT);")
        _write(
            tmp_path / "admin",
            "app/Models/Refund.php",
            _ELOQUENT_HEAD + "class Refund extends Model {}\n",
        )
        _write(tmp_path / "worker", "job.py", 'q = "SELECT id FROM refunds WHERE x = 1"\n')
        links = match_contracts(self._extract(tmp_path, "api", "admin", "worker"))
        assert sorted((k.consumer_repo, k.provider_repo) for k in links) == [
            ("admin", "api"),
            ("worker", "admin"),
            ("worker", "api"),
        ]


class TestQualifiedTableConsumers:
    """A ``schema.table`` consumer meets a bare ``table`` provider (#4170)."""

    def test_qualified_consumer_links_to_the_one_repos_bare_table(self, tmp_path: Path) -> None:
        backend = tmp_path / "backend"
        worker = tmp_path / "worker"
        _write(
            backend,
            "app/models.py",
            'class Owner(Base):\n    __tablename__ = "owners"\n',
        )
        _write(worker, "jobs/process.py", 'q = "SELECT id FROM core.owners WHERE done = 0"\n')

        contracts = DataExtractor().extract(backend, "backend")
        contracts += DataExtractor().extract(worker, "worker")
        links = match_contracts(contracts)

        assert [(k.provider_repo, k.consumer_repo, k.strategy) for k in links] == [
            ("backend", "worker", "exact_id")
        ]

    def test_qualified_consumer_stays_unlinked_when_two_repos_declare_the_bare_name(
        self, tmp_path: Path
    ) -> None:
        # Two repos with `owners` are two tables far more often than one.
        for alias in ("backend", "admin"):
            _write(
                tmp_path / alias,
                "app/models.py",
                'class Owner(Base):\n    __tablename__ = "owners"\n',
            )
        _write(tmp_path / "worker", "job.py", 'q = "SELECT id FROM core.owners WHERE x = 1"\n')

        contracts = (
            DataExtractor().extract(tmp_path / "backend", "backend")
            + DataExtractor().extract(tmp_path / "admin", "admin")
            + DataExtractor().extract(tmp_path / "worker", "worker")
        )
        assert match_contracts(contracts) == []

    def test_qualified_consumer_keeps_its_qualified_provider_only(self, tmp_path: Path) -> None:
        # `core.owners` exists as such in one repo; a bare `owners` model in
        # another is not the table this consumer reads.
        backend = tmp_path / "backend"
        admin = tmp_path / "admin"
        worker = tmp_path / "worker"
        _write(
            backend,
            "alembic/versions/abc_init.py",
            'def upgrade():\n    op.create_table("owners", sa.Column("id"), schema="core")\n',
        )
        _write(
            admin,
            "app/models.py",
            'class Owner(Base):\n    __tablename__ = "owners"\n',
        )
        _write(worker, "job.py", 'q = "SELECT id FROM core.owners WHERE x = 1"\n')

        contracts = (
            DataExtractor().extract(backend, "backend")
            + DataExtractor().extract(admin, "admin")
            + DataExtractor().extract(worker, "worker")
        )
        links = match_contracts(contracts)
        assert [(k.provider_repo, k.consumer_repo) for k in links] == [("backend", "worker")]

    def test_op_execute_view_links_a_qualified_consumer(self, tmp_path: Path) -> None:
        api = tmp_path / "api"
        worker = tmp_path / "worker"
        _write(
            api,
            "alembic/versions/abc_views.py",
            "def upgrade():\n"
            '    op.execute("CREATE VIEW core.active_users AS SELECT id FROM users")\n',
        )
        _write(worker, "job.py", 'q = "SELECT id FROM core.active_users WHERE x = 1"\n')

        contracts = DataExtractor().extract(api, "api") + DataExtractor().extract(worker, "worker")
        links = match_contracts(contracts)
        assert [(k.provider_repo, k.consumer_repo) for k in links] == [("api", "worker")]

    def test_mybatis_nested_fragment_includes_keep_their_tables(self, tmp_path: Path) -> None:
        _write(
            tmp_path,
            "src/main/resources/OrderMapper.xml",
            '<!DOCTYPE mapper PUBLIC "-//mybatis.org//DTD Mapper 3.0//EN" '
            '"http://mybatis.org/dtd/mybatis-3-mapper.dtd">\n'
            '<mapper namespace="com.shop.OrderMapper">\n'
            '  <sql id="inner">SELECT * FROM audit_log</sql>\n'
            '  <sql id="outer">SELECT * FROM orders <include refid="inner"/></sql>\n'
            '  <select id="findOrder">SELECT * <include refid="outer"/></select>\n'
            "</mapper>\n",
        )
        contracts = DataExtractor().extract(tmp_path, "backend")
        ids = {c.contract_id for c in contracts if c.role == "consumer"}
        assert ids == {"data::orders", "data::audit_log"}

    def test_insert_or_conflict_and_ignore_clauses_extracted_while_prose_ignored(
        self, tmp_path: Path
    ) -> None:
        _write(
            tmp_path,
            "store.py",
            """
def save(db, k, v):
    db.execute("INSERT OR IGNORE INTO settings (k, v) VALUES (?, ?)", (k, v))

def replace(db, k, v):
    db.execute("INSERT OR REPLACE INTO cache (k, v) VALUES (?, ?)", (k, v))

def mysql_ins(db, k, v):
    db.execute("INSERT IGNORE INTO audit_log (k, v) VALUES (?, ?)", (k, v))

def templated(db, val):
    db.execute(f"INSERT OR IGNORE INTO queue (v) VALUES ({val})")

def prose():
    return "insert or update into the list"

def prose_with_brackets():
    return "Insert or update into list (sorted)"
""",
        )
        contracts = DataExtractor().extract(tmp_path, "demo")
        assert [(c.role, c.contract_id) for c in contracts] == [
            ("consumer", "data::settings"),
            ("consumer", "data::cache"),
            ("consumer", "data::audit_log"),
            ("consumer", "data::queue"),
        ]


def test_a_long_blank_after_an_open_entity_call_is_read_in_time(tmp_path: Path) -> None:
    _write(
        tmp_path,
        "Db.cs",
        "class Db : DbContext { void OnModelCreating(ModelBuilder b) {\n"
        'b.Entity<Post>().ToTable("Posts");\nb.Entity<Tag>(' + " " * 64_000 + "\n; } }\n",
    )
    started = time.perf_counter()
    found = DataExtractor().extract(tmp_path, "app")
    assert time.perf_counter() - started < 20  # 0.1 s; a minute when two blanks overlap
    assert "posts" in {c.contract_id.rpartition("::")[2] for c in found}

"""Go literal SQL statement sites (``database/sql``, ``lib/pq``, ``pgx``, ``sqlx``).

Statements are written as ``pg_stat_statements`` stores what ``lib/pq``
sends (the text as written, values as ``$n``). Each case pins which function
the join names, or that it names none when the text may be sent elsewhere.
"""

from __future__ import annotations

import re

from repowise.core.evidence.statement_join import match_statement, statement_shape
from repowise.core.workspace.statement_sites import _touches, attach_functions, read_sites

GO_MOD = "module example.com/app\n\ngo 1.22\n\nrequire github.com/lib/pq v1.10.9\n"
LIST = "SELECT e.id, e.title FROM entries e WHERE e.user_id=$1 ORDER BY e.id DESC LIMIT $2"
ONE = "SELECT id, title FROM entries WHERE id = $1"
MARK = "UPDATE entries SET status=$1 WHERE id=$2"

_FN_RE = re.compile(r"^func\s+(?:\(\w+\s+\*?(\w+)\)\s*)?(\w+)")


def _spans(texts: dict[str, str]) -> dict[str, list[tuple[int, int, str]]]:
    """Top-level functions and methods, each to the line before the next one."""
    spans: dict[str, list[tuple[int, int, str]]] = {}
    for path, text in texts.items():
        if not path.endswith(".go"):
            continue
        lines = text.splitlines()
        heads = []
        for i, line in enumerate(lines):
            m = _FN_RE.match(line)
            if m:
                heads.append((i + 1, "::".join(p for p in m.groups() if p)))
        for k, (start, name) in enumerate(heads):
            end = heads[k + 1][0] - 1 if k + 1 < len(heads) else len(lines)
            spans.setdefault(path, []).append((start, end, f"{path}::{name}"))
    return spans


def _issuer(
    code: str | dict[str, str], statement: str, go_mod: str = GO_MOD
) -> tuple[str | None, str | None]:
    texts = {"store/q.go": code} if isinstance(code, str) else dict(code)
    texts["go.mod"] = go_mod
    sites = attach_functions(read_sites(texts), _spans(texts))
    match = match_statement(statement_shape(statement), sites)
    return match.issuer, match.symbol_id


def test_a_raw_string_sent_where_it_is_written_names_its_function() -> None:
    code = """package store

func (s *Storage) Entry(id int64) error {
	query := `SELECT id, title FROM entries WHERE id = $1`
	return s.db.QueryRow(query, id).Scan(&e.ID, &e.Title)
}

func (s *Storage) Mark(id int64) error {
	_, err := s.db.Exec("UPDATE entries SET status=$1 WHERE id=$2", "read", id)
	return err
}
"""
    assert _issuer(code, ONE) == ("function", "store/q.go::Storage::Entry")
    assert _issuer(code, MARK) == ("function", "store/q.go::Storage::Mark")


def test_text_glued_and_formatted_in_the_function_names_it() -> None:
    code = """package store

func (b *Builder) fetch(withCount bool) error {
	count := ""
	query := `
		SELECT
			` + count + `
			e.id, e.title
		FROM entries e
		WHERE %s %s
	`
	query = fmt.Sprintf(query, b.condition(), b.sorting())
	query += " LIMIT 10"
	rows, err := b.store.db.Query(query, b.args...)
	return err
}
"""
    assert _issuer(code, LIST) == ("function", "store/q.go::Builder::fetch")


def test_a_package_constant_is_sent_where_it_is_read() -> None:
    code = """package store

const entryQuery = `SELECT id, title FROM entries WHERE id = $1`

func (s *Storage) Entry(ctx context.Context, id int64) error {
	return s.db.QueryRowContext(ctx, entryQuery, id).Scan(&e.ID)
}
"""
    assert _issuer(code, ONE) == ("function", "store/q.go::Storage::Entry")


def test_a_constant_read_by_two_functions_names_neither() -> None:
    code = """package store

const entryQuery = `SELECT id, title FROM entries WHERE id = $1`

func (s *Storage) Entry(id int64) error {
	return s.db.QueryRow(entryQuery, id).Scan(&e.ID)
}

func (s *Storage) Other(id int64) error {
	return s.db.QueryRow(entryQuery, id).Scan(&e.ID)
}
"""
    assert _issuer(code, ONE)[0] == "ambiguous"


def test_a_constant_read_at_package_level_names_nothing() -> None:
    code = """package store

const entryQuery = `SELECT id, title FROM entries WHERE id = $1`

var queries = map[string]string{"entry": entryQuery}

func (s *Storage) Entry(id int64) error {
	return s.db.QueryRow(entryQuery, id).Scan(&e.ID)
}
"""
    assert _issuer(code, ONE)[0] == "ambiguous"


def test_a_constant_of_another_package_is_read_through_its_name() -> None:
    texts = {
        "queries/q.go": "package queries\n\nconst Entry = `SELECT id, title FROM entries WHERE id = $1`\n",
        "store/s.go": """package store

import (
	qs "example.com/app/queries"
)

func (s *Storage) Entry(id int64) error {
	return s.db.QueryRow(qs.Entry, id).Scan(&e.ID)
}
""",
    }
    assert _issuer(texts, ONE) == ("function", "store/s.go::Storage::Entry")


def test_a_returned_text_is_sent_from_its_caller_so_names_nothing() -> None:
    code = """package store

func entrySQL() string {
	return `SELECT id, title FROM entries WHERE id = $1`
}

func (s *Storage) Entry(id int64) error {
	return s.db.QueryRow(entrySQL(), id).Scan(&e.ID)
}
"""
    assert _issuer(code, ONE)[0] == "ambiguous"


def test_a_prepared_statement_runs_where_it_is_kept_so_names_nothing() -> None:
    code = """package store

func New(db *sql.DB) *Storage {
	s := &Storage{}
	s.entry, _ = db.Prepare(`SELECT id, title FROM entries WHERE id = $1`)
	return s
}
"""
    assert _issuer(code, ONE)[0] == "ambiguous"


def test_a_text_stored_in_a_field_names_nothing() -> None:
    code = """package store

func New() *Storage {
	s := &Storage{}
	s.entryQuery = `SELECT id, title FROM entries WHERE id = $1`
	return s
}
"""
    assert _issuer(code, ONE)[0] == "ambiguous"


def test_a_text_handed_to_a_repo_helper_names_nothing() -> None:
    code = """package store

func (s *Storage) fetch(query string, args ...any) error {
	_, err := s.db.Query(query, args...)
	return err
}

func (s *Storage) Entry(id int64) error {
	return s.fetch(`SELECT id, title FROM entries WHERE id = $1`, id)
}
"""
    assert _issuer(code, ONE)[0] == "ambiguous"


def test_a_repo_method_named_like_a_send_names_nothing() -> None:
    code = """package store

func (d *DB) Query(query string, args ...any) (*sql.Rows, error) {
	return d.inner.Query(query, args...)
}

func (s *Storage) Entry(id int64) error {
	_, err := s.db.Query(`SELECT id, title FROM entries WHERE id = $1`, id)
	return err
}
"""
    assert _issuer(code, ONE)[0] == "ambiguous"


def test_a_text_built_in_a_strings_builder_names_nothing() -> None:
    code = """package store

func (s *Storage) Entry(id int64) error {
	var b strings.Builder
	b.WriteString(`SELECT id, title FROM entries WHERE id = $1`)
	_, err := s.db.Query(b.String(), id)
	return err
}
"""
    assert _issuer(code, ONE)[0] == "ambiguous"


def test_a_sqlx_rebind_keeps_the_text_in_its_function() -> None:
    code = """package store

func (s *Storage) Entry(id int64) error {
	query := s.db.Rebind(`SELECT id, title FROM entries WHERE id = ?`)
	return s.db.Get(&e, query, id)
}
"""
    assert _issuer(code, ONE) == ("function", "store/q.go::Storage::Entry")


def test_a_module_requiring_an_orm_names_none_of_its_texts() -> None:
    code = """package store

func (s *Storage) Entry(id int64) error {
	_, err := s.db.Query(`SELECT id, title FROM entries WHERE id = $1`, id)
	return err
}
"""
    go_mod = GO_MOD + "require gorm.io/gorm v1.25.0\n"
    assert _issuer(code, ONE) == ("function", "store/q.go::Storage::Entry")
    # Its texts may be sent from anywhere the library sends them.
    assert _issuer(code, ONE, go_mod)[0] == "ambiguous"


def test_a_sql_file_in_the_module_may_send_the_statement() -> None:
    texts = {
        "store/q.go": """package store

func (s *Storage) Entry(id int64) error {
	_, err := s.db.Query(`SELECT id, title FROM entries WHERE id = $1`, id)
	return err
}
""",
        "store/queries/entry.sql": "-- name: entry\nSELECT id, title FROM entries WHERE id = $1;\n",
    }
    assert _issuer(texts, ONE)[0] == "ambiguous"


def test_go_without_a_go_mod_and_test_files_issue_nothing_here() -> None:
    texts = {
        "store/q.go": 'package store\n\nfunc F() { db.Query("SELECT id, title FROM entries WHERE id = $1") }\n'
    }
    sites = read_sites(texts)
    assert sites == []


def test_two_values_of_one_constant_name_name_neither_function() -> None:
    texts = {
        "store/q_pg.go": "package store\n\nconst entryQuery = `SELECT id, title FROM entries WHERE id = $1`\n",
        "store/q_lite.go": "package store\n\nconst entryQuery = `SELECT id, title FROM entries WHERE id = ?`\n",
        "store/s.go": """package store

func (s *Storage) Entry(id int64) error {
	return s.db.QueryRow(entryQuery, id).Scan(&e.ID)
}

func (s *Storage) Other(id int64) error {
	_, err := s.db.Query(`SELECT id, title FROM entries WHERE id = $1 AND 1=1`, id)
	return err
}
""",
    }
    assert _issuer(texts, ONE)[0] == "ambiguous"


def test_a_local_shadowing_a_constant_is_not_the_constant() -> None:
    code = """package store

const entryQuery = `SELECT id, title FROM entries WHERE id = $1`

func (s *Storage) Entry(entryQuery string, id int64) error {
	return s.db.QueryRow(entryQuery, id).Scan(&e.ID)
}
"""
    # The constant is read by no function, so it stays a site no function holds.
    assert _issuer(code, ONE)[0] == "ambiguous"


def test_a_changed_go_file_or_go_mod_refreshes_the_sites(tmp_path) -> None:
    (tmp_path / "store").mkdir()
    (tmp_path / "store" / "new.go").write_text(
        "package store\n\nfunc F() { db.Query(`SELECT a FROM t`) }\n"
    )
    (tmp_path / "store" / "plain.go").write_text("package store\n\nfunc G() {}\n")
    used = {"files": ["store/q.go"], "names": [], "go": ["module"]}
    assert _touches(tmp_path, ["store/q.go"], used)
    assert _touches(tmp_path, ["go.mod"], used)
    assert _touches(tmp_path, ["store/new.go"], used)
    assert not _touches(tmp_path, ["store/plain.go"], used)


def test_a_new_sql_file_beside_a_go_module_refreshes_the_sites(tmp_path) -> None:
    used = {"files": ["store/q.go"], "names": [], "go": ["module"]}
    assert _touches(tmp_path, ["store/queries/new.sql"], used)
    assert not _touches(tmp_path, ["store/queries/new.sql"], {"files": [], "names": []})


def _named(code: str | dict[str, str], statement: str = ONE) -> bool:
    return _issuer(code, statement)[0] == "function"


def test_a_package_variable_set_in_one_function_names_nothing() -> None:
    code = """package store

var listSQL string

func Init() { listSQL = `SELECT id, title FROM entries WHERE id = $1` }

func List() { db.Query(listSQL, 1) }
"""
    assert not _named(code)


def test_a_named_result_or_a_closure_that_leaves_names_nothing() -> None:
    result = """package store

func Build() (q string) {
	q = `SELECT id, title FROM entries WHERE id = $1`
	return
}
"""
    closure = """package store

func Build() func(*sql.DB) {
	query := `SELECT id, title FROM entries WHERE id = $1`
	return func(db *sql.DB) { db.Query(query, 1) }
}
"""
    assert not _named(result)
    assert not _named(closure)


def test_a_closure_run_where_it_is_written_keeps_its_function() -> None:
    called = """package store

func (s *Storage) Entry(id int64) {
	go func() {
		s.db.Query(`SELECT id, title FROM entries WHERE id = $1`, id)
	}()
}
"""
    handed = """package store

func Register(id int64) {
	save(func() { db.Query(`SELECT id, title FROM entries WHERE id = $1`, id) })
}
"""
    assert _issuer(called, ONE) == ("function", "store/q.go::Storage::Entry")
    assert not _named(handed)


def test_a_text_never_sent_or_overwritten_names_nothing() -> None:
    discard = """package store

func Discard() { _ = "SELECT id, title FROM entries WHERE id = $1" }
"""
    overwrite = """package store

func Overwrite(db *sql.DB) {
	q := "SELECT id, title FROM entries WHERE id = $1"
	q = "SELECT id FROM audit"
	db.Query(q)
}
"""
    assert not _named(discard)
    assert not _named(overwrite)


def test_a_text_passed_as_a_bind_value_is_not_sent() -> None:
    code = """package store

func Log(db *sql.DB) {
	db.Exec("INSERT INTO audit(msg) VALUES ($1)", "SELECT id, title FROM entries WHERE id = $1")
}
"""
    assert not _named(code)


def test_a_call_that_may_rewrite_the_text_names_nothing() -> None:
    code = """package store

func Wrong(db *sql.DB) {
	db.Query(strings.ReplaceAll("SELECT id, title FROM entries WHERE id = $1", "entries", "audit"), 1)
}
"""
    assert not _named(code)


def test_text_glued_to_the_table_or_before_the_verb_names_nothing() -> None:
    glued = """package store

func Wrong(db *sql.DB, suffix string) {
	q := "SELECT id, title FROM entries"
	q += suffix
	db.Query(q)
}
"""
    before = """package store

func Wrong(db *sql.DB, cte string) {
	db.Query(cte + "SELECT id, title FROM entries WHERE id = $1")
}
"""
    spaced = """package store

func List(db *sql.DB) {
	q := "SELECT id, title FROM entries"
	q += " WHERE id = $1"
	db.Query(q, 1)
}
"""
    assert _issuer(glued, ONE)[1] is None
    assert not _named(before)
    assert _issuer(spaced, ONE) == ("function", "store/q.go::List")


def test_a_local_struct_field_is_not_a_package_constant() -> None:
    texts = {
        "queries/q.go": """package queries

const Entry = `SELECT id, title FROM entries WHERE id = $1`
""",
        "store/s.go": """package store

func Wrong(db *sql.DB) {
	queries := struct{ Entry string }{Entry: "SELECT id FROM audit"}
	db.Query(queries.Entry)
}
""",
    }
    assert not _named(texts)


def test_a_package_named_unlike_its_directory_is_read_through_its_import() -> None:
    texts = {
        "db/q.go": """package postgres

const Entry = `SELECT id, title FROM entries WHERE id = $1`

func B(db *sql.DB) { db.Query(Entry, 1) }
""",
        "svc/s.go": """package svc

import "example.com/app/db"

func A(d *sql.DB) { d.Query(postgres.Entry, 1) }
""",
    }
    assert not _named(texts)


def test_a_nested_module_writing_sql_from_code_keeps_its_texts_open() -> None:
    texts = {
        "a.go": """package app

func B(db *sql.DB) { db.Query(`SELECT id, title FROM entries WHERE id = $1`, 1) }
""",
        "sub/go.mod": "module example.com/sub\n\nrequire gorm.io/gorm v1.25.0\n",
        "sub/s.go": """package sub

func C(db *sql.DB) { db.Query(`SELECT id, title FROM entries WHERE id = $1`, 1) }
""",
    }
    assert not _named(texts)


def test_a_call_with_no_from_is_still_read_as_a_competing_sender() -> None:
    texts = {
        "run.go": """package app

func Run(db *sql.DB) { db.Exec("SELECT refresh_totals()") }
""",
        "admin.go": """package app

func Admin(db *sql.DB) {
	db.Exec("SELECT refresh_totals()")
	db.Exec("UPDATE entries SET id = 1")
}
""",
    }
    assert _issuer(texts, "SELECT refresh_totals()")[0] == "ambiguous"


def test_a_new_send_wrapper_refreshes_the_sites(tmp_path) -> None:
    (tmp_path / "wrapper.go").write_text(
        "package app\n\nfunc (w Wrapper) Query(q string) { w.db.Query(q) }\n"
    )
    used = {"files": ["a.go"], "names": [], "go": ["module"]}
    assert _touches(tmp_path, ["wrapper.go"], used)
    assert _touches(tmp_path, ["gone.go"], {**used, "sends": ["Query"]})


def test_a_constant_declared_in_the_function_is_its_own_text() -> None:
    code = """package store

func (d *DB) Size(ctx context.Context) error {
	const q = `SELECT pg_database_size(current_database())`
	return d.db.QueryRowContext(ctx, q).Scan(&size)
}
"""
    statement = "SELECT pg_database_size(current_database())"
    assert _issuer(code, statement) == ("function", "store/q.go::DB::Size")


CALL = "SELECT refresh_totals()"


def test_a_module_that_prepares_statements_names_nothing() -> None:
    code = """package store

func New(db *sql.DB) { stmt, _ = db.Prepare(`SELECT a FROM t WHERE id = $1`) }

func F(s *sql.Stmt) { s.Exec("SELECT refresh_totals()") }
"""
    assert not _named(code, CALL)


def test_a_package_variable_set_elsewhere_names_nothing() -> None:
    code = """package store

var q = "SELECT refresh_totals()"

func init() { q = "SELECT other_totals()" }

func F(db *sql.DB) { db.Exec(q) }
"""
    assert not _named(code, CALL)


def test_a_local_of_an_inner_block_is_not_the_name_read_after_it() -> None:
    code = """package store

func F(db *sql.DB) {
	{
		q := "SELECT refresh_totals()"
		if q == "" {
			return
		}
	}
	db.Exec(q)
}
"""
    assert not _named(code, CALL)


def test_a_type_switch_variable_is_not_an_imported_package() -> None:
    texts = {
        "queries/q.go": """package queries

const Entry = `SELECT id, title FROM entries WHERE id = $1`
""",
        "store/s.go": """package store

import "example.com/app/queries"

func F(db *sql.DB, v any) {
	switch queries := v.(type) {
	case struct{ Entry string }:
		db.Exec(queries.Entry)
	}
}
""",
    }
    assert not _named(texts)


def test_a_repo_function_named_like_a_keeping_call_names_nothing() -> None:
    code = """package store

func Rebind(string) string { return "SELECT other_totals()" }

func F(db *sql.DB) { db.Exec(Rebind("SELECT refresh_totals()")) }
"""
    assert not _named(code, CALL)


def test_a_comment_before_the_verb_still_reads_the_file() -> None:
    texts = {
        "a.go": 'package app\n\nfunc A(db *sql.DB) { db.Exec("SELECT refresh_totals()") }\n',
        "b.go": 'package app\n\nfunc B(db *sql.DB) { db.Exec("/* cache */ SELECT refresh_totals()") }\n',
    }
    assert _issuer(texts, CALL)[0] == "ambiguous"


def test_a_commented_send_wrapper_is_still_a_repo_function() -> None:
    code = """package store

func /* forward */ (w Wrap) Query(q string) { w.db.Query(q) }

func F(w Wrap) { w.Query("SELECT refresh_totals()") }
"""
    assert not _named(code, CALL)


def test_a_message_that_opens_with_a_sql_verb_is_no_statement() -> None:
    code = """package store

func (s *Storage) Mark(id int64) error {
	s.doc("Update an existing entry")
	_, err := s.db.Exec("UPDATE entries SET status=$1 WHERE id=$2", "read", id)
	return err
}
"""
    sites = read_sites({"store/q.go": code, "go.mod": GO_MOD})
    assert [s.name for s in sites] == ["entries"]

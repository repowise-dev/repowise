"""Queries captured one call at a time from pg_stat_statements, TypeORM 0.3.31, PostgreSQL 19."""

from __future__ import annotations

from pathlib import Path

import pytest

from repowise.core.evidence.statement_join import match_statement, statement_shape
from repowise.core.workspace.statement_sites import (
    _repo_texts,
    _touches,
    attach_functions,
    read_sites,
)

ENTITY = """
@Entity("users")
export class User {
  @PrimaryGeneratedColumn() id!: number;
  @Column() email!: string;
  @Column({name: "full_name", nullable: true}) name!: string;
}
"""
SELECT = 'SELECT "User"."id" AS "User_id", "User"."email" AS "User_email", "User"."full_name" AS "User_full_name" FROM "users" "User"'
EMAIL = SELECT + ' WHERE (("User"."email" = $1))'
BY_ID = SELECT + ' WHERE (("User"."id" = $1)) LIMIT $2'
COUNT = 'SELECT COUNT($2) AS "cnt" FROM "users" "User" WHERE (("User"."email" = $1))'
INSERT = 'INSERT INTO "users"("email", "full_name") VALUES ($1, DEFAULT) RETURNING "id"'
UPDATE = 'UPDATE "users" SET "full_name" = $1 WHERE "email" = $2'
DELETE = 'DELETE FROM "users" WHERE "id" = $1'
BUILDER = 'SELECT "u"."id" AS "u_id", "u"."email" AS "u_email", "u"."full_name" AS "u_full_name" FROM "users" "u" WHERE "u"."email" = $1'


def _issuer(code: str, sql: str, entities: str = ENTITY) -> str | None:
    texts = {"model.ts": entities, "q.ts": code}
    spans = {
        "q.ts": [
            (i, i, line.split("function ")[1].split("(")[0])
            for i, line in enumerate(code.splitlines(), 1)
            if line.startswith("function ")
        ]
    }
    shape = statement_shape(sql)
    assert shape is not None
    result = match_statement(shape, attach_functions(read_sites(texts), spans))
    return result.symbol_id or result.issuer


CALLS = """
const repo = ds.getRepository(User);
function byEmail(email) { return ds.getRepository(User).find({where: {email}}); }
function byId(id) { return repo.findOneBy({id}); }
function total(email) { return ds.manager.count(User, {where: {email}}); }
function add(email) { return repo.insert({email}); }
function rename(email, name) { return repo.update({email}, {name}); }
function remove(id) { return ds.manager.delete(User, {id}); }
"""


@pytest.mark.parametrize(
    ("sql", "expected"),
    [
        (EMAIL, "byEmail"),
        (BY_ID, "byId"),
        (COUNT, "total"),
        (INSERT, "add"),
        (UPDATE, "rename"),
        (DELETE, "remove"),
    ],
)
def test_repository_and_manager_statements(sql: str, expected: str) -> None:
    assert _issuer(CALLS, sql) == expected


def test_save_can_check_for_an_existing_row_before_writing() -> None:
    code = "function persist(repo: Repository<User>, id, name) { return repo.save({id, name}); }"
    assert _issuer(code, SELECT + ' WHERE "User"."id" IN ($1)') == "persist"
    assert _issuer(code, 'UPDATE "users" SET "full_name" = $1 WHERE "id" IN ($2)') == "persist"
    assert _issuer(code, INSERT) == "persist"


def test_builder_requires_a_complete_chain() -> None:
    code = """function lookup(email) { return ds.getRepository(User).createQueryBuilder('u')
      .where('u.email = :email', {email}).getMany(); }"""
    assert _issuer(code, BUILDER) == "lookup"
    assert _issuer(CALLS + code, EMAIL) == "ambiguous"


@pytest.mark.parametrize(
    "other",
    [
        "repo.findBy({email})",
        "repo.findOne({where: {email}})",
        "repo.find(options)",
        "repo.find({where: {...criteria}})",
        "repo.find({select: fields})",
        "repo.createQueryBuilder('u').custom().getMany()",
        "repo.createQueryBuilder('u')",
        "source.getRepository(dynamic()).find()",
        "manager.findBy(User, {email})",
        "ds.query('SELECT id, email, full_name FROM users WHERE email = $1', [email])",
    ],
)
def test_unresolved_and_competing_sites_prevent_a_wrong_join(other: str) -> None:
    assert _issuer(CALLS + "function other() { return " + other + "; }", EMAIL) == "ambiguous"


def test_relations_keep_both_tables_open() -> None:
    entities = """
    @Entity() class APIKey { @PrimaryGeneratedColumn() id: number;
       @ManyToOne(() => User) owner: User; }
    @Entity('users') class User { @PrimaryGeneratedColumn() id: number;
       @OneToMany(() => APIKey, key => key.owner) keys: APIKey[]; }
    """
    sites = read_sites(
        {"models.ts": entities, "q.js": "ds.getRepository(User).find({relations: {keys: true}})"}
    )
    assert {(s.name, s.via) for s in sites} == {("users", "open"), ("api_key", "open")}


def test_projection_includes_hydration_key_and_implicit_relation_column() -> None:
    entities = (
        """
@Entity("posts") class Post {
  @PrimaryGeneratedColumn() id: number;
  @Column() title: string;
  @ManyToOne(() => User) author: User;
}
"""
        + ENTITY
    )
    code = """
function posts(title) { return ds.getRepository(Post).findBy({title}); }
function names(email) { return ds.manager.find(User, {select: {name: true}, where: {email}}); }
"""
    posts = 'SELECT "Post"."id" AS "Post_id", "Post"."title" AS "Post_title", "Post"."authorId" AS "Post_authorId" FROM "posts" "Post" WHERE (("Post"."title" = $1))'
    names = 'SELECT "User"."full_name" AS "User_full_name", "User"."id" AS "User_id" FROM "users" "User" WHERE (("User"."email" = $1))'
    assert _issuer(code, posts, entities) == "posts"
    assert _issuer(code, names, entities) == "names"
    assert _issuer(code, EMAIL, entities) is None


def test_scoped_repository_injection_and_shadowing() -> None:
    code = """
    class Users {
      constructor(@InjectRepository(User) private repo: Repository<User>) {}
      load(email: string) { return this.repo.findBy({email}); }
    }
    function unrelated(repo: string[]) { return repo.find(x => x); }
    // ds.getRepository(User).findBy({email})
    """
    sites = read_sites({"models.ts": ENTITY, "q.ts": code})
    assert [(s.name, s.line, s.via) for s in sites] == [("users", 4, "model")]


def test_duplicate_entity_names_are_not_resolved_by_file_order() -> None:
    models = ENTITY + "\n@Entity('customers') class User { @Column() email: string; }"
    assert _issuer(CALLS, EMAIL, models) == "ambiguous"


def test_checkout_without_prisma_and_incremental_changes(tmp_path: Path) -> None:
    (tmp_path / "user.entity.ts").write_text(ENTITY)
    (tmp_path / "q.ts").write_text(CALLS)
    inputs: dict[str, list[str]] = {}
    assert _touches(tmp_path, ["user.entity.ts"], {})
    assert read_sites(_repo_texts(tmp_path), inputs)
    (tmp_path / "new.js").write_text("ds.getRepository(User).find()")
    assert _touches(tmp_path, ["new.js"], inputs)
    (tmp_path / "user.entity.ts").unlink()
    assert _touches(tmp_path, ["user.entity.ts"], inputs)
    assert not read_sites(_repo_texts(tmp_path))


def test_manager_alias_and_repository_reassignment() -> None:
    code = """
const em = ds.manager;
function read(email) { return em.findBy(User, {email}); }
"""
    assert _issuer(code, EMAIL) == "read"
    assert (
        _issuer(
            code
            + """
let users = ds.getRepository(User);
users = chooseRepository();
function other(email) { return users.findBy({email}); }
""",
            EMAIL,
        )
        == "ambiguous"
    )


def test_unrelated_array_methods_do_not_issue_statements() -> None:
    code = """
const repo = ds.getRepository(User);
function local(repo: string[]) { return repo.find(item => item); }
"""
    assert read_sites({"entity.ts": ENTITY, "q.ts": code}) == []


def test_dynamic_projection_and_schema_are_not_guessed() -> None:
    assert _issuer(CALLS, EMAIL, ENTITY.replace('"users"', "{name: table}")) == "ambiguous"
    assert (
        _issuer(CALLS, EMAIL, ENTITY.replace("@Column()", "@Column({select:false})")) == "ambiguous"
    )
    private = ENTITY.replace('"users"', '"users", {schema: "private"}')
    assert _issuer(CALLS, EMAIL.replace('FROM "users"', 'FROM "public"."users"'), private) is None
    assert (
        _issuer(CALLS, EMAIL.replace('FROM "users"', 'FROM "private"."users"'), private)
        == "byEmail"
    )

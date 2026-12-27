"""Queries captured one call at a time from pg_stat_statements, TypeORM 0.3.31, PostgreSQL 19."""

from __future__ import annotations

import time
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


def test_named_relations_give_both_tables() -> None:
    entities = """
    @Entity() class APIKey { @PrimaryGeneratedColumn() id: number;
       @ManyToOne(() => User) owner: User; }
    @Entity('users') class User { @PrimaryGeneratedColumn() id: number;
       @OneToMany(() => APIKey, key => key.owner) keys: APIKey[]; }
    """
    sites = read_sites(
        {"models.ts": entities, "q.js": "ds.getRepository(User).find({relations: {keys: true}})"}
    )
    assert {(s.name, s.via) for s in sites} == {("users", "call"), ("api_key", "call")}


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


MODELS = """
@Entity() class Post { @PrimaryGeneratedColumn() id: number; @Column() title: string;
  @ManyToOne(() => User, user => user.posts, {eager: true}) author: User;
  @OneToMany(() => Note, note => note.post, {cascade: true}) notes: Note[]; }
@Entity('users') class User { @PrimaryGeneratedColumn() id: number; @Column() name: string;
  @OneToMany(() => Post, post => post.author) posts: Post[]; }
@Entity() class Note { @PrimaryGeneratedColumn() id: number;
  @ManyToOne('Post', 'notes') post: Promise<Post>; }
"""
POSTS_AND_AUTHOR = {("post", "select"), ("users", "select")}


def _named(code: str) -> tuple[set[tuple[str | None, str | None]], bool]:
    """The tables and verbs a call names, and whether it leaves a table open."""
    sites = read_sites({"models.ts": MODELS, "q.ts": code})
    named = {(s.name, s.verb) for s in sites if s.via in ("model", "call")}
    return named, any(s.via == "open" for s in sites)


@pytest.mark.parametrize(
    ("call", "tables", "is_open"),
    [
        ("findOne({where: {id: In(ids)}})", POSTS_AND_AUTHOR, False),
        ("findOneOrFail({where: {id}, order: {id: 'ASC'}})", POSTS_AND_AUTHOR, False),
        ("findAndCount({relations: ['notes']})", {*POSTS_AND_AUTHOR, ("note", "select")}, False),
        ("find({relations: {notes: true}})", {*POSTS_AND_AUTHOR, ("note", "select")}, False),
        ("count({where: {author: {id}}})", POSTS_AND_AUTHOR, False),
        ("count({where: {author: Not(IsNull())}})", {("post", "select")}, False),
        ("findByIds(ids)", {("post", "select")}, False),
        ("find({relations: ['notes.post']})", {("post", "select")}, True),
        ("find(options)", {("post", "select")}, True),
        ("exists({where: {id}})", {("post", "select")}, False),
        ("increment({id}, 'views', 1)", {("post", "update")}, False),
        ("softDelete(id)", {("post", "update")}, False),
        ("clear()", {("post", "delete")}, False),
        ("upsert(rows, ['id'])", {("post", "insert")}, False),
        ("find({loadEagerRelations: false})", {("post", "select")}, True),
        ("remove(post)", {("post", "select"), ("post", "delete")}, True),
        ("create(row)", set(), False),
    ],
)
def test_a_call_whose_shape_is_not_read_names_its_table_and_verb(
    call: str, tables: set[tuple[str, str]], is_open: bool
) -> None:
    assert _named(f"getRepository(Post).{call}") == (tables, is_open)


def test_a_save_that_cascades_leaves_the_other_tables_open() -> None:
    own = {("post", "select"), ("post", "insert"), ("post", "update")}
    assert _named("repo: { const repo = getRepository(Post); repo.save(post); }") == (own, True)
    named, is_open = _named("getRepository(User).save(user)")
    assert (named, is_open) == ({("users", v) for _, v in own}, False)


def test_only_a_load_brings_the_eager_relations_of_its_entity() -> None:
    models = MODELS.replace("Promise<Post>", "Post")
    note, post, author = (("note", "select"), ("post", "select"), ("users", "select"))
    for call, tables in (
        ("find({relations: ['post']})", {note, post, author}),
        ("find({where: {post: {title: x}}})", {note, post}),
        ("count({where: {post: {id}}})", {note, post}),
        ("createQueryBuilder('n').leftJoinAndSelect('n.post', 'p').getMany()", {note, post}),
    ):
        sites = read_sites({"m.ts": models, "q.ts": f"getRepository(Note).{call}"})
        assert {(s.name, s.verb) for s in sites} == tables, call


def test_a_lazy_relation_is_open() -> None:
    assert _named("getRepository(Note).find({order: {id: 1}})") == ({("note", "select")}, True)


@pytest.mark.parametrize(
    ("code", "tables", "is_open"),
    [
        (
            "repo.createQueryBuilder('p').leftJoinAndSelect('p.notes', 'n').getMany()",
            {("post", "select"), ("note", "select")},
            False,
        ),
        (
            "repo.createQueryBuilder().delete().where('id = :id', {id}).execute()",
            {("post", "delete")},
            False,
        ),
        ("repo.createQueryBuilder('p').leftJoin(join, 'n').getOne()", {("post", "select")}, True),
        (
            "let q = await repo.createQueryBuilder('p'); if (a) { q = q.andWhere(a); } q.getMany()",
            {("post", "select")},
            False,
        ),
        ("send(repo.createQueryBuilder('p'))", set(), True),
        (
            "repo.createQueryBuilder().insert().into(User).values(a).execute()",
            {("users", "insert")},
            False,
        ),
        ("repo.createQueryBuilder().update(User).set(a).execute()", {("users", "update")}, False),
        ("repo.createQueryBuilder().update(a).execute()", {("post", "update")}, False),
        ("repo.createQueryBuilder().update(a).set(b).execute()", set(), True),
        ("repo.createQueryBuilder().delete().from(Other).execute()", set(), True),
        (
            "repo.createQueryBuilder('p').leftJoinAndMapOne('p.author', Note, 'n').getMany()",
            {("post", "select"), ("note", "select")},
            False,
        ),
        (
            "const rows = await repo.createQueryBuilder('p').getMany(); rows.delete(a)",
            {("post", "select")},
            False,
        ),
        (
            "const q = repo.createQueryBuilder('p'); { const q = a(); q.delete(); } q.getMany()",
            {("post", "select")},
            False,
        ),
    ],
)
def test_a_builder_is_read_through_its_links_and_its_variable(
    code: str, tables: set[tuple[str, str]], is_open: bool
) -> None:
    code = f"function f(repo: Repository<Post>, a, id, join) {{ {code}; }}"
    assert _named(code) == (tables, is_open)


def test_a_builder_sent_elsewhere_keeps_its_table() -> None:
    sites = read_sites(
        {"m.ts": MODELS, "q.ts": "send(getRepository(User).createQueryBuilder('u'))"}
    )
    assert [(s.name, s.verb, s.via) for s in sites] == [("users", None, "open")]


def test_a_repository_type_of_the_repo_names_its_entity() -> None:
    texts = {
        "models.ts": MODELS,
        "types.ts": """
export type PostsRepository = Repository<Post> & Extra<Post>;
type Two = Repository<Post>;
""",
        "more.ts": "type Two = Repository<User>;",
        "users.ts": """
export class UserRepository extends Repository<User> {
  byName(name) { return this.findOneBy({name: Like(name)}); }
}
""",
        "q.ts": """
class Service {
  constructor(private posts: PostsRepository, private users: UserRepository, private two: Two) {}
  a() { return this.posts.delete(this.id); }
  b() { return this.users.exists({where: {name}}); }
  c() { return this.two.clear(); }
}
""",
    }
    found = {(s.file_path, s.line, s.name, s.verb) for s in read_sites(texts)}
    assert found == {
        ("users.ts", 3, "users", "select"),
        ("q.ts", 4, "post", "delete"),
        ("q.ts", 5, "users", "select"),
        ("q.ts", 6, None, None),
    }


def test_a_type_name_the_repo_uses_twice_names_no_entity() -> None:
    texts = {
        "m.ts": MODELS,
        "a.ts": "class CacheRepository extends Repository<User> {}",
        "b.ts": "export class CacheRepository implements Cache { clear() {} }",
        "c.ts": "class S { constructor(private c: CacheRepository) {} f() { this.c.clear(); } }",
    }
    assert not [s for s in read_sites(texts) if s.name]


def test_a_default_value_does_not_shadow_the_name_it_reads() -> None:
    code = "const repo = getRepository(User); function f({a = repo}, [b = repo]) { repo.clear(); }"
    assert _named(code)[0] == {("users", "delete")}


def test_new_methods_are_not_read_on_a_receiver_nothing_settles() -> None:
    assert _named("cache.manager.clear(); list.remove(x); manager.remove(key);") == (set(), False)


@pytest.mark.parametrize(
    ("body", "tables"),
    [
        ("const m = given ?? this.manager; m.clear(User);", {("users", "delete")}),
        (
            "const r = given ? given.getRepository(User) : this; r.delete(id);",
            {("users", "delete")},
        ),
        ("tx(async (manager) => { await manager.update(User, id, row); });", {("users", "update")}),
        (
            "const u = await this.manager.findOneBy(User, {id: 1}); await this.manager.remove(u);",
            {("users", "select"), ("users", "delete")},
        ),
        (
            "const u = new User(); if (u) { this.manager.save(u); }",
            {("users", "select"), ("users", "insert"), ("users", "update")},
        ),
        (
            "this.manager.save(this.manager.create(User, row));",
            {("users", "select"), ("users", "insert"), ("users", "update")},
        ),
        ("let u = new User(); u = other(); this.manager.remove(u);", set()),
        ("let u = new User(); [u] = other(); this.manager.remove(u);", set()),
        ("let u = new User(); ({u} = other()); this.manager.remove(u);", set()),
        ("const u = new User(); xs.forEach(u => this.manager.remove(u));", set()),
        ("const u = new User(); for (const u of xs) { this.manager.remove(u); }", set()),
        (
            "const {u} = xs; const v = () => { const u = new User(); }; this.manager.remove(u);",
            set(),
        ),
        ("const u = new User(); function g(u?: Post) { this.manager.remove(u); }", set()),
        ("const u = new User(); try { a(); } catch (u) { this.manager.remove(u); }", set()),
        ("tx(manager => manager.clear(User));", {("users", "delete")}),
        ("const r = a ? this.posts : ds.getRepository(User); r.delete(id);", set()),
        ("const r = a || ds.getRepository(User); r.delete(id);", set()),
        ("const r = ds.getRepository(User) && this.posts; r.delete(id);", set()),
        ("const r = a && ds.getRepository(User); r.delete(id);", {("users", "delete")}),
        ("const r = a ? ds.getRepository(User) : null; r.delete(id);", {("users", "delete")}),
        ("const u = a ? post : new User(); this.manager.remove(u);", set()),
        ("const users = await this.manager.find(User); users.find(isOpen);", {("users", "select")}),
    ],
)
def test_a_manager_is_followed_to_the_entity(body: str, tables: set[tuple[str, str]]) -> None:
    assert _named(f"class S {{ run(given?: EntityManager) {{ {body} }} }}")[0] == tables


@pytest.mark.parametrize(
    ("call", "statement"),
    [
        (
            "repo.findOne({where: {name: Like(x)}})",
            'SELECT "u"."id", "u"."name" FROM "users" "u" WHERE "u"."id" IN ($1)',
        ),
        ("repo.save(x)", 'UPDATE "users" SET "seen" = now()'),
        ("repo.clear()", 'DELETE FROM "users" WHERE "id" = $1'),
    ],
)
def test_a_call_whose_statement_is_not_read_claims_no_runtime_statement(
    call: str, statement: str
) -> None:
    code = f"function f(repo: Repository<User>, x) {{ return {call}; }}"
    assert _issuer(code, statement, MODELS) != "f"


def test_the_entity_of_another_orm_names_no_table() -> None:
    call = "const em: EntityManager = x; em.find(User, {});"
    for entity in (
        "@Entity({tableName: 'accounts'}) class User { @Column() name: string; }",
        "import {Entity} from '@mikro-orm/core'; @Entity() class User { @Column() name: string; }",
    ):
        assert not [s for s in read_sites({"m.ts": entity, "q.ts": call}) if s.name]


def test_a_long_chain_and_a_builder_declared_again_are_read_in_time() -> None:
    chain = "getRepository(User).createQueryBuilder('u')" + ".andWhere('a')" * 7000 + ".getMany();"
    again = "var q = getRepository(User).createQueryBuilder(); q.getMany();\n" * 1000
    started = time.process_time()
    assert any(s.name == "users" for s in read_sites({"models.ts": MODELS, "q.ts": chain}))
    assert read_sites({"models.ts": MODELS, "q.ts": again})
    assert time.process_time() - started < 10


def test_long_expressions_and_many_builders_are_read_in_time() -> None:
    code = "const text = " + " + ".join(["'a'"] * 3000) + ";\n"
    code += "const other = " + " ?? ".join(["a"] * 3000) + ";\n"
    code += "\n".join(
        f"const q{i} = getRepository(User).createQueryBuilder(); q{i}.getMany();"
        for i in range(500)
    )
    started = time.process_time()
    sites = read_sites({"models.ts": MODELS, "q.ts": code})
    assert sum(s.verb == "select" for s in sites) == 500
    assert time.process_time() - started < 5

"""Statement sites of literal SQL in Java (Spring JDBC, ``JdbcClient``, plain JDBC, native ``@Query``).

A Java method that writes its statement as text (a string literal, a text
block, literals glued with ``+`` to values only known at run time, a
``String.format`` format, a ``static final`` constant of its own class) and
sends it itself holds the site. The text is read as Python's literal SQL is
(:func:`.statement_sites.holed_sql_site`): what it sends at least, never all
of it. ``?`` and ``:name`` placeholders read as values, as ``$n`` does.

Never a wrong function before recall. The site is placed on the method only
while its text stays there: held in a local it declares and sets once (grown
with ``+=``), and handed, as the statement argument, to a send on a receiver
whose declared type is one that sends it where it is called (:data:`_SENDS`:
``JdbcTemplate``, ``NamedParameterJdbcTemplate``, their ``*Operations``
interfaces, ``java.sql.Statement``; ``JdbcClient.sql(...)``,
``EntityManager``/``Session.createNativeQuery(...)`` when the same chain runs
it; ``Connection.prepareStatement(...)`` when the statement is held in a
local only ever executed in the method). A Spring Data JPA ``@Query(...,
nativeQuery = true)`` or ``@NativeQuery`` is a site of the repository method
it annotates (its ``countQuery`` too; a ``Pageable`` method without one, or
with a blank one, also sends a count Spring derives, kept as an open count
site). Any other text is an open site (``via="open"``): one returned, stored in
a field, handed to a repo method or any other call, sent from a lambda, an
anonymous or local class, or a line another method shares, read from a
constant another file may read, written in an annotation, and each statement
of a ``.sql`` file in a module's ``src/main/resources`` (``data.sql``,
``import.sql``, migrations). Open sites can
only make a join ambiguous. Spring Data JPQL names only the root table
as an open site. ``@NamedQuery`` and ``createQuery`` are skipped.

Libraries that write SQL no line of the repo shows. Hibernate (JPA) sends
statements for every table its mapping holds, and those can say exactly what
hand-written SQL says (``delete from owners where id=$1``). Hibernate builds
every statement from its mapping: entity classes (``@Entity``, ``@Table``,
``@SecondaryTable``), join and collection tables (``@JoinTable``,
``@CollectionTable``, or a default name that starts with the owning entity's
name and ``_``), generator tables and sequences, and the SQL the repo writes
for it (native queries, ``@SQLInsert``/``@SQLDelete``, read here as open
sites). So in a repo that uses JPA, every site on such a table (each entity's
class name, entity name and table name, lower case and snake case, and every
table starting with one of those and ``_``), on ``hibernate_sequence(s)``,
and every database-function call (``nextval``, ``now()``) stays open; a site
on any other table is placed. Where the mapping cannot be read whole the
whole repo stays open: no entity class in the repo (they come from a jar), a
table name that is not a literal, ``@Subselect``, ``orm.xml`` or ``hbm.xml``
mappings, a naming strategy other than Spring Boot's and Hibernate's
standard ones (in code, ``application.properties`` or ``.yml``), entities written in Kotlin,
Groovy or Scala. The rule is repo-wide, not per build module: modules of one
repo usually run in one process, so an entity of one module is sent beside the
JDBC of another. A repo whose build or imports use a library that writes SQL
from its own model or brings its own tables (MyBatis, whose mapper XML this
does not read; jOOQ; Spring Data JDBC and R2DBC, which name a table after any
aggregate class; Ebean, QueryDSL, JDBI, Exposed, EclipseLink; Spring Batch,
Session JDBC, Quartz, ShedLock, Axon, Envers, Spring Modulith; any ``Jdbc*``
class outside Spring JDBC, such as Spring Security's ``JdbcUserDetailsManager``;
``SimpleJdbcCall``) keeps every Java site open. Sites on a dummy table
(``dual``, ``sysibm.sysdummy1``, HSQLDB's ``SYSTEM_USERS``: health checks,
validation queries, sequence reads) and on Flyway's and Liquibase's history
tables always stay open; a configuration that moves those tables opens all. ``SimpleJdbcInsert`` writes
the inserts of the table it names: inserts on it stay open.

Ceilings: an entity in a jar the repo depends on (a shared domain library)
maps tables this cannot see; a JDBC text that says the same as Hibernate's
statement on such a table may be named. A receiver typed ``var``, reached
through a getter or declared in a superclass, a constant inherited or read
from another class, a text logged or checked before it is sent, and text
built with a ``StringBuilder`` are not followed: those sites stay open. A
dependency added by a convention plugin (``buildSrc``, an included build) or
a company parent POM outside the repo is not seen. Kotlin
sites are not read.
"""

from __future__ import annotations

import posixpath
import re
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field, replace
from typing import Any

from repowise.core.evidence.statement_join import Clauses, StatementSite

from .go_queries import PREFILTER_RE as _SQL_RE
from .go_queries import _Flow, _formatted, _sent_text, _site, sql_file_sites
from .unread_files import UnreadFiles

SUFFIX = ".java"
#: Build files whose dependencies say which libraries the code runs with.
MANIFESTS = frozenset({"pom.xml", "build.gradle", "build.gradle.kts", "libs.versions.toml"})
#: Other JVM sources: an entity written in one maps tables this does not read.
OTHER_JVM = (".kt", ".groovy", ".scala")
#: A Java file worth parsing for sites: it holds SQL text or a native query.
PREFILTER_RE = re.compile(rf"{_SQL_RE.pattern}|\bnativeQuery\b")
#: A Java file that maps tables (an entity, a join or generator table).
MAPS_RE = re.compile(
    r"@(?:(?:jakarta|javax)\.persistence\.)?"
    r"(?:Entity|Table|SecondaryTables?|JoinTable|CollectionTable|TableGenerator)\b"
)
#: Dependencies (lower case) of libraries that write SQL from their own model
#: or bring their own tables and statements.
_OPENS_ALL_RE = re.compile(
    r"(?<![a-z0-9])(?:mybatis|jooq|ebean|querydsl|jdbi|org\.jetbrains\.exposed|spring-data-jdbc"
    r"|spring-boot-starter-data-jdbc|r2dbc|eclipselink|openjpa|datanucleus|spring-batch"
    r"|spring-session-jdbc|quartz|shedlock|axon|envers|spring-integration-jdbc|activiti"
    r"|flowable|camunda|jobrunr|cayenne|ktorm|micronaut-data|db-scheduler|spring-cloud-task"
    r"|spring-modulith)"
)
#: Hibernate, not Hibernate Validator (bean validation writes no SQL).
_JPA_DEPENDENCY_RE = re.compile(r"hibernate(?![.-]validator)|data-jpa|persistence")
_OPENS_ALL_IMPORTS = (
    "org.apache.ibatis.", "org.mybatis.", "org.jooq.", "io.ebean.", "com.querydsl.", "org.jdbi.",
    "org.springframework.data.jdbc.", "org.springframework.data.relational.",
    "org.springframework.data.r2dbc.", "org.springframework.r2dbc.", "org.hibernate.envers.",
    "org.eclipse.persistence.", "org.springframework.batch.", "org.axonframework.",
    "org.hibernate.boot.model.naming.", "org.hibernate.annotations.Subselect.",
)  # fmt: skip
_JPA_IMPORTS = ("jakarta.persistence.", "javax.persistence.", "org.hibernate.",
                "org.springframework.data.jpa.")  # fmt: skip
#: Hibernate Validator: bean validation, no SQL (as :data:`_JPA_DEPENDENCY_RE`).
_VALIDATOR = "org.hibernate.validator."
#: A ``Jdbc*`` class from these packages sends only the text it is given.
_OWN_JDBC = ("org.springframework.jdbc.", "org.springframework.boot.")
_IMPORT_RE = re.compile(r"(?m)^[^\S\n]*import\s+(?:static\s+)?([\w.]+?)(\.\*)?\s*;")
_OPENS_ALL_TEXT_RE = re.compile(
    r"\bSimpleJdbcCall\b|@Subselect\b|\bjdbcAuthentication\s*\(|naming_strategy|\b(?:Physical|Implicit)NamingStrategy"
)
_TABLE_NAME_RE = re.compile(r"\bwithTableName\s*\(")
_LITERAL_TABLE_RE = re.compile(r"\bwithTableName\s*\(\s*\"([^\"\\]+)\"\s*\)")
#: Spring Boot configuration and ``persistence.xml``: where a naming strategy
#: or a mapping file may be set.
CONFIG_RE = re.compile(
    r"(?:^|/)(?:application[\w-]*\.(?:properties|ya?ml)|persistence\.xml|hibernate\.cfg\.xml"
    r"|hibernate\.properties)$"
)
#: A naming strategy set as ``key=value``, ``key: value``, an XML
#: ``<property name="key" value="..."/>`` or ``<property name="key">...</property>``.
_NAMING_RE = re.compile(
    r"(?i)(?:(?:physical|implicit)[-_]?(?:naming[-_]?)?|naming[-_])strategy[\"'\s]*"
    r"(?:[:=]|\bvalue\s*=|>)\s*[\"']?\s*([\w.$]+)"
)
#: A mapping file a JPA or Hibernate configuration lists.
_MAPPING_FILE_RE = re.compile(r"<mapping-file>|<mapping\s+(?:resource|file|jar)\s*=")
#: A migration library's history table moved by configuration.
_HISTORY_TABLE_RE = re.compile(
    r"(?im)flyway[.\w-]*?\.table\b|flyway[.\w-]*?[-_]table\s*[:=]"
    r"|(?:database-?)?change-?log-?(?:lock-?)?table(?:-?name)?\s*[:=]"
    r"|(?s:^[^\S\n]*(?:flyway|liquibase):.*?^(?:[^\S\n]+|[^\S\n]*\n)(?:table|database-change-log-table)\s*:)"
)
#: Naming strategies whose table names :func:`_variants` covers.
_KNOWN_NAMING = (
    "SpringPhysicalNamingStrategy", "CamelCaseToUnderscoresNamingStrategy",
    "PhysicalNamingStrategyStandardImpl", "SpringImplicitNamingStrategy",
    "ImplicitNamingStrategyJpaCompliantImpl",
)  # fmt: skip
#: Tables statements no repo code sends name: a dummy table that health
#: checks, validation queries and sequence reads select from (``select 1
#: from dual``, ``select owner_seq.nextval from dual``, DB2's
#: ``sysibm.sysdummy1``, HSQLDB's ``INFORMATION_SCHEMA.SYSTEM_USERS``), and
#: the history tables Flyway and Liquibase write on every start.
_LIBRARY_TABLES = frozenset(
    {"dual", "sysdummy1", "system_users", "flyway_schema_history", "schema_version",
     "databasechangelog", "databasechangeloglock"}
)  # fmt: skip
#: Hibernate's own generator tables.
_HIBERNATE_TABLES = frozenset({"hibernate_sequence", "hibernate_sequences"})
_SPEL_RE = re.compile(r"[:?]?#\{[^}]*\}")
_UNICODE_RE = re.compile(r"\\u+([0-9a-fA-F]{4})")
_WORD_RE = re.compile(r"[A-Za-z_]\w*")
_PACKAGE_RE = re.compile(r"(?m)^[^\S\n]*package\s+([\w.]+)\s*;")
_CLASS_RE = re.compile(r"\bclass\s+([A-Za-z_]\w*)")
#: A class that declares no such field and extends nothing.
_MISSING = object()
_ESCAPES = {'"': '"', "'": "'", "\\": "\\", "\n": "", "\r": ""}

_JDBC_OPS = frozenset(
    {"query", "queryForList", "queryForObject", "queryForMap", "queryForRowSet",
     "queryForStream", "update", "batchUpdate", "execute"}
)  # fmt: skip
_EXECUTES = frozenset({"executeQuery", "executeUpdate", "execute", "executeLargeUpdate"})
#: A send: the packages its type comes from, the methods that take a
#: statement's text first, and when that text is sent: ``now`` (the call
#: sends it), ``chain`` (a later call of the same expression does,
#: :data:`_RUNS`), ``prepare`` (an ``execute*`` on the statement it returns).
_SENDS: dict[str, tuple[tuple[str, ...], frozenset[str], str]] = {
    "JdbcTemplate": (("org.springframework.jdbc.core",), _JDBC_OPS, "now"),
    "JdbcOperations": (("org.springframework.jdbc.core",), _JDBC_OPS, "now"),
    "NamedParameterJdbcTemplate": (("org.springframework.jdbc.core.namedparam",), _JDBC_OPS, "now"),
    "NamedParameterJdbcOperations": (
        ("org.springframework.jdbc.core.namedparam",), _JDBC_OPS, "now"),
    "Statement": (("java.sql",), _EXECUTES, "now"),
    "Connection": (("java.sql",), frozenset({"prepareStatement"}), "prepare"),
    "JdbcClient": (("org.springframework.jdbc.core.simple",), frozenset({"sql"}), "chain"),
    "EntityManager": (
        ("jakarta.persistence", "javax.persistence"), frozenset({"createNativeQuery"}), "chain"),
    "Session": (("org.hibernate",), frozenset({"createNativeQuery", "createSQLQuery"}), "chain"),
}  # fmt: skip
#: The calls that run a ``JdbcClient`` statement or a native query.
_RUNS = frozenset(
    {"update", "list", "set", "single", "optional", "stream", "listOfRows", "singleRow",
     "singleColumn", "singleValue", "optionalValue", "getResultList", "getSingleResult",
     "getSingleResultOrNull", "getResultStream", "executeUpdate", "uniqueResult",
     "uniqueResultOptional", "scroll"}
)  # fmt: skip
_FUNCTIONS = frozenset({"method_declaration", "constructor_declaration",
                        "compact_constructor_declaration"})  # fmt: skip
_TYPES = frozenset({"class_declaration", "interface_declaration", "enum_declaration",
                    "record_declaration"})  # fmt: skip
_TEXTS = frozenset({"string_literal", "identifier", "field_access", "binary_expression",
                    "parenthesized_expression", "method_invocation"})  # fmt: skip
_JPA_QUERY = ("org.springframework.data.jpa.repository",)
#: What :meth:`_Reader._flow` says of a text that goes to ``createQuery``: JPQL.
_JPQL_FLOW = _Flow()
#: Where a local's value is only looked at.
_LOOKED_AT = frozenset({"expression_statement", "if_statement", "while_statement"})


class _File:
    def __init__(self, path: str, text: str) -> None:
        from tree_sitter import Parser

        from repowise.core.ingestion.parser.grammars import _get_language

        language = _get_language("java")
        self.path = path
        self.source = text.encode("utf-8", "replace")
        self.root = Parser(language).parse(self.source).root_node if language else None
        self.imports = {
            m.group(1) + (".*" if m.group(2) else "") for m in _IMPORT_RE.finditer(text)
        }

    def text(self, node: Any) -> str:
        return self.source[node.start_byte : node.end_byte].decode("utf-8", "replace")

    def walk(self, node: Any = None) -> Iterator[Any]:
        start = node if node is not None else self.root
        if start is None:
            return
        stack = [start]
        while stack:
            node = stack.pop()
            yield node
            stack.extend(reversed(node.named_children))

    def imports_type(self, name: str, packages: tuple[str, ...]) -> bool:
        """Whether *name* is the type of one of *packages* here: imported by
        name, or through a wildcard no single-type import of *name* overrides."""
        if any(f"{p}.{name}" in self.imports for p in packages):
            return True
        other = any(i.rsplit(".", 1)[-1] == name for i in self.imports)
        return not other and any(f"{p}.*" in self.imports for p in packages)


@dataclass
class _Constant:
    file: _File
    value: Any
    private: bool
    #: The nodes that read it whose text this reader followed to it.
    reads: set[int] = field(default_factory=set)


@dataclass
class _Guard:
    """Which tables a library may send statements on that no text shows."""

    all_open: bool = False
    jpa: bool = False
    entities: dict[str, str | None] = field(default_factory=dict)
    tables: set[str] = field(default_factory=set)
    prefixes: set[str] = field(default_factory=set)
    #: Tables ``SimpleJdbcInsert`` writes.
    inserts: set[str] = field(default_factory=set)

    def opens(self, site: StatementSite) -> bool:
        if self.all_open or (self.jpa and site.target == "rpc"):
            return True
        name = (site.name or "").lower()
        if name in _LIBRARY_TABLES or (site.verb == "insert" and name in self.inserts):
            return True
        return name in self.tables or any(name.startswith(p) for p in self.prefixes)


class _Reader:
    """Literal SQL of the Java files of one repo."""

    def __init__(self, texts: Mapping[str, str], unread: UnreadFiles) -> None:
        self.texts = texts
        self.unread = unread
        self.files: list[_File] = []
        for path, text in sorted(texts.items()):
            if path not in unread and PREFILTER_RE.search(text):
                with unread.reading(path):
                    self.files.append(_File(path, text))
        self.by_path = {f.path: f for f in self.files}
        #: Superclass names resolved: a new class of one of them may shadow it.
        self.looked_up: set[str] = set()
        #: Class name -> the Java files declaring a class of that name.
        self.classes: dict[str, set[str]] = {}
        for path, text in texts.items():
            for name in _CLASS_RE.findall(text):
                self.classes.setdefault(name, set()).add(path)
        #: (file path, class node id, name) -> the ``static final`` text it holds.
        self.constants: dict[tuple[str, int, str], _Constant] = {}
        for file in self.files:
            with unread.reading(file.path):
                for node in file.walk():
                    if node.type in ("field_declaration", "constant_declaration"):
                        self._constant(file, node)
        self.names = {name for _path, _cls, name in self.constants}
        #: Constant name -> the Java files that spell it.
        self.spelled: dict[str, set[str]] = {}
        for path, text in texts.items():
            for word in self.names & set(_WORD_RE.findall(text)):
                self.spelled.setdefault(word, set()).add(path)

    def _constant(self, file: _File, decl: Any) -> None:
        mods = _modifiers(file, decl)
        interface = decl.type == "constant_declaration" or _owner_type(decl) == "interface"
        if not (interface or {"static", "final"} <= mods):
            return
        owner = _owner(decl)
        for declarator in decl.children_by_field_name("declarator"):
            name, value = (
                declarator.child_by_field_name("name"),
                declarator.child_by_field_name("value"),
            )
            if name is not None and value is not None and owner is not None:
                key = (file.path, owner.id, file.text(name))
                self.constants[key] = _Constant(file, value, "private" in mods)

    def text_of(self, file: _File, node: Any, depth: int = 0) -> str | None:
        """The statement text *node* holds, with what is only known at run time
        as a hole; None when no part of it is a literal or a constant."""
        if depth > 16:
            return None
        kind = node.type
        if kind == "string_literal":
            return _string(file, node)
        if kind == "parenthesized_expression" and node.named_children:
            return self.text_of(file, node.named_children[0], depth + 1)
        if kind in ("identifier", "field_access"):
            return self._constant_text(file, node, depth)
        if kind == "binary_expression" and _operator(file, node) == "+":
            return self._sum_text(file, node, depth)
        if kind == "method_invocation" and _is_format(file, node):
            args = _arguments(node)
            text = self.text_of(file, args[0], depth + 1) if args else None
            return _formatted(text) if text else None
        return None

    def _constant_text(self, file: _File, node: Any, depth: int) -> str | None:
        found = self._constant_at(file, node)
        if found is None:
            return None
        found.reads.add(node.id)
        return self.text_of(found.file, found.value, depth + 1)

    def _sum_text(self, file: _File, node: Any, depth: int) -> str | None:
        """``a + b``: each side's text, a hole for a side only known at run time."""
        from .statement_sites import _HOLE

        left = self.text_of(file, node.child_by_field_name("left"), depth + 1)
        right = self.text_of(file, node.child_by_field_name("right"), depth + 1)
        if left is None and right is None:
            return None
        return (left if left is not None else _HOLE) + (right if right is not None else _HOLE)

    def _constant_at(self, file: _File, node: Any) -> _Constant | None:
        """The constant of an enclosing class *node* reads (``Q``, ``Owner.Q``,
        ``this.Q``), unless a local, a parameter or a nearer field binds it."""
        name = _qualified_name(file, node) if node.type == "field_access" else None
        if node.type != "field_access" and _reads_variable(node):
            name = file.text(node)
            if name not in self.names or _bound_locally(file, node, name):
                return None
        if name is None:
            return None
        cls = _owner(node)
        while cls is not None:
            if name in _field_names(file, cls):
                return self.constants.get((file.path, cls.id, name))
            cls = _owner(cls)
        return None

    def sites(self, guard: _Guard) -> list[StatementSite]:
        out: list[StatementSite] = []
        for file in self.files:
            with self.unread.reading(file.path):
                for node in file.walk():
                    if node.type in _TEXTS and _outermost(file, node):
                        out.extend(self._sites_at(file, node))
                out.extend(self._query_sites(file, guard))
        out.extend(self._open_constants())
        return [replace(s, via="open") if guard.opens(s) else s for s in out]

    def _open_constants(self) -> list[StatementSite]:
        """A constant read where this reader did not follow it (another file,
        a nested class's shadowing field, a comment) may be sent from anywhere."""
        out = []
        for (path, _cls, name), const in self.constants.items():
            elsewhere = not const.private and len(self.spelled.get(name, ())) > 1
            with self.unread.reading(path):
                text = const.file.text(const.file.root)
                mentions = len(re.findall(rf"\b{re.escape(name)}\b", text))
                if elsewhere or not const.reads or len(const.reads) < mentions - 1:
                    site = _site(path, self.text_of(const.file, const.value), _line(const.value))
                    if site is not None:
                        out.append(replace(site, via="open"))
        return out

    def _sites_at(self, file: _File, node: Any) -> list[StatementSite]:
        annotation = _enclosing(node, frozenset({"annotation"}), stop=_FUNCTIONS)
        if annotation is not None and _jpql(file, annotation):
            return []  # JPQL, or a native query read by _query_sites
        if _in_constant_value(node) or self._jpql_argument(file, node):
            return []  # a constant is read where it is read
        text = self.text_of(file, node)
        site = _site(file.path, text, _line(node)) if text is not None else None
        if site is None or text is None:
            return []
        fn = None if annotation is not None else _function_of(node)
        if fn is None:
            return [replace(site, via="open")]
        return self._placed(file, node, fn, text, site)

    def _jpql_argument(self, file: _File, node: Any) -> bool:
        """Whether *node* is the text of ``createQuery(...)`` on an
        ``EntityManager`` or Hibernate ``Session``: JPQL."""
        parent = node.parent
        if (
            parent is None
            or parent.type != "argument_list"
            or parent.named_children[0].id != node.id
        ):
            return False
        call = parent.parent
        name = call.child_by_field_name("name") if call is not None else None
        obj = call.child_by_field_name("object") if call is not None else None
        if name is None or obj is None or file.text(name) != "createQuery":
            return False
        fn = _enclosing(call, _FUNCTIONS)
        return self._receiver_type(file, obj, fn) in ("EntityManager", "Session")

    def _placed(
        self, file: _File, node: Any, fn: Any, text: str, site: StatementSite
    ) -> list[StatementSite]:
        """*site* on *fn* when its text is sent there, read as the send gets it; else open."""
        flow = self._flow(file, node, fn)
        if flow is _JPQL_FLOW:
            return []
        if flow is None or not flow.sent or _shares_line(file, fn, _line(node)):
            return [replace(site, via="open")]
        sent = _sent_text(text, flow)
        placed = _site(file.path, sent, _line(node)) if sent != text else site
        return [placed if placed is not None else replace(site, via="open")]

    def _query_sites(self, file: _File, guard: _Guard) -> list[StatementSite]:
        """The ``@Query`` texts of Spring Data JPA repository methods."""
        if not (
            file.imports_type("Query", _JPA_QUERY) or file.imports_type("NativeQuery", _JPA_QUERY)
        ):
            return []
        out: list[StatementSite] = []
        for node in file.walk():
            found = _repository_query(file, node)
            if found is not None:
                pairs, method, native = found
                if native is not None:
                    out.extend(self._native_sites(file, pairs, method, native))
                elif guard.entities and "value" in pairs:
                    value = pairs["value"]
                    text = self.text_of(file, value)
                    if text and (site := _jpql_site(file.path, _line(value), text, guard)):
                        out.append(site)
        return out

    def _native_sites(
        self, file: _File, pairs: dict[str, Any], method: Any, native: str
    ) -> list[StatementSite]:
        """The query and count texts of a ``@Query``: placed on *method* when
        ``nativeQuery`` is ``true``; open when it is not a literal (the text
        may be SQL)."""
        out = []
        for key in ("value", "countQuery"):
            value = pairs.get(key)
            text = self.text_of(file, value) if value is not None else None
            site = _site(file.path, _SPEL_RE.sub(_hole(), text), _line(value)) if text else None
            if site is None:
                continue
            placed = native == "true" and not _shares_line(file, method, site.line)
            out.append(site if placed else replace(site, via="open"))
            if key == "value" and _derives_count(file, pairs, method):
                out.append(_count_site(site))
        return out

    def _flow(self, file: _File, node: Any, fn: Any) -> _Flow | None:
        """Where the text at *node* goes in *fn*; None when it may leave *fn*."""
        flow = _Flow()
        jpql = False
        held: set[str] = set()
        work = [node]
        seen: set[int] = set()
        while work:
            at = work.pop()
            if at.id in seen:
                continue
            seen.add(at.id)
            kind, value = self._use(file, at, fn, flow)
            if kind == "jpql":
                jpql = True
            elif kind == "local":
                if value not in held:
                    reads = _local_reads(file, fn, value)
                    if reads is None or not self._one_local(file, fn, value, flow):
                        return None
                    held.add(value)
                    work.extend(reads)
            elif kind == "send":
                flow.sent = True
            elif kind == "escape":
                return None
        if jpql:
            # JPQL only; a text also sent as SQL may be either: open.
            return None if flow.sent else _JPQL_FLOW
        return flow

    def _use(self, file: _File, node: Any, fn: Any, flow: _Flow) -> tuple[str, str]:
        """Where the value at *node* goes next: a local, a send, out of *fn*
        (``escape``), or nowhere that sends it (``none``)."""
        child, parent = node, node.parent
        while parent is not None:
            kind = parent.type
            if kind == "binary_expression":
                found = self._glued(file, parent, child, flow)
                if found is not None:
                    return found
            elif kind == "argument_list":
                if _is_format_argument(file, parent, child):
                    flow.formatted = True
                    child, parent = parent.parent, parent.parent.parent
                    continue
                return self._argument_use(file, parent, child, fn)
            elif kind == "variable_declarator":
                return _declared(file, parent, child)
            elif kind == "assignment_expression":
                return _assigned(file, parent, child)
            elif kind in _LOOKED_AT:
                return ("none", "")
            elif kind != "parenthesized_expression":
                return ("escape", "")
            child, parent = parent, parent.parent
        return ("escape", "")

    def _glued(self, file: _File, op: Any, child: Any, flow: _Flow) -> tuple[str, str] | None:
        """*child* in ``a + b``: grown when it is ``a``; None to go on up."""
        if _operator(file, op) != "+":
            return ("none", "")  # compared, never sent
        right = op.child_by_field_name("right")
        if right is None or right.id == child.id:
            return ("escape", "")  # text before it: its verb or table may change
        self._grow(file, right, flow)
        return None

    def _argument_use(self, file: _File, args: Any, child: Any, fn: Any) -> tuple[str, str]:
        """*child* handed to a call: sent when it is the statement of a send."""
        call = args.parent
        if (
            call is None
            or call.type != "method_invocation"
            or args.named_children[0].id != child.id
        ):
            return ("escape", "")
        if self._jpql_argument(file, child):
            return ("jpql", "")
        return ("send", "") if self._sends(file, call, fn) else ("escape", "")

    def _grow(self, file: _File, added: Any, flow: _Flow) -> None:
        """Note text glued after the statement; glued to its last word unless
        what is added surely starts with a space."""
        flow.grown = True
        text = self.text_of(file, added)
        if text is None or not text[:1].isspace() or text.lstrip()[:1] in (".", "("):
            flow.glued = True

    def _one_local(self, file: _File, fn: Any, name: str, flow: _Flow) -> bool:
        """Whether *name* is a local *fn* declares once and sets once: every
        other assignment grows it (``q += ...``, ``q = q + ...``)."""
        declarations = [d for d in _declarations(file, fn, name)]
        if len(declarations) != 1 or declarations[0].parent.type != "local_variable_declaration":
            return False
        return all(
            self._grows(file, node, name, flow)
            for node in file.walk(fn)
            if node.type == "assignment_expression" and _assigns(file, node, name)
        )

    def _grows(self, file: _File, node: Any, name: str, flow: _Flow) -> bool:
        """Whether the assignment *node* to *name* only grows its text
        (``q += ...``, ``q = q + ...``), noted in *flow*."""
        right = node.child_by_field_name("right")
        if right is None:
            return False
        op = _operator(file, node)
        if op == "+=":
            self._grow(file, right, flow)
            return True
        if op == "=" and _grows_itself(file, right, name):
            self._grow(file, right.child_by_field_name("right") or right, flow)
            return True
        return False

    def _receiver_type(self, file: _File, obj: Any, fn: Any) -> str | None:
        """The one send type a receiver (``jdbc``, ``this.jdbc``) may have; a
        field may be inherited from a class of the repo."""
        if obj.type == "field_access":
            this, name_node = obj.child_by_field_name("object"), obj.child_by_field_name("field")
            if this is None or this.type != "this" or name_node is None:
                return None
            return self._field_type(file, _owner(obj), file.text(name_node), 0)
        if obj.type != "identifier":
            return None
        name = file.text(obj)
        found = {
            _send_type(file, d.child_by_field_name("type") or _declared_type(d))
            for d in _declarations(file, fn, name)
        }
        field_type = self._field_type(file, _owner(obj), name, 0)
        if not found or field_type is not None:
            found.add(field_type)  # a local may be out of scope where the field is read
        return found.pop() if len(found) == 1 else None

    def _field_type(self, file: _File, cls: Any, name: str, depth: int) -> str | None:
        """The send type of the field *name* seen from *cls*: its own or an
        inherited one, then an enclosing class's."""
        while cls is not None and depth < 8:
            found = self._member_type(file, cls, name, depth)
            if found is not _MISSING:
                return found  # type: ignore[return-value]
            cls = _owner(cls)
        return None

    def _member_type(self, file: _File, cls: Any, name: str, depth: int) -> object:
        for member in _members(cls.child_by_field_name("body")):
            if member.type != "field_declaration":
                continue
            for declarator in member.children_by_field_name("declarator"):
                named = declarator.child_by_field_name("name")
                if named is not None and file.text(named) == name:
                    return _send_type(file, member.child_by_field_name("type"))
        parent = self._superclass(file, cls)
        if parent is None:
            return _MISSING if cls.child_by_field_name("superclass") is None else None
        return self._member_type(parent[0], parent[1], name, depth + 1) if depth < 8 else None

    def _superclass(self, file: _File, cls: Any) -> tuple[_File, Any] | None:
        """The repo's one class *cls* extends, else None."""
        name = _superclass_name(file, cls)
        if name:
            self.looked_up.add(name.rsplit(".", 1)[-1])
        paths = self.classes.get(name.rsplit(".", 1)[-1], ()) if name else ()
        if len(paths) != 1 or next(iter(paths)) in self.unread:
            return None
        found = self._parsed(next(iter(paths)))
        if not _refers_to(file, name or "", found):
            return None
        decl = _class_named(found, (name or "").rsplit(".", 1)[-1])
        return (found, decl) if decl is not None else None

    def _parsed(self, path: str) -> _File:
        if path not in self.by_path:
            self.by_path[path] = _File(path, self.texts[path])
        return self.by_path[path]

    def _sends(self, file: _File, call: Any, fn: Any) -> bool:
        """Whether *call* sends the text it gets first, here."""
        obj = call.child_by_field_name("object")
        name_node = call.child_by_field_name("name")
        if obj is None or name_node is None:
            return False  # a method of the repo's own: it may send it from anywhere
        typ = self._receiver_type(file, obj, fn) or ""
        spec = _SENDS.get(typ)
        if spec is None or file.text(name_node) not in spec[1] or typ in self.classes:
            return False  # a repo class of that name may shadow the import
        if spec[2] == "now":
            return True
        if spec[2] == "chain":
            return bool(_chain(file, call) & _RUNS)
        return _executed_here(file, call, fn)


# ---------------------------------------------------------------------------
# Tree helpers
# ---------------------------------------------------------------------------


def _hole() -> str:
    from .statement_sites import _HOLE

    return _HOLE


def _line(node: Any) -> int:
    return node.start_point[0] + 1


def _string(file: _File, node: Any) -> str:
    out = []
    for part in node.named_children:
        text = file.text(part)
        out.append(_escape(text) if part.type == "escape_sequence" else text)
    return "".join(out)


def _escape(text: str) -> str:
    """An escape's character: ``\\u0065`` is ``e``, a quote or backslash itself,
    a line break or tab a space."""
    unicode = _UNICODE_RE.fullmatch(text)
    if unicode is not None:
        return chr(int(unicode.group(1), 16))
    return _ESCAPES.get(text[1:2], " ")


def _operator(file: _File, node: Any) -> str:
    op = node.child_by_field_name("operator")
    return file.text(op) if op is not None else ""


def _arguments(call: Any) -> list[Any]:
    args = call.child_by_field_name("arguments")
    return list(args.named_children) if args is not None else []


def _is_format(file: _File, call: Any) -> bool:
    """``String.format(text, ...)``."""
    obj, name = call.child_by_field_name("object"), call.child_by_field_name("name")
    return (
        obj is not None and name is not None and file.text(obj) == "String"
        and file.text(name) == "format"
    )  # fmt: skip


def _is_format_argument(file: _File, args: Any, child: Any) -> bool:
    """Whether *child* is the format of ``String.format(...)``."""
    call = args.parent
    return (
        call is not None
        and call.type == "method_invocation"
        and args.named_children[0].id == child.id
        and _is_format(file, call)
    )


def _enclosing(node: Any, kinds: frozenset[str], stop: frozenset[str] = frozenset()) -> Any:
    up = node.parent
    while up is not None and up.type not in kinds:
        if up.type in stop:
            return None
        up = up.parent
    return up


def _owner(node: Any) -> Any:
    """The type declaration (class, interface, enum, record) holding *node*."""
    return _enclosing(node, _TYPES)


def _owner_type(node: Any) -> str:
    owner = _owner(node)
    return owner.type.split("_")[0] if owner is not None else ""


def _enclosing_names(file: _File, node: Any) -> set[str]:
    names = set()
    cls = _owner(node)
    while cls is not None:
        name = cls.child_by_field_name("name")
        if name is not None:
            names.add(file.text(name))
        cls = _owner(cls)
    return names


def _modifiers(file: _File, decl: Any) -> set[str]:
    for child in decl.children:
        if child.type == "modifiers":
            return set(file.text(child).split())
    return set()


def _field_names(file: _File, cls: Any) -> set[str]:
    body = cls.child_by_field_name("body")
    names: set[str] = set()
    for member in _members(body):
        if member.type in ("field_declaration", "constant_declaration"):
            for declarator in member.children_by_field_name("declarator"):
                name = declarator.child_by_field_name("name")
                if name is not None:
                    names.add(file.text(name))
    return names


def _members(body: Any) -> list[Any]:
    if body is None:
        return []
    out = []
    for child in body.named_children:
        out.extend(child.named_children if child.type == "enum_body_declarations" else [child])
    return out


def _class_named(file: _File, name: str) -> Any:
    """The one class *file* declares under *name*, else None."""
    decls = [
        n for n in file.walk()
        if n.type == "class_declaration" and n.child_by_field_name("name") is not None
        and file.text(n.child_by_field_name("name")) == name
    ]  # fmt: skip
    return decls[0] if len(decls) == 1 else None


def _superclass_name(file: _File, cls: Any) -> str | None:
    """The type *cls* extends, as written (``Base``, ``app.db.Base``)."""
    sup = cls.child_by_field_name("superclass")
    typ = sup.named_children[0] if sup is not None and sup.named_children else None
    if typ is not None and typ.type == "generic_type" and typ.named_children:
        typ = typ.named_children[0]
    return file.text(typ) if typ is not None else None


def _refers_to(file: _File, written: str, target: _File) -> bool:
    """Whether *written* in *file* names the class of that name in *target*:
    written in full with its package, imported from it, or (unimported) in
    the same package."""
    package = _package(target)
    simple = written.rsplit(".", 1)[-1]
    if "." in written:
        return written == f"{package}.{simple}"
    if f"{package}.{simple}" in file.imports or f"{package}.*" in file.imports:
        return True
    imported = any(i.rsplit(".", 1)[-1] == simple for i in file.imports)
    return not imported and _package(file) == package


def _package(file: _File) -> str:
    found = _PACKAGE_RE.search(file.source.decode("utf-8", "replace"))
    return found.group(1) if found else ""


def _qualified_name(file: _File, node: Any) -> str | None:
    """``this.Q`` or ``Owner.Q`` with ``Owner`` an enclosing class: ``Q``."""
    obj, name_node = node.child_by_field_name("object"), node.child_by_field_name("field")
    if obj is None or name_node is None:
        return None
    if obj.type == "this" or (
        obj.type == "identifier" and file.text(obj) in _enclosing_names(file, node)
    ):
        return file.text(name_node)
    return None


def _bound_locally(file: _File, node: Any, name: str) -> bool:
    """Whether a method or lambda around *node* declares a variable *name*."""
    fn = _enclosing(node, _FUNCTIONS | {"lambda_expression"})
    while fn is not None:
        if _declarations(file, fn, name):
            return True
        fn = _enclosing(fn, _FUNCTIONS | {"lambda_expression"})
    return False


def _function_of(node: Any) -> Any:
    """The method holding *node*, when the code at *node* runs while it does:
    None in a lambda, an anonymous or local class, an initializer."""
    up = node.parent
    while up is not None:
        if up.type in ("lambda_expression", "class_body"):
            return None
        if up.type in _FUNCTIONS:
            return up if _member_of_named_type(up) else None
        up = up.parent
    return None


def _shares_line(file: _File, fn: Any, line: int) -> bool:
    """Whether another method spans *line* too: a site is placed on a
    function by its line, so it could land on the other one."""
    return any(
        n.type in _FUNCTIONS and n.id != fn.id and _line(n) <= line <= n.end_point[0] + 1
        for n in file.walk()
    )


def _member_of_named_type(fn: Any) -> bool:
    """Whether *fn* is a member of a named type that is top level or a member itself."""
    owner = _owner(fn)
    body = fn.parent
    if owner is None or body is None or body.parent is None or owner.parent is None:
        return False
    if body.type == "enum_body_declarations":
        body = body.parent
    return body.parent.id == owner.id and owner.parent.type in (
        "program", "class_body", "interface_body", "enum_body_declarations"
    )  # fmt: skip


def _in_closure(node: Any, fn: Any) -> bool:
    up = node.parent
    while up is not None and up.id != fn.id:
        if up.type in ("lambda_expression", "class_body", *_FUNCTIONS):
            return True
        up = up.parent
    return False


def _reads_variable(node: Any) -> bool:
    """Whether the identifier *node* reads a variable (not a name being
    declared, a method, a type, a field of another object or a label)."""
    if node.type != "identifier":
        return False
    parent = node.parent
    if parent is None:
        return False
    if parent.type in ("field_access", "method_invocation"):
        obj = parent.child_by_field_name("object")
        return obj is not None and obj.id == node.id
    if parent.type in ("variable_declarator", "formal_parameter", "catch_formal_parameter",
                       "resource", "enhanced_for_statement", "element_value_pair"):  # fmt: skip
        return parent.child_by_field_name("value") is not None and (
            parent.child_by_field_name("value").id == node.id
        )
    return parent.type not in (
        "method_declaration", "constructor_declaration", "class_declaration", "annotation",
        "marker_annotation", "labeled_statement", "break_statement", "continue_statement",
        "inferred_parameters", "lambda_expression", "scoped_identifier", "enum_constant",
    )  # fmt: skip


def _outermost(file: _File, node: Any) -> bool:
    """Whether *node* is a whole value: not part of a ``+``, a parenthesis or
    a ``String.format`` format read as one text above it."""
    if not _whole_kind(file, node):
        return False
    parent = node.parent
    if parent is None:
        return True
    if parent.type in ("binary_expression", "parenthesized_expression"):
        return False
    if parent.type == "argument_list" and parent.named_children[:1] == [node]:
        call = parent.parent
        return not (
            call is not None and call.type == "method_invocation" and _is_format(file, call)
        )
    return True


def _whole_kind(file: _File, node: Any) -> bool:
    """Whether *node* can be a text on its own: an identifier read as a
    variable (not ``x.f``'s ``x``), a ``String.format``, any other text node."""
    if node.type == "identifier":
        parent = node.parent
        return _reads_variable(node) and not (parent is not None and parent.type == "field_access")
    return node.type != "method_invocation" or _is_format(file, node)


def _in_constant_value(node: Any) -> bool:
    """Whether *node* is (in) the value of a ``static final`` field."""
    decl = _enclosing(node, frozenset({"field_declaration", "constant_declaration"}),
                      stop=_FUNCTIONS | {"lambda_expression", "class_body"})  # fmt: skip
    if decl is None:
        return False
    if decl.type == "constant_declaration" or _owner_type(decl) == "interface":
        return True
    mods = next((c for c in decl.children if c.type == "modifiers"), None)
    words = set(mods.text.decode("utf-8", "replace").split()) if mods is not None else set()
    return {"static", "final"} <= words


def _annotation_name(file: _File, node: Any) -> str:
    name = node.child_by_field_name("name")
    return file.text(name).rsplit(".", 1)[-1] if name is not None else ""


def _jpql(file: _File, annotation: Any) -> bool:
    """Whether *annotation* holds JPQL (``@NamedQuery``, Spring Data JPA's
    ``@Query``, whose native text :meth:`_Reader._query_sites` reads)."""
    name = _annotation_name(file, annotation)
    return name == "NamedQuery" or (
        name in ("Query", "NativeQuery") and file.imports_type(name, _JPA_QUERY)
    )


def _pairs(file: _File, annotation: Any) -> dict[str, Any]:
    """An annotation's arguments by key; a lone value is ``value``."""
    args = annotation.child_by_field_name("arguments")
    out: dict[str, Any] = {}
    for arg in args.named_children if args is not None else ():
        if arg.type == "element_value_pair":
            key, value = arg.child_by_field_name("key"), arg.child_by_field_name("value")
            if key is not None and value is not None:
                out[file.text(key)] = value
        else:
            out["value"] = arg
    return out


def _jpql_site(path: str, line: int, text: str, guard: _Guard) -> StatementSite | None:
    """Resolve only the root entity. Hibernate writes the actual SQL."""
    if "#{" in text:
        return None
    match = re.match(
        r"(?is)\s*(select\s+[^'\"]*?\bfrom|delete(?:\s+from)?|update)\s+([\w$]+)(?=\s|$)",
        text,
    )
    if not match or not (table := guard.entities.get(match[2])):
        return None
    verb = match[1].split()[0].lower()
    return StatementSite(path, line, "sql", "table", table, verb, "open")


def _repository_query(file: _File, node: Any) -> tuple[dict[str, Any], Any, str | None] | None:
    """Spring Data query arguments, method and native flag (None for JPQL)."""
    name = _annotation_name(file, node) if node.type == "annotation" else ""
    if name not in ("Query", "NativeQuery") or not file.imports_type(name, _JPA_QUERY):
        return None
    pairs = _pairs(file, node)
    method = node.parent.parent if node.parent is not None else None
    if method is None or method.type != "method_declaration":
        return None
    flag = _native_flag(file, name, pairs)
    return pairs, method, flag


def _native_flag(file: _File, name: str, pairs: dict[str, Any]) -> str | None:
    """``nativeQuery`` as written (``true`` for ``@NativeQuery``); None when the
    text is JPQL (absent or ``false`` on ``@Query``)."""
    native = pairs.get("nativeQuery")
    if native is None:
        return "true" if name == "NativeQuery" else None
    flag = file.text(native)
    return None if flag == "false" else flag


def _derives_count(file: _File, pairs: dict[str, Any], method: Any) -> bool:
    """Whether Spring writes the count of a paged query itself: no
    ``countQuery``, or a blank one."""
    count = pairs.get("countQuery")
    blank = count is None or file.text(count).strip() in ('""', '""""""')
    return blank and _pageable(file, method)


def _pageable(file: _File, method: Any) -> bool:
    params = method.child_by_field_name("parameters")
    return params is not None and any(
        p.type == "formal_parameter"
        and _type_name(file, p.child_by_field_name("type")) == "Pageable"
        for p in params.named_children
    )


def _count_site(site: StatementSite) -> StatementSite:
    """The count a paged native query sends with no ``countQuery``: Spring
    writes it from the query, so only its table and form are known, and any
    one-call select on the table may be it: open."""
    return replace(
        site, via="open", columns=None, filters=None, clauses=Clauses(computed=True, width=1)
    )


def _type_name(file: _File, node: Any) -> str | None:
    """A declared type's simple name; None for ``var`` or none."""
    if node is None:
        return None
    if node.type == "generic_type":
        node = node.named_children[0] if node.named_children else None
        if node is None:
            return None
    text = file.text(node)
    return None if text == "var" else text.rsplit(".", 1)[-1]


def _declarations(file: _File, fn: Any, name: str) -> list[Any]:
    """The nodes in *fn* that declare a variable *name*: locals, parameters,
    resources, catch and loop variables, lambda parameters."""
    out = []
    for node in file.walk(fn):
        if node.type in ("variable_declarator", "formal_parameter", "catch_formal_parameter",
                         "resource", "enhanced_for_statement", "spread_parameter"):  # fmt: skip
            named = node.child_by_field_name("name")
            if named is not None and file.text(named) == name:
                out.append(node)
        elif node.type == "identifier" and file.text(node) == name and node.parent is not None:
            if node.parent.type in ("lambda_expression", "inferred_parameters"):
                out.append(node)
    return out


def _declared_type(declarator: Any) -> Any:
    parent = declarator.parent
    return parent.child_by_field_name("type") if parent is not None else None


def _send_type(file: _File, node: Any) -> str | None:
    """The send (:data:`_SENDS`) a type declared in *file* is: its name when
    imported from the send's package or written in full there, ``""`` for any
    other type, None for ``var`` or no type."""
    if node is not None and node.type == "generic_type":
        node = node.named_children[0] if node.named_children else None
    if node is None:
        return None
    text = file.text(node)
    if text == "var":
        return None
    simple = text.rsplit(".", 1)[-1]
    spec = _SENDS.get(simple)
    if spec is None:
        return ""
    if "." in text:
        return simple if text.rsplit(".", 1)[0] in spec[0] else ""
    return simple if file.imports_type(simple, spec[0]) else ""


def _chain(file: _File, call: Any) -> set[str]:
    """The methods called on what *call* returns, in the same expression."""
    names = set()
    at = call
    while at.parent is not None and at.parent.type == "method_invocation":
        obj = at.parent.child_by_field_name("object")
        if obj is None or obj.id != at.id:
            break
        at = at.parent
        name = at.child_by_field_name("name")
        if name is not None:
            names.add(file.text(name))
    return names


def _executed_here(file: _File, call: Any, fn: Any) -> bool:
    """Whether the statement ``prepareStatement`` returns is executed in *fn*
    and goes nowhere else: run in the same expression, or held in a local
    (a try-with-resources one too) only ever the receiver of a call."""
    if _chain(file, call) & _EXECUTES:
        return True
    name_node = _held_in(file, call, fn)
    if name_node is None:
        return False
    name = file.text(name_node)
    uses = [
        n for n in file.walk(fn)
        if n.type == "identifier" and file.text(n) == name and n.id != name_node.id
    ]  # fmt: skip
    called = {_called_on(file, n, fn) for n in uses}
    if None in called:
        return False
    # ``executeBatch`` sends the statement only once ``addBatch`` added a row.
    batched = {"addBatch", "executeBatch"} <= called and "clearBatch" not in called
    return bool(called & _EXECUTES) or batched


def _held_in(file: _File, call: Any, fn: Any) -> Any:
    """The name of the one local (or resource) *call*'s value is held in."""
    holder = call.parent
    if holder is None or holder.type not in ("variable_declarator", "resource"):
        return None
    name_node = holder.child_by_field_name("name")
    if name_node is None or len(_declarations(file, fn, file.text(name_node))) != 1:
        return None
    return name_node


def _called_on(file: _File, node: Any, fn: Any) -> str | None:
    """The method called on *node* (``ps.executeQuery()``), in *fn* itself;
    None for any other use."""
    parent = node.parent
    obj = parent.child_by_field_name("object") if parent is not None else None
    if parent is None or parent.type != "method_invocation" or obj is None or obj.id != node.id:
        return None
    called = parent.child_by_field_name("name")
    return file.text(called) if called is not None and not _in_closure(node, fn) else None


def _local_reads(file: _File, fn: Any, name: str) -> list[Any] | None:
    """Every read of the local *name* in *fn*; None when one sits in a
    closure (it may run elsewhere) or outside the block that declares it."""
    declarations = _declarations(file, fn, name)
    if not declarations:
        return None
    block = _enclosing(declarations[0], frozenset({"block", "switch_block_statement_group"}))
    reads = [n for n in file.walk(fn) if n.type == "identifier" and _reads_local(file, n, name)]
    for node in reads:
        if _in_closure(node, fn) or block is None:
            return None
        if not (block.start_byte <= node.start_byte and node.end_byte <= block.end_byte):
            return None
    return reads


def _reads_local(file: _File, node: Any, name: str) -> bool:
    """Whether the identifier *node* reads a variable *name* (not ``x.name``)."""
    parent = node.parent
    return (
        file.text(node) == name
        and _reads_variable(node)
        and not (parent is not None and parent.type == "field_access")
    )


def _declared(file: _File, declarator: Any, child: Any) -> tuple[str, str]:
    value = declarator.child_by_field_name("value")
    name = declarator.child_by_field_name("name")
    if value is None or value.id != child.id or name is None:
        return ("escape", "")
    if declarator.parent is None or declarator.parent.type != "local_variable_declaration":
        return ("escape", "")  # a field: read from any method
    return ("local", file.text(name))


def _assigned(file: _File, stmt: Any, child: Any) -> tuple[str, str]:
    """``q = text`` and ``q = q + text`` hold it in the local ``q``; ``x += text``
    glues it after another text, and ``this.f = text`` stores it."""
    left, right = stmt.child_by_field_name("left"), stmt.child_by_field_name("right")
    if left is not None and left.id == child.id:
        return ("none", "")
    if right is None or right.id != child.id or left is None or left.type != "identifier":
        return ("escape", "")
    return ("local", file.text(left)) if _operator(file, stmt) == "=" else ("escape", "")


def _assigns(file: _File, node: Any, name: str) -> bool:
    left = node.child_by_field_name("left")
    return left is not None and left.type == "identifier" and file.text(left) == name


def _grows_itself(file: _File, right: Any, name: str) -> bool:
    """``q + ...``: the local's own text with more glued at its end."""
    if right.type != "binary_expression" or _operator(file, right) != "+":
        return False
    left = right.child_by_field_name("left")
    return left is not None and left.type == "identifier" and file.text(left) == name


# ---------------------------------------------------------------------------
# What libraries send
# ---------------------------------------------------------------------------


def _guard(texts: Mapping[str, str], read: set[str], unread: UnreadFiles) -> _Guard:
    """The tables a library of the repo may send statements on (module
    docstring). *read* gains the files that decided it."""
    guard = _Guard()
    for path, text in texts.items():
        base = posixpath.basename(path)
        if base in MANIFESTS:
            lowered = text.lower()
            guard.all_open |= bool(_OPENS_ALL_RE.search(lowered))
            guard.jpa |= bool(_JPA_DEPENDENCY_RE.search(lowered))
        elif _unread_mapping(path, text):
            guard.all_open = True  # a mapping this does not read
            read.add(path)
        elif path.endswith(SUFFIX):
            _guard_java(path, text, guard, read)
    if guard.jpa and not guard.all_open:
        _entity_tables(texts, guard, unread)
    return guard


def _unread_mapping(path: str, text: str) -> bool:
    """``orm.xml``, ``hbm.xml``, an entity in another JVM language, or a
    configured naming strategy or mapping file (:func:`_custom_naming`)."""
    if posixpath.basename(path).endswith(("orm.xml", ".hbm.xml")):
        return True
    if path.endswith(OTHER_JVM):
        return bool(MAPS_RE.search(text))
    return bool(CONFIG_RE.search(path)) and _custom_naming(text)


def _guard_java(path: str, text: str, guard: _Guard, read: set[str]) -> None:
    opens, uses_jpa = _imports(text)
    if opens or uses_jpa or MAPS_RE.search(text) or _TABLE_NAME_RE.search(text):
        read.add(path)
    guard.all_open |= opens
    guard.jpa |= uses_jpa
    _simple_inserts(text, guard)


def _custom_naming(text: str) -> bool:
    """Whether a configuration file sets a Hibernate naming strategy whose
    names this does not derive, lists a mapping file, or moves a migration
    library's history table (:data:`_LIBRARY_TABLES`)."""
    if _MAPPING_FILE_RE.search(text) or _HISTORY_TABLE_RE.search(text):
        return True
    return any(not m.group(1).endswith(_KNOWN_NAMING) for m in _NAMING_RE.finditer(text))


def _imports(text: str) -> tuple[bool, bool]:
    """Whether a Java file's imports open every site, and whether they use JPA."""
    opens = bool(_OPENS_ALL_TEXT_RE.search(text))
    jpa = False
    for m in _IMPORT_RE.finditer(text):
        name = m.group(1) + "."
        opens |= name.startswith(_OPENS_ALL_IMPORTS)
        last = m.group(1).rsplit(".", 1)[-1]
        opens |= last.startswith("Jdbc") and not name.startswith(_OWN_JDBC)
        jpa |= name.startswith(_JPA_IMPORTS) and not name.startswith(_VALIDATOR)
    return opens, jpa


def _simple_inserts(text: str, guard: _Guard) -> None:
    """The tables ``SimpleJdbcInsert.withTableName("t")`` writes; one it cannot read opens all."""
    named = _LITERAL_TABLE_RE.findall(text)
    if len(named) != len(_TABLE_NAME_RE.findall(text)):
        guard.all_open = True
    guard.inserts.update(_bare(n) for n in named)


def _record_entity(file: _File, node: Any, entities: dict[str, str | None]) -> None:
    """Keep ambiguous names unresolved, even if a later declaration has a table."""
    names = _mapped_names(file, node, "Entity")
    if not names or node.parent is None:
        return
    entity = names[-1] or names[0]
    if entity in entities:
        entities[entity] = None
        return
    cls = node.parent.parent
    if cls is not None and cls.child_by_field_name("superclass") is not None:
        entities[entity] = None  # the table depends on the inheritance strategy
        return
    table = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", entity).lower()
    for sibling in node.parent.named_children:
        if sibling.type not in ("annotation", "marker_annotation"):
            continue
        name = _annotation_name(file, sibling)
        if name == "Inheritance":
            entities[entity] = None
            return
        if name == "Table":
            mapped = _mapped_names(file, sibling, "Table")
            if mapped is None:
                entities[entity] = None
                return
            if mapped and mapped[0]:
                table = _bare(mapped[0])
    entities[entity] = table


def _entity_tables(texts: Mapping[str, str], guard: _Guard, unread: UnreadFiles) -> None:
    """Every table the repo's JPA mapping names (module docstring)."""
    guard.tables |= _HIBERNATE_TABLES
    entities = 0
    for path, text in texts.items():
        if not path.endswith(SUFFIX) or not MAPS_RE.search(text):
            continue
        if path in unread:
            guard.all_open = True  # the tables it maps are not known
            return
        with unread.reading(path):
            file = _File(path, text)
            for node in file.walk():
                if node.type not in ("annotation", "marker_annotation"):
                    continue
                name = _annotation_name(file, node)
                if name == "Entity":
                    entities += 1
                    _record_entity(file, node, guard.entities)
                names = _mapped_names(file, node, name)
                if names is None:
                    guard.all_open = True
                    continue
                for base in names:
                    variants = _variants(base)
                    guard.tables |= variants
                    guard.prefixes |= {v + "_" for v in variants}
    if not entities:
        guard.all_open = True  # JPA with no entity here: they come from elsewhere


def _mapped_names(file: _File, node: Any, name: str) -> list[str] | None:
    """The table names one mapping annotation says; None when one is not a literal."""
    key = {"Entity": "name", "Table": "name", "SecondaryTable": "name", "JoinTable": "name",
           "CollectionTable": "name", "TableGenerator": "table"}.get(name)  # fmt: skip
    if key is None:
        return []
    out = []
    if name == "Entity":
        cls = node.parent.parent if node.parent is not None else None
        named = cls.child_by_field_name("name") if cls is not None else None
        if named is not None:
            out.append(file.text(named))
    value = _pairs(file, node).get(key) if node.type == "annotation" else None
    if value is not None:
        if value.type != "string_literal":
            return None
        out.append(_string(file, value))
    return out


def _bare(name: str) -> str:
    """A table name without quotes or schema, in lower case."""
    return name.strip().strip('"`[]').rsplit(".", 1)[-1].strip('"`[]').lower()


def _variants(name: str) -> set[str]:
    """The table names a mapped name may become: as written and in snake case
    (Spring Boot's naming strategy), in lower case."""
    bare = name.strip().strip('"`[]').rsplit(".", 1)[-1].strip('"`[]')
    if not bare:
        return set()
    snake = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", bare).replace(".", "_")
    return {bare.lower(), snake.lower()}


def read_java_sites(
    texts: Mapping[str, str], inputs: dict[str, list[str]] | None, unread: UnreadFiles
) -> list[StatementSite]:
    """Every literal SQL site of the Java files of *texts* (``rel path ->
    source``), and each statement of a ``.sql`` file, in a repo with a Java
    build file. Pure; no ``symbol_id`` attached. *inputs*, when given, gains
    the files read. The files of *unread* are left out."""
    roots = _roots(texts)
    java = {p: t for p, t in texts.items() if p.endswith(SUFFIX)}
    if not roots:
        return []
    if not java:
        if inputs is not None:
            inputs["java"] = ["repo"]  # a first Java file is read on the next refresh
        return []
    read: set[str] = set()
    guard = _guard(texts, read, unread)
    reader = _Reader(java, unread)
    out = reader.sites(guard)
    sql = [p for p in sorted(texts) if _classpath_sql(p, roots) and p not in unread]
    for path in sql:
        with unread.reading(path):
            out.extend(sql_file_sites(path, texts[path]))
    if inputs is not None:
        manifests = [p for p in texts if posixpath.basename(p) in MANIFESTS]
        _note_inputs(inputs, {*read, *reader.by_path, *sql, *manifests}, reader)
    return out


def _note_inputs(inputs: dict[str, list[str]], files: set[str], reader: _Reader) -> None:
    inputs["files"] = sorted({*inputs.get("files", ()), *files})
    # A file that comes to read a SQL constant is a new place it is sent from,
    # and a new class named like a superclass or a send may shadow it.
    inputs["java_names"] = sorted(reader.names)
    inputs["java_classes"] = sorted(reader.looked_up | _SENDS.keys())
    inputs["java"] = ["repo"]


def _roots(texts: Mapping[str, str]) -> list[str]:
    """The directories holding a Java build file."""
    return sorted({posixpath.dirname(p) for p in texts if posixpath.basename(p) in MANIFESTS})


def _classpath_sql(path: str, roots: list[str]) -> bool:
    """A ``.sql`` file in a Java module's ``src/main/resources`` (``data.sql``,
    ``import.sql``, migrations): run at start by Spring Boot, Hibernate or a
    migration library, with no Java line showing it."""
    return (
        path.lower().endswith(".sql")
        and ("/src/main/resources/" in path or path.startswith("src/main/resources/"))
        and _under(path, roots)
    )


def _under(path: str, roots: list[str]) -> bool:
    return any(root == "" or path.startswith(root + "/") for root in roots)


CLASS_RE = _CLASS_RE

__all__ = [
    "CONFIG_RE",
    "MANIFESTS",
    "MAPS_RE",
    "OTHER_JVM",
    "PREFILTER_RE",
    "SUFFIX",
    "read_java_sites",
]

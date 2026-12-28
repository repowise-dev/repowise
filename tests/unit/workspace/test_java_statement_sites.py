"""Java literal SQL statement sites (Spring JDBC, ``JdbcClient``, JDBC, native ``@Query``).

Statements are written as ``pg_stat_statements`` stores them (values as
``$n``). Each case pins which method the join names, or that it names none
when the text may be sent elsewhere. The Hibernate cases use the SQL
Hibernate 5 and 6 write for the spring-petclinic schema.
"""

from __future__ import annotations

import pytest
from tree_sitter import Parser

from repowise.core.evidence.statement_join import match_statement, statement_shape
from repowise.core.ingestion.parser.grammars import _get_language
from repowise.core.workspace.statement_sites import _touches, attach_functions, read_sites

POM = """<project><dependencies>
<dependency><groupId>org.springframework.boot</groupId><artifactId>spring-boot-starter-jdbc</artifactId></dependency>
<dependency><groupId>org.hibernate.validator</groupId><artifactId>hibernate-validator</artifactId></dependency>
<dependency><groupId>org.postgresql</groupId><artifactId>postgresql</artifactId></dependency>
</dependencies></project>
"""
JPA_POM = POM.replace("spring-boot-starter-jdbc", "spring-boot-starter-data-jpa")
HEAD = """package app;

import java.util.List;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.jdbc.core.namedparam.NamedParameterJdbcTemplate;
"""
REPO = "src/main/java/app/OwnerRepo.java"


def _spans(texts: dict[str, str]) -> dict[str, list[tuple[int, int, str]]]:
    """Every method and constructor, ``path::Class::method``, as the index stores them."""
    parser = Parser(_get_language("java"))
    spans: dict[str, list[tuple[int, int, str]]] = {}
    for path, text in texts.items():
        if not path.endswith(".java"):
            continue
        source = text.encode()
        stack = [(parser.parse(source).root_node, "")]
        while stack:
            node, owner = stack.pop()
            name = node.child_by_field_name("name")
            label = source[name.start_byte : name.end_byte].decode() if name is not None else ""
            if node.type.endswith(("class_declaration", "interface_declaration")):
                owner = label
            if node.type in ("method_declaration", "constructor_declaration"):
                spans.setdefault(path, []).append(
                    (node.start_point[0] + 1, node.end_point[0] + 1, f"{path}::{owner}::{label}")
                )
            stack.extend((c, owner) for c in node.named_children)
    return spans


def _texts(code: str | dict[str, str], pom: str = POM) -> dict[str, str]:
    texts = {REPO: code} if isinstance(code, str) else dict(code)
    texts.setdefault("pom.xml", pom)
    return texts


def _sites(code: str | dict[str, str], pom: str = POM):  # type: ignore[no-untyped-def]
    texts = _texts(code, pom)
    return attach_functions(read_sites(texts), _spans(texts))


def _issuer(
    code: str | dict[str, str], statement: str, pom: str = POM
) -> tuple[str | None, str | None]:
    match = match_statement(statement_shape(statement), _sites(code, pom))
    return match.issuer, match.symbol_id


def _method(name: str, path: str = REPO, owner: str = "OwnerRepo") -> str:
    return f"{path}::{owner}::{name}"


JDBC_REPO = (
    HEAD
    + """
public class OwnerRepo {
    private static final String FIELDS = "id, first_name, last_name";
    private final JdbcTemplate jdbc;
    private final NamedParameterJdbcTemplate named;

    public OwnerRepo(JdbcTemplate jdbc, NamedParameterJdbcTemplate named) {
        this.jdbc = jdbc;
        this.named = named;
    }

    public List<Owner> byLastName(String name) {
        return named.query(
            "SELECT id, first_name, last_name FROM owners WHERE last_name LIKE :lastName",
            Map.of("lastName", name), MAPPER);
    }

    public Owner byId(int id) {
        return jdbc.queryForObject("SELECT " + FIELDS + " FROM owners WHERE id = ?", MAPPER, id);
    }

    public void rename(int id, String first) {
        String sql = "UPDATE owners SET first_name = ?";
        sql += " WHERE id = ?";
        this.jdbc.update(sql, first, id);
    }

    public int audit(String what) {
        return jdbc.update(\"\"\"
            INSERT INTO audit_log (what, at)
            VALUES (?, now())
            \"\"\", what);
    }
}
"""
)


def test_a_literal_sent_by_jdbc_template_names_its_method() -> None:
    statement = "SELECT id, first_name, last_name FROM owners WHERE last_name LIKE $1"
    assert _issuer(JDBC_REPO, statement) == ("function", _method("byLastName"))


def test_a_constant_glued_into_the_text_is_read() -> None:
    statement = "SELECT id, first_name, last_name FROM owners WHERE id = $1"
    assert _issuer(JDBC_REPO, statement) == ("function", _method("byId"))


def test_a_local_grown_with_plus_equals_reads_as_one_statement() -> None:
    statement = "UPDATE owners SET first_name = $1 WHERE id = $2"
    assert _issuer(JDBC_REPO, statement) == ("function", _method("rename"))


def test_a_text_block_is_read() -> None:
    statement = "INSERT INTO audit_log (what, at) VALUES ($1, now())"
    assert _issuer(JDBC_REPO, statement) == ("function", _method("audit"))


def test_the_same_text_in_two_methods_names_neither() -> None:
    code = JDBC_REPO.replace(
        "public int audit(String what) {",
        """public Owner again(int id) {
        return jdbc.queryForObject("SELECT id, first_name, last_name FROM owners WHERE id = ?", MAPPER, id);
    }

    public int audit(String what) {""",
    )
    statement = "SELECT id, first_name, last_name FROM owners WHERE id = $1"
    assert _issuer(code, statement)[0] == "ambiguous"


def _one_method(body: str, extra: str = "") -> str:
    return (
        HEAD
        + extra
        + """
public class OwnerRepo {
    private JdbcTemplate jdbc;

    public Object run(int id) {
"""
        + body
        + """
    }
}
"""
    )


STATEMENT = "SELECT id, name FROM owners WHERE id = $1"
TEXT = '"SELECT id, name FROM owners WHERE id = ?"'


def test_a_text_sent_from_a_lambda_is_open() -> None:
    code = _one_method(f"return tx.execute(status -> jdbc.queryForList({TEXT}, id));")
    assert _issuer(code, STATEMENT)[0] != "function"


def test_a_text_sent_from_an_anonymous_class_is_open() -> None:
    code = _one_method(
        f"return new Callable<Object>() {{ public Object call() {{ return jdbc.queryForList({TEXT}, id); }} }};"
    )
    assert _issuer(code, STATEMENT)[0] != "function"


def test_a_returned_or_handed_on_text_is_open() -> None:
    assert _issuer(_one_method(f"return {TEXT};"), STATEMENT)[0] != "function"
    assert _issuer(_one_method(f"return helper({TEXT}, id);"), STATEMENT)[0] != "function"
    logged = _one_method(f"String q = {TEXT};\n log.info(q);\n return jdbc.queryForList(q, id);")
    assert _issuer(logged, STATEMENT)[0] != "function"


def test_a_receiver_of_another_type_is_no_send() -> None:
    code = _one_method(f"return jdbc.queryForList({TEXT}, id);").replace(
        "import org.springframework.jdbc.core.JdbcTemplate;\n", "import com.acme.db.JdbcTemplate;\n"
    )
    assert _issuer(code, STATEMENT)[0] != "function"
    var = _one_method(f"var other = make();\n return other.queryForList({TEXT}, id);")
    assert _issuer(var, STATEMENT)[0] != "function"


def test_a_field_of_a_repo_superclass_is_followed() -> None:
    base = (
        HEAD + "\npublic abstract class BaseRepo {\n    protected JdbcTemplate jdbcTemplate;\n}\n"
    )
    child = f"""package app;

public class OwnerRepo extends BaseRepo {{
    public Object run(int id) {{
        return jdbcTemplate.queryForList({TEXT}, id);
    }}
}}
"""
    texts = {"src/main/java/app/BaseRepo.java": base, REPO: child}
    assert _issuer(texts, STATEMENT) == ("function", _method("run"))
    # A superclass from a jar: the field's type is unknown.
    library = {REPO: child.replace("extends BaseRepo", "extends JdbcDaoSupport")}
    assert _issuer(library, STATEMENT)[0] != "function"


def test_jdbc_client_names_the_method_only_when_its_chain_runs_it() -> None:
    head = "import org.springframework.jdbc.core.simple.JdbcClient;\n"
    run = _one_method(f"return client.sql({TEXT}).param(id).query(Owner.class).list();", head)
    run = run.replace("private JdbcTemplate jdbc;", "private JdbcClient client;")
    assert _issuer(run, STATEMENT) == ("function", _method("run"))
    kept = run.replace(".query(Owner.class).list();", ";")
    assert _issuer(kept, STATEMENT)[0] != "function"


def test_a_prepared_statement_executed_in_its_method_names_it() -> None:
    head = "import java.sql.Connection;\nimport java.sql.PreparedStatement;\n"
    body = f"""try (Connection c = ds.getConnection(); PreparedStatement ps = c.prepareStatement({TEXT})) {{
            ps.setInt(1, id);
            return ps.executeQuery();
        }}"""
    assert _issuer(_one_method(body, head), STATEMENT) == ("function", _method("run"))
    handed = _one_method(
        f"Connection c = ds.getConnection();\n return c.prepareStatement({TEXT});", head
    )
    assert _issuer(handed, STATEMENT)[0] != "function"


def test_a_constant_another_file_reads_is_open() -> None:
    code = _one_method("return jdbc.queryForList(Q, id);").replace(
        "private JdbcTemplate jdbc;",
        f"public static final String Q = {TEXT};\n    private JdbcTemplate jdbc;",
    )
    other = "package app;\n\nclass Other { Object go() { return db.queryForList(OwnerRepo.Q); } }\n"
    assert _issuer(code, STATEMENT) == ("function", _method("run"))
    texts = {REPO: code, "src/main/java/app/Other.java": other}
    assert _issuer(texts, STATEMENT)[0] != "function"


NATIVE = """package app;

import org.springframework.data.domain.Page;
import org.springframework.data.domain.Pageable;
import org.springframework.data.jpa.repository.Query;

public interface ReportRepo extends Repository<Report, Long> {

    @Query(value = "SELECT r.id, r.total FROM daily_report r WHERE r.day = :day", nativeQuery = true)
    List<Object[]> forDay(LocalDate day);

    @Query("SELECT r FROM Report r WHERE r.day = :day")
    List<Report> jpql(LocalDate day);

    @Query(value = "SELECT r.id, r.total FROM daily_report r WHERE r.total > :min", nativeQuery = true)
    Page<Object[]> paged(long min, Pageable page);
}
"""
NATIVE_PATH = "src/main/java/app/ReportRepo.java"
REPORT = {
    NATIVE_PATH: NATIVE,
    "src/main/java/app/Report.java": "package app;\nimport jakarta.persistence.*;\n"
    '@Entity @Table(name = "reports") public class Report {}\n',
}


def test_a_native_query_names_its_repository_method() -> None:
    texts = dict(REPORT)
    statement = "SELECT r.id, r.total FROM daily_report r WHERE r.day = $1"
    assert _issuer(texts, statement) == ("function", f"{NATIVE_PATH}::ReportRepo::forDay")
    paged = "SELECT r.id, r.total FROM daily_report r WHERE r.total > $1 offset $2 rows fetch first $3 rows only"
    assert _issuer(texts, paged) == ("function", f"{NATIVE_PATH}::ReportRepo::paged")


def test_jpql_is_never_read_as_sql() -> None:
    sites = _sites(REPORT)
    assert [s.name for s in sites if s.file_path == NATIVE_PATH] == ["daily_report", "reports", "daily_report", "daily_report"]
    local = _one_method(
        'String q = "SELECT o FROM Owner o";\n return em.createQuery(q).getResultList();',
        "import jakarta.persistence.EntityManager;\n",
    ).replace("private JdbcTemplate jdbc;", "private EntityManager em;")
    assert not [s for s in _sites(local) if s.file_path == REPO]


def test_the_count_spring_derives_for_a_paged_native_query_is_not_claimed_elsewhere() -> None:
    other = _one_method(
        'return jdbc.queryForObject("SELECT count(*) FROM daily_report r WHERE r.total > ?", Long.class);'
    )
    texts = {**REPORT, REPO: other}
    count = "select count(*) FROM daily_report r WHERE r.total > $1"
    assert _issuer(texts, count)[0] == "ambiguous"


# ---------------------------------------------------------------------------
# Libraries that write SQL no line shows
# ---------------------------------------------------------------------------

ENTITIES = {
    "src/main/java/app/model/Owner.java": """package app.model;
import jakarta.persistence.*;
@Entity
@Table(name = "owners")
public class Owner { @OneToMany(mappedBy = "owner") private List<Pet> pets; }
""",
    "src/main/java/app/model/Pet.java": """package app.model;
import jakarta.persistence.*;
@Entity @Table(name = "pets")
public class Pet { @ManyToOne private Owner owner; @ManyToOne @JoinColumn(name = "type_id") private PetType type; }
""",
    "src/main/java/app/model/PetType.java": """package app.model;
import jakarta.persistence.*;
@Entity
@Table(name = "types")
public class PetType {}
""",
    "src/main/java/app/model/Visit.java": """package app.model;
import jakarta.persistence.*;
@Entity @Table(name = "visits") public class Visit {}
""",
    "src/main/java/app/model/Vet.java": """package app.model;
import jakarta.persistence.*;
@Entity @Table(name = "vets")
public class Vet {
    @ManyToMany(fetch = FetchType.EAGER)
    @JoinTable(name = "vet_specialties", joinColumns = @JoinColumn(name = "vet_id"),
        inverseJoinColumns = @JoinColumn(name = "specialty_id"))
    private Set<Specialty> specialties;
}
""",
    "src/main/java/app/model/Specialty.java": """package app.model;
import jakarta.persistence.*;
@Entity @Table(name = "specialties") public class Specialty {}
""",
}

#: A JDBC repository beside the entities whose text says what Hibernate's says.
TWIN = (
    HEAD
    + """
public class OwnerRepo {
    private JdbcTemplate jdbc;

    public void remove(int id) { jdbc.update("DELETE FROM owners WHERE id=?", id); }
    public void removePet(int id) { jdbc.update("delete from pets where id=?", id); }
    public void save(Owner o) {
        jdbc.update("UPDATE owners SET address=?, city=?, first_name=?, last_name=?, telephone=? WHERE id=?",
            o.a, o.c, o.f, o.l, o.t, o.id);
    }
    public void add(Owner o) {
        jdbc.update("INSERT INTO owners (address, city, first_name, last_name, telephone, id) VALUES (?, ?, ?, ?, ?, ?)",
            o.a, o.c, o.f, o.l, o.t, o.id);
    }
    public Object one(int id) {
        return jdbc.queryForMap("select o.id, o.address, o.city, o.first_name, o.last_name, o.telephone from owners o where o.id=?", id);
    }
    public Object next() { return jdbc.queryForObject("SELECT nextval('owners_seq')", Long.class); }
    public void unlink(int id) { jdbc.update("DELETE FROM vet_specialties WHERE vet_id = ?", id); }
    public Object pets(int id) {
        return jdbc.queryForList("select p.owner_id, p.id, p.birth_date, p.name, p.type_id from pets p where p.owner_id=? order by p.name", id);
    }
    public void log(String what) { jdbc.update("INSERT INTO audit_log (what) VALUES (?)", what); }
}
"""
)

HIBERNATE_6 = [
    "select o1_0.id,o1_0.address,o1_0.city,o1_0.first_name,o1_0.last_name,o1_0.telephone from owners o1_0 where o1_0.id=$1",
    "select o1_0.id,o1_0.address,o1_0.city,o1_0.first_name,o1_0.last_name,o1_0.telephone,p1_0.owner_id,p1_0.id,p1_0.birth_date,p1_0.name,t1_0.id,t1_0.name from owners o1_0 left join pets p1_0 on o1_0.id=p1_0.owner_id left join types t1_0 on t1_0.id=p1_0.type_id where o1_0.id=$1",
    "select count(o1_0.id) from owners o1_0 where o1_0.last_name like $1 escape $2",
    "insert into owners (address,city,first_name,last_name,telephone,id) values ($1,$2,$3,$4,$5,$6)",
    'insert into owners (address,city,first_name,last_name,telephone) values ($1,$2,$3,$4,$5) RETURNING "id"',
    "update owners set address=$1,city=$2,first_name=$3,last_name=$4,telephone=$5 where id=$6",
    "delete from owners where id=$1",
    "delete from pets where id=$1",
    "select p1_0.owner_id,p1_0.id,p1_0.birth_date,p1_0.name,p1_0.type_id from pets p1_0 where p1_0.owner_id=$1 order by p1_0.name",
    "select s1_0.vet_id,s1_1.id,s1_1.name from vet_specialties s1_0 join specialties s1_1 on s1_1.id=s1_0.specialty_id where s1_0.vet_id=$1",
    "delete from vet_specialties where vet_id=$1",
    "insert into vet_specialties (vet_id,specialty_id) values ($1,$2)",
    "select v1_0.id,v1_0.first_name,v1_0.last_name from vets v1_0",
    "select t1_0.id,t1_0.name from types t1_0 order by t1_0.name",
    "insert into visits (pet_id,visit_date,description,id) values ($1,$2,$3,$4)",
    "select nextval($1)",
    "select nextval('owners_seq')",
]
HIBERNATE_5 = [
    "select owner0_.id as id1_0_0_, owner0_.address as address2_0_0_, owner0_.city as city3_0_0_, owner0_.first_name as first_na4_0_0_, owner0_.last_name as last_nam5_0_0_, owner0_.telephone as telephon6_0_0_ from owners owner0_ where owner0_.id=$1",
    "insert into owners (address, city, first_name, last_name, telephone, id) values ($1, $2, $3, $4, $5, $6)",
    "update owners set address=$1, city=$2, first_name=$3, last_name=$4, telephone=$5 where id=$6",
    "delete from owners where id=$1",
    "select pets0_.owner_id as owner_id6_1_0_, pets0_.id as id1_1_0_, pets0_.id as id1_1_1_, pets0_.birth_date as birth_da2_1_1_, pets0_.name as name3_1_1_ from pets pets0_ where pets0_.owner_id=$1 order by pets0_.name",
    "delete from vet_specialties where vet_id=$1",
    "select specialtie0_.vet_id as vet_id1_3_0_, specialtie0_.specialty_id as specialt2_3_0_, specialty1_.id as id1_2_1_, specialty1_.name as name2_2_1_ from vet_specialties specialtie0_ inner join specialties specialty1_ on specialtie0_.specialty_id=specialty1_.id where specialtie0_.vet_id=$1",
    "select nextval ($1)",
    "select nextval ('hibernate_sequence')",
]


def test_no_hibernate_statement_on_a_mapped_table_is_named() -> None:
    texts = {**ENTITIES, REPO: TWIN}
    sites = _sites(texts, JPA_POM)
    for statement in HIBERNATE_6 + HIBERNATE_5:
        match = match_statement(statement_shape(statement), sites)
        assert match.issuer != "function", statement


def test_a_jdbc_text_on_a_table_jpa_does_not_map_is_named() -> None:
    texts = {**ENTITIES, REPO: TWIN}
    statement = "INSERT INTO audit_log (what) VALUES ($1)"
    assert _issuer(texts, statement, JPA_POM) == ("function", _method("log"))


def test_default_entity_and_join_table_names_stay_open() -> None:
    entity = """package app.model;
import jakarta.persistence.*;
@Entity
public class PetType { @ElementCollection private Set<String> aliases; }
"""
    repo = _one_method(
        'return jdbc.queryForList("SELECT alias FROM pet_type_aliases WHERE pet_type_id = ?", id);'
    )
    plain = _one_method(
        'return jdbc.queryForList("SELECT id, name FROM pet_type WHERE id = ?", id);'
    )
    for code, statement in (
        (repo, "SELECT alias FROM pet_type_aliases WHERE pet_type_id = $1"),
        (plain, "SELECT id, name FROM pet_type WHERE id = $1"),
    ):
        texts = {"src/main/java/app/model/PetType.java": entity, REPO: code}
        assert _issuer(texts, statement, JPA_POM)[0] != "function"


def test_unreadable_mappings_keep_every_site_open() -> None:
    statement = "INSERT INTO audit_log (what) VALUES ($1)"
    constant = {**ENTITIES, REPO: TWIN}
    constant["src/main/java/app/model/Visit.java"] = constant[
        "src/main/java/app/model/Visit.java"
    ].replace('@Table(name = "visits")', "@Table(name = Names.VISITS)")
    assert _issuer(constant, statement, JPA_POM)[0] != "function"
    # JPA with no entity in the repo: the mapping lives in a jar.
    assert _issuer({REPO: TWIN}, statement, JPA_POM)[0] != "function"
    kotlin = {**ENTITIES, REPO: TWIN, "src/main/kotlin/app/Tag.kt": "@Entity class Tag"}
    assert _issuer(kotlin, statement, JPA_POM)[0] != "function"
    orm = {**ENTITIES, REPO: TWIN, "src/main/resources/META-INF/orm.xml": "<entity-mappings/>"}
    assert _issuer(orm, statement, JPA_POM)[0] != "function"


def test_libraries_that_write_sql_open_every_site() -> None:
    statement = "INSERT INTO audit_log (what, at) VALUES ($1, now())"
    assert _issuer(JDBC_REPO, statement)[0] == "function"
    for dependency in ("mybatis-spring-boot-starter", "spring-boot-starter-data-jdbc", "jooq",
                       "spring-session-jdbc", "hibernate-envers"):  # fmt: skip
        pom = POM.replace(
            "postgresql</artifactId>",
            f"postgresql</artifactId><artifactId>{dependency}</artifactId>",
        )
        assert _issuer(JDBC_REPO, statement, pom)[0] != "function", dependency
    gradle = {
        REPO: JDBC_REPO,
        "build.gradle": "implementation 'org.mybatis.spring.boot:mybatis-spring-boot-starter:3.0.3'",
    }
    assert _issuer(gradle, statement, "")[0] != "function"
    security = {
        REPO: JDBC_REPO,
        "src/main/java/app/Security.java": "package app;\nclass Security { void c(A auth) { auth.jdbcAuthentication().dataSource(ds); } }\n",
    }
    assert _issuer(security, statement)[0] != "function"


def test_simple_jdbc_insert_keeps_inserts_on_its_table_open() -> None:
    head = "import org.springframework.jdbc.core.simple.SimpleJdbcInsert;\n"
    code = _one_method(
        'insert = new SimpleJdbcInsert(ds).withTableName("owners");\n'
        'jdbc.update("INSERT INTO owners (name) VALUES (?)", id);\n'
        f"return jdbc.queryForList({TEXT}, id);",
        head,
    )
    assert _issuer(code, "INSERT INTO owners (name) VALUES ($1)")[0] != "function"
    assert _issuer(code, STATEMENT) == ("function", _method("run"))


def test_a_sql_file_statement_makes_the_same_text_ambiguous() -> None:
    texts = _texts(JDBC_REPO)
    texts["src/main/resources/data.sql"] = (
        "INSERT INTO audit_log (what, at) VALUES ('boot', now());\n"
    )
    statement = "INSERT INTO audit_log (what, at) VALUES ($1, now())"
    match = match_statement(
        statement_shape(statement), attach_functions(read_sites(texts), _spans(texts))
    )
    assert match.issuer == "ambiguous"


def test_no_java_build_file_reads_no_java_sites() -> None:
    assert not [s for s in read_sites({REPO: JDBC_REPO}) if s.file_path == REPO]


def test_a_change_to_a_build_file_or_a_read_java_file_refreshes(tmp_path) -> None:  # type: ignore[no-untyped-def]
    inputs: dict[str, list[str]] = {}
    read_sites(_texts(JDBC_REPO), inputs)
    assert _touches(tmp_path, ["pom.xml"], inputs)
    assert _touches(tmp_path, [REPO], inputs)
    (tmp_path / "Plain.java").write_text("class Plain { int x; }\n")
    assert not _touches(tmp_path, ["Plain.java"], inputs)
    (tmp_path / "Mapped.java").write_text("@Entity class Mapped {}\n")
    assert _touches(tmp_path, ["Mapped.java"], inputs)


def test_a_new_file_reading_a_sql_constant_refreshes(tmp_path) -> None:  # type: ignore[no-untyped-def]
    inputs: dict[str, list[str]] = {}
    read_sites(_texts(JDBC_REPO), inputs)
    (tmp_path / "Reader.java").write_text("class Reader { String q = OwnerRepo.FIELDS; }\n")
    assert _touches(tmp_path, ["Reader.java"], inputs)


def test_two_methods_on_one_line_name_neither() -> None:
    code = (
        HEAD
        + "public class OwnerRepo { private JdbcTemplate jdbc; "
        + f"Object a(int id) {{ return jdbc.queryForList({TEXT}, id); }} Object b() {{ return null; }} }}\n"
    )
    assert _issuer(code, STATEMENT)[0] != "function"


def test_a_superclass_of_another_package_is_not_followed() -> None:
    base = HEAD + "\npublic abstract class Base {\n    protected JdbcTemplate jdbcTemplate;\n}\n"
    child = f"""package app.web;

import vendor.Base;

public class OwnerRepo extends Base {{
    public Object run(int id) {{
        return jdbcTemplate.queryForList({TEXT}, id);
    }}
}}
"""
    path = "src/main/java/app/web/OwnerRepo.java"
    texts = {"src/main/java/app/Base.java": base, path: child}
    assert _issuer(texts, STATEMENT)[0] != "function"
    imported = {**texts, path: child.replace("import vendor.Base;", "import app.Base;")}
    assert _issuer(imported, STATEMENT) == ("function", _method("run", path))


def test_a_repo_helper_named_create_query_is_not_jpql() -> None:
    code = _one_method(f"return db.createQuery({TEXT}).list();").replace(
        "private JdbcTemplate jdbc;", "private JdbcTemplate jdbc;\n    private Db db;"
    )
    sender = JDBC_REPO.replace(
        "public int audit(String what) {",
        f"public Object again(int id) {{ return jdbc.queryForList({TEXT}, id); }}\n\n    public int audit(String what) {{",
    )
    texts = {
        REPO: sender,
        "src/main/java/app/Helper.java": code.replace("class OwnerRepo", "class Helper"),
    }
    assert _issuer(texts, STATEMENT)[0] != "function"


def test_a_paged_native_query_leaves_one_call_selects_open() -> None:
    other = _one_method(
        'return jdbc.queryForObject("SELECT sum(r.total) FROM daily_report r WHERE r.total > ?", Long.class);'
    )
    texts = {**REPORT, REPO: other}
    assert (
        _issuer(texts, "SELECT sum(r.total) FROM daily_report r WHERE r.total > $1")[0]
        != "function"
    )


def test_a_custom_naming_strategy_keeps_every_site_open() -> None:
    texts = {**ENTITIES, REPO: TWIN}
    statement = "INSERT INTO audit_log (what) VALUES ($1)"
    assert _issuer(texts, statement, JPA_POM)[0] == "function"
    custom = {
        **texts,
        "src/main/resources/application.yml": "spring:\n  jpa:\n    hibernate:\n      naming:\n"
        "        physical-strategy: com.acme.PrefixNaming\n",
    }
    assert _issuer(custom, statement, JPA_POM)[0] != "function"
    standard = {
        **texts,
        "src/main/resources/application.properties": "spring.jpa.hibernate.naming.physical-strategy="
        "org.hibernate.boot.model.naming.CamelCaseToUnderscoresNamingStrategy\n",
    }
    assert _issuer(standard, statement, JPA_POM)[0] == "function"


def test_a_first_java_file_beside_a_build_file_refreshes(tmp_path) -> None:  # type: ignore[no-untyped-def]
    inputs: dict[str, list[str]] = {}
    read_sites({"pom.xml": POM}, inputs)
    (tmp_path / "First.java").write_text(JDBC_REPO)
    assert _touches(tmp_path, ["First.java"], inputs)


def test_dummy_and_migration_history_tables_stay_open() -> None:
    code = _one_method(
        'jdbc.queryForObject("select owner_seq.nextval from dual", Long.class);\n'
        'jdbc.queryForObject("select 1 from dual", Integer.class);\n'
        'jdbc.queryForObject("SELECT 1 FROM INFORMATION_SCHEMA.SYSTEM_USERS", Integer.class);\n'
        'jdbc.queryForObject("select 1 from sysibm.sysdummy1", Integer.class);\n'
        'return jdbc.queryForList("SELECT version, success FROM flyway_schema_history", id);'
    )
    for statement in (
        "select owner_seq.nextval from dual",
        "select 1 from dual",
        "SELECT 1 FROM INFORMATION_SCHEMA.SYSTEM_USERS",
        "select 1 from sysibm.sysdummy1",
        "SELECT version, success FROM flyway_schema_history",
        'select "installed_rank","version","success" from "public"."flyway_schema_history"',
    ):
        assert _issuer(code, statement)[0] != "function", statement


def test_a_moved_migration_history_table_keeps_every_site_open() -> None:
    texts = _texts(JDBC_REPO)
    statement = "INSERT INTO audit_log (what, at) VALUES ($1, now())"
    assert _issuer(texts, statement)[0] == "function"
    for config in (
        ("src/main/resources/application.properties", "spring.flyway.table=audit_history\n"),
        ("src/main/resources/application.yml", "spring:\n  flyway:\n    table: audit_history\n"),
        (
            "src/main/resources/application.properties",
            "spring.liquibase.database-change-log-table=changes\n",
        ),
    ):
        assert _issuer({**texts, config[0]: config[1]}, statement)[0] != "function", config


def test_naming_strategies_in_hibernate_and_jpa_configuration_open_every_site() -> None:
    texts = {**ENTITIES, REPO: TWIN}
    statement = "INSERT INTO audit_log (what) VALUES ($1)"
    assert _issuer(texts, statement, JPA_POM)[0] == "function"
    custom = "com.acme.PrefixNaming"
    for path, text in (
        (
            "src/main/resources/META-INF/persistence.xml",
            f'<property name="hibernate.physical_naming_strategy" value="{custom}"/>',
        ),
        (
            "src/main/resources/META-INF/persistence.xml",
            f'<property name="hibernate.physical_naming_strategy">{custom}</property>',
        ),
        (
            "src/main/resources/hibernate.cfg.xml",
            f'<property name="hibernate.physical_naming_strategy">{custom}</property>',
        ),
        ("src/main/resources/hibernate.cfg.xml", '<mapping resource="Owner.hbm.xml"/>'),
        ("src/main/resources/hibernate.properties", f"hibernate.physical_naming_strategy={custom}"),
    ):
        assert _issuer({**texts, path: text}, statement, JPA_POM)[0] != "function", text


def test_a_fully_qualified_entity_annotation_maps_its_table() -> None:
    entity = (
        "package app.model;\n"
        '@jakarta.persistence.Entity @jakarta.persistence.Table(name = "audit_log")\n'
        "public class AuditEntry {}\n"
    )
    texts = {**ENTITIES, REPO: TWIN, "src/main/java/app/model/AuditEntry.java": entity}
    assert _issuer(texts, "INSERT INTO audit_log (what) VALUES ($1)", JPA_POM)[0] != "function"


def test_a_hibernate_validator_import_is_not_jpa() -> None:
    validated = JDBC_REPO.replace(
        "import java.util.List;\n",
        "import java.util.List;\nimport org.hibernate.validator.constraints.Length;\n",
    )
    statement = "INSERT INTO audit_log (what, at) VALUES ($1, now())"
    assert _issuer(validated, statement) == ("function", _method("audit"))


def test_a_native_query_sharing_a_line_with_another_method_is_open() -> None:
    shared = NATIVE.replace(
        '\n    @Query(value = "SELECT r.id, r.total FROM daily_report r WHERE r.day = :day"',
        '\n    List<Object[]> earlier(); @Query(value = "SELECT r.id, r.total FROM daily_report r WHERE r.day = :day"',
    )
    assert shared != NATIVE
    texts = {**REPORT, NATIVE_PATH: shared}
    statement = "SELECT r.id, r.total FROM daily_report r WHERE r.day = $1"
    assert _issuer(texts, statement)[0] != "function"


def test_a_native_flag_held_in_a_constant_keeps_the_text_open() -> None:
    flagged = NATIVE.replace(
        'WHERE r.day = :day", nativeQuery = true)', 'WHERE r.day = :day", nativeQuery = NATIVE)'
    )
    sender = _one_method(
        'return jdbc.queryForList("SELECT r.id, r.total FROM daily_report r WHERE r.day = ?", id);'
    )
    assert flagged != NATIVE
    texts = {**REPORT, NATIVE_PATH: flagged, REPO: sender}
    statement = "SELECT r.id, r.total FROM daily_report r WHERE r.day = $1"
    assert _issuer(texts, statement)[0] == "ambiguous"


def test_a_repo_class_named_like_a_send_shadows_the_import() -> None:
    code = _one_method(f"return jdbc.queryForList({TEXT}, id);").replace(
        "import org.springframework.jdbc.core.JdbcTemplate;\n",
        "import org.springframework.jdbc.core.*;\n",
    )
    assert _issuer(code, STATEMENT) == ("function", _method("run"))
    shadow = code.replace(
        "public class OwnerRepo {",
        "public class OwnerRepo {\n    static class JdbcTemplate { Object queryForList(String q, int i) { return q; } }",
    )
    assert shadow != code
    assert _issuer(shadow, STATEMENT)[0] != "function"


def test_a_batch_with_nothing_added_is_not_sent() -> None:
    head = "import java.sql.Connection;\nimport java.sql.PreparedStatement;\n"
    empty = _one_method(
        f"""try (Connection c = ds.getConnection(); PreparedStatement ps = c.prepareStatement({TEXT})) {{
            ps.setInt(1, id);
            return ps.executeBatch();
        }}""",
        head,
    )
    assert _issuer(empty, STATEMENT)[0] != "function"
    added = empty.replace("ps.setInt(1, id);", "ps.setInt(1, id);\n            ps.addBatch();")
    assert _issuer(added, STATEMENT) == ("function", _method("run"))


def test_a_new_class_named_like_a_resolved_superclass_refreshes(tmp_path) -> None:  # type: ignore[no-untyped-def]
    base = (
        HEAD + "\npublic abstract class BaseRepo {\n    protected JdbcTemplate jdbcTemplate;\n}\n"
    )
    child = f"""package app.web;

import app.*;

public class OwnerRepo extends BaseRepo {{
    public Object run(int id) {{ return jdbcTemplate.queryForList({TEXT}, id); }}
}}
"""
    inputs: dict[str, list[str]] = {}
    read_sites(
        _texts(
            {"src/main/java/app/BaseRepo.java": base, "src/main/java/app/web/OwnerRepo.java": child}
        ),
        inputs,
    )
    (tmp_path / "Shadow.java").write_text(
        "package app.web;\nclass BaseRepo { Object jdbcTemplate; }\n"
    )
    assert _touches(tmp_path, ["Shadow.java"], inputs)


def test_a_single_type_import_overrides_a_wildcard_send_package() -> None:
    head = "import java.sql.*;\nimport vendor.Statement;\n"
    code = _one_method(f"Statement st = make();\n return st.executeQuery({TEXT});", head)
    assert _issuer(code, STATEMENT)[0] != "function"
    jdbc = _one_method(
        f"Statement st = make();\n return st.executeQuery({TEXT});", "import java.sql.*;\n"
    )
    assert _issuer(jdbc, STATEMENT) == ("function", _method("run"))


def test_a_unicode_escape_reads_as_its_character() -> None:
    code = _one_method(
        'return jdbc.queryForList("SELECT id, name FROM own\\u0065rs WHERE id = ?", id);'
    )
    assert _issuer(code, STATEMENT) == ("function", _method("run"))
    assert _issuer(code, "SELECT id, name FROM own WHERE id = $1")[0] is None


def test_a_text_sent_as_sql_and_handed_to_create_query_is_open() -> None:
    head = "import jakarta.persistence.EntityManager;\n"
    both = _one_method(
        f"String q = {TEXT};\n if (id > 0) {{ return em.createQuery(q).getResultList(); }}\n"
        " return jdbc.queryForList(q, id);",
        head,
    ).replace(
        "private JdbcTemplate jdbc;", "private JdbcTemplate jdbc;\n    private EntityManager em;"
    )
    other = JDBC_REPO.replace(
        "public int audit(String what) {",
        f"public Object again(int id) {{ return jdbc.queryForList({TEXT}, id); }}\n\n    public int audit(String what) {{",
    )
    texts = {
        REPO: other,
        "src/main/java/app/Both.java": both.replace("class OwnerRepo", "class Both"),
    }
    assert _issuer(texts, STATEMENT)[0] == "ambiguous"


def test_native_query_annotation_and_a_blank_count_query_keep_the_count_open() -> None:
    sender = _one_method(
        'return jdbc.queryForObject("SELECT count(*) FROM daily_report r WHERE r.total > ?", Long.class);'
    )
    count = "select count(*) FROM daily_report r WHERE r.total > $1"
    blank = NATIVE.replace(
        'WHERE r.total > :min", nativeQuery = true)',
        'WHERE r.total > :min", countQuery = "", nativeQuery = true)',
    )
    native = NATIVE.replace(
        "import org.springframework.data.jpa.repository.Query;",
        "import org.springframework.data.jpa.repository.Query;\n"
        "import org.springframework.data.jpa.repository.NativeQuery;",
    ).replace(
        '@Query(value = "SELECT r.id, r.total FROM daily_report r WHERE r.total > :min", nativeQuery = true)',
        '@NativeQuery("SELECT r.id, r.total FROM daily_report r WHERE r.total > :min")',
    )
    for repo in (blank, native):
        assert repo != NATIVE
        texts = {**REPORT, NATIVE_PATH: repo, REPO: sender}
        assert _issuer(texts, count)[0] == "ambiguous"
    paged = "SELECT r.id, r.total FROM daily_report r WHERE r.total > $1 limit $2"
    assert _issuer({**REPORT, NATIVE_PATH: native}, paged) == (
        "function",
        f"{NATIVE_PATH}::ReportRepo::paged",
    )


def test_a_local_class_field_initializer_is_open() -> None:
    code = _one_method(
        f"class Deferred {{ Object rows = jdbc.queryForList({TEXT}, id); }}\n return (Supplier<Object>) Deferred::new;"
    )
    assert _issuer(code, STATEMENT)[0] != "function"


def test_a_cleared_batch_is_not_sent() -> None:
    head = "import java.sql.Connection;\nimport java.sql.PreparedStatement;\n"
    code = _one_method(
        f"""try (Connection c = ds.getConnection(); PreparedStatement ps = c.prepareStatement({TEXT})) {{
            ps.addBatch();
            ps.clearBatch();
            return ps.executeBatch();
        }}""",
        head,
    )
    assert _issuer(code, STATEMENT)[0] != "function"


def test_only_classpath_sql_files_are_read() -> None:
    texts = _texts(JDBC_REPO)
    texts["scripts/report.sql"] = "INSERT INTO audit_log (what, at) VALUES ('x', now());\n"
    statement = "INSERT INTO audit_log (what, at) VALUES ($1, now())"
    assert _issuer(texts, statement) == ("function", _method("audit"))

def test_jpql_root_tables(tmp_path) -> None:  # type: ignore[no-untyped-def]
    code = """import org.springframework.data.jpa.repository.Query;
interface Books {
    @Query("select b from BookEntity b")
    BookEntity find();
    @Query(value = "delete from BookEntity b", nativeQuery = false)
    void remove();
    @Query(\"\"\"
        update VolumeItem v set v.title = :title
        \"\"\")
    void rename();
}
"""
    texts = _texts({
        REPO: code,
        "demo/Book.java": 'package demo; @Entity @Table(name="book") class BookEntity {}',
        "demo/Item.java": 'package demo; @Entity(name="VolumeItem") class Item {}',
    }, JPA_POM)
    inputs: dict[str, list[str]] = {}
    sites = read_sites(texts, inputs)
    assert [(s.verb, s.name, s.line, s.via) for s in sites if s.file_path == REPO] == [
        ("select", "book", 3, "open"),
        ("delete", "book", 5, "open"),
        ("update", "volume_item", 7, "open"),
    ]
    texts["demo/Book.java"] = texts["demo/Book.java"].replace('"book"', '"books"')
    assert _touches(tmp_path, ["demo/Book.java"], inputs)
    assert [s.name for s in _sites(texts) if s.file_path == REPO][:2] == ["books", "books"]


def test_unresolved_jpql_has_no_table() -> None:
    for extra in [
        {"Other.java": "@Entity class Report {}"},
        {"Report.java": "@Entity @Table(name=TABLE) class Report {}"},
        {"Report.java": "@Entity(name=NAME) class Report {}"},
        {"application.properties": "spring.jpa.hibernate.naming.physical-strategy=demo.Custom"},
        {NATIVE_PATH: NATIVE.replace("FROM Report", "FROM #{#entityName}")},
        {NATIVE_PATH: NATIVE.replace("FROM Report", "FROM Missing")},
    ]:
        texts = {**REPORT, **extra}
        if "Report.java" in extra:
            del texts["src/main/java/app/Report.java"]
        assert not [s for s in _sites(texts) if s.file_path == NATIVE_PATH and s.name != "daily_report"]


@pytest.mark.parametrize("projection", [
    "count(b)",
    "count(distinct b.id)",
    "new com.example.BookDto(b.id)",
    "coalesce(max(b.id), 0)",
])
def test_jpql_projection_functions_resolve_root_table(projection: str) -> None:
    texts = {
        REPO: 'import org.springframework.data.jpa.repository.Query; interface Books {'
        f'@Query("select {projection} from BookEntity b") Object find();' + '}',
        "BookEntity.java": '@Entity @Table(name="books") class BookEntity {}',
    }
    assert [(s.name, s.verb, s.via) for s in _sites(texts, JPA_POM)] == [
        ("books", "select", "open"),
    ]


@pytest.mark.parametrize("table, expected", [
    ("", "customer"),
    ('@Table(name="")', "customer"),
    ('@Table(name="customers")', "customers"),
])
def test_jpql_explicit_entity_name_is_the_default_table(table: str, expected: str) -> None:
    texts = {
        REPO: 'import org.springframework.data.jpa.repository.Query; interface Customers {'
        '@Query("select c from Customer c") Object find();'
        '@Query("select c from CustomerEntity c") Object wrongName();}',
        "CustomerEntity.java": f'@Entity(name="Customer") {table} class CustomerEntity {{}}',
    }
    assert [(s.name, s.verb, s.via) for s in _sites(texts, JPA_POM)] == [
        (expected, "select", "open"),
    ]


@pytest.mark.parametrize("inheritance", ["", "@Inheritance", "@Inheritance(strategy=SINGLE_TABLE)"])
def test_jpql_inherited_entity_table_is_not_guessed(inheritance: str) -> None:
    texts = {
        REPO: 'import org.springframework.data.jpa.repository.Query; interface Animals {'
        '@Query("select d from Dog d") Object dogs();'
        '@Query("select p from Poodle p") Object poodles();}',
        "Animal.java": f'@Entity @Table(name="animals") {inheritance} class Animal {{}}',
        "Dog.java": '@Entity class Dog extends Animal {}',
        "Poodle.java": '@Entity class Poodle extends Dog {}',
    }
    assert _sites(texts, JPA_POM) == []


@pytest.mark.parametrize("query", [
    "delete Customer c where c.expired = true",
    "delete Customer",
    "DELETE FROM Customer c WHERE c.expired = true",
    "  DeLeTe   Customer c where c.expired = true",
])
def test_jpql_delete_with_optional_from_resolves_root_table(query: str) -> None:
    texts = {
        REPO: 'import org.springframework.data.jpa.repository.Query; interface Customers {'
        f'@Query("{query}") void remove();' + '}',
        "Customer.java": '@Entity @Table(name="customers") class Customer {}',
    }
    sites = _sites(texts, JPA_POM)
    assert [(s.name, s.verb, s.via, s.symbol_id) for s in sites] == [
        ("customers", "delete", "open", _method("remove", owner="Customers")),
    ]

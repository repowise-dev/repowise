"""Java references to non-repo types, kept beside the graph with fully qualified names."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

import pytest

from repowise.core.ingestion.graph import GraphBuilder
from repowise.core.ingestion.models import FileInfo, TypeMention
from repowise.core.ingestion.parser import parse_file

_CONTROLLER = "src/main/java/com/acme/web/UserController.java"

# A Spring Boot 2 controller: javax imports, a wildcard, a Spring superclass,
# java.lang used without an import, a static import, a repo-local Runtime.
_FILES = {
    _CONTROLLER: """package com.acme.web;

import javax.servlet.http.HttpServletRequest;
import javax.persistence.EntityManager;
import javax.persistence.*;
import org.springframework.web.bind.annotation.RestController;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.security.config.annotation.web.configuration.WebSecurityConfigurerAdapter;
import java.util.List;
import static org.junit.Assert.assertEquals;
import com.acme.util.Helper;

@RestController
public class UserController extends WebSecurityConfigurerAdapter {
    private EntityManager em;
    private Thread worker;

    @GetMapping("/users")
    public List<String> users(HttpServletRequest request) {
        Thread thread = new Thread(() -> {});
        thread.stop();
        worker.interrupt();
        Query q = em.createQuery("x");
        System.exit(1);
        assertEquals(1, 2);
        Helper.help();
        Runtime r = Runtime.getRuntime();
        java.util.Objects.requireNonNull(request);
        return null;
    }
}
""",
    "src/main/java/com/acme/util/Helper.java": """package com.acme.util;

public class Helper {
    public static void help() {}
}
""",
    "src/main/java/com/acme/web/Runtime.java": """package com.acme.web;

public class Runtime {
    public static Runtime getRuntime() { return null; }
}
""",
}


def _build(tmp_path: Path, files: dict[str, str]) -> GraphBuilder:
    builder = GraphBuilder(repo_path=tmp_path)
    for rel, src in files.items():
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(src.encode("utf-8"))
        info = FileInfo(
            path=rel,
            abs_path=str(path),
            language="java",
            size_bytes=path.stat().st_size,
            git_hash="",
            last_modified=datetime.now(),
            is_test=False,
            is_config=False,
            is_api_contract=False,
            is_entry_point=False,
        )
        builder.add_file(parse_file(info, src.encode("utf-8")))
    builder.build()
    return builder


def _rows(builder: GraphBuilder, path: str) -> set[tuple]:
    return {
        (s.line, s.kind, s.module, s.symbol_path, s.binding)
        for s in (builder.external_call_sites or {}).get(path, ())
    }


def test_a_spring_controller_records_every_reference_by_fqn(tmp_path: Path) -> None:
    rows = _rows(_build(tmp_path, _FILES), _CONTROLLER)
    expected = {
        (3, "import", "javax.servlet.http.HttpServletRequest", "", "explicit"),
        (5, "import", "javax.persistence", "", "wildcard"),
        (10, "import", "org.junit.Assert", "assertEquals", "explicit"),
        (13, "annotation", "org.springframework.web.bind.annotation.RestController", "", "explicit"),
        (
            14,
            "extends",
            "org.springframework.security.config.annotation.web.configuration."
            "WebSecurityConfigurerAdapter",
            "",
            "explicit",
        ),
        (15, "type", "javax.persistence.EntityManager", "", "explicit"),
        (16, "type", "java.lang.Thread", "", "implicit"),
        (19, "type", "javax.servlet.http.HttpServletRequest", "", "explicit"),
        (20, "new", "java.lang.Thread", "<init>", "implicit"),
        (21, "call", "java.lang.Thread", "stop", "implicit"),
        (22, "call", "java.lang.Thread", "interrupt", "implicit"),
        (23, "call", "javax.persistence.EntityManager", "createQuery", "explicit"),
        (24, "static_call", "java.lang.System", "exit", "implicit"),
        (28, "static_call", "java.util.Objects", "requireNonNull", "qualified"),
    }
    assert expected <= rows
    # The class extends a Spring type, whose member types and methods are in
    # scope by name: neither the wildcard's Query nor the static import's
    # assertEquals is proven.
    assert not {r for r in rows if r[0] in (23, 25) and r[1] != "call"}
    # The repo's own types are never recorded: not Helper, not the Runtime of
    # the same package that shadows java.lang.Runtime.
    assert not {r for r in rows if "Runtime" in r[2] or "Helper" in r[2] or "acme" in r[2]}


def test_rows_carry_the_import_node_and_caller(tmp_path: Path) -> None:
    builder = _build(tmp_path, _FILES)
    sites = {(s.line, s.kind): s for s in builder.external_call_sites[_CONTROLLER]}
    assert sites[(6, "import")].external_node == (
        "external:org.springframework.web.bind.annotation.RestController"
    )
    assert sites[(6, "import")].caller_symbol_id == f"{_CONTROLLER}::__module__"
    # A JDK type has no graph node to name.
    assert sites[(16, "type")].external_node == ""
    assert sites[(21, "call")].caller_symbol_id == f"{_CONTROLLER}::UserController::users"
    assert sites[(21, "call")].local_name == "thread"
    assert sites[(24, "static_call")].package == "java.lang"


@pytest.mark.parametrize(
    ("src", "holders"),
    [
        # A record's constructor starts on its header line, and no source declares it.
        (
            "@Deprecated record Amount(long cents) implements Comparable<Amount> {\n"
            "    public int compareTo(Amount o) { return 0; }\n}\n",
            "Amount",
        ),
        # A member, or a nested type, starts on the line of a header after its ``{``.
        ("class B extends Thread { Thread m() {\n    return null;\n}\n}\n", "B B::m"),
        ("class P extends Thread { Thread f; class In extends Thread {} }\n", "P P::In"),
        # The type whose header it is, by name, by line and by kind: not its constructor.
        ("class K extends Thread { K() {} }\n", "K"),
        ("class A {\n    class X {}\n}\nclass B {\n    class X extends Thread {}\n}\n", "B::X"),
        # Each kind of type, and each part of its header.
        (
            "class A<T extends Thread> { class C {}\n}\n"
            "interface I extends Thread { class C {}\n}\n"
            "enum E implements Thread { X; class C {}\n}\n"
            "record R(Thread t) implements Comparable<List<List<Thread>>> { class C {}\n}\n"
            "@Deprecated @interface N { class C {}\n}\n",
            "A I E R N",
        ),
        # A name in a member is the member's, in the body of each kind of type.
        (
            "class A {\n    @Deprecated <T extends Thread> void m() {}\n}\n"
            "interface I {\n    Thread m();\n}\n"
            "enum E {\n    X;\n    Thread m() { return null; }\n}\n"
            "@interface N {\n    Class<? extends Thread> v();\n}\n",
            "A::m I::m E::m N::v",
        ),
        # A class declared in a method is no symbol: the method holds its header.
        ("class Outer {\n    void m() { class Local extends Thread {} }\n}\n", "Outer::m"),
    ],
)
def test_a_name_in_a_types_header_is_held_by_the_type(
    tmp_path: Path, src: str, holders: str
) -> None:
    path = "src/p/A.java"
    sites = _build(tmp_path, {path: "package p;\n\n" + src}).external_call_sites[path]
    assert {s.caller_symbol_id for s in sites} == {f"{path}::{h}" for h in holders.split()}


def test_a_member_no_source_declares_holds_no_written_name_but_its_construction(
    tmp_path: Path,
) -> None:
    path = "src/p/Dto.java"
    src = "package p;\nimport lombok.Getter;\nclass Dto {\n    @Getter Thread t = new Thread();\n}"
    sites = _build(tmp_path, {path: src}).external_call_sites[path]
    assert {(s.kind, s.caller_symbol_id) for s in sites if s.kind != "import"} == {
        ("annotation", f"{path}::Dto"),
        ("type", f"{path}::Dto"),
        ("new", f"{path}::Dto::getT"),
    }


def test_jdk_imports_make_no_graph_node(tmp_path: Path) -> None:
    graph = _build(tmp_path, _FILES).graph()
    external = {n for n in graph.nodes if n.startswith("external:")}
    assert not {n for n in external if n.startswith(("external:java.", "external:javax."))}
    assert "external:org.springframework.web.bind.annotation.RestController" in external


def test_wildcards_bind_only_when_one_can_supply_the_name(tmp_path: Path) -> None:
    src = """package p;

import java.util.*;
import java.io.*;
import org.lib.*;

class A<T> {
    Widget w;
    T item;
    void f() {
        CONFIG.load();
        item.run();
    }
}
"""
    rows = _rows(_build(tmp_path, {"src/p/A.java": src}), "src/p/A.java")
    # Three on-demand imports could each hold Widget, and T is a type parameter.
    assert {r for r in rows if r[1] != "import"} == set()


def test_one_wildcard_binds_but_never_an_all_capitals_receiver(tmp_path: Path) -> None:
    src = """package p;

import org.lib.*;

class A<T> {
    Widget w;
    T item;
    void f() {
        CONFIG.load();
        Widget.make();
        item.run();
    }
}
"""
    rows = _rows(_build(tmp_path, {"src/p/A.java": src}), "src/p/A.java")
    assert (6, "type", "org.lib.Widget", "", "wildcard") in rows
    assert (10, "static_call", "org.lib.Widget", "make", "wildcard") in rows
    # A constant, and the type parameter T, are never the wildcard's types.
    assert not {r for r in rows if "CONFIG" in r[2] or r[2].endswith(".T")}


def test_a_repo_member_type_shadows_an_import(tmp_path: Path) -> None:
    src = """package p;

import org.lib.Entry;

class A {
    static class Entry {}
    Entry e;
}
"""
    rows = _rows(_build(tmp_path, {"src/p/A.java": src}), "src/p/A.java")
    assert {r[1] for r in rows} == {"import"}


def test_parser_records_import_lines_and_mentions() -> None:
    src = b"""import java.util.List;
@Deprecated
class A<K> extends B implements C {
    Object o = (Thread) x;
    void f() throws java.io.IOException { new Foo<Bar>(); }
}
"""
    info = FileInfo(
        path="A.java", abs_path="A.java", language="java", size_bytes=len(src), git_hash="",
        last_modified=datetime.now(), is_test=False, is_config=False, is_api_contract=False,
        is_entry_point=False,
    )  # fmt: skip
    parsed = parse_file(info, src)
    assert [(i.module_path, i.line) for i in parsed.imports] == [("java.util.List", 1)]
    mentions = set(parsed.type_mentions)
    assert {
        TypeMention("Deprecated", 2, "annotation", "A"),
        TypeMention("K", 3, "parameter"),
        TypeMention("B", 3, "extends", "A"),
        TypeMention("C", 3, "extends", "A"),
        TypeMention("Object", 4, "type"),
        TypeMention("Thread", 4, "type"),
        TypeMention("java.io.IOException", 5, "type"),
        TypeMention("Foo", 5, "new"),
        TypeMention("Bar", 5, "type"),
    } <= mentions


def test_a_field_path_receiver_is_not_a_type(tmp_path: Path) -> None:
    src = """package p;

import org.lib.Widget;
import static java.util.Map.Entry;

class A {
    void f(Entry e) {
        System.out.println(1);
        Widget.DEFAULT.run();
        new Widget().run();
    }
}
"""
    rows = _rows(_build(tmp_path, {"src/p/A.java": src}), "src/p/A.java")
    calls = {r for r in rows if r[1] in ("call", "static_call")}
    # ``System.out`` and ``Widget.DEFAULT`` are fields; a fluent construction
    # calls the instance method of the type it builds.
    assert calls == {(10, "call", "org.lib.Widget", "run", "explicit")}
    assert (7, "type", "java.util.Map.Entry", "", "explicit") in rows


def test_a_class_with_repo_parents_binds_wildcards_and_static_imports(tmp_path: Path) -> None:
    src = """package p;

import javax.persistence.*;
import java.lang.*;
import static org.junit.Assert.assertEquals;
import static org.junit.Assert.assertTrue;
import static org.hamcrest.Matchers.assertTrue;

class Repo {
    void f(EntityManager em) {
        Query q = em.createQuery("x");
        assertEquals(1, 2);
        assertTrue(true);
        Runnable r = Api::send;
        Object l = new ApplicationListener() { };
    }
    <List> void g(List x) {}
}
"""
    rows = _rows(_build(tmp_path, {"src/p/Repo.java": src}), "src/p/Repo.java")
    # java.lang.* adds no second on-demand import, so the wildcard still decides.
    assert (11, "type", "javax.persistence.Query", "", "wildcard") in rows
    assert (12, "static_call", "org.junit.Assert", "assertEquals", "explicit") in rows
    # Two static imports of assertTrue: overload resolution, not read, decides.
    assert not {r for r in rows if r[0] == 13}
    # A method reference names a method without calling it.
    assert not {r for r in rows if r[0] == 14 and r[1] != "type"}
    # An anonymous class extends its type; no constructor of it is known to run.
    assert (15, "extends", "javax.persistence.ApplicationListener", "", "wildcard") in rows
    assert not {r for r in rows if r[0] == 15 and r[1] == "new"}
    # List is a type parameter of the file.
    assert not {r for r in rows if r[0] == 17}


def test_a_constant_a_static_import_binds_is_no_type(tmp_path: Path) -> None:
    src = """package p;

import static org.lib.Logs.LOG;

class A {
    void f() { LOG.info("x"); }
}
"""
    rows = _rows(_build(tmp_path, {"src/p/A.java": src}), "src/p/A.java")
    assert {r[1] for r in rows} == {"import"}


def test_an_on_demand_import_of_members_leaves_a_wildcard_ambiguous(tmp_path: Path) -> None:
    src = """package p;

import static java.util.Map.*;
import java.util.*;

class A {
    Entry e;
}
"""
    rows = _rows(_build(tmp_path, {"src/p/A.java": src}), "src/p/A.java")
    # Entry is java.util.Map.Entry: no java.util.Entry exists.
    assert {r[1] for r in rows} == {"import"}
    alone = _rows(
        _build(tmp_path / "b", {"src/p/A.java": src.replace("import java.util.*;\n", "")}),
        "src/p/A.java",
    )
    # Nor does the static import name the type by itself.
    assert {r[1] for r in alone} == {"import"}


def test_a_member_of_a_starred_repo_type_wins(tmp_path: Path) -> None:
    files = {
        "src/p/A.java": """package p;

import static q.Outer.*;
import java.util.*;

class A {
    Entry e;
    List l;
}
""",
        "src/q/Outer.java": "package q;\npublic class Outer { public static class Entry {} }\n",
    }
    rows = _rows(_build(tmp_path, files), "src/p/A.java")
    assert {r for r in rows if r[1] != "import"} == {
        (8, "type", "java.util.List", "", "wildcard")
    }


def test_a_wildcard_of_a_class_brings_in_only_its_own_member_types(tmp_path: Path) -> None:
    """``import q.Outer.*;`` brings in ``Outer.Mid``, not ``Outer.Mid.Entry``; ``r.Outer`` too."""
    files = {
        "src/p/A.java": "package p;\n\nimport q.Outer.*;\nimport r.Outer.*;\nimport org.lib.*;\n\n"
        "class A {\n    Entry e;\n    Mid m;\n}\n",
        "src/q/Outer.java": "package q;\npublic class Outer {\n"
        "    public static class Mid { public static class Entry {} }\n}\n",
        "src/r/Outer.java": "package r;\npublic class Outer {\n    public static class Mid {}\n}\n",
    }
    rows = _rows(_build(tmp_path, files), "src/p/A.java")
    assert (8, "type", "org.lib.Entry", "", "wildcard") in rows
    assert not {row for row in rows if row[1] == "type" and row[2].endswith(".Mid")}


def test_a_member_type_inherited_through_a_repo_parent_is_not_the_wildcards(
    tmp_path: Path,
) -> None:
    files = {
        "src/p/A.java": """package p;

import org.lib.*;

class A extends B {
    State s;
}
""",
        "src/p/B.java": "package p;\n\npublic class B extends Thread { }\n",
    }
    rows = _rows(_build(tmp_path, files), "src/p/A.java")
    # Thread.State, inherited, shadows whatever org.lib holds.
    assert {r[1] for r in rows} == {"import"}


@pytest.mark.parametrize(
    ("src", "expected"),
    [
        # A top-level supertype sees no member type (JLS 6.3).
        (
            "import java.util.*;\n\nclass Bag extends ArrayList<Bag> {}\n",
            {(5, "extends", "java.util.ArrayList", "", "wildcard")},
        ),
        # A nested type's header is in the body around it: Thread may declare an ArrayList.
        (
            "import java.util.*;\n\nclass O extends Thread { class In extends ArrayList<In> {} }\n",
            {(5, "extends", "java.lang.Thread", "", "implicit")},
        ),
        # A repo member type that a single-type import names wins over the wildcard.
        (
            "import p.H.Cb;\nimport org.lib.*;\n\nclass B implements Cb {}\nclass H { interface Cb {} }\n",
            set(),
        ),
    ],
)
def test_a_top_level_supertype_binds_a_wildcard(tmp_path: Path, src: str, expected: set) -> None:
    path = "src/p/A.java"
    rows = _rows(_build(tmp_path, {path: "package p;\n\n" + src}), path)
    assert {r for r in rows if r[1] != "import"} == expected


def test_default_package_siblings_shadow_java_lang_and_wildcards(tmp_path: Path) -> None:
    files = {
        "A.java": "import java.util.*;\n\nclass A {\n    Stack s;\n    Thread t;\n}\n",
        "Stack.java": "class Stack { }\n",
        "Thread.java": "class Thread { }\n",
    }
    rows = _rows(_build(tmp_path, files), "A.java")
    assert {r[1] for r in rows} == {"import"}


def test_a_javax_type_the_repo_declares_is_not_recorded(tmp_path: Path) -> None:
    files = {
        "src/p/A.java": """package p;

import javax.inject.Provider;
import javax.inject.Named;

class A {
    Provider p;
    Named n;
}
""",
        "src/javax/inject/Provider.java": (
            "package javax.inject;\n\npublic interface Provider { }\n"
        ),
    }
    rows = _rows(_build(tmp_path, files), "src/p/A.java")
    assert {(r[0], r[2]) for r in rows} == {(4, "javax.inject.Named"), (8, "javax.inject.Named")}


def test_loop_and_resource_variables_name_and_type_their_receivers(tmp_path: Path) -> None:
    src = """package p;

import org.lib.Widget;

class A {
    void f(Iterable<Widget> all) {
        for (Widget each : all) {
            each.run();
        }
        try (Widget open = Widget.open()) {
            open.close();
        }
    }
}
"""
    rows = _rows(_build(tmp_path, {"src/p/A.java": src}), "src/p/A.java")
    widget = "org.lib.Widget"
    assert {
        (7, "type", widget, "", "explicit"),
        (8, "call", widget, "run", "explicit"),
        (10, "type", widget, "", "explicit"),
        (10, "static_call", widget, "open", "explicit"),
        (11, "call", widget, "close", "explicit"),
    } <= rows


def test_the_call_resolver_reuses_the_builds_package_index(tmp_path: Path, monkeypatch) -> None:
    from repowise.core.ingestion.resolvers import jvm_workspace

    built = []
    build = jvm_workspace.build_jvm_workspace_index
    monkeypatch.setattr(
        jvm_workspace, "build_jvm_workspace_index", lambda ctx: built.append(1) or build(ctx)
    )
    _build(tmp_path, _FILES)
    assert built == [1]


def test_calls_the_types_package_does_not_run_are_not_credited_to_it(tmp_path: Path) -> None:
    src = """package p;

import java.util.*;
import java.util.Date;
import static java.util.Objects.toString;
import org.lib.Widget;

class A {
    static class Owner { class Date {} }
    void f(Owner o, String[] xs) {
        o.new Date();
        xs.clone();
        toString();
        new Widget() { }.run();
    }
    @SuppressWarnings({"unchecked"})
    <T> T g(T t) { return t; }
}
"""
    rows = _rows(_build(tmp_path, {"src/p/A.java": src}), "src/p/A.java")
    # Owner's own Date, an array's clone, and the toString every class inherits.
    assert not {r for r in rows if r[0] in (11, 12, 13)}
    assert {r for r in rows if r[0] == 14} == {
        (14, "extends", "org.lib.Widget", "", "explicit"),
        (14, "call", "org.lib.Widget", "run", "explicit"),
    }
    assert not {r for r in rows if r[2].endswith(".T")}


def test_single_segment_java_wildcard_import_is_parsed_and_recorded(tmp_path: Path) -> None:
    src = (
        "package app;\n"
        "import shop.*;\n"
        "import shop.cart.*;\n"
        "import static util.Text.*;\n"
        "import spaced. *;\n"
        "import noted.* /* why */;\n"
        "class M {}\n"
    )
    rows = _rows(_build(tmp_path, {"src/app/M.java": src}), "src/app/M.java")
    assert {
        (2, "import", "shop", "", "wildcard"),
        (3, "import", "shop.cart", "", "wildcard"),
        (4, "import", "util.Text", "", "wildcard"),
        (5, "import", "spaced", "", "wildcard"),
        (6, "import", "noted", "", "wildcard"),
    } <= rows

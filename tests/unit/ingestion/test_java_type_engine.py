"""Java calls answered from types. A case marks the calls it asks about as ``«n»name(...)``
and says which definitions each one runs."""

from __future__ import annotations

import re
import time
from datetime import datetime
from pathlib import Path

import pytest
import tree_sitter_java
from tree_sitter import Language, Parser

from repowise.core.ingestion.call_resolver import CallResolver
from repowise.core.ingestion.models import FileInfo, ParsedFile
from repowise.core.ingestion.parser import ASTParser
from repowise.core.ingestion.parser.flow import _STUBS
from repowise.core.ingestion.type_engine import evaluate

_MARK = re.compile("«(\\w+)»")
_LANGUAGES = {".java": "java", ".kt": "kotlin", ".scala": "scala"}


def _parsed(files: dict[str, str], root: Path = Path(".")) -> dict[str, ParsedFile]:
    parsed = {}
    for path, text in files.items():
        plain = _MARK.sub("", text).encode()
        info = FileInfo(
            path=path,
            abs_path=str(root / path),
            language=_LANGUAGES[Path(path).suffix],
            size_bytes=len(plain),
            git_hash="",
            last_modified=datetime.now(),
            is_test=False,
            is_config=False,
            is_api_contract=False,
            is_entry_point=False,
        )
        parsed[path] = ASTParser().parse_file(info, plain)
    return parsed


def _ask(files: dict[str, str], root: Path | None = None, *, whole: bool = False) -> dict[str, str]:
    """What each marked call runs, as ``Class.method``, or *whole* symbol ids; ``?reason``
    where nobody can say."""
    parsed = _parsed(files, root or Path("."))
    resolver = CallResolver(parsed, {path: set() for path in parsed}, repo_path=root)
    found: dict[str, str] = {}
    for path, text in files.items():
        for mark in _MARK.finditer(text):
            at = len(_MARK.sub("", text[: mark.start()]).encode())
            answer = resolver._engine_for(path).answers(path)[at]
            names = sorted(
                s if whole else s.partition("::")[2].replace("::", ".") for s in answer.symbols
            )
            unknown = f"?{answer.unknown}" if answer.unknown else "outside"
            found[mark[1]] = " ".join(names) or unknown
    return found


def _one(text: str) -> dict[str, str]:
    return _ask({"app/M.java": "package app;\n" + text})


def _in(members: str, body: str) -> dict[str, str]:
    return _one(
        f"import java.util.*;\nimport java.util.function.*;\nclass T {{\n{members}\nvoid go() {{ {body} }}\n}}"
    )


# -- Overloads ---------------------------------------------------------------


@pytest.mark.parametrize(
    ("members", "call", "expected"),
    [
        ("void f(long a) {} void f(Integer a) {} void f(int... a) {}", "«1»f(1);", "T.f#1(long)"),
        ("void f(Object a) {} void f(int... a) {}", "«1»f(1);", "T.f#1(Object)"),
        ("void f(Object a) {} void f(String a) {}", "«1»f(null);", "T.f#1(String)"),
        ("void f(String a) {} void f(Integer a) {}", "«1»f(null);", "?overload"),
        ("void f(char a) {} void f(int a) {}", "«1»f('a');", "T.f#1(char)"),
        ("void f(char a) {} void f(int a) {}", "«1»f('a' + 1);", "T.f#1(int)"),
        ("void f(Runnable a) {} void f(Supplier<T> a) {}", "«1»f(() -> { });", "T.f#1(Runnable)"),
        ("void f(Runnable a) {} void f(Supplier<T> a) {}", "«1»f(() -> this);", "T.f#1(Supplier)"),
        (
            "void f(Iterable<T> a) {} void f(List<T> a) {}",
            "«1»f(new ArrayList<>());",
            "T.f#1(List)",
        ),
        ("void f(String a) {} void f(T a) {}", "«1»f(lib.Outside.make());", "?overload"),
        (
            "void f(java.util.concurrent.ThreadFactory a, int b) {}",
            "«1»f(Thread::new, 1);",
            "T.f",
        ),
        (
            "void f(Object a, Throwable b) {} void f(Object a, CharSequence b) {}",
            "try { } catch (lib.OutsideException e) { «1»f(this, e); }",
            "T.f#2(Object,Throwable)",
        ),
        (
            "void f(Function<T, T> a, AutoCloseable... b) {} void f(AutoCloseable... b) {}",
            "Scanner s = null; java.io.Reader r = null; «1»f(s, r);",
            "T.f#1",
        ),
    ],
)
def test_the_overload_the_language_picks(members: str, call: str, expected: str) -> None:
    assert _in(members, call) == {"1": expected}


@pytest.mark.parametrize(
    ("taken", "given", "fits"),
    [
        ("List<String>", "List<Integer>", False),
        ("List<String>", "List<String>", True),
        ("List<Number>", "List<Integer>", False),
        ("List<Object>", "List<String>", False),
        ("Collection<String>", "ArrayList<Integer>", False),
        ("List<? extends Number>", "List<Integer>", True),
        ("List<? extends Number>", "List<String>", False),
        ("List<? super Integer>", "List<Number>", True),
        ("List<? super Integer>", "List<String>", False),
        ("List<?>", "List<Integer>", True),
        ("List", "List<Integer>", True),
        ("Map<String, Integer>", "Map<String, Integer>", True),
        ("Map<String, Integer>", "HashMap<String, Long>", False),
        ("Map<String, List<Integer>>", "Map<String, List<Long>>", False),
        ("Map<String, ? extends List<?>>", "Map<String, List<Long>>", True),
        ("Map<String, ? extends List<Integer>>", "Map<String, List<Long>>", False),
        ("List<String>[]", "List<Integer>[]", False),
        ("List<String>[]", "ArrayList<String>[]", True),
        ("List<int[]>", "List<long[]>", False),
        ("List<String>", "Names", True),
        ("List<Integer>", "Names", False),
        ("List<String>", "List<Object>", False),
        ("List<String>", "List<?>", False),
        ("List<String>", "List<? extends String>", False),
        ("List<String>", "List<? super String>", False),
        ("List<?>", "List<? super String>", True),
        ("List<?>", "List<Object>", True),
        ("List<? extends Number>", "List<? extends Integer>", True),
        ("List<? extends Number>", "List<?>", False),
        ("List<? extends Number>", "List<Object>", False),
        ("List<? extends Number>", "List<? super Integer>", False),
        ("List<? extends Object>", "List<? super Integer>", True),
        ("List<? super Integer>", "List<? super Number>", True),
        ("List<? super Integer>", "List<Object>", True),
        ("List<? super Number>", "List<? super Integer>", False),
        ("List<? super Integer>", "List<?>", False),
        ("List<? super Integer>", "List<? extends Integer>", False),
        ("Map<String, List<?>>", "Map<String, List<Long>>", False),
        ("Map<String, List<?>>", "Map<String, List<?>>", True),
        # Inside another type a raw one is no other type.
        ("Map<String, List<Long>>", "Map<String, List>", False),
        ("List<? extends List<Long>>", "List<List>", False),
        ("List<List>", "List<List<Long>>", False),
        # A type parameter of the code around is one type.
        ("List<String>", "List<K>", False),
        ("List<? super String>", "List<K>", False),
        ("List<? extends Number>", "List<K>", False),
        ("List<? extends Object>", "List<K>", True),
        ("List<Object>", "List<? super Object>", True),
        # What is not known, or was written without, keeps nothing out.
        ("List<String>", "List", True),
        ("List<? extends Number>", "List", True),
        ("List<? super Integer>", "List", True),
        ("List<String>", "List<lost.Type>", False),
        ("List<String>", "List<Lost>", True),
        ("List<Lost>", "List<String>", True),
        ("List<K>", "List<String>", True),
    ],
)
def test_type_arguments_rule_an_overload_out(taken: str, given: str, fits: bool) -> None:
    found = _in(
        f"static class Names extends ArrayList<String> {{}}\n"
        f"<K> void f({taken} a) {{}} void f(Object a) {{}} <K> void go({given} a) {{ «1»f(a); }}",
        "",
    )
    assert (found["1"] != "T.f#1(Object)") is fits


@pytest.mark.parametrize(
    ("members", "call", "expected"),
    [
        # The place of a call has a say in what it gives.
        ("void f(List<Number> a) {}", "«1»f(Arrays.asList(1, 2));", "List"),
        ("void f(List<Number> a) {}", "«1»f(new ArrayList<>());", "List"),
        ("void f(List<Number> a) {}", "«1»f(this == null ? List.of(1) : List.of(2));", "List"),
        ("void f(List<String> a) {}", "«1»f(Arrays.asList(1, 2));", "Object"),
        ("void f(List<Number> a) {}", "«1»f(new ArrayList<Integer>());", "Object"),
        ("void f(Class<String> a) {}", "«1»f(Integer.class);", "Object"),
        ("void f(Class<Integer> a) {}", "«1»f(int.class);", "Class"),
        ("void f(Class<? extends Number> a) {}", "«1»f(Integer.class);", "Class"),
    ],
)
def test_the_type_arguments_of_what_a_call_gives(members: str, call: str, expected: str) -> None:
    found = _in(f"{members} void f(Object a) {{}} void f(Object a, Object b) {{}}", call)
    assert found["1"].partition("(")[2].startswith(expected)


def test_type_arguments_count_for_each_of_an_open_list() -> None:
    members = "void f(List<String>... a) {} void f(Object a, Object b) {} void f(Object... a) {}"
    head = "List<String> s = null; List<Integer> i = null; "
    # Of a list of any length only where nothing else takes the arguments.
    assert _in(members, f"{head} «1»f(s, s);")["1"] == "T.f#2"
    found = _in(members, f"{head} «1»f(s, s, s); «2»f(s, s, i); «3»f(i);")
    assert found["1"] != found["2"] == found["3"]


def test_a_receiver_settles_the_type_arguments_of_a_parameter() -> None:
    found = _one("""
import java.util.*;
class Shelf<E> { void f(List<E> a) {} void f(Object a) {} }
class Use {
    void go(Shelf<String> s, Shelf<? extends Number> n, Shelf raw, List<Integer> a) {
        s.«1»f(a); n.«2»f(a); raw.«3»f(a);
    }
}
""")
    assert found == {"1": "Shelf.f#1(Object)", "2": "Shelf.f#1(List)", "3": "Shelf.f#1(List)"}


@pytest.mark.parametrize(
    ("given", "expected"),
    [
        ("List", "Sub"), ("List<String>", "Sub"), ("List<Integer>", "Base"),
        ("List<Object>", "Base"), ("List<?>", "Base"), ("List<? super String>", "Base"),
    ],
)  # fmt: skip
def test_an_inherited_overload_is_meant_where_the_type_arguments_differ(
    given: str, expected: str
) -> None:
    files = {
        "p/Base.java": "package p; class Base { void f(Object a) {} }",
        "p/Sub.java": "package p; import java.util.*; class Sub extends Base { void f(List<String> a) {} }",
        "p/Use.java": f"package p; import java.util.*; class Use {{ void go(Sub s, {given} a) {{ s.«1»f(a); }} }}",
    }
    assert _ask(files)["1"].startswith(f"{expected}.f")


@pytest.mark.parametrize(
    ("given", "copied", "taken"),
    [
        ("List<String>", "List", "String"),
        ("List<? extends String>", "List", "String"),
        ("List<Integer>", "Object", "Object"),
        ("List<?>", "Object", "Object"),
        ("List<? super String>", "Object", "Object"),
        ("List", "List", "Object"),
    ],
)
def test_what_a_wildcard_leaves_to_a_copy_and_a_lambda(given: str, copied: str, taken: str) -> None:
    members = (
        "void f(List<String> a) {} void f(String a) {} void f(Object a) {}"
        "<E> List<E> copy(Collection<? extends E> a) { return null; }"
        f"void go({given} a) {{ «1»f(copy(a)); a.forEach(x -> «2»f(x)); «3»f(new ArrayList<>(a)); }}"
    )
    found = _in(members, "")
    assert found["1"] == f"T.f#1({copied})"
    assert found["2"] == f"T.f#1({taken})"
    assert found["3"] == f"T.f#1({copied})"


def test_what_a_wildcard_hands_out() -> None:
    members = "void f(String a) {} void f(Object a) {} <E> void e(List<? extends E> a, List<E> b) {}"
    head = "List<? super String> l = null; List<? extends String> m = null; List<?> n = null; "
    body = "«1»f(l.get(0)); «2»f(m.get(0)); «3»f(n.get(0)); for (String s : m) «4»f(s); for (var s : l) «5»f(s);"
    assert _in(members, head + body) == {
        "1": "T.f#1(Object)", "2": "T.f#1(String)", "3": "T.f#1(Object)",
        "4": "T.f#1(String)", "5": "T.f#1(Object)",
    }  # fmt: skip


def test_type_arguments_do_not_refuse_the_only_method_that_fits() -> None:
    members = "void f(List<String> a) {} void f(int a) {}"
    assert _in(members, "List<Integer> a = null; «1»f(a);") == {"1": "T.f#1(List)"}


@pytest.mark.parametrize(
    ("first", "second", "expected"),
    [
        ("Integer", "Integer", "Integer"),
        ("int", "int", "int"),
        ("boolean", "boolean", "boolean"),
        ("int", "Integer", "int"),
        ("int", "long", "long"),
        ("Integer", "Long", "long"),
        ("Byte", "Short", "short"),
        ("Byte", "Character", "int"),
        ("Integer", "double", "double"),
        ("Boolean", "Boolean", "Boolean"),
        ("Boolean", "boolean", "boolean"),
        ("Integer", "String", "Object"),
        ("Integer", "Object", "Object"),
    ],
)
def test_the_type_of_a_conditional(first: str, second: str, expected: str) -> None:
    kinds = dict.fromkeys((expected, "Object", "Integer", "Boolean", "int", "long", "double"))
    methods = " ".join(f"void f({kind} a) {{}}" for kind in kinds)
    for written in ("c ? a : b", "c ? b : a"):
        members = (
            f"{methods} void go(boolean c, int n, {first} a, {second} b) {{ «1»f({written}); }}"
        )
        assert _in(members, "") == {"1": f"T.f#1({expected})"}, written


@pytest.mark.parametrize(
    ("written", "expected"),
    [
        ("c ? 'a' : 0", "char"),
        ("c ? 0x41 : a", "char"),
        ("c ? 'a' : -1", "int"),
        ("c ? 'a' : 70_000", "int"),
        ("c ? 'a' : n", "int"),
        ("c ? 'a' : 1L", "long"),
        ("c ? 1 : null", "Integer"),
        ("c ? (char) 65 : 1 + 2", "char"),
        ("c ? 'a' : (1 << 4) | 3 & ~0", "char"),
        ("c ? 'a' : 1 << 16", "int"),
        ("c ? 'a' : -7 / 2 + 3", "char"),
        ("c ? 'a' : -7 / 2 + 2", "int"),
        ("c ? 'a' : -7 % 4 + 3", "char"),
        ("c ? 'a' : (byte) 200", "int"),
        ("c ? 'a' : (int) 5L", "char"),
        ("c ? 'a' : (Integer) 5", "int"),
        ("c ? 'a' : 0xFFFFFFFF", "int"),
        ("c ? 'a' : 1 / 0", "int"),
        ("c ? 'a' : '\\n' + 1", "char"),
        ("c ? 'a' : LIMIT", "char"),
        ("c ? 'a' : T.LIMIT * 2", "char"),
        ("c ? 'a' : this.LIMIT", "int"),
        ("c ? 'a' : FAR", "int"),
        ("c ? 'a' : HIGH", "int"),
        ("c ? 'a' : MADE", "int"),
        ("c ? 'a' : LOOSE", "int"),
        ("c ? 'a' : BOXED", "int"),
        ("c ? 'a' : near", "char"),
        ("c ? 'a' : late", "int"),
        ("c ? 'a' : open", "int"),
        ("c ? 'a' : K.TWO", "char"),
        ("c ? 'a' : (true ? 1 : 2)", "char"),
        ("c ? 'a' : (LIMIT > 0 && !false ? 1 : 1 << 20)", "char"),
        ("c ? 'a' : (LIMIT == 2 ? 1 : 1 << 20)", "int"),
        ("c ? 'a' : (c ? 1 : 2)", "int"),
        ("true ? 'a' : (false ? 'b' : 3)", "char"),
        # Its value is written where nobody read it.
        ("c ? 'a' : Character.MIN_RADIX", "?overload"),
        ("c ? 'a' : ROUND", "?overload"),
    ],
)
def test_a_constant_in_a_conditional(written: str, expected: str) -> None:
    kinds = ("char", "int", "long", "Integer", "Object")
    methods = " ".join(f"void f({kind} a) {{}}" for kind in kinds)
    fields = (
        "interface K { int ONE = 1, TWO = ONE + 1; } static final int LIMIT = 1, FAR = 1 << 20;"
        "static final int HIGH = LIMIT - 2; static final int MADE = make(); static int LOOSE = 1;"
        "static final Integer BOXED = 1; static final int ROUND = ROUND + 1; static int make() { return 1; }"
    )
    local = "final int near = LIMIT + 1; final int late; late = 1; int open = 1;"
    go = f"void go(boolean c, int n, Character a) {{ {local} «1»f({written}); }}"
    members = f"{fields} {methods} {go}"
    found = _in(members, "")["1"]
    assert found == (expected if expected[0] == "?" else f"T.f#1({expected})")


@pytest.mark.parametrize(
    ("first", "second", "expected"),
    [
        ("Integer", "Integer", "Integer"),
        ("int", "int", "int"),
        ("int", "long", "long"),
        ("Integer", "Long", "Object"),
        ("Byte", "Short", "Object"),
        ("Byte", "Character", "Object"),
        ("Integer", "String", "Object"),
        ("Boolean", "Boolean", "Boolean"),
    ],
)
def test_each_arm_of_a_switch_has_to_fit(first: str, second: str, expected: str) -> None:
    kinds = dict.fromkeys((expected, "Object", "int", "long", "short"))
    methods = " ".join(f"void f({kind} a) {{}}" for kind in kinds)
    for written in ("case 1 -> a; default -> b;", "case 1: yield b; default: yield a;"):
        go = f"void go(int n, {first} a, {second} b) {{ «1»f(switch (n) {{ {written} }}); }}"
        assert _in(f"{methods} {go}", "") == {"1": f"T.f#1({expected})"}, written


def test_an_arm_of_a_library_nobody_read_leaves_the_others_to_count() -> None:
    members = "void f(T a) {} void f(String a) {}"
    assert _in(members, "«1»f(this == null ? lib.Outside.one() : new T());") == {"1": "T.f#1(T)"}


def test_what_the_compiler_gives_an_enum_of_another_package() -> None:
    files = {
        "p/E.java": "package p; public enum E { A; public void me() {} }",
        "q/U.java": """package q; import p.E; import java.util.*; class U {
            void f(E e) {} void f(String e) {}
            void s(String s) { «1»f(E.valueOf(s)); E.valueOf(s).«2»me(); for (E e : E.values()) «3»f(e);
                Arrays.stream(E.values()).forEach(e -> e.«4»me()); Optional.of(s).map(E::valueOf).get().«5»me(); } }""",
    }
    assert _ask(files) == {"1": "U.f#1(E)", "2": "E.me", "3": "U.f#1(E)", "4": "E.me", "5": "E.me"}


def test_a_raw_reference_does_not_take_the_type_of_the_next_lambda() -> None:
    found = _one("""import java.util.*; import java.util.stream.*;
class Dto { }
class U { void to(Dto a) {} void to(String a) {} Dto dto(Object o) { return null; }
    void go() { lib.Outside.all().stream().collect(Collectors.toMap(Map.Entry::getKey, e -> dto(e)));
        Map<String, Dto> m = lib.Outside.all().stream().collect(Collectors.toMap(Map.Entry::getKey, e -> dto(e)));
        m.forEach((k, v) -> «1»to(v)); m.keySet().forEach(k -> «2»to(k)); } }
""")
    assert found == {"1": "U.to#1(Dto)", "2": "U.to#1(String)"}


def test_a_reference_given_to_a_mock_of_static_methods() -> None:
    found = _one("""import static org.mockito.Mockito.*; import org.mockito.MockedStatic;
class Db { static Db get() { return null; } static Db get(boolean b) { return null; } void go(int a) {} }
class Use { void t(MockedStatic<Db> db) { db.when(Db::«1»get).thenReturn(null); }
    void u(Db d) { try (var db = mockStatic(Db.class)) { db.when(Db::«2»get).thenReturn(d); }
        «3»verify(d).go(anyInt()); } }
""")
    assert found == {"1": "Db.get#0", "2": "Db.get#0", "3": "outside"}


def test_a_class_overrides_the_method_of_a_bundled_listener() -> None:
    found = _one("""import android.view.*;
class Base implements View.OnCreateContextMenuListener {
    public void onCreateContextMenu(ContextMenu m, View v, ContextMenu.ContextMenuInfo i) {} }
class Sub extends Base { void go(Sub s) { s.«1»onCreateContextMenu(null, null, null); }
    public void onCreateContextMenu(ContextMenu m, View v, ContextMenu.ContextMenuInfo i) { super.«2»onCreateContextMenu(m, v, i); } }
""")
    assert found == {"1": "Sub.onCreateContextMenu", "2": "Base.onCreateContextMenu"}


def test_a_catch_sees_no_resource() -> None:
    found = _one("""class R implements AutoCloseable { void go() {} public void close() {} }
class T { T x; void go() {}
    void i() { try (R x = null) { x.«1»go(); } catch (Exception e) { x.«2»go(); } finally { x.«3»go(); } } }
""")
    assert found == {"1": "R.go", "2": "T.go", "3": "T.go"}


def test_what_a_page_request_and_a_source_give() -> None:
    found = _one("""import org.springframework.data.domain.*; import io.reactivex.rxjava3.core.*;
class T { void f(PageRequest a) {} void f(Pageable a) {} void f(Page<T> a) {} void z() {}
    void s(CompletableSource a) {} void s(int a) {}
    void go(PageRequest p, PageImpl<String> i, Slice<T> l, Completable c, Single<T> n) {
        «1»f(p.next()); «2»f(p.first()); «3»f(i.map(x -> new T())); l.filter(x -> true).forEach(x -> x.«4»z());
        «5»s(o -> o.onComplete()); c.andThen(n).map(x -> x).subscribe(x -> x.«6»z()); } }
""")
    assert found == {
        "1": "T.f#1(PageRequest)", "2": "T.f#1(PageRequest)", "3": "T.f#1(Page)",
        "4": "T.z", "5": "T.s#1(CompletableSource)", "6": "T.z",
    }  # fmt: skip


def test_a_constructor_calls_another_and_that_of_its_superclass() -> None:
    found = _one("""
class A { A(int a) {} A(String a) {} }
class B extends A {
    B() { «1»this(1L); }
    B(long a) { «2»super("a"); }
    B(int[] a) { «3»super(a.length); }
}
""")
    assert found == {"1": "B.B#1(long)", "2": "A.A#1(String)", "3": "A.A#1(int)"}


# -- Types of chains, lambdas and references ---------------------------------

_SHOP = """
import java.util.*;
import java.util.function.*;
import java.util.stream.*;
class Item { int cost() { return 1; } Item part() { return this; } static Item of(String name) { return null; } }
class Shelf<T extends Item> {
    T first; List<T> all;
    T get(int at) { return null; }
    <R> R with(Function<T, R> use) { return null; }
}
class Book extends Item { int pages() { return 1; } }
"""


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        ("s.get(0).«1»pages();", "Book.pages"),
        ("s.first.«1»cost();", "Item.cost"),
        ("for (var b : s.all) b.«1»pages();", "Book.pages"),
        ("s.with(b -> b.«1»pages());", "Book.pages"),
        ("s.with(b -> b.part()).«1»cost();", "Item.cost"),
        ("s.with(Book::«1»pages);", "Book.pages"),
        ("s.all.stream().map(Book::part).forEach(i -> i.«1»cost());", "Item.cost"),
        ("Map<String, Book> m = null; m.values().iterator().next().«1»pages();", "Book.pages"),
        ("Map<String, Book> m = null; m.forEach((k, v) -> v.«1»pages());", "Book.pages"),
        ("s.all.stream().collect(Collectors.toList()).get(0).«1»pages();", "Book.pages"),
        ("Object o = s; if (o instanceof Book b && b.«1»pages() > 0) {}", "Book.pages"),
        ("(o.isEmpty() ? s.get(0) : new Item()).«1»cost();", "Item.cost"),
        ('Stream.of("a").map(Item::«1»of);', "Item.of"),
        ("Shelf raw = s; raw.get(0).«1»cost();", "Item.cost"),
        ("new Item() { void own() { «1»part(); } };", "Item.part"),
        ("lib.Outside.make().«1»cost();", "?receiver"),
    ],
)
def test_the_type_of_an_expression(body: str, expected: str) -> None:
    found = _one(_SHOP + f"class Use {{ void go(Shelf<Book> s, List<String> o) {{ {body} }} }}")
    assert found == {"1": expected}


def test_a_method_is_the_nearest_one_and_an_interface_default_yields_to_a_class() -> None:
    found = _one("""
interface Named { default String name() { return ""; } String id(); }
interface Loud extends Named { default String name() { return "!"; } }
abstract class Base implements Named { public abstract String id(); }
class Both extends Base implements Loud { public String id() { return ""; } }
class Use {
    void go(Both both, Base base, Named named, Loud loud) {
        both.«1»name(); both.«2»id(); base.«3»id(); named.«4»name(); loud.«5»id();
    }
}
""")
    assert found == {
        "1": "Loud.name",
        "2": "Both.id",
        "3": "Base.id",
        "4": "Named.name",
        "5": "Named.id",
    }


def test_the_members_a_record_an_enum_and_lombok_bring() -> None:
    found = _one("""
record Point(int x, Item at) {}
enum Kind { A { void own() {} }, B; Kind next() { return this; } }
@lombok.Data @lombok.Builder class Item { private String title; private Kind kind; }
class Use {
    void go(Point p, Item i) {
        p.«1»at().«2»getKind().«3»next(); Kind.valueOf("A").«4»next(); Item.«5»builder().«6»title("a").«7»build();
        for (Kind k : Kind.values()) k.«8»next();
    }
}
""")
    assert found == {
        "1": "Point.at", "2": "Item.getKind", "3": "Kind.next", "4": "Kind.next",
        "5": "Item.builder", "6": "ItemBuilder.title", "7": "ItemBuilder.build", "8": "Kind.next",
    }  # fmt: skip


def test_the_builders_of_a_class_and_its_superclass_are_one_chain() -> None:
    found = _one("""
import lombok.experimental.SuperBuilder;
@SuperBuilder class Base { private String id; }
@SuperBuilder class Child extends Base { private int size; int area() { return 1; } }
class Use { void go() { Child.builder().«1»id("a").«2»size(1).«3»build().«4»area(); } }
""")
    assert found == {
        "1": "BaseBuilder.id", "2": "ChildBuilder.size", "3": "ChildBuilder.build", "4": "Child.area"
    }  # fmt: skip


# -- What a name means -------------------------------------------------------


@pytest.mark.parametrize("flip", [False, True])
def test_of_two_modules_with_one_class_a_file_means_its_own(flip: bool) -> None:
    files = {
        f"{module}/src/main/java/app/{name}.java": f"package app;\npublic class {name} {{ {body} }}"
        for module in ("one", "two")
        for name, body in (
            ("Util", "public static void run() {}"),
            ("Use", f"void go() {{ Util.«{module}»run(); }}"),
        )
    }
    if flip:
        files = dict(reversed(files.items()))
    assert _ask(files, whole=True) == {
        module: f"{module}/src/main/java/app/Util.java::Util::run" for module in ("one", "two")
    }


def test_a_class_inside_a_body_hides_nothing_outside_it() -> None:
    found = _ask({
        "app/Task.java": "package app;\npublic class Task { public void run() {} }",
        "app/A.java": """package app;
class A {
    void one() { class Task { void run() {} } new Task().«1»run(); }
    void two() { new Task().«2»run(); new Object() { void run() {} void go() { «3»run(); } }; }
}""",
        "app/B.java": "package app;\nclass B { void go(Task t) { t.«4»run(); } }",
    }, whole=True)  # fmt: skip
    # A method of a named class in a body has no symbol.
    assert found["1"] == "?no_symbol"
    assert found["3"] == "app/A.java::A::two::Object::run"
    assert found["2"] == found["4"] == "app/Task.java::Task::run"


def test_a_namesake_in_another_package_or_language_is_not_meant() -> None:
    found = _ask({
        "a/Client.java": "package a;\npublic class Client { public void send() {} }",
        "b/Page.kt": "package b\nclass Page { fun open() {} }",
        "c/Use.java": """package c;
import lib.Client;
class Use { void go(Client client, Page page) { client.«1»send(); page.«2»open(); lib.Client.of().«3»send(); } }""",
    })  # fmt: skip
    assert found == {"1": "outside", "2": "outside", "3": "?receiver"}


def test_a_wildcard_import_brings_only_what_the_file_may_name() -> None:
    found = _ask({
        "a/Item.java": "package a;\nclass Item { public void run() {} }",
        "b/Item.java": "package b;\npublic class Item { public void run() {} }",
        "c/Use.java": "package c;\nimport a.*;\nimport b.*;\nclass Use { void go(Item i) { i.«1»run(); } }",
    }, whole=True)  # fmt: skip
    assert found == {"1": "b/Item.java::Item::run"}


def test_a_wildcard_import_of_a_package_of_one_name() -> None:
    found = _ask({
        "shop/Cart.java": "package shop;\npublic class Cart { public void add() {} }",
        "app/Use.java": "package app;\nimport shop.*;\nclass Use { void go() { new Cart().«1»add(); } }",
    })  # fmt: skip
    assert found == {"1": "Cart.add"}


# -- Objects of types outside the repo ---------------------------------------


@pytest.mark.parametrize(
    ("head", "expected"),
    [
        ("System.out", "outside"),
        ("Logger.GLOBAL.sink", "?receiver"),
        ("Holder.out", "Writer.printf"),
        ("list[0]", "Writer.printf"),
        ("System2.out", "Writer.printf"),
        ("new BigDecimal(1).b()", "?receiver"),
        ("((BigDecimal) o).b()", "?receiver"),
        ("BigDecimal.ONE.b()", "?receiver"),
    ],
)
def test_a_method_of_the_repo_is_not_linked_by_its_name(head: str, expected: str) -> None:
    found = _ask({
        "Writer.java": "public class Writer { public void printf(String s) {} native Writer b(); }",
        "Holder.java": "public class Holder { static Writer out; }",
        "Main.java": f"""import org.vendor.Logger;
import java.math.BigDecimal;
class Main {{ void run(Writer[] list, Object o, Holder System2) {{ {head}.«1»printf("hi"); }} }}""",
    })  # fmt: skip
    assert found == {"1": expected}


_FAMILY = """
class Base { void run() {} static void make() {} int size() { return 1; } }
class Child extends Base {}
"""


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        ("new Child().«1»run();", "Base.run"),
        ("((Child) o).«1»run();", "Base.run"),
        ("Child.«1»make();", "Base.make"),
        ("java.util.function.Consumer<Child> c = Child::«1»run;", "Base.run"),
        ("new Child() { int size() { return 2; } }.«1»run();", "Base.run"),
        ("new Child() { void run() {} }.«1»run();", "Use.go.Child.run"),
    ],
)
def test_an_inherited_method_on_a_type_written_at_the_call(body: str, expected: str) -> None:
    assert _one(_FAMILY + f"class Use {{ void go(Object o) {{ {body} }} }}") == {"1": expected}


def test_a_method_a_class_may_have_from_outside_is_not_linked_past_it() -> None:
    found = _one("""
class Base extends lib.Outside { void own() {} }
class Child extends Base {
    void go(lib.Outside o) { «1»own(); «2»helper(); this.«3»helper(); }
}
class Other { void helper() {} }
""")
    assert found == {"1": "Base.own", "2": "outside", "3": "outside"}


# -- Kotlin and Scala --------------------------------------------------------


def test_java_calls_kotlin_as_the_class_file_shows_it() -> None:
    found = _ask({
        "app/Shop.kt": """package app
class Item(val name: String) {
    fun cost(): Int = 1
    companion object {
        @JvmStatic fun of(): Item = Item("")
    }
}
object Store {
    fun open(): Item = Item("")
}
fun Item.label(): String = name
@JvmOverloads fun total(a: Int, b: Int = 1): Item = Item("")
""",
        "app/Use.java": """package app;
class Use { void go() {
    new Item("a").«1»cost(); Item.«2»of().«3»cost(); Store.INSTANCE.«4»open().«5»cost();
    ShopKt.«6»label(null); ShopKt.«7»total(1).«8»cost();
} }""",
    })  # fmt: skip
    assert found == {
        "1": "Item.cost", "2": "Item.of", "3": "Item.cost", "4": "Store.open", "5": "Item.cost",
        "6": "label", "7": "total", "8": "Item.cost",
    }  # fmt: skip


def test_kotlin_calls_java_with_the_types_it_declares() -> None:
    found = _ask({
        "app/Item.java": """package app;
import java.util.List;
public class Item { public Item part() { return this; } public List<Item> parts() { return null; } public void run() {} }""",
        "app/use.kt": """package app
fun go(item: Item) { item.«1»part().«2»run(); item.parts().first().«3»run(); item.parts().forEach { it.«4»run() } }""",
    })  # fmt: skip
    assert found == {"1": "Item.part", "2": "Item.run", "3": "Item.run", "4": "Item.run"}


def test_java_calls_a_class_of_scala(tmp_path: Path) -> None:
    files = {
        "app/Item.scala": "package app\nclass Item {\n  def run(): Item = this\n}\n",
        "app/Use.java": "package app;\nclass Use { void go(Item i) { i.«1»run().«2»run(); } }",
    }
    for path, text in files.items():
        (tmp_path / path).parent.mkdir(exist_ok=True)
        (tmp_path / path).write_text(_MARK.sub("", text), encoding="utf-8")
    assert _ask(files, tmp_path) == {"1": "Item.run", "2": "Item.run"}


# -- Android, and what is only partly known ----------------------------------

_KEEPER = """package app;
import android.content.*; import android.content.res.Resources;
public class Keeper {
    public Keeper(Context c) {} public Keeper(ContentResolver r) {}
    public static void show(int id) {} public static void show(int[] ids) {}
    public static void at(double a) {} public static void at(String a) {}
    public static void with(Context c) {} public static void with(Resources r) {}
}"""


@pytest.mark.parametrize(
    ("head", "call", "expected"),
    [
        ("extends androidx.appcompat.app.AppCompatActivity", "new «1»Keeper(this);", "Keeper#1(Context)"),
        ("extends androidx.fragment.app.Fragment", "new «1»Keeper(getContext());", "Keeper#1(Context)"),
        ("extends androidx.lifecycle.AndroidViewModel", "new «1»Keeper(getApplication());", "Keeper#1(Context)"),
        ("extends android.app.Service", "Keeper.«1»with(getResources());", "with#1(Resources)"),
        ("", "Keeper.«1»show(R.string.name);", "show#1(int)"),
        ("", "Keeper.«1»show(android.R.id.home);", "show#1(int)"),
        ("", "Keeper.«1»show(R.styleable.Chart);", "show#1(int[])"),
        ("", "Keeper.«1»show(R.styleable.Chart_width);", "show#1(int)"),
        ("", "Keeper.«1»at(2.0 * lib.Clock.now());", "at#1(double)"),
        ("", "Keeper.«1»at(2.0 + lib.Clock.now());", "?overload"),
    ],
)  # fmt: skip
def test_an_android_class_and_a_resource_have_types(head: str, call: str, expected: str) -> None:
    use = f"package app;\npublic class Use {head} {{ void go() {{ {call} }} }}"
    found = _ask({"app/Keeper.java": _KEEPER, "app/Use.java": use})["1"]
    assert found.removeprefix("Keeper.") == expected


def test_a_type_parameter_nothing_settles_is_what_it_derives_from() -> None:
    members = (
        "static class Mid { void run() {} } static class Low extends Mid {}\n"
        "<X extends Mid> X get() { return null; }\n"
        "void f(Mid a) {} void f(String a) {} void g(Mid a) {} void g(Low a) {}"
    )
    body = "get().«1»run(); «2»f(get()); «3»g(get());"
    assert _in(members, body) == {"1": "Mid.run", "2": "T.f#1(Mid)", "3": "?overload"}


def test_an_overload_that_would_not_compile_beside_the_sure_one_is_not_meant() -> None:
    text = (
        "import lib.Request; import java.util.*;\nclass T {\n"
        "void f(String a, Map<String, String> b, Map<String, String> c) {}\n"
        "void f(String a, String b, Request c) {}\n"
        "void g(Object a) {} void g(List<String> a) {}\n"
        'void go(Request r, Own o) { «1»f("", null, r); «2»g(o); }\n}\n'
        "class Own extends lib.Base {}"
    )
    assert _one(text) == {"1": "T.f#3(String,String,Request)", "2": "?overload"}


def test_a_comment_between_an_arrow_and_its_code_hides_nothing() -> None:
    body = "switch (1) { case 1 -> // why\n «1»a(); default -> { «2»a(); } }"
    assert _in("void a() {}", body) == {"1": "T.a", "2": "T.a"}


@pytest.mark.parametrize("folder", ["src/test/java", "src/androidTest/java"])
def test_shipped_code_does_not_mean_a_class_that_only_tests_declare(folder: str) -> None:
    files = {
        f"{folder}/lib/Clock.java": "package lib;\npublic class Clock { public static void now() {} }",
        "src/main/java/app/A.java": "package app;\nclass A { void go() { lib.Clock.«1»now(); } }",
        f"{folder}/app/B.java": "package app;\nclass B { void go() { lib.Clock.«2»now(); } }",
    }
    assert _ask(files) == {"1": "outside", "2": "Clock.now"}


@pytest.mark.parametrize("path", sorted((_STUBS / "java").iterdir()), ids=lambda p: p.name)
def test_a_bundled_signature_file_is_whole(path: Path) -> None:
    tree = Parser(Language(tree_sitter_java.language())).parse(path.read_bytes())
    assert not tree.root_node.has_error


_DTO = (
    "import java.util.*; import java.util.stream.*;\n"
    "class A { void z() {} }\nclass Dto { Dto(String s) {} Dto self() { return this; } }\n"
)


@pytest.mark.parametrize(
    ("call", "expected"),
    [
        ("new ArrayList<>(la).get(0).«1»z();", "A.z"),
        ("var c = new ArrayList<>(la); c.get(0).«1»z();", "A.z"),
        ('new HashMap<>(m).get("x").«1»z();', "A.z"),
        ("ls.stream().map(Dto::new).forEach(p -> p.«1»self());", "Dto.self"),
        ("ls.stream().map(Dto::new).toList().get(0).«1»self();", "Dto.self"),
        ("«1»y(o.map(Dto::new).orElse(null));", "U.y#1(Dto)"),
        ("«1»log(getClass());", "U.log#1(Class)"),
        ("«1»log(toString());", "U.log#1(String)"),
    ],
)
def test_a_constructor_and_a_bare_method_of_object_give_a_type(call: str, expected: str) -> None:
    head = "void a(List<A> la, Map<String, A> m, List<String> ls, Optional<String> o)"
    more = "void y(Dto d) {} void y(String s) {} void log(Class<?> c) {} void log(String s) {}"
    assert _one(f"{_DTO}class U {{ {head} {{ {call} }} {more} }}") == {"1": expected}


def test_a_type_parameter_of_the_class_is_one_type_nobody_knows() -> None:
    text = (
        "class M<T extends Number> { void e(T t) {} void e(Object t) {}\n"
        "<X> void f(X t) {} void f(String t) {}\n"
        "void g(T t) { «1»e(1); «2»e(t); «3»f(1); this.«4»e(null); }\n"
        "static void s(M<Integer> m) { m.«5»e(1); } }"
    )
    assert _one(text) == {
        "1": "M.e#1(Object)", "2": "M.e#1(T)", "3": "M.f#1(X)", "4": "M.e#1(T)", "5": "M.e#1(T)",
    }  # fmt: skip


@pytest.mark.parametrize("name", ["it", "integration", "jmh", "functional", "testFixtures"])
def test_a_source_set_of_another_name_may_use_the_test_helpers(name: str) -> None:
    files = {
        "src/test/java/p/Helper.java": "package p; public class Helper { public void h() {} }",
        f"src/{name}/java/p/B.java": "package p; class B { void t() { new Helper().«1»h(); } }",
    }
    assert _ask(files) == {"1": "Helper.h"}


@pytest.mark.parametrize(
    ("needs", "expected"),
    [
        ("<type>test-jar</type>", "BaseTest.util"),
        ("<classifier>tests</classifier>", "BaseTest.util"),
        ("<type>test-jar</type><scope>provided</scope>", "BaseTest.util"),
        ("<type>test-jar</type><scope>test</scope>", "outside"),
        ("<type>test-jar</type><scope>${how}</scope>", "outside"),
        ("", "outside"),
    ],
)
def test_a_module_that_depends_on_a_test_jar_sees_its_tests(
    tmp_path: Path, needs: str, expected: str
) -> None:
    poms = {"core": "", "kit": _needs("core", needs) + "<properties><how>test</how></properties>"}
    files = {
        "core/src/test/java/p/BaseTest.java": "package p; public class BaseTest { public static void util() {} }",
        "kit/src/main/java/k/Kit.java": "package k; class Kit { void go() { p.BaseTest.«1»util(); } }",
        "kit/src/test/java/k/KitTest.java": "package k; class KitTest { void go() { p.BaseTest.«2»util(); } }",
    }
    _write(tmp_path, files, poms)
    assert _ask(files, tmp_path) == {"1": expected, "2": "BaseTest.util"}


def test_a_test_jar_of_another_group_or_with_a_managed_scope_opens_nothing(tmp_path: Path) -> None:
    jar = "<type>test-jar</type>"
    parent = "<parent><groupId>g</groupId><artifactId>up</artifactId></parent>"
    managed = _needs("core", f"{jar}<scope>test</scope>")
    poms = {
        ".": f"<dependencyManagement>{managed}</dependencyManagement>",
        "core": parent,
        "other": _needs("core", jar, group="elsewhere"),
        "child": parent + _needs("core", jar, group="${project.groupId}"),
        "alone": _needs("core", jar),
    }
    files = {
        "core/src/test/java/p/BaseTest.java": "package p; public class BaseTest { public static void util() {} }",
    }
    for i, name in enumerate(("other", "child", "alone")):
        text = f"package k; class Kit {{ void go() {{ p.BaseTest.«{i}»util(); }} }}"
        files[f"{name}/src/main/java/k/Kit.java"] = text
    _write(tmp_path, files, poms)
    assert _ask(files, tmp_path) == {"0": "outside", "1": "outside", "2": "BaseTest.util"}


@pytest.mark.parametrize(
    ("needs", "main", "test"),
    [
        ("implementation(testFixtures(project(':core')))", True, True),
        ("testFixturesImplementation(testFixtures(project(':core')))", False, True),
        ("implementation testFixtures(project(':core'))", True, True),
        ("api(testFixtures(projects.core))", True, True),
        ("testImplementation(testFixtures(project(':core')))", False, True),
        ("implementation(project(':core'))", False, True),
        ("implementation(project(':between'))", True, True),
    ],
)
def test_the_fixtures_of_a_module_are_for_those_who_ask_for_them(
    tmp_path: Path, needs: str, main: bool, test: bool
) -> None:
    use = "package k; class {} {{ void go() {{ new p.Fix().«{}»h(); }} }}"
    files = {
        "core/src/testFixtures/java/p/Fix.java": "package p; public class Fix { public void h() {} }",
        "between/src/main/java/b/B.java": "package b; class B {}",
        "app/src/main/java/k/App.java": use.format("App", "main"),
        "app/src/test/java/k/AppTest.java": use.format("AppTest", "test"),
    }
    _write(tmp_path, files, {})
    scripts = {"core": "plugins { }", "between": "api(testFixtures(project(':core')))", "app": needs}
    for module, inside in scripts.items():
        text = inside if module == "core" else f"dependencies {{\n    {inside}\n}}\n"
        (tmp_path / module / "build.gradle").write_text(text, encoding="utf-8")
    fits = {True: "Fix.h", False: "outside"}
    assert _ask(files, tmp_path) == {"main": fits[main], "test": fits[test]}


@pytest.mark.parametrize(
    ("needs", "main"),
    [
        ("implementation project(':core').sourceSets.test.output", True),
        ('implementation(project(":core").sourceSets["test"].output)', True),
        ("implementation project(path: ':core', configuration: 'testArtifacts')", True),
        ("testImplementation project(':core').sourceSets.test.output", False),
        ("implementation(files(project(':core').sourceSets.test.output))", True),
        ("testImplementation(files(project(':core').sourceSets.test.output))", False),
        ("testImplementation files(project(':core').sourceSets.test.output)", False),
        ("testImplementation(\n files('a.jar',\n  project(':core').sourceSets.test.output))", False),
        ("testImplementation project(':x'),\n project(':core').sourceSets.test.output", False),
        ("testFixturesImplementation(files(project(':core').sourceSets.test.output))", False),
        ('add("testImplementation", files(project(":core").sourceSets["test"].output))', False),
        ('"testImplementation"(files(project(":core").sourceSets["test"].output))', False),
        ("if (has('x')) testImplementation project(':core').sourceSets.test.output", False),
        ("testImplementation 'x:y:1'\n implementation project(':core').sourceSets.test.output", True),
        ("implementation project(':core').sourceSets.main.output", False),
        ("implementation project(':core')", False),
    ],
)
def test_a_script_may_ask_for_the_tests_of_a_module(tmp_path: Path, needs: str, main: bool) -> None:
    use = "package k; class {} {{ void go() {{ new p.Help().«{}»h(); }} }}"
    files = {
        "core/src/test/java/p/Help.java": "package p; public class Help { public void h() {} }",
        "app/src/main/java/k/App.java": use.format("App", "main"),
        "app/src/test/java/k/AppTest.java": use.format("AppTest", "test"),
    }
    _write(tmp_path, files, {})
    (tmp_path / "app/build.gradle").write_text(f"dependencies {{ {needs} }}", encoding="utf-8")
    assert _ask(files, tmp_path) == {"main": "Help.h" if main else "outside", "test": "Help.h"}


def test_a_test_jar_reaches_what_is_built_on_it(tmp_path: Path) -> None:
    jar = "<type>test-jar</type>"
    up = "<parent><groupId>g</groupId><artifactId>up</artifactId></parent>"
    poms = {
        ".": "<properties><name>core</name></properties>",
        "core": "",
        "mid": _needs("core", jar),
        "third": _needs("mid"),
        "heir": up + _needs("${name}", jar),
        "own": _needs("${its}", jar) + "<properties><its>core</its></properties>",
        "lost": _needs("${nowhere}", jar),
    }
    files = {"core/src/test/java/p/Help.java": "package p; public class Help { public static void h() {} }"}
    for name in ("third", "heir", "own", "lost"):
        text = f"package k; class Kit {{ void go() {{ p.Help.«{name}»h(); }} }}"
        files[f"{name}/src/main/java/k/Kit.java"] = text
    files["mid/src/main/java/m/M.java"] = "package m; class M {}"
    _write(tmp_path, files, poms)
    found = _ask(files, tmp_path)
    assert found == {"third": "Help.h", "heir": "Help.h", "own": "Help.h", "lost": "outside"}


@pytest.mark.parametrize(
    "bad",
    [
        "<!DOCTYPE p [<!ENTITY a 'core'>]><project><groupId>g</groupId><artifactId>kit</artifactId>{}</project>",
        "<project><parent><groupId>g</groupId><artifactId>kit</artifactId><relativePath>.</relativePath></parent>"
        "<artifactId>kit</artifactId>{}</project>",
        "<project><artifactId>",
    ],
)
def test_a_pom_nobody_should_read_opens_nothing(tmp_path: Path, bad: str) -> None:
    files = {
        "core/src/test/java/p/Help.java": "package p; public class Help { public static void h() {} }",
        "kit/src/main/java/k/Kit.java": "package k; class Kit { void go() { p.Help.«1»h(); } }",
    }
    _write(tmp_path, files, {"core": "", "kit": ""})
    text = bad.replace("{}", _needs("core", "<type>test-jar</type>"))
    (tmp_path / "kit/pom.xml").write_text(text, encoding="utf-8")
    assert _ask(files, tmp_path) == {"1": "outside"}


def test_a_module_only_the_tests_need_is_far_from_shipped_code(tmp_path: Path) -> None:
    api = "package p; public class Api { public static void go() {} }"
    use = "package a; class {} {{ void t() {{ p.Api.«{}»go(); }} }}"
    files = {
        "v1/src/main/java/p/Api.java": api,
        "v2/src/main/java/p/Api.java": api,
        "app/src/main/java/a/App.java": use.format("App", "1"),
        "app/src/test/java/a/AppTest.java": use.format("AppTest", "2"),
    }
    needs = "dependencies {\n  implementation(project(':v2'))\n  testImplementation(project(':v1'))\n}"
    _write(tmp_path, files, {})
    (tmp_path / "app/build.gradle").write_text(needs, encoding="utf-8")
    assert _ask(files, tmp_path, whole=True)["1"].startswith("v2/")


def _needs(module: str, more: str = "", *, group: str = "g") -> str:
    inside = f"<groupId>{group}</groupId><artifactId>{module}</artifactId>{more}"
    return f"<dependencies><dependency>{inside}</dependency></dependencies>"


def _write(root: Path, files: dict[str, str], poms: dict[str, str]) -> None:
    for path, text in files.items():
        (root / path).parent.mkdir(parents=True, exist_ok=True)
        (root / path).write_text(_MARK.sub("", text), encoding="utf-8")
    for module, inside in poms.items():
        own = "" if "<parent>" in inside else "<groupId>g</groupId>"
        name = "up" if module == "." else module
        text = f"<project>{own}<artifactId>{name}</artifactId>{inside}</project>"
        (root / module).mkdir(exist_ok=True)
        (root / module / "pom.xml").write_text(text, encoding="utf-8")


def test_of_two_modules_with_one_class_the_one_a_pom_depends_on_is_meant(tmp_path: Path) -> None:
    api = "package p; public class Api { public static void go() {} }"
    files = {f"{module}/src/main/java/p/Api.java": api for module in ("v1", "v2")}
    files["app/src/main/java/a/App.java"] = "package a; class App { void t() { p.Api.«1»go(); } }"
    _write(tmp_path, files, {"v1": "", "v2": "", "app": _needs("v2")})
    assert _ask(files, tmp_path, whole=True) == {"1": "v2/src/main/java/p/Api.java::Api::go"}


def test_depth_costs_a_chain_or_a_ladder_nothing() -> None:
    chain = "new B()" + "".join(f".a({i})" for i in range(3000)) + ".«1»x()"
    ladder = "".join(f"if (k == {i}) {{ }} else " for i in range(3000)) + "{ «2»x(); }"
    text = f"class B {{ B a(int i) {{ return this; }} void x() {{}} void g(int k) {{ {chain}; {ladder} }} }}"
    assert _one(text) == {"1": "B.x", "2": "B.x"}


@pytest.mark.parametrize(
    ("loop", "expected"),
    [
        ("for (;;) { }", "T.f#1(Supplier)"),
        ("do { } while (true);", "T.f#1(Supplier)"),
        ("while (true) { if (b) break; }", "T.f#1(Runnable)"),
        ("while (true) { for (;;) { break; } }", "T.f#1(Supplier)"),
        ("out: while (true) { for (;;) { break out; } }", "T.f#1(Runnable)"),
    ],
)
def test_a_loop_without_an_end_gives_no_value_and_does_not_end(loop: str, expected: str) -> None:
    more = "return 1;" if "Supplier" in expected else ""
    members = "boolean b; void f(Runnable a) {} void f(Supplier<Integer> a) {}"
    body = f"«1»f(() -> {{ if (b) {{ {more} }} {loop} }});"
    assert _in(members, body) == {"1": expected}


_FLOW = """
class A {{ void hit() {{}} boolean ok() {{ return true; }} }}
class B {{ void hit() {{}} boolean ok() {{ return true; }} }}
class T {{
    B x; Object n; boolean c;
    boolean ok(A a) {{ return true; }} boolean ok(B b) {{ return true; }}
    void go(Object o, java.util.List<Object> l) {{ {} }}
}}
"""


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        ("if (o instanceof A x) { x.«1»hit(); } else if (x != null) x.«2»hit(); x.«3»hit();", "ABB"),
        ("if (!(o instanceof A x)) { x.«1»hit(); } else if (c) x.«2»hit(); else x.«3»hit();", "BAA"),
        ("if (!(o instanceof A x)) return; x.«1»hit();", "A"),
        ("if (!(o instanceof A x)) { x.«1»hit(); } x.«2»hit();", "BB"),
        ("if (!(o instanceof A x)) { throw null; } else { x.«1»hit(); } x.«2»hit();", "AA"),
        ("if (o instanceof A x) { } else { return; } x.«1»hit();", "A"),
        ("if (o instanceof A x) return; x.«1»hit();", "B"),
        ("{ if (!(o instanceof A x)) return; x.«1»hit(); } x.«2»hit();", "AB"),
        ("if (c) { } else if (!(o instanceof A x)) return; x.«1»hit();", "B"),
        ("if (o instanceof A x && x.«1»ok()) x.«2»hit(); else x.«3»hit();", "AAB"),
        ("if (o instanceof A x || x.«1»ok()) x.«2»hit(); else x.«3»hit();", "BBB"),
        ("if (!(o instanceof A x) || x.«1»ok()) x.«2»hit(); else x.«3»hit();", "ABA"),
        ("if (!(o instanceof A x) && x.«1»ok()) x.«2»hit(); else x.«3»hit();", "BBB"),
        ("if (!(c || !(o instanceof A x))) x.«1»hit(); x.«2»hit();", "AB"),
        ("boolean b = o instanceof A x && x.«1»ok(); x.«2»hit();", "AB"),
        ("boolean b = o instanceof A x ? x.«1»ok() : x.«2»ok(); x.«3»hit();", "ABB"),
        ("boolean b = !(o instanceof A x) ? x.«1»ok() : x.«2»ok();", "BA"),
        ("boolean b = o instanceof A x == x.«1»ok();", "B"),
        ("while (o instanceof A x) { x.«1»hit(); } x.«2»hit();", "AB"),
        ("while (!(o instanceof A x)) { x.«1»hit(); o = n; } x.«2»hit();", "BA"),
        ("while (!(o instanceof A x)) { if (c) break; } x.«1»hit();", "B"),
        ("do { x.«1»hit(); } while (!(o instanceof A x)); x.«2»hit();", "BA"),
        ("for (int i = 0; o instanceof A x; x.«1»hit()) x.«2»hit(); x.«3»hit();", "AAB"),
        ("for (; !(o instanceof A x); ) { } x.«1»hit();", "A"),
        ("switch (o) { case A x when x.«1»ok() -> x.«2»hit(); default -> x.«3»hit(); }", "AAB"),
        ("Object z = l.isEmpty() || !(o instanceof A x) ? x : x; x.«1»hit();", "B"),
    ],
)
def test_a_pattern_binds_only_where_it_holds(body: str, expected: str) -> None:
    found = _one(_FLOW.format(body))
    assert "".join(found[str(i + 1)][0] for i in range(len(expected))) == expected


def test_an_arm_that_names_its_pattern_settles_the_overload() -> None:
    found = _one(_FLOW.format("«1»ok(o instanceof A x ? x : null); «2»ok(!(o instanceof A x) ? x : null);"))
    assert found == {"1": "T.ok#1(A)", "2": "T.ok#1(B)"}


def test_a_compound_assignment_has_the_type_of_its_target() -> None:
    members = "String s; long n; void f(String a) {} void f(int a) {} void f(long a) {}"
    assert _in(members, "«1»f(s += 1); «2»f(n += 1);") == {"1": "T.f#1(String)", "2": "T.f#1(long)"}


def test_a_view_binding_and_a_lambda_of_rxjava_have_types() -> None:
    text = (
        "import io.reactivex.rxjava3.core.*; import lib.app.databinding.HomeBinding;\n"
        "import android.view.*;\n"
        "class Media { void open() {} }\n"
        "class Screen { void show(View v) {} void show(int id) {} Media load() { return null; }\n"
        "void go(LayoutInflater in) {\n"
        "«1»show(HomeBinding.inflate(in).getRoot()); HomeBinding b = HomeBinding.inflate(in);\n"
        "«2»show(b.getRoot()); «3»show(View.inflate(null, 1, null));\n"
        "Maybe.fromCallable(() -> load()).subscribe(m -> m.«4»open(), e -> {});\n"
        "Maybe.<Media>create(to -> to.onSuccess(load())).subscribeOn(null).subscribe(m -> m.«5»open());\n"
        "} }"
    )
    assert _one(text) == {
        "1": "Screen.show#1(View)", "2": "Screen.show#1(View)", "3": "Screen.show#1(View)",
        "4": "Media.open", "5": "Media.open",
    }  # fmt: skip


def test_a_page_of_spring_data_holds_its_content() -> None:
    text = (
        "import java.util.*; import org.springframework.data.domain.*;\n"
        "class Item { void open() {} }\n"
        "class Use { void show(Collection<Item> a) {} void show(Item a) {}\n"
        "void go(Page<Item> p, Slice<Item> s) {\n"
        "«1»show(p.getContent()); s.forEach(i -> i.«2»open()); p.map(i -> i).getContent().get(0).«3»open(); } }"
    )
    shown = "Use.show#1(Collection)"
    assert _one(text) == {"1": shown, "2": "Item.open", "3": "Item.open"}


# -- Odd input ---------------------------------------------------------------


@pytest.mark.parametrize(
    "source",
    [
        # Many overloads, each a class of its own.
        "class T { " + "".join(f"static class K{i} {{}} void f(K{i} a) {{}}\n" for i in range(1500))
        + "void g() { " + "".join(f"f(new K{i}());\n" for i in range(1500)) + "} }",
        "class T { " + "".join(f"interface I{i} {{}} void f(I{i} a) {{}}\n" for i in range(600))
        + "void g() { " + "f(null);\n" * 200 + "} }",
        # A long chain, and calls in calls that each have two overloads.
        "class T { T a(T b) { return this; } void g() { this" + ".a(null)" * 2000 + "; } }",
        "class T { <X> X a(X b) { return b; } T a(T b) { return b; } void g() { "
        + "a(" * 60 + "null" + ")" * 60 + "; } }",
        "import java.util.function.*; class T { <X> X a(Supplier<X> b) { return null; }"
        " void a(Runnable b) {} void g() { " + "a(() -> " * 40 + "null" + ")" * 40 + "; } }",
        "class T { void a() {} void g() { " + "if (true) { a(); " * 1500 + "}" * 1500 + " } }",
        "class C0 { void a() {} }" + "".join(
            f"class C{i} extends C{i - 1} {{ void b{i}() {{ a(); }} }}\n" for i in range(1, 800)
        ),
        "".join(f"import p{i}.*;\n" for i in range(1500))
        + "class T { void g() { " + "".join(f"new K{i}();" for i in range(1500)) + " } }",
        "class A extends B {} class B extends A { void g() { x(); new A().y(); } }"
        " class G<T extends G<T>> { void h(G g) { g.h(g); } }",
    ],
    ids=["overloads", "null", "chain", "nested", "lambdas", "blocks", "ancestors", "imports", "cycles"],
)  # fmt: skip
def test_odd_input_is_read_in_bounded_time(source: str, monkeypatch: pytest.MonkeyPatch) -> None:
    # The limit on steps is what ends the overloads. A quarter of it keeps a slow
    # runner that also traces coverage well under the time; no limit is far over.
    monkeypatch.setattr(evaluate, "MAX_STEPS", 50_000)
    parsed = _parsed({"T.java": source})
    start = time.process_time()
    CallResolver(parsed, {}).resolve_file("T.java", parsed["T.java"].calls)
    assert time.process_time() - start < 10


def test_a_reference_on_a_type_without_arguments_leaves_them_open() -> None:
    found = _one("""import java.util.*; import java.util.stream.*; import lib.Mapper;
class Img {} class C { static C to(Img i) { return null; } }
class Use { void g(Object o) {} void g(String s) {}
    void t(Mapper m) { m.x().stream().collect(Collectors.toMap(Map.Entry::getKey, e -> C.«1»to(e.getValue()))); }
    void u(Stream<Map.Entry<String, Img>> m) { m.map(Map.Entry::getKey).forEach(k -> «2»g(k)); } }
""")
    assert found == {"1": "C.to", "2": "Use.g#1(String)"}


_COLLECTED = """import java.util.*; import java.util.stream.*;
class Img { String nm() { return null; } }
class Use { void f(Object o) {} void f(List<String> l) {} void f(Img i) {} void f(Map<String, List<Img>> m) {}
    <A> List<A> same(List<A> a) { return a; }
    void go(List<Img> is) { %s } }
"""


@pytest.mark.parametrize(
    ("body", "want"),
    [
        ("«1»f(is.stream().collect(Collectors.toList()));", "Object"),
        ("«1»f(is.stream().map(Img::nm).collect(Collectors.toList()));", "List"),
        ("«1»f(same(is.stream().collect(Collectors.toList())));", "Object"),
        ("«1»f(new ArrayList<>(is.stream().collect(Collectors.toList())));", "Object"),
        ("«1»f(is.stream().collect(Collectors.groupingBy(i -> i.nm(), Collectors.toList())));", "Map"),
        ("var z = is.stream().collect(Collectors.groupingBy(Object::toString)); «1»f(z);", "Map"),
        ("for (var i : is.stream().collect(Collectors.toCollection(ArrayList::new))) «1»f(i);", "Img"),
        ("is.stream().collect(Collectors.toMap(Object::hashCode, i -> { «1»f(i); return 1; }));", "Img"),
    ],
)
def test_an_open_call_takes_what_its_place_says(body: str, want: str) -> None:
    assert _one(_COLLECTED % body) == {"1": f"Use.f#1({want})"}


def test_a_reference_on_a_type_parameter_is_one_on_its_bound() -> None:
    found = _one("""import java.util.*;
class Base { Long getId() { return 1L; } }
class Repo<T extends Base> { List<T> all() { return null; } void f(Object o) {} void f(List<Long> l) {}
    void go() { «2»f(all().stream().map(T::«1»getId).toList()); } }
""")
    assert found == {"1": "Base.getId", "2": "Repo.f#1(List)"}

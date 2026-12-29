"""Kotlin calls answered from types. A case marks the calls it asks about as ``«n»name(...)``
and says which definitions each one runs."""

from __future__ import annotations

import re
from datetime import datetime
from pathlib import Path

import pytest

from repowise.core.ingestion.call_resolver import CallResolver
from repowise.core.ingestion.models import FileInfo, ParsedFile
from repowise.core.ingestion.parser import ASTParser

_MARK = re.compile("«(\\w+)»")


def _parsed(files: dict[str, str], root: Path = Path(".")) -> dict[str, ParsedFile]:
    parsed = {}
    for path, text in files.items():
        plain = _MARK.sub("", text).encode()
        info = FileInfo(
            path=path,
            abs_path=str(root / path),
            language="java" if path.endswith(".java") else "kotlin",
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


def _ask(files: dict[str, str], root: Path | None = None) -> dict[str, str]:
    """What each marked call runs, as ``Class.function``; ``?reason`` where nobody can say."""
    parsed = _parsed(files, root or Path("."))
    resolver = CallResolver(parsed, {path: set() for path in parsed}, repo_path=root)
    found: dict[str, str] = {}
    for path, text in files.items():
        for mark in _MARK.finditer(text):
            at = len(_MARK.sub("", text[: mark.start()]).encode())
            answer = resolver._engine_for(path).answers(path)[at]
            names = sorted(s.partition("::")[2].replace("::", ".") for s in answer.symbols)
            unknown = f"?{answer.unknown}" if answer.unknown else "outside"
            found[mark[1]] = " ".join(names) or unknown
    return found


def _one(text: str) -> dict[str, str]:
    return _ask({"app/m.kt": "package app\n" + text})


_HTML = """
class Table {
    fun row(block: Row.() -> Unit) {}
    fun close() {}
}
class Row { fun cell(text: String) {} }
fun table(block: Table.() -> Unit) {}
fun close() {}
fun row(n: Int) {}
"""


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        ("table { «1»close() }", "Table.close"),
        ('table { row { «1»cell("a") } }', "Row.cell"),
        ("table { row { «1»close() } }", "Table.close"),
        ("table { «1»row(1) }", "row"),
        ("«1»close()", "close"),
        ("val t = Table(); t.apply { «1»close() }", "Table.close"),
        ("val t = Table(); with(t) { «1»close() }", "Table.close"),
        ("val t = Table(); t.let { it.«1»close() }", "Table.close"),
        ("val t = Table(); t.also { x -> x.«1»close() }", "Table.close"),
        ("Table().run { this }.«1»close()", "Table.close"),
    ],
)
def test_a_lambda_brings_the_receiver_its_function_declares(body: str, expected: str) -> None:
    assert _one(_HTML + f"fun f() {{ {body} }}") == {"1": expected}


_BUILT_BY_A_LAMBDA = """
class Client(setup: () -> Unit) {
    fun get() {}
    fun build(): Built = Built()
}
class Built {
    fun get() {}
}
class Foo {
    fun get() {}
}
fun <T> remember(make: () -> T): T = make()
"""


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        ('val c = Client {\n        println("}")\n    }\n    c.«1»get()', "Client.get"),
        ("val c = Client { }.build()\n    c.«1»get()", "Built.get"),
        ("val c = remember { Foo() }\n    c.«1»get()", "Foo.get"),
    ],
)
def test_a_value_built_by_a_call_with_only_a_lambda_has_its_type(body: str, expected: str) -> None:
    assert _one(_BUILT_BY_A_LAMBDA + f"fun f() {{\n    {body}\n}}") == {"1": expected}


def test_a_lambda_of_an_unread_function_reaches_no_member_by_its_name() -> None:
    found = _one("import lib.build\n" + _HTML + 'fun f() { build { «1»close(); «2»cell("a") } }')
    assert found == {"1": "close", "2": "?receiver"}


_SHOP = """
open class Item {
    fun cost(): Int = 1
    open fun name(): String = ""
}
class Book : Item() {
    override fun name(): String = "b"
    fun pages(): Int = 2
}
class Shelf(val items: List<Item>, val books: Map<String, Book>) {
    val first: Item? = null
    fun book(): Book = Book()
}
fun Item.label(): String = name()
fun Book.label(): String = name()
"""


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        ("s.items.first().«1»cost()", "Item.cost"),
        ("s.items.map { it.«1»cost() }", "Item.cost"),
        ("for (i in s.items) i.«1»cost()", "Item.cost"),
        ('s.books["a"]!!.«1»pages()', "Book.pages"),
        ("s.books.values.filter { it.«1»pages() > 1 }", "Book.pages"),
        ("for ((_, b) in s.books) b.«1»pages()", "Book.pages"),
        ("s.book().«1»pages()", "Book.pages"),
        ("s.first?.«1»cost()", "Item.cost"),
        ("val i = s.first ?: return\n i.«1»cost()", "Item.cost"),
        ("val i = s.first\n if (i is Book) i.«1»pages()", "Book.pages"),
        ("when (val i = s.first) { is Book -> i.«1»pages()\n else -> {} }", "Book.pages"),
        ("val i = s.first as Book\n i.«1»pages()", "Book.pages"),
        ("listOf(Book()).maxByOrNull { it.«1»pages() }", "Book.pages"),
        ("val b by lazy { Book() }\n b.«1»pages()", "Book.pages"),
    ],
)
def test_a_receiver_is_typed_through_the_code_that_made_it(body: str, expected: str) -> None:
    assert _one(_SHOP + f"fun f(s: Shelf) {{ {body} }}") == {"1": expected}


@pytest.mark.parametrize(
    ("made", "expected"),
    [
        ("make(1)", "Made.go"),
        ('make(1) { x -> println(")}") }', "Made.go"),
        ("make(1) {\n        x()\n    }", "Made.go"),
        ("make(1) { }.other()", "Other.go"),
        ("make(1)\n        .other()", "Other.go"),
        ("make(1)\n        ?.other()", "Other.go"),
        ("Holder.none\n        ?: Other()", "Other.go"),
        ("make(1)\n        as Other", "Other.go"),
        ("make(1)\n        == Other()", "?member"),
    ],
)
def test_a_local_has_the_type_of_its_whole_statement(made: str, expected: str) -> None:
    declared = """
class Made {
    fun go() {}
    fun other(): Other = Other()
}
class Other {
    fun go() {}
}
object Holder {
    val none: Other? = null
}
fun make(n: Int, then: (Int) -> Unit = {}): Made = Made()
"""
    assert _one(declared + f"fun f() {{\n    val r = {made}\n    r.«1»go()\n}}") == {"1": expected}


def test_the_nearest_extension_answers_and_a_member_hides_it() -> None:
    found = _one(
        _SHOP
        + "fun Item.cost(): Int = 9\n"
        + "fun f(i: Item, b: Book) { i.«1»label(); b.«2»label(); i.«3»cost() }"
    )
    assert found == {"1": "label", "2": "label#1(Book)", "3": "Item.cost"} or (
        found["1"] != found["2"] and found["3"] == "Item.cost"
    )


@pytest.mark.parametrize(
    ("argument", "parameter"),
    [
        ("1", "Int"),
        ("0xff", "Int"),
        ("1_000L", "Long"),
        ("0b1010L", "Long"),
        ("1.0", "Double"),
        ("1e10", "Double"),
        ("1.0f", "Float"),
        ("3000000000", "Long"),
        ("'a'", "Char"),
        ('"a$n"', "String"),
        ("n > 1", "Boolean"),
        ("n + 1L", "Long"),
    ],
)
def test_an_argument_chooses_its_overload(argument: str, parameter: str) -> None:
    kinds = ("Boolean", "Char", "Double", "Float", "Int", "Long", "String")
    text = "".join(f"fun take(x: {kind}) {{}}\n" for kind in kinds)
    found = _one(text + f"fun f(n: Int) {{ «1»take({argument}) }}")
    assert found["1"].endswith(f"({parameter})")


@pytest.mark.parametrize(
    "value", ["(a + b)", "a[1]", "a()", "(-a)", "a.let { (p, _) -> p }", "(a..b)", "(a to b).first"]
)
def test_a_value_is_typed_through_operators(value: str) -> None:
    declared = """
class V(val x: Int) {
    fun go() {}
    operator fun plus(o: V): V = o
    operator fun get(i: Int): V = this
    operator fun invoke(): V = this
    operator fun unaryMinus(): V = this
    operator fun component1(): V = this
    operator fun component2(): Int = x
    operator fun rangeTo(o: V): V = o
}
"""
    assert _one(declared + f"fun f(a: V, b: V) {{\n    {value}.«1»go()\n}}") == {"1": "V.go"}


@pytest.mark.parametrize(
    ("bound", "expected"),
    [
        ("made: (Int) -> Unit", "outside"),
        ("made: @Composable (Int) -> Unit", "outside"),
        ("made: suspend Bare.(Int) -> Unit", "outside"),
        ("made: ((Int) -> Unit)? = null", "outside"),
        ("made: Int", "made"),
        ("made: Bare", "made"),
    ],
)
def test_a_parameter_hides_a_function_only_when_it_can_be_called(bound: str, expected: str) -> None:
    text = f"class Bare\nfun made(n: Int) {{}}\nfun f({bound}) {{\n    «1»made(1)\n}}\n"
    assert _one(text) == {"1": expected}


def test_only_an_operator_is_called_like_a_function() -> None:
    found = _one(
        "class Use {\n    operator fun invoke() {}\n}\nclass Not {\n    fun invoke() {}\n}\n"
        "fun f(use: Use, not: Not) { «1»use(); «2»not() }"
    )
    assert found["1"] == "Use.invoke"
    assert found["2"] != "Not.invoke"


def test_generated_functions_have_their_own_symbols() -> None:
    found = _one(
        "data class P(val a: P?, val b: Int)\nenum class E { ONE; fun go() {} }\n"
        'fun f(p: P) { p.«1»copy(b = 2); p.copy().a?.«2»copy(); E.«3»valueOf("ONE").«4»go() }'
    )
    assert found == {"1": "P.copy", "2": "P.copy", "3": "E.valueOf", "4": "E.go"}


def test_a_name_is_read_through_aliases_and_imports() -> None:
    found = _ask(
        {
            "a/a.kt": "package a\nclass Repo { fun load() {} }\nfun Repo.sync() {}\nfun make() = Repo()\n",
            "b/b.kt": "package b\nfun make() = 1\nfun other() {}\n",
            "app/m.kt": "package app\nimport a.Repo as Store\nimport a.make\nimport a.sync\n"
            "typealias R = Store\n"
            "fun f(r: R) { r.«1»load(); r.«2»sync(); «3»make().«4»load(); «5»other() }\n",
        }
    )
    assert found["1"] == found["4"] == "Repo.load"
    assert (found["2"], found["3"]) == ("sync", "make")
    assert found["5"] == "?name"


def test_this_and_super_name_the_class_they_stand_in() -> None:
    found = _one(
        "open class A {\n    open fun go() {}\n}\n"
        "class B : A() {\n"
        "    override fun go() {\n        super.«1»go()\n    }\n"
        "    fun String.x() {\n        this@B.«2»go()\n    }\n"
        "    inner class C {\n        fun go() {\n            this@B.«3»go()\n            «4»go()\n        }\n    }\n"
        "}\n"
    )
    assert found == {"1": "A.go", "2": "B.go", "3": "B.go", "4": "C.go"}


def test_a_constructor_parameter_is_seen_by_initializers_and_not_by_functions() -> None:
    found = _one(
        "class Repo { fun load() = 1 }\n"
        "class V(\n    /* don't /* nested { */ read this */\n    done: () -> Unit = {},\n    repo: Repo\n) /* { */ {\n"
        "    val data = repo.«1»load()\n"
        "    init { repo.«2»load() }\n"
        "    fun f() { repo.«3»load() }\n"
        "}\n"
    )
    assert found["1"] == found["2"] == "Repo.load"
    assert found["3"] != "Repo.load"


def _on_disk(files: dict[str, str], root: Path) -> dict[str, str]:
    """:func:`_ask`, where the packages of Java files are read from the disk."""
    for path, text in files.items():
        (root / path).parent.mkdir(parents=True, exist_ok=True)
        (root / path).write_text(_MARK.sub("", text), encoding="utf-8")
    return _ask(files, root)


_STORE = """package lib;
import android.os.Parcelable;
import java.util.List;
public class Store<T> {
    public static Store open(String id) { return null; }
    public static Store open(String id, Config config) { return null; }
    public static Store open(String id, int mode) { return null; }
    public boolean put(String key, boolean value) { return true; }
    public boolean put(String key, final @Nullable String value) { return true; }
    public boolean put(String key, byte[] value) { return true; }
    public boolean put(String key, Parcelable value) { return true; }
    public Config config() { return null; }
    public Row.Cell cell() { return null; }
    public T first() { return null; }
    public List<String> names() { return null; }
    public void on(Hook hook) {}
    public void on(String name) {}
    public void all(String... names) {}
    public void all(int[] numbers) {}
}
"""
_AROUND = {
    "lib/Store.java": _STORE,
    "lib/Config.java": "package lib;\npublic class Config { public void save() {} }\n",
    "lib/Row.java": "package lib;\npublic class Row {\n"
    "    public static class Cell { public void save() {} }\n}\n",
    "lib/Hook.java": "package lib;\npublic interface Hook { void run(String s); }\n",
}


@pytest.mark.parametrize(
    ("body", "line"),
    [
        ('Store.«1»open("a", made())', 6),
        ('Store.«1»open("a", 1)', 7),
        ('Store.open("a").«1»put(name(), true)', 8),
        ('Store.open("a").«1»put(name(), name())', 9),
        ('Store.open("a").«1»put(name(), ByteArray(1))', 10),
        ('Store.open("a").«1»put(name(), parcel())', 11),
        ('Store.open("a").«1»on { }', 16),
        ('val h: (String) -> Unit = {}; Store.open("a").«1»on(h)', 16),
        ('Store.open("a").«1»on(name())', 17),
        ('Store.open("a").«1»all("a", "b")', 18),
        ('Store.open("a").«1»all(intArrayOf(1))', 19),
    ],
)
def test_the_types_of_a_java_method_choose_between_its_overloads(
    tmp_path: Path, body: str, line: int
) -> None:
    files = {
        **_AROUND,
        "app/m.kt": "package app\nimport lib.*\nimport android.os.Parcelable\n"
        'fun made() = Config()\nfun name(): String = ""\n'
        f"fun parcel(): Parcelable = TODO()\nfun f() {{ {body} }}\n",
    }
    _on_disk(files, tmp_path)
    parsed = _parsed(files, tmp_path)
    at = {s.id: s.start_line for s in parsed["lib/Store.java"].symbols}
    engine = CallResolver(parsed, {p: set() for p in parsed}, repo_path=tmp_path)._engine_for(
        "app/m.kt"
    )
    text = files["app/m.kt"]
    answer = engine.answers("app/m.kt")[len(text[: text.index("«")].encode())]
    assert [at[s] for s in answer.symbols] == [line]


def test_what_a_java_method_gives_is_known(tmp_path: Path) -> None:
    found = _on_disk(
        {
            **_AROUND,
            "app/m.kt": "package app\nimport lib.Store\nclass Own { fun save() {} }\n"
            "fun f() {\n"
            '    val s = Store.open("a")\n    s.config().«1»save()\n    s.cell().«2»save()\n'
            "    s.first().«3»save()\n    s.config().«4»gone()\n}\n",
        },
        tmp_path,
    )
    assert found == {"1": "Config.save", "2": "Cell.save", "3": "?receiver", "4": "?member"}


def test_a_nearer_function_that_fits_by_an_unread_type_leaves_the_call_open() -> None:
    found = _one(
        "import lib.Headers\nimport lib.read\n"
        "fun minOf(a: Long, b: Int): Long = a\n"
        "fun Headers.toSortedMap() {}\n"
        "fun f(n: Long, m: Map<String, String>, h: Headers) {\n"
        "    «1»minOf(n, 1)\n    «2»minOf(n, read())\n"
        "    h.«3»toSortedMap()\n    m.«4»toSortedMap()\n    «5»minOf(n, n)\n}\n"
    )
    assert found == {
        "1": "minOf",
        "2": "?overload",
        "3": "toSortedMap",
        "4": "?overload",
        "5": "outside",
    }


def test_a_member_is_kept_over_an_extension_of_the_repo_that_also_fits() -> None:
    found = _one(
        "import lib.read\nclass Cmd { fun parse(a: String) {} }\n"
        "fun Cmd.parse(a: List<String>) {}\nfun f(c: Cmd) { c.«1»parse(read()) }\n"
    )
    assert found == {"1": "Cmd.parse"}


def test_one_function_of_two_source_sets_is_the_one_of_the_file(tmp_path: Path) -> None:
    text = (
        "package app\ninternal inline fun <R> wrap(n: Int, block: (String) -> R): R = block(\"\")\n"
    )
    found = _on_disk(
        {
            "build.gradle.kts": "kotlin { jvm() }\n",
            "src/oneMain/kotlin/a.kt": text + 'fun f() { «1»wrap(1) { "" } }\n',
            "src/twoMain/kotlin/b.kt": text,
        },
        tmp_path,
    )
    assert found["1"] == "wrap"


def test_a_java_method_and_its_kotlin_override_are_one(tmp_path: Path) -> None:
    """The type both take is unread, and named in full on one side only."""
    found = _on_disk(
        {
            "app/Base.java": "package app;\nimport android.os.Bundle;\n"
            "public class Base { public void start(Bundle b) {} }\n",
            "app/m.kt": "package app\nimport android.os.*\n"
            "class Own : Base() { override fun start(b: Bundle) {} }\n"
            "fun f(o: Own, b: Bundle) { o.«1»start(b) }\n",
        },
        tmp_path,
    )
    assert found == {"1": "Own.start"}


def test_a_java_class_is_called_by_its_header(tmp_path: Path) -> None:
    files = {
        "app/J.java": "package app;\npublic class J {\n"
        "    public static J make() { return new J(); }\n"
        '    public String getName() { return ""; }\n'
        "    public void go(Runnable r) {}\n"
        "}\n",
        "app/m.kt": "package app\nfun f() { J.«1»make(); J().«2»go { }; J().«3»getName() }\n",
    }
    assert _on_disk(files, tmp_path) == {"1": "J.make", "2": "J.go", "3": "J.getName"}


def test_a_type_outside_the_repo_is_not_a_namesake_and_an_unread_base_decides_nothing() -> None:
    found = _ask(
        {
            "app/m.kt": "package app\nimport lib.Client\nimport lib.Base\n"
            "class Mine {\n    fun send() {}\n}\n"
            "class Sub : Base() {\n    fun own() {}\n}\n"
            "class Odd : Gone()\n"
            "fun f(c: Client, s: Sub, o: Odd) {\n"
            "    c.«1»send()\n    s.«2»own()\n    s.«3»send()\n    o.«4»send()\n}\n",
            # Declared in the repo, where ``app`` does not see it.
            "far/g.kt": "package far\nopen class Gone\n",
        }
    )
    assert found == {"1": "outside", "2": "Sub.own", "3": "outside", "4": "?member"}


def test_a_class_the_grammar_gives_up_in_keeps_what_was_read_and_may_have_more() -> None:
    files = {
        "app/r.kt": "package app\nclass Reader {\n    fun next(): Int = 1\n    val s: Int\n"
        "        field = \n    fun late() {\n}\n",
        "app/m.kt": "package app\nfun f(r: Reader) {\n    r.«1»next()\n    r.«2»late()\n}\n",
    }
    found = _ask(files)
    assert found["1"].endswith("next")
    assert found["2"].startswith("?")


def test_a_mock_has_the_type_it_stands_for() -> None:
    found = _one(
        "import io.mockk.every\nimport io.mockk.mockk\n"
        "class Repo {\n    fun find(id: Int) = 1\n}\n"
        "class T {\n    private val repo = mockk<Repo>()\n    fun t() {\n"
        "        every { repo.«1»find(any()) } returns 2\n    }\n}\n"
    )
    assert found == {"1": "Repo.find"}


def test_a_constructor_of_a_class_named_in_backticks_has_its_symbol() -> None:
    found = _one(
        "class `-Reader` {\n    constructor(root: Int) {\n    }\n}\n"
        "fun f() {\n    «1»`-Reader`(1)\n}\n"
    )
    assert "Reader" in found["1"]


def test_an_extension_in_a_companion_is_found_for_a_receiver_in_scope() -> None:
    found = _one(
        "fun helper() {}\nclass A {\n    companion object {\n        fun String.trim() {}\n"
        "        fun List<Int>.helper() {}\n    }\n    fun String.go() {\n        «1»trim()\n    }\n"
        "    fun f(s: List<Int>) {\n        with(s) {\n            «2»helper()\n        }\n    }\n}\n"
    )
    assert found == {"1": "A.trim", "2": "A.helper"}


@pytest.mark.parametrize(
    ("declared", "expected"),
    [
        ("open class Base {\n    fun helper() {}\n}\nobject Foo : Base()", "Base.helper"),
        (
            "interface I {\n    fun helper() {}\n}\nclass Foo {\n    companion object : I\n}",
            "I.helper",
        ),
        ("object Foo : Gone()", "?"),
    ],
)
def test_an_imported_member_may_be_inherited(declared: str, expected: str) -> None:
    files = {
        "app/a.kt": f"package app\n{declared}\n",
        "gone/b.kt": "package gone\nopen class Gone\n",
        "other/m.kt": "package other\nimport app.Foo.helper\nfun f() {\n    «1»helper()\n}\n",
    }
    assert _ask(files)["1"].startswith(expected)


_TESTED = """
open class Base
class Sub : Base() {
    fun go() {}
}
class Other {
    fun go() {}
}
fun Base.go() {}
fun Any.with(b: Other.() -> Unit) {}
fun use(b: (Other) -> Unit) {}
"""


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        ("if (x is Sub) {\n        x.«1»go()\n    }", "Sub.go"),
        ("if (x is Sub) {\n        use { x: Other -> x.«1»go() }\n    }", "Other.go"),
        (
            "x.let {\n        if (it is Sub) {\n            use { it.«1»go() }\n        }\n    }",
            "Other.go",
        ),
        (
            "if (x is Sub) {\n        for (x in others) {\n            x.«1»go()\n        }\n    }",
            "Other.go",
        ),
        ("if (x is Sub) {\n        use { x: Other -> 1 }\n        x.«1»go()\n    }", "Sub.go"),
        ("if (x !is Sub) return\n    if (c) {\n        x = o\n    }\n    x.«1»go()", "go"),
        ("if (x !is Sub) return\n    x.«1»go()\n    x = o", "Sub.go"),
    ],
)
def test_a_test_says_nothing_of_a_nearer_name_or_after_an_assignment(
    body: str, expected: str
) -> None:
    text = f"{_TESTED}fun f(o: Base, others: List<Other>, c: Boolean) {{\n    var x = o\n    {body}\n}}\n"
    assert _one(text) == {"1": expected}


def test_this_in_a_lambda_with_a_receiver_is_that_receiver() -> None:
    text = (
        f"{_TESTED}fun Base.f() {{\n    if (this is Sub) {{\n        this.«1»go()\n"
        "        with { this.«2»go() }\n    }\n}\n"
    )
    assert _one(text) == {"1": "Sub.go", "2": "Other.go"}


def test_the_defaults_of_a_local_function_are_read() -> None:
    text = "fun one() = 1\nfun f() {\n    fun local(p: Int = «1»one()) {}\n    local()\n}\n"
    assert _one(text) == {"1": "one"}


def test_a_written_type_means_the_local_class_of_its_own_function() -> None:
    text = "open class A {\n    fun go() {}\n}\nopen class B {\n    fun go() {}\n}\nclass T {\n"
    for number, (name, base) in enumerate((("one", "A"), ("two", "B")), 1):
        text += (
            f"    fun {name}() {{\n        class Item : {base}() {{\n"
            f"            fun me(o: Item) {{\n                o.«{number}»go()\n            }}\n"
            f"        }}\n        val i: Item = Item()\n        i.«{number + 2}»go()\n    }}\n"
        )
    assert _one(text + "}\n") == {"1": "A.go", "2": "B.go", "3": "A.go", "4": "B.go"}


def _in_sets(root: Path, script: str, files: dict[str, str]) -> dict[str, str]:
    (root / "build.gradle.kts").write_text(script)
    return _ask({f"src/{name}/kotlin/f.kt": f"package app\n{t}" for name, t in files.items()}, root)


def test_a_set_nothing_places_may_see_the_only_declaration(tmp_path: Path) -> None:
    """``createSourceSet`` is a helper of the project, so what unixMain depends on is unread."""
    files = {
        "commonMain": "fun c() {}\n",
        "nativeMain": "internal fun e() {}\n",
        "nonJsMain": "",
        "unixMain": "fun u() {}\nfun go() {\n    «1»e()\n    «2»c()\n}\n",
        "appleMain": "fun go2() { «3»u() }\n",
    }
    script = 'kotlin { sourceSets { createSourceSet("unixMain", parent = nativeMain)\n'
    script += "unixMain.dependsOn(nonJsMain) } }\n"
    assert _in_sets(tmp_path, script, files) == {"1": "e", "2": "c", "3": "u"}


def test_a_set_the_template_places_elsewhere_is_not_seen(tmp_path: Path) -> None:
    files = {"commonMain": "", "appleMain": "fun a() {}\n", "linuxMain": "fun go() { «1»a() }\n"}
    assert _in_sets(tmp_path, "", files) == {"1": "?name"}


def test_two_unplaced_sets_that_declare_a_name_leave_it_open(tmp_path: Path) -> None:
    files = {
        "commonMain": "",
        "oneMain": "fun a() {}\n",
        "twoMain": "fun a() {}\n",
        "linuxMain": "fun go() { «1»a() }\n",
    }
    assert _in_sets(tmp_path, "", files) == {"1": "?overload"}


_SERVICE = "package app\nclass Service\nfun Any.configure() {}\nfun help() {}\n"
_USES = "package app\nfun go(s: Any) {\n    s.«1»configure()\n    «2»Service()\n    «3»help()\n}\n"


def _modules_asked(root: Path, uses: str) -> set[str]:
    """The modules whose declarations the calls of the file *uses* run."""
    files = {f"{m}/src/main/kotlin/S.kt": _SERVICE for m in ("one", "two", "lib/three")}
    parsed = _parsed({**files, uses: _USES}, root)
    resolver = CallResolver(parsed, {path: set() for path in parsed}, repo_path=root)
    answers = resolver._engine_for(uses).answers(uses)
    symbols = {s for a in answers.values() for s in (*a.symbols, *a.candidates)}
    assert len(answers) == 3 and len(symbols) % 3 == 0
    return {s.partition("/src/")[0] for s in symbols}


def test_of_two_modules_with_one_name_a_file_means_its_own(tmp_path: Path) -> None:
    assert _modules_asked(tmp_path, "one/src/test/kotlin/T.kt") == {"one"}


@pytest.mark.parametrize("named", ['project(":lib:three")', "projects.lib.three"])
def test_then_the_module_its_build_script_names(tmp_path: Path, named: str) -> None:
    (tmp_path / "use").mkdir()
    (tmp_path / "use/build.gradle.kts").write_text(f"dependencies {{ implementation({named}) }}\n")
    assert _modules_asked(tmp_path, "use/src/main/kotlin/U.kt") == {"lib/three"}


def test_modules_nobody_names_stay_open(tmp_path: Path) -> None:
    assert _modules_asked(tmp_path, "use/src/main/kotlin/U.kt") == {"one", "two", "lib/three"}


_CTX = "class Ctx\nclass Act { operator fun invoke(n: Int) {} }\n"


@pytest.mark.parametrize(
    ("held", "function", "call", "expected"),
    [
        ("(Int) -> String", "fun act(a: String, b: String) {}", 'act("x", "y")', "act"),
        ("(Int) -> String", "fun act(a: String) {}", 'act("x")', "act"),
        ("(Int) -> String", "fun act(a: Int) {}", "act(1)", "K.act"),
        ("Act", "fun K.act(s: String) {}", 'act("a")', "act"),
        ("Act", "fun K.act(s: String) {}", "act(1)", "Act.invoke"),
    ],
)
def test_a_property_is_called_only_with_what_it_takes(
    held: str, function: str, call: str, expected: str
) -> None:
    text = f"{_CTX}class K {{\n    val act: {held} = TODO()\n    fun go() {{ «1»{call} }}\n}}\n{function}\n"
    assert _one(text) == {"1": expected}


@pytest.mark.parametrize(
    ("outer", "call", "expected"),
    [
        ("", 'act("x")', "K.act"),
        ("", 'act("x", "y")', "?overload K.act"),
        ("val act: (Long) -> String = TODO()\n", 'act("x")', "?overload K.act act"),
    ],
)
def test_a_property_that_takes_no_such_arguments_is_certain_only_alone_and_by_their_number(
    outer: str, call: str, expected: str
) -> None:
    text = (
        f"package app\n{outer}class K {{\n    val act: (Int) -> String = TODO()\n"
        f"    fun go() {{ {call} }}\n}}\n"
    )
    parsed = _parsed({"app/m.kt": text})
    engine = CallResolver(parsed, {"app/m.kt": set()}, repo_path=None)._engine_for("app/m.kt")
    answer = engine.answers("app/m.kt")[text.encode().index(call.encode())]
    symbols = [s.partition("::")[2].replace("::", ".") for s in (*answer.symbols, *answer.candidates)]
    assert " ".join([f"?{answer.unknown}"] * bool(answer.unknown) + symbols) == expected


def test_a_property_called_on_a_receiver_takes_the_arguments_behind_it() -> None:
    text = (
        'class Ctx\nclass K {\n    val act: Ctx.(List<String>) -> String = { "" }\n'
        "    fun go(c: Ctx, l: List<String>) {\n        «1»act { it }\n        «2»act(c, l)\n"
        "        c.«3»act(l)\n    }\n}\nfun K.act(f: (Int) -> Unit) {}\n"
    )
    assert _one(text) == {"1": "act", "2": "K.act", "3": "K.act"}


def test_a_reference_to_a_nested_class_is_its_constructor() -> None:
    text = (
        "sealed interface St { data class Success(val x: Int) : St }\n"
        "fun use(f: (Int) -> St) {}\nfun go() { use(St::«1»Success) }\n"
    )
    assert _one(text) == {"1": "St.Success"}


# Cut down from a real file: the grammar ends the class at its first line.
_CLOSED_EARLY = """open class MordantHelpFormatter(
        return verticalLayout {
    override fun normalizeParameter(name: String): String = "<${name.lowercase()}>"
    override fun styleUsageTitle(title: String): String = theme.style("warning")(title)
    override fun styleOptionalUsageParameter(parameter: String): String {
        return theme.style("muted")(parameter)
    }

    override fun styleMetavar(metavar: String): String {
        return (theme.style("warning") + theme.style("muted"))(metavar)
    }

    override fun renderDefinitionTerm(row: DefinitionRow): Widget {
        val termPrefix = when {
            row.marker.isNullOrEmpty() -> "  "
            else -> row.marker + "  ".drop(row.marker!!.length).ifEmpty { " " }
        }
        return Text(termPrefix + row.term, whitespace = Whitespace.PRE_WRAP)
    }
}
"""


def test_functions_behind_a_class_the_grammar_closed_early_are_its_members() -> None:
    files = {
        "app/page.kt": _CLOSED_EARLY,
        "app/use.kt": 'fun go(p: MordantHelpFormatter) { p.«1»styleUsageTitle("") }\n',
    }
    assert _ask(files) == {"1": "styleUsageTitle"}


def test_a_name_is_worked_out_again_for_a_file_that_was_read() -> None:
    files = {
        "app/a.kt": "package app\nimport lib.Tok\nfun made(): Tok = Tok()\nfun go(t: Tok) { t.«1»run() }\n",
        "lib/tok.kt": "package lib\nclass Tok { fun run() {} }\n",
        "use/b.kt": "package use\nimport app.made\nfun go() { made().«2»run() }\n",
    }
    assert _ask(files) == {"1": "Tok.run", "2": "Tok.run"}
    resolver = CallResolver(_parsed(files), {path: set() for path in files})
    engine = resolver._engine_for("app/a.kt")
    engine.answers("app/a.kt")
    kinds = {(key[0], key[1]) for key in engine.index._answers.settled}
    assert not kinds & {("kt scope", "app/a.kt"), ("kt named", "app/a.kt")}


def test_a_name_that_needs_itself_is_unknown_whichever_file_is_read_first() -> None:
    files = {
        "app/a.kt": "package app\nimport app.Obj.Nested\nobject Obj : Nested() {\n"
        " open class Nested { fun run() {} }\n}\nfun go(n: Nested) { n.«1»run() }\n"
        "interface I {\n fun other(): Nested\n}\n",
        "use/b.kt": "package use\nimport app.I\nfun go(i: I) { i.other().«2»run() }\n",
    }
    first = _ask(files)
    assert first["2"].startswith("?")
    assert _ask(dict(reversed(files.items()))) == first

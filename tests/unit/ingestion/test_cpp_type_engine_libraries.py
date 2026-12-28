"""C++ calls in code that leans on libraries the repo does not hold: Qt, Boost, Catch2."""

from __future__ import annotations

import pytest

from tests.unit.ingestion.conftest import Asked


def test_a_pointer_to_a_library_type_picks_the_overload(asked: Asked) -> None:
    found = asked({
        "store.h": """#pragma once
class Mine {};
class Store {
  void run(QDatabase* db, sqlite3* raw, Mine* mine, Lib::A::Tag* tag);
  static int check(QDatabase* db);
  static int check(sqlite3* raw);
  int mixed(Mine* one);
  int mixed(sqlite3* raw);
  int tagged(Lib::A::Tag* tag);
  int tagged(Lib::B::Tag* tag);
};
""",
        "store.cpp": """#include "store.h"
int Store::check(QDatabase* const db) { return 1; }
int Store::check(sqlite3* raw) { return 2; }
int Store::mixed(Mine* one) { return 3; }
int Store::mixed(sqlite3* raw) { return 4; }
int Store::tagged(Lib::A::Tag* tag) { return 5; }
int Store::tagged(Lib::B::Tag* tag) { return 6; }
void Store::run(QDatabase* db, sqlite3* raw, Mine* mine, Lib::A::Tag* tag) {
  /*db*/check(db); /*raw*/check(raw);
  /*mine*/mixed(mine); /*other*/mixed(raw);
  /*tag*/tagged(tag); /*unknown*/check(find());
}
""",
    })  # fmt: skip
    assert found == {
        "db": "store.cpp:2", "raw": "store.cpp:3", "mine": "store.cpp:4", "other": "store.cpp:5",
        # The graph has one symbol for ``A::Tag*`` and ``B::Tag*``.
        "tag": "store.cpp:7", "unknown": "?overload",
    }  # fmt: skip


_FIXTURES = """struct Other { void hit(); };
struct Fixture { void hit(); };
namespace deep { struct Inner { void hit(); }; }
"""


@pytest.mark.parametrize(
    ("test", "line"),
    [
        ("BOOST_FIXTURE_TEST_CASE(one, Fixture)\n{", "2"),
        ("BOOST_FIXTURE_TEST_CASE(Other, deep::Inner) {", "3"),
        ('BOOST_FIXTURE_TEST_CASE(one, Fixture, *label("x")) {', "2"),
        ('TEST_CASE_METHOD(Fixture, "one", "[tag]") {', "2"),
        ('TEST_CASE_FIXTURE(Fixture, "one") {', "2"),
        ("BOOST_FIXTURE_TEST_SUITE(all, Fixture)\nBOOST_AUTO_TEST_CASE(one)\n{", "2"),
        ("BOOST_FIXTURE_TEST_SUITE(all, Fixture)\nBOOST_AUTO_TEST_SUITE(in)\nBOOST_AUTO_TEST_CASE(one)\n{", "2"),
        (
            "BOOST_FIXTURE_TEST_SUITE(all, Fixture)\nBOOST_FIXTURE_TEST_SUITE(in, Other)\n"
            "BOOST_AUTO_TEST_SUITE_END()\nBOOST_AUTO_TEST_CASE(one)\n{",
            "2",
        ),
    ],
)
def test_a_test_sees_the_members_of_its_fixture(asked: Asked, test: str, line: str) -> None:
    assert asked(f"{_FIXTURES}{test}\n  /*it*/hit();\n}}\n") == {"it": line}


@pytest.mark.parametrize(
    "test",
    [
        "BOOST_AUTO_TEST_CASE(Fixture)\n{",
        "BOOST_FIXTURE_TEST_SUITE(all, Fixture)\nBOOST_AUTO_TEST_SUITE_END()\nBOOST_AUTO_TEST_CASE(one)\n{",
        'TEST_CASE("Fixture") {',
    ],
)
def test_a_test_without_a_fixture_sees_no_members(asked: Asked, test: str) -> None:
    (found,) = asked(f"{_FIXTURES}{test}\n  /*it*/hit();\n}}\n").values()
    assert found.startswith("?")


@pytest.mark.parametrize(
    "hidden",
    ["/*\n{}\n*/", "#define UNUSED \\\n{}", "// one \\\n{}", 'const char* text = R"(\n{}\n)";', "#if 0\n{}\n#endif", "#if 0\n{}\n#else\nint n;\n#endif"],
)
def test_a_suite_that_is_not_compiled_gives_no_fixture(asked: Asked, hidden: str) -> None:
    other = hidden.format("BOOST_FIXTURE_TEST_SUITE(off, Other)")
    text = f"{_FIXTURES}BOOST_FIXTURE_TEST_SUITE(all, Fixture)\n{other}\nBOOST_AUTO_TEST_CASE(one)\n{{\n"
    assert asked(f"{text}  /*it*/hit();\n}}\n") == {"it": "2"}


@pytest.mark.parametrize(
    ("suites", "line"),
    [
        ("BOOST_FIXTURE_TEST_SUITE(in, Tp<3>)", None),
        ("BOOST_FIXTURE_TEST_SUITE(in, ::Other)", "1"),
        ("BOOST_AUTO_TEST_CASE(a) {} BOOST_AUTO_TEST_SUITE_END()", None),
        ("BOOST_FIXTURE_TEST_SUITE(in, Other) BOOST_AUTO_TEST_SUITE_END()", "2"),
    ],
)
def test_a_suite_has_its_own_fixture(asked: Asked, suites: str, line: str | None) -> None:
    text = f"{_FIXTURES}BOOST_FIXTURE_TEST_SUITE(all, Fixture)\n{suites}\nBOOST_AUTO_TEST_CASE(one)\n{{\n"
    found = asked(f"{text}  /*it*/hit();\n}}\n")["it"]
    assert found == line if line else found.startswith("?")


def test_a_signal_is_called_behind_emit(asked: Asked) -> None:
    found = asked("""struct Part { void moved(int a); };
class Panel {
  void go(bool b, Part* p);
  void done(int a);
  void sent();
};
void Panel::go(bool b, Part* p) {
  emit /*first*/done(b);
  Q_EMIT /*macro*/done(b); emit /*second*/sent();
  if (b) emit /*branch*/sent(); else emit /*other*/done(1);
  emit p->/*member*/moved(2);
  auto later = [this] { emit /*lambda*/sent(); };
}
""")
    assert found == {
        "first": "4", "macro": "4", "second": "5", "branch": "5", "other": "4", "member": "1", "lambda": "5",
    }  # fmt: skip


_POINTERS = """#pragma once
#include <boost/intrusive_ptr.hpp>
using boost::intrusive_ptr;
#define POINTERS(klass) \\
  typedef intrusive_ptr<klass> Ptr; \\
  using List = std::vector<Ptr>
#define OBJECT(klass) \\
  POINTERS(klass); \\
  static int kind();
#define NAMED(klass, name) typedef intrusive_ptr<const klass> name
"""


def test_a_macro_names_types_in_a_class(asked: Asked) -> None:
    found = asked({
        "pointers.h": _POINTERS,
        "main.cpp": """#include "pointers.h"
struct Base { POINTERS(Base); void go(); void up(); };
struct Host : Base { OBJECT(Host); NAMED(Host, View); void go(); void see() const; void own(Ptr p); };
struct Plain : Base { void go(); };
void use(const Host::Ptr& h, Host::View v, Host::List all, Base::Ptr b, Plain::Ptr p, intrusive_ptr<Host> w) {
  h->/*host*/go(); h->/*base*/up(); v->/*view*/see(); w->/*written*/go();
  b->/*other*/go(); p->/*inherited*/go();
  for (auto& one : all) one->/*list*/go();
}
void Host::own(Ptr p) { p->/*inside*/go(); }
""",
    })  # fmt: skip
    assert found == {
        "host": "3", "base": "2", "view": "3", "written": "3", "other": "2", "inherited": "2", "list": "3",
        "inside": "3",
    }  # fmt: skip


def test_a_macro_with_two_definitions_names_no_type(asked: Asked) -> None:
    found = asked("""struct A { void go(); };
struct B { void go(); };
#ifdef FAST
#define HOLDS(K) typedef A* Held
#else
#define HOLDS(K) typedef B* Held
#endif
struct Host { HOLDS(Host); HELD(Host); };
void use(Host::Held h, Host::Ptr p) { h->/*either*/go(); p->/*undefined*/go(); }
""")
    assert found["either"].startswith("?") and found["undefined"].startswith("?")


def test_a_text_of_qt_picks_the_overload(asked: Asked) -> None:
    found = asked("""struct Own {};
class Song {
  void set(const QString& a);
  void set(const TagLib::String& a);
  void put(QLatin1String a);
  void put(int a);
  void own(const QString& a);
  void own(const Own& a);
  void run();
};
void Song::run() {
  /*literal*/set(u"x"_s); /*macro*/set(QStringLiteral("x")); /*tr*/set(QObject::tr("x")); /*made*/set(QString());
  /*latin*/put(QLatin1String("x")); /*short*/put("x"_L1); /*other*/own(tr("x"));
  /*either*/set("x"_L1);
}
""")
    assert found.pop("either").startswith("?")
    assert found == {
        "literal": "3", "macro": "3", "tr": "3", "made": "3", "latin": "5", "short": "5", "other": "7",
    }  # fmt: skip


def test_a_text_of_qt_goes_to_a_view_but_first_to_its_own_type(asked: Asked) -> None:
    found = asked("""class Song {
  void own(const QString& a);
  void own(QStringView a);
  void view(QStringView a);
  void view(int a);
  void latin(QLatin1StringView a);
  void latin(const QString& a);
  void open(QStringView a);
  void open(QByteArray a);
  void run();
};
void Song::run() {
  /*own*/own(u"x"_s); /*view*/view(u"x"_s); /*latin*/latin("x"_L1); /*open*/open(u"x"_s);
  /*renamed*/latin(QLatin1String("x"));
}
""")
    assert found.pop("open").startswith("?")
    assert found == {"own": "2", "view": "4", "latin": "6", "renamed": "6"}


def test_a_number_with_the_suffix_of_a_text_is_no_text(asked: Asked) -> None:
    found = asked("""void wait(long a);
void wait(const std::string& a);
void run() { /*number*/wait(5_s); /*latin*/wait(5_L1); /*letter*/wait('x'_s); }
""")
    assert all(target.startswith("?") for target in found.values()) and len(found) == 3


def test_a_suffix_the_repo_declares_out_of_reach_is_not_that_of_qt(asked: Asked) -> None:
    found = asked({
        "inc/lit.h": """struct Own {};
Own operator""_s(const char* a, unsigned long n);
""",
        "main.cpp": """#include <mylib/lit.h>
void g(const Own& a);
void g(const QString& a);
void run() { /*own*/g("x"_s); /*other*/g("x"_L1); }
""",
    })  # fmt: skip
    assert found["own"].startswith("?")


def test_a_view_of_a_text_does_not_make_another_class(asked: Asked) -> None:
    found = asked("""struct Viewy { Viewy(QStringView s); };
void k(const Viewy& o);
void k(...);
void run() { /*it*/k(tr("x")); }
""")
    assert found == {"it": "3"}


def test_a_function_named_tr_gives_what_it_says(asked: Asked) -> None:
    # Guards the order of the rules: what the repo declares goes before what Qt means by it.
    found = asked("""struct Own {};
Own tr(const char* a);
void set(const QString& a);
void set(const Own& a);
void run() { /*it*/set(tr("x")); }
""")
    assert found == {"it": "4"}


def test_a_null_pointer_compared_beside_the_repos_own_equals_is_read(asked: Asked) -> None:
    found = asked("""struct Text { Text(char c); Text(QStringView s); };
bool operator==(const Text& a, const Text& b);
void after();
void run(std::unique_ptr<int> p) { if (p == nullptr) return; /*after*/after(); }
""")
    assert found == {"after": "3"}

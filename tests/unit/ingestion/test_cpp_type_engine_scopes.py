"""C++ calls through what a name can mean where it stands: opened and nested namespaces,
macros that come and go, conversions, and declarations that the grammar nests wrongly.

Each case writes the calls it asks about as ``/*n*/name(...)`` (see ``asked``)."""

from __future__ import annotations

import pytest

from tests.unit.ingestion.conftest import Asked

# -- Namespaces ----------------------------------------------------------------


def test_a_nested_namespace_declares_the_ones_around_it(asked: Asked) -> None:
    found = asked("""namespace shop::net {
struct Client { void go(); static Client open(); };
void ping();
}
void f() {
  shop::net::Client client;
  client./*member*/go();
  shop::net::Client::/*static*/open()./*result*/go();
  shop::net::/*free*/ping();
}
""")
    assert found == {"member": "2", "static": "2", "result": "2", "free": "3"}


def test_a_namespace_is_found_in_one_that_is_opened(asked: Asked) -> None:
    found = asked("""namespace shop { namespace net { struct Client { void go(); }; void ping(); } }
namespace app {
using namespace shop;
void f(net::Client given) { given./*opened*/go(); net::/*free*/ping(); }
}
void g() {
  using namespace shop;
  net::Client client;
  client./*inside*/go();
}
void h(net::Client other) { other./*closed*/go(); }
""")
    assert found == {"opened": "1", "free": "1", "inside": "1", "closed": "?receiver"}


def test_functions_of_an_opened_namespace_compete(asked: Asked) -> None:
    found = asked("""void show(int number);
namespace text { void show(const char* line); }
void before() { /*before*/show(1); }
using namespace text;
void f() { /*text*/show("a"); /*number*/show(1); }
""")
    assert found == {"before": "1", "text": "2", "number": "1"}


def test_a_function_of_the_library_that_is_brought_in_competes(asked: Asked) -> None:
    found = asked("""namespace shop { struct Cart {}; void swap(Cart& a, Cart& b); }
void f(shop::Cart a, shop::Cart b) { using std::swap; /*own*/swap(a, b); }
""")
    assert found == {"own": "1"}


# -- Macros --------------------------------------------------------------------


def test_a_macro_counts_from_its_define_to_its_undef(asked: Asked) -> None:
    found = asked("""int least(int a, int b);
void f() { /*before*/least(1, 2); }
#define least(a, b) a
void g() { /*between*/least(1, 2); }
#undef least
void h() { /*after*/least(1, 2); }
""")
    assert found == {"before": "1", "between": "3", "after": "1"}


def test_a_header_can_take_back_a_macro_of_another(asked: Asked) -> None:
    found = asked({
        "platform.h": "#pragma once\n#define least(a, b) a\n",
        "maths.h": '#pragma once\n#include "platform.h"\n#undef least\nint least(int a, int b);\n',
        "main.cpp": '#include "maths.h"\nint f() { return /*n*/least(1, 2); }\n',
    })  # fmt: skip
    assert found == {"n": "maths.h:4"}


# -- Conversions and overloads --------------------------------------------------


def test_a_reference_qualifier_chooses(asked: Asked) -> None:
    found = asked("""struct Box { int* take() const &; long take() &&; static Box make(); };
int* Box::take() const & { return nullptr; }
long Box::take() && { return 1; }
void f(Box box, const Box& other) {
  box./*named*/take();
  other./*constant*/take();
  Box::make()./*passing*/take();
}
""")
    assert found == {"named": "2", "constant": "2", "passing": "3"}


def test_an_explicit_conversion_is_not_done_unasked(asked: Asked) -> None:
    found = asked("""struct Id { explicit operator bool() const; operator long() const; };
void take(bool yes);
void take(long number, int base = 10);
void f(Id id) { /*n*/take(id); }
""")
    assert found == {"n": "3"}


def test_a_plain_enum_counts_as_a_number(asked: Asked) -> None:
    found = asked("""enum Flag { Bold = 1, Thin = 2 };
enum class Level { Low };
void draw(const char* name);
void draw(int flags);
void draw(Level level);
void f() { /*number*/draw(Bold | Thin); /*level*/draw(Level::Low); }
""")
    assert found == {"number": "4", "level": "5"}


def test_a_literal_has_the_type_its_suffix_says(asked: Asked) -> None:
    found = asked("""void put(int a);
void put(long a);
void put(long long a);
void put(unsigned long long a);
void put(const char* a);
void f() { /*i*/put(1); /*l*/put(1L); /*ll*/put(1LL); /*ull*/put(1ull); /*name*/put(__func__); /*line*/put(__LINE__); }
""")
    assert found == {"i": "1", "l": "2", "ll": "3", "ull": "4", "name": "5", "line": "1"}


def test_the_class_stands_for_a_constructor_nobody_writes(asked: Asked) -> None:
    found = asked("""struct Point { int x; int y; };
void f(Point p) {
  Point* a = new /*copy*/Point(p);
  Point* b = new /*empty*/Point();
}
""")
    assert found == {"copy": "1", "empty": "1"}


def test_a_cast_of_a_library_gives_what_it_names(asked: Asked) -> None:
    found = asked("""struct Button { void press(); };
void f(Widget* any) { ui_cast<Button*>(any)->/*n*/press(); }
""")
    assert found == {"n": "1"}


# -- Bodies of tests ------------------------------------------------------------

DEVICE = "#pragma once\nstruct Device { int read(); };\nint scan(int from);\n"
BODIES = '#include "../src/device.h"\nint Device::read() { return 1; }\nint scan(int from) { return 1; }\n'


def test_a_shipped_call_runs_the_shipped_body(asked: Asked) -> None:
    found = asked({
        "src/device.h": DEVICE,
        "src/device.cpp": BODIES,
        "tests/fake_device.cpp": BODIES,
        "src/app.cpp": '#include "device.h"\nint f(Device& d) { return d./*member*/read() + /*free*/scan(1); }\n',
    })  # fmt: skip
    assert found == {"member": "src/device.cpp:2", "free": "src/device.cpp:3"}


def test_a_test_that_can_run_two_bodies_stays_open(asked: Asked) -> None:
    found = asked({
        "src/device.h": DEVICE,
        "src/device.cpp": BODIES,
        "tests/fake_device.cpp": BODIES,
        "tests/check.cpp": '#include "../src/device.h"\nint f(Device& d) { return d./*n*/read(); }\n',
    })  # fmt: skip
    assert found == {"n": "?unresolved"}


# -- What the grammar nests wrongly ----------------------------------------------


@pytest.mark.parametrize("label", ["private:", "public:", "protected:", "private slots:"])
def test_a_member_after_a_macro_and_a_label_keeps_its_type(asked: Asked, label: str) -> None:
    # A name alone in front of ``slots:`` reads as a method there.
    found = asked(f"""struct Part {{ void run(); }};
class Whole {{
  NO_COPY(Whole)
{label}
  Part* make();
  Part* part;
  void go() {{ make()->/*made*/run(); part->/*field*/run(); }}
}};
""")
    assert found == {"made": "1", "field": "1"}


def test_a_constructor_after_a_macro_and_a_label(asked: Asked) -> None:
    found = asked("""class Panel { OBJECT
public:
  explicit Panel(int size);
  int bits : 3;
};
Panel::Panel(int size) {}
void f() { new /*n*/Panel(3); }
""")
    assert found == {"n": "6"}


def test_a_function_after_a_macro_without_a_semicolon_is_none_of_the_body(asked: Asked) -> None:
    found = asked("""struct Row { void add(int cell); };
struct Table { ~Table(); void fill(Row row); };
namespace shop { struct Till { void ring(); };
Table::~Table() { FREE(rows) };
void Table::fill(Row row) { LOAD(rows, row./*braces*/add(1)) }
void put(Row* row, Till till) { row->/*parameter*/add(1); till./*space*/ring(); }
struct Drawer { Till till; void shut() { till./*field*/ring(); } };
void close(Drawer drawer) { drawer./*type*/shut(); }
}
""")
    assert found == {"braces": "1", "parameter": "1", "space": "3", "field": "3", "type": "7"}


def test_a_loop_of_a_macro_stays_in_its_body(asked: Asked) -> None:
    found = asked("""struct Row { void add(); };
void f(Row* rows) {
  Row* first = rows;
  EACH(row, rows) { first->/*inside*/add(); }
  first->/*behind*/add();
}
""")
    assert found == {"inside": "1", "behind": "1"}


# -- Depth ---------------------------------------------------------------------


def test_a_ladder_or_a_chain_is_read_to_its_end(asked: Asked) -> None:
    arms = " ".join(f"else if (n == {i}) {{ one.on(); }}" for i in range(300))
    links = ".on()" * 300
    picks = " ".join(f"n == {i} ? one :" for i in range(300))
    found = asked(f"""struct One {{ One& on(); void end(); }};
void f(One one, int n) {{
  if (One* found = &one) {{ }} {arms} else {{ found->/*ladder*/end(); }}
  one{links}./*chain*/end();
  ({picks} one)./*choice*/end();
  {"one.on(), " * 300} one./*comma*/end();
}}
""")
    assert found == dict.fromkeys(("ladder", "chain", "choice", "comma"), "1")


# -- What the build includes -----------------------------------------------------


@pytest.mark.parametrize(
    "stated",
    [
        "target_precompile_headers(app PRIVATE src/all.h <vector>)",
        "target_precompile_headers(app PRIVATE $<$<COMPILE_LANGUAGE:CXX>:${CMAKE_SOURCE_DIR}/src/all.h>)",
        "add_library(all INTERFACE)\ntarget_precompile_headers(all INTERFACE src/all.h)\n"
        "target_link_libraries(app PRIVATE all)",
        "add_library(base src/base.cpp)\ntarget_precompile_headers(base PRIVATE src/all.h)\n"
        "target_precompile_headers(app REUSE_FROM base)",
    ],
)
def test_a_precompiled_header_is_included(asked: Asked, stated: str) -> None:
    found = asked({
        "CMakeLists.txt": f"add_library(app src/work.cpp)\n{stated}\n",
        "src/all.h": "#pragma once\nstruct Job { void run(); };\n",
        "src/work.cpp": "void f(Job& job) { job./*stated*/run(); }\n",
        "src/apart.cpp": "void g(Job& job) { job./*apart*/run(); }\n",
    })  # fmt: skip
    assert found == {"stated": "src/all.h:2", "apart": "?receiver"}

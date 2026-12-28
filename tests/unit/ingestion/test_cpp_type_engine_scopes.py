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


def test_a_number_with_a_fraction_has_the_type_its_suffix_says(asked: Asked) -> None:
    found = asked("""void put(int a);
void put(float a);
void put(double a);
void put(long double a);
#define SIZE 0x1.8p3L
void f() { /*d*/put(1.0); /*f*/put(1.0f); /*ld*/put(1.0L); /*hex*/put(0x1p2); /*hexf*/put(0x1p2f);
  /*whole*/put(0x1E2F); /*named*/put(SIZE); }
""")
    assert found == {"d": "3", "f": "2", "ld": "4", "hex": "3", "hexf": "2", "whole": "1", "named": "4"}


def test_a_header_takes_back_the_macro_of_one_included_ahead(asked: Asked) -> None:
    files = {
        "a.h": "#pragma once\n#define work() other()\n",
        "b.h": "#pragma once\n#undef work\nvoid work();\n",
        "main.cpp": '#include "a.h"\n#include "b.h"\nvoid f() { /*after*/work(); }\n',
        "back.cpp": '#include "b.h"\n#include "a.h"\nvoid g() { /*ahead*/work(); }\n',
    }
    assert asked(files) == {"after": "b.h:3", "ahead": "a.h:2"}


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
        "add_library(lib src/lib.cpp)\ntarget_link_libraries(lib PRIVATE all)\n"
        "target_precompile_headers(app REUSE_FROM lib)\nadd_library(all INTERFACE)\n"
        "target_precompile_headers(all INTERFACE src/all.h)",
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

def test_a_function_instantiated_elsewhere_hides_nothing_behind_it(asked: Asked) -> None:
    found = asked("""namespace app {
template <class T> T read(int);
extern template int read<int>(int);
extern template char* read<>(int);
struct Text { void add(); };
}
void f(app::Text& text) { text./*behind*/add(); app::/*itself*/read<int>(1); }
""")
    assert found == {"behind": "5", "itself": "2"}


def test_a_table_reads_the_macro_that_its_includer_takes_back(asked: Asked) -> None:
    found = asked({
        "table.inc.h": "/*row*/ROW(Head)\n",
        "rows.h": '#pragma once\nstruct Head;\n#define ROW(x) x* get_##x();\n#include "table.inc.h"\n#undef ROW\n',
        "main.cpp": '#include "rows.h"\nvoid f() { /*after*/ROW(1); }\n',
    })  # fmt: skip
    assert found["row"].startswith("rows.h:3") and found["after"] == "?name"


def test_a_macro_can_stand_for_a_list_of_parameters(asked: Asked) -> None:
    found = asked("""#define PARAMS int first, const char* rest
#define GIVEN first, rest
#define NOTHING void
struct Text { };
void say(PARAMS);
void say(int first, const char* rest) { }
void show(const Text& text);
void show(Text& to, PARAMS) { /*passed*/say(GIVEN); }
void stop(NOTHING);
void f(Text text) {
  /*two*/say(1, "a");
  /*one*/show(text);
  /*three*/show(text, 1, "a");
  /*none*/stop();
}
""")
    assert found == {"passed": "6", "two": "6", "one": "7", "three": "8", "none": "9"}


def test_a_macro_has_the_type_of_its_value(asked: Asked) -> None:
    found = asked("""namespace io { struct Here { int line; }; struct Error { }; }
#define HERE io::Here{ __LINE__ }
#define NAME "name"
#define COUNT (12)
#define NONE 0
void put(io::Here);
void put(io::Error&);
void put(const char*);
void put(int);
void take(io::Error*);
void f() { /*made*/put(HERE); /*text*/put(NAME); /*number*/put(COUNT); /*zero*/take(NONE); }
""")
    assert found == {"made": "6", "text": "8", "number": "9", "zero": "10"}


def test_a_specialisation_runs_for_its_types_only(asked: Asked) -> None:
    found = asked({
        "read.h": "#pragma once\nstruct In { template <class T> static T read(int); };\n"
        "template <class T> T one(int);\n",
        "read.cpp": '#include "read.h"\ntemplate <> int In::read(int i) { return i; }\n'
        "template <> bool In::read(int i) { return i; }\ntemplate <> int one(int i) { return i; }\n",
        "main.cpp": '#include "read.h"\nvoid f() { In::/*int*/read<int>(1); In::/*bool*/read<bool>(1);\n'
        "In::/*other*/read<char>(1); /*sole*/one<int>(1); /*none*/one<char>(1); }\n",
    })  # fmt: skip
    assert found == {
        "int": "read.cpp:2", "bool": "read.cpp:3", "other": "read.h:2", "sole": "read.cpp:4", "none": "read.h:3",
    }  # fmt: skip


def test_a_condition_on_a_type_parameter_decides(asked: Asked) -> None:
    found = asked("""#include <type_traits>
#include <vector>
enum class Mode { on };
template <class T, std::enable_if_t<std::is_integral<T>::value, bool> = true> bool same(const T a, const T b);
template <class T, std::enable_if_t<std::is_floating_point<T>::value, bool> = true>
bool same(const T a, const T b, const T by = T());
template <class T, std::enable_if_t<std::is_lvalue_reference_v<T> || std::is_const_v<T>, int> = 0> void map(T&&) { }
template <class T, std::enable_if_t<!(std::is_lvalue_reference_v<T> || std::is_const_v<T>), int> = 0> void map(T&&) { }
template <class T> typename std::enable_if<std::is_enum<T>::value, int>::type put(T) { }
template <class T> typename std::enable_if<!std::is_enum<T>::value, int>::type put(T) { }
template <class T, std::enable_if_t<is_mine_v<T>, int> = 0> void own(T) { }
template <class T, std::enable_if_t<!is_mine_v<T>, int> = 0> void own(T) { }
std::vector<int> made();
void f(std::vector<int> row) {
  /*whole*/same(1, 2); /*broken*/same(1.0f, 2.0f); /*named*/map(row); /*fresh*/map(made());
  /*enum*/put(Mode::on); /*number*/put(1); /*open*/own(1);
}
""")
    assert found == {
        "whole": "4", "broken": "6", "named": "7", "fresh": "8", "enum": "9", "number": "10", "open": "?overload",
    }  # fmt: skip


def test_a_text_of_other_letters_is_no_view(asked: Asked) -> None:
    found = asked("""#include <string>
void clean(std::string_view text, char by = 'a');
void clean(std::wstring_view text, wchar_t by = L'a');
std::wstring wide();
void f() { /*wide*/clean(wide()); /*plain*/clean(std::string("a")); }
""")
    assert found == {"wide": "3", "plain": "2"}


def test_a_comment_in_a_macro_is_no_end_of_it(asked: Asked) -> None:
    found = asked("""#define CLOSE(x) \\
  shut(x); /* who cares */ \\
  x = 0;
struct Row { void add(); };
void f(Row& row) { /*macro*/CLOSE(a); row./*behind*/add(); }
""")
    assert found == {"macro": "1", "behind": "4"}


def test_a_namespace_nobody_includes_is_not_meant(asked: Asked) -> None:
    found = asked({
        "app.h": "#pragma once\nnamespace app { namespace msg { void say(); } }\n",
        "other.cpp": "namespace msg { void other(); }\n",
        "main.cpp": '#include "app.h"\nusing namespace app;\nvoid f() { msg::/*said*/say(); }\n',
    })  # fmt: skip
    assert found == {"said": "app.h:2"}


def test_only_the_argument_that_a_macro_pastes_is_not_called(asked: Asked) -> None:
    found = asked("""#define KEEP(id, made) auto id##_kept = (made)
int make(int);
int id(int);
void f() { KEEP(/*pasted*/id(1), /*whole*/make(1)); }
""")
    assert found == {"pasted": "?name", "whole": "2"}


def test_a_macro_defined_in_a_body_stands_for_the_function(asked: Asked) -> None:
    found = asked("""int total(int);
void f() {
  /*before*/total(2);
#define total(x) (x)
  /*macro*/total(2);
#undef total
  /*after*/total(2);
}
""")
    # The macro is no node.
    assert found == {"before": "1", "macro": "?unresolved", "after": "1"}


def test_a_friend_is_found_by_its_class_only(asked: Asked) -> None:
    found = asked({
        "expr.h": "#pragma once\nnamespace lang { struct Expr { friend bool same(const Expr& a, const Expr& b); }; }\n"
        "bool same(int a, int b);\n",
        "expr.cpp": '#include "expr.h"\nnamespace lang {\nbool same(const Expr& a, const Expr& b) { return true; }\n}\n',
        "main.cpp": '#include "expr.h"\nnamespace lang { void f(Expr e) { /*own*/same(e, e); /*other*/same(1, 1); } }\n',
    })  # fmt: skip
    assert found == {"own": "expr.cpp:3", "other": "expr.h:3"}


def test_a_suffix_calls_its_operator(asked: Asked) -> None:
    found = asked("""namespace text { struct Ref { }; }
constexpr text::Ref operator ""_ref(const char* s, unsigned long n);
int operator ""_kb(unsigned long long n);
void put(text::Ref ref);
void put(const char* s);
void put(int n);
void f() { /*text*/put("a"_ref); /*number*/put(4_kb); }
""")
    assert found == {"text": "4", "number": "6"}


def test_a_namespace_goes_before_a_type_in_it(asked: Asked) -> None:
    found = asked("""namespace app::vars { using vars = int; struct Table { void load(); }; Table* made(); }
namespace app { void f() { vars::/*made*/made()->/*load*/load(); } }
""")
    assert found == {"made": "1", "load": "1"}


def test_a_stream_is_no_text(asked: Asked) -> None:
    found = asked("""#include <sstream>
struct Item { void load(std::istream& in); void load(const std::string& in); };
void f(Item item) { std::istringstream in("a"); item./*stream*/load(in); item./*text*/load(in.str()); }
""")
    assert found == {"stream": "2", "text": "2"}


def test_what_the_template_decides_later_leaves_the_object(asked: Asked) -> None:
    found = asked("""struct Buffer {
  int& at(unsigned i);
  const int& at(unsigned i) const;
};
template <class T> void f(Buffer* one, const Buffer* two, const T* index) {
  one->/*plain*/at(index[0]); two->/*const*/at(index[0]);
}
""")
    assert found == {"plain": "2", "const": "3"}


def test_a_type_as_an_argument_of_a_macro_ends_nothing(asked: Asked) -> None:
    found = asked("""#define SAME(T, a, b) check<T>(a, b)
struct Row { int add(); };
void f(Row row) {
  // Twice.
  SAME(int, row./*first*/add(), 0);
  SAME(auto, row./*second*/add(), 0);
  row./*behind*/add();
}
""")
    assert found == {"first": "2", "second": "2", "behind": "2"}


def test_constructors_inherited_from_the_library_are_the_class(asked: Asked) -> None:
    found = asked("""#include <vector>
struct Names : std::vector<int> { using std::vector<int>::vector; };
void f() { Names names/*listed*/{1, 2}; g(/*made*/Names{1, 2}); }
""".replace("names/*listed*/{", "names{"))
    assert found == {"made": "2"}


def test_a_pure_virtual_function_has_not_the_body_of_another(asked: Asked) -> None:
    found = asked({
        "files.h": "#pragma once\n#include <system_error>\nstruct Here { int line; };\nstruct Files {\n"
        "  virtual int read(int path, std::error_code& ec) const = 0;\n  int read(int path, Here here) const;\n};\n",
        "files.cpp": '#include "files.h"\nint Files::read(int path, Here here) const { return 0; }\n',
        "main.cpp": '#include "files.h"\nvoid f(const Files& files) { std::error_code ec; files./*pure*/read(1, ec); '
        "files./*plain*/read(1, Here{1}); }\n",
    })  # fmt: skip
    assert found == {"pure": "files.h:5", "plain": "files.cpp:2"}


def test_a_condition_in_a_macro_may_leave_a_template_out(asked: Asked) -> None:
    found = asked("""struct Text { Text(const char* s); };
template <class S, ENABLE_IF(is_ready<S>::value)> void show(const S& s) { }
void show(Text s) { }
void f() { /*open*/show("a"); }
""")
    assert found == {"open": "?overload"}


def test_a_condition_on_a_less_special_template_leaves_the_other_one_ahead(asked: Asked) -> None:
    found = asked("""template <class T> struct Buffer { T* data; };
template <class T> void show(const Buffer<T>& b) { }
template <class T, ENABLE_IF(is_ready<T>::value)> void show(const T& t) { }
template <class T, std::enable_if_t<true, int> = 0> void put(T) { }
template <class T, std::enable_if_t<!true, int> = 0> void put(T) { }
void f(Buffer<int> b) { /*special*/show(b); /*plain*/put(1); }
""")
    assert found == {"special": "2", "plain": "4"}


def test_a_copy_in_a_variable_names_no_class(asked: Asked) -> None:
    found = asked("""struct Path { int depth = 0; };
struct Holder { Path mPath; void f() const { /*var*/Path path(mPath); g(/*made*/Path(mPath)); } };
""")
    assert found == {"var": "?no_symbol", "made": "1"}


def test_a_macro_declares_the_variables_in_its_text(asked: Asked) -> None:
    found = asked("""struct Env { int size(); };
struct Lock { void hold(); };
#define NEEDS_LOCK Lock lock;
#define GET_ENV            \\
  NEEDS_LOCK;              \\
  Env *env = find("a;b");  \\
  if (!env) { Env other; return 0; }
#define NAMED(T, name) T name; Env mine;
int f() { GET_ENV; NAMED(int, x); lock./*nested*/hold(); mine./*beside*/size(); other./*inner*/size();
  return env->/*named*/size(); }
int g() { return env->/*away*/size(); }
""")
    assert found == {"nested": "2", "beside": "1", "inner": "?receiver", "named": "1", "away": "?receiver"}


def test_a_class_is_not_made_in_two_steps(asked: Asked) -> None:
    found = asked("""#include <string>
#include <exception>
struct Failure : std::exception { Failure(const std::string& s); };
struct Other : Unknown { using Unknown::Unknown; };
struct Log { void add(const Failure& f) { } void add(const std::string& s) { }
  void put(const Other& o) { } void put(const std::string& s) { } };
void f(Log log) { log./*one*/add("text"); log./*open*/put("text"); }
""")
    assert found == {"one": "5", "open": "?overload"}


def test_a_deleted_function_is_never_the_one_called(asked: Asked) -> None:
    found = asked("""struct Maker {
  explicit Maker(int size) { }
  Maker(Maker&&) = delete;
  Maker(const Maker&) = delete;
};
void f(Unknown rows) { auto maker = /*made*/Maker{rows.front()}; }
""")
    assert found == {"made": "2"}


def test_the_name_of_an_rvalue_reference_is_a_name(asked: Asked) -> None:
    found = asked("""#include <utility>
struct Box {
  const int* get() const& { return 0; }
  int* get() & { return 0; }
};
struct Holder { Box&& held; void see() { held./*field*/get(); } };
void take(const Box& b) { }
void take(Box&& b) { }
void f(Box&& box) {
  box./*param*/get();
  std::move(box)./*moved*/get();
  auto look = [](Box&& one) { one./*inner*/get(); };
  /*named*/take(box);
  /*given*/take(std::move(box));
}
""")
    assert found == {
        "field": "4", "param": "4", "moved": "3", "inner": "4", "named": "7", "given": "8",
    }  # fmt: skip


@pytest.mark.parametrize("macro", ["", "#define EXPECT_CALL(mock, call) SET(mock, call)\n"])
def test_what_a_mock_expects_is_no_free_function(asked: Asked, macro: str) -> None:
    found = asked(macro + """struct Mock { MOCK_METHOD(int, send, (int)); };
int send(int number);
int make();
void f(Mock mock) {
  EXPECT_CALL(mock, /*expected*/send(/*argument*/make())).WillOnce(Return(1));
  ON_CALL(mock, /*set*/send(_));
  EXPECT_EQ(/*called*/send(1), 1);
}
""")
    first = 2 + bool(macro)
    assert found == {
        "expected": "?name", "argument": str(first + 1), "set": "?name", "called": str(first),
    }  # fmt: skip


def test_a_function_that_takes_something_else_does_not_call_itself(asked: Asked) -> None:
    found = asked("""struct Key { Text text() const; int size() const; };
size_t hash(const Key& key);
size_t hash(const Key& key) { return ::/*other*/hash(key./*text*/text()) + /*number*/hash(key.size()); }
size_t rest(const Key& key, int n) { return n ? /*itself*/rest(key, n - 1) : /*guessed*/hash(n); }
""")
    assert found == {"other": "?name", "text": "1", "number": "?name", "itself": "4", "guessed": "3"}


def test_a_plain_pointer_becomes_no_smart_pointer_and_no_function(asked: Asked) -> None:
    found = asked("""#include <functional>
#include <memory>
#include <string>
struct Panel { void tick(); };
struct Main : Panel {};
void push(Panel* one) {}
void push(const std::shared_ptr<Panel>& one) {}
void own(Panel* one) {}
void own(std::unique_ptr<Panel> one) {}
void run(Panel* one) {}
void run(std::function<void()> one) {}
void show(const Panel& one) {}
void show(std::shared_ptr<Panel> one) {}
void name(const std::string& one) {}
void name(std::shared_ptr<Panel> one) {}
void call(int one) {}
void call(std::function<void()> one) {}
void act() {}
void f(Main* main, std::shared_ptr<Main> held, std::unique_ptr<Main> owned, void (*code)()) {
  /*new*/push(new Main()); /*held*/push(held); /*moved*/push(std::move(owned));
  /*raw*/own(main); /*made*/own(std::make_unique<Main>());
  /*object*/run(main); /*code*/call(code); /*named*/call(act);
  /*value*/show(Main()); /*text*/name("a"); /*shared*/name(held);
}
""")
    assert found == {
        "new": "6", "held": "7", "moved": "7", "raw": "8", "made": "9", "object": "10",
        "code": "17", "named": "17", "value": "12", "text": "14", "shared": "15",
    }  # fmt: skip


def test_a_pointer_to_a_method_is_a_parameter(asked: Asked) -> None:
    found = asked("""#include <functional>
#include <string>
struct Panel {
  void close() {}
  template <class T> static void ask(T* on, void (T::*then)(), std::string text, int width = 0) {}
  static void ask(std::function<void()> then, std::string text, int button, int width = 0) {}
  void go(std::string text) { /*method*/ask(this, &Panel::close, text); /*function*/ask([] {}, text, 1); }
};
""")
    assert found == {"method": "5", "function": "6"}


def test_a_macro_from_elsewhere_keeps_the_calls_in_code_without_a_name(asked: Asked) -> None:
    found = asked("""int one(int number);
TEST_CASE("a", "[b]") { CHECK( /*case*/one(2) ); SECTION("c") { CHECK(/*section*/one(2)); } }
int kept = ASSERT(/*value*/one(1));
""")
    assert found == {"case": "1", "section": "1", "value": "1"}


def test_a_reference_to_a_name_goes_before_one_to_any_value(asked: Asked) -> None:
    found = asked("""template <class T> const T& fixed(T& t) { return t; }
template <class T> const T fixed(T&& t) { return t; }
template <class T> void fixed(const T&&) = delete;
template <class T> void none() { }
template <class T, class U> void none() { }
struct Rows { Unseen rows; int count; void see(); };
void Rows::see() {
  int own = 1;
  /*field*/fixed(count); /*own*/fixed(own); /*library*/fixed(rows); /*value*/fixed(3);
  /*unknown*/fixed(unknown()); /*nothing*/none();
}
""")
    assert found == {"field": "1", "own": "1", "library": "1", "value": "2", "unknown": "?overload", "nothing": "?overload"}

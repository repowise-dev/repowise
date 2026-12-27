"""C++ calls answered from types: each case writes the calls it asks about as
``/*n*/name(...)`` and says which declaration each one runs."""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from pathlib import Path

import pytest

from repowise.core.ingestion import ASTParser, FileTraverser, GraphBuilder
from repowise.core.ingestion.call_resolver import CallResolver

_MARK = re.compile(r"/\*(\w+)\*/")

Files = dict[str, str]
Asked = Callable[[Files | str], dict[str, str]]


@pytest.fixture
def asked(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Asked:
    """The line of what each marked call runs, with the file in front where it is not
    main.cpp. Read from a whole build, which knows the includes."""
    made: list[CallResolver] = []
    init = CallResolver.__init__

    def keep(self: CallResolver, *args: object, **named: object) -> None:
        init(self, *args, **named)  # type: ignore[arg-type]
        made.append(self)

    monkeypatch.setattr(CallResolver, "__init__", keep)

    def ask(files: Files | str) -> dict[str, str]:
        files = {"main.cpp": files} if isinstance(files, str) else files
        for path, text in files.items():
            target = tmp_path / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text, encoding="utf-8", newline="\n")
        builder, parser, places = GraphBuilder(tmp_path), ASTParser(), {}
        for info in FileTraverser(tmp_path).traverse():
            parsed = parser.parse_file(info, Path(info.abs_path).read_bytes())
            in_front = "" if info.path == "main.cpp" else f"{info.path}:"
            places |= {s.id: f"{in_front}{s.start_line}" for s in parsed.symbols}
            builder.add_file(parsed)
        builder.build()
        engine = made[-1]._cpp_engine()
        found: dict[str, str] = {}
        for path, text in files.items():
            for mark in _MARK.finditer(text):
                answer = engine.answers(path)[len(text[: mark.end()].encode())]
                assert answer.unknown != "error", "a rule raised: see type_engine_body_failed"
                unknown = f"?{answer.unknown}" if answer.unknown else "outside"
                found[mark[1]] = " ".join(places[s] for s in answer.symbols) or unknown
        return found

    return ask


def test_a_member_is_answered_with_its_body_outside_the_class(asked: Asked) -> None:
    found = asked({
        "job.h": """#pragma once
class Job {
 public:
  Job(int size);
  Job& on();
  int run() const;
  int run(int times);
};
""",
        "job.cpp": """#include "job.h"
Job::Job(int size) {}
Job& Job::on() { return *this; }
int Job::run() const { return 1; }
int Job::run(int times) { return times; }
""",
        "main.cpp": """#include "job.h"
int main() {
  Job job(3);
  Job* p = new /*made*/Job(4);
  return job./*on*/on()./*run*/run(2) + p->/*none*/run();
}
""",
    })  # fmt: skip
    assert found == {"made": "job.cpp:2", "on": "job.cpp:3", "run": "job.cpp:5", "none": "job.cpp:4"}


def test_types_go_through_auto_aliases_fields_and_results(asked: Asked) -> None:
    found = asked("""struct Leaf { int go(); };
struct Decoy { int go(); };
struct Node { Leaf leaf; Leaf* far; Leaf& near(); };
using Tree = Node;
typedef Tree* Handle;
Handle grow();
void f(const Tree& given) {
  auto at = grow();
  at->leaf./*field*/go();
  at->/*near*/near()./*result*/go();
  given.far->/*far*/go();
  auto& bound = (*at).leaf;
  bound./*bound*/go();
  Leaf many[3];
  for (auto& one : many) one./*loop*/go();
}
""")
    assert found == {"field": "1", "near": "3", "result": "1", "far": "1", "bound": "1", "loop": "1"}


def test_an_overload_is_chosen_by_the_arguments(asked: Asked) -> None:
    found = asked("""struct A {};
struct B : A {};
struct Text { Text(const char* s); };
void put(int n);
void put(double n);
void put(const A& a);
void put(A&& a);
void put(const char* s);
template <class T> void put(T* p);
void take(Text t);
void take(int a, int b = 2);
void f(int n, float x, B b, A* p) {
  /*n*/put(n); /*x*/put(x); /*c*/put('c');
  /*lvalue*/put(b); /*moved*/put(A());
  /*text*/put("s"); /*pointer*/put(p);
  /*converted*/take("s"); /*filled*/take(1);
}
""")
    assert found == {
        "n": "4", "x": "5", "c": "4", "lvalue": "6", "moved": "7",
        "text": "8", "pointer": "9", "converted": "10", "filled": "11",
    }  # fmt: skip


def test_an_argument_nobody_knows_decides_nothing(asked: Asked) -> None:
    found = asked("""void put(int n);
void put(double n);
void one(int n);
void f() {
  /*open*/put(unknown());
  /*only*/one(unknown());
}
""")
    assert found == {"open": "?overload", "only": "3"}


def test_a_constructor_is_chosen_by_the_arguments(asked: Asked) -> None:
    found = asked("""struct Size { int w; };
struct Box {
  Box();
  Box(int side);
  Box(const Size& size);
  explicit Box(const char* name) : /*other*/Box(1) {}
};
struct Crate : Box {
  Crate(Size s) : /*base*/Box(s) {}
};
void f(Size s) {
  /*none*/Box();
  /*side*/Box(2);
  /*size*/Box(s);
  /*name*/Box{"n"};
}
""")
    assert found == {"other": "4", "base": "5", "none": "3", "side": "4", "size": "5", "name": "6"}


def test_a_name_of_the_class_or_its_base_comes_before_a_free_one(asked: Asked) -> None:
    found = asked("""int size();
int only();
struct Base { int size(); int base(); };
struct Mid : Base {};
struct Top : Mid {
  int own();
  int all() { return /*own*/own() + /*inherited*/size() + this->/*this*/base() + /*free*/only() + ::/*root*/size(); }
  int written() { return Base::/*named*/size(); }
};
""")
    assert found == {"own": "6", "inherited": "3", "this": "3", "free": "2", "root": "1", "named": "3"}


def test_a_base_that_a_macro_writes_leaves_a_missing_name_open(asked: Asked) -> None:
    found = asked("""int size();
struct Top : UNKNOWN_BASE {
  int own();
  int all() { return /*own*/own(); }
  int other(Top t) { return t./*missing*/size(); }
};
""")
    assert found == {"own": "3", "missing": "?receiver"}


def test_a_namespace_is_searched_inside_out_and_by_the_arguments(asked: Asked) -> None:
    found = asked({
        "log.h": "#pragma once\nvoid log(int n);\n",
        "a.h": "#pragma once\nnamespace a {\nstruct Item {};\nvoid log(int n);\nvoid show(Item i);\n}\n",
        "c.h": "#pragma once\nnamespace c { void log(int n); }\n",
        "main.cpp": """#include "log.h"
#include "a.h"
#include "c.h"
namespace a::b {
void f() { /*around*/log(1); ::/*root*/log(1); }
void deep();
}
namespace short_name = a::b;
void f(a::Item i) {
  /*argument*/show(i);
  c::/*written*/log(1);
  short_name::/*alias*/deep();
  using a::log;
  /*brought*/log(2);
}
""",
    })  # fmt: skip
    assert found == {
        "around": "a.h:4", "root": "log.h:2", "argument": "a.h:5",
        "written": "c.h:2", "alias": "6", "brought": "a.h:4",
    }  # fmt: skip


def test_two_files_may_each_have_a_hidden_function(asked: Asked) -> None:
    found = asked({
        "other.cpp": "namespace { int help() { return 2; } }\nint o() { return /*other*/help(); }\n",
        "main.cpp": "namespace { int help() { return 1; } }\nint m() { return /*mine*/help(); }\n",
    })  # fmt: skip
    assert found == {"other": "other.cpp:1", "mine": "1"}


def test_a_class_of_the_same_name_is_the_one_the_includes_lead_to(asked: Asked) -> None:
    found = asked({
        "one/writer.h": "#pragma once\nstruct Writer { void put(); };\n",
        "two/writer.h": "#pragma once\nstruct Writer { void put(); };\n",
        "main.cpp": '#include "two/writer.h"\nvoid f(Writer w) { w./*put*/put(); }\n',
    })  # fmt: skip
    assert found == {"put": "two/writer.h:2"}


def test_a_template_fills_in_what_its_arguments_say(asked: Asked) -> None:
    found = asked("""struct Leaf { void go(); };
template <class T> struct List {
  using value_type = T;
  T& front();
  T* data;
  T* operator->();
};
template <class T> struct Sorted : List<T> { typename List<T>::value_type& top(); };
template <class T> T& same(T& t);
template <class T> T made();
void f(List<Leaf>& list, Sorted<Leaf> sorted, Leaf leaf) {
  list./*front*/front()./*element*/go();
  list->/*arrow*/go();
  sorted./*inherited*/front()./*through*/go();
  sorted.top()./*member*/go();
  same(leaf)./*deduced*/go();
  made<Leaf>()./*written*/go();
}
""")
    assert found == {
        "front": "4", "element": "1", "arrow": "1", "inherited": "4",
        "through": "1", "member": "1", "deduced": "1", "written": "1",
    }  # fmt: skip


def test_a_value_of_a_template_parameter_stays_open(asked: Asked) -> None:
    found = asked("""struct Leaf { void go(); };
template <class T> void f(T t) { t./*open*/go(); }
template <class T> struct Holder {
  T held;
  void all() { held./*field*/go(); this->/*own*/rest(); }
  void rest();
};
""")
    assert found == {"open": "?receiver", "field": "?receiver", "own": "6"}


def test_a_base_that_is_given_the_class_itself(asked: Asked) -> None:
    found = asked("""template <class D> struct Shape {
  D& self();
  void draw();
};
struct Round : Shape<Round> { void spin(); };
void f(Round r) {
  r./*inherited*/draw();
  r./*self*/self()./*derived*/spin();
}
""")
    assert found == {"inherited": "3", "self": "2", "derived": "5"}


def test_a_specialisation_is_the_class_its_arguments_name(asked: Asked) -> None:
    found = asked("""template <class T> struct Trait { int plain(); };
template <> struct Trait<int> { int whole(); };
template <class T> struct Trait<T*> { int pointer(); };
void f(Trait<int> a, Trait<int*> b, Trait<char> c) {
  a./*whole*/whole();
  b./*pointer*/pointer();
  c./*plain*/plain();
  a./*missing*/plain();
}
""")
    assert found == {"whole": "2", "pointer": "3", "plain": "1", "missing": "?name"}


def test_a_smart_pointer_leads_to_what_it_holds(asked: Asked) -> None:
    found = asked("""#include <memory>
#include <vector>
struct Leaf { void go(); };
void f(std::unique_ptr<Leaf> one, std::vector<std::shared_ptr<Leaf>>& many) {
  one->/*unique*/go();
  one.get()->/*got*/go();
  many[0]->/*item*/go();
  for (const auto& leaf : many) leaf->/*loop*/go();
  std::make_shared<Leaf>()->/*made*/go();
}
""")
    assert found == dict.fromkeys(("unique", "got", "item", "loop", "made"), "3")


def test_a_macro_answers_before_any_scope(asked: Asked) -> None:
    found = asked({
        "check.h": "#pragma once\n#define CHECK(x) do { x; } while (0)\n#define SHOUT(x) x\n",
        "main.cpp": """#include "check.h"
struct Job {
  int run();
  void all() { /*macro*/CHECK(/*inside*/run()); }
};
""",
    })  # fmt: skip
    assert found == {"macro": "check.h:2", "inside": "3"}


def test_a_macro_that_writes_another_name_leaves_its_argument_open(asked: Asked) -> None:
    found = asked("""#define SYSTEM(call) ::call
struct File {
  int close();
  int end() { return SYSTEM(/*renamed*/close(1)); }
};
""")
    assert found == {"renamed": "?name"}


def test_a_type_that_each_arm_says_otherwise_decides_no_overload(asked: Asked) -> None:
    found = asked("""struct Wide { int x(); };
struct Slim { int x(); };
#ifdef WIDE
using Real = Wide;
#else
using Real = Slim;
#endif
void put(Wide w);
void put(Slim s);
void one(Real r);
void f(Real r) {
  /*open*/put(r);
  /*same*/one(r);
  r./*member*/x();
}
""")
    assert found == {"open": "?overload", "same": "10", "member": "?receiver"}


def test_a_macro_in_front_of_a_type_is_not_the_type(asked: Asked) -> None:
    found = asked("""struct Text { int size(); };
struct Keys {
  [[nodiscard]] KEYS_API Text name(int key);
};
static KEYS_PURE Text
label(int key) { return Text(); }
void f(Keys keys) {
  keys.name(1)./*exported*/size();
  label(2)./*pure*/size();
}
""")
    assert found == {"exported": "1", "pure": "1"}


def test_a_lambda_and_a_local_class_are_read(asked: Asked) -> None:
    found = asked("""struct Leaf { void go(); };
void f(Leaf leaf) {
  struct Local { Leaf held; void all() { held./*inner*/go(); } };
  auto run = [&leaf](Leaf* other) { leaf./*captured*/go(); other->/*given*/go(); return leaf; };
  run(&leaf)./*returned*/go();
  Local local;
  local.held./*local*/go();
}
""")
    assert found == dict.fromkeys(("inner", "captured", "given", "returned", "local"), "1")


def test_a_header_counts_on_what_is_included_before_it(asked: Asked) -> None:
    found = asked({
        "base.h": "#pragma once\n#define ALWAYS(x) x\ninline int help() { return 1; }\n",
        "late.h": "inline int late() { return /*macro*/ALWAYS(1) + /*free*/help(); }\n",
        "main.cpp": '#include "base.h"\n#include "late.h"\n',
    })  # fmt: skip
    assert found == {"macro": "base.h:2", "free": "base.h:3"}


def test_a_prototype_with_two_bodies_stays_open(asked: Asked) -> None:
    found = asked({
        "nap.h": "#pragma once\nvoid nap(int ms);\n",
        "unix/nap.cpp": '#include "../nap.h"\nvoid nap(int ms) {}\n',
        "windows/nap.cpp": '#include "../nap.h"\nvoid nap(int ms) {}\n',
        "main.cpp": '#include "nap.h"\nvoid f() { /*open*/nap(1); }\n',
    })  # fmt: skip
    assert found == {"open": "?unresolved"}


def test_a_type_in_a_body_sees_the_class_of_the_function(asked: Asked) -> None:
    found = asked("""class Shape {
 public:
  struct Walker { void step(); int left; };
  void inside() {
    struct Local : Walker { void go() { /*a*/step(); /*b*/count(); } };
    Local x;
    x./*c*/step();
  }
  void outside();
  static int count();
};
class Box : public Shape { void both(); };
void Box::both() {
  struct Local : Walker { void go() { /*d*/step(); /*e*/count(); } };
  Local x;
  x./*f*/go();
}
void step();
""")
    assert found == {"a": "3", "b": "10", "c": "3", "d": "3", "e": "10", "f": "14"}


@pytest.mark.parametrize(
    ("flags", "answer"),
    [([], "real.h:7"), (["-DPRECISE"], "real.h:3"), (None, "?receiver")],
    ids=["without", "with", "no-database"],
)
def test_the_build_says_which_arm_names_a_type(
    asked: Asked, flags: list[str] | None, answer: str
) -> None:
    files = {
        "real.h": """#pragma once
struct Precise {
  float size() const { return 1; }
  static Precise zero();
};
struct Plain {
  float size() const { return 1; }
};
#ifdef PRECISE
using Real = Precise;
#else
using Real = Plain;
#endif
""",
        "main.cpp": """#include "real.h"
float ask(Real value) { return value./*a*/size(); }
""",
    }
    if flags is not None:
        entry = {"directory": ".", "arguments": ["c++", *flags, "-c", "main.cpp"], "file": "main.cpp"}
        files["compile_commands.json"] = json.dumps([entry])
    assert asked(files) == {"a": answer}


def test_a_name_alone_leads_into_no_other_program(asked: Asked) -> None:
    other = """int close(int file) { return 0; }
class Session { public: Session(); void open(); };
Session::Session() {}
void Session::open() {}
namespace net { void go(int to) {} }
#define CHECK_IT(x) x
"""
    calls = """void run() {
  /*close*/close(1);
  /*made*/Session();
  Session s;
  s./*open*/open();
  net::/*go*/go(1);
  /*macro*/CHECK_IT(1);
}
"""
    found = asked({"vendor/other.cpp": other, "main.cpp": "#include <sdk.h>\n" + calls})
    assert found == {
        "close": "?name", "made": "?name", "open": "?receiver", "go": "?receiver", "macro": "?name",
    }  # fmt: skip


def test_each_program_keeps_to_its_own_files_in_any_order(tmp_path: Path) -> None:
    core = """#pragma once
template <class T> struct Traits;
class Core { public: Core(int size); void run(); };
namespace util { void help(int times); }
"""
    body = """#include "core.h"
Core::Core(int size) {}
void Core::run() { util::help(1); }
namespace util { void help(int times) {} }
"""
    traits = '#pragma once\n#include "core.h"\ntemplate <> struct Traits<int> { void go() {} };\n'
    use = """#include "traits.h"
void use(Traits<int> traits) {
  Core core(1);
  core.run();
  util::help(2);
  traits.go();
}
"""
    files = {"core.h": core, "core.cpp": body, "traits.h": traits, "use.cpp": use}
    for program in ("one", "two"):
        (tmp_path / program).mkdir()
        (tmp_path / program / "CMakeLists.txt").write_text("add_library(core core.cpp use.cpp)\n")
        for path, text in files.items():
            (tmp_path / program / path).write_text(text)
    built = []
    for step in (1, -1):
        builder, parser = GraphBuilder(tmp_path), ASTParser()
        for info in list(FileTraverser(tmp_path).traverse())[::step]:
            builder.add_file(parser.parse_file(info, Path(info.abs_path).read_bytes()))
        graph = builder.build()
        built.append({(a, b) for a, b, d in graph.edges(data=True) if d.get("edge_type") == "calls"})
    assert built[0] == built[1]
    used = {b for a, b in built[0] if a == "two/use.cpp::use"}
    assert len(used) == 4 and all(b.startswith("two/") for b in used)


def test_an_operator_gives_what_the_repo_says(asked: Asked) -> None:
    found = asked("""struct Span { void show(); };
struct Time { void show(); Time& operator+=(Span by); };
struct Match { void show(); };
Span operator-(Time a, Time b);
Match operator==(Time a, Time b);
struct Held { Match operator!(); Match* operator&(); Span operator+=(int by); };
void take(Match m) {}
void take(bool b) {}
template <class T> void any(T t, Time at) {
  (t - at)./*open*/show();
}
void run(Time a, Time b, Held held) {
  (a - b)./*span*/show();
  /*equal*/take(a == b);
  /*other*/take(a != b);
  /*unknown*/take(nobody == 3);
  (!held)./*not*/show();
  (&held)->/*address*/show();
  (held += 1)./*add*/show();
  (a += a - b)./*same*/show();
}
""")
    assert found == {
        "open": "?receiver", "span": "1", "equal": "7", "other": "8", "unknown": "?overload",
        "not": "3", "address": "3", "add": "1", "same": "2",
    }  # fmt: skip


def test_what_a_base_past_the_limit_has_is_not_taken_for_missing(asked: Asked) -> None:
    bases = "".join(f"struct B{i + 1} : B{i} {{}};\n" for i in range(90))
    found = asked(f"struct B0 {{ void far(); }};\n{bases}void run(B90 d) {{ d./*far*/far(); }}\n")
    assert found == {"far": "?receiver"}


def test_a_header_counts_on_the_header_beside_it(asked: Asked) -> None:
    # The unit includes both through a file that only the build makes.
    found = asked({
        "lib/macros.h": "#define ALWAYS_INLINE(x) x\n",
        "lib/bits.h": "inline int low(int a) { return /*beside*/ALWAYS_INLINE(a); }\n",
        "other/far.h": "inline int far(int a) { return /*away*/ALWAYS_INLINE(a); }\n",
        "lib/use.cpp": '#include "made_by_the_build.h"\n#include "bits.h"\nint u() { return low(1); }\n',
    })  # fmt: skip
    assert found == {"beside": "lib/macros.h:1", "away": "?name"}


def test_a_class_that_a_class_declares_and_another_place_defines(asked: Asked) -> None:
    found = asked("""class Store {
  struct State;
  void run();
};
struct Store::State { State(int size); void go(); };
void Store::run() {
  State* made = new /*new*/State(1);
  made->/*go*/go();
}
""")
    assert found == {"new": "5", "go": "5"}


def test_a_library_that_the_repo_does_not_hold_is_known_by_what_is_written(asked: Asked) -> None:
    found = asked("""#include <QList>
class Entry { public: void save(); QList<Entry*> parts(); };
class Base { public: QSharedPointer<Entry> entry(); };
void put(QString text);
void put(QDate day);
void t(Base* base, QString text, QDate day, QMap<QString, Entry*> all) {
  base->entry()->/*arrow*/save();
  for (auto* one : base->entry()->parts()) one->/*loop*/save();
  base->entry()->parts().first()->/*first*/save();
  base->entry()->parts()[0]->/*item*/save();
  all.value(text)->/*value*/save();
  auto made = QSharedPointer<Entry>::create();
  made->/*made*/save();
  made.data()->/*data*/save();
  /*same*/put(text);
  /*other*/put(day);
  /*open*/put(text.left(1));
}
""")
    assert found.pop("same") == "4"
    assert found.pop("other") == "5"
    assert found.pop("open") == "?overload"
    assert set(found.values()) == {"2"}


def test_a_name_from_elsewhere_may_be_another_ones_alias(asked: Asked) -> None:
    found = asked("""void take(int n);
void take(const char* s);
class Mine {};
void own(Mine m);
void own(guint n);
void t(guint a, gchar* b) {
  /*number*/take(a);
  /*text*/take(b);
  /*mine*/own(a);
  a./*member*/go();
}
""")
    assert found == {"number": "?overload", "text": "2", "mine": "5", "member": "?receiver"}


def test_two_programs_with_a_class_of_one_name(asked: Asked) -> None:
    def program(name: str) -> dict[str, str]:
        return {
            f"{name}/session.h": "#pragma once\nclass Session { public: void open(); };\n",
            f"{name}/app.h": f"#pragma once\nclass Session;\nclass {name}App {{ void run(); Session* held_; }};\n",
            f"{name}/app.cpp": f"""#include "app.h"
#include "session.h"
void {name}App::run() {{ held_->/*{name}*/open(); }}
""",
        }

    found = asked(program("gtk") | program("qt"))
    assert found == {"gtk": "gtk/session.h:2", "qt": "qt/session.h:2"}


def test_a_written_argument_is_a_type_or_a_value(asked: Asked) -> None:
    found = asked("""struct Any {
  template <class T> T* get(int at);
  template <int I> int* get(long at);
};
constexpr int First = 0;
struct Text {};
void t(Any a) {
  a./*type*/get<Text>(1);
  a./*value*/get<First>(1);
}
""")
    assert found == {"type": "2", "value": "3"}


def test_text_with_a_suffix_of_the_library(asked: Asked) -> None:
    found = asked("""#include <string_view>
void put(std::string_view text);
void put(bool on);
using namespace std::literals;
void t() { /*view*/put("a"sv); /*plain*/put("a"); /*mine*/put("a"_x); }
""")
    # A pointer becomes a bool before it becomes a class.
    assert found == {"view": "2", "plain": "3", "mine": "?overload"}


def test_a_const_rvalue_takes_no_name(asked: Asked) -> None:
    found = asked("""template <class T> const T& fixed(T& t);
template <class T> void fixed(const T&&) = delete;
void t(int a) { /*name*/fixed(a); }
""")
    assert found == {"name": "1"}


def test_a_function_that_is_only_named(asked: Asked) -> None:
    found = asked("""int first(int x) { return x; }
int second(int x) { return x; }
class Widget {};
int (*table[])(int) = { /*table*/first };
struct Row { const char* name; int (*run)(int); };
Row rows[] = { { "b", /*row*/second } };
REGISTER_TYPE(/*macro*/Widget);
struct Hooks { int (*run)(int); };
int itself(Hooks* h) { h->run = /*itself*/itself; h->run = /*field*/first; return 0; }
""")
    assert found == {"table": "1", "row": "2", "macro": "3", "itself": "?name", "field": "1"}


def test_a_parameter_that_defaults_to_braces(asked: Asked) -> None:
    # The grammar takes these declarations for variables with arguments.
    found = asked("""struct V {};
void run(int s, V&& v = {});
void run(int s, const char* text, V&& v = {}, int n = 3);
bool one(V* v = {});
void run(int s, V&& v) {}
bool one(V* v) { return true; }
void t() {
  /*text*/run(1, "a");
  /*value*/run(1, V{});
  /*bare*/run(1);
  /*none*/one();
}
int three = 3;
V real(three), other({}, {});
""")
    assert found == {"text": "3", "value": "5", "bare": "5", "none": "6"}


def test_a_macro_in_front_of_a_type_of_a_library(asked: Asked) -> None:
    found = asked("""#include <vector>
#define FAST constexpr
[[nodiscard]] FAST std::vector<int> spans(std::vector<int> const& b) { return {}; }
void t(std::vector<int> b) { /*made*/spans(b); }
""")
    assert found == {"made": "3"}


def test_a_body_whose_braces_the_preprocessor_splits(asked: Asked) -> None:
    after = "".join(f"int more{i}(int a, int b) {{ return more{i}(b, a); }}\n" for i in range(8))
    found = asked("""class Page { void choose(Page* other); int filter(); };
class Else { int filter(); };
int Page::filter() { return 0; }
void Page::choose(Page* other)
{
#ifndef MAC
    if (field(1)) {
        open(/*first*/filter());
    } else {
#endif
        open(/*second*/filter());
        other->/*parameter*/filter();
#ifndef MAC
    }
#endif
    /*after*/filter();
}
""" + after)
    assert found == {"first": "3", "second": "3", "parameter": "3", "after": "3"}

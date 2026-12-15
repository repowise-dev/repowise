"""A C++ constructor is chosen from a same-arity set by what its arguments are.

The arguments a math-library construction passes are mostly other
constructions, array elements and call results, and its parameters are spelled
through aliases (``using Vec3Arg = const Vec3;``). None of those was read, so
``Mat44(Vec4(..), Vec4(..), Vec4(..), Vec4(..))`` tied with the constructor
taking a ``Vec3`` last and drew no edge, and ``Vec3(v)`` with ``v`` a ``Vec3``
bound a converting constructor instead of the implicit copy.
"""

from __future__ import annotations

from pathlib import Path

from repowise.core.ingestion import ASTParser, FileTraverser, GraphBuilder

_MATH = """#pragma once
class Vec4;
class Float3 { public: float x, y, z; };
class Vec3 {
public:
    Vec3(float x, float y, float z);
    explicit Vec3(const Float3 &f);
    explicit Vec3(Vec4Arg v);
    Vec3 Reciprocal() const;
    static Vec3 sZero();
};
class Vec4 {
public:
    Vec4(float x, float y, float z, float w);
    Vec4(Vec3Arg v, float w);
};
using Vec3Arg = const Vec3;
using Vec4Arg = const Vec4;
class Mat44 {
public:
    Mat44(Vec4Arg c1, Vec4Arg c2, Vec4Arg c3, Vec4Arg c4);
    Mat44(Vec4Arg c1, Vec4Arg c2, Vec4Arg c3, Vec3Arg c4);
    static Mat44 sScale(float s) { return Mat44(); }
    static Mat44 sScale(Vec3Arg s) { return Mat44(); }
    Vec3 Axis() const { return Vec3(mCol[0]); }
    Vec4 mCol[4];
};
"""


def _edges(root: Path, files: dict[str, str]) -> set[tuple[str, str]]:
    for name, text in files.items():
        (root / name).write_text(text)
    traverser, parser, builder = FileTraverser(root), ASTParser(), GraphBuilder(repo_path=root)
    for fi in traverser.traverse():
        builder.add_file(parser.parse_file(fi, Path(fi.abs_path).read_bytes()))
    graph = builder.build()
    return {(s, t) for s, t, d in graph.edges(data=True) if d.get("edge_type") == "calls"}


def _callees(root: Path, body: str) -> set[str]:
    run = f'#include "math.h"\n{body}\n'
    edges = _edges(root, {"math.h": _MATH, "run.cc": run})
    return {t.split("::", 1)[1] for s, t in edges if s.startswith("run.cc::")}


def test_constructions_as_arguments_pick_the_constructor(tmp_path: Path) -> None:
    callees = _callees(
        tmp_path,
        "Mat44 Run() { return Mat44(Vec4(1, 0, 0, 0), Vec4(0, 1, 0, 0), "
        "Vec4(0, 0, 1, 0), Vec4(0, 0, 0, 1)); }",
    )
    assert "Mat44::Mat44#4(Vec4Arg,Vec4Arg,Vec4Arg,Vec4Arg)" in callees
    assert "Mat44::Mat44#4(Vec4Arg,Vec4Arg,Vec4Arg,Vec3Arg)" not in callees


def test_an_array_element_picks_the_constructor(tmp_path: Path) -> None:
    edges = _edges(tmp_path, {"math.h": _MATH})
    callees = {t.split("::", 1)[1] for s, t in edges if s == "math.h::Mat44::Axis"}
    assert callees == {"Vec3::Vec3#1(Vec4Arg)"}


def test_a_call_result_picks_the_overload(tmp_path: Path) -> None:
    callees = _callees(tmp_path, "Mat44 Run(Vec3 d) { return Mat44::sScale(d.Reciprocal()); }")
    assert "Mat44::sScale#1(Vec3Arg)" in callees
    assert "Mat44::sScale#1(float)" not in callees


def test_a_copy_of_the_class_names_the_class(tmp_path: Path) -> None:
    callees = _callees(tmp_path, "Vec3 Run(Vec3 v) { return Vec3(v); }")
    assert callees == {"Vec3"}


def test_a_static_call_result_copied_names_the_class(tmp_path: Path) -> None:
    callees = _callees(tmp_path, "Vec3 Run() { return Vec3(Vec3::sZero()); }")
    assert "Vec3" in callees
    assert not {c for c in callees if c.startswith("Vec3::Vec3")}


def test_a_declared_copy_constructor_is_chosen_over_the_class(tmp_path: Path) -> None:
    files = {
        "p.h": "#pragma once\nclass P {\npublic:\n    P(int a);\n    P(const P &o);\n};\n",
        "run.cc": '#include "p.h"\nP Run(P p) { return P(p); }\n',
    }
    edges = _edges(tmp_path, files)
    assert {t.split("::", 1)[1] for s, t in edges if s == "run.cc::Run"} == {"P::P#1(P&)"}


def test_an_unread_argument_draws_no_constructor_edge(tmp_path: Path) -> None:
    callees = _callees(tmp_path, "Vec3 Run(int i) { return Vec3(Lookup(i)); }")
    assert not {c for c in callees if c.startswith("Vec3")}


def test_a_returned_pointer_is_no_copy_of_the_class(tmp_path: Path) -> None:
    files = {
        "node.h": (
            "#pragma once\nstruct Node {\n    Node(Node* parent);\n"
            "    Node* Parent() { return this; }\n};\n"
        ),
        "run.cc": '#include "node.h"\nvoid Run(Node* p) { Node n(p->Parent()); }\n',
    }
    edges = _edges(tmp_path, files)
    assert "node.h::Node" not in {t for s, t in edges if s == "run.cc::Run"}


def test_an_alias_written_after_const_is_read(tmp_path: Path) -> None:
    files = {
        "v.h": (
            "#pragma once\nclass V {};\nclass W {};\nusing VArg = V;\n"
            "void Take(const W &w);\nvoid Take(const VArg &v);\n"
        ),
        "run.cc": '#include "v.h"\nvoid Run(V v) { Take(v); }\n',
    }
    edges = _edges(tmp_path, files)
    assert {t.split("::", 1)[1] for s, t in edges if s == "run.cc::Run"} == {"Take#1(VArg&)"}


def _run_callees(root: Path, header: str, run: str, caller: str = "run.cc::Run") -> set[str]:
    edges = _edges(root, {"h.h": "#pragma once\n" + header, "run.cc": '#include "h.h"\n' + run})
    return {t.split("::", 1)[1] for s, t in edges if s == caller}


_F_SET = (
    "struct X {};\nstruct Good {};\nstruct Bad {};\n"
    "void F(X a, X b, Bad c, X d);\nvoid F(X a, X b, Good c, X d);\n"
)


def test_a_comment_in_the_argument_list_is_no_argument(tmp_path: Path) -> None:
    callees = _run_callees(
        tmp_path, _F_SET, "void Run() { F(X(), /* , Good(), ) */ X(), Bad(), X()); }"
    )
    assert "F#4(X,X,Good,X)" not in callees


def test_a_returned_reference_is_not_read_as_a_temporary(tmp_path: Path) -> None:
    header = (
        "struct A {};\nstruct B { B(const A& a); };\nA& Make();\nvoid F(B b);\nvoid F(A&& a);\n"
    )
    callees = _run_callees(tmp_path, header, "void Run() { F(Make()); }")
    assert "F#1(A&&)" not in callees


def test_a_member_is_found_before_a_free_function(tmp_path: Path) -> None:
    header = (
        "struct A {};\nstruct B {};\nA make() { return A(); }\n"
        "void F(A a);\nvoid F(B b);\n"
        "struct S { B make() { return B(); } void Run() { F(make()); } };\n"
    )
    edges = _edges(tmp_path, {"h.h": "#pragma once\n" + header})
    callees = {t.split("::", 1)[1] for s, t in edges if s == "h.h::S::Run"}
    assert "F#1(A)" not in callees


def test_a_callable_named_like_a_class_is_no_construction(tmp_path: Path) -> None:
    header = (
        "struct A {};\nstruct B {};\nstruct Fn { B operator()() const; };\n"
        "void F(B b);\nvoid F(A a);\n"
    )
    callees = _run_callees(tmp_path, header, "void Run(Fn A) { F(A()); }")
    assert "F#1(A)" not in callees


def test_a_template_parameter_is_not_the_alias_it_shadows(tmp_path: Path) -> None:
    header = "using T = int;\nvoid F(int a);\ntemplate <class T> void F(T a) {}\n"
    callees = _run_callees(tmp_path, header, "void Run() { F(1.5); }")
    assert callees != {"F#1(int)"}

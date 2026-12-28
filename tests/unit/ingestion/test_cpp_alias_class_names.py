"""A C++ alias of a repository class is read wherever the class name would be.

A receiver typed through a ``using``/``typedef`` lands on the class the alias
names even when the alias or the class sits outside the caller's includes, and
a class of the same name in an unrelated namespace does not block it.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from repowise.core.ingestion import ASTParser, FileTraverser, GraphBuilder


def _build(repo: Path):
    traverser = FileTraverser(repo)
    parser = ASTParser()
    builder = GraphBuilder(repo_path=repo)
    for fi in traverser.traverse():
        builder.add_file(parser.parse_file(fi, Path(fi.abs_path).read_bytes()))
    return builder.build()


def _callees(graph, caller: str) -> set[str]:
    return {
        t for s, t, d in graph.edges(data=True) if d.get("edge_type") == "calls" and s == caller
    }


def _write(root: Path, files: dict[str, str]) -> None:
    for name, text in files.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text)


# A math library whose headers rely on an umbrella header for their types.
_VEC_H = (
    "#pragma once\nnamespace m {\nclass Vec {\npublic:\n"
    "  Vec(float x);\n  Vec(float x, float y);\n"
    "  float X() const { return 0; }\n  float Dot(const Vec& o) const { return 0; }\n"
    "  static Vec sZero() { return Vec(0); }\n};\n}\n"
)
_TYPES_H = (
    "#pragma once\nnamespace m {\nclass Vec;\nusing VecArg = const Vec;\nusing RVec = Vec;\n}\n"
)
_ALL_H = '#pragma once\n#include "vec.h"\n#include "types.h"\n'
# A shader layer in its own namespace that writes a struct of the same name.
_SHADER_H = (
    "#pragma once\nnamespace m {\nnamespace shade {\n"
    "struct Vec {\n  float X() const { return 1; }\n  float Dot(const Vec& o) const { return 1; }\n};\n"
    "}\n}\n"
)


def _math_repo(root: Path, files: dict[str, str]) -> None:
    _write(
        root,
        {"core/vec.h": _VEC_H, "core/types.h": _TYPES_H, "core/all.h": _ALL_H, **files},
    )


class TestAliasReceivers:
    def test_an_alias_parameter_in_a_header_that_relies_on_its_includer_binds(
        self, tmp_path: Path
    ) -> None:
        """``VecArg`` is declared in a header the caller's file never includes itself."""
        _math_repo(
            tmp_path,
            {
                "phys/helpers.h": "#pragma once\nnamespace m {\n"
                "inline float Scale(VecArg v) { return v.X(); }\n}\n",
                "phys/use.cpp": '#include "../core/all.h"\n#include "helpers.h"\n',
            },
        )
        assert _callees(_build(tmp_path), "phys/helpers.h::Scale") == {"core/vec.h::Vec::X"}

    def test_an_alias_receiver_binds_past_a_same_named_struct_in_another_namespace(
        self, tmp_path: Path
    ) -> None:
        _math_repo(
            tmp_path,
            {
                "shader/shader.h": _SHADER_H,
                "shader/run.cpp": '#include "shader.h"\n',
                "phys/use.cpp": '#include "../core/all.h"\nnamespace m {\n'
                "float Len(VecArg v) { return v.Dot(v); }\n}\n",
            },
        )
        assert _callees(_build(tmp_path), "phys/use.cpp::Len") == {"core/vec.h::Vec::Dot"}

    @pytest.mark.parametrize(
        ("directive", "expected"),
        [("", {"core/vec.h::Vec::Dot"}), ("using namespace shade;\n", {"core/vec.h::Vec::Dot"})],
    )
    def test_an_alias_reads_the_namespace_before_what_it_opens(
        self, tmp_path: Path, directive: str, expected: set[str]
    ) -> None:
        """Only the namespace tells the two ``Vec`` apart. What ``using namespace`` opens is
        behind what the namespace itself has."""
        _math_repo(
            tmp_path,
            {
                "shader/shader.h": _SHADER_H,
                "phys/helpers.h": '#pragma once\n#include "../core/all.h"\n#include "../shader/shader.h"\n'
                f"namespace m {{\n{directive}"
                "inline float Len(VecArg v) { return v.Dot(v); }\n}\n",
            },
        )
        assert _callees(_build(tmp_path), "phys/helpers.h::Len") == expected


class TestMemberAliases:
    _RESULT_H = (
        "#pragma once\ntemplate <class T> class Result {\npublic:\n"
        "  bool IsEmpty() const { return true; }\n  void SetError(const char* e) {}\n};\n"
        "template <class T> class Ref {};\n"
    )
    _SHAPE_H = (
        '#pragma once\n#include "result.h"\nclass Shape;\n'
        "class ShapeSettings {\npublic:\n  using ShapeResult = Result<Ref<Shape>>;\n"
        "protected:\n  mutable ShapeResult mCachedResult;\n};\n"
        "class Shape {\npublic:\n  using ShapeResult = ShapeSettings::ShapeResult;\n};\n"
    )

    def test_a_local_typed_through_a_member_alias_of_a_member_alias_binds(
        self, tmp_path: Path
    ) -> None:
        _write(
            tmp_path,
            {
                "core/result.h": self._RESULT_H,
                "core/shape.h": self._SHAPE_H,
                "core/use.cpp": '#include "shape.h"\n'
                'void Build() {\n  Shape::ShapeResult result;\n  result.SetError("x");\n}\n',
            },
        )
        assert _callees(_build(tmp_path), "core/use.cpp::Build") == {
            "core/result.h::Result::SetError"
        }

    def test_an_inherited_field_typed_through_a_member_alias_binds(self, tmp_path: Path) -> None:
        _write(
            tmp_path,
            {
                "core/result.h": self._RESULT_H,
                "core/shape.h": self._SHAPE_H,
                "core/box.h": '#pragma once\n#include "shape.h"\n'
                "class BoxSettings : public ShapeSettings {\npublic:\n  bool Ready() const;\n};\n",
                "core/box.cpp": '#include "box.h"\n'
                "bool BoxSettings::Ready() const { return mCachedResult.IsEmpty(); }\n",
            },
        )
        assert _callees(_build(tmp_path), "core/box.cpp::BoxSettings::Ready") == {
            "core/result.h::Result::IsEmpty"
        }

    def test_a_field_typed_through_a_member_alias_of_a_container_binds(
        self, tmp_path: Path
    ) -> None:
        """The class header reaches the container only through the source's umbrella include."""
        _write(
            tmp_path,
            {
                "core/array.h": "#pragma once\ntemplate <class T> class Array {\npublic:\n"
                "  int size() const { return 0; }\n};\n",
                "core/all.h": '#pragma once\n#include "array.h"\n',
                "game/hero.h": "#pragma once\nstruct Contact {};\nclass Hero {\npublic:\n"
                "  int Count() const;\n  using ContactList = Array<Contact>;\n"
                "  ContactList mContacts;\n};\n",
                "game/hero.cpp": '#include "../core/all.h"\n#include "hero.h"\n'
                "int Hero::Count() const { return mContacts.size(); }\n",
            },
        )
        assert _callees(_build(tmp_path), "game/hero.cpp::Hero::Count") == {
            "core/array.h::Array::size"
        }

    def test_a_field_under_an_export_macro_class_head_binds(self, tmp_path: Path) -> None:
        """``class API Hero {`` parses as a class only once the macro is blanked."""
        _write(
            tmp_path,
            {
                "core/array.h": "#pragma once\ntemplate <class T> class Array {\npublic:\n"
                "  int size() const { return 0; }\n};\n",
                "game/hero.h": '#pragma once\n#include "../core/array.h"\n#define API\n'
                "struct Contact {};\nclass API Hero {\npublic:\n  int Count() const;\n"
                "  using ContactList = Array<Contact>;\n  ContactList mContacts;\n};\n",
                "game/hero.cpp": '#include "hero.h"\n'
                "int Hero::Count() const { return mContacts.size(); }\n",
            },
        )
        assert _callees(_build(tmp_path), "game/hero.cpp::Hero::Count") == {
            "core/array.h::Array::size"
        }

    def test_an_out_of_line_member_reads_its_own_class_member_alias(self, tmp_path: Path) -> None:
        _write(
            tmp_path,
            {
                "core/result.h": self._RESULT_H,
                "core/body.h": '#pragma once\n#include "result.h"\nclass Body {\npublic:\n'
                "  using BodyResult = Result<Body>;\n  static BodyResult sRestore();\n};\n",
                "core/body.cpp": '#include "body.h"\nBody::BodyResult Body::sRestore() {\n'
                '  BodyResult result;\n  result.SetError("x");\n  return result;\n}\n',
            },
        )
        assert _callees(_build(tmp_path), "core/body.cpp::Body::sRestore") == {
            "core/result.h::Result::SetError"
        }


@pytest.mark.parametrize(
    ("alias", "call"),
    [
        # An alias of a non-class type is a conversion: no call (the existing rule).
        ("using uint = unsigned int;", "uint(x)"),
    ],
)
def test_an_alias_of_no_repository_class_types_nothing(
    tmp_path: Path, alias: str, call: str
) -> None:
    _math_repo(
        tmp_path,
        {
            "phys/use.cpp": f'#include "../core/all.h"\nnamespace m {{\n{alias}\n'
            f"template <class T> float Run(float x) {{ return {call}; }}\n}}\n",
        },
    )
    callees = _callees(_build(tmp_path), "phys/use.cpp::Run")
    assert not any(c.startswith("core/vec.h::") for c in callees), callees


_PAIR_H = (
    "#pragma once\nstruct Alpha {\n  int Step() const { return 1; }\n};\n"
    "struct Beta {\n  int Step() const { return 2; }\n};\n"
)


@pytest.mark.parametrize(
    ("header", "source", "caller", "expected"),
    [
        # A body-local alias outranks the class's member alias of the same name.
        (
            "struct Cls {\n  using Thing = Alpha;\n  int Run();\n};\n",
            "int Cls::Run() {\n  using Thing = Beta;\n  Thing t;\n  return t.Step();\n}\n",
            "lib/use.cpp::Cls::Run",
            {"lib/pair.h::Beta::Step"},
        ),
        # An inherited field reads the alias of the class that declares it.
        (
            "struct Base {\n  using Thing = Alpha;\n  Thing mThing;\n};\n"
            "struct Derived : Base {\n  using Thing = Beta;\n  int Run();\n};\n",
            "int Derived::Run() { return mThing.Step(); }\n",
            "lib/use.cpp::Derived::Run",
            {"lib/pair.h::Alpha::Step"},
        ),
        # ``Outer::Thing`` is the member alias, not a file-level ``Thing``.
        (
            "using Thing = Alpha;\nstruct Outer {\n  using Thing = Beta;\n};\n",
            "int Run() {\n  Outer::Thing t;\n  return t.Step();\n}\n",
            "lib/use.cpp::Run",
            {"lib/pair.h::Beta::Step"},
        ),
        # A library's ``ext::Thing`` is not the repository's one ``Thing``.
        (
            "",
            "#include <ext.h>\nint Run() {\n  ext::Thing t;\n  return t.Step();\n}\n",
            "lib/use.cpp::Run",
            set(),
        ),
        # Nor is ``std::chrono::Thing``, though a repository class is named ``chrono``.
        (
            "struct chrono {\n  using Thing = Alpha;\n};\n",
            "int Run(std::chrono::Thing t) { return t.Step(); }\n",
            "lib/use.cpp::Run",
            set(),
        ),
    ],
    ids=["body-local", "inherited-field", "member-qualified", "library-ns", "std-ns"],
)
def test_an_alias_is_read_in_the_scope_that_declares_it(
    tmp_path: Path, header: str, source: str, caller: str, expected: set[str]
) -> None:
    _write(
        tmp_path,
        {
            "lib/pair.h": _PAIR_H,
            "lib/thing.h": "#pragma once\nusing Thing = Alpha;\n",
            "lib/cls.h": '#pragma once\n#include "pair.h"\n' + header,
            "lib/use.cpp": '#include "cls.h"\n' + source,
        },
    )
    assert _callees(_build(tmp_path), caller) == expected

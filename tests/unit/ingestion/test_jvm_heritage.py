"""Unit tests for Java heritage (sealed/permits, a parent written with its package or named by an
import) and JPMS provides scanning."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

import networkx as nx
import pytest

from repowise.core.ingestion import ASTParser, FileTraverser, GraphBuilder
from repowise.core.ingestion.heritage_resolver import HeritageResolver
from repowise.core.ingestion.models import FileInfo
from repowise.core.ingestion.parser import parse_file
from repowise.core.ingestion.resolvers.context import ResolverContext
from repowise.core.ingestion.resolvers.jvm_workspace import (
    build_jvm_workspace_index,
)


def _fi(rel: str, abs_: Path, lang: str) -> FileInfo:
    return FileInfo(
        path=rel,
        abs_path=str(abs_),
        language=lang,  # type: ignore[arg-type]
        size_bytes=abs_.stat().st_size,
        git_hash="",
        last_modified=datetime.now(),
        is_test=False,
        is_config=False,
        is_api_contract=False,
        is_entry_point=False,
    )


class TestSealedPermits:
    def test_permits_emits_subclass_edges(self, tmp_path: Path) -> None:
        src = (
            "package com.foo;\n"
            "public sealed class Shape permits Circle, Square {}\n"
        )
        rel = "Shape.java"
        abs_ = tmp_path / rel
        abs_.write_text(src)
        pf = parse_file(_fi(rel, abs_, "java"), src.encode("utf-8"))
        heritage = pf.heritage
        # Expect two relations: Circle→Shape, Square→Shape, both extends.
        kinds = sorted((h.child_name, h.parent_name, h.kind) for h in heritage)
        assert ("Circle", "Shape", "extends") in kinds, kinds
        assert ("Square", "Shape", "extends") in kinds, kinds

    def test_sealed_interface_permits(self, tmp_path: Path) -> None:
        src = (
            "package com.foo;\n"
            "public sealed interface IFace permits A, B {}\n"
        )
        rel = "IFace.java"
        abs_ = tmp_path / rel
        abs_.write_text(src)
        pf = parse_file(_fi(rel, abs_, "java"), src.encode("utf-8"))
        kinds = sorted((h.child_name, h.parent_name, h.kind) for h in pf.heritage)
        assert ("A", "IFace", "extends") in kinds, kinds
        assert ("B", "IFace", "extends") in kinds, kinds


def _java(package: str, body: str) -> str:
    return f"package {package};\n{body}\n"


def _heritage(root: Path, files: dict[str, str]) -> dict[tuple[str, str], float]:
    for rel, text in files.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text)
    parser, builder = ASTParser(), GraphBuilder(repo_path=root)
    for fi in FileTraverser(root).traverse():
        builder.add_file(parser.parse_file(fi, Path(fi.abs_path).read_bytes()))
    return {
        (u, v): data["confidence"]
        for u, v, data in builder.build().edges(data=True)
        if data.get("edge_type") in ("extends", "implements")
    }


_Q_API = _java("x.q", "public interface Api {}")
_R_API = _java("x.r", "public interface Api {}")
_OUTER = _java("x.q", "public class Outer { public interface In {} }")
_SUPER = "import lombok.experimental.SuperBuilder;\n@SuperBuilder\n"


@pytest.mark.parametrize(
    ("files", "expected"),
    [
        pytest.param(
            {
                "x/q/Api.java": _Q_API,
                "x/r/Api.java": _R_API,
                "x/p/Api.java": _java("x.p", "public class Api implements x.q.Api {}"),
                "x/p/Own.java": _java("x.p", "class Own implements x.q.Api { interface Api {} }"),
                "x/p/Sub.java": _java("x.p", "interface Sub extends x.q.Api {}"),
                "x/p/Kind.java": _java("x.p", "enum Kind implements x.q.Api { ONE }"),
                "x/s/One.java": _java("x.s", "import x.r.Api;\nclass One implements x.q.Api {}"),
                "x/s/Star.java": _java("x.s", "import x.r.*;\nclass Star implements x.q.Api {}"),
            },
            {
                (f"x/{child}.java::{child[2:]}", "x/q/Api.java::Api")
                for child in ("p/Api", "p/Own", "p/Sub", "p/Kind", "s/One", "s/Star")
            },
            id="the-simple-name-names-another-type-in-scope",
        ),
        pytest.param(
            {
                "x/r/Api.java": _R_API,
                "x/p/Impl.java": _java("x.p", "class Impl implements org.lib.Api {}"),
                "x/p/Box.java": _java("x.p", "class Box<S> extends org.lib.Box<S> {}"),
            },
            set(),
            id="the-repository-does-not-declare-the-full-name",
        ),
        pytest.param(
            {
                "x/q/Outer.java": _OUTER,
                "x/r/Other.java": _java("x.r", "public class Other { public interface In {} }"),
                "x/q/Base.java": _java("x.q", "public class Base<T> {}"),
                "x/r/Base.java": _java("x.r", "public class Base<T> {}"),
                "x/p/C.java": _java("x.p", "class C implements x.q.Outer.In {}"),
                "x/p/D.java": _java("x.p", "class D extends x.q.Base<x.r.Base<String>> {}"),
            },
            {
                ("x/p/C.java::C", "x/q/Outer.java::Outer::In"),
                ("x/p/D.java::D", "x/q/Base.java::Base"),
            },
            id="a-member-type-through-its-outer-type-and-type-arguments",
        ),
        pytest.param(
            {
                "m1/x/q/Api.java": _Q_API,
                "m2/x/q/Api.java": _Q_API,
                "m1/x/p/C.java": _java("x.p", "class C implements x.q.Api {}"),
            },
            set(),
            id="two-files-declare-the-full-name",
        ),
        pytest.param(
            {
                "x/q/Outer.java": _OUTER,
                "x/q/C.java": _java("x.q", "class C implements Outer.In {}"),
            },
            {("x/q/C.java::C", "x/q/Outer.java::Outer::In")},
            id="an-outer-type-and-no-package",
        ),
        pytest.param(
            {
                "x/q/q.java": _java("x.q", "public interface q {}"),
                "x/p/C.java": _java("x.p", "class C implements x.q.q {}"),
            },
            {("x/p/C.java::C", "x/q/q.java::q")},
            id="a-name-in-lower-case-only",
        ),
        pytest.param(
            {
                "x/q/Base.java": _java("x.q", _SUPER + "public class Base {}"),
                "x/p/Base.java": _java("x.p", _SUPER + "public class Base extends x.q.Base {}"),
            },
            {
                ("x/p/Base.java::Base", "x/q/Base.java::Base"),
                ("x/p/Base.java::Base::BaseBuilder", "x/q/Base.java::Base::BaseBuilder"),
            },
            id="the-builder-of-a-superbuilder-child",
        ),
        pytest.param(
            {
                "x/q/Api.java": _Q_API,
                "x/p/Outer.java": _java(
                    "x.p", "class Outer { class Api implements x.q.Api {} }\nclass Api {}"
                ),
            },
            set(),
            id="a-child-its-file-declares-twice",
        ),
    ],
)
def test_a_parent_written_with_its_package_is_the_type_its_full_name_names(
    tmp_path: Path, files: dict[str, str], expected: set[tuple[str, str]]
) -> None:
    assert set(_heritage(tmp_path, files)) == expected


_STATUS = {"m/Status.java": _java("m", "public class Status { public interface Api {} }")}
_IMPORT = "import lib.Api;\nimport m.*;\n"


@pytest.mark.parametrize(
    ("files", "expected"),
    [
        pytest.param(
            {
                "t/One.java": "import lib.Api;\nclass One implements Api {}",
                "t/Two.java": _IMPORT + "class Two implements Api {}",
                "t/Jdk.java": "import java.x.Api;\nclass Jdk implements Api {}",
                "t/Loop.java": _IMPORT + "class Loop extends lib.Loop {\nclass X implements Api {}\n}",
            },
            set(),
            id="the-one-type-of-the-name-is-another",
        ),
        pytest.param(
            {
                "t/Api.java": "import lib.Client;\nclass Api implements Client.Api {}",
                "t/Base.java": _SUPER + "class Base {}",
                "t/C.java": "import lib.Base;\n" + _SUPER + "class C extends Base {}",
            },
            set(),
            id="an-outer-type-as-for-the-builder-of-a-superbuilder-child",
        ),
        pytest.param(
            {
                "javax/x/Api.java": "public interface Api {}",
                "t/C.java": "import javax.x.Api;\nclass C implements Api {}",
            },
            {("t/C.java::C", "javax/x/Api.java::Api")},
            id="the-repository-declares-the-imported-type",
        ),
        pytest.param(
            {
                "t/F.java": _IMPORT + "class F { class Own implements Api { interface Api {} } }",
                "t/C.java": _IMPORT
                + "class C {\nclass X { interface Api {} }\nclass Y implements Api {}\n}",
            },
            set(),
            id="a-member-type-out-of-scope",
        ),
        pytest.param(
            {
                "m/Mid.java": "public class Mid extends /* c */ Status {}",
                "t/C.java": _IMPORT + "class C extends m.Mid {\nclass D implements Api {}\n}",
                "t/E.java": "import static lib.Dsl.Status;\n"
                + _IMPORT
                + "class E extends Status {\nclass K implements Api {}\n}",
                "m/Out.java": "public class Out {\npublic static class In extends Status {}\n}",
                "t/G.java": "import lib.Api;\nimport m.Out;\n"
                + "class G extends Out.In {\nclass H implements Api {}\n}",
                "t/F.java": "import lib.Own;\n"
                + "class F {\ninterface Own {}\nclass G {\nclass E implements Own {}\n}\n}",
            },
            {
                ("t/C.java::C", "m/Mid.java::Mid"),
                ("t/C.java::C::D", "m/Status.java::Status::Api"),
                ("t/E.java::E", "m/Status.java::Status"),
                ("t/E.java::E::K", "m/Status.java::Status::Api"),
                ("m/Out.java::Out::In", "m/Status.java::Status"),
                ("t/G.java::G", "m/Out.java::Out::In"),
                ("t/G.java::G::H", "m/Status.java::Status::Api"),
                ("t/F.java::G::E", "t/F.java::F::Own"),
            },
            id="a-member-type-around-the-child-inherited-or-further-out",
        ),
        pytest.param(
            {
                "t/C.java": _IMPORT
                + "class C {\nObject[] o = { new Status() { class X { class Status implements Api {} } },\n"
                "new Status() { class E implements Api {} } };\n}",
                "t/D.java": "import lib.Own;\nclass D {\nObject[] o = { new Object() {},\n"
                "new Object() { interface Own {} class E implements Own {} } };\n}",
            },
            {
                ("t/C.java::X::Status", "m/Status.java::Status::Api"),
                ("t/C.java::C::o::Status$2::E", "m/Status.java::Status::Api"),
                ("t/D.java::D::o::Object$2::E", "t/D.java::D::o::Object$2::Own"),
            },
            id="a-member-type-of-an-anonymous-class",
        ),
        pytest.param(
            {
                "t/C.java": "import lib.Api;\nclass A extends B {}\n"
                + "class B extends A {\nclass X implements Api {}\n}\n"
                + "class E extends F {\nclass G extends Api {}\n}\nclass F extends E.G {}",
            },
            {
                ("t/C.java::A", "t/C.java::B"),
                ("t/C.java::B", "t/C.java::A"),
                ("t/C.java::E", "t/C.java::F"),
                ("t/C.java::F", "t/C.java::E::G"),
            },
            id="classes-that-inherit-from-themselves",
        ),
        pytest.param(
            {
                "t/Api.java": "public interface Api {}",
                "t/C.java": "import static lib.Dsl.Api;\nclass C implements Api {}",
            },
            {("t/C.java::C", "t/Api.java::Api")},
            id="a-static-import-may-name-a-method",
        ),
    ],
)
def test_a_parent_imported_from_outside_is_no_repository_type_of_its_simple_name(
    tmp_path: Path, files: dict[str, str], expected: set[tuple[str, str]]
) -> None:
    own = {rel: _java(".".join(Path(rel).parent.parts), body) for rel, body in files.items()}
    assert set(_heritage(tmp_path, _STATUS | own)) == expected


_IN_X_T = "package x.t;\nimport lib.Api;\n"
_D = "{\nclass D implements Api {}\n}"


@pytest.mark.parametrize(
    "child",
    [
        pytest.param(f"{_IN_X_T}class X {_D}", id="in-another-file"),
        pytest.param(
            f"{_IN_X_T}class F {{\nclass A {{\nclass X extends x.m.Status {{}}\n}}\n"
            f"class B {{\nclass X {{ interface Api {{}} }}\n}}\nclass C {{\nclass X {_D}\n}}\n}}",
            id="in-another-class-of-the-file",
        ),
        pytest.param(f"{_IN_X_T}class Y extends x.k.Status {_D}", id="with-its-package"),
        pytest.param(f"{_IN_X_T}import lib.Status;\nclass Y extends Status {_D}", id="outside"),
        pytest.param(f"{_IN_X_T}import x.k.*;\nclass Y extends Status {_D}", id="on-demand"),
        pytest.param(
            f"package x.m;\nimport lib.Api;\nimport x.k.Status;\nclass Y extends Status {_D}",
            id="an-import-before-the-package",
        ),
        pytest.param(
            f"package x.k;\nimport lib.Api;\nimport x.m.*;\nclass Y extends Status {_D}",
            id="the-package-before-on-demand",
        ),
        pytest.param(
            f"import lib.Api;\nclass Y extends Status {_D}\nclass Status {{}}",
            id="of-a-file-with-no-package",
        ),
        pytest.param(f"{_IN_X_T}class Y extends Thread {_D}", id="of-java-lang"),
        pytest.param(
            f"{_IN_X_T}import x.m.Status;\nclass F {{\nclass Status extends x.m.Status {{}}\n"
            f"class G {{\nclass Status {{}}\nclass Y extends Status {_D}\n}}\n}}",
            id="the-nearest-member-type",
        ),
        pytest.param(
            f"{_IN_X_T}import x.k.Out;\nclass Y extends Out.Mid {_D}", id="through-its-outer-type"
        ),
    ],
)
def test_a_member_type_of_another_class_of_the_name_hides_no_import(
    tmp_path: Path, child: str
) -> None:
    files = {
        "x/m/Status.java": _java("x.m", "public class Status { public interface Api {} }"),
        "x/m/Mid.java": _java("x.m", "public class Mid extends Status {}"),
        "x/k/Status.java": _java("x.k", "public class Status {}"),
        "x/k/Out.java": _java(
            "x.k",
            "public class Out {\npublic static class Mid {}\nclass Status extends x.m.Status {}\n"
            "class Thread extends Status {}\n}",
        ),
        "x/k/X.java": _java("x.k", "public class X extends x.m.Status {}"),
        "Child.java": child,
    }
    assert not any(child_id.endswith("::D") for child_id, _ in _heritage(tmp_path, files))


def test_a_written_parent_has_the_confidence_of_its_file(tmp_path: Path) -> None:
    files = {
        "x/q/Api.java": _java("x.q", "public interface Api {}\nclass Here implements x.q.Api {}"),
        "x/p/There.java": _java("x.p", "public class There implements x.q.Api {}"),
    }
    assert _heritage(tmp_path, files) == {
        ("x/q/Api.java::Here", "x/q/Api.java::Api"): 0.95,
        ("x/p/There.java::There", "x/q/Api.java::Api"): 0.90,
    }


def test_a_written_parent_gets_no_edge_where_the_build_has_no_jvm_index(tmp_path: Path) -> None:
    path = tmp_path / "Api.java"
    path.write_text(_java("x.p", "public class Api implements x.q.Api {}"))
    parsed = parse_file(_fi("Api.java", path, "java"), path.read_bytes())
    resolver = HeritageResolver({"Api.java": parsed}, {"Api.java": set()})
    assert resolver.resolve_file("Api.java", parsed.heritage) == []


class TestJpmsProvides:
    def test_module_info_provides_populates_services(self, tmp_path: Path) -> None:
        mi = tmp_path / "module-info.java"
        mi.write_text(
            "module com.foo {\n"
            "  provides com.foo.Service with com.foo.impl.MyImpl, com.foo.impl.OtherImpl;\n"
            "}\n"
        )
        ctx = ResolverContext(
            path_set={"module-info.java"},
            stem_map={"module-info": ["module-info.java"]},
            graph=nx.DiGraph(),
            repo_path=tmp_path,
        )
        index = build_jvm_workspace_index(ctx)
        assert "com.foo.Service" in index.services
        impls = index.services["com.foo.Service"]
        assert "com.foo.impl.MyImpl" in impls
        assert "com.foo.impl.OtherImpl" in impls

    def test_module_info_merges_with_meta_inf_services(self, tmp_path: Path) -> None:
        mi = tmp_path / "module-info.java"
        mi.write_text(
            "module com.foo {\n"
            "  provides com.foo.Plugin with com.foo.impl.A;\n"
            "}\n"
        )
        sdir = tmp_path / "src/main/resources/META-INF/services"
        sdir.mkdir(parents=True)
        (sdir / "com.foo.Plugin").write_text("com.foo.impl.B\n")
        ctx = ResolverContext(
            path_set={"module-info.java"},
            stem_map={"module-info": ["module-info.java"]},
            graph=nx.DiGraph(),
            repo_path=tmp_path,
        )
        index = build_jvm_workspace_index(ctx)
        impls = index.services["com.foo.Plugin"]
        assert "com.foo.impl.A" in impls
        assert "com.foo.impl.B" in impls

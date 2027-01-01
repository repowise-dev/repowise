"""A class whose import renames its parent (``use App\\Port as Contract``) has that parent."""

from __future__ import annotations

from pathlib import Path

import pytest

from repowise.core.ingestion import ASTParser, FileTraverser, GraphBuilder
from repowise.core.ingestion.heritage_imports import ImportedParents

# The parent's file and text, then the child's, then a decoy's. Each child has its parent's own
# name, the usual reason for the rename, and the decoy declares the alias as another type.
CASES = {
    "php": (
        "app/Contracts/Mailer.php",
        "<?php\nnamespace App\\Contracts;\ninterface Mailer { public function send(); }\n",
        "app/Services/Mailer.php",
        "<?php\nnamespace App\\Services;\nuse App\\Contracts\\Mailer as Port;\n"
        "class Mailer implements Port { public function send() {} }\n",
        "app/Other/Port.php",
        "<?php\nnamespace App\\Other;\nclass Port {}\n",
    ),
    "python": (
        "app/contracts.py",
        "class Mailer:\n    def send(self): ...\n",
        "app/services.py",
        "from app.contracts import Mailer as Port\n\n\n"
        "class Mailer(Port):\n    def send(self): ...\n",
        "app/other.py",
        "class Port: ...\n",
    ),
    "typescript": (
        "src/contracts.ts",
        "export interface Mailer { send(): void }\n",
        "src/services.ts",
        "import { Mailer as Port } from './contracts';\n"
        "export class Mailer implements Port { send() {} }\n",
        "src/other.ts",
        "export class Port {}\n",
    ),
    "javascript": (
        "src/contracts.js",
        "export class Mailer { send() {} }\n",
        "src/services.js",
        "import { Mailer as Port } from './contracts.js';\n"
        "export class Mailer extends Port { send() {} }\n",
        "src/other.js",
        "export class Port {}\n",
    ),
    "kotlin": (
        "src/main/kotlin/app/contracts/Mailer.kt",
        "package app.contracts\ninterface Mailer { fun send() }\n",
        "src/main/kotlin/app/services/Mailer.kt",
        "package app.services\nimport app.contracts.Mailer as Port\n"
        "class Mailer : Port { override fun send() {} }\n",
        "src/main/kotlin/app/other/Port.kt",
        "package app.other\nclass Port\n",
    ),
    "scala": (
        "src/main/scala/app/contracts/Mailer.scala",
        "package app.contracts\ntrait Mailer { def send(): Unit }\n",
        "src/main/scala/app/services/Mailer.scala",
        "package app.services\nimport app.contracts.{Mailer => Port}\n"
        "class Mailer extends Port { def send(): Unit = {} }\n",
        "src/main/scala/app/other/Port.scala",
        "package app.other\nclass Port\n",
    ),
    "rust": (
        "src/contracts.rs",
        "pub trait Mailer { fn send(&self); }\n",
        "src/services.rs",
        "use crate::contracts::Mailer as Port;\npub struct Mailer;\n"
        "impl Port for Mailer { fn send(&self) {} }\n",
        "src/other.rs",
        "pub trait Port {}\n",
    ),
    "csharp": (
        "src/Contracts/Mailer.cs",
        "namespace App.Contracts;\npublic interface Mailer { void Send(); }\n",
        "src/Services/Mailer.cs",
        "using Port = App.Contracts.Mailer;\nnamespace App.Services;\n"
        "public class Mailer : Port { public void Send() {} }\n",
        "src/Other/Port.cs",
        "namespace App.Other;\npublic class Port {}\n",
    ),
}
_KINDS = {"extends", "implements"}


def _parents(root: Path, files: dict[str, str]) -> set[tuple[str, str]]:
    if any(path.endswith(".rs") for path in files):
        files = {
            **files,
            "Cargo.toml": '[package]\nname = "app"\nversion = "0.1.0"\n',
            "src/lib.rs": "pub mod contracts;\npub mod services;\npub mod other;\n",
        }
    for rel, text in files.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text, encoding="utf-8")
    parser, builder = ASTParser(), GraphBuilder(repo_path=root)
    for fi in FileTraverser(root).traverse():
        builder.add_file(parser.parse_file(fi, Path(fi.abs_path).read_bytes()))
    return {
        (u, v)
        for u, v, data in builder.build().edges(data=True)
        if data.get("edge_type") in _KINDS
    }


@pytest.mark.parametrize("language", CASES)
def test_a_renamed_parent_is_the_one_the_import_names(tmp_path: Path, language: str) -> None:
    base, base_text, child, child_text, other, other_text = CASES[language]
    parents = _parents(tmp_path, {base: base_text, child: child_text, other: other_text})
    assert parents == {(f"{child}::Mailer", f"{base}::Mailer")}


#: What each child of CASES imports, and a type of that name outside the repository.
OUTSIDE = {
    "php": ("App\\Contracts\\Mailer", "Vendor\\Mail\\Mailer"),
    "python": ("app.contracts", "vendor.mail"),
    "typescript": ("./contracts", "vendor-mail"),
    "javascript": ("./contracts.js", "vendor-mail"),
    "kotlin": ("app.contracts.Mailer", "vendor.mail.Mailer"),
    "scala": ("app.contracts", "vendor.mail"),
    "rust": ("crate::contracts", "vendor_mail"),
    "csharp": ("App.Contracts.Mailer", "Vendor.Mail.Mailer"),
}


@pytest.mark.parametrize("language", CASES)
def test_a_renamed_parent_from_outside_is_no_type_of_the_repository(
    tmp_path: Path, language: str
) -> None:
    """Neither the type with the parent's real name nor the one named like the alias."""
    base, base_text, child, child_text, other, other_text = CASES[language]
    inside, outside = OUTSIDE[language]
    assert inside in child_text
    child_text = child_text.replace(inside, outside)
    assert _parents(tmp_path, {base: base_text, child: child_text, other: other_text}) == set()


_PHP_CONTROLLER = "<?php\nnamespace App\\Http;\nclass Controller {}\n"


@pytest.mark.parametrize("imported", ["Vendor\\Routing\\Controller", "App\\Http\\Controller"])
def test_a_php_use_names_the_namespace_of_the_parent(tmp_path: Path, imported: str) -> None:
    parents = _parents(
        tmp_path,
        {
            "app/Http/Controller.php": _PHP_CONTROLLER,
            "app/Api/ApiController.php": f"<?php\nnamespace App\\Api;\nuse {imported};\n"
            "class ApiController extends Controller {}\n",
        },
    )
    linked = {("app/Api/ApiController.php::ApiController", "app/Http/Controller.php::Controller")}
    assert parents == (linked if imported.startswith("App") else set())


def test_a_php_parent_is_of_the_kind_the_clause_takes(tmp_path: Path) -> None:
    parents = _parents(
        tmp_path,
        {
            "app/Http/Controller.php": _PHP_CONTROLLER,
            "app/Api/Api.php": "<?php\nnamespace App\\Api;\nuse App\\Http\\Controller as Port;\n"
            "class Api implements Port {}\n",
        },
    )
    assert parents == set()


def test_a_qualified_parent_is_not_the_imported_name(tmp_path: Path) -> None:
    """``\\Port`` is the global class, whatever ``Port`` is imported as."""
    parents = _parents(
        tmp_path,
        {
            "app/Http/Controller.php": _PHP_CONTROLLER,
            "lib/Port.php": "<?php\nclass Port {}\n",
            "app/Api/Api.php": "<?php\nnamespace App\\Api;\nuse App\\Http\\Controller as Port;\n"
            "class Api extends \\Port {}\n",
        },
    )
    assert parents == {("app/Api/Api.php::Api", "lib/Port.php::Port")}


def test_a_renamed_reexport_binds_no_name_of_the_file(tmp_path: Path) -> None:
    parents = _parents(
        tmp_path,
        {
            "src/base.ts": "export class Real {}\n",
            "src/port.ts": "export class Port {}\n",
            "src/child.ts": "export { Real as Port } from './base';\nexport * from './port';\n"
            "export class Child extends Port {}\n",
        },
    )
    assert parents == {("src/child.ts::Child", "src/port.ts::Port")}


def test_a_csharp_alias_names_the_type_of_its_namespace(tmp_path: Path) -> None:
    """Not the type of that name in another namespace, nor the generic one."""
    child = "using Port = App.Contracts.Mailer;\nnamespace App;\npublic class Child : Port {}\n"
    others = {
        "src/Other.cs": "namespace App.Other;\npublic class Mailer {}\n",
        "src/Generic.cs": "namespace App.Contracts;\npublic class Mailer<T> {}\n",
    }
    assert _parents(tmp_path / "a", {"src/Child.cs": child, **others}) == set()
    plain = {"src/Mailer.cs": "namespace App.Contracts;\npublic class Mailer {}\n"}
    assert _parents(tmp_path / "b", {"src/Child.cs": child, **others, **plain}) == {
        ("src/Child.cs::Child", "src/Mailer.cs::Mailer")
    }


@pytest.mark.parametrize(
    "files",
    [
        {
            "a.py": "class Real: ...\n",
            "b.py": "class Other: ...\n",
            "child.py": "from a import Real as Port\nfrom b import Other\n\n"
            "Port = Other\n\n\nclass Child(Port): ...\n",
        },
        {
            "src/a/Real.scala": "package a\nclass Real\n",
            "src/q/Child.scala": "package q\nobject Box {\n  import a.{Real => Port}\n}\n"
            "class Child extends Port\n",
        },
        {
            "src/Real.cs": "namespace A;\npublic class Real {}\n",
            "src/Child.cs": "namespace B {\n  using Port = A.Real;\n}\n"
            "namespace D {\n  class Child : Port {}\n}\n",
        },
        {
            "src/Real.php": "<?php\nnamespace A;\nclass Real {}\n",
            "src/Child.php": "<?php\nnamespace B {\n  use A\\Real as Port;\n  class Other {}\n}\n"
            "namespace D {\n  class Child extends Port {}\n}\n",
        },
        {
            "src/contracts.rs": "pub trait Real {}\n",
            "src/services.rs": "use crate::contracts::Real as Port;\n"
            "#[derive(other::Port)]\npub struct Child;\n",
            "src/other.rs": "",
        },
        {
            "one/src/main/kotlin/a/Real.kt": "package a\nopen class Real\n",
            "two/src/main/kotlin/a/Real.kt": "package a\nopen class Real\n",
            "app/src/main/kotlin/q/Child.kt": "package q\nimport a.Real as Port\nclass Child : Port()\n",
        },
        {
            "a.py": "class Box:\n    class Real: ...\n",
            "child.py": "from a import Real as Port\n\n\nclass Child(Port): ...\n",
        },
        {
            "src/real.ts": "class Real {}\nexport { Real as Case };\n",
            "src/child.ts": "import { Real as Port } from './real';\nexport class Child extends Port {}\n",
        },
        {
            "src/contracts.rs": "pub mod inner { pub trait Real {} }\n",
            "src/services.rs": "use crate::contracts::Real as Port;\npub trait Child: Port {}\n",
            "src/other.rs": "",
        },
    ],
    ids=[
        "python-rebound", "scala-block", "csharp-block", "php-block", "rust-derive",
        "two-of-a-name", "python-nested", "typescript-not-exported", "rust-inner-module",
    ],
)
def test_an_import_that_does_not_settle_the_parent_adds_no_edge(
    tmp_path: Path, files: dict[str, str]
) -> None:
    assert _parents(tmp_path, files) == set()


@pytest.mark.parametrize(
    ("files", "linked"),
    [
        (
            {
                "a.py": "class Real: ...\n",
                "child.py": "from a import Real as Port\n\n\nclass Child(Port): ...\n\n\n"
                "class Port: ...\n",
            },
            "a.py::Real",
        ),
        (
            {
                "a.py": "class Real: ...\n",
                "child.py": "from a import Real as Port\n\n\nclass Child(Port): ...\n\n\nPort = None\n",
                "b.py": "class Port: ...\n",
            },
            "a.py::Real",
        ),
        (
            {
                "src/more.ts": "export class Real {}\n",
                "src/a.ts": "class Real {}\nexport * from './more';\n",
                "src/child.ts": "import { Real as Port } from './a';\nexport class Child extends Port {}\n",
            },
            None,
        ),
        (
            {
                "src/a.ts": "export class Real {}\n",
                "src/child.ts": "import { Real as Port } from './a'; export class Other {}\n"
                "export class Child extends Port {}\n",
                "src/b.ts": "export class Port {}\n",
            },
            "src/a.ts::Real",
        ),
        (
            {
                "src/a.js": "export default class Real {}\n",
                "src/child.js": "import { default as Port } from './a.js';\nexport class Child extends Port {}\n",
                "src/b.js": "export class Port {}\n",
            },
            "src/a.js::Real",
        ),
        (
            {
                "src/A.cs": "namespace A;\npublic class Real {}\n",
                "src/B.cs": "namespace X.A;\npublic class Real {}\n",
                "src/Child.cs": "namespace X {\n  using Port = A.Real;\n  class Child : Port {}\n}\n",
            },
            None,
        ),
        (
            {
                "src/A.cs": "namespace A;\npublic class Real<T> {}\n",
                "src/B.cs": "namespace A;\npublic class Real {}\n",
                "src/Child.cs": "using Port = A.Real<System.Int32>;\nclass Child : Port {}\n",
            },
            "src/A.cs::Real",
        ),
        (
            {
                "a.php": "<?php\nclass Real {}\n",
                "child.php": "<?php\nnamespace B;\nuse Real as Port;\nclass Child extends Port {}\n",
                "b.php": "<?php\nnamespace Z;\nclass Port {}\n",
            },
            "a.php::Real",
        ),
        (
            {
                "a.php": "<?php\nnamespace A;\nclass Real {}\n",
                "child.php": "<?php\nnamespace B {\n  use A\\Real as Port;\n  class Child extends Port {}\n}\n"
                "namespace D {\n  class Other {}\n}\n",
                "b.php": "<?php\nnamespace Z;\nclass Port {}\n",
            },
            None,
        ),
        (
            {
                "a.php": "<?php\nnamespace A;\nclass Real {}\n",
                "child.php": "<?php\nnamespace B;\nuse A\\Real as Port;\nfunction Port() {}\n"
                "class Child extends Port {}\n",
                "b.php": "<?php\nnamespace Z;\nclass Port {}\n",
            },
            "a.php::Real",
        ),
        (
            {
                "src/more.ts": "export class Real {}\n",
                "src/a.ts": "class Real {}\nexport  *  from './more';\n",
                "src/child.ts": "import { Real as Port } from './a';\nexport class Child extends Port {}\n",
            },
            None,
        ),
        (
            {
                "src/a.ts": "export interface Real {}\n",
                "src/child.ts": "import { Real as Port } from './a';\nexport namespace N {\n"
                "  export interface Child extends Port {}\n  export interface Port {}\n}\n",
            },
            "src/child.ts::Port",
        ),
        (
            {
                "a.py": "class Real: ...\n\n\nReal = dict\n",
                "child.py": "from a import Real as Port\n\n\nclass Child(Port): ...\n",
            },
            None,
        ),
        (
            {
                "a.py": "class Real: ...\n",
                "b.py": "class Port: ...\n",
                "child.py": "from b import *\n\n\nclass Child(Port): ...\n\n\n"
                "from a import Real as Port\n",
            },
            "b.py::Port",
        ),
        (
            {
                "a.py": "class Real: ...\n",
                "child.py": "from a import Real as Port\n\n\nclass Box:\n    Port = dict\n\n"
                "    class Child(Port): ...\n",
            },
            None,
        ),
        (
            {
                "src/A.cs": "namespace A;\npublic class Real<T, U> {}\n",
                "src/Child.cs": "using Port = A.Real<A.Map<int, int>>;\nclass Child : Port {}\n",
            },
            None,
        ),
        (
            {
                "a.py": "class Real: ...\n",
                "child.py": "class Port: ...\n\n\nfrom a import Real as Port\n\n\nclass Child(Port): ...\n",
            },
            "a.py::Real",
        ),
        (
            {
                "a.py": "class Real: ...\n",
                "child.py": "try:\n    from a import Real as Port\nexcept ImportError:\n    Port = None\n\n\n"
                "class Child(Port): ...\n",
            },
            "a.py::Real",
        ),
        (
            {
                "a.py": "class Real: ...\n",
                "b.py": "class Real: ...\n",
                "child.py": "from a import Real as Port\nfrom b import Real as Other\n\nPort = Other\n\n\n"
                "class Child(Port): ...\n",
            },
            None,
        ),
        (
            {
                "src/A.cs": "namespace A;\npublic class Real {}\n",
                "src/B.cs": "namespace B;\npublic class Port {}\n",
                "src/Child.cs": "using Port = A.Real;\nnamespace B.C;\npublic class Child : Port {}\n",
            },
            "src/B.cs::Port",
        ),
        (
            {
                "a.py": "class Real: ...\n",
                "b.py": "class Other: ...\n",
                "child.py": "from a import Real as Port\nfrom b import Other\n\n"
                "Port = Other if __debug__ else Port\n\n\nclass Child(Port): ...\n",
            },
            None,
        ),
        (
            {
                "a.py": "class Real: ...\n",
                "b.py": "class Item: ...\n",
                "child.py": "from a import Real as Port\nfrom b import Item\n\n\nclass Child(Port[Item]): ...\n",
                "c.py": "class Port: ...\n",
            },
            "a.py::Real",
        ),
        (
            {
                "src/more.ts": "export class Real {}\n",
                "src/a.ts": "export default class Real {}\nexport * from './more';\n",
                "src/child.ts": "import { Real as Port } from './a';\nexport class Child extends Port {}\n",
            },
            None,
        ),
        (
            {
                "src/A.cs": "namespace A;\npublic class Real {}\n",
                "src/B.cs": "namespace B;\npublic class Port<T> {}\n",
                "src/Child.cs": "using Port = A.Real;\nnamespace B;\npublic class Child : Port<int> {}\n",
            },
            "src/B.cs::Port",
        ),
        (
            {
                "a.py": "class Real: ...\n",
                "b.py": "class Port: ...\n",
                "child.py": "from a import Real as Port\nfrom b import *\n\n\nclass Child(Port): ...\n",
            },
            "b.py::Port",
        ),
        (
            {
                "a.py": "class Real: ...\n\n\nfrom fast import *\n",
                "child.py": "from a import Real as Port\n\n\nclass Child(Port): ...\n",
            },
            None,
        ),
        (
            {
                "a.py": "class Real: ...\n",
                "child.py": "from a import Real as Port\n\nPort = object if __debug__ else Port\n\n\n"
                "class Child(Port): ...\n",
            },
            None,
        ),
        (
            {
                "a.py": "import functools\n\n\n@functools.total_ordering\nclass Real: ...\n",
                "b.py": "class Port: ...\n",
                "child.py": "from a import Real as Port\n\n\nclass Child(Port): ...\n",
            },
            "a.py::Real",
        ),
        (
            {
                "src/A.cs": "namespace A;\npublic class Real {}\n",
                "src/P.cs": "namespace B;\npublic class Parent {\n  public class Port {}\n}\n",
                "src/Child.cs": "using Port = A.Real;\nnamespace B;\npublic class Outer : Parent {\n"
                "  public class Child : Port {}\n}\n",
            },
            "src/P.cs::Parent::Port",
        ),
    ],
    ids=[
        "own-type-below", "value-below", "export-star", "same-line", "default-as", "csharp-inner-namespace",
        "csharp-generic", "php-global-class", "php-two-namespaces", "php-function-of-the-name",
        "export-star-spaced", "typescript-namespace", "python-exporter-rebinds", "python-import-below",
        "python-class-body", "csharp-arity", "python-own-type-above", "python-optional-import",
        "python-other-import", "csharp-own-namespace", "python-either", "python-subscript",
        "typescript-default-beside-star", "csharp-generic-of-the-alias-name",
        "python-star-below", "python-exporter-star-below", "python-other-value", "python-decorated",
        "csharp-inherited-nested-type",
    ],
)
def test_where_the_alias_stands_decides(
    tmp_path: Path, files: dict[str, str], linked: str | None
) -> None:
    parents = {parent for child, parent in _parents(tmp_path, files) if child.endswith("::Child")}
    assert parents == ({linked} if linked else set())


def test_a_second_declaration_in_the_tests_keeps_the_autoloaded_parent(tmp_path: Path) -> None:
    parents = _parents(
        tmp_path,
        {
            "composer.json": '{"autoload": {"psr-4": {"App\\\\": "app/"}}}',
            "app/Http/Controller.php": _PHP_CONTROLLER,
            "tests/fixtures/Http/Controller.php": _PHP_CONTROLLER,
            "app/Api/Api.php": "<?php\nnamespace App\\Api;\nuse App\\Http\\Controller;\n"
            "class Api extends Controller {}\n",
        },
    )
    assert parents == {("app/Api/Api.php::Api", "app/Http/Controller.php::Controller")}


@pytest.mark.parametrize(
    ("alias", "kind", "edge_type"),
    [("Port", "interface", "implements"), ("IParent", "class", "extends")],
)
def test_a_csharp_edge_is_of_the_kind_the_alias_hides(
    tmp_path: Path, alias: str, kind: str, edge_type: str
) -> None:
    files = {
        "src/Real.cs": f"namespace A;\npublic {kind} Real {{}}\n",
        "src/Child.cs": f"using {alias} = A.Real;\nnamespace B;\npublic class Child : {alias} {{}}\n",
    }
    for rel, text in files.items():
        (tmp_path / rel).parent.mkdir(exist_ok=True)
        (tmp_path / rel).write_text(text, encoding="utf-8")
    parser, builder = ASTParser(), GraphBuilder(repo_path=tmp_path)
    for fi in FileTraverser(tmp_path).traverse():
        builder.add_file(parser.parse_file(fi, Path(fi.abs_path).read_bytes()))
    edge = builder.build().get_edge_data("src/Child.cs::Child", "src/Real.cs::Real")
    assert edge is not None and edge["edge_type"] == edge_type


def test_a_php_class_is_named_in_any_case(tmp_path: Path) -> None:
    parents = _parents(
        tmp_path,
        {
            "app/Http/Controller.php": _PHP_CONTROLLER,
            "app/Api/Api.php": "<?php\nnamespace App\\Api;\nuse App\\HTTP\\CONTROLLER as Port;\n"
            "class Api extends Port {}\n",
        },
    )
    assert parents == {("app/Api/Api.php::Api", "app/Http/Controller.php::Controller")}


def test_a_class_at_the_top_is_imported_and_not_the_nested_one_of_its_name(tmp_path: Path) -> None:
    parents = _parents(
        tmp_path,
        {
            "a.py": "class Box:\n    class Real: ...\n\n\nclass Real: ...\n",
            "child.py": "from a import Real as Port\n\n\nclass Child(Port): ...\n",
        },
    )
    assert parents == {("child.py::Child", "a.py::Real")}


def test_a_type_of_a_file_without_a_parse_is_no_parent(tmp_path: Path) -> None:
    child = tmp_path / "Child.cs"
    child.write_text("using Port = A.Real;\nclass Child : Port {}\n", encoding="utf-8")
    fi = next(iter(FileTraverser(tmp_path).traverse()))
    parsed = ASTParser().parse_file(fi, child.read_bytes())
    parents = ImportedParents({"Child.cs": parsed}, {"Real": ["Gone.cs::Real"]})
    assert parents.parent("Child.cs", parsed.heritage[0], "Child.cs::Child") == (True, None)


def test_a_default_import_keeps_the_name_the_file_gives_it(tmp_path: Path) -> None:
    parents = _parents(
        tmp_path,
        {
            "src/base.ts": "export default class Base { run() {} }\n",
            "src/child.ts": "import Base from './base';\nexport class Child extends Base {}\n",
        },
    )
    assert parents == {("src/child.ts::Child", "src/base.ts::Base")}


def test_a_renamed_barrel_export_is_not_a_type_of_the_alias_name(tmp_path: Path) -> None:
    """The barrel declares another type under the alias, which the import does not name."""
    parents = _parents(
        tmp_path,
        {
            "src/base.ts": "export class Real {}\n",
            "src/barrel.ts": "export { Real as Mailer } from './base';\nexport class Port {}\n",
            "src/child.ts": "import { Mailer as Port } from './barrel';\n"
            "export class Mailer extends Port {}\n",
        },
    )
    assert parents == set()


def test_a_rename_inside_another_function_does_not_reach_the_class(tmp_path: Path) -> None:
    parents = _parents(
        tmp_path,
        {
            "contracts.py": "class Mailer: ...\n",
            "base.py": "class Port: ...\n",
            "child.py": "from base import *\n\n\ndef helper():\n"
            "    from contracts import Mailer as Port\n\n    return Port\n\n\n"
            "class Child(Port): ...\n",
        },
    )
    assert parents == {("child.py::Child", "base.py::Port")}


def test_a_renamed_parent_beside_a_class_of_the_file(tmp_path: Path) -> None:
    files = {
        "a.py": "class Real: ...\n",
        "b.py": "class Port: ...\n",
        "child.py": "from a import Real as Port\n\n\nclass Mix: ...\n\n\nclass Child(Mix, Port): ...\n",
    }
    assert _parents(tmp_path, files) == {
        ("child.py::Child", "child.py::Mix"),
        ("child.py::Child", "a.py::Real"),
    }


def test_a_relative_import_renames_a_parent(tmp_path: Path) -> None:
    files = {
        "app/__init__.py": "class Base: ...\n",
        "app/a.py": "class Real: ...\n",
        "app/b.py": "class Port: ...\n\n\nclass Root: ...\n",
        "app/child.py": "from . import Base as Root\nfrom .a import Real as Port\n\n\n"
        "class Child(Root, Port): ...\n",
    }
    assert _parents(tmp_path, files) == {("app/child.py::Child", "app/a.py::Real")}


def test_a_base_nobody_can_read_is_no_import(tmp_path: Path) -> None:
    child = "from b import Item\n\n\nclass Child((lambda: 1)[Item], [Item][0], {}[Item]): ...\n"
    assert _parents(tmp_path, {"b.py": "class Item: ...\n", "child.py": child}) == set()

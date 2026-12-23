from __future__ import annotations

from datetime import datetime
from pathlib import Path

import pytest

from repowise.core.ingestion.call_resolver import (
    PRODUCTION_RETURN_TYPE_CHAIN_LANGUAGES,
    CallResolver,
)
from repowise.core.ingestion.models import FileInfo, ParsedFile
from repowise.core.ingestion.parser import parse_file


def _parse(tmp_path: Path, path: str, language: str, source: str) -> dict[str, ParsedFile]:
    absolute = tmp_path / path
    absolute.write_text(source, encoding="utf-8")
    info = FileInfo(
        path=path,
        abs_path=str(absolute),
        language=language,  # type: ignore[arg-type]
        size_bytes=len(source),
        git_hash="",
        last_modified=datetime.now(),
        is_test=False,
        is_config=False,
        is_api_contract=False,
        is_entry_point=False,
    )
    return {path: parse_file(info, source.encode())}


@pytest.mark.parametrize(
    ("path", "language", "source", "outer", "expected_type"),
    [
        (
            "Example.java",
            "java",
            "class Product { void run() {} }\nclass Wrong { void run() {} }\n"
            "class Use {\n Product make() { return new Product(); }\n void go() { make().run(); }\n}",
            "run",
            "Product",
        ),
        (
            "example.cpp",
            "cpp",
            "template<typename T> struct future { T get() {} };\n"
            "struct Wrong { int get() {} };\n"
            "future<int> make() { return {}; }\nvoid use() { make().get(); }",
            "get",
            "future",
        ),
        (
            "Example.cs",
            "csharp",
            "class Product { public void Run() {} }\nclass Wrong { public void Run() {} }\n"
            "class Use {\n Product Make() { return new Product(); }\n void Go() { Make().Run(); }\n}",
            "Run",
            "Product",
        ),
        (
            "example.ts",
            "typescript",
            "class Product { run() {} }\nclass Wrong { run() {} }\n"
            "function make(): Product { return new Product(); }\nfunction use() { make().run(); }",
            "run",
            "Product",
        ),
    ],
)
def test_return_type_chain_retargets_to_declared_type(
    tmp_path: Path,
    path: str,
    language: str,
    source: str,
    outer: str,
    expected_type: str,
) -> None:
    parsed = _parse(tmp_path, path, language, source)
    call = next(
        c
        for c in parsed[path].calls
        if c.target_name == outer and getattr(c, "receiver_call", None)
    )

    control = CallResolver(
        parsed, {}, repo_path=str(tmp_path), return_type_chain_languages=frozenset()
    )
    treatment = CallResolver(
        parsed, {}, repo_path=str(tmp_path), return_type_chain_languages=frozenset({language})
    )
    before = control.resolve_file(path, [call])
    after = treatment.resolve_file(path, [call])

    # C# has an engine, which types every chain itself.
    origin = "type_engine" if language == "csharp" else "return_type_"
    assert language == "csharp" or not any(edge.origin.startswith(origin) for edge in before)
    assert len(after) == 1
    assert after[0].callee_id.endswith(f"::{expected_type}::{outer}")
    assert after[0].origin.startswith(origin)


def test_java_unknown_member_gets_no_bare_name_edge(tmp_path: Path) -> None:
    source = (
        "class Product {} class Wrong { void run() {} } "
        "class Use { Product make() { return new Product(); } void go() { make().run(); } }"
    )
    parsed = _parse(tmp_path, "Example.java", "java", source)
    call = next(
        c
        for c in parsed["Example.java"].calls
        if c.target_name == "run" and getattr(c, "receiver_call", None)
    )

    before = CallResolver(parsed, {}, return_type_chain_languages=frozenset()).resolve_file(
        "Example.java", [call]
    )
    after = CallResolver(parsed, {}, return_type_chain_languages=frozenset({"java"})).resolve_file(
        "Example.java", [call]
    )

    assert before == []
    assert after == []


def test_java_ambiguous_overload_return_gets_no_edge(tmp_path: Path) -> None:
    source = (
        "class First { void run() {} }\nclass Second { void run() {} }\n"
        "class Factory {\n First make(int value) { return new First(); }\n"
        " Second make(String value) { return new Second(); }\n}\n"
        "class Use { void go() { new Factory().make(1).run(); } }\n"
    )
    parsed = _parse(tmp_path, "Example.java", "java", source)
    call = next(
        c
        for c in parsed["Example.java"].calls
        if c.target_name == "run" and getattr(c, "receiver_call", None) and c.line == 7
    )

    before = CallResolver(parsed, {}, return_type_chain_languages=frozenset()).resolve_file(
        "Example.java", [call]
    )
    after = CallResolver(parsed, {}, return_type_chain_languages=frozenset({"java"})).resolve_file(
        "Example.java", [call]
    )

    assert before == after == []


def test_cpp_future_get_can_refuse_a_bare_name_fallback(tmp_path: Path) -> None:
    source = (
        "template<typename T> struct future {}; struct Wrong { int get() {} }; "
        "future<int> make() { return {}; } void use() { make().get(); }"
    )
    parsed = _parse(tmp_path, "example.cpp", "cpp", source)
    call = next(
        c
        for c in parsed["example.cpp"].calls
        if c.target_name == "get" and getattr(c, "receiver_call", None)
    )

    before = CallResolver(parsed, {}, return_type_chain_languages=frozenset()).resolve_file(
        "example.cpp", [call]
    )
    after = CallResolver(parsed, {}, return_type_chain_languages=frozenset({"cpp"})).resolve_file(
        "example.cpp", [call]
    )

    assert len(before) == 1
    assert after == []


@pytest.mark.parametrize(
    ("language", "product_source", "use_source", "outer"),
    [
        (
            "csharp",
            "class Product { public void Run() {} }",
            "class Use { Product Make() { return new Product(); } void Go() { Make().Run(); } }",
            "Run",
        ),
        (
            "typescript",
            "export class Product { run() {} }",
            "function make(): Product { return null as any; } function use() { make().run(); }",
            "run",
        ),
    ],
)
def test_unbound_global_return_type_preserves_legacy_fallback(
    tmp_path: Path,
    language: str,
    product_source: str,
    use_source: str,
    outer: str,
) -> None:
    extension = "cs" if language == "csharp" else "ts"
    parsed = {}
    parsed.update(_parse(tmp_path, f"Product.{extension}", language, product_source))
    parsed.update(_parse(tmp_path, f"Use.{extension}", language, use_source))
    use_path = f"Use.{extension}"
    call = next(
        c
        for c in parsed[use_path].calls
        if c.target_name == outer and getattr(c, "receiver_call", None)
    )

    before = CallResolver(parsed, {}, return_type_chain_languages=frozenset()).resolve_file(
        use_path, [call]
    )
    after = CallResolver(
        parsed, {}, return_type_chain_languages=frozenset({language})
    ).resolve_file(use_path, [call])

    assert after == before


def test_only_audited_lanes_are_enabled_by_default() -> None:
    assert (
        frozenset({"apex", "cpp", "dart", "go", "java", "kotlin", "python", "rust", "typescript"})
        == PRODUCTION_RETURN_TYPE_CHAIN_LANGUAGES
    )


def test_module_level_chain_keeps_structural_receiver(tmp_path: Path) -> None:
    source = (
        "class Product { run() {} }\n"
        "function make(): Product { return new Product(); }\n"
        "make().run();\n"
    )
    parsed = _parse(tmp_path, "example.ts", "typescript", source)
    call = next(
        c
        for c in parsed["example.ts"].calls
        if c.target_name == "run" and getattr(c, "receiver_call", None)
    )

    result = CallResolver(
        parsed, {}, return_type_chain_languages=frozenset({"typescript"})
    ).resolve_file("example.ts", [call])

    assert result[0].caller_id == "example.ts::__module__"
    assert result[0].callee_id.endswith("::Product::run")


def _python_chain_edges(tmp_path: Path, use_source: str) -> set[tuple[int, str]]:
    (tmp_path / "jobs").mkdir()
    (tmp_path / "app").mkdir()
    parsed = {}
    parsed.update(
        _parse(
            tmp_path,
            "jobs/confirm.py",
            "python",
            "def resolve(key):\n    return key\n\n\nclass Job:\n    def start(self):\n        pass\n",
        )
    )
    parsed.update(_parse(tmp_path, "app/run.py", "python", use_source))
    for imported in parsed["app/run.py"].imports:
        imported.resolved_file = "jobs/confirm.py"
        for binding in imported.bindings:
            binding.source_file = "jobs/confirm.py"
    imports = {"jobs/confirm.py": set(), "app/run.py": {"jobs/confirm.py"}}
    resolver = CallResolver(parsed, imports, repo_path=str(tmp_path))
    calls = parsed["app/run.py"].calls
    return {(e.line, e.callee_id) for e in resolver.resolve_file("app/run.py", calls)}


def test_python_chain_on_a_call_result_never_binds_a_module_function(tmp_path: Path) -> None:
    edges = _python_chain_edges(
        tmp_path,
        "import json\nfrom pathlib import Path\n"
        "root = Path(__file__).resolve()\n"
        "data = json.loads('1').resolve()\n"
        "name = str(root).resolve()\n",
    )

    assert edges == set()


def test_python_chain_reads_what_the_call_hands_back(tmp_path: Path) -> None:
    # ``make(1)`` is a number, and the only ``start`` here is a job's.
    edges = _python_chain_edges(tmp_path, "def make(x):\n    return x\n\nmake(1).start()\n")

    assert edges == {(4, "app/run.py::make")}


def test_python_chain_on_a_repo_function_may_reach_a_module_function(tmp_path: Path) -> None:
    # A lazy module accessor hands back a module, whose functions are its attributes.
    edges = _python_chain_edges(
        tmp_path,
        "def _lazy():\n    from jobs import confirm\n    return confirm\n\n_lazy().resolve(1)\n",
    )

    assert (5, "jobs/confirm.py::resolve") in edges


def _java_chain_call(parsed: dict[str, ParsedFile], path: str, outer: str):
    return next(
        c
        for c in parsed[path].calls
        if c.target_name == outer and getattr(c, "receiver_call", None)
    )


def test_java_external_chain_head_refuses_a_bare_name_fallback(tmp_path: Path) -> None:
    """`Duration.ofSeconds(3).toNanos()` is not a call to whatever declares toNanos.

    Java has no extension methods, so an external receiver type implies an
    external callee. That makes the bare-name answer disproved rather than
    merely unevidenced, which is what lets the tier refuse the site outright.
    """
    source = (
        "import java.time.Duration;\n"
        "class Expiry { long toNanos() { return 0; } }\n"
        "class Use { long go() { return Duration.ofSeconds(3).toNanos(); } }\n"
    )
    parsed = _parse(tmp_path, "Example.java", "java", source)
    call = _java_chain_call(parsed, "Example.java", "toNanos")

    before = CallResolver(parsed, {}, repo_path=str(tmp_path)).resolve_file(
        "Example.java", [call]
    )
    assert before == []


def test_java_external_chain_head_is_exempt_when_the_file_rebinds_the_name(
    tmp_path: Path,
) -> None:
    """A file importing the repository's own `Duration` means that one.

    The same call in the same table entry, differing only in the import, which
    is the claim stated as a test rather than as prose. Java imports resolve to
    repository files, so the file's import list is what separates the two.
    """
    own = (
        "package a;\npublic class Duration {\n"
        " public static Duration ofSeconds(int s) { return null; }\n"
        " public long toNanos() { return 0; } }\n"
    )
    use = (
        "package b;\nimport a.Duration;\n"
        "class Use { long go() { return Duration.ofSeconds(3).toNanos(); } }\n"
    )
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    parsed = {}
    parsed.update(_parse(tmp_path, "a/Duration.java", "java", own))
    parsed.update(_parse(tmp_path, "b/Use.java", "java", use))
    # Stands in for the import-resolution phase, which unit tests do not run.
    for imp in parsed["b/Use.java"].imports:
        imp.resolved_file = "a/Duration.java"
    call = _java_chain_call(parsed, "b/Use.java", "toNanos")

    resolved = CallResolver(
        parsed,
        {"b/Use.java": {"a/Duration.java"}},
        repo_path=str(tmp_path),
        return_type_chain_languages=frozenset({"java"}),
    ).resolve_file("b/Use.java", [call])
    assert len(resolved) == 1
    assert resolved[0].callee_id.endswith("::Duration::toNanos")


def test_a_table_admits_only_its_own_lane(tmp_path: Path) -> None:
    """The table reaches the tier; it does not switch on the inferred lane too.

    Without this, adding a table to a language would silently enable return-type
    inference over every chained site it has, which is a different and much
    larger population than the one measured.
    """
    source = (
        "class Product { void run() {} }\nclass Wrong { void run() {} }\n"
        "class Use {\n Product make() { return new Product(); }\n"
        " void go() { make().run(); }\n}\n"
    )
    parsed = _parse(tmp_path, "Example.java", "java", source)
    call = _java_chain_call(parsed, "Example.java", "run")

    resolved = CallResolver(
        parsed, {}, repo_path=str(tmp_path), return_type_chain_languages=frozenset()
    ).resolve_file("Example.java", [call])
    assert not any(edge.origin.startswith("return_type_") for edge in resolved)


def test_java_is_the_only_language_carrying_a_chain_head_table() -> None:
    """The no-op-elsewhere argument, enforced rather than remembered."""
    from repowise.core.ingestion.languages.registry import REGISTRY

    populated = {
        spec.tag for spec in REGISTRY.all_specs() if spec.external_return_types
    }
    assert populated == {"java"}


def test_java_external_chain_head_is_exempt_when_the_repo_declares_the_name(
    tmp_path: Path,
) -> None:
    """A same-package repository type needs no import, so the import list misses it.

    The table records the JDK's return type, which is the wrong answer for a
    repository type whose factory returns something else, so refusing on it
    would drop a correct edge. Any repo-declared receiver name is exempted.
    """
    own = "package a;\nclass Duration { static Duration ofSeconds(int s) { return null; }\n long toNanos() { return 0; } }\n"
    use = "package a;\nclass Use { long go() { return Duration.ofSeconds(3).toNanos(); } }\n"
    (tmp_path / "a").mkdir()
    parsed = {}
    parsed.update(_parse(tmp_path, "a/Duration.java", "java", own))
    parsed.update(_parse(tmp_path, "a/Use.java", "java", use))
    call = _java_chain_call(parsed, "a/Use.java", "toNanos")

    resolved = CallResolver(
        parsed, {}, repo_path=str(tmp_path), return_type_chain_languages=frozenset({"java"})
    ).resolve_file("a/Use.java", [call])
    assert len(resolved) == 1
    assert resolved[0].callee_id.endswith("::Duration::toNanos")


def _go_packages(tmp_path: Path, files: dict[str, str]) -> dict[str, ParsedFile]:
    parsed: dict[str, ParsedFile] = {}
    for path, source in files.items():
        (tmp_path / path).parent.mkdir(parents=True, exist_ok=True)
        parsed.update(_parse(tmp_path, path, "go", source))
    # Stands in for the import-resolution phase, which unit tests do not run.
    for imp in parsed["cmd/run.go"].imports:
        imp.resolved_file = "logging/log.go"
    return parsed


def _go_chain(parsed: dict[str, ParsedFile], outer: str):
    return next(
        c for c in parsed["cmd/run.go"].calls if c.target_name == outer and c.receiver_call
    )


_GO_CALLER = (
    'package cmd\n\nimport "example.com/m/logging"\n\n'
    "func run(e error) {\n\tlogging.Error().Err(e)\n}\n"
)


def test_go_chain_on_an_external_return_type_refuses_the_bare_name(tmp_path: Path) -> None:
    """`logging.Error().Err(e)` calls zerolog's `Err`, not the package's own `Err`.

    The imported package declares an unrelated `Err` function, which the
    import-scoped bare-name tier used to bind the chained call to.
    """
    parsed = _go_packages(
        tmp_path,
        {
            "logging/log.go": (
                'package logging\n\nimport "github.com/rs/zerolog"\n\n'
                "func Error() *zerolog.Event { return nil }\n\n"
                "func Err(err error) *zerolog.Event { return nil }\n"
            ),
            "cmd/run.go": _GO_CALLER,
        },
    )
    call = _go_chain(parsed, "Err")
    assert call.receiver_call.receiver_name == "logging"
    imports = {"cmd/run.go": {"logging/log.go"}}

    before = CallResolver(
        parsed, imports, repo_path=str(tmp_path), return_type_chain_languages=frozenset()
    ).resolve_file("cmd/run.go", [call])
    after = CallResolver(parsed, imports, repo_path=str(tmp_path)).resolve_file(
        "cmd/run.go", [call]
    )

    # Without the lane only the inner call is known: a repo function, which may
    # hand back a package, so the bare name stays.
    assert [edge.callee_id for edge in before] == ["logging/log.go::Err"]
    assert after == []


_GO_ENGINE = (
    'package web\n\nimport "net/http"\n\ntype Engine struct{}\n\n'
    "func (e *Engine) ServeHTTP(w http.ResponseWriter, r *http.Request) {}\n"
)


def _go_web_chain(tmp_path: Path, caller: str, outer: str) -> list[str]:
    """Callee ids of the chained call *outer* in ``web/use.go``, one package with ``Engine``."""
    (tmp_path / "web").mkdir(exist_ok=True)
    parsed = {}
    parsed.update(_parse(tmp_path, "web/engine.go", "go", _GO_ENGINE))
    parsed.update(_parse(tmp_path, "web/use.go", "go", caller))
    call = next(c for c in parsed["web/use.go"].calls if c.target_name == outer and c.receiver_call)
    resolver = CallResolver(parsed, {}, repo_path=str(tmp_path))
    return [edge.callee_id for edge in resolver.resolve_file("web/use.go", [call])]


def test_go_chain_on_a_library_call_is_not_a_repo_method(tmp_path: Path) -> None:
    """``http.FileServer(fs).ServeHTTP(w, r)`` is the library handler's method, not the
    package's one ``ServeHTTP``: a chain on a library call keeps no bare-name edge."""
    caller = (
        'package web\n\nimport "net/http"\n\n'
        "func serve(fs http.FileSystem, w http.ResponseWriter, r *http.Request) {\n"
        "\thttp.FileServer(fs).ServeHTTP(w, r)\n}\n"
    )
    assert _go_web_chain(tmp_path, caller, "ServeHTTP") == []


def test_go_chain_on_a_repo_function_value_keeps_the_bare_name(tmp_path: Path) -> None:
    """``engine()`` calls a function value the package declares, so its result may be the
    package's ``Engine`` and the bare name stays (the lane cannot type a variable)."""
    caller = (
        'package web\n\nimport (\n\t"net/http"\n\t"sync"\n)\n\n'
        "var engine = sync.OnceValue(func() *Engine { return &Engine{} })\n\n"
        "func serve(w http.ResponseWriter, r *http.Request) {\n\tengine().ServeHTTP(w, r)\n}\n"
    )
    assert _go_web_chain(tmp_path, caller, "ServeHTTP") == ["web/engine.go::Engine::ServeHTTP"]


def test_go_chain_on_a_variable_holding_a_library_function_is_not_a_repo_method(
    tmp_path: Path,
) -> None:
    """``var h = http.NotFoundHandler``: ``h()`` returns the library's handler."""
    caller = (
        'package web\n\nimport "net/http"\n\n'
        "var h = http.NotFoundHandler\n\n"
        "func serve(w http.ResponseWriter, r *http.Request) {\n\th().ServeHTTP(w, r)\n}\n"
    )
    assert _go_web_chain(tmp_path, caller, "ServeHTTP") == []


def test_go_chain_on_a_repository_return_type_binds_its_method(tmp_path: Path) -> None:
    """The same shape over a type the repository declares resolves to that type's method."""
    parsed = _go_packages(
        tmp_path,
        {
            "logging/log.go": (
                "package logging\n\ntype Event struct{}\n\n"
                "func (e *Event) Err(err error) *Event { return e }\n\n"
                "func Error() *Event { return &Event{} }\n\n"
                "func Err(err error) *Event { return nil }\n"
            ),
            "cmd/run.go": _GO_CALLER,
        },
    )
    call = _go_chain(parsed, "Err")

    resolved = CallResolver(
        parsed, {"cmd/run.go": {"logging/log.go"}}, repo_path=str(tmp_path)
    ).resolve_file("cmd/run.go", [call])

    assert len(resolved) == 1
    assert resolved[0].callee_id == "logging/log.go::Event::Err"
    assert resolved[0].origin.startswith("return_type_")


def test_go_external_return_type_does_not_bind_a_same_named_repo_type(tmp_path: Path) -> None:
    """`*zerolog.Event` is not the repository's own `Event` in an unrelated package.

    Go types are package-scoped, so a repository-wide match on the bare type
    name is a coincidence rather than a binding, the same as java's.
    """
    parsed = _go_packages(
        tmp_path,
        {
            "logging/log.go": (
                'package logging\n\nimport "github.com/rs/zerolog"\n\n'
                "func Error() *zerolog.Event { return nil }\n"
            ),
            "audit/event.go": (
                "package audit\n\ntype Event struct{}\n\n"
                "func (e *Event) Err(err error) *Event { return e }\n"
            ),
            "cmd/run.go": _GO_CALLER,
        },
    )
    call = _go_chain(parsed, "Err")

    resolved = CallResolver(
        parsed, {"cmd/run.go": {"logging/log.go"}}, repo_path=str(tmp_path)
    ).resolve_file("cmd/run.go", [call])

    assert resolved == []


_GO_BUILDER = (
    "package m\n\ntype Builder struct{}\n\n"
    "func NewReport(a string) *Builder { return &Builder{} }\n"
    "func MakeValue() Builder { return Builder{} }\n"
    "func (b *Builder) WithPhase(p int) *Builder { return b }\n"
    "func (b Builder) WithClosest(s string) *Builder { return &b }\n"
    "func (b *Builder) Next() Builder { return *b }\n"
    "func (b *Builder) Build() int { return 1 }\n"
)


def _go_builder_edges(tmp_path: Path, test_body: str, extra: dict[str, str] | None = None):
    files = {"m/builder.go": _GO_BUILDER, "m/builder_test.go": f"package m\n\n{test_body}\n"}
    files.update(extra or {})
    parsed: dict[str, ParsedFile] = {}
    for path, source in files.items():
        (tmp_path / path).parent.mkdir(parents=True, exist_ok=True)
        parsed.update(_parse(tmp_path, path, "go", source))
    calls = parsed["m/builder_test.go"].calls
    imports = {path: set() for path in parsed}
    resolved = CallResolver(parsed, imports, repo_path=str(tmp_path)).resolve_file(
        "m/builder_test.go", calls
    )
    return sorted(edge.callee_id for edge in resolved)


def test_go_builder_chain_from_a_constructor_types_every_link(tmp_path: Path) -> None:
    """The type and its methods sit in another file of the package, as with a test file."""
    edges = _go_builder_edges(
        tmp_path,
        'func TestX() {\n\tNewReport("a").\n\t\tWithPhase(3).\n\t\tWithClosest("x").Build()\n}',
    )
    assert edges == [
        "m/builder.go::Builder::Build",
        "m/builder.go::Builder::WithClosest",
        "m/builder.go::Builder::WithPhase",
        "m/builder.go::NewReport",
    ]


def test_go_chain_from_a_method_returning_its_own_type(tmp_path: Path) -> None:
    edges = _go_builder_edges(
        tmp_path, "func TestX(b *Builder) {\n\tb.WithPhase(1).WithPhase(2).Build()\n}"
    )
    assert "m/builder.go::Builder::Build" in edges
    assert "m/builder.go::Builder::WithPhase" in edges


def test_go_chain_types_through_value_and_pointer_receivers(tmp_path: Path) -> None:
    edges = _go_builder_edges(
        tmp_path, 'func TestX() {\n\tMakeValue().WithClosest("a").Next().Build()\n}'
    )
    assert "m/builder.go::Builder::WithClosest" in edges
    assert "m/builder.go::Builder::Next" in edges
    assert "m/builder.go::Builder::Build" in edges


def test_go_builder_chain_on_an_external_type_still_refuses_the_bare_name(
    tmp_path: Path,
) -> None:
    edges = _go_builder_edges(
        tmp_path,
        "func TestX() {\n\tWrap().WithPhase(3).Build()\n}",
        {
            "m/ext.go": (
                'package m\n\nimport "github.com/rs/zerolog"\n\n'
                "func Wrap() *zerolog.Event { return nil }\n"
            )
        },
    )
    assert "m/builder.go::Builder::WithPhase" not in edges


# A fluent C# API: every link returns an interface, and most links are
# extension methods on it or on an interface it extends.
_FLUENT_SYNTAX = (
    "public interface IValidator {}\n"
    "public interface IRuleBuilder<T, out TProperty> {\n"
    "  IRuleBuilderOptions<T, TProperty> SetValidator(IValidator validator);\n}\n"
    "public interface IRuleBuilderInitial<T, out TProperty> : IRuleBuilder<T, TProperty> {}\n"
    "public interface IRuleBuilderOptions<T, out TProperty> : IRuleBuilder<T, TProperty> {}\n"
)
_FLUENT_EXTENSIONS = (
    "public static class Rules {\n"
    "  public static IRuleBuilderOptions<T, P> Must<T, P>"
    "(this IRuleBuilder<T, P> rule, Func<P, bool> check) { return null; }\n"
    "  public static IRuleBuilderOptions<T, P> WithMessage<T, P>"
    "(this IRuleBuilderOptions<T, P> rule, string text) { return rule; }\n"
    "  public static IRuleBuilderOptions<T, P> WithMessage<T, P>"
    "(this IRuleBuilderOptions<T, P> rule, string text, int code, bool log) { return rule; }\n"
    "  public static IRuleBuilderOptions<T, P> When<T, P>"
    "(this IRuleBuilderOptions<T, P> rule, Func<T, bool> check) { return rule; }\n"
    "}\n"
)
_FLUENT_BASE = (
    "public abstract class AbstractValidator<T> {\n"
    "  public IRuleBuilderInitial<T, P> RuleFor<P>(Func<T, P> pick) { return null; }\n"
    "  public void When(Func<T, bool> check, Action body) {}\n"
    "  public void WithMessage(string text) {}\n}\n"
)
_FLUENT_HERITAGE = {
    "Syntax.cs::IRuleBuilderInitial": {"Syntax.cs::IRuleBuilder"},
    "Syntax.cs::IRuleBuilderOptions": {"Syntax.cs::IRuleBuilder"},
    "Validator.cs::ModelValidator": {"Base.cs::AbstractValidator"},
}


def _csharp_chain_edges(
    tmp_path: Path, body: str, extra: dict[str, str] | None = None
) -> dict[tuple[str, int | None], tuple[str, str]]:
    """``{(method, argument count): (callee id, origin)}`` for a validator body."""
    files = {
        "Syntax.cs": _FLUENT_SYNTAX,
        "Rules.cs": _FLUENT_EXTENSIONS,
        "Base.cs": _FLUENT_BASE,
        "Validator.cs": (
            "public class ModelValidator : AbstractValidator<Model> {\n"
            "  public ModelValidator() { " + body + " }\n}\n"
        ),
        **(extra or {}),
    }
    parsed: dict[str, ParsedFile] = {}
    for path, source in files.items():
        parsed.update(_parse(tmp_path, path, "csharp", source))
    resolver = CallResolver(parsed, {}, repo_path=str(tmp_path), heritage_parents=_FLUENT_HERITAGE)
    edges = {}
    for call in parsed["Validator.cs"].calls:
        for edge in resolver.resolve_file("Validator.cs", [call]):
            edges[(call.target_name, call.argument_count)] = (edge.callee_id, edge.origin)
    return edges


def test_csharp_chain_binds_the_extensions_its_links_return(tmp_path: Path) -> None:
    """`RuleFor(..).Must(..).WithMessage(..).When(..)` is extension after extension.

    `When` used to bind to the validator's own inherited `When`, as if the call
    had no receiver. `Must` extends the interface `RuleFor`'s result inherits,
    and `When` is typed from `WithMessage`'s result: read with no receiver,
    that link would be the validator's own void `WithMessage`.
    """
    edges = _csharp_chain_edges(
        tmp_path, 'RuleFor(x => x.Text).Must(t => t != null).WithMessage("m").When(m => true);'
    )

    assert edges[("Must", 1)][0] == "Rules.cs::Rules::Must"
    assert edges[("WithMessage", 1)][0] == "Rules.cs::Rules::WithMessage#2"
    assert edges[("When", 1)] == ("Rules.cs::Rules::When", "type_engine")


def test_csharp_chain_binds_an_inherited_interface_member(tmp_path: Path) -> None:
    edges = _csharp_chain_edges(tmp_path, "RuleFor(x => x.Child).SetValidator(null);")

    assert edges[("SetValidator", 1)] == (
        "Syntax.cs::IRuleBuilder::SetValidator",
        "type_engine",
    )


def test_csharp_chain_narrows_to_the_overload_its_arguments_select(tmp_path: Path) -> None:
    edges = _csharp_chain_edges(
        tmp_path, 'RuleFor(x => x.Text).Must(t => true).WithMessage("m", 7, true);'
    )

    assert edges[("WithMessage", 3)][0] == "Rules.cs::Rules::WithMessage#4"


def test_csharp_chain_on_a_repository_type_without_the_member_refuses(tmp_path: Path) -> None:
    """A known head type with no such member is not a call on `this`."""
    edges = _csharp_chain_edges(
        tmp_path,
        "Plain.Make().When(m => true, null);",
        {"Plain.cs": "public class Plain { public static Plain Make() { return null; } }\n"},
    )

    assert ("When", 2) not in edges


def test_csharp_chain_on_a_type_with_an_external_base_makes_no_edge(tmp_path: Path) -> None:
    """The external base declares the member, no other type of the repo does."""
    edges = _csharp_chain_edges(
        tmp_path,
        "Plain.Make().Flush();",
        {
            "Plain.cs": (
                "public class Plain : Stream { public static Plain Make() { return null; } }\n"
                "public class Sink { public void Flush() {} }\n"
            )
        },
    )

    assert ("Flush", 0) not in edges


def test_csharp_chain_on_a_builtin_type_refuses(tmp_path: Path) -> None:
    edges = _csharp_chain_edges(
        tmp_path,
        "Store.Load().ConfigureAwait(false);",
        {
            "Store.cs": (
                "public class Store { public static Task<int> Load() { return null; }\n"
                "  public void ConfigureAwait(bool flag) {} }\n"
            )
        },
    )

    assert ("ConfigureAwait", 1) not in edges


def test_csharp_chain_on_a_type_parameter_keeps_the_fallback(tmp_path: Path) -> None:
    """`TBuilder` is no type the repository declares; its members are its constraint's.

    Nothing proves the bare-name answer wrong, so the fallback still runs.
    """
    edges = _csharp_chain_edges(
        tmp_path,
        "Builder.Create().Add().Build();",
        {
            "Builder.cs": (
                "public class Builder { public static Builder Create() { return null; }\n"
                "  public object Build() { return null; } }\n"
                "public static class BuilderExtensions {\n"
                "  public static TBuilder Add<TBuilder>(this TBuilder builder) { return builder; }\n}\n"
            )
        },
    )

    assert edges[("Build", 0)][0] == "Builder.cs::Builder::Build"


def test_csharp_chain_links_that_name_each_other_end_unresolved(tmp_path: Path) -> None:
    """Two chains on one line whose links key onto each other cannot recurse."""
    edges = _csharp_chain_edges(tmp_path, "var a = First().Second(); var b = Second().First();")

    assert edges == {}


def test_csharp_chain_link_whose_declarations_disagree_has_no_type(tmp_path: Path) -> None:
    """Two same-arity `Then` overloads share one id but return different types.

    Neither return type is the link's, so the next link is not refused on
    whichever declaration the id happened to keep.
    """
    edges = _csharp_chain_edges(
        tmp_path,
        'RuleFor(x => x.Text).Must(t => true).Then(1).WithMessage("m");',
        {
            "Steps.cs": (
                "public static class Steps {\n"
                "  public static IRuleBuilderOptions<T, P> Then<T, P>"
                "(this IRuleBuilderOptions<T, P> rule, int n) { return rule; }\n"
                "  public static IRuleBuilderInitial<T, P> Then<T, P>"
                "(this IRuleBuilderInitial<T, P> rule, int n) { return rule; }\n}\n"
            )
        },
    )

    assert ("WithMessage", 1) in edges


_DART_REPO = (
    "class Item {\n  void save() {}\n}\n"
    "class Repo {\n"
    "  Repo();\n"
    "  // Repo.ghost(1) is only a comment.\n"
    "  Repo.fromJson(Object json);\n"
    "  factory Repo.load(String path) => Repo();\n"
    "  factory Repo.copy() {\n    return Repo.other();\n  }\n"
    "  static Repo parse(String text) => Repo();\n"
    "  Item item(int i) => Item();\n"
    "  Repo self() => this;\n"
    "  Item? maybe() => null;\n"
    "  Future<Item> later() async => Item();\n"
    "  void close() {}\n"
    "}\n"
)

# The methods a wrongly typed chain could land on.
_DART_OUTER = frozenset({"repo.dart::Item::save", "repo.dart::Repo::close"})


def _dart_edges(tmp_path: Path, body: str) -> set[tuple[int, str, str]]:
    """``(line, callee, origin)`` for the calls of ``App.run`` holding *body*."""
    app = (
        "import 'repo.dart';\n"
        "class App {\n  final Repo repo;\n  App(this.repo);\n"
        f"  void run(Repo r) {{\n{body}\n  }}\n"
        "  Repo helper() => Repo();\n}\n"
    )
    parsed = _parse(tmp_path, "repo.dart", "dart", _DART_REPO)
    parsed |= _parse(tmp_path, "app.dart", "dart", app)
    for imp in parsed["app.dart"].imports:
        imp.resolved_file = "repo.dart"
    resolver = CallResolver(parsed, {"app.dart": {"repo.dart"}, "repo.dart": set()})
    return {
        (rc.line - 5, rc.callee_id, rc.origin)
        for rc in resolver.resolve_file("app.dart", parsed["app.dart"].calls)
        if rc.caller_id == "app.dart::App::run"
    }


def test_dart_signature_carries_the_declared_return_type(tmp_path: Path) -> None:
    parsed = _parse(tmp_path, "repo.dart", "dart", _DART_REPO)
    signatures = {s.name: s.signature for s in parsed["repo.dart"].symbols}

    assert signatures["item"] == "item(int i) -> Item"
    assert signatures["maybe"] == "maybe() -> Item?"
    assert signatures["close"] == "close() -> void"


def test_dart_named_and_factory_constructors_bind_their_class(tmp_path: Path) -> None:
    edges = _dart_edges(tmp_path, "Repo.fromJson(1);\nRepo.load('x');\nRepo.parse('y');")

    assert edges == {
        (1, "repo.dart::Repo", "import_merged"),
        (2, "repo.dart::Repo", "import_merged"),
        (3, "repo.dart::Repo::parse", "receiver_import"),
    }


@pytest.mark.parametrize(
    "body",
    [
        "Repo.nope();",  # declared nowhere
        "Repo.ghost(1);",  # named only in a comment
        "Repo.other();",  # called in the class body, never declared
    ],
)
def test_dart_constructor_the_class_does_not_declare_binds_nothing(
    tmp_path: Path, body: str
) -> None:
    assert _dart_edges(tmp_path, body) == set()


def test_dart_untyped_member_call_binds_no_bare_name(tmp_path: Path) -> None:
    """A Dart member call has no bare-name reading: an untyped receiver draws no edge."""
    assert _dart_edges(tmp_path, "var a = unknown();\na.save();") == set()


@pytest.mark.parametrize(
    ("body", "callee"),
    [
        ("r.item(1).save();", "repo.dart::Item::save"),  # a parameter
        ("repo.item(1).save();", "repo.dart::Item::save"),  # a field
        ("r.maybe()?.save();", "repo.dart::Item::save"),  # a nullable return
        ("this.helper().close();", "repo.dart::Repo::close"),  # on this
        ("Repo().close();", "repo.dart::Repo::close"),  # on a constructor
        ("Repo.fromJson(2).close();", "repo.dart::Repo::close"),  # on a named one
    ],
)
def test_dart_chain_binds_the_method_of_the_inner_return_type(
    tmp_path: Path, body: str, callee: str
) -> None:
    assert (1, callee, "return_type_import") in _dart_edges(tmp_path, body)


@pytest.mark.parametrize(
    "body",
    [
        "r.later().save();",  # a Future is not the class it wraps
        "r.item(1).close();",  # the returned class lacks the method
        "r.self().later().save();",  # a Future mid-chain binds nothing
        "r.self().item(1).close();",  # class lacks method on third link
        "unknown().save();",  # nothing types the inner call
        "r..item(1)..close();",  # a cascade is not a chain
        "r?.item(1).save();",  # a null-aware first link is not captured
    ],
)
def test_dart_chain_without_a_typed_method_binds_no_bare_name(tmp_path: Path, body: str) -> None:
    assert {e for e in _dart_edges(tmp_path, body) if e[1] in _DART_OUTER} == set()


def test_dart_third_link_of_a_chain_binds_by_return_type(tmp_path: Path) -> None:
    edges = _dart_edges(tmp_path, "r.self().self().close();")

    assert (1, "repo.dart::Repo::close", "return_type_import") in edges


def test_dart_third_link_on_constructor_binds_by_return_type(tmp_path: Path) -> None:
    edges = _dart_edges(tmp_path, "Repo().self().self().close();")

    assert (1, "repo.dart::Repo::close", "return_type_import") in edges


def test_dart_third_link_type_changes_mid_chain(tmp_path: Path) -> None:
    edges = _dart_edges(tmp_path, "r.self().item(1).save();")

    assert (1, "repo.dart::Item::save", "return_type_import") in edges


def test_dart_three_links_parser_yields_three_sites(tmp_path: Path) -> None:
    parsed = _parse(tmp_path, "app.dart", "dart", "void run(Repo r) { r.self().self().close(); }")
    assert len(parsed["app.dart"].calls) == 3


def test_dart_third_link_of_a_chain_is_dropped_not_misbound(tmp_path: Path) -> None:
    edges = _dart_edges(tmp_path, "r.item(1).save().close();")

    assert {e[1] for e in edges if e[1] in _DART_OUTER} == {"repo.dart::Item::save"}



def test_dart_constructor_initializers_are_not_calls(tmp_path: Path) -> None:
    source = (
        "class A {\n  A.named(int x);\n}\n"
        "class B extends A {\n  B.x() : super.named(1);\n  B.y() : this.x();\n}\n"
    )
    parsed = _parse(tmp_path, "b.dart", "dart", source)

    assert parsed["b.dart"].calls == []


@pytest.mark.parametrize(
    "body",
    [
        "var a = r.item(1);\na.save();",
        "final a = await r.later();\na.save();",  # an awaited Future yields its type
        "final a = Repo.load('x');\na.close();",  # a factory constructor
    ],
)
def test_dart_local_takes_the_type_its_call_returns(tmp_path: Path, body: str) -> None:
    assert {e[1] for e in _dart_edges(tmp_path, body) if e[0] == 2} & _DART_OUTER


@pytest.mark.parametrize(
    "body",
    [
        "final a = r.later();\na.save();",  # an unawaited Future is not an Item
        "var a = r.item(1);\na.close();",  # the returned class lacks the method
        "final a = r.item(1)\n    .other();\na.save();",  # the call is not the whole value
    ],
)
def test_dart_local_without_a_typed_call_binds_nothing(tmp_path: Path, body: str) -> None:
    assert not {e for e in _dart_edges(tmp_path, body) if e[1] in _DART_OUTER}


def test_kotlin_signature_carries_the_declared_return_type(tmp_path: Path) -> None:
    source = "class Repo\nfun make(x: Int): Repo? = null\nfun none() = Repo()\n"
    parsed = _parse(tmp_path, "a.kt", "kotlin", source)
    signatures = {s.name: s.signature for s in parsed["a.kt"].symbols}

    assert signatures["make"] == "function make(x: Int) -> Repo?"
    assert signatures["none"] == "function none()"


_KOTLIN_LOCALS = (
    "class Repo {\n    fun load() {}\n}\n"
    "class Other {\n    fun load() {}\n}\n"
    "fun makeRepo(): Repo = Repo()\n"
    "fun build(name: String, block: () -> Unit): Repo = Repo()\n"
    "fun mk(a: Int): Repo = Repo()\nfun mk(a: String): Other = Other()\n"
    "fun <T> gen(): T = TODO()\n"
    "object Factory {\n    fun other(): Other = Other()\n}\n"
    "class Use {\n    fun go() {\n{body}\n    }\n}\n"
)
_SWIFT_LOCALS = (
    "class Repo {\n    func load() {}\n}\n"
    "class Other {\n    func load() {}\n}\n"
    "func makeRepo() throws -> Repo { return Repo() }\n"
    "func findRepo() -> Repo? { return nil }\n"
    "func mk(a: Int) -> Repo { return Repo() }\nfunc mk(a: String) -> Other { return Other() }\n"
    "func fetch() async -> Repo { return Repo() }\n"
    "enum Factory {\n    static func other() async -> Other { return Other() }\n}\n"
    "class Use {\n    func go() async throws {\n{body}\n    }\n}\n"
)


_LOCALS = {"kotlin": ("a.kt", _KOTLIN_LOCALS), "swift": ("a.swift", _SWIFT_LOCALS)}


def _last_line_callees(tmp_path: Path, language: str, body: str) -> set[str]:
    """Callees on the last line of *body*, held in ``Use.go``."""
    path, source = _LOCALS[language]
    text = source.replace("{body}", body)
    parsed = _parse(tmp_path, path, language, text)
    line = len(text.split("\n")) - 3
    resolver = CallResolver(parsed, {path: set()})
    return {
        rc.callee_id
        for rc in resolver.resolve_file(path, parsed[path].calls)
        if rc.line == line
    }


@pytest.mark.parametrize(
    ("language", "body", "callee"),
    [
        ("kotlin", "val r = makeRepo()\nr.load()", "a.kt::Repo::load"),
        ("kotlin", "val r = Factory.other()\nr.load()", "a.kt::Other::load"),
        ("kotlin", 'val r = build("a") { }\nr.load()', "a.kt::Repo::load"),
        ("kotlin", 'val r = build("a") {\n    println("x")\n}\nr.load()', "a.kt::Repo::load"),
        ("swift", "let r = try makeRepo()\nr.load()", "a.swift::Repo::load"),
        ("swift", "let r = await Factory.other()\nr.load()", "a.swift::Other::load"),
        ("swift", "let r = try? makeRepo()\nr?.load()", "a.swift::Repo::load"),
        ("swift", "async let r = fetch()\nawait r.load()", "a.swift::Repo::load"),
        ("swift", "if let r = findRepo() {\nr.load()", "a.swift::Repo::load"),
        ("swift", "if var r = findRepo() {\nr.load()", "a.swift::Repo::load"),
        ("swift", "guard let r = findRepo() else { return }\nr.load()", "a.swift::Repo::load"),
        ("swift", "while let r = findRepo() {\nr.load()", "a.swift::Repo::load"),
        ("swift", "if let o = makeRepo(), let r = findRepo() {\nr.load()", "a.swift::Repo::load"),
    ],
)
def test_kotlin_and_swift_local_takes_the_type_its_call_returns(
    tmp_path: Path, language: str, body: str, callee: str
) -> None:
    assert _last_line_callees(tmp_path, language, body) == {callee}


@pytest.mark.parametrize(
    ("language", "body"),
    [
        ("kotlin", "val r = makeRepo()\n    .let { Other() }"),
        ("kotlin", "val r = makeRepo()\n    ?.let { Other() }"),
        ("swift", "var r = try makeRepo()\n    .other()"),
        ("kotlin", "val r = makeRepo()\n    ?: Other()"),
        ("kotlin", "val r = makeRepo()\n    as Other"),
        ("kotlin", 'val r = build("a") { }.let { Other() }'),
        ("kotlin", 'val r = build("a") { } ?: Other()'),
        ("swift", "let r = try makeRepo()\n    as! Other"),
        ("swift", "let r = makeRepo() { Other() }"),
        ("swift", "if case let .some(r) = findRepo() {"),
        ("kotlin", "val r = mk(1)"),  # overloads of one arity that return different types
        ("swift", "let r = mk(a: 1)"),
        ("kotlin", "val r = gen()"),  # a type parameter is no class
    ],
)
def test_kotlin_and_swift_local_without_a_typed_call_binds_nothing(
    tmp_path: Path, language: str, body: str
) -> None:
    callees = _last_line_callees(tmp_path, language, body + "\nr.load()")

    assert not {callee for callee in callees if callee.endswith("::load")}


@pytest.mark.parametrize("imported", ["", "import java.net.Socket\n"])
def test_kotlin_return_type_an_external_import_names_is_not_the_repo_class(
    tmp_path: Path, imported: str
) -> None:
    """``Socket`` in a file importing ``java.net.Socket`` is not the repo's ``Socket``."""
    source = (
        f"package okio\n\n{imported}\ninterface Socket {{\n    fun source()\n}}\n"
        "fun socket(): Socket = TODO()\n\n"
        "class Use {\n    fun go() {\n        val s = socket()\n        s.source()\n    }\n}\n"
    )
    parsed = _parse(tmp_path, "Use.kt", "kotlin", source)
    resolver = CallResolver(parsed, {"Use.kt": set()})
    callees = {rc.callee_id for rc in resolver.resolve_file("Use.kt", parsed["Use.kt"].calls)}

    assert ("Use.kt::Socket::source" in callees) == (not imported)



_KOTLIN_CHAINS = (
    "class Request {\n    fun send(): Int = 0\n}\n"
    "class Other {\n    fun send(): Int = 0\n}\n"
    "class Client {\n"
    "    fun request(): Request = Request()\n"
    "    fun mk(a: Int): Request = Request()\n"
    "    fun mk(a: String): Other = Other()\n"
    "    fun <T> gen(): T = TODO()\n"
    "}\n"
    "class Response {\n"
    "    class Builder {\n"
    "        fun setHeaders(h: String): Builder = this\n"
    "        fun makeUnsafe(): Builder = this\n"
    "        fun build(): Response = Response()\n"
    "    }\n"
    "}\n"
    "fun Request.extra(): Int = 0\n"
    "class Use {\n    fun go(client: Client) {\n{body}\n    }\n}\n"
)


def _kotlin_chain_callees(tmp_path: Path, body: str) -> set[str]:
    """Callees of every call in *body*, held in ``Use.go``."""
    text = _KOTLIN_CHAINS.replace("{body}", body)
    parsed = _parse(tmp_path, "a.kt", "kotlin", text)
    resolver = CallResolver(parsed, {"a.kt": set()})
    return {
        rc.callee_id
        for rc in resolver.resolve_file("a.kt", parsed["a.kt"].calls)
        if rc.caller_id.endswith("::go")
    }


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        ("client.request().send()", {"a.kt::Client::request", "a.kt::Request::send"}),
        ("client.request()?.send()", {"a.kt::Client::request", "a.kt::Request::send"}),
        (
            "Response.Builder()\n        .setHeaders(\"a\")\n        .makeUnsafe()\n        .build()",
            {
                "a.kt::Response::Builder",
                "a.kt::Builder::setHeaders",
                "a.kt::Builder::makeUnsafe",
                "a.kt::Builder::build",
            },
        ),
        ("Response.Builder().build()", {"a.kt::Response::Builder", "a.kt::Builder::build"}),
    ],
)
def test_kotlin_call_chained_on_a_call_takes_the_type_the_inner_call_returns(
    tmp_path: Path, body: str, expected: set[str]
) -> None:
    assert _kotlin_chain_callees(tmp_path, body) == expected


def test_kotlin_chained_call_reaches_an_extension_on_the_returned_type(tmp_path: Path) -> None:
    callees = _kotlin_chain_callees(tmp_path, "client.request().extra()")

    assert any(callee.endswith("::extra") for callee in callees)


_KOTLIN_PROPERTY_AND_EXTENSION = (
    "interface Source\n"
    "class Peek(private val up: Int) : Source {\n"
    "    private val buffer = 1\n"
    "    val onClose: () -> Unit = {}\n"
    "}\n"
    "{extension}"
    "class Use {\n"
    "    fun chain() { Peek(1).buffer() }\n"
    "    fun local() { val p = Peek(1); p.buffer() }\n"
    "    fun param(p: Peek) { p.buffer() }\n"
    "    fun lambda(p: Peek) { p.onClose() }\n"
    "}\n"
    "class Holder(val p: Peek) {\n"
    "    fun field() { p.buffer() }\n"
    "}\n"
)


@pytest.mark.parametrize("extension", ["fun Source.buffer(): Int = 0\n", ""])
def test_kotlin_member_call_never_binds_a_property_of_the_name(
    tmp_path: Path, extension: str
) -> None:
    """``x.buffer()`` is the ``Source.buffer()`` extension, never the ``val buffer`` of ``x``'s class."""
    text = _KOTLIN_PROPERTY_AND_EXTENSION.replace("{extension}", extension)
    parsed = _parse(tmp_path, "a.kt", "kotlin", text)
    resolver = CallResolver(
        parsed, {"a.kt": set()}, heritage_parents={"a.kt::Peek": {"a.kt::Source"}}
    )
    edges = {
        (rc.caller_id.rpartition("::")[2], rc.callee_id)
        for rc in resolver.resolve_file("a.kt", parsed["a.kt"].calls)
        if not rc.callee_id.endswith("::Peek")
    }

    bound = {(caller, "a.kt::buffer") for caller in ("chain", "local", "param", "field")}
    # A property holding a function is still the callee of its call.
    assert edges == (bound if extension else set()) | {("lambda", "a.kt::Peek::onClose")}


@pytest.mark.parametrize(
    "body",
    [
        "client.mk(1).send()",  # overloads of one arity that return different types
        "client.gen().send()",  # a type parameter is no class
        "client.request().let { it }.send()",  # a scope function is external
        "client.request().apply { }.send()",
        "remote.fetch().send()",  # the head is not declared in the repo
        "remote.fetch()?.send()",
    ],
)
def test_kotlin_chained_call_without_a_typed_inner_call_binds_nothing(
    tmp_path: Path, body: str
) -> None:
    callees = _kotlin_chain_callees(tmp_path, body)

    assert not {callee for callee in callees if callee.endswith("::send")}


@pytest.mark.parametrize(
    ("body", "inner"),
    [
        ("client.request().send()", ("request", "client", 0)),
        ("client.request()?.send()", ("request", "client", 0)),
        ("client.mk(1).send()", ("mk", "client", 1)),
        ("Response.Builder().build()", ("Builder", "Response", 0)),
        ("this.request().send()", ("request", "this", 0)),
        ("make().send()", ("make", None, 0)),
    ],
)
def test_kotlin_outer_call_of_a_chain_is_a_site_carrying_its_inner_call(
    tmp_path: Path, body: str, inner: tuple[str, str | None, int]
) -> None:
    text = _KOTLIN_CHAINS.replace("{body}", body)
    parsed = _parse(tmp_path, "a.kt", "kotlin", text)
    outer = next(c for c in parsed["a.kt"].calls if c.receiver_call and c.target_name != "extra")

    assert (
        outer.receiver_name,
        outer.receiver_call.target_name,
        outer.receiver_call.receiver_name,
        outer.receiver_call.argument_count,
    ) == (None, *inner)


@pytest.mark.parametrize(
    "body",
    [
        "a.b.request().send()",  # a dotted path is not a receiver the resolver can type
        "client.request()!!.send()",
        "client.request().let { it }.send()",
        "client.request() { }.send()",
    ],
)
def test_kotlin_chain_whose_inner_call_cannot_be_described_is_not_a_site(
    tmp_path: Path, body: str
) -> None:
    text = _KOTLIN_CHAINS.replace("{body}", body)
    parsed = _parse(tmp_path, "a.kt", "kotlin", text)

    assert not [c for c in parsed["a.kt"].calls if c.target_name == "send"]


_DART_FIELD_REPO = (
    "class Item {\n  void save() {}\n}\n"
    "class Repo {\n"
    "  Repo();\n"
    "  Repo.fromJson(Object json);\n"
    "  factory Repo.load(String path) => Repo();\n"
    "  static Repo parse(String text) => Repo();\n"
    "  final Item item = Item();\n"
    "  Item get current => Item();\n"
    "  void close() {}\n"
    "}\n"
    # Same-named free functions: a mis-read of the receiver would land here.
    "void parse() {}\nvoid save() {}\nvoid close() {}\n"
)
_DART_PREFIXED = "import 'repo.dart' as p;"


def _dart_field_edges(
    tmp_path: Path, body: str, imports: str = "import 'repo.dart';"
) -> set[tuple[int, str, str]]:
    """``(line, callee, origin)`` for the calls of ``App.run`` holding *body*."""
    app = (
        f"{imports}\n"
        "class App {\n  final Repo repo;\n  App(this.repo);\n"
        f"  void run(Repo r, List<Repo> repos) {{\n{body}\n  }}\n}}\n"
    )
    parsed = _parse(tmp_path, "repo.dart", "dart", _DART_FIELD_REPO)
    parsed |= _parse(tmp_path, "app.dart", "dart", app)
    for imp in parsed["app.dart"].imports:
        imp.resolved_file = "repo.dart"
    resolver = CallResolver(parsed, {"app.dart": {"repo.dart"}, "repo.dart": set()})
    return {
        (rc.line - 5, rc.callee_id, rc.origin)
        for rc in resolver.resolve_file("app.dart", parsed["app.dart"].calls)
        if rc.caller_id == "app.dart::App::run"
    }


@pytest.mark.parametrize(
    "body",
    [
        "r.item.save();",  # a field of a parameter
        "repo.item.save();",  # a field of the caller's class
        "this.repo.item.save();",  # a field of a field
        "r.current.save();",  # a getter, typed by its declared return type
        "repo.current.save();",
    ],
)
def test_dart_field_path_binds_the_method_of_the_last_fields_class(
    tmp_path: Path, body: str
) -> None:
    edges = _dart_field_edges(tmp_path, body)

    assert (1, "repo.dart::Item::save", "receiver_chain_import") in edges


@pytest.mark.parametrize(
    "body",
    [
        "r.item.close();",  # the field's class lacks the method
        "r.unknown.save();",  # no such field
        "r.item.item.save();",  # a second hop that is untyped
        "r.item?.save();",  # a null-aware hop is not captured
        "r?.item.save();",
        "repos[0].item.save();",  # an index is no field
        "r.close.save();",  # a method is not a field
        "r.parse.save();",
    ],
)
def test_dart_field_path_without_a_typed_hop_binds_nothing(tmp_path: Path, body: str) -> None:
    """No hop untyped, and no free function of the method's name is a stand-in."""
    assert _dart_field_edges(tmp_path, body) == set()


@pytest.mark.parametrize("method", ["fromJson", "load"])
def test_dart_prefixed_named_constructor_binds_its_class(tmp_path: Path, method: str) -> None:
    edges = _dart_field_edges(tmp_path, f"p.Repo.{method}(1);", _DART_PREFIXED)

    assert edges == {(1, "repo.dart::Repo", "module_alias")}


@pytest.mark.parametrize(
    "body",
    [
        "p.Repo.nope();",  # no such constructor
        "q.Repo.fromJson(1);",  # ``q`` is neither a prefix nor a typed name
        "p.Repo.parse('y');",  # a static member never binds to the free ``parse``
        "p.Nope.fromJson(1);",  # the prefixed library has no such class
        "p.item.save();",  # a prefix is not a variable the field walk starts from
        "q.Repo.close();",
    ],
)
def test_dart_prefixed_call_that_names_no_constructor_binds_nothing(
    tmp_path: Path, body: str
) -> None:
    assert _dart_field_edges(tmp_path, body, _DART_PREFIXED) == set()


def test_dart_unprefixed_named_constructor_and_prefixed_plain_one_still_bind(
    tmp_path: Path,
) -> None:
    edges = _dart_field_edges(tmp_path, "Repo.fromJson(1);\np.Repo();", _DART_PREFIXED)

    assert (2, "repo.dart::Repo", "module_alias") in edges


def _ts_js_edges(tmp_path: Path, path: str, language: str, source: str) -> set[tuple[str, str]]:
    parsed = _parse(tmp_path, path, language, source)
    resolver = CallResolver(parsed, {path: set()})
    return {
        (rc.caller_id.rpartition("::")[2], rc.callee_id.rpartition("::")[2])
        for rc in resolver.resolve_file(path, parsed[path].calls)
    }


@pytest.mark.parametrize(("path", "language"), [("q.ts", "typescript"), ("q.js", "javascript")])
def test_ts_js_chained_call_on_an_untyped_result_binds_no_repo_method(
    tmp_path: Path, path: str, language: str
) -> None:
    """``db.selectFrom(t).execute()`` on a library builder is not the repo's one ``execute``."""
    source = (
        "class Runner {\n  execute(job) { return job; }\n}\n"
        "function load(db) {\n  return db.selectFrom('t').where('a', '=', 1).execute();\n}\n"
        "function direct(r) {\n  return run(r);\n}\n"
        "function run(x) { return x; }\n"
    )
    calls = _parse(tmp_path, path, language, source)[path].calls
    assert next(c for c in calls if c.target_name == "execute").receiver_call is not None

    edges = _ts_js_edges(tmp_path, path, language, source)

    assert ("load", "execute") not in edges
    assert ("direct", "run") in edges


def test_ts_chained_call_on_a_typed_result_still_binds(tmp_path: Path) -> None:
    source = (
        "class Runner {\n  execute(job: string) { return job; }\n}\n"
        "function make(): Runner { return new Runner(); }\n"
        "function load() {\n  return make().execute('x');\n}\n"
    )
    assert ("load", "execute") in _ts_js_edges(tmp_path, "q.ts", "typescript", source)


def test_repeated_method_in_call_chain_resolves_correctly(tmp_path: Path) -> None:
    src = (
        "class B { C tag(int a, int b) { return null; } void close() {} }\n"
        "class C { B tag(int a) { return null; } void close() {} }\n"
        "class Z {\n"
        "    B head() { return null; }\n"
        "    void go() { head().tag(1, 2).tag(1).close(); }\n"
        "}\n"
    )
    pf = _parse(tmp_path, "Z.java", "java", src)
    resolver = CallResolver(pf, {})
    edges = resolver.resolve_file("Z.java", pf["Z.java"].calls)
    resolved_pairs = [(e.caller_id, e.callee_id) for e in edges]
    assert ("Z.java::Z::go", "Z.java::C::tag") in resolved_pairs
    assert ("Z.java::Z::go", "Z.java::B::close") in resolved_pairs


def test_two_chains_on_one_line_resolve_independently(tmp_path: Path) -> None:
    src = (
        "class B { C tag(int a, int b) { return null; } void close() {} }\n"
        "class C { B tag(int a) { return null; } void close() {} }\n"
        "class Z {\n"
        "    B head() { return null; }\n"
        "    void go() { head().tag(1, 2).close(); head().tag(1, 2).tag(1).close(); }\n"
        "}\n"
    )
    pf = _parse(tmp_path, "Z.java", "java", src)
    resolver = CallResolver(pf, {})
    edges = resolver.resolve_file("Z.java", pf["Z.java"].calls)
    resolved_pairs = [(e.caller_id, e.callee_id) for e in edges]
    assert ("Z.java::Z::go", "Z.java::C::close") in resolved_pairs
    assert ("Z.java::Z::go", "Z.java::B::close") in resolved_pairs


def test_later_chain_on_same_line_does_not_pollute_earlier_chain(tmp_path: Path) -> None:
    src = (
        "class B { C tag(int a, int b) { return null; } void close() {} }\n"
        "class C { B tag(int a) { return null; } void close() {} }\n"
        "class Z {\n"
        "    B head() { return null; }\n"
        "    void go() { head().tag(1, 2).tag(1).close(); head().tag(1, 2).close(); }\n"
        "}\n"
    )
    pf = _parse(tmp_path, "Z.java", "java", src)
    resolver = CallResolver(pf, {})
    edges = resolver.resolve_file("Z.java", pf["Z.java"].calls)
    resolved_pairs = [(e.caller_id, e.callee_id) for e in edges]
    assert ("Z.java::Z::go", "Z.java::C::close") in resolved_pairs
    assert ("Z.java::Z::go", "Z.java::B::close") in resolved_pairs


def test_single_candidate_with_different_argument_count_is_not_matched(tmp_path: Path) -> None:
    src = (
        "class B { C tag(int a, int b) { return null; } }\n"
        "class Z {\n"
        "    B head() { return null; }\n"
        "    void go() { head().tag(1).close(); }\n"
        "}\n"
    )
    pf = _parse(tmp_path, "Z.java", "java", src)
    resolver = CallResolver(pf, {})
    edges = resolver.resolve_file("Z.java", pf["Z.java"].calls)
    resolved_callees = [e.callee_id for e in edges]
    assert "Z.java::B::tag" not in resolved_callees




_CPP_TWO_NAMES = (
    "struct Rule { const char* name() const { return 0; } };\n"
    "struct Pool { const char* name() const { return 0; } };\n"
)


def _cpp_chain_edges(tmp_path: Path, source: str, outer: str) -> list[str]:
    parsed = _parse(tmp_path, "example.cpp", "cpp", source)
    calls = [
        c
        for c in parsed["example.cpp"].calls
        if c.target_name == outer and getattr(c, "receiver_call", None)
    ]
    assert calls
    edges = CallResolver(parsed, {}).resolve_file("example.cpp", calls)
    return [edge.callee_id for edge in edges]


def test_cpp_chain_on_an_unknown_type_skips_a_name_two_classes_declare(tmp_path: Path) -> None:
    source = _CPP_TWO_NAMES + "Ext make() { return {}; }\nvoid use() { make().name(); }\n"

    assert _cpp_chain_edges(tmp_path, source, "name") == []


def test_cpp_chain_never_names_a_free_function(tmp_path: Path) -> None:
    source = (
        "int helper() { return 0; }\nExt make() { return {}; }\nvoid use() { make().helper(); }\n"
    )

    assert _cpp_chain_edges(tmp_path, source, "helper") == []


def test_cpp_chain_binds_the_method_its_return_type_declares(tmp_path: Path) -> None:
    source = (
        _CPP_TWO_NAMES
        + "struct Edge { const Rule& rule() const { return *rule_; } Rule* rule_; };\n"
        + "void use(Edge* e) { e->rule().name(); }\n"
    )

    assert _cpp_chain_edges(tmp_path, source, "name") == ["example.cpp::Rule::name"]


def test_cpp_chain_keeps_a_name_one_class_declares(tmp_path: Path) -> None:
    source = (
        "struct Rule { const char* name() const { return 0; } };\n"
        "Ext make() { return {}; }\nvoid use() { make().name(); }\n"
    )

    assert _cpp_chain_edges(tmp_path, source, "name") == ["example.cpp::Rule::name"]


def test_cpp_chain_counts_same_named_classes_in_two_namespaces(tmp_path: Path) -> None:
    parsed = {}
    for path, scope in (("a.h", "a"), ("b.h", "b")):
        source = f"namespace {scope} {{ struct Rule {{ void name() {{}} }}; }}\n"
        parsed.update(_parse(tmp_path, path, "cpp", source))
    parsed.update(
        _parse(
            tmp_path,
            "use.cpp",
            "cpp",
            '#include "a.h"\n#include "b.h"\nExt make() { return {}; }\n'
            "void use() { make().name(); }\n",
        )
    )
    calls = [c for c in parsed["use.cpp"].calls if c.target_name == "name"]
    imports = {"a.h": set(), "b.h": set(), "use.cpp": {"a.h", "b.h"}}

    assert CallResolver(parsed, imports).resolve_file("use.cpp", calls) == []


def test_cpp_chain_on_a_class_without_the_method_is_refused(tmp_path: Path) -> None:
    source = (
        "struct Rule { void other() {} };\n"
        "struct Pool { void name() {} };\n"
        "Rule make() { return {}; }\nvoid use() { make().name(); }\n"
    )

    assert _cpp_chain_edges(tmp_path, source, "name") == []


# Two classes declare ``LengthSq``, so no bare-name tier can bind it.
_CPP_VECTORS = (
    "#define JPH_INLINE inline\n"
    "class Vec3 {\npublic:\n"
    "  Vec3(float x) {}\n  Vec3(int x) {}\n"
    "  float LengthSq() const { return 0; }\n"
    "  static JPH_INLINE Vec3 sZero() { return Vec3(0); }\n};\n"
    "class Quat {\npublic:\n"
    "  float LengthSq() const { return 0; }\n"
    "  static JPH_INLINE Quat sZero() { return Quat(); }\n};\n"
)


def _cpp_files_edges(
    tmp_path: Path,
    files: dict[str, str],
    imports: dict[str, set[str]],
    outer: str,
    heritage: dict[str, set[str]] | None = None,
) -> list[str]:
    parsed: dict[str, ParsedFile] = {}
    for path, source in files.items():
        parsed.update(_parse(tmp_path, path, "cpp", source))
        # The parse read these bytes; a text write would add carriage returns on Windows.
        (tmp_path / path).write_bytes(source.encode())
    caller = list(files)[-1]
    calls = [c for c in parsed[caller].calls if c.target_name == outer and c.receiver_call]
    assert calls
    resolver = CallResolver(parsed, imports, heritage_parents=heritage or {})
    return [edge.callee_id for edge in resolver.resolve_file(caller, calls)]


def test_cpp_chain_binds_a_class_its_includes_reach_only_transitively(tmp_path: Path) -> None:
    files = {
        "vec.h": _CPP_VECTORS,
        "body.h": '#include "vec.h"\nclass Body {\npublic:\n  Vec3 Pos() const { return Vec3(0); }\n};\n',
        "use.cpp": '#include "body.h"\nvoid use(const Body& body)\n{\n  body.Pos().LengthSq();\n}\n',
    }
    imports = {"vec.h": set(), "body.h": {"vec.h"}, "use.cpp": {"body.h"}}

    assert _cpp_files_edges(tmp_path, files, imports, "LengthSq") == ["vec.h::Vec3::LengthSq"]


def test_cpp_chain_takes_the_same_named_class_its_includes_reach(tmp_path: Path) -> None:
    files = {
        "math.h": "class Mat44 {\npublic:\n  Mat44 Transposed() const { return *this; }\n};\n",
        "shader.h": "struct Mat44 {\n  Mat44 Transposed() const { return *this; }\n};\n",
        "body.h": '#include "math.h"\nclass Body {\npublic:\n  Mat44 GetRotation() const;\n};\n',
        "body.cpp": '#include "body.h"\nMat44 Body::GetRotation() const { return Mat44(); }\n',
        "use.cpp": '#include "body.h"\nvoid use(const Body& body)\n{\n  body.GetRotation().Transposed();\n}\n',
    }
    imports = {
        "math.h": set(),
        "shader.h": set(),
        "body.h": {"math.h"},
        "body.cpp": {"body.h"},
        "use.cpp": {"body.h"},
    }

    assert _cpp_files_edges(tmp_path, files, imports, "Transposed") == ["math.h::Mat44::Transposed"]


def test_cpp_chain_binds_the_method_a_base_class_declares(tmp_path: Path) -> None:
    source = (
        "class StatusBase {\npublic:\n  bool ok() const { return true; }\n};\n"
        "class Reply {\npublic:\n  bool ok() const { return true; }\n};\n"
        "class Status : public StatusBase {\n};\n"
        "class Database {\npublic:\n  Status Get(int key) { return Status(); }\n};\n"
        "void use(Database* db)\n{\n  db->Get(1).ok();\n}\n"
    )
    heritage = {"use.cpp::Status": {"use.cpp::StatusBase"}}

    edges = _cpp_files_edges(tmp_path, {"use.cpp": source}, {"use.cpp": set()}, "ok", heritage)

    assert edges == ["use.cpp::StatusBase::ok"]


@pytest.mark.parametrize(
    ("body", "outer"),
    [
        # Three links: the middle one is typed from the first.
        (
            "class Motion {\npublic:\n  Vec3 Velocity() const { return Vec3(0); }\n};\n"
            "class Body {\npublic:\n  Motion& GetMotion() { return m; }\n  Motion m;\n};\n"
            "void use(Body& body)\n{\n  body.GetMotion().Velocity().LengthSq();\n}\n",
            "LengthSq",
        ),
        # A return type written through an alias that adds const.
        (
            "using Vec3Arg = const Vec3;\n"
            "class Matrix {\npublic:\n  Vec3Arg Column() const { return Vec3(0); }\n};\n"
            "void use(const Matrix& mat)\n{\n  mat.Column().LengthSq();\n}\n",
            "LengthSq",
        ),
        # A head macro before the return type.
        (
            "class Matrix {\npublic:\n  JPH_INLINE Vec3 GetAxisX() const { return Vec3(0); }\n};\n"
            "void use(const Matrix& mat)\n{\n  mat.GetAxisX().LengthSq();\n}\n",
            "LengthSq",
        ),
        # A construction whose two one-argument constructors tie.
        ("void use(double d)\n{\n  Vec3(d).LengthSq();\n}\n", "LengthSq"),
    ],
)
def test_cpp_chain_types_the_value_its_head_yields(tmp_path: Path, body: str, outer: str) -> None:
    edges = _cpp_files_edges(tmp_path, {"use.cpp": _CPP_VECTORS + body}, {"use.cpp": set()}, outer)

    assert edges == ["use.cpp::Vec3::LengthSq"]


def test_cpp_chain_on_a_template_parameter_return_binds_nothing(tmp_path: Path) -> None:
    body = (
        "template <class Vec3> class Holder {\npublic:\n  Vec3 Get() const { return v; }\n  Vec3 v;\n};\n"
        "void use(const Holder<Quat>& holder)\n{\n  holder.Get().LengthSq();\n}\n"
    )

    edges = _cpp_files_edges(
        tmp_path, {"use.cpp": _CPP_VECTORS + body}, {"use.cpp": set()}, "LengthSq"
    )

    assert edges == []


def test_cpp_chain_types_a_static_member_called_through_its_class(tmp_path: Path) -> None:
    vec, quat = _CPP_VECTORS.split("class Quat")
    files = {
        "vec.h": vec,
        "quat.h": "#define JPH_INLINE inline\nclass Quat" + quat,
        "use.cpp": '#include "vec.h"\n#include "quat.h"\nvoid use()\n{\n  Vec3::sZero().LengthSq();\n}\n',
    }
    imports = {"vec.h": set(), "quat.h": set(), "use.cpp": {"vec.h", "quat.h"}}

    assert _cpp_files_edges(tmp_path, files, imports, "LengthSq") == ["vec.h::Vec3::LengthSq"]


def test_cpp_chain_on_a_static_call_reads_the_qualifier_class(tmp_path: Path) -> None:
    """``Maker::Make()`` is Maker's beside a same-file ``Other::Make``, so Vec3 types the chain."""
    body = (
        "class Maker {\npublic:\n  static Vec3 Make() { return Vec3(0); }\n};\n"
        "class Other {\npublic:\n  static Quat Make() { return Quat(); }\n};\n"
        "void use()\n{\n  Maker::Make().LengthSq();\n}\n"
    )

    edges = _cpp_files_edges(
        tmp_path, {"use.cpp": _CPP_VECTORS + body}, {"use.cpp": set()}, "LengthSq"
    )

    assert edges == ["use.cpp::Vec3::LengthSq"]


def test_cpp_chain_on_a_library_qualified_return_type_binds_nothing(tmp_path: Path) -> None:
    body = (
        "class Box {\npublic:\n  const physics::Vec3& Get() { return v; }\n};\n"
        "void use(Box& box)\n{\n  box.Get().LengthSq();\n}\n"
    )

    edges = _cpp_files_edges(
        tmp_path, {"use.cpp": _CPP_VECTORS + body}, {"use.cpp": set()}, "LengthSq"
    )

    assert edges == []


_CPP_FACTORIES = {
    "vec.h": _CPP_VECTORS,
    "vec_maker.h": '#include "vec.h"\nclass VecMaker {\npublic:\n  static Vec3 make(int n) { return Vec3(n); }\n};\n',
    "quat_maker.h": '#include "vec.h"\nclass QuatMaker {\npublic:\n  static Quat make(int n) { return Quat(); }\n};\n',
}
_CPP_FACTORY_IMPORTS = {
    "vec.h": set(),
    "vec_maker.h": {"vec.h"},
    "quat_maker.h": {"vec.h"},
    "use.cpp": {"vec_maker.h", "quat_maker.h"},
}
_CPP_USE_FACTORIES = '#include "vec_maker.h"\n#include "quat_maker.h"\n'


def test_cpp_chains_on_one_line_keep_their_own_heads(tmp_path: Path) -> None:
    files = {
        **_CPP_FACTORIES,
        "use.cpp": _CPP_USE_FACTORIES
        + "void use()\n{\n  VecMaker::make(1).LengthSq(); QuatMaker::make(1).LengthSq();\n}\n",
    }

    edges = _cpp_files_edges(tmp_path, files, _CPP_FACTORY_IMPORTS, "LengthSq")

    assert edges == ["vec.h::Vec3::LengthSq", "vec.h::Quat::LengthSq"]


def test_cpp_chain_head_is_not_a_call_inside_its_arguments(tmp_path: Path) -> None:
    files = {
        **_CPP_FACTORIES,
        "use.cpp": _CPP_USE_FACTORIES
        + "void use()\n{\n  VecMaker::make(QuatMaker::make(0).Size()).LengthSq();\n}\n",
    }

    edges = _cpp_files_edges(tmp_path, files, _CPP_FACTORY_IMPORTS, "LengthSq")

    assert edges == ["vec.h::Vec3::LengthSq"]


def test_cpp_chain_takes_the_nearest_base_declaration(tmp_path: Path) -> None:
    source = (
        "class Root {\npublic:\n  bool ok() const { return true; }\n};\n"
        "class Middle : public Root {\npublic:\n  bool ok() const { return false; }\n};\n"
        "class Leaf : public Middle {\n};\n"
        "class Store {\npublic:\n  Leaf Get() { return Leaf(); }\n};\n"
        "void use(Store& store)\n{\n  store.Get().ok();\n}\n"
    )
    heritage = {"use.cpp::Leaf": {"use.cpp::Middle"}, "use.cpp::Middle": {"use.cpp::Root"}}

    edges = _cpp_files_edges(tmp_path, {"use.cpp": source}, {"use.cpp": set()}, "ok", heritage)

    assert edges == ["use.cpp::Middle::ok"]


def test_cpp_chain_reads_no_return_type_from_a_comment(tmp_path: Path) -> None:
    body = (
        "class Matrix {\npublic:\n"
        "  JPH_INLINE Vec3 /* Quat GetAxisX() */ GetAxisX() const { return Vec3(0); }\n};\n"
        "void use(const Matrix& mat)\n{\n  mat.GetAxisX().LengthSq();\n}\n"
    )

    edges = _cpp_files_edges(
        tmp_path, {"use.cpp": _CPP_VECTORS + body}, {"use.cpp": set()}, "LengthSq"
    )

    assert edges == ["use.cpp::Vec3::LengthSq"]


def test_cpp_chain_of_many_links_ends_without_exhausting_the_stack(tmp_path: Path) -> None:
    body = (
        "class Node {\npublic:\n  Node& next() { return *this; }\n};\n"
        "void use(Node& node)\n{\n  node" + ".next()" * 200 + ".next();\n}\n"
    )
    parsed = _parse(tmp_path, "use.cpp", "cpp", body)
    outer = max(parsed["use.cpp"].calls, key=lambda c: c.start_byte)

    CallResolver(parsed, {}).resolve_file("use.cpp", [outer])


def test_cpp_chain_never_takes_a_method_of_a_class_the_value_is_not(tmp_path: Path) -> None:
    files = {
        "vec.h": "class Vec3 {\npublic:\n  float LengthSq() const { return 0; }\n};\n",
        "other.h": "class Box {\npublic:\n  void Seal() {}\n};\n",
        "use.cpp": '#include "vec.h"\n#include "other.h"\n'
        "class Body {\npublic:\n  Vec3 Pos() const { return Vec3(); }\n};\n"
        "void use(const Body& body)\n{\n  body.Pos().Seal();\n}\n",
    }
    imports = {"vec.h": set(), "other.h": set(), "use.cpp": {"vec.h", "other.h"}}

    assert _cpp_files_edges(tmp_path, files, imports, "Seal") == []


# A repository handle whose ``operator->`` yields its parameter, and two
# classes declaring ``Center`` so that no bare-name tier binds it.
_CPP_HANDLES = (
    "template <class T> class Ref\n{\npublic:\n"
    "  inline T * operator -> () const { return mPtr; }\n"
    "  inline T * GetPtr() const { return mPtr; }\n"
    "  void Release() {}\n  T * mPtr;\n};\n"
    "template <class T> class Box\n{\npublic:\n  T Get() const;\n  T * mPtr;\n};\n"
    "class Shape {\npublic:\n  float Center() const { return 0; }\n  void Release() {}\n};\n"
    "class Mesh {\npublic:\n  float Center() const { return 0; }\n};\n"
)


def _cpp_handle_edges(tmp_path: Path, body: str, outer: str) -> list[str]:
    source = _CPP_HANDLES + body
    parsed = _parse(tmp_path, "use.cpp", "cpp", source)
    (tmp_path / "use.cpp").write_bytes(source.encode())
    calls = [c for c in parsed["use.cpp"].calls if c.target_name == outer]
    calls = [c for c in calls if c.caller_symbol_id and "use.cpp::Ref" not in c.caller_symbol_id]
    assert calls
    return [edge.callee_id for edge in CallResolver(parsed, {}).resolve_file("use.cpp", calls)]


@pytest.mark.parametrize(
    "body",
    [
        # A field held through the handle.
        "class Body {\npublic:\n  float f() const { return mShape->Center(); }\n  Ref<Shape> mShape;\n};\n",
        # A parameter.
        "float use(const Ref<Shape> &inShape)\n{\n  return inShape->Center();\n}\n",
        # The handle's own accessor, then the arrow.
        "float use(Ref<Shape> shape)\n{\n  return shape.GetPtr()->Center();\n}\n",
        # A call that returns the handle.
        "class Settings {\npublic:\n  Ref<Shape> Create() const { return Ref<Shape>(); }\n};\n"
        "float use(const Settings& settings)\n{\n  return settings.Create()->Center();\n}\n",
        # The standard library's handles.
        "float use(std::unique_ptr<Shape>& shape)\n{\n  return shape.get()->Center();\n}\n",
        "class Holder {\npublic:\n  float f() { return mWeak.lock()->Center(); }\n"
        "  std::weak_ptr<Shape> mWeak;\n};\n",
        "class Settings {\npublic:\n  std::shared_ptr<Shape> Create() const { return nullptr; }\n};\n"
        "float use(const Settings& settings)\n{\n  return settings.Create()->Center();\n}\n",
    ],
)
def test_cpp_arrow_through_a_handle_reaches_the_class_it_holds(tmp_path: Path, body: str) -> None:
    assert _cpp_handle_edges(tmp_path, body, "Center") == ["use.cpp::Shape::Center"]


def test_cpp_dot_call_on_a_handle_stays_on_the_handle(tmp_path: Path) -> None:
    body = "void use(Ref<Shape> shape)\n{\n  shape.Release();\n  shape->Release();\n}\n"

    assert _cpp_handle_edges(tmp_path, body, "Release") == [
        "use.cpp::Ref::Release",
        "use.cpp::Shape::Release",
    ]


def test_cpp_template_without_a_forwarding_arrow_is_no_handle(tmp_path: Path) -> None:
    body = "float use(Box<Shape>* box)\n{\n  return box->Center();\n}\n"

    assert _cpp_handle_edges(tmp_path, body, "Center") == []


def test_cpp_arrow_on_a_pointer_to_a_handle_reaches_the_handle(tmp_path: Path) -> None:
    body = (
        "class Settings {\npublic:\n  Ref<Shape>* Create() const { return nullptr; }\n};\n"
        "void use(Ref<Shape>* shape, const Settings& settings)\n{\n"
        "  shape->Release();\n  settings.Create()->Release();\n}\n"
    )

    assert set(_cpp_handle_edges(tmp_path, body, "Release")) <= {"use.cpp::Ref::Release"}


def test_cpp_handle_name_also_declared_as_a_pointer_types_nothing(tmp_path: Path) -> None:
    body = (
        "void spare(Ref<Mesh> shape) {}\n"
        "void use(Ref<Shape>* shape)\n{\n  shape->Release();\n}\n"
    )

    assert set(_cpp_handle_edges(tmp_path, body, "Release")) <= {"use.cpp::Ref::Release"}


def test_cpp_comment_before_a_dot_call_does_not_make_it_an_arrow(tmp_path: Path) -> None:
    body = "void use(Ref<Shape> shape)\n{\n  shape. // ->\n    Release();\n}\n"

    assert _cpp_handle_edges(tmp_path, body, "Release") == ["use.cpp::Ref::Release"]


def test_cpp_arrow_get_is_the_held_class_own_method(tmp_path: Path) -> None:
    body = (
        "class Part {\npublic:\n  Mesh* get() { return nullptr; }\n  float Center() { return 0; }\n};\n"
        "float use(std::shared_ptr<Part> part)\n{\n  return part->get()->Center();\n}\n"
    )

    assert "use.cpp::Part::Center" not in _cpp_handle_edges(tmp_path, body, "Center")


def test_cpp_declaration_scan_stays_linear_on_long_whitespace(tmp_path: Path) -> None:
    body = (
        "Ref<Shape>" + " " * 20000 + "different;\n"
        "float use(Ref<Shape> shape)\n{\n  return shape->Center();\n}\n"
    )

    assert _cpp_handle_edges(tmp_path, body, "Center") == ["use.cpp::Shape::Center"]

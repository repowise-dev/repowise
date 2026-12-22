"""Characterisation tests for the call-resolution cascade.

Every strategy in ``CallResolver`` is reachable only through one long chain, and
six of them had no test that triggered them at all. These pin the observable
contract — which strategy fires, at which confidence, under which origin, and
which languages consult a language-specific strategy — so a refactor of the
chain is a refactor and not a rewrite.

The dispatch tests use spies rather than fixtures because the alternative is a
CMake or Cargo workspace per assertion; what is under test is which strategies a
language reaches and in what order, and a spy states that directly.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime
from pathlib import Path

import pytest

from repowise.core.ingestion.call_language_strategies import (
    _LANGUAGE_CALL_STRATEGIES,
    _LanguageCallStrategies,
)
from repowise.core.ingestion.call_resolver import CallResolver
from repowise.core.ingestion.external_calls import ExternalCallSite
from repowise.core.ingestion.models import CallSite, FileInfo, ParsedFile
from repowise.core.ingestion.parser import parse_file
from repowise.core.ingestion.resolved_call import ResolvedCall
from repowise.core.ingestion.symbol_identity import module_symbol_id


def _file_info(rel: str, abs_: Path, lang: str) -> FileInfo:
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


def _parse_all(tmp_path: Path, files: dict[str, tuple[str, str]]) -> dict[str, ParsedFile]:
    out: dict[str, ParsedFile] = {}
    for rel, (lang, content) in files.items():
        abs_ = tmp_path / rel
        abs_.parent.mkdir(parents=True, exist_ok=True)
        abs_.write_text(content)
        out[rel] = parse_file(_file_info(rel, abs_, lang), content.encode("utf-8"))
    return out


def _link_imports(parsed: dict[str, ParsedFile], links: dict[str, dict[str, str]]) -> None:
    """Stand in for the import-resolution phase, which unit tests do not run."""
    for path, module_to_file in links.items():
        for imp in parsed[path].imports:
            target = module_to_file.get(imp.module_path)
            if target is not None:
                imp.resolved_file = target


def _edges(
    parsed: dict[str, ParsedFile],
    tmp_path: Path,
    import_targets: dict[str, set[str]] | None = None,
    heritage_parents: dict[str, set[str]] | None = None,
) -> list[tuple[str, str, float, str]]:
    resolver = CallResolver(
        parsed,
        import_targets if import_targets is not None else {p: set() for p in parsed},
        repo_path=str(tmp_path),
        heritage_parents=heritage_parents,
    )
    return [
        (rc.caller_id, rc.callee_id, rc.confidence, rc.origin)
        for path, pf in parsed.items()
        for rc in resolver.resolve_file(path, pf.calls)
    ]


class TestUnpinnedStrategies:
    """One test per strategy that no existing test triggered."""

    def test_receiver_names_a_class_in_the_same_file(self, tmp_path: Path) -> None:
        parsed = _parse_all(
            tmp_path,
            {
                "app.py": (
                    "python",
                    "class User:\n"
                    "    def save(self):\n"
                    "        return 1\n"
                    "\n"
                    "def run():\n"
                    "    return User.save()\n",
                )
            },
        )
        assert (
            "app.py::run",
            "app.py::User::save",
            0.93,
            "receiver_same_file",
        ) in _edges(parsed, tmp_path)

    def test_a_repo_wide_unique_name_resolves_as_a_guess(self, tmp_path: Path) -> None:
        parsed = _parse_all(
            tmp_path,
            {
                "lib.py": ("python", "def only_one_of_these():\n    return 1\n"),
                "caller.py": ("python", "def run():\n    return only_one_of_these()\n"),
            },
        )
        assert (
            "caller.py::run",
            "lib.py::only_one_of_these",
            0.50,
            "global_unique",
        ) in _edges(parsed, tmp_path)

    def test_a_repo_wide_ambiguous_name_resolves_to_nothing(self, tmp_path: Path) -> None:
        parsed = _parse_all(
            tmp_path,
            {
                "a.py": ("python", "def shared():\n    return 1\n"),
                "b.py": ("python", "def shared():\n    return 2\n"),
                "caller.py": ("python", "def run():\n    return shared()\n"),
            },
        )
        assert _edges(parsed, tmp_path) == []

    def test_receiver_is_a_module_alias(self, tmp_path: Path) -> None:
        parsed = _parse_all(
            tmp_path,
            {
                "models.py": ("python", "def build():\n    return 1\n"),
                "caller.py": ("python", "import models\n\ndef run():\n    return models.build()\n"),
            },
        )
        _link_imports(parsed, {"caller.py": {"models": "models.py"}})
        assert (
            "caller.py::run",
            "models.py::build",
            0.88,
            "module_alias",
        ) in _edges(parsed, tmp_path)

    def test_jvm_bare_call_reaches_a_same_package_sibling(self, tmp_path: Path) -> None:
        parsed = _parse_all(
            tmp_path,
            {
                "src/com/example/Helper.java": (
                    "java",
                    "package com.example;\n\npublic class Helper {\n    Helper() {}\n}\n",
                ),
                "src/com/example/Main.java": (
                    "java",
                    "package com.example;\n\n"
                    "public class Main {\n"
                    "    void run() {\n"
                    "        new Helper();\n"
                    "    }\n"
                    "}\n",
                ),
            },
        )
        hits = [e for e in _edges(parsed, tmp_path) if e[3] == "same_package"]
        # The sibling's flat symbol index is last-wins, so the constructor and
        # not the class is what ``Helper`` names by the time the tier reads it.
        assert hits == [
            (
                "src/com/example/Main.java::Main::run",
                "src/com/example/Helper.java::Helper::Helper",
                0.90,
                "same_package",
            )
        ]

    def test_jvm_bare_call_does_not_reach_a_sibling_classes_member(
        self, tmp_path: Path
    ) -> None:
        """``copy(..)`` in a lambda is its receiver's, not a sibling data class's."""
        parsed = _parse_all(
            tmp_path,
            {
                "src/p/Query.kt": ("kotlin", "package p\n\ndata class Query(val a: Int)\n"),
                "src/p/Other.kt": ("kotlin", "package p\n\ndata class Other(val b: Int)\n"),
                "src/p/Repo.kt": (
                    "kotlin",
                    "package p\n\nfun sync(v: Versions) {\n    v.update { copy(a = 1) }\n}\n",
                ),
            },
        )
        assert not [e for e in _edges(parsed, tmp_path) if e[1].endswith("::copy")]

    def test_jvm_bare_call_reaches_a_top_level_function_a_later_member_shares(
        self, tmp_path: Path
    ) -> None:
        """A sibling's member indexed after its top-level ``load`` does not hide it."""
        parsed = _parse_all(
            tmp_path,
            {
                "src/p/Util.kt": (
                    "kotlin",
                    "package p\n\nfun load() {}\n\nclass Cache {\n    fun load() {}\n}\n",
                ),
                "src/p/Main.kt": ("kotlin", "package p\n\nfun main() {\n    load()\n}\n"),
            },
        )
        assert ("src/p/Main.kt::main", "src/p/Util.kt::load", 0.90, "same_package") in _edges(
            parsed, tmp_path
        )

    def test_a_target_name_declared_nowhere_resolves_to_nothing(self, tmp_path: Path) -> None:
        """The population the cascade spends most of its budget on."""
        parsed = _parse_all(
            tmp_path,
            {
                "caller.py": (
                    "python",
                    "def run(obj):\n    obj.never_declared_anywhere()\n    "
                    "also_never_declared()\n",
                )
            },
        )
        assert _edges(parsed, tmp_path) == []


class _Spy:
    """Records that a strategy was consulted, and declines to resolve."""

    def __init__(self) -> None:
        self.calls: list[str] = []

    def wrap(self, monkeypatch: pytest.MonkeyPatch, name: str) -> None:
        original = getattr(CallResolver, name)

        def spy(inner_self, *args, **kwargs):
            self.calls.append(name)
            return original(inner_self, *args, **kwargs)

        monkeypatch.setattr(CallResolver, name, spy)


_LANGUAGE_STRATEGIES = (
    "_resolve_go_same_package",
    "_resolve_go_package_call",
    "_resolve_jvm_same_package",
    "_resolve_java_same_package_unique",
    "_resolve_jvm_receiver_same_package",
    "_resolve_cpp_same_target",
)

# Declares the called names elsewhere, so a dispatch test measures dispatch and
# not the reject-early gate. Kotlin so nothing else in these repos can match it.
_DECOY = (
    "kotlin",
    "class Decoy {\n    fun elsewhere() {}\n    fun Elsewhere() {}\n}\n",
)


@pytest.fixture
def spy(monkeypatch: pytest.MonkeyPatch) -> _Spy:
    recorder = _Spy()
    for name in _LANGUAGE_STRATEGIES:
        recorder.wrap(monkeypatch, name)
    return recorder


class TestLanguageDispatch:
    """Which language-specific strategies a file reaches, and which it does not."""

    def test_every_registered_strategy_exists(self) -> None:
        for strategies in _LANGUAGE_CALL_STRATEGIES.values():
            for name in strategies.free + strategies.member:
                assert callable(getattr(CallResolver, name, None)), name

    @pytest.mark.parametrize(
        ("rel", "lang", "source", "expected"),
        [
            (
                "main.go",
                "go",
                "package main\n\nfunc run() {\n\telsewhere()\n}\n",
                ["_resolve_go_same_package"],
            ),
            (
                "Main.java",
                "java",
                "class Main {\n    void run() {\n        elsewhere();\n    }\n}\n",
                # java gates the package tier on uniqueness, kotlin does not.
                ["_resolve_java_same_package_unique"],
            ),
            (
                "main.cc",
                "cpp",
                "void run() {\n  elsewhere();\n}\n",
                ["_resolve_cpp_same_target"],
            ),
            ("main.py", "python", "def run():\n    elsewhere()\n", []),
            ("main.rs", "rust", "fn run() {\n    elsewhere();\n}\n", []),
        ],
    )
    def test_a_bare_call_consults_only_its_own_languages_strategies(
        self,
        tmp_path: Path,
        spy: _Spy,
        rel: str,
        lang: str,
        source: str,
        expected: list[str],
    ) -> None:
        parsed = _parse_all(tmp_path, {rel: (lang, source), "Decoy.kt": _DECOY})
        _edges(parsed, tmp_path)
        assert spy.calls == expected

    def test_a_member_call_consults_only_its_own_languages_strategies(
        self, tmp_path: Path, spy: _Spy
    ) -> None:
        parsed = _parse_all(
            tmp_path,
            {
                "main.go": ("go", "package main\n\nfunc run() {\n\tpkg.Elsewhere()\n}\n"),
                "main.py": ("python", "def run(pkg):\n    pkg.elsewhere()\n"),
                "Decoy.kt": _DECOY,
            },
        )
        _edges(parsed, tmp_path)
        assert spy.calls == ["_resolve_go_package_call"]

    def test_an_undeclared_name_reaches_no_strategy_at_all(
        self, tmp_path: Path, spy: _Spy
    ) -> None:
        """The reject-early gate: nothing declares it, so nothing can match it."""
        parsed = _parse_all(
            tmp_path,
            {
                "main.go": (
                    "go",
                    "package main\n\nfunc run() {\n\tnowhere()\n\tpkg.Nowhere()\n}\n",
                )
            },
        )
        assert _edges(parsed, tmp_path) == []
        assert spy.calls == []

    def test_a_language_strategy_runs_before_the_import_tiers(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Go's package tier owns a name an import tier would also answer."""
        order: list[str] = []
        for name in ("_resolve_go_same_package", "_merged_symbols_for"):
            original = getattr(CallResolver, name)

            def spy(inner_self, *args, _name=name, _original=original, **kwargs):
                order.append(_name)
                return _original(inner_self, *args, **kwargs)

            monkeypatch.setattr(CallResolver, name, spy)

        parsed = _parse_all(
            tmp_path,
            {
                "pkg/helper.go": ("go", "package pkg\n\nfunc Helper() int {\n\treturn 1\n}\n"),
                "pkg/main.go": ("go", "package pkg\n\nfunc run() int {\n\treturn Helper()\n}\n"),
            },
        )
        edges = _edges(parsed, tmp_path, {"pkg/main.go": {"pkg/helper.go"}, "pkg/helper.go": set()})
        assert (
            "pkg/main.go::run",
            "pkg/helper.go::Helper",
            0.90,
            "same_package",
        ) in edges
        assert order == ["_resolve_go_same_package"]


class TestFieldTypedReceiver:
    """A receiver typed from the enclosing class rather than the calling body.

    The ordering is the contract: a local of the same name shadows the field,
    so the body's answer has to win outright.
    """

    def test_a_private_field_types_its_receiver(self, tmp_path: Path) -> None:
        parsed = _parse_all(
            tmp_path,
            {
                "Api.cs": (
                    "csharp",
                    "public class Api\n{\n"
                    "    private readonly RouteFinder _finder;\n"
                    "    public int Run() { return _finder.Find(); }\n"
                    "}\n",
                ),
                "RouteFinder.cs": (
                    "csharp",
                    "public class RouteFinder\n{\n    public int Find() { return 1; }\n}\n",
                ),
            },
        )
        assert (
            "Api.cs::Api::Run",
            "RouteFinder.cs::RouteFinder::Find",
            0.75,
            "receiver_field_global",
        ) in _edges(parsed, tmp_path)

    def test_a_local_shadowing_a_field_wins(self, tmp_path: Path) -> None:
        parsed = _parse_all(
            tmp_path,
            {
                "Api.cs": (
                    "csharp",
                    "public class Api\n{\n"
                    "    private readonly RouteFinder _thing;\n"
                    "    public int Run() { OtherFinder _thing = Make(); return _thing.Find(); }\n"
                    "}\n",
                ),
                "RouteFinder.cs": (
                    "csharp",
                    "public class RouteFinder\n{\n    public int Find() { return 1; }\n}\n",
                ),
                "OtherFinder.cs": (
                    "csharp",
                    "public class OtherFinder\n{\n    public int Find() { return 2; }\n}\n",
                ),
            },
        )
        edges = _edges(parsed, tmp_path)
        assert (
            "Api.cs::Api::Run",
            "OtherFinder.cs::OtherFinder::Find",
            0.75,
            "receiver_typed_global",
        ) in edges
        assert not [e for e in edges if e[3].startswith("receiver_field_")]

    def test_a_field_whose_type_lacks_the_method_yields_no_edge(self, tmp_path: Path) -> None:
        """The validator is the whole safety argument for a text scan."""
        parsed = _parse_all(
            tmp_path,
            {
                "Api.cs": (
                    "csharp",
                    "public class Api\n{\n"
                    "    private readonly RouteFinder _finder;\n"
                    "    public int Run() { return _finder.Missing(); }\n"
                    "}\n",
                ),
                "RouteFinder.cs": (
                    "csharp",
                    "public class RouteFinder\n{\n    public int Find() { return 1; }\n}\n",
                ),
            },
        )
        assert not [e for e in _edges(parsed, tmp_path) if e[3].startswith("receiver_field_")]

    @pytest.mark.parametrize(
        "member",
        [
            "public Box Rules { get; } = new Box();",
            "public Box Rules => _box;",
            "private readonly Box Rules;",
        ],
    )
    def test_a_csharp_pascal_case_member_types_its_receiver(
        self, tmp_path: Path, member: str
    ) -> None:
        """``Rules.Add(1)``: no type is named ``Rules``, so the property is the receiver."""
        parsed = _parse_all(
            tmp_path,
            {
                "V.cs": (
                    "csharp",
                    f"class V\n{{\n    {member}\n    void Run() {{ Rules.Add(1); }}\n}}\n",
                ),
                "Box.cs": ("csharp", "public class Box\n{\n    public void Add(int x) { }\n}\n"),
            },
        )
        assert ("V.cs::V::Run", "Box.cs::Box::Add", 0.75, "receiver_field_global") in _edges(
            parsed, tmp_path
        )

    def test_a_csharp_type_of_the_receiver_s_name_still_wins(self, tmp_path: Path) -> None:
        """A static ``Rules.Add`` the repo declares is read before the property."""
        parsed = _parse_all(
            tmp_path,
            {
                "V.cs": (
                    "csharp",
                    "class V\n{\n    public Box Rules { get; }\n"
                    "    void Run() { Rules.Add(1); }\n}\n",
                ),
                "Box.cs": ("csharp", "public class Box\n{\n    public void Add(int x) { }\n}\n"),
                "Rules.cs": (
                    "csharp",
                    "public static class Rules\n{\n    public static void Add(int x) { }\n}\n",
                ),
            },
        )
        callees = {e[1] for e in _edges(parsed, tmp_path) if e[0] == "V.cs::V::Run"}
        assert callees == {"Rules.cs::Rules::Add"}

    def test_a_csharp_property_an_ancestor_declares(self, tmp_path: Path) -> None:
        parsed = _parse_all(
            tmp_path,
            {
                "V.cs": ("csharp", "class V : Base\n{\n    void Run() { Rules.Add(1); }\n}\n"),
                "Base.cs": (
                    "csharp",
                    "abstract class Base\n{\n    protected Box Rules { get; set; }\n}\n",
                ),
                "Box.cs": ("csharp", "public class Box\n{\n    public void Add(int x) { }\n}\n"),
            },
        )
        resolver = CallResolver(
            parsed,
            {p: set() for p in parsed},
            repo_path=str(tmp_path),
            heritage_parents={"V.cs::V": {"Base.cs::Base"}},
        )
        edges = [
            (rc.callee_id, rc.origin) for rc in resolver.resolve_file("V.cs", parsed["V.cs"].calls)
        ]
        assert edges == [("Box.cs::Box::Add", "receiver_field_global")]

    def test_a_capitalised_receiver_no_member_names_gets_no_edge(self, tmp_path: Path) -> None:
        """``Console.WriteLine`` is the BCL's, whatever repo class has a ``WriteLine``."""
        parsed = _parse_all(
            tmp_path,
            {
                "V.cs": ("csharp", "class V\n{\n    void Run() { Console.WriteLine(1); }\n}\n"),
                "Box.cs": ("csharp", "public class Box\n{\n    public void WriteLine(int x) { }\n}\n"),
            },
        )
        assert not [e for e in _edges(parsed, tmp_path) if e[0] == "V.cs::V::Run"]

    @pytest.mark.parametrize(
        "holder",
        [
            "void Run()\n    {\n        Result Check = Compute();\n    }",
            "public int P\n    {\n        get\n        {\n            Result Check = Compute();\n"
            "            return 1;\n        }\n    }",
            "Action A = () =>\n    {\n        Result Check = Compute();\n    };",
        ],
        ids=["method", "accessor", "lambda"],
    )
    def test_a_csharp_body_local_types_no_receiver_elsewhere(
        self, tmp_path: Path, holder: str
    ) -> None:
        """``Result Check = ..`` inside a body is that body's local, not a field."""
        parsed = _parse_all(
            tmp_path,
            {
                "V.cs": ("csharp", f"class V\n{{\n    {holder}\n    void Other() {{ Check.Go(); }}\n}}\n"),
                "Result.cs": ("csharp", "public class Result\n{\n    public void Go() { }\n}\n"),
            },
        )
        assert not [e for e in _edges(parsed, tmp_path) if e[1] == "Result.cs::Result::Go"]

    def test_a_csharp_field_beside_an_accessor_local_still_types(self, tmp_path: Path) -> None:
        parsed = _parse_all(
            tmp_path,
            {
                "V.cs": (
                    "csharp",
                    "namespace N\n{\n    record V\n    {\n        Result Check = Compute();\n"
                    "        public int P { get { Other Check = null; return 1; } }\n"
                    "        void Run() { Check.Go(); }\n    }\n}\n",
                ),
                "Result.cs": ("csharp", "public class Result\n{\n    public void Go() { }\n}\n"),
            },
        )
        assert [e[0] for e in _edges(parsed, tmp_path) if e[1] == "Result.cs::Result::Go"] == [
            "V.cs::V::Run"
        ]

    def test_a_capitalised_parameter_shadows_the_property(self, tmp_path: Path) -> None:
        parsed = _parse_all(
            tmp_path,
            {
                "V.cs": (
                    "csharp",
                    "class V\n{\n    public Box Rules { get; }\n"
                    "    void Run(Other Rules) { Rules.Add(1); }\n}\n",
                ),
                "Box.cs": ("csharp", "public class Box\n{\n    public void Add(int x) { }\n}\n"),
            },
        )
        assert not [e for e in _edges(parsed, tmp_path) if e[1] == "Box.cs::Box::Add"]

    def test_a_kotlin_constructor_property_types_its_receiver(self, tmp_path: Path) -> None:
        """Hilt's `@Inject constructor(private val api: Api)`, read bare and through `this`."""
        parsed = _parse_all(
            tmp_path,
            {
                "app/Repo.kt": (
                    "kotlin",
                    "package app\n\nclass Repo @Inject constructor(\n"
                    "    private val api: Api,\n    val dao: Dao\n) {\n"
                    "    fun load() {\n        api.fetch()\n        this.dao.read()\n    }\n}\n",
                ),
                "app/Api.kt": (
                    "kotlin",
                    "package app\n\nclass Api {\n    fun fetch() {}\n}\n"
                    "class Dao {\n    fun read() {}\n}\n",
                ),
            },
        )
        edges = _edges(parsed, tmp_path)
        for callee in ("app/Api.kt::Api::fetch", "app/Api.kt::Dao::read"):
            assert ("app/Repo.kt::Repo::load", callee, 0.90, "receiver_field_same_package") in edges

    @staticmethod
    def _kotlin_destructuring_edges(
        tmp_path: Path, body: str, shapes: str = "data class Reading(val n: Norm, val x: Int)\n"
    ) -> list[tuple[str, str, float, str]]:
        parsed = _parse_all(
            tmp_path,
            {"k.kt": ("kotlin", f"{shapes}class Norm {{ fun size() = 1 }}\n{body}")},
        )
        return _edges(parsed, tmp_path)

    def test_a_kotlin_destructured_local_takes_its_component_type(self, tmp_path: Path) -> None:
        edges = self._kotlin_destructuring_edges(
            tmp_path, "fun f(p: Reading) {\n    val (n, x) = p\n    n.size()\n}\n"
        )
        assert [e for e in edges if e[:2] == ("k.kt::f", "k.kt::Norm::size")]
        assert all(e[3].startswith("receiver_typed") for e in edges if e[1] == "k.kt::Norm::size")

    def test_a_kotlin_destructured_local_is_read_by_position(self, tmp_path: Path) -> None:
        edges = self._kotlin_destructuring_edges(
            tmp_path,
            "fun f(p: Reading) {\n    val (_, m) = p\n    m.size()\n}\n",
            "data class Reading(val n: Int, val x: Norm)\n",
        )
        assert ("k.kt::f", "k.kt::Norm::size") in {e[:2] for e in edges}

    def test_a_kotlin_destructured_local_of_a_local_source(self, tmp_path: Path) -> None:
        edges = self._kotlin_destructuring_edges(
            tmp_path, "fun f() {\n    val p: Reading = load()\n    val (n, x) = p\n    n.size()\n}\n"
        )
        assert ("k.kt::f", "k.kt::Norm::size") in {e[:2] for e in edges}

    def test_a_kotlin_destructuring_types_nothing_it_cannot_read(self, tmp_path: Path) -> None:
        for body in (
            # a component past the class's own, an unknown type, an untyped source
            "fun f(p: Reading) {\n    val (a, b, c) = p\n    c.size()\n}\n",
            "fun f(p: Reading) {\n    val (a, b) = p\n    b.size()\n}\n",
            "fun f() {\n    val (n, x) = make()\n    n.size()\n}\n",
            "fun f(p: Reading) {\n    val (_, x) = p\n    n.size()\n}\n",
            # a lambda parameter of the same name hides the component
            "fun f(p: Reading) {\n    val (n, x) = p\n    run { n -> n.size() }\n}\n",
        ):
            edges = self._kotlin_destructuring_edges(tmp_path, body)
            assert "k.kt::Norm::size" not in {e[1] for e in edges}, body

    def test_a_kotlin_destructuring_component_of_an_unknown_type_is_untyped(
        self, tmp_path: Path
    ) -> None:
        edges = self._kotlin_destructuring_edges(
            tmp_path,
            "fun f(p: Reading) {\n    val (n, x) = p\n    n.size()\n}\n",
            "data class Reading(val n: Missing, val x: Int)\n",
        )
        assert "k.kt::Norm::size" not in {e[1] for e in edges}

    def test_a_swift_stored_property_types_its_receiver(self, tmp_path: Path) -> None:
        """An init-assigned `let`, read bare and through `self`."""
        parsed = _parse_all(
            tmp_path,
            {
                "Repo.swift": (
                    "swift",
                    "final class Repo {\n    private let api: Api\n    var dao: Dao\n\n"
                    "    init(api: Api, dao: Dao) {\n        self.api = api\n"
                    "        self.dao = dao\n    }\n\n"
                    "    func load() {\n        api.fetch()\n        self.dao.read()\n    }\n}\n",
                ),
                "Api.swift": (
                    "swift",
                    "final class Api {\n    func fetch() {}\n}\n"
                    "final class Dao {\n    func read() {}\n}\n",
                ),
            },
        )
        edges = _edges(parsed, tmp_path)
        for callee in ("Api.swift::Api::fetch", "Api.swift::Dao::read"):
            assert ("Repo.swift::Repo::load", callee, 0.75, "receiver_field_global") in edges

    @pytest.mark.parametrize(
        ("rel", "lang", "source", "method"),
        [
            (
                "Repo.kt",
                "kotlin",
                "class Repo(private val api: Api) {\n"
                "    fun a() { api.nothing() }\n"
                "    fun b(items: List<X>) { items.forEach { api -> api.nothing() } }\n"
                "    fun c() { val api = make()\n        api.nothing() }\n}\n"
                "class Api { fun nothing() {} }\n",
                "nothing",
            ),
            (
                "Repo.swift",
                "swift",
                "final class Repo {\n    private let api: Api\n"
                "    func a() { api.nothing() }\n"
                "    func b(items: [X]) { items.forEach { api in api.nothing() } }\n"
                "    func c() { let api = make()\n        api.nothing() }\n}\n"
                "final class Api { func nothing() {} }\n",
                "nothing",
            ),
            (
                "Repo.java",
                "java",
                "class Repo {\n    private final Api api = new Api();\n"
                "    void a() { api.nothing(); }\n"
                "    void b(List<X> items) { items.forEach(api -> api.nothing()); }\n"
                "    void c() { var api = make(); api.nothing(); }\n}\n"
                "class Api { void nothing() {} }\n",
                "nothing",
            ),
            (
                "Repo.cs",
                "csharp",
                "class Repo {\n    private readonly Api api;\n"
                "    void A() { api.Nothing(); }\n"
                "    void B(List<X> items) { items.ForEach(api => api.Nothing()); }\n"
                "    void C() { var api = Make(); api.Nothing(); }\n}\n"
                "class Api { public void Nothing() {} }\n",
                "Nothing",
            ),
            (
                "lib/repo.dart",
                "dart",
                "class Repo {\n  final Api api;\n  Repo(this.api);\n"
                "  void a() { api.nothing(); }\n"
                "  void b(List<X> items) { items.map((api) => api.nothing()); }\n"
                "  void c() { final api = make();\n    api.nothing(); }\n}\n"
                "class Api { void nothing() {} }\n",
                "nothing",
            ),
        ],
    )
    def test_an_untyped_local_or_lambda_parameter_shadows_the_field(
        self, tmp_path: Path, rel: str, lang: str, source: str, method: str
    ) -> None:
        """`{ api -> api.m() }` names the lambda's parameter, not the field.

        Only the field origin is asserted: Java's same-file name tier still
        binds `api.nothing()` by name alone, which is not this scope's doing.
        """
        edges = _edges(_parse_all(tmp_path, {rel: (lang, source)}), tmp_path)
        callers = {
            e[0].rsplit("::", 1)[-1]
            for e in edges
            if e[1] == f"{rel}::Api::{method}" and e[3].startswith("receiver_field_")
        }
        assert callers == {"a" if lang != "csharp" else "A"}

    def test_a_swift_optional_binding_of_the_field_keeps_it(self, tmp_path: Path) -> None:
        """`guard let client else` unwraps the field itself, not a new local."""
        source = (
            "final class Repo {\n    var client: Api?\n"
            "    func a() { guard let client else { return }\n        client.nothing() }\n"
            "    func b() { if let client = self.client { client.nothing() } }\n}\n"
            "final class Api { func nothing() {} }\n"
        )
        edges = _edges(_parse_all(tmp_path, {"Repo.swift": ("swift", source)}), tmp_path)
        callers = {e[0] for e in edges if e[3].startswith("receiver_field_")}
        assert callers == {"Repo.swift::Repo::a", "Repo.swift::Repo::b"}

    def test_a_dart_field_and_local_type_their_receivers(self, tmp_path: Path) -> None:
        """A field set by an initialising formal, and a `final x = Foo()` local."""
        parsed = _parse_all(
            tmp_path,
            {
                "lib/repo.dart": (
                    "dart",
                    "import 'api.dart';\n\nclass Repo {\n  final Api api;\n  Repo(this.api);\n\n"
                    "  void load() {\n    api.fetch();\n    final store = Store();\n"
                    "    store.get();\n    api.missing();\n  }\n}\n",
                ),
                "lib/api.dart": (
                    "dart",
                    "class Api {\n  void fetch() {}\n}\nclass Store {\n  void get() {}\n}\n",
                ),
            },
        )
        _link_imports(parsed, {"lib/repo.dart": {"api.dart": "lib/api.dart"}})
        edges = _edges(parsed, tmp_path, {"lib/repo.dart": {"lib/api.dart"}, "lib/api.dart": set()})
        caller = "lib/repo.dart::Repo::load"
        assert (caller, "lib/api.dart::Api::fetch", 0.88, "receiver_field_import") in edges
        assert (caller, "lib/api.dart::Store::get", 0.88, "receiver_typed_import") in edges
        assert not [e for e in edges if e[1].endswith("::missing")]

    def test_a_nested_class_field_types_its_receiver(self, tmp_path: Path) -> None:
        """A nested class's id carries its outer class; its methods' ids do not."""
        parsed = _parse_all(
            tmp_path,
            {
                "p/Token.java": (
                    "java",
                    "package p;\n"
                    "abstract class Token {\n"
                    "    static final class Chars extends Token {\n"
                    "        final TokenData data = new TokenData();\n"
                    "        Chars data(String str) { data.set(str); return this; }\n"
                    "    }\n"
                    "}\n",
                ),
                "p/TokenData.java": (
                    "java",
                    "package p;\nclass TokenData {\n    void set(String str) { }\n}\n",
                ),
                "p/Tag.java": (
                    "java",
                    "package p;\npublic class Tag {\n    public Tag set(int option) { return this; }\n}\n",
                ),
            },
        )
        assert (
            "p/Token.java::Chars::data",
            "p/TokenData.java::TokenData::set",
            0.90,
            "receiver_field_same_package",
        ) in _edges(parsed, tmp_path)

    def test_two_nested_classes_sharing_a_name_type_no_field(self, tmp_path: Path) -> None:
        """Both ``Holder.run`` bodies mint one id, so which class it is stays open."""
        parsed = _parse_all(
            tmp_path,
            {
                "p/Pair.java": (
                    "java",
                    "package p;\n"
                    "class First {\n"
                    "    static class Holder {\n"
                    "        Finder f;\n"
                    "        int run() { return f.find(); }\n"
                    "    }\n"
                    "}\n"
                    "class Second {\n"
                    "    static class Holder {\n"
                    "        Other f;\n"
                    "        int run() { return f.find(); }\n"
                    "    }\n"
                    "}\n",
                ),
                "p/Finder.java": (
                    "java",
                    "package p;\nclass Finder {\n    int find() { return 1; }\n}\n",
                ),
                "p/Other.java": (
                    "java",
                    "package p;\nclass Other {\n    int find() { return 2; }\n}\n",
                ),
            },
        )
        assert not [e for e in _edges(parsed, tmp_path) if e[3].startswith("receiver_field_")]

    def test_a_nested_class_reaches_an_inherited_method(self, tmp_path: Path) -> None:
        """The hierarchy is keyed on the nested class's own id, outer name and all."""
        parsed = _parse_all(
            tmp_path,
            {
                "Token.cs": (
                    "csharp",
                    "class Token\n{\n"
                    "    class Chars : Base\n    {\n"
                    "        void Clear() { this.Reset(); }\n"
                    "    }\n}\n",
                ),
                "Base.cs": ("csharp", "class Base\n{\n    public void Reset() { }\n}\n"),
                # A second declaration keeps the bare-name tiers from answering,
                # so only the hierarchy can.
                "Other.cs": ("csharp", "class Other\n{\n    public void Reset() { }\n}\n"),
            },
        )
        resolver = CallResolver(
            parsed,
            {p: set() for p in parsed},
            repo_path=str(tmp_path),
            heritage_parents={"Token.cs::Token::Chars": {"Base.cs::Base"}},
        )
        edges = [
            (rc.caller_id, rc.callee_id, rc.origin)
            for rc in resolver.resolve_file("Token.cs", parsed["Token.cs"].calls)
        ]
        assert ("Token.cs::Chars::Clear", "Base.cs::Base::Reset", "self_inherited") in edges


_GO_DETECT = (
    "go",
    "package detect\n\n"
    "type Detector struct{}\n\n"
    "type Other struct{}\n\n"
    "func NewDetector() *Detector { return &Detector{} }\n\n"
    "func NewPair() (*Detector, error) { return &Detector{}, nil }\n\n"
    "func NewOther() *Other { return &Other{} }\n\n"
    "func (d *Detector) Child() *Other { return &Other{} }\n\n"
    "func (d *Detector) Scan() int { return 1 }\n\n"
    "func (o *Other) Scan() int { return 2 }\n\n"
    "func (o *Other) Walk() int { return 3 }\n",
)


def _go_method_edges(tmp_path: Path, body: str) -> list[tuple[str, str, float, str]]:
    """Method edges from ``cmd/run.go::run`` whose body is *body*."""
    parsed = _parse_all(
        tmp_path,
        {
            "detect/detect.go": _GO_DETECT,
            "cmd/run.go": (
                "go",
                'package cmd\n\nimport "example.com/app/detect"\n\n'
                f"func run(ok bool) {{\n{body}}}\n",
            ),
        },
    )
    _link_imports(parsed, {"cmd/run.go": {"example.com/app/detect": "detect/detect.go"}})
    edges = _edges(
        parsed, tmp_path, {"cmd/run.go": {"detect/detect.go"}, "detect/detect.go": set()}
    )
    return [e for e in edges if e[0] == "cmd/run.go::run" and e[1].count("::") == 2]


class TestGoCallTypedLocal:
    """``x := pkg.New(..)`` types ``x`` from ``New``'s declared return type."""

    def test_a_constructor_result_types_its_receiver(self, tmp_path: Path) -> None:
        edges = _go_method_edges(tmp_path, "\td := detect.NewDetector()\n\td.Scan()\n")
        assert [e[1] for e in edges] == ["detect/detect.go::Detector::Scan"]
        assert edges[0][3].startswith("receiver_typed_")

    def test_the_first_of_several_results_is_the_type(self, tmp_path: Path) -> None:
        body = "\td, err := detect.NewPair()\n\t_ = err\n\td.Scan()\n"
        edges = _go_method_edges(tmp_path, body)
        assert [e[1] for e in edges] == ["detect/detect.go::Detector::Scan"]

    def test_a_local_typed_from_a_method_on_an_earlier_one(self, tmp_path: Path) -> None:
        body = "\td := detect.NewDetector()\n\tc := d.Child()\n\tc.Walk()\n"
        assert sorted(e[1] for e in _go_method_edges(tmp_path, body)) == [
            "detect/detect.go::Detector::Child",
            "detect/detect.go::Other::Walk",
        ]

    def test_two_blocks_declaring_different_types_type_neither(self, tmp_path: Path) -> None:
        """Each ``:=`` is its own block's variable, and which one a call sees
        is not read from the text, so the name gets no type."""
        body = (
            "\tif ok {\n\t\td := detect.NewDetector()\n\t\td.Scan()\n\t} else {\n"
            "\t\td := detect.NewOther()\n\t\td.Scan()\n\t}\n"
        )
        assert _go_method_edges(tmp_path, body) == []

    def test_a_chained_right_hand_side_is_not_the_head_s_type(self, tmp_path: Path) -> None:
        """``x`` holds ``Child``'s result, never ``NewDetector``'s."""
        body = "\tx := detect.NewDetector().Child()\n\tx.Scan()\n"
        targets = [e[1] for e in _go_method_edges(tmp_path, body)]
        assert "detect/detect.go::Detector::Scan" not in targets


    def test_a_declared_name_keeps_its_declaration_s_type(self, tmp_path: Path) -> None:
        """A call-typed ``:=`` of a name a literal already types adds nothing,
        so the existing reading is neither changed nor refused."""
        body = (
            "\tc := &detect.Other{}\n\tif ok {\n\t\tc := detect.NewOther()\n\t\t_ = c\n\t}\n"
            "\tc.Walk()\n"
        )
        targets = [e[1] for e in _go_method_edges(tmp_path, body)]
        assert targets == ["detect/detect.go::Other::Walk"]


    def test_a_callee_reached_by_a_repo_wide_guess_types_nothing(
        self, tmp_path: Path
    ) -> None:
        """``fs.Open`` on an interface lands on another package's ``Fs`` only
        by name; its return type must not seed a second guess."""
        parsed = _parse_all(
            tmp_path,
            {
                "app/fs.go": (
                    "go",
                    "package app\n\ntype Fs interface {\n\tOpen() File\n}\n\n"
                    "type File interface {\n\tClose() error\n}\n\n"
                    "func Read(fs Fs) {\n\tf := fs.Open()\n\tf.Close()\n}\n",
                ),
                "gcs/fs.go": (
                    "go",
                    "package gcs\n\ntype Fs struct{}\n\ntype GcsFile struct{}\n\n"
                    "func (fs *Fs) Open() *GcsFile { return nil }\n\n"
                    "func (f *GcsFile) Close() error { return nil }\n",
                ),
            },
        )
        edges = _edges(parsed, tmp_path)
        assert "gcs/fs.go::GcsFile::Close" not in [e[1] for e in edges]


    def test_a_method_in_a_sibling_file_of_the_type_s_package(self, tmp_path: Path) -> None:
        """Go puts methods in any file of the package, not only the type's."""
        parsed = _parse_all(
            tmp_path,
            {
                "detect/detect.go": (
                    "go",
                    "package detect\n\ntype Detector struct{}\n\n"
                    "func NewDetector() *Detector { return &Detector{} }\n",
                ),
                "detect/baseline.go": (
                    "go",
                    "package detect\n\nfunc (d *Detector) AddBaseline() error { return nil }\n",
                ),
                "cmd/run.go": (
                    "go",
                    'package cmd\n\nimport "example.com/app/detect"\n\n'
                    "func run() {\n\td := detect.NewDetector()\n\td.AddBaseline()\n}\n",
                ),
            },
        )
        _link_imports(parsed, {"cmd/run.go": {"example.com/app/detect": "detect/detect.go"}})
        edges = _edges(
            parsed,
            tmp_path,
            {
                "cmd/run.go": {"detect/detect.go"},
                "detect/detect.go": set(),
                "detect/baseline.go": set(),
            },
        )
        assert (
            "cmd/run.go::run",
            "detect/baseline.go::Detector::AddBaseline",
            0.88,
            "receiver_typed_import",
        ) in edges


    def test_a_same_named_type_in_another_package_does_not_answer(
        self, tmp_path: Path
    ) -> None:
        """``Open`` returns ``detect``'s own ``Store``; ``other.Store`` shares
        only the name, and the name is all a repo-wide lookup would see."""
        parsed = _parse_all(
            tmp_path,
            {
                "detect/store.go": (
                    "go",
                    "package detect\n\ntype Store interface {\n\tSave() int\n}\n\n"
                    "func Open() Store { return nil }\n",
                ),
                "other/store.go": (
                    "go",
                    "package other\n\ntype Store struct{}\n\n"
                    "func (s *Store) Save() int { return 1 }\n",
                ),
                "cmd/run.go": (
                    "go",
                    'package cmd\n\nimport "example.com/app/detect"\n\n'
                    "func run() {\n\ts := detect.Open()\n\ts.Save()\n}\n",
                ),
            },
        )
        _link_imports(parsed, {"cmd/run.go": {"example.com/app/detect": "detect/store.go"}})
        edges = _edges(
            parsed,
            tmp_path,
            {"cmd/run.go": {"detect/store.go"}, "detect/store.go": set(), "other/store.go": set()},
        )
        assert "other/store.go::Store::Save" not in [e[1] for e in edges]


class TestPythonTypedReceiver:
    """Python reaches the same strategy through its own declaration shapes."""

    def test_a_constructed_local_types_its_receiver(self, tmp_path: Path) -> None:
        parsed = _parse_all(
            tmp_path,
            {
                "run.py": (
                    "python",
                    "def run():\n    graph = DependencyGraph()\n    graph.add_arc(1)\n",
                ),
                "graph.py": (
                    "python",
                    "class DependencyGraph:\n    def add_arc(self, obj):\n        return obj\n",
                ),
            },
        )
        assert (
            "run.py::run",
            "graph.py::DependencyGraph::add_arc",
            0.75,
            "receiver_typed_global",
        ) in _edges(parsed, tmp_path)

    def test_an_annotated_parameter_types_its_receiver(self, tmp_path: Path) -> None:
        parsed = _parse_all(
            tmp_path,
            {
                "run.py": (
                    "python",
                    "def run(graph: DependencyGraph):\n    graph.add_arc(1)\n",
                ),
                "graph.py": (
                    "python",
                    "class DependencyGraph:\n    def add_arc(self, obj):\n        return obj\n",
                ),
            },
        )
        assert (
            "run.py::run",
            "graph.py::DependencyGraph::add_arc",
            0.75,
            "receiver_typed_global",
        ) in _edges(parsed, tmp_path)

    def test_a_python_class_attribute_never_types_a_bare_receiver(
        self, tmp_path: Path
    ) -> None:
        """A Python field is reached as ``self.graph``, never as ``graph``.

        So a bare receiver naming a class attribute is a different name, and
        binding the two would be a wrong edge rather than a missed one.
        """
        parsed = _parse_all(
            tmp_path,
            {
                "api.py": (
                    "python",
                    "class Api:\n"
                    "    graph: DependencyGraph\n"
                    "    def run(self):\n"
                    "        graph.add_arc(1)\n",
                ),
                "graph.py": (
                    "python",
                    "class DependencyGraph:\n    def add_arc(self, obj):\n        return obj\n",
                ),
            },
        )
        edges = _edges(parsed, tmp_path)
        assert not [e for e in edges if str(e[3]).startswith("receiver_field_")]
        assert not [e for e in edges if str(e[3]).startswith("receiver_typed_")]


class TestRepoWideReceiverTier:
    """The global tier answers only for the one type of a name.

    Two projects each declaring a ``MainWindow`` are told apart by nothing
    that tier sees, so a call naming neither one's namespace gets no edge
    rather than whichever file sorts first.
    """

    _CALLER = "peek/Peek.UITests/PeekTests.cs"
    _RESIZER = (
        "csharp",
        "namespace ImageResizer.Views\n{\n    public partial class MainWindow\n    {\n"
        "        public void Show() { }\n    }\n}\n",
    )
    _PEEK = (
        "csharp",
        "namespace Peek.UI\n{\n    public partial class MainWindow\n    {\n"
        "        public void Show() { }\n    }\n}\n",
    )

    @staticmethod
    def _test(usings: str = "") -> tuple[str, str]:
        return (
            "csharp",
            f"{usings}namespace Peek.UITests\n{{\n    public class PeekTests\n    {{\n"
            "        public void Opens()\n        {\n"
            "            var w = new MainWindow();\n            w.Show();\n        }\n    }\n}\n",
        )

    def _resolved(
        self,
        tmp_path: Path,
        files: dict[str, tuple[str, str]],
        method: str = "Show",
        imports: dict[str, dict[str, str]] | None = None,
        **resolver_kwargs: object,
    ) -> list[tuple[str, str]]:
        """``(callee, origin)`` for every edge onto a method named *method*."""
        parsed = _parse_all(tmp_path, files)
        targets: dict[str, set[str]] = {p: set() for p in parsed}
        for path, links in (imports or {}).items():
            _link_imports(parsed, {path: links})
            targets[path] = set(links.values())
        resolver = CallResolver(parsed, targets, repo_path=str(tmp_path), **resolver_kwargs)
        return sorted(
            (rc.callee_id, rc.origin)
            for path, pf in parsed.items()
            for rc in resolver.resolve_file(path, pf.calls)
            if rc.callee_id.endswith(f"::{method}")
        )

    def test_two_same_named_types_declaring_the_method_give_no_edge(
        self, tmp_path: Path
    ) -> None:
        files = {
            "resizer/MainWindow.xaml.cs": self._RESIZER,
            "peek/Peek.UI/MainWindow.xaml.cs": self._PEEK,
            self._CALLER: self._test(),
        }
        assert self._resolved(tmp_path, files) == []

    def test_a_same_named_type_that_only_inherits_the_method_gives_no_edge(
        self, tmp_path: Path
    ) -> None:
        """One declaration is not one candidate: the other ``MainWindow`` may be meant."""
        inherits = (
            "csharp",
            "namespace Peek.UI\n{\n    public partial class MainWindow : Window\n    {\n"
            "        public void Close() { }\n    }\n}\n",
        )
        files = {
            "resizer/MainWindow.xaml.cs": self._RESIZER,
            "peek/Peek.UI/MainWindow.xaml.cs": inherits,
            self._CALLER: self._test(),
        }
        assert self._resolved(tmp_path, files) == []

    def test_the_one_type_of_the_name_keeps_its_edge(self, tmp_path: Path) -> None:
        files = {"resizer/MainWindow.xaml.cs": self._RESIZER, self._CALLER: self._test()}
        assert self._resolved(tmp_path, files) == [
            ("resizer/MainWindow.xaml.cs::MainWindow::Show", "receiver_typed_global")
        ]

    def test_the_fragments_of_one_partial_type_count_once(self, tmp_path: Path) -> None:
        crop = (
            "csharp",
            "namespace ImageResizer.Views\n{\n    public partial class MainWindow\n    {\n"
            "        public void Crop() { }\n    }\n}\n",
        )
        files = {
            "resizer/MainWindow.xaml.cs": self._RESIZER,
            "resizer/MainWindow.Crop.cs": crop,
            self._CALLER: self._test(),
        }
        fragments = ("resizer/MainWindow.Crop.cs", "resizer/MainWindow.xaml.cs")
        assert self._resolved(
            tmp_path, files, partial_fragments={(f, "MainWindow"): fragments for f in fragments}
        ) == [("resizer/MainWindow.xaml.cs::MainWindow::Show", "receiver_typed_global")]

    def test_a_using_that_names_the_namespace_keeps_the_edge(self, tmp_path: Path) -> None:
        files = {
            "resizer/MainWindow.xaml.cs": self._RESIZER,
            "peek/Peek.UI/MainWindow.xaml.cs": self._PEEK,
            self._CALLER: self._test("using ImageResizer.Views;\n"),
        }
        imports = {self._CALLER: {"ImageResizer.Views": "resizer/MainWindow.xaml.cs"}}
        assert self._resolved(tmp_path, files, imports=imports) == [
            ("resizer/MainWindow.xaml.cs::MainWindow::Show", "receiver_typed_import")
        ]

    def test_csharp_arity_tells_a_generic_from_its_plain_twin(self, tmp_path: Path) -> None:
        """``Policy`` and ``Policy<T>`` are two types; the receiver's arity picks one."""
        files = {
            "src/Policy.cs": (
                "csharp",
                "namespace P\n{\n    public partial class Policy\n    {\n"
                "        public static void Handle() { }\n"
                "        public void Show() { }\n    }\n}\n",
            ),
            "src/PolicyT.cs": (
                "csharp",
                "namespace P\n{\n    public partial class Policy<TResult>\n    {\n"
                "        public void Show() { }\n    }\n}\n",
            ),
            "src/Use.cs": (
                "csharp",
                "namespace P\n{\n    public class Use\n    {\n"
                "        public void Run(Policy<int> g, Policy p)\n        {\n"
                "            Policy.Handle();\n            g.Show();\n"
                "            p.Show();\n        }\n    }\n}\n",
            ),
        }
        assert self._resolved(tmp_path, files) == [
            ("src/Policy.cs::Policy::Show", "receiver_typed_global"),
            ("src/PolicyT.cs::Policy::Show", "receiver_typed_global"),
        ]
        assert self._resolved(tmp_path, files, "Handle") == [
            ("src/Policy.cs::Policy::Handle", "receiver_global")
        ]

    def test_python_classes_sharing_a_name_give_no_edge(self, tmp_path: Path) -> None:
        graph = "class DependencyGraph:\n    def add_arc(self, obj):\n        return obj\n"
        files = {
            "run.py": ("python", "def run():\n    graph = DependencyGraph()\n    graph.add_arc(1)\n"),
            "a/graph.py": ("python", graph),
            "b/graph.py": ("python", graph),
        }
        assert self._resolved(tmp_path, files, "add_arc") == []


class TestImportedTypeThroughAReExport:
    """An import binds the package, not the module that declares the type.

    ``from pkg import Engine`` names ``pkg/__init__.py``, which re-exports
    ``Engine`` and declares no method of it. Treating that as settling the type
    and then refusing costs every method call on it.
    """

    def _repo(self) -> dict[str, tuple[str, str]]:
        return {
            "app.py": (
                "python",
                "from pkg import Engine\n\n"
                "def run():\n"
                "    engine = Engine()\n"
                "    engine.render(1)\n",
            ),
            "pkg/__init__.py": ("python", "from pkg.engine import Engine\n"),
            "pkg/engine.py": (
                "python",
                "class Engine:\n    def render(self, obj):\n        return obj\n",
            ),
        }

    def test_a_re_exported_type_still_resolves_its_method(self, tmp_path: Path) -> None:
        parsed = _parse_all(tmp_path, self._repo())
        _link_imports(
            parsed,
            {
                "app.py": {"pkg": "pkg/__init__.py"},
                "pkg/__init__.py": {"pkg.engine": "pkg/engine.py"},
            },
        )
        assert (
            "app.py::run",
            "pkg/engine.py::Engine::render",
            0.88,
            "receiver_typed_import",
        ) in _edges(parsed, tmp_path)

    def test_a_bound_file_that_declares_the_pair_answers_directly(
        self, tmp_path: Path
    ) -> None:
        """The chain is a fallback, not a first choice.

        This is the shape the import tier always handled, and it had no test —
        so nothing pinned that the chase runs only after a direct hit misses.
        """
        parsed = _parse_all(
            tmp_path,
            {
                "app.py": (
                    "python",
                    "from pkg.engine import Engine\n\n"
                    "def run():\n"
                    "    engine = Engine()\n"
                    "    engine.render(1)\n",
                ),
                "pkg/engine.py": (
                    "python",
                    "class Engine:\n    def render(self, obj):\n        return obj\n",
                ),
            },
        )
        _link_imports(parsed, {"app.py": {"pkg.engine": "pkg/engine.py"}})
        assert (
            "app.py::run",
            "pkg/engine.py::Engine::render",
            0.88,
            "receiver_typed_import",
        ) in _edges(parsed, tmp_path)

    def test_a_re_export_chain_does_not_invent_a_method(self, tmp_path: Path) -> None:
        """Following the chain must not weaken the validator above it."""
        files = self._repo()
        files["app.py"] = (
            "python",
            "from pkg import Engine\n\n"
            "def run():\n"
            "    engine = Engine()\n"
            "    engine.missing(1)\n",
        )
        parsed = _parse_all(tmp_path, files)
        _link_imports(
            parsed,
            {
                "app.py": {"pkg": "pkg/__init__.py"},
                "pkg/__init__.py": {"pkg.engine": "pkg/engine.py"},
            },
        )
        assert not [
            e for e in _edges(parsed, tmp_path) if str(e[3]).startswith("receiver_typed_")
        ]

    def test_an_alias_does_not_read_the_bound_file_s_own_binding(
        self, tmp_path: Path
    ) -> None:
        """The chain is keyed by each file's own local names, so an alias must
        be translated back before it is used as a key.

        Here ``consumer`` calls ``lib.Renderer`` under the name ``Engine``,
        while ``lib`` itself binds that same name to an unrelated class. Asking
        ``lib`` about ``Engine`` answers about the wrong one.
        """
        parsed = _parse_all(
            tmp_path,
            {
                "consumer.py": (
                    "python",
                    "from lib import Renderer as Engine\n\n"
                    "def run():\n"
                    "    engine = Engine()\n"
                    "    engine.render(1)\n",
                ),
                "lib.py": (
                    "python",
                    "from other import Engine\n\nclass Renderer:\n    pass\n",
                ),
                "other.py": (
                    "python",
                    "class Engine:\n    def render(self, obj):\n        return obj\n",
                ),
            },
        )
        _link_imports(
            parsed,
            {"consumer.py": {"lib": "lib.py"}, "lib.py": {"other": "other.py"}},
        )
        assert not [
            e
            for e in _edges(parsed, tmp_path)
            if e[1] == "other.py::Engine::render" and str(e[3]).startswith("receiver_")
        ]

    def test_an_origin_outside_the_repo_is_never_recorded(self, tmp_path: Path) -> None:
        """A re-export map holding an unreadable path makes a reader look safe."""
        parsed = _parse_all(
            tmp_path,
            {
                "app.py": ("python", "from thirdparty import Engine\n\ndef run():\n    pass\n"),
            },
        )
        for imp in parsed["app.py"].imports:
            imp.resolved_file = "external:thirdparty"
        resolver = CallResolver(parsed, {p: set() for p in parsed}, repo_path=str(tmp_path))
        recorded = [
            origin
            for origins in resolver._barrel_origins.values()
            for origin in origins.values()
        ]
        assert not [o for o in recorded if o.startswith("external:")]


class TestForeignReceiverTypes:
    """The repo-wide receiver tier must not answer a call on a type we do not own.

    Both tests write the *same* call. Only the import differs, which is the
    whole claim: the name cannot decide this and the caller's import list can.
    """

    @staticmethod
    def _workspace(tmp_path: Path) -> None:
        (tmp_path / "Cargo.toml").write_text(
            '[workspace]\nmembers = ["crates/a", "crates/b"]\n'
        )
        for name in ("a", "b"):
            crate = tmp_path / "crates" / name
            crate.mkdir(parents=True, exist_ok=True)
            (crate / "Cargo.toml").write_text(
                f'[package]\nname = "{name}"\nversion = "0.1.0"\n'
            )

    _DECLARES = (
        "rust",
        "pub struct HashMap;\n\nimpl HashMap {\n    pub fn new() -> Self {\n"
        "        HashMap\n    }\n}\n",
    )

    def test_a_std_named_receiver_gets_no_repo_wide_guess(self, tmp_path: Path) -> None:
        self._workspace(tmp_path)
        parsed = _parse_all(
            tmp_path,
            {
                "crates/a/src/lib.rs": self._DECLARES,
                "crates/b/src/lib.rs": (
                    "rust",
                    "use std::collections::HashMap;\n\npub fn run() {\n"
                    "    let m = HashMap::new();\n}\n",
                ),
            },
        )
        assert _edges(parsed, tmp_path) == []

    def test_the_refusal_holds_over_a_bare_name_fallback(self, tmp_path: Path) -> None:
        """A refused receiver is an answer, not a miss: the bare tiers never see it."""
        self._workspace(tmp_path)
        parsed = _parse_all(
            tmp_path,
            {
                "crates/a/src/lib.rs": self._DECLARES,
                "crates/b/src/lib.rs": (
                    "rust",
                    "use std::collections::HashMap;\n\npub fn run() {\n"
                    "    let m = HashMap::new();\n}\n",
                ),
            },
        )
        caller = parsed["crates/b/src/lib.rs"]
        caller.calls = [replace(c, bare_name_fallback=True) for c in caller.calls]
        assert [c.receiver_name for c in caller.calls] == ["HashMap"]
        assert _edges(parsed, tmp_path) == []

    def test_the_same_call_resolves_when_the_file_rebinds_the_name(
        self, tmp_path: Path
    ) -> None:
        self._workspace(tmp_path)
        parsed = _parse_all(
            tmp_path,
            {
                "crates/a/src/lib.rs": self._DECLARES,
                "crates/b/src/lib.rs": (
                    "rust",
                    "use a::HashMap;\n\npub fn run() {\n"
                    "    let m = HashMap::new();\n}\n",
                ),
            },
        )
        assert (
            "crates/b/src/lib.rs::run",
            "crates/a/src/lib.rs::HashMap::new",
            0.75,
            "receiver_global",
        ) in _edges(parsed, tmp_path)

    def test_no_other_language_carries_the_set(self) -> None:
        """The refusal is a no-op elsewhere by construction, not by measurement."""
        from repowise.core.ingestion.language_data import get_external_receiver_types
        from repowise.core.ingestion.languages.registry import REGISTRY

        populated = {
            spec.tag
            for spec in REGISTRY.all_specs()
            if get_external_receiver_types(spec.tag)
        }
        assert populated == {"rust"}


class TestInheritedTypedReceiver:
    """A typed receiver whose type lacks the method reaches the one ancestor declaring it."""

    _PKG = "src/org/acme/"
    _BASE = (
        "package org.acme;\npublic class Base {\n"
        "    public Object get(int i) { return null; }\n}\n"
    )
    _CHILD = "package org.acme;\npublic class Child extends Base {}\n"
    _GET = "src/org/acme/Base.java::Base::get"

    @staticmethod
    def _caller(head: str = "package org.acme;\n", cls: str = "Caller", method: str = "") -> str:
        return (
            f"{head}public class {cls} {{\n"
            f"    public {method}Object run(Child c) {{\n        return c.get(0);\n    }}\n}}\n"
        )

    def _targets(
        self,
        tmp_path: Path,
        files: dict[str, str],
        parents: dict[str, set[str]] | None = None,
        language: str = "java",
    ) -> list[str]:
        """Callees of ``Caller``'s calls; *parents* stands in for the heritage phase.

        A Java file with no ``package`` line is put in ``org.acme``.
        """
        if language == "java":
            files = {"Base.java": self._BASE, "Child.java": self._CHILD, **files}
            files = {
                k: v if v.startswith("package") else "package org.acme;\n" + v
                for k, v in files.items()
            }
        parsed = _parse_all(tmp_path, {k: (language, v) for k, v in files.items()})
        _link_imports(parsed, {k: {"org.acme.Child": "Child.java"} for k in parsed})
        resolver = CallResolver(
            parsed,
            {k: set() for k in parsed},
            repo_path=str(tmp_path),
            heritage_parents=parents or {"Child.java::Child": {"Base.java::Base"}},
        )
        caller = next(k for k in files if "Caller" in k)
        return [rc.callee_id for rc in resolver.resolve_file(caller, parsed[caller].calls)]

    def test_an_inherited_method_resolves_to_the_ancestor(self, tmp_path: Path) -> None:
        files = {"Base.java": self._BASE, "Child.java": self._CHILD, "Caller.java": self._caller()}
        parsed = _parse_all(tmp_path, {self._PKG + k: ("java", v) for k, v in files.items()})
        resolver = CallResolver(
            parsed,
            {k: set() for k in parsed},
            repo_path=str(tmp_path),
            heritage_parents={self._PKG + "Child.java::Child": {self._PKG + "Base.java::Base"}},
        )
        caller = self._PKG + "Caller.java"
        assert [
            (rc.caller_id, rc.callee_id, rc.confidence, rc.origin)
            for rc in resolver.resolve_file(caller, parsed[caller].calls)
        ] == [(caller + "::Caller::run", self._GET, 0.75, "receiver_typed_global")]

    def test_the_nearest_superclass_declaration_wins(self, tmp_path: Path) -> None:
        mid = "public class Mid extends Base {\n    public Object get(int i) { return 1; }\n}\n"
        iface = "public interface Getter {\n    Object get(int i);\n}\n"
        child = "public class Child extends Mid implements Getter {}\n"
        parents = {
            "Child.java::Child": {"Mid.java::Mid", "Getter.java::Getter"},
            "Mid.java::Mid": {"Base.java::Base"},
        }
        files = {"Mid.java": mid, "Getter.java": iface, "Child.java": child}
        files["Caller.java"] = self._caller("")
        assert self._targets(tmp_path, files, parents) == ["Mid.java::Mid::get"]

    def test_a_type_written_at_the_call_reaches_the_ancestor(self, tmp_path: Path) -> None:
        source = "class Caller { void run() { ((Child) null).get(0); org.vendor.Child.get(0); } }"
        assert self._targets(tmp_path, {"Caller.java": source}) == ["Base.java::Base::get"]

    def test_a_member_type_written_at_the_call_keeps_its_scope(self, tmp_path: Path) -> None:
        """``Kid`` is a member of ``Caller``'s superclass, so its package is known."""
        outer = "class Outer {\n    static class Kid extends Base {}\n}\n"
        caller = "class Caller extends Outer {\n    void run() { ((Kid) null).get(0); }\n}\n"
        files = {
            "Base.java": self._BASE.partition("\n")[2],
            "Outer.java": outer,
            "Caller.java": caller,
        }
        parsed = _parse_all(tmp_path, {k: ("java", f"package p;\n{v}") for k, v in files.items()})
        parents = {
            "Caller.java::Caller": {"Outer.java::Outer"},
            "Outer.java::Outer::Kid": {"Base.java::Base"},
        }
        assert _edges(parsed, tmp_path, heritage_parents=parents) == [
            ("Caller.java::Caller::run", "Base.java::Base::get", 0.90, "receiver_same_package")
        ]

    def test_two_declaring_interfaces_give_no_edge(self, tmp_path: Path) -> None:
        files = {
            "A.java": "public interface A {\n    Object get(int i);\n}\n",
            "B.java": "public interface B {\n    Object get(int i);\n}\n",
            "Child.java": "public interface Child extends A, B {}\n",
            "Caller.java": self._caller(""),
        }
        parents = {"Child.java::Child": {"A.java::A", "B.java::B"}}
        assert self._targets(tmp_path, files, parents) == []

    @pytest.mark.parametrize(
        "head",
        [
            pytest.param("package q;\nimport com.vendor.*;\n", id="vendor-wildcard"),
            pytest.param("package q;\n", id="other-package-no-import"),
        ],
    )
    def test_a_type_the_caller_cannot_see_gives_no_edge(self, tmp_path: Path, head: str) -> None:
        base = "package p;\n" + self._BASE.partition("\n")[2]
        child = "package p;\n" + self._CHILD.partition("\n")[2]
        files = {"Base.java": base, "Child.java": child, "Caller.java": self._caller(head)}
        assert self._targets(tmp_path, files) == []

    def test_a_single_type_import_makes_it_visible(self, tmp_path: Path) -> None:
        files = {"Caller.java": self._caller("package q;\nimport org.acme.Child;\n")}
        assert self._targets(tmp_path, files) == ["Base.java::Base::get"]

    @pytest.mark.parametrize(
        ("cls", "method"),
        [("Caller<Child>", ""), ("Caller", "<Child extends Comparable<Child>> ")],
        ids=["class-parameter", "method-parameter"],
    )
    def test_a_type_parameter_shadows_the_repo_type(
        self, tmp_path: Path, cls: str, method: str
    ) -> None:
        files = {"Caller.java": self._caller("", cls, method)}
        assert self._targets(tmp_path, files) == []

    def test_kotlin_does_not_walk_ancestors(self, tmp_path: Path) -> None:
        files = {
            "Base.kt": "open class Base {\n    fun get(i: Int): Any? = null\n}\n",
            "Child.kt": "class Child : Base()\n",
            "Caller.kt": "fun run(c: Child): Any? {\n    return c.get(0)\n}\n",
        }
        parents = {"Child.kt::Child": {"Base.kt::Base"}}
        assert self._targets(tmp_path, files, parents, language="kotlin") == []

    def test_a_kotlin_type_name_does_not_walk_ancestors(self, tmp_path: Path) -> None:
        source = "package p\nopen class B { fun f() {} }\nclass C : B()\nfun g() = C.f()\n"
        parents = {"Caller.kt::C": {"Caller.kt::B"}}
        assert self._targets(tmp_path, {"Caller.kt": source}, parents, language="kotlin") == []

    def test_a_partial_csharp_type_of_the_same_name_does_not_break_a_kotlin_receiver(
        self, tmp_path: Path
    ) -> None:
        """A partial type's identity still starts with a symbol id, not a fragment's path."""
        partial = "namespace N\n{\n    public partial class Child\n    {\n    }\n}\n"
        files = {
            "Base.kt": ("kotlin", "open class Base {\n    fun get(i: Int): Any? = null\n}\n"),
            "Child.kt": ("kotlin", "class Child : Base()\n"),
            "Caller.kt": ("kotlin", "fun run(c: Child): Any? {\n    return c.get(0)\n}\n"),
            "cs/Child.A.cs": ("csharp", partial),
            "cs/Child.B.cs": ("csharp", partial),
        }
        parsed = _parse_all(tmp_path, files)
        fragments = ("cs/Child.A.cs", "cs/Child.B.cs")
        resolver = CallResolver(
            parsed,
            {k: set() for k in parsed},
            repo_path=str(tmp_path),
            heritage_parents={"Child.kt::Child": {"Base.kt::Base"}},
            partial_fragments={(f, "Child"): fragments for f in fragments},
        )
        identities = {identity for _, identity, _ in resolver._declared_types_named("Child")}
        assert identities == {("Child.kt::Child", "0"), ("cs/Child.A.cs::N::Child", "0")}
        calls = parsed["Caller.kt"].calls
        assert [rc.callee_id for rc in resolver.resolve_file("Caller.kt", calls)] == []


class TestJavaUnnamedObjectCall:
    """``a.b.m()`` keeps only a bare site, which repo-wide uniqueness alone may bind."""

    _OTHER = "package p;\npublic class Other {\n    public void m(int x) {}\n}\n"

    def _targets(
        self,
        tmp_path: Path,
        body: str,
        other: str | None = None,
        *,
        base: str | None = None,
        heritage: bool = True,
    ) -> list[str]:
        """Callees of ``Use.go``; a *base* body puts ``p.Base`` above ``Use``."""
        extends = "" if base is None else " extends Base"
        files = {
            "p/Use.java": f"package p;\nimport p.Other;\nclass Use{extends} {{\n    Holder a;\n"
            f"    void m(int x) {{}}\n    void go() {{\n        {body}\n    }}\n}}\n",
            "p/Other.java": self._OTHER if other is None else other,
        }
        parents: dict[str, set[str]] = {}
        if base is not None:
            files["p/Base.java"] = f"package p;\npublic class Base {{\n{base}\n}}\n"
            if heritage:
                parents["p/Use.java::Use"] = {"p/Base.java::Base"}
        parsed = _parse_all(tmp_path, {k: ("java", v) for k, v in files.items()})
        graph = {k: set() for k in parsed} | {"p/Use.java": {"p/Other.java"}}
        resolver = CallResolver(parsed, graph, repo_path=str(tmp_path), heritage_parents=parents)
        calls = parsed["p/Use.java"].calls
        return sorted(rc.callee_id for rc in resolver.resolve_file("p/Use.java", calls))

    @pytest.mark.parametrize("receiver", ["a.b", "X.CONST", "\"s\"", "arr[0]"])
    def test_a_name_two_classes_declare_is_not_the_callers_own(
        self, tmp_path: Path, receiver: str
    ) -> None:
        assert self._targets(tmp_path, f"{receiver}.m(1);") == []

    @pytest.mark.parametrize("name", ["only", "get", "isBlank"])
    def test_a_non_path_receiver_keeps_the_repo_wide_unique_fallback(
        self, tmp_path: Path, name: str
    ) -> None:
        other = f"package p;\npublic class Other {{\n    public void {name}() {{}}\n}}\n"
        assert self._targets(tmp_path, f"arr[0].{name}();", other) == [
            f"p/Other.java::Other::{name}"
        ]

    @pytest.mark.parametrize("body", ["arr[0].contains(x);", "Map.class.isAssignableFrom(x);"])
    def test_a_unique_repo_method_named_like_a_jdk_one_does_not_bind(
        self, tmp_path: Path, body: str
    ) -> None:
        """``arr[0].contains(x)`` is a collection's ``contains`` far more often than the repo's one."""
        name = body.split(".")[-1].split("(")[0]
        other = (
            f"package p;\npublic class Other {{\n"
            f"    public boolean {name}(Object o) {{ return true; }}\n}}\n"
        )
        assert self._targets(tmp_path, body, other) == []

    @pytest.mark.parametrize("body", ["m(1); a.b.m(2);", "a.b.m(2); m(1);"], ids=["bare-first", "bare-last"])
    def test_a_bare_call_beside_it_keeps_every_tier(self, tmp_path: Path, body: str) -> None:
        assert self._targets(tmp_path, body) == ["p/Use.java::Use::m"]

    def test_a_this_call_keeps_the_callers_class(self, tmp_path: Path) -> None:
        """``this`` is a named receiver, so ``Other.m`` is no rival of the caller's own."""
        assert self._targets(tmp_path, "this.m(1);") == ["p/Use.java::Use::m"]

    def test_a_local_of_the_callers_type_binds_through_its_type(self, tmp_path: Path) -> None:
        """A named receiver resolves by its type before ``Other.m`` is weighed."""
        assert self._targets(tmp_path, "Use u = this; u.m(1);") == ["p/Use.java::Use::m"]

    def test_super_binds_the_superclass_method_in_another_file(self, tmp_path: Path) -> None:
        base = "    void m(int x) {}"
        assert self._targets(tmp_path, "super.m(1);", base=base) == ["p/Base.java::Base::m"]

    def test_super_without_heritage_data_binds_nothing(self, tmp_path: Path) -> None:
        """``super`` never falls to a bare-name tier, so ``Use.m`` and ``Other.m`` stay out."""
        base = "    void m(int x) {}"
        assert self._targets(tmp_path, "super.m(1);", base=base, heritage=False) == []

    @pytest.mark.parametrize(
        ("body", "flagged"),
        [
            ("a.b.m(1);", True),
            ("arr[0].m(1);", True),
            ("m(1);", False),
            ("Use.this.m(1);", False),
            ("a.m(1);", True),
            ("this.m(1);", True),
            ("super.m(1);", True),
        ],
        ids=["field-path", "indexed", "bare", "qualified-this", "named-receiver", "this", "super"],
    )
    def test_only_an_unnamed_object_is_flagged(
        self, tmp_path: Path, body: str, flagged: bool
    ) -> None:
        source = f"class Use {{\n    void go() {{\n        {body}\n    }}\n}}\n"
        (call,) = _parse_all(tmp_path, {"Use.java": ("java", source)})["Use.java"].calls
        # A named receiver's bare twin is folded into it as ``bare_name_fallback``,
        # a fallback reading; only the receiver-less flag marks an unnamed object.
        assert call.bare_name_fallback is flagged
        named = ("a.b.m(1);", "a.m(1);", "this.m(1);", "super.m(1);")
        assert (call.receiver_name is None) is (body not in named)
        assert call.on_unnamed_object is (body == "arr[0].m(1);")


class TestJavaReceiverRecall:
    """Java receivers the typed tiers missed: an inherited field, ``super``, a cast."""

    def _targets(
        self, tmp_path: Path, body: str, head: str = "", members: str = "", mid: str | None = None
    ) -> list[tuple[str, str]]:
        """Callees of ``Sub``'s calls; a *mid* body puts ``b.Mid`` between ``Sub`` and ``Base``."""
        parent = "Base" if mid is None else "Mid"
        files = {
            "a/Base.java": "package a;\npublic class Base {\n    protected Reader reader;\n"
            "    protected Doc doc;\n    public void m() {}\n}\n",
            "a/Reader.java": "package a;\npublic class Reader {\n    public void consume() {}\n}\n",
            "a/Node.java": "package a;\npublic class Node {\n    public void append() {}\n}\n",
            "a/Doc.java": "package a;\npublic class Doc extends Node {}\n",
            "b/Reader.java": "package b;\npublic class Reader {\n    public void consume() {}\n}\n",
            "b/Mid.java": f"package b;\nimport a.Base;\npublic class Mid extends Base {{\n{mid}\n}}\n",
            "b/Sub.java": f"package b;\nimport a.Base;\n{head}public class Sub extends {parent} {{\n"
            f"{members}\n    public void m() {{}}\n    void go(Object o) {{\n        {body}\n    }}\n}}\n",
        }
        parsed = _parse_all(tmp_path, {k: ("java", v) for k, v in files.items()})
        _link_imports(parsed, {"b/Sub.java": {"a.Base": "a/Base.java", "a.Node": "a/Node.java"}})
        parents = {"b/Mid.java::Mid": {"a/Base.java::Base"}, "a/Doc.java::Doc": {"a/Node.java::Node"}}
        parents["b/Sub.java::Sub"] = {"a/Base.java::Base" if mid is None else "b/Mid.java::Mid"}
        resolver = CallResolver(
            parsed, {k: set() for k in parsed}, repo_path=str(tmp_path), heritage_parents=parents
        )
        calls = parsed["b/Sub.java"].calls
        return [(rc.callee_id, rc.origin) for rc in resolver.resolve_file("b/Sub.java", calls)]

    def test_an_inherited_field_is_typed_in_the_declaring_file(self, tmp_path: Path) -> None:
        """``Reader`` is ``a.Reader`` where ``Base`` declares it, not the caller's ``b.Reader``."""
        assert self._targets(tmp_path, "reader.consume();") == [
            ("a/Reader.java::Reader::consume", "receiver_field_same_package")
        ]

    def test_an_inherited_field_reaches_its_types_ancestor(self, tmp_path: Path) -> None:
        assert self._targets(tmp_path, "doc.append();") == [
            ("a/Node.java::Node::append", "receiver_field_global")
        ]

    def test_a_local_shadows_an_inherited_field(self, tmp_path: Path) -> None:
        assert self._targets(tmp_path, "Object reader = null; reader.consume();") == []

    def test_an_untyped_lambda_parameter_shadows_an_inherited_field(self, tmp_path: Path) -> None:
        assert self._targets(tmp_path, "run(reader -> reader.consume());") == []

    @pytest.mark.parametrize(
        ("body", "members"),
        [
            ("b.Reader reader = null; reader.consume();", ""),
            ("var reader = 1; reader.consume();", ""),
            ("", "    void f(b.Reader reader) { reader.consume(); }"),
            ("reader.consume();", "    b.Reader reader;"),
            ("reader.consume();", "    java.util.List<String> reader;"),
            ("reader.consume();", "    int[] reader;"),
        ],
        ids=["qualified-local", "var-local", "qualified-parameter", "qualified-field",
             "qualified-generic-field", "primitive-array-field"],
    )
    def test_a_name_declared_with_an_unread_type_shadows_an_inherited_field(
        self, tmp_path: Path, body: str, members: str
    ) -> None:
        assert self._targets(tmp_path, body, members=members) == []

    def test_the_nearest_superclass_field_hides_the_rest(self, tmp_path: Path) -> None:
        """``Mid``'s ``reader`` is the package-``b`` one, wherever ``Base`` declares another."""
        mid = "    protected Reader reader;"
        assert self._targets(tmp_path, "reader.consume();", mid=mid) == [
            ("b/Reader.java::Reader::consume", "receiver_field_same_package")
        ]

    def test_a_nearer_field_with_an_unread_type_stops_the_walk(self, tmp_path: Path) -> None:
        mid = "    protected b.Reader reader;"
        assert self._targets(tmp_path, "reader.consume();", mid=mid) == []

    def test_super_skips_the_callers_own_override(self, tmp_path: Path) -> None:
        assert self._targets(tmp_path, "super.m();") == [("a/Base.java::Base::m", "self_inherited")]

    @pytest.mark.parametrize("cast", ["Node", "Node<String>"])
    def test_a_cast_names_its_receiver_type(self, tmp_path: Path, cast: str) -> None:
        body = f"(({cast}) o).append();"
        assert self._targets(tmp_path, body, "import a.Node;\n") == [
            ("a/Node.java::Node::append", "module_alias")
        ]

    def test_a_scoped_cast_type_is_not_captured(self, tmp_path: Path) -> None:
        source = "class Use {\n    void go(Object o) {\n        ((a.Node) o).append();\n    }\n}\n"
        parsed = _parse_all(tmp_path, {"Use.java": ("java", source)})
        assert [c.receiver_name for c in parsed["Use.java"].calls] == [None]

    def test_an_intersection_cast_names_no_receiver(self, tmp_path: Path) -> None:
        """``(Node & Runnable) o`` names two types; taking either one would guess."""
        source = (
            "class Use {\n    void go(Object o) {\n        ((Node & Runnable) o).append();\n"
            "        ((Node) o).append();\n    }\n}\n"
        )
        parsed = _parse_all(tmp_path, {"Use.java": ("java", source)})
        assert sorted(
            (c.line, c.receiver_name or "") for c in parsed["Use.java"].calls
        ) == [(3, ""), (4, "Node")]

    def test_a_qualified_super_reaches_the_named_superinterface(self, tmp_path: Path) -> None:
        """``I.super.m()`` is ``I``'s default ``m``, not the superclass's."""
        files = {
            "a/Base.java": "package a;\npublic class Base {\n    public void m() {}\n}\n",
            "a/I.java": "package a;\npublic interface I {\n    default void m() {}\n}\n",
            "a/Sub.java": "package a;\npublic class Sub extends Base implements I {\n"
            "    public void m() {\n        I.super.m();\n    }\n}\n",
        }
        parsed = _parse_all(tmp_path, {k: ("java", v) for k, v in files.items()})
        parents = {"a/Sub.java::Sub": {"a/Base.java::Base", "a/I.java::I"}}
        resolver = CallResolver(
            parsed, {k: set() for k in parsed}, repo_path=str(tmp_path), heritage_parents=parents
        )
        calls = parsed["a/Sub.java"].calls
        assert [(rc.callee_id, rc.origin) for rc in resolver.resolve_file("a/Sub.java", calls)] == [
            ("a/I.java::I::m", "self_inherited")
        ]

    def test_a_qualified_super_reaches_the_qualifiers_superclass(self, tmp_path: Path) -> None:
        members = "    class In {\n        void q() { Sub.super.m(); }\n    }"
        assert self._targets(tmp_path, "", members=members) == [
            ("a/Base.java::Base::m", "self_inherited")
        ]


class TestJavaMemberTypes:
    """A member type shadows a same-named import or package type, as Java scopes it.

    ``p.Token`` nests ``Tag`` and ``Comment``; ``p.Tag`` and ``n.Comment`` are
    top-level types of the same simple names.
    """

    _TOKEN = (
        "package p;\nabstract class Token {\n"
        "    static abstract class Tag extends Token {\n"
        "        Tag reset() { return this; }\n        String name() { return null; }\n    }\n"
        "    static final class StartTag extends Tag {}\n"
        "    static final class Comment extends Token {\n"
        "        String getData() { return null; }\n    }\n}\n"
    )

    def _targets(self, tmp_path: Path, source: str) -> list[tuple[str, str]]:
        files = {
            "p/Token.java": self._TOKEN,
            "p/Tag.java": "package p;\npublic class Tag {\n    public String name() { return null; }\n}\n",
            "n/Comment.java": "package n;\npublic class Comment {\n"
            "    public String getData() { return null; }\n}\n",
            "p/Use.java": source,
        }
        parsed = _parse_all(tmp_path, {k: ("java", v) for k, v in files.items()})
        _link_imports(parsed, {"p/Use.java": {"n.Comment": "n/Comment.java"}})
        token, tag = "p/Token.java::Token", "p/Token.java::Token::Tag"
        parents = {tag: {token}, f"{token}::StartTag": {tag}, f"{token}::Comment": {token}}
        if "extends Token" in source:
            parents["p/Use.java::Use"] = {token}
        resolver = CallResolver(
            parsed, {k: set() for k in parsed}, repo_path=str(tmp_path), heritage_parents=parents
        )
        calls = parsed["p/Use.java"].calls
        return sorted((rc.callee_id, rc.origin) for rc in resolver.resolve_file("p/Use.java", calls))

    def test_a_qualified_type_names_the_member_type(self, tmp_path: Path) -> None:
        """``Token.Tag`` is not the package's top-level ``Tag``, nor ``Token.Comment`` the import."""
        source = (
            "package p;\nimport n.Comment;\nclass Use {\n    Token.Tag pending;\n"
            "    void go(Token.Comment c) {\n        pending.name();\n        c.getData();\n    }\n}\n"
        )
        assert self._targets(tmp_path, source) == [
            ("p/Token.java::Comment::getData", "receiver_typed_same_package"),
            ("p/Token.java::Tag::name", "receiver_field_same_package"),
        ]

    def test_an_inherited_member_type_shadows_an_import(self, tmp_path: Path) -> None:
        source = (
            "package p;\nimport n.Comment;\nclass Use extends Token {\n"
            "    void go(Comment c) {\n        c.getData();\n    }\n}\n"
        )
        assert self._targets(tmp_path, source) == [
            ("p/Token.java::Comment::getData", "receiver_typed_same_package")
        ]

    def test_a_return_type_is_read_where_its_method_declares_it(self, tmp_path: Path) -> None:
        """``reset()`` returns ``Tag`` inside ``Token``, so its ``name()`` is the member's."""
        source = (
            "package p;\nclass Use {\n    void go(Token.StartTag t) {\n"
            "        t.reset().name();\n    }\n}\n"
        )
        assert self._targets(tmp_path, source) == [
            ("p/Token.java::Tag::name", "return_type_same_package"),
            ("p/Token.java::Tag::reset", "receiver_typed_same_package"),
        ]

    def test_a_top_level_type_answers_where_no_member_shadows_it(self, tmp_path: Path) -> None:
        source = (
            "package p;\nimport n.Comment;\nclass Use {\n"
            "    void go(Tag t, Comment c) {\n        t.name();\n        c.getData();\n    }\n}\n"
        )
        assert self._targets(tmp_path, source) == [
            ("n/Comment.java::Comment::getData", "receiver_typed_import"),
            ("p/Tag.java::Tag::name", "receiver_typed_same_package"),
        ]

    def test_a_type_parameter_shadows_a_member_type(self, tmp_path: Path) -> None:
        source = (
            "package p;\nimport n.Comment;\nclass Use extends Token {\n"
            "    <Comment> void go(Comment c) {\n        c.getData();\n    }\n}\n"
        )
        assert ("p/Token.java::Comment::getData", "receiver_typed_same_package") not in (
            self._targets(tmp_path, source)
        )

    @pytest.mark.parametrize(
        ("outer", "inner", "returns"),
        [
            ("class Outer", "public static class Inner", "q.Outer.Inner"),
            ("public class Outer", "private static class Inner", "q.Outer.Inner"),
            ("public class Outer", "static class Inner", "Outer.Inner"),
        ],
        ids=["package-private-top-level", "private-member", "package-private-member"],
    )
    def test_a_qualified_type_the_caller_cannot_access_is_not_resolved(
        self, tmp_path: Path, outer: str, inner: str, returns: str
    ) -> None:
        """Java's access rules apply to a qualified spelling as they do to a plain name."""
        files = {
            "q/Outer.java": f"package q;\n{outer} {{\n"
            f"    {inner} {{\n        public void z() {{}}\n    }}\n}}\n",
            "x/Factory.java": "package x;\nimport q.Outer;\npublic class Factory {\n"
            f"    public static {returns} make() {{ return null; }}\n}}\n",
            "a/Use.java": "package a;\nimport x.Factory;\nclass Use {\n"
            "    void go() {\n        Factory.make().z();\n    }\n}\n",
        }
        parsed = _parse_all(tmp_path, {k: ("java", v) for k, v in files.items()})
        _link_imports(parsed, {"a/Use.java": {"x.Factory": "x/Factory.java"}})
        _link_imports(parsed, {"x/Factory.java": {"q.Outer": "q/Outer.java"}})
        resolver = CallResolver(parsed, {k: set() for k in parsed}, repo_path=str(tmp_path))
        calls = parsed["a/Use.java"].calls
        assert "q/Outer.java::Inner::z" not in {
            rc.callee_id for rc in resolver.resolve_file("a/Use.java", calls)
        }

    def test_a_package_qualified_return_type_names_its_package_type(self, tmp_path: Path) -> None:
        """``p.Outer.Inner make()`` is ``p.Outer``'s ``Inner``, not the ``q.Inner`` imported."""
        files = {
            "p/Outer.java": "package p;\npublic class Outer {\n"
            "    public static class Inner {\n        public void z() {}\n    }\n}\n",
            "q/Inner.java": "package q;\npublic class Inner {\n    public void z() {}\n}\n",
            "x/Factory.java": "package x;\nimport q.Inner;\npublic class Factory {\n"
            "    public static p.Outer.Inner make() { return null; }\n}\n",
            "a/Use.java": "package a;\nimport q.Inner;\nimport x.Factory;\nclass Use {\n"
            "    void go() {\n        Factory.make().z();\n    }\n}\n",
        }
        parsed = _parse_all(tmp_path, {k: ("java", v) for k, v in files.items()})
        imports = {"q.Inner": "q/Inner.java", "x.Factory": "x/Factory.java"}
        _link_imports(parsed, {"a/Use.java": imports, "x/Factory.java": imports})
        resolver = CallResolver(parsed, {k: set() for k in parsed}, repo_path=str(tmp_path))
        calls = parsed["a/Use.java"].calls
        assert "p/Outer.java::Inner::z" in {
            rc.callee_id for rc in resolver.resolve_file("a/Use.java", calls)
        }

    @pytest.mark.parametrize(
        ("modifier", "inherited"),
        [("private ", False), ("", False), ("protected ", True)],
        ids=["private", "package-private-elsewhere", "protected"],
    )
    def test_only_an_accessible_superclass_member_type_shadows_an_import(
        self, tmp_path: Path, modifier: str, inherited: bool
    ) -> None:
        """``b.Base``'s nested ``Inner`` is inherited by ``a.Sub`` only if ``a`` may access it."""
        files = {
            "b/Base.java": "package b;\npublic class Base {\n"
            f"    {modifier}static class Inner {{\n        void z() {{}}\n    }}\n}}\n",
            "c/Inner.java": "package c;\npublic class Inner {\n"
            "    public void y() {}\n    public void z() {}\n}\n",
            "a/Sub.java": "package a;\nimport b.Base;\nimport c.Inner;\npublic class Sub extends Base {\n"
            "    void m(Inner i) {\n        i.z();\n        i.y();\n    }\n}\n",
        }
        parsed = _parse_all(tmp_path, {k: ("java", v) for k, v in files.items()})
        _link_imports(parsed, {"a/Sub.java": {"b.Base": "b/Base.java", "c.Inner": "c/Inner.java"}})
        resolver = CallResolver(
            parsed,
            {k: set() for k in parsed},
            repo_path=str(tmp_path),
            heritage_parents={"a/Sub.java::Sub": {"b/Base.java::Base"}},
        )
        calls = parsed["a/Sub.java"].calls
        callees = sorted(rc.callee_id for rc in resolver.resolve_file("a/Sub.java", calls))
        if inherited:
            assert callees == ["b/Base.java::Inner::z"]
        else:
            assert callees == ["c/Inner.java::Inner::y", "c/Inner.java::Inner::z"]


class TestJavaReturnTypeOfItsDeclaringFile:
    """A chained call's receiver is the type the file declaring the inner method names."""

    _ITEM = "{\n    public Item tag(int t) { return this; }\n}\n"
    _OUTER = "package a;\npublic class Outer {\n    public static class Item " + _ITEM + "}\n"
    _INNER = _OUTER.replace("static ", "")
    _D_ITEM = "package d;\npublic class Item " + _ITEM
    _IN_INTERFACE = _OUTER.replace("class Outer", "interface Outer").replace("static ", "")
    _INTERFACE = _OUTER.replace("static class", "interface").replace("public Item", "default Item")
    _INHERITS = "package a;\npublic class Outer extends Base {}\n"
    _AT_OUTER = ("a/Outer.java::Item::tag", "return_type_import")
    _AT_D = ("d/Item.java::Item::tag", "return_type_import")

    def _tag_edges(
        self, tmp_path: Path, files: dict[str, str], links: dict[str, dict[str, str]]
    ) -> list[tuple[str, str]]:
        parsed = _parse_all(tmp_path, {k: ("java", v) for k, v in files.items()})
        _link_imports(parsed, links)
        parents = {"a/Outer.java::Outer": {"a/Base.java::Base"}}
        edges = _edges(parsed, tmp_path, heritage_parents=parents)
        return [(callee, origin) for _, callee, _, origin in edges if callee.endswith("::tag")]

    def _chain(
        self, tmp_path: Path, header: str, returns: str, types: dict[str, str]
    ) -> list[tuple[str, str]]:
        """``c.Use`` calls ``d.Factory.make().tag(1)``; the package ``c`` holds an ``Item`` too."""
        files = {
            "d/Factory.java": f"package d;\n{header}public class Factory {{\n"
            f"    public static {returns} make() {{ return null; }}\n}}\n",
            "c/Use.java": "package c;\nimport d.Factory;\n"
            "class Use {\n    void run() { Factory.make().tag(1); }\n}\n",
            "c/Item.java": "package c;\npublic class Item " + self._ITEM,
        } | types
        return self._tag_edges(tmp_path, files, {"c/Use.java": {"d.Factory": "d/Factory.java"}})

    def test_a_package_private_type_of_its_package_in_another_source_root(
        self, tmp_path: Path
    ) -> None:
        files = {
            "src/main/java/p/Item.java": "package p;\nclass Item " + self._ITEM,
            "src/test/java/p/Factory.java": "package p;\n"
            "class Factory {\n    static Item make() { return null; }\n}\n",
            "src/test/java/p/UseTest.java": "package p;\nclass UseTest {\n    class Item "
            + self._ITEM
            + "    void run() { Factory.make().tag(1); }\n}\n",
        }
        assert self._tag_edges(tmp_path, files, {}) == [
            ("src/main/java/p/Item.java::Item::tag", "return_type_same_package")
        ]

    @pytest.mark.parametrize(
        ("header", "returns", "types", "expected"),
        [
            ("import a.Outer.*;\n", "Item", {"a/Outer.java": _INNER}, [_AT_OUTER]),
            (
                "import a.Outer.*;\nimport b.Outer.*;\n",
                "Item",
                {"a/Outer.java": _OUTER, "b/Outer.java": _OUTER.replace("a;", "b;")},
                [],
            ),
            (
                "import a.Outer.*;\nimport com.lib.*;\n",
                "Item",
                {"a/Outer.java": _INHERITS, "a/Base.java": _OUTER.replace("Outer", "Base")},
                [],
            ),
            ("import com.lib.Item;\nimport a.Outer.*;\n", "Item", {"a/Outer.java": _OUTER}, []),
            (
                "import a.Outer.*;\n",
                "Item",
                {"a/Outer.java": _OUTER, "d/Item.java": _D_ITEM},
                [_AT_D],
            ),
            ("import a.Outer;\n", "Item", {"a/Outer.java": _OUTER}, []),
            ("import com.lib.Item;\n", "Item", {}, []),
            ("import x.a.*;\n", "Item", {"x/a/Item.java": "package x.a;\nclass Item " + _ITEM}, []),
            ("", "Item[]", {"d/Item.java": _D_ITEM}, []),
            ("", "<Item> Item", {"d/Item.java": _D_ITEM}, []),
        ],
        ids=[
            "a-member-type-its-wildcard-import-of-a-class-brings-in",
            "two-member-types-of-two-wildcard-imports",
            "a-wildcard-of-a-class-brings-in-no-inherited-member-type",
            "an-import-from-outside-shadows-a-wildcard-member-type",
            "the-declaring-package-shadows-a-wildcard-member-type",
            "an-import-of-a-class-brings-in-no-member-type",
            "an-import-from-outside",
            "a-package-private-type-of-another-package",
            "an-array",
            "a-type-parameter-of-the-method",
        ],
    )
    def test_the_type_is_the_one_the_declaring_file_names(
        self,
        tmp_path: Path,
        header: str,
        returns: str,
        types: dict[str, str],
        expected: list[tuple[str, str]],
    ) -> None:
        assert self._chain(tmp_path, header, returns, types) == expected

    @pytest.mark.parametrize(
        ("outer", "returns", "expected"),
        [
            (_OUTER, "Item", [_AT_OUTER]),
            (_INNER, "Item", []),
            (_OUTER.replace("static class Item", "record Item()"), "Item", [_AT_OUTER]),
            (_IN_INTERFACE, "Item", [_AT_OUTER]),
            (_INTERFACE, "Item", [_AT_OUTER]),
            (
                "package a;\n@lombok.Builder\npublic class Outer {\n    int tag;\n}\n",
                "OuterBuilder",
                [("a/Outer.java::OuterBuilder::tag", "return_type_import")],
            ),
        ],
        ids=["static", "not-static", "record", "in-an-interface", "interface", "lombok-builder"],
    )
    def test_a_static_wildcard_of_a_class_brings_in_its_static_member_types(
        self, tmp_path: Path, outer: str, returns: str, expected: list[tuple[str, str]]
    ) -> None:
        header = "import static a.Outer.*;\nimport com.lib.*;\n"
        assert self._chain(tmp_path, header, returns, {"a/Outer.java": outer}) == expected


class TestJavaQualifiedTypeReceiver:
    """``B.Create.make()`` is ``B``'s nested ``Create``, though ``A`` nests one too."""

    @staticmethod
    def _outer(name: str, extra: str = "") -> str:
        return (
            f"package p;\npublic interface {name} {{\n    class Create {{\n"
            "        public static Create make() { return null; }\n"
            f"        public void run() {{}}\n{extra}    }}\n}}\n"
        )

    def _targets(self, tmp_path: Path, body: str, imports: str) -> list[tuple[str, str]]:
        files = {
            "p/A.java": self._outer("A", "        public void onlyInA() {}\n"),
            "p/B.java": self._outer("B"),
            "u/Use.java": f"package u;\n{imports}class Use {{\n    void go() {{\n"
            f"        {body}\n    }}\n}}\n",
        }
        parsed = _parse_all(tmp_path, {k: ("java", v) for k, v in files.items()})
        _link_imports(parsed, {"u/Use.java": {"p.A": "p/A.java", "p.B": "p/B.java"}})
        imported = {"u/Use.java": {"p/A.java", "p/B.java"}, "p/A.java": set(), "p/B.java": set()}
        resolver = CallResolver(parsed, imported, repo_path=str(tmp_path))
        calls = parsed["u/Use.java"].calls
        return sorted((rc.callee_id, rc.origin) for rc in resolver.resolve_file("u/Use.java", calls))

    @pytest.mark.parametrize(
        "imports", ["import p.A;\nimport p.B;\n", "import p.B;\nimport p.A;\n"], ids=["ab", "ba"]
    )
    def test_the_whole_path_names_the_type(self, tmp_path: Path, imports: str) -> None:
        assert self._targets(tmp_path, "B.Create.make();", imports) == [
            ("p/B.java::Create::make", "receiver_import")
        ]

    def test_a_chain_types_its_head_by_the_whole_path(self, tmp_path: Path) -> None:
        imports = "import p.A;\nimport p.B;\n"
        assert self._targets(tmp_path, "B.Create.make().run();", imports) == [
            ("p/B.java::Create::make", "receiver_import"),
            ("p/B.java::Create::run", "return_type_import"),
        ]

    def test_a_type_that_lacks_the_method_answers_nothing(self, tmp_path: Path) -> None:
        """Only ``A.Create`` declares ``onlyInA``; the last segment alone would bind it."""
        assert self._targets(tmp_path, "B.Create.onlyInA();", "import p.A;\nimport p.B;\n") == []

    @pytest.mark.parametrize("receiver", ["X.CONST", "X.inner"])
    def test_a_path_that_is_not_a_member_type_stays_bare(
        self, tmp_path: Path, receiver: str
    ) -> None:
        source = f"class Use {{\n    void go() {{\n        {receiver}.m();\n    }}\n}}\n"
        parsed = _parse_all(tmp_path, {"Use.java": ("java", source)})
        assert [c.receiver_name for c in parsed["Use.java"].calls] == [None]

    def test_a_path_written_across_lines_is_read_whole(self, tmp_path: Path) -> None:
        body = "B\n            .Create\n            .make()\n            .run();"
        assert self._targets(tmp_path, body, "import p.A;\nimport p.B;\n") == [
            ("p/B.java::Create::make", "receiver_import"),
            ("p/B.java::Create::run", "return_type_import"),
        ]

    def test_a_path_naming_no_type_keeps_its_bare_reading(self, tmp_path: Path) -> None:
        """``Color.Red`` is an enum constant: ``m`` binds as it did before the path was read."""
        files = {
            "p/Color.java": "package p;\npublic enum Color {\n    Red;\n    public void m() {}\n}\n",
            "p/Use.java": "package p;\nclass Use {\n    void go() {\n        Color.Red.m();\n    }\n}\n",
        }
        parsed = _parse_all(tmp_path, {k: ("java", v) for k, v in files.items()})
        resolver = CallResolver(parsed, {k: set() for k in parsed}, repo_path=str(tmp_path))
        calls = parsed["p/Use.java"].calls
        assert [c.receiver_name for c in calls] == ["Color.Red"]
        assert [rc.callee_id for rc in resolver.resolve_file("p/Use.java", calls)] == [
            "p/Color.java::Color::m"
        ]


class TestJavaChainOnAWrittenType:
    """The ``a`` of ``new Order().a().b()`` is ``Order``'s, though the caller declares one too."""

    @pytest.mark.parametrize(
        ("body", "reached"),
        [
            ("new Order().a().b();", ["Order::a", "Order::b"]),
            ("((Order<?>) o).a().b();", ["Order::a", "Order::b"]),
            ("new BigDecimal(1).b().b();", []),
        ],
        ids=["construction", "generic-cast", "outside-type"],
    )
    def test_the_written_type_types_the_chain(
        self, tmp_path: Path, body: str, reached: list[str]
    ) -> None:
        files = {
            "Order.java": "class Order<T> { native Order a(); native Order b(); }\n",
            "Use.java": f"class Use {{ Use a() {{ return this; }}\nvoid go(Object o) {{ {body} }} }}",
        }
        edges = _edges(_parse_all(tmp_path, {k: ("java", v) for k, v in files.items()}), tmp_path)
        assert [c.partition("::")[2] for _, c, *_ in edges if not c.endswith("::Order")] == reached


class TestOwnerAwareModuleTier:
    """The module and import-name tiers pick an owner, not just a file.

    Both end in a lookup on ``_file_symbols``, which is flat and last-wins. A
    file declaring ``new`` on several types answered every ``Type::new()`` with
    whichever came last: the right file, the wrong owner.
    """

    def test_a_scoped_call_reaches_its_own_type_not_the_files_last(
        self, tmp_path: Path
    ) -> None:
        """Without the owner lookup this lands on ``Second::new``."""
        parsed = _parse_all(
            tmp_path,
            {
                "shapes.rs": (
                    "rust",
                    "pub struct First;\n"
                    "pub struct Second;\n"
                    "\n"
                    "impl First {\n"
                    "    pub fn new() -> First { First }\n"
                    "}\n"
                    "\n"
                    "impl Second {\n"
                    "    pub fn new() -> Second { Second }\n"
                    "}\n",
                ),
                "main.rs": (
                    "rust",
                    "use crate::shapes::First;\n"
                    "\n"
                    "pub fn run() -> First {\n"
                    "    First::new()\n"
                    "}\n",
                ),
            },
        )
        _link_imports(parsed, {"main.rs": {"crate::shapes::First": "shapes.rs"}})
        assert (
            "main.rs::run",
            "shapes.rs::First::new",
            0.88,
            "module_alias",
        ) in _edges(parsed, tmp_path)

    def test_a_module_qualifier_still_reaches_the_free_function(
        self, tmp_path: Path
    ) -> None:
        """``util::helper()`` names a module, and a module owns nothing."""
        parsed = _parse_all(
            tmp_path,
            {
                "util.rs": (
                    "rust",
                    "pub struct Thing;\n"
                    "\n"
                    "impl Thing {\n"
                    "    pub fn helper() -> u8 { 1 }\n"
                    "}\n"
                    "\n"
                    "pub fn helper() -> u8 { 2 }\n",
                ),
                "main.rs": (
                    "rust",
                    "use crate::util;\n"
                    "\n"
                    "pub fn run() -> u8 {\n"
                    "    util::helper()\n"
                    "}\n",
                ),
            },
        )
        _link_imports(parsed, {"main.rs": {"crate::util": "util.rs"}})
        assert (
            "main.rs::run",
            "util.rs::helper",
            0.88,
            "module_alias",
        ) in _edges(parsed, tmp_path)

    def test_a_python_module_alias_is_not_hijacked_by_a_method_of_that_name(
        self, tmp_path: Path
    ) -> None:
        """Strategy 1 carries the same lookup, and a real alias owns nothing."""
        parsed = _parse_all(
            tmp_path,
            {
                "models.py": (
                    "python",
                    "class Widget:\n"
                    "    def build(self):\n"
                    "        return 2\n"
                    "\n"
                    "\n"
                    "def build():\n"
                    "    return 1\n",
                ),
                "caller.py": (
                    "python",
                    "import models\n\ndef run():\n    return models.build()\n",
                ),
            },
        )
        _link_imports(parsed, {"caller.py": {"models": "models.py"}})
        assert (
            "caller.py::run",
            "models.py::build",
            0.88,
            "module_alias",
        ) in _edges(parsed, tmp_path)


# Each module declares a top-level ``build`` first and a same-named method
# after it, so a flat last-wins lookup answers with the method.
_MODULE_ONLY_ALIAS_CASES = {
    "dart": (
        "lib/log.dart",
        "void build(String m) {}\n\nclass JsonLogger {\n  void build(String m) {}\n}\n",
        "lib/caller.dart",
        "import 'log.dart' as log;\n\nvoid run() {\n  log.build('hi');\n}\n",
    ),
    "python": (
        "models.py",
        "def build():\n    return 1\n\n\nclass Widget:\n    def build(self):\n        return 2\n",
        "caller.py",
        "import models as m\n\ndef run():\n    return m.build()\n",
    ),
    "typescript": (
        "util.ts",
        "export function build(): number { return 1; }\n\n"
        "export class Widget {\n  build(): number { return 2; }\n}\n",
        "caller.ts",
        "import * as util from './util';\n\n"
        "export function run(): number {\n  return util.build();\n}\n",
    ),
    "javascript": (
        "util.js",
        "export function build() { return 1; }\n\nexport class Widget {\n  build() { return 2; }\n}\n",
        "caller.js",
        "import * as util from './util';\n\nexport function run() {\n  return util.build();\n}\n",
    ),
    "go": (
        "util/util.go",
        "package util\n\nfunc Build() int { return 1 }\n\n"
        "type W struct{}\n\nfunc (w W) Build() int { return 2 }\n",
        "main.go",
        'package main\n\nimport "example.com/m/util"\n\nfunc run() int {\n\treturn util.Build()\n}\n',
    ),
    "rust": (
        "helpers/src/lib.rs",
        "pub fn build() -> u8 { 1 }\n\npub struct Widget;\n\n"
        "impl Widget {\n    pub fn build(&self) -> u8 { 2 }\n}\n",
        "src/main.rs",
        "extern crate helpers as h;\n\npub fn run() -> u8 {\n    h::build()\n}\n",
    ),
    "swift": (
        "Util.swift",
        "func build() -> Int { return 1 }\n\nclass Widget {\n    func build() -> Int { return 2 }\n}\n",
        "Caller.swift",
        "import Util\n\nfunc run() -> Int {\n    return Util.build()\n}\n",
    ),
}


class TestModuleAliasReachesTopLevelOnly:
    """A call through an alias that names a module reaches its top-level names.

    ``import 'log.dart' as log; log.message()`` calls log.dart's ``message``,
    never ``_JsonLogger.message`` declared later in the same file.
    """

    @pytest.mark.parametrize("lang", sorted(_MODULE_ONLY_ALIAS_CASES))
    def test_the_top_level_function_wins_over_a_later_method(
        self, tmp_path: Path, lang: str
    ) -> None:
        module, module_src, caller, caller_src = _MODULE_ONLY_ALIAS_CASES[lang]
        parsed = _parse_all(tmp_path, {module: (lang, module_src), caller: (lang, caller_src)})
        links = {imp.module_path: module for imp in parsed[caller].imports}
        _link_imports(parsed, {caller: links})
        import_targets = {caller: {module}, module: set()}
        caller_id = f"{caller}::run"
        callees = {
            callee
            for src, callee, _, _ in _edges(parsed, tmp_path, import_targets)
            if src == caller_id
        }
        assert callees == {f"{module}::{'Build' if lang == 'go' else 'build'}"}

    def test_an_astro_frontmatter_alias_reaches_the_top_level_function(
        self, tmp_path: Path
    ) -> None:
        """Astro frontmatter is TypeScript, so its namespace import names a module."""
        module, module_src, _, _ = _MODULE_ONLY_ALIAS_CASES["typescript"]
        caller = "Page.astro"
        caller_src = (
            "---\nimport * as util from './util';\n\n"
            "function run(): number {\n  return util.build();\n}\n---\n<p>hi</p>\n"
        )
        parsed = _parse_all(
            tmp_path, {module: ("typescript", module_src), caller: ("astro", caller_src)}
        )
        _link_imports(parsed, {caller: {"./util": module}})
        import_targets = {caller: {module}, module: set()}
        callees = {
            callee
            for src, callee, _, _ in _edges(parsed, tmp_path, import_targets)
            if src == f"{caller}::run"
        }
        assert callees == {f"{module}::build"}

    def test_a_csharp_type_alias_still_reaches_the_type_s_members(
        self, tmp_path: Path
    ) -> None:
        """``using A = N.T;`` may alias a type, so C# keeps the member lookup."""
        parsed = _parse_all(
            tmp_path,
            {
                "Shapes.cs": (
                    "csharp",
                    "namespace N {\n"
                    "    public class Shape {\n"
                    "        public static int Make() { return 1; }\n"
                    "    }\n"
                    "}\n",
                ),
                "Caller.cs": (
                    "csharp",
                    "using S = N.Shape;\n"
                    "\n"
                    "public class Caller {\n"
                    "    public int Run() { return S.Make(); }\n"
                    "}\n",
                ),
            },
        )
        _link_imports(parsed, {"Caller.cs": {"N.Shape": "Shapes.cs"}})
        import_targets = {"Caller.cs": {"Shapes.cs"}, "Shapes.cs": set()}
        assert (
            "Caller.cs::Caller::Run",
            "Shapes.cs::Shape::Make",
            0.88,
            "module_alias",
        ) in _edges(parsed, tmp_path, import_targets)

    def test_rebound_alias_is_not_redirected_to_original_definition(
        self, tmp_path: Path
    ) -> None:
        parsed = _parse_all(
            tmp_path,
            {
                "mod.py": (
                    "python",
                    "def _impl():\n"
                    "    pass\n"
                    "\n"
                    "wrapped = _impl\n"
                    "wrapped = cache(wrapped)\n"
                    "\n"
                    "def use_it():\n"
                    "    wrapped()\n",
                ),
            },
        )

        edges = _edges(parsed, tmp_path)

        assert (
            "mod.py::use_it",
            "mod.py::wrapped",
            0.95,
            "same_file",
        ) in edges

        assert (
            "mod.py::use_it",
            "mod.py::_impl",
            0.95,
            "same_file",
        ) not in edges

    
    def test_chained_alias_redirects_to_final_definition(
        self, tmp_path: Path
    ) -> None:
        parsed = _parse_all(
            tmp_path,
            {
                "mod.py": (
                    "python",
                    "def real():\n"
                    "    pass\n"
                    "\n"
                    "widget = real\n"
                    "s = widget\n"
                    "\n"
                    "def use_it():\n"
                    "    s()\n",
                ),
            },
        )

        edges = _edges(parsed, tmp_path)

        assert (
            "mod.py::use_it",
            "mod.py::real",
            0.95,
            "same_file",
        ) in edges
        assert (
            "mod.py::use_it",
            "mod.py::widget",
            0.95,
            "same_file",
        ) not in edges
        assert (
            "mod.py::use_it",
            "mod.py::s",
            0.95,
            "same_file",
        ) not in edges


class TestExternalReceiverType:
    """A Java receiver declared with a type the repo does not own is refused.

    Every case declares a same-package ``TagSet`` with ``get`` and ``add``, the
    names a name-only tier would otherwise hand the call to.
    """

    _PKG = "src/org/acme/"
    _TAGSET = (
        "package org.acme;\npublic class TagSet {\n"
        "    public Object get(int i) { return null; }\n"
        "    public boolean add(Object o) { return true; }\n}\n"
    )

    def _caller_edges(
        self, tmp_path: Path, caller: str, **others: str
    ) -> list[tuple[str, str, float, str]]:
        files = {"TagSet.java": self._TAGSET, **others, "Caller.java": caller}
        parsed = _parse_all(tmp_path, {self._PKG + k: ("java", v) for k, v in files.items()})
        return [e for e in _edges(parsed, tmp_path) if "Caller.java" in e[0]]

    @staticmethod
    def _caller(imports: str, body: str, members: str = "") -> str:
        return (
            f"package org.acme;\n{imports}public class Caller {{\n{members}"
            f"    public Object run({body}\n    }}\n}}\n"
        )

    def test_an_imported_jdk_type_is_refused(self, tmp_path: Path) -> None:
        caller = self._caller(
            "import java.util.ArrayList;\n",
            "ArrayList<Object> stack) {\n        return stack.get(0);",
        )
        assert self._caller_edges(tmp_path, caller) == []

    def test_a_java_lang_type_needs_no_import_to_be_refused(self, tmp_path: Path) -> None:
        caller = self._caller(
            "", ") {\n        StringBuilder sb = new StringBuilder();\n        return sb.add(1);"
        )
        assert self._caller_edges(tmp_path, caller) == []

    def test_a_field_of_a_jdk_type_is_refused(self, tmp_path: Path) -> None:
        caller = self._caller(
            "import java.util.List;\n",
            ") {\n        return items.get(0);",
            members="    private final List<Object> items = null;\n",
        )
        assert self._caller_edges(tmp_path, caller) == []

    def test_a_member_type_of_a_jdk_type_is_refused(self, tmp_path: Path) -> None:
        caller = self._caller(
            "import java.util.Map;\n",
            "Map.Entry<String, Object> e) {\n        return e.get(0);",
        )
        assert self._caller_edges(tmp_path, caller) == []

    def test_a_wildcard_imported_jdk_type_is_refused(self, tmp_path: Path) -> None:
        caller = self._caller("import java.util.*;\n", "List<Object> l) {\n        return l.get(0);")
        assert self._caller_edges(tmp_path, caller) == []

    def test_a_type_imported_from_outside_the_repo_is_refused(self, tmp_path: Path) -> None:
        caller = self._caller(
            "import com.vendor.Multiset;\n",
            "Multiset<Object> m) {\n        return m.add(1);",
        )
        assert self._caller_edges(tmp_path, caller) == []

    def test_the_static_type_decides_over_a_repo_subclass(self, tmp_path: Path) -> None:
        """``ArrayList l = new Elements()`` calls ``ArrayList.get``; the override is dispatch."""
        elements = (
            "package org.acme;\nimport java.util.ArrayList;\n"
            "public class Elements extends ArrayList<Object> {\n"
            "    public Object get(int i) { return null; }\n}\n"
        )
        caller = self._caller(
            "import java.util.ArrayList;\n",
            ") {\n        ArrayList<Object> l = new Elements();\n        return l.get(0);",
        )
        edges = self._caller_edges(tmp_path, caller, **{"Elements.java": elements})
        assert not [e for e in edges if e[1].endswith("::get")]

    def test_a_repo_subclass_of_a_jdk_type_resolves(self, tmp_path: Path) -> None:
        elements = (
            "package org.acme;\nimport java.util.ArrayList;\n"
            "public class Elements extends ArrayList<Object> {\n"
            "    public Object get(int i) { return null; }\n}\n"
        )
        caller = self._caller("", "Elements l) {\n        return l.get(0);")
        assert (
            "src/org/acme/Caller.java::Caller::run",
            "src/org/acme/Elements.java::Elements::get",
            0.90,
            "receiver_typed_same_package",
        ) in self._caller_edges(tmp_path, caller, **{"Elements.java": elements})

    def test_a_repo_class_shadowing_a_jdk_name_resolves(self, tmp_path: Path) -> None:
        shadow = (
            "package org.acme;\npublic class List {\n"
            "    public Object get(int i) { return null; }\n}\n"
        )
        caller = self._caller("", "List l) {\n        return l.get(0);")
        assert (
            "src/org/acme/Caller.java::Caller::run",
            "src/org/acme/List.java::List::get",
            0.90,
            "receiver_typed_same_package",
        ) in self._caller_edges(tmp_path, caller, **{"List.java": shadow})

    def test_a_builtin_local_leaves_this_field_to_the_field(self, tmp_path: Path) -> None:
        """``this.data.get()`` reaches the resolver as ``data.get()``, beside a ``String data``."""
        caller = self._caller(
            "",
            ") {\n        String data = null;\n        return this.data.get(0);",
            members="    private final TagSet data = new TagSet();\n",
        )
        assert (
            "src/org/acme/Caller.java::Caller::run",
            "src/org/acme/TagSet.java::TagSet::get",
            0.90,
            "receiver_field_same_package",
        ) in self._caller_edges(tmp_path, caller)

    def test_an_inner_repo_class_resolves(self, tmp_path: Path) -> None:
        outer = (
            "package org.acme;\npublic class Outer {\n    public static class Inner {\n"
            "        public Object get(int i) { return null; }\n    }\n}\n"
        )
        caller = self._caller("", "Outer.Inner x) {\n        return x.get(0);")
        assert (
            "src/org/acme/Caller.java::Caller::run",
            "src/org/acme/Outer.java::Inner::get",
            0.90,
            "receiver_typed_same_package",
        ) in self._caller_edges(tmp_path, caller, **{"Outer.java": outer})

    # Unknown rather than external, so not refused; a Java member call still
    # has no bare-name reading to fall back to.
    def test_a_generic_parameter_gets_no_bare_name_edge(self, tmp_path: Path) -> None:
        caller = self._caller(
            "",
            "Object o) {\n        return run2(o);\n    }\n"
            "    public <T> Object run2(T x) {\n        return x.get(0);",
        )
        assert not [e for e in self._caller_edges(tmp_path, caller) if e[1].endswith("::get")]

    def test_a_wildcard_imported_unknown_type_gets_no_bare_name_edge(
        self, tmp_path: Path
    ) -> None:
        caller = self._caller("import com.vendor.*;\n", "Widget w) {\n        return w.get(0);")
        assert self._caller_edges(tmp_path, caller) == []

    def test_an_unresolved_import_of_a_repo_type_gets_no_bare_name_edge(
        self, tmp_path: Path
    ) -> None:
        """No import-resolution phase runs here, so the import reads as external."""
        caller = self._caller(
            "import org.acme.TagSet;\n", "TagSet t) {\n        return t.get(0);"
        )
        assert self._caller_edges(tmp_path, caller) == []

    def test_only_java_records_builtin_declarations(self) -> None:
        from repowise.core.ingestion.languages.receiver_types import (
            EXTERNAL_TYPE_LANGUAGES,
            scan_declarations,
        )

        assert frozenset({"java"}) == EXTERNAL_TYPE_LANGUAGES
        # Each name is a builtin of its own language.
        assert [d.type_name for d in scan_declarations("Task<Foo> t;\n", "csharp")] == []
        assert [d.type_name for d in scan_declarations("List<Foo> xs;\n", "java")] == [
            "external:List"
        ]


class TestPythonRebindingOfADefinition:
    """``Factory = deco(Factory)`` rebinds the class; it is not a second symbol."""

    def test_a_rebound_class_keeps_its_own_symbol(self, tmp_path: Path) -> None:
        parsed = _parse_all(
            tmp_path,
            {
                "mod.py": (
                    "python",
                    "def deco(cls):\n    return cls\n\n"
                    "class Factory:\n    pass\n\n"
                    "Factory = deco(Factory)\n\n"
                    "def use_it():\n    Factory()\n",
                )
            },
        )
        factories = [s for s in parsed["mod.py"].symbols if s.name == "Factory"]
        assert [(s.kind, s.start_line) for s in factories] == [("class", 4)]
        assert ("mod.py::use_it", "mod.py::Factory", 0.95, "same_file") in _edges(
            parsed, tmp_path
        )

    def test_an_assignment_with_no_definition_stays_a_symbol(self, tmp_path: Path) -> None:
        parsed = _parse_all(tmp_path, {"mod.py": ("python", "handler = make()\n")})
        assert [s.kind for s in parsed["mod.py"].symbols] == ["variable"]


class TestPythonNameAliasAssignment:
    """A plain-name alias must redirect onto the real definition, not its own line (#2791)."""

    def test_a_non_chained_alias_resolves_to_the_real_definition(self, tmp_path: Path) -> None:
        parsed = _parse_all(
            tmp_path,
            {
                "mod.py": (
                    "python",
                    "def widget():\n"
                    "    pass\n"
                    "\n"
                    "s = widget\n"
                    "\n"
                    "def use_it():\n"
                    "    s()\n",
                )
            },
        )
        assert _edges(parsed, tmp_path) == [("mod.py::use_it", "mod.py::widget", 0.95, "same_file")]

    def test_a_chained_alias_resolves_every_target_and_the_middle_name_exists(
        self, tmp_path: Path
    ) -> None:
        parsed = _parse_all(
            tmp_path,
            {
                "mod.py": (
                    "python",
                    "def widget():\n"
                    "    pass\n"
                    "\n"
                    "s = attributes = widget\n"
                    "\n"
                    "def use_it():\n"
                    "    s()\n"
                    "    attributes()\n"
                    "    widget()\n",
                )
            },
        )
        names = {sym.name for sym in parsed["mod.py"].symbols}
        assert "attributes" in names  # the query alone drops this today

        edges = _edges(parsed, tmp_path)
        assert edges == [
            ("mod.py::use_it", "mod.py::widget", 0.95, "same_file"),
            ("mod.py::use_it", "mod.py::widget", 0.95, "same_file"),
            ("mod.py::use_it", "mod.py::widget", 0.95, "same_file"),
        ]

    def test_a_non_name_right_hand_side_is_unaffected(self, tmp_path: Path) -> None:
        """A call or an attribute access is a real value, not an alias of a name."""
        parsed = _parse_all(
            tmp_path,
            {
                "mod.py": (
                    "python",
                    "def widget():\n"
                    "    pass\n"
                    "\n"
                    "s = widget()\n"
                    "\n"
                    "def use_it():\n"
                    "    s()\n",
                ),
                "attr.py": (
                    "python",
                    "class C:\n"
                    "    widget = None\n"
                    "\n"
                    "s = C.widget\n"
                    "\n"
                    "def use_it():\n"
                    "    s()\n",
                ),
            },
        )
        mod_symbol = next(sym for sym in parsed["mod.py"].symbols if sym.name == "s")
        attr_symbol = next(sym for sym in parsed["attr.py"].symbols if sym.name == "s")
        assert mod_symbol.alias_of is None
        assert attr_symbol.alias_of is None

        edges = _edges(parsed, tmp_path)
        assert ("mod.py::use_it", "mod.py::s", 0.95, "same_file") in edges
        assert ("attr.py::use_it", "attr.py::s", 0.95, "same_file") in edges

    def test_class_alias_prefers_class_scoped_target_over_module_name(
        self, tmp_path: Path
    ) -> None:
        from dataclasses import replace

        parsed = _parse_all(
            tmp_path,
            {
                "mod.py": (
                    "python",
                    "def widget():\n"
                    "    pass\n"
                    "\n"
                    "class C:\n"
                    "    def widget():\n"
                    "        pass\n"
                    "\n"
                    "    def use_it():\n"
                    "        s()\n",
                )
            },
        )

        # Python's symbol query intentionally excludes class-body assignments.
        # Inject the equivalent alias to test resolver indexing in isolation.
        pf = parsed["mod.py"]
        class_widget = next(
            sym for sym in pf.symbols if sym.id == "mod.py::C::widget"
        )
        pf.symbols.append(
            replace(
                class_widget,
                id="mod.py::C::s::alias@100",
                name="s",
                qualified_name="mod.C.s",
                alias_of="widget",
            )
        )

        edges = _edges(parsed, tmp_path)

        assert (
            "mod.py::C::use_it",
            "mod.py::C::widget",
            0.95,
            "same_file",
        ) in edges
        assert (
            "mod.py::C::use_it",
            "mod.py::widget",
            0.95,
            "same_file",
        ) not in edges

    def test_chained_alias_does_not_overwrite_real_definition(
        self, tmp_path: Path
    ) -> None:
        parsed = _parse_all(
            tmp_path,
            {
                "mod.py": (
                    "python",
                    "def attributes():\n"
                    "    pass\n"
                    "\n"
                    "def widget():\n"
                    "    pass\n"
                    "\n"
                    "s = attributes = widget\n"
                    "\n"
                    "def use_attributes():\n"
                    "    attributes()\n"
                    "\n"
                    "def use_alias():\n"
                    "    s()\n",
                )
            },
        )

        edges = _edges(parsed, tmp_path)

        assert (
            "mod.py::use_attributes",
            "mod.py::widget",
            0.95,
            "same_file",
        ) in edges

        assert (
            "mod.py::use_alias",
            "mod.py::widget",
            0.95,
            "same_file",
        ) in edges

        attributes_symbols = [
            symbol
            for symbol in parsed["mod.py"].symbols
            if symbol.name == "attributes"
        ]

        assert len(attributes_symbols) == 2
        assert len({symbol.id for symbol in attributes_symbols}) == 2

    def _imported_alias_repo(self, tmp_path: Path, alias_line: str) -> dict[str, ParsedFile]:
        parsed = _parse_all(
            tmp_path,
            {
                "pkg/_make.py": ("python", "def attrs():\n    pass\n"),
                "pkg/__init__.py": (
                    "python",
                    f"from pkg._make import attrs\n\n{alias_line}\n",
                ),
                "app.py": (
                    "python",
                    "import pkg\nfrom pkg import s\n\n"
                    "def via_module():\n    pkg.s()\n\n"
                    "def via_name():\n    s()\n",
                ),
            },
        )
        _link_imports(
            parsed,
            {
                "app.py": {"pkg": "pkg/__init__.py"},
                "pkg/__init__.py": {"pkg._make": "pkg/_make.py"},
            },
        )
        return parsed

    def _app_edges(self, parsed: dict[str, ParsedFile], tmp_path: Path) -> set[tuple[str, str]]:
        return {
            (caller, callee)
            for caller, callee, _, _ in _edges(parsed, tmp_path)
            if caller.startswith("app.py")
        }

    def test_an_alias_of_an_imported_name_resolves_to_its_definition(
        self, tmp_path: Path
    ) -> None:
        """``s = attributes = attrs`` re-exports an imported def under new names."""
        parsed = self._imported_alias_repo(tmp_path, "s = attributes = attrs")
        assert self._app_edges(parsed, tmp_path) == {
            ("app.py::via_module", "pkg/_make.py::attrs"),
            ("app.py::via_name", "pkg/_make.py::attrs"),
        }

    def test_a_class_level_alias_of_an_imported_name_is_not_linked(
        self, tmp_path: Path
    ) -> None:
        """Only a module-level alias is linked; ``class C: s = attrs`` is left alone."""
        parsed = _parse_all(
            tmp_path,
            {
                "pkg/_make.py": ("python", "def attrs():\n    pass\n"),
                "pkg/__init__.py": (
                    "python",
                    "from pkg._make import attrs\n\nclass C:\n    s = attrs\n",
                ),
                "app.py": ("python", "from pkg import C\n\ndef run():\n    C.s()\n"),
            },
        )
        _link_imports(
            parsed,
            {
                "app.py": {"pkg": "pkg/__init__.py"},
                "pkg/__init__.py": {"pkg._make": "pkg/_make.py"},
            },
        )
        assert ("app.py::run", "pkg/_make.py::attrs") not in self._app_edges(parsed, tmp_path)

    def test_an_alias_of_a_renamed_import_resolves_to_its_definition(
        self, tmp_path: Path
    ) -> None:
        parsed = self._imported_alias_repo(
            tmp_path, "from pkg._make import attrs as _attrs\ns = _attrs"
        )
        assert ("app.py::via_name", "pkg/_make.py::attrs") in self._app_edges(parsed, tmp_path)

    def test_a_value_built_from_an_imported_name_is_not_an_alias(
        self, tmp_path: Path
    ) -> None:
        parsed = self._imported_alias_repo(tmp_path, "s = attrs()")
        assert self._app_edges(parsed, tmp_path) == {
            ("app.py::via_module", "pkg/__init__.py::s"),
            ("app.py::via_name", "pkg/__init__.py::s"),
        }

    def test_an_alias_of_an_imported_module_is_left_alone(self, tmp_path: Path) -> None:
        parsed = _parse_all(
            tmp_path,
            {
                "pkg/helpers.py": ("python", "def helpers():\n    pass\n"),
                "pkg/__init__.py": ("python", "import pkg.helpers as helpers\n\ns = helpers\n"),
                "app.py": ("python", "import pkg\n\ndef run():\n    pkg.s()\n"),
            },
        )
        _link_imports(
            parsed,
            {
                "app.py": {"pkg": "pkg/__init__.py"},
                "pkg/__init__.py": {"pkg.helpers": "pkg/helpers.py"},
            },
        )
        assert ("app.py::run", "pkg/helpers.py::helpers") not in self._app_edges(parsed, tmp_path)


_JS_TS = [("javascript", "js"), ("typescript", "ts")]


class TestJsBareCallSkipsClassMembers:
    """A JS/TS bare ``foo()`` never names a class method: that needs ``this.``.

    ``_file_symbols`` is flat and holds class members, so Tier 1 used to bind a
    bare call to a same-named method ahead of the import tier.
    """

    @pytest.mark.parametrize(("lang", "ext"), _JS_TS)
    def test_an_imported_name_beats_a_same_named_method(
        self, tmp_path: Path, lang: str, ext: str
    ) -> None:
        lib, caller = f"a.{ext}", f"b.{ext}"
        parsed = _parse_all(
            tmp_path,
            {
                lib: (lang, "export function getSettings() { return 1; }\n"),
                caller: (
                    lang,
                    "import { getSettings } from './a';\n"
                    "class C {\n"
                    "  getSettings() { return 2; }\n"
                    "  load() { return getSettings(); }\n"
                    "}\n",
                ),
            },
        )
        _link_imports(parsed, {caller: {imp.module_path: lib for imp in parsed[caller].imports}})
        edges = [
            (callee, origin)
            for src, callee, _, origin in _edges(parsed, tmp_path, {caller: {lib}, lib: set()})
            if src == f"{caller}::C::load"
        ]
        assert edges == [(f"{lib}::getSettings", "import_scoped")]

    @pytest.mark.parametrize(("lang", "ext"), _JS_TS)
    def test_a_method_alone_is_not_a_same_file_bare_call_target(
        self, tmp_path: Path, lang: str, ext: str
    ) -> None:
        """Tier 1 declines; a later tier may still guess, but never as ``same_file``."""
        caller = f"b.{ext}"
        parsed = _parse_all(
            tmp_path,
            {
                caller: (
                    lang,
                    "class C {\n"
                    "  getSettings() { return 2; }\n"
                    "  load() { return getSettings(); }\n"
                    "}\n",
                ),
            },
        )
        assert not [
            e
            for e in _edges(parsed, tmp_path)
            if e[1] == f"{caller}::C::getSettings" and e[3] == "same_file"
        ]

    @pytest.mark.parametrize(("lang", "ext"), _JS_TS)
    def test_a_top_level_function_still_resolves_same_file(
        self, tmp_path: Path, lang: str, ext: str
    ) -> None:
        caller = f"b.{ext}"
        parsed = _parse_all(
            tmp_path,
            {
                caller: (
                    lang,
                    "function helper() { return 1; }\n"
                    "class C {\n"
                    "  load() { return helper(); }\n"
                    "}\n",
                ),
            },
        )
        assert (f"{caller}::C::load", f"{caller}::helper", 0.95, "same_file") in _edges(
            parsed, tmp_path
        )

    @pytest.mark.parametrize(("lang", "ext"), _JS_TS)
    def test_a_top_level_function_beats_a_later_same_named_method(
        self, tmp_path: Path, lang: str, ext: str
    ) -> None:
        """The flat index is last-wins; a bare call must still find the top level."""
        caller = f"b.{ext}"
        parsed = _parse_all(
            tmp_path,
            {
                caller: (
                    lang,
                    "function helper() { return 1; }\n"
                    "class C {\n"
                    "  load() { return helper(); }\n"
                    "}\n"
                    "class D {\n"
                    "  helper() { return 3; }\n"
                    "}\n",
                ),
            },
        )
        callees = {
            callee for src, callee, _, _ in _edges(parsed, tmp_path) if src == f"{caller}::C::load"
        }
        assert callees == {f"{caller}::helper"}

    @pytest.mark.parametrize(("lang", "ext"), _JS_TS)
    def test_this_call_still_reaches_the_method(
        self, tmp_path: Path, lang: str, ext: str
    ) -> None:
        caller = f"b.{ext}"
        parsed = _parse_all(
            tmp_path,
            {
                caller: (
                    lang,
                    "class C {\n"
                    "  getSettings() { return 2; }\n"
                    "  load() { return this.getSettings(); }\n"
                    "}\n",
                ),
            },
        )
        assert (
            f"{caller}::C::load",
            f"{caller}::C::getSettings",
            0.95,
            "self_scope",
        ) in _edges(parsed, tmp_path)


class TestKotlinExtensionReceiverMember:
    """A bare call in ``fun A.run()`` is ``this.go()`` on ``A``, ahead of any import."""

    _A = "class A {\n    fun go() = 1\n}\n"
    _B = "class B {\n    fun go() = 2\n}\n"
    _U = "import B\n\nfun A.run() = go()\n"

    def _targets(
        self,
        tmp_path: Path,
        files: dict[str, str],
        parents: dict[str, set[str]] | None = None,
    ) -> list[str]:
        parsed = _parse_all(tmp_path, {k: ("kotlin", v) for k, v in files.items()})
        graph = {k: set() for k in parsed} | {"U.kt": {"B.kt"}}
        resolver = CallResolver(
            parsed, graph, repo_path=str(tmp_path), heritage_parents=parents or {}
        )
        return [
            rc.callee_id for rc in resolver.resolve_file("U.kt", parsed["U.kt"].calls)
            if rc.caller_id == "U.kt::run"
        ]

    def test_the_extended_types_member_beats_an_imported_one(self, tmp_path: Path) -> None:
        files = {"A.kt": self._A, "B.kt": self._B, "U.kt": self._U}
        assert self._targets(tmp_path, files) == ["A.kt::A::go"]

    def test_a_receiver_without_the_member_keeps_the_import_edge(self, tmp_path: Path) -> None:
        files = {"A.kt": "class A\n", "B.kt": self._B, "U.kt": self._U}
        assert self._targets(tmp_path, files) == ["B.kt::B::go"]

    def test_an_ancestor_of_the_receiver_answers(self, tmp_path: Path) -> None:
        files = {
            "A.kt": "open class A {\n    fun go() = 1\n}\n",
            "C.kt": "class C : A()\n",
            "B.kt": self._B,
            "U.kt": "import B\n\nfun C.run() = go()\n",
        }
        parents = {"C.kt::C": {"A.kt::A"}}
        assert self._targets(tmp_path, files, parents) == ["A.kt::A::go"]

    def test_a_plain_function_still_binds_to_the_import(self, tmp_path: Path) -> None:
        files = {
            "A.kt": self._A,
            "B.kt": self._B,
            "U.kt": "import B\n\nfun run() = go()\n",
        }
        assert self._targets(tmp_path, files) == ["B.kt::B::go"]

    def test_a_call_inside_a_lambda_keeps_the_import_edge(self, tmp_path: Path) -> None:
        # A lambda may rebind ``this``, which a text scan cannot type, so the
        # receiver's member is not preferred there.
        files = {
            "A.kt": self._A,
            "B.kt": self._B,
            "U.kt": "import B\n\nfun A.run() = listOf(1).map { go() }\n",
        }
        assert self._targets(tmp_path, files) == ["B.kt::B::go"]

    def test_two_classes_sharing_the_receivers_name_give_no_edge(self, tmp_path: Path) -> None:
        # ``A`` names two repo classes, so neither is known to be the receiver.
        files = {
            "one/A.kt": self._A,
            "two/A.kt": self._A,
            "U.kt": "fun A.run() = go()\n",
        }
        assert self._targets(tmp_path, files) == []

    def test_a_top_level_extension_of_the_receiver_is_not_its_member(
        self, tmp_path: Path
    ) -> None:
        # ``fun A.go()`` is not a member of ``A``; the call keeps the import edge.
        files = {
            "A.kt": "class A\n",
            "E.kt": "fun A.go() = 3\n",
            "B.kt": self._B,
            "U.kt": self._U,
        }
        assert self._targets(tmp_path, files) == ["B.kt::B::go"]

    def test_a_member_extension_inside_the_receiver_is_not_its_member(
        self, tmp_path: Path
    ) -> None:
        # ``class A { fun B.go() }`` is indexed under ``A`` but needs a ``B`` as
        # ``this``, which ``fun A.run()`` does not have: the import edge stays.
        files = {
            "A.kt": "class A {\n    fun B.go() = 3\n}\n",
            "B.kt": self._B,
            "U.kt": self._U,
        }
        assert self._targets(tmp_path, files) == ["B.kt::B::go"]


class TestJavaStaticImport:
    def test_a_static_import_binds_the_member_of_the_named_type(self, tmp_path: Path) -> None:
        """``import static a.Ex.afterCommit`` means ``Ex.afterCommit``, not a nested type's one."""
        parsed = _parse_all(
            tmp_path,
            {
                "a/Ex.java": (
                    "java",
                    "package a;\npublic class Ex {\n"
                    "  public static void afterCommit(Runnable r) { r.run(); }\n"
                    "  private static class Sync {\n"
                    "    private void afterCommit(Runnable r) { }\n  }\n}\n",
                ),
                "b/User.java": (
                    "java",
                    "package b;\nimport static a.Ex.afterCommit;\npublic class User {\n"
                    "  void go(Runnable r) { afterCommit(r); }\n}\n",
                ),
            },
        )
        _link_imports(parsed, {"b/User.java": {"a.Ex.afterCommit": "a/Ex.java"}})
        callees = {
            callee
            for src, callee, _, _ in _edges(parsed, tmp_path, {"b/User.java": {"a/Ex.java"}})
            if src == "b/User.java::User::go"
        }
        assert callees == {"a/Ex.java::Ex::afterCommit"}

    def test_a_static_import_of_a_nested_type_member_binds_that_type(self, tmp_path: Path) -> None:
        """``import static a.Ex.Sync.flush`` names the nested type's member, not the outer one's."""
        parsed = _parse_all(
            tmp_path,
            {
                "a/Ex.java": (
                    "java",
                    "package a;\npublic class Ex {\n"
                    "  public static class Sync {\n"
                    "    public static void flush() { }\n  }\n"
                    "  public static void flush() { }\n}\n",
                ),
                "b/User.java": (
                    "java",
                    "package b;\nimport static a.Ex.Sync.flush;\npublic class User {\n"
                    "  void go() { flush(); }\n}\n",
                ),
            },
        )
        _link_imports(parsed, {"b/User.java": {"a.Ex.Sync.flush": "a/Ex.java"}})
        callees = {
            callee
            for src, callee, _, _ in _edges(parsed, tmp_path, {"b/User.java": {"a/Ex.java"}})
            if src == "b/User.java::User::go"
        }
        assert callees == {"a/Ex.java::Sync::flush"}

    def test_a_static_import_binds_a_method_the_named_type_inherits(self, tmp_path: Path) -> None:
        """``import static a.Ex.m`` binds ``Base.m`` when ``Ex`` inherits it, not a nested ``m``."""
        parsed = _parse_all(
            tmp_path,
            {
                "a/Base.java": (
                    "java",
                    "package a;\npublic class Base {\n  public static void m() { }\n}\n",
                ),
                "a/Ex.java": (
                    "java",
                    "package a;\npublic class Ex extends Base {\n"
                    "  public static class Inner {\n"
                    "    public static void m() { }\n  }\n}\n",
                ),
                "b/Use.java": (
                    "java",
                    "package b;\nimport static a.Ex.m;\npublic class Use {\n"
                    "  public void run() { m(); }\n}\n",
                ),
            },
        )
        _link_imports(parsed, {"b/Use.java": {"a.Ex.m": "a/Ex.java"}})
        resolver = CallResolver(
            parsed,
            {"b/Use.java": {"a/Ex.java"}},
            repo_path=str(tmp_path),
            heritage_parents={"a/Ex.java::Ex": {"a/Base.java::Base"}},
        )
        callees = {
            rc.callee_id for rc in resolver.resolve_file("b/Use.java", parsed["b/Use.java"].calls)
        }
        assert callees == {"a/Base.java::Base::m"}

    def test_a_static_import_never_binds_a_nested_types_member_the_type_lacks(
        self, tmp_path: Path
    ) -> None:
        """``Ex`` neither declares nor inherits ``m``, so ``Ex.Inner.m`` is not what it names."""
        parsed = _parse_all(
            tmp_path,
            {
                "a/Ex.java": (
                    "java",
                    "package a;\npublic class Ex {\n"
                    "  public static class Inner {\n"
                    "    public static void m() { }\n  }\n}\n",
                ),
                "b/Use.java": (
                    "java",
                    "package b;\nimport static a.Ex.m;\npublic class Use {\n"
                    "  public void run() { m(); }\n}\n",
                ),
            },
        )
        _link_imports(parsed, {"b/Use.java": {"a.Ex.m": "a/Ex.java"}})
        callees = {
            callee
            for src, callee, _, _ in _edges(parsed, tmp_path, {"b/Use.java": {"a/Ex.java"}})
            if src == "b/Use.java::Use::run"
        }
        assert callees == set()

    def test_a_static_import_binds_the_nearest_superclass_declaration(self, tmp_path: Path) -> None:
        """``Mid`` overrides ``Base.m``, so ``import static a.Ex.m`` is ``Mid.m``, not ambiguous."""
        parsed = _parse_all(
            tmp_path,
            {
                "a/Base.java": (
                    "java",
                    "package a;\npublic class Base {\n  public static void m() { }\n}\n",
                ),
                "a/Mid.java": (
                    "java",
                    "package a;\npublic class Mid extends Base {\n"
                    "  public static void m() { }\n}\n",
                ),
                "a/Ex.java": (
                    "java",
                    "package a;\npublic class Ex extends Mid {\n"
                    "  public static class Inner {\n"
                    "    public static void m() { }\n  }\n}\n",
                ),
                "b/Use.java": (
                    "java",
                    "package b;\nimport static a.Ex.m;\npublic class Use {\n"
                    "  public void run() { m(); }\n}\n",
                ),
            },
        )
        _link_imports(parsed, {"b/Use.java": {"a.Ex.m": "a/Ex.java"}})
        resolver = CallResolver(
            parsed,
            {"b/Use.java": {"a/Ex.java"}},
            repo_path=str(tmp_path),
            heritage_parents={
                "a/Ex.java::Ex": {"a/Mid.java::Mid"},
                "a/Mid.java::Mid": {"a/Base.java::Base"},
            },
        )
        callees = {
            rc.callee_id for rc in resolver.resolve_file("b/Use.java", parsed["b/Use.java"].calls)
        }
        assert callees == {"a/Mid.java::Mid::m"}

    def test_a_static_import_binds_a_method_a_grandparent_declares(self, tmp_path: Path) -> None:
        """``Ex`` extends ``Mid`` extends ``Base``; only ``Base`` declares ``m``."""
        parsed = _parse_all(
            tmp_path,
            {
                "a/Base.java": (
                    "java",
                    "package a;\npublic class Base {\n  public static void m() { }\n}\n",
                ),
                "a/Mid.java": ("java", "package a;\npublic class Mid extends Base { }\n"),
                "a/Ex.java": (
                    "java",
                    "package a;\npublic class Ex extends Mid {\n"
                    "  public static class Inner {\n"
                    "    public static void m() { }\n  }\n}\n",
                ),
                "b/Use.java": (
                    "java",
                    "package b;\nimport static a.Ex.m;\npublic class Use {\n"
                    "  public void run() { m(); }\n}\n",
                ),
            },
        )
        _link_imports(parsed, {"b/Use.java": {"a.Ex.m": "a/Ex.java"}})
        resolver = CallResolver(
            parsed,
            {"b/Use.java": {"a/Ex.java"}},
            repo_path=str(tmp_path),
            heritage_parents={
                "a/Ex.java::Ex": {"a/Mid.java::Mid"},
                "a/Mid.java::Mid": {"a/Base.java::Base"},
            },
        )
        callees = {
            rc.callee_id for rc in resolver.resolve_file("b/Use.java", parsed["b/Use.java"].calls)
        }
        assert callees == {"a/Base.java::Base::m"}

    def test_a_static_import_the_type_inherits_from_two_branches_binds_nothing(
        self, tmp_path: Path
    ) -> None:
        """Two unrelated ancestors declare ``m``: neither is the target, and ``Inner.m`` is not."""
        parsed = _parse_all(
            tmp_path,
            {
                "a/Left.java": (
                    "java",
                    "package a;\npublic interface Left {\n  static void m() { }\n}\n",
                ),
                "a/Right.java": (
                    "java",
                    "package a;\npublic interface Right {\n  static void m() { }\n}\n",
                ),
                "a/Ex.java": (
                    "java",
                    "package a;\npublic class Ex implements Left, Right {\n"
                    "  public static class Inner {\n"
                    "    public static void m() { }\n  }\n}\n",
                ),
                "b/Use.java": (
                    "java",
                    "package b;\nimport static a.Ex.m;\npublic class Use {\n"
                    "  public void run() { m(); }\n}\n",
                ),
            },
        )
        _link_imports(parsed, {"b/Use.java": {"a.Ex.m": "a/Ex.java"}})
        resolver = CallResolver(
            parsed,
            {"b/Use.java": {"a/Ex.java"}},
            repo_path=str(tmp_path),
            heritage_parents={"a/Ex.java::Ex": {"a/Left.java::Left", "a/Right.java::Right"}},
        )
        callees = {
            rc.callee_id for rc in resolver.resolve_file("b/Use.java", parsed["b/Use.java"].calls)
        }
        assert callees == set()


class TestPythonLocalShadowsModuleClass:
    """A Python local of a module-level class's name hides that class.

    Regression test for #4843: the binding scan only recorded lowercase
    names, so `C = make()` inside a function never shadowed `class C`.
    """

    _EDGE = ("m.py::f", "m.py::C", 0.95, "same_file")

    def _edges_for(self, tmp_path: Path, body: str) -> list[tuple[str, str, float, str]]:
        parsed = _parse_all(
            tmp_path,
            {"m.py": ("python", "class C:\n    pass\n\n" + body)},
        )
        return _edges(parsed, tmp_path)

    def test_plain_assignment_shadows_the_class(self, tmp_path: Path) -> None:
        assert self._EDGE not in self._edges_for(
            tmp_path, "def f():\n    C = make()\n    C()\n"
        )

    def test_for_target_shadows_the_class(self, tmp_path: Path) -> None:
        assert self._EDGE not in self._edges_for(
            tmp_path, "def f():\n    for C in xs:\n        C()\n"
        )

    def test_with_as_shadows_the_class(self, tmp_path: Path) -> None:
        assert self._EDGE not in self._edges_for(
            tmp_path, "def f():\n    with open('x') as C:\n        C()\n"
        )

    def test_parameter_shadows_the_class(self, tmp_path: Path) -> None:
        assert self._EDGE not in self._edges_for(tmp_path, "def f(C):\n    C()\n")

    def test_binding_in_another_function_does_not_shadow(
        self, tmp_path: Path
    ) -> None:
        assert self._EDGE in self._edges_for(
            tmp_path, "def g():\n    C = make()\n\ndef f():\n    C()\n"
        )

    def test_no_local_binding_keeps_the_edge(self, tmp_path: Path) -> None:
        assert self._EDGE in self._edges_for(tmp_path, "def f():\n    C()\n")


_PY_GO_RS = [
    (
        "python",
        "py",
        "def walk(n):\n    return 0\n\n\nclass C:\n    def walk(self, n):\n        return walk(n)\n",
        "C::walk",
        "walk",
    ),
    (
        "go",
        "go",
        "package m\n\nfunc walk(n int) int { return 0 }\n\ntype S struct{}\n\n"
        "func (s *S) walk(n int) int { return walk(n) }\n",
        "S::walk",
        "walk",
    ),
    (
        "rust",
        "rs",
        "fn walk(n: i32) -> i32 { 0 }\n\nstruct T;\n\n"
        "impl T {\n    fn walk(&self, n: i32) -> i32 { walk(n) }\n}\n",
        "T::walk",
        "walk",
    ),
]


class TestBareCallSkipsMembersPyGoRs:
    """A Python/Go/Rust bare ``foo()`` never names a class method either.

    Python needs ``self.``, Go needs a receiver, Rust needs ``Self::`` or
    ``self.``, so like JS/TS these languages consult the top-level table in
    Tier 1 instead of the flat last-wins table, where a same-named method
    declared after the top-level function would shadow it (or, as here,
    swallow the call into the caller itself).
    """

    @pytest.mark.parametrize(("lang", "ext", "content", "caller", "callee"), _PY_GO_RS)
    def test_a_bare_call_in_a_method_reaches_the_top_level_function(
        self, tmp_path: Path, lang: str, ext: str, content: str, caller: str, callee: str
    ) -> None:
        file = f"m.{ext}"
        parsed = _parse_all(tmp_path, {file: (lang, content)})
        assert (f"{file}::{caller}", f"{file}::{callee}", 0.95, "same_file") in _edges(
            parsed, tmp_path
        )

    def test_a_self_call_still_reaches_the_method(self, tmp_path: Path) -> None:
        parsed = _parse_all(
            tmp_path,
            {
                "m.py": (
                    "python",
                    "class C:\n"
                    "    def walk(self, n):\n"
                    "        return 1\n"
                    "    def run(self, n):\n"
                    "        return self.walk(n)\n",
                ),
            },
        )
        assert ("m.py::C::run", "m.py::C::walk", 0.95, "self_scope") in _edges(
            parsed, tmp_path
        )

    @pytest.mark.parametrize(("lang", "ext"), [("python", "py"), ("go", "go"), ("rust", "rs")])
    def test_a_method_calling_a_different_name_is_unchanged(
        self, tmp_path: Path, lang: str, ext: str
    ) -> None:
        bodies = {
            "python": (
                "def other(n):\n    return 0\n\n\nclass C:\n"
                "    def walk(self, n):\n        return other(n)\n",
                "m.py::C::walk",
                "m.py::other",
            ),
            "go": (
                "package m\n\nfunc other(n int) int { return 0 }\n\ntype S struct{}\n\n"
                "func (s *S) walk(n int) int { return other(n) }\n",
                "m.go::S::walk",
                "m.go::other",
            ),
            "rust": (
                "fn other(n: i32) -> i32 { 0 }\n\nstruct T;\n\n"
                "impl T {\n    fn walk(&self, n: i32) -> i32 { other(n) }\n}\n",
                "m.rs::T::walk",
                "m.rs::other",
            ),
        }
        content, caller, callee = bodies[lang]
        parsed = _parse_all(tmp_path, {f"m.{ext}": (lang, content)})
        assert (caller, callee, 0.95, "same_file") in _edges(parsed, tmp_path)


class _StubEngine:
    """Answers each called name from a fixed table, and records what it was asked."""

    def __init__(self, answers: dict[str, tuple[str, ...]]) -> None:
        self.answers = answers
        self.asked: list[str] = []

    def edges(self, file_path: str, call: CallSite) -> tuple[ResolvedCall, ...]:
        self.asked.append(call.target_name)
        assert call.caller_symbol_id is not None
        return tuple(
            ResolvedCall(call.caller_symbol_id, callee, 0.8, call.line, "same_file")
            for callee in self.answers.get(call.target_name, ())
        )


class TestLanguageEngine:
    """A language with an engine is answered by it alone; the shared steps still run."""

    @staticmethod
    def _with_requests(
        parsed: dict[str, ParsedFile], tmp_path: Path
    ) -> tuple[list[ResolvedCall], list[ExternalCallSite]]:
        """Resolve ``a.py`` with its ``requests`` import bound to the package."""
        for imp in parsed["a.py"].imports:
            imp.resolved_file = "external:requests"
            for binding in imp.bindings:
                binding.source_file = "external:requests"
        resolver = CallResolver(parsed, {"a.py": {"external:requests"}}, repo_path=str(tmp_path))
        external: list[ExternalCallSite] = []
        return resolver.resolve_file("a.py", parsed["a.py"].calls, external), external

    @staticmethod
    def _install(
        monkeypatch: pytest.MonkeyPatch, language: str, answers: dict[str, tuple[str, ...]]
    ) -> tuple[_StubEngine, list[str]]:
        engine = _StubEngine(answers)
        built: list[str] = []

        def build(_resolver: CallResolver) -> _StubEngine:
            built.append(language)
            return engine

        monkeypatch.setattr(CallResolver, "_stub_engine", build, raising=False)
        monkeypatch.setitem(
            _LANGUAGE_CALL_STRATEGIES,
            language,
            replace(
                _LANGUAGE_CALL_STRATEGIES.get(language, _LanguageCallStrategies()),
                engine="_stub_engine",
            ),
        )
        return engine, built

    def test_its_edges_win_and_it_is_built_once(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        source = "def helper():\n    pass\n\ndef other():\n    pass\n\ndef run():\n    helper()\n"
        parsed = _parse_all(tmp_path, {"a.py": ("python", source), "b.py": ("python", source)})
        assert ("a.py::run", "a.py::helper", 0.95, "same_file") in _edges(parsed, tmp_path)

        _engine, built = self._install(
            monkeypatch, "python", {"helper": ("a.py::other", "b.py::other")}
        )
        assert _edges(parsed, tmp_path) == [
            (f"{caller}::run", f"{callee}::other", 0.8, "same_file")
            for caller in ("a.py", "b.py")
            for callee in ("a.py", "b.py")
        ]
        assert built == ["python"]

    def test_a_module_level_call_reaches_it_with_the_module_as_caller(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        parsed = _parse_all(tmp_path, {"a.py": ("python", "def helper():\n    pass\n\nhelper()\n")})
        self._install(monkeypatch, "python", {"helper": ("a.py::helper",)})
        assert _edges(parsed, tmp_path) == [
            (module_symbol_id("a.py"), "a.py::helper", 0.8, "same_file")
        ]

    def test_an_empty_answer_goes_to_the_external_record_and_not_to_the_tiers(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        parsed = _parse_all(
            tmp_path,
            {
                "a.py": (
                    "python",
                    "import requests\n\n"
                    "def helper():\n    pass\n\n"
                    "def run():\n    helper()\n    requests.get('/x')\n",
                )
            },
        )
        engine, _built = self._install(monkeypatch, "python", {})
        edges, external = self._with_requests(parsed, tmp_path)
        assert edges == []
        assert engine.asked == ["helper", "get"]
        assert [site.line for site in external] == [8]

    def test_an_answered_call_is_no_external_call(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        parsed = _parse_all(
            tmp_path,
            {"a.py": ("python", "import requests\n\ndef run():\n    requests.get('/x')\n")},
        )
        self._install(monkeypatch, "python", {"get": ("a.py::run",)})
        edges, external = self._with_requests(parsed, tmp_path)
        assert [edge.callee_id for edge in edges] == ["a.py::run"]
        assert external == []

    def test_what_the_call_syntax_says_is_stamped_on_its_edges(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        parsed = _parse_all(
            tmp_path, {"a.py": ("python", "def helper():\n    pass\n\ndef run():\n    helper()\n")}
        )
        self._install(monkeypatch, "python", {"helper": ("a.py::helper",)})
        call = replace(
            parsed["a.py"].calls[0],
            edge_type="references",
            spawned=True,
            supplied_props=frozenset({"title"}),
        )
        resolver = CallResolver(parsed, {"a.py": set()}, repo_path=str(tmp_path))
        [edge] = resolver.resolve_file("a.py", [call])
        assert (edge.edge_type, edge.spawned, edge.supplied_props) == (
            "references",
            True,
            frozenset({"title"}),
        )

    def test_an_edge_fans_out_to_the_build_variants_of_its_callee(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        parsed = _parse_all(
            tmp_path,
            {
                "a.rs": (
                    "rust",
                    "#[cfg(unix)]\nfn open() {}\n\n#[cfg(windows)]\nfn open() {}\n\n"
                    "fn run() {\n    open();\n}\n",
                )
            },
        )
        tiered = {callee for _caller, callee, _conf, _origin in _edges(parsed, tmp_path)}
        assert len(tiered) == 2
        self._install(monkeypatch, "rust", {"open": (sorted(tiered)[0],)})
        assert {callee for _caller, callee, _conf, _origin in _edges(parsed, tmp_path)} == tiered

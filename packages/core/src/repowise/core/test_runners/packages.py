"""The command that runs one test's package from the repository root.

Each language whose runner works per package (Go modules, Cargo crates, Maven
and Gradle modules, Ruby gems, .NET test projects, npm packages) maps a test
to ``(run, arg)``: the command that runs its package, and the argument narrowing
it to the test, or None to run the whole package. The package comes from the
checkout's package roots (:func:`repowise.core.ingestion.package_roots.scan_package_manifests`).
"""

from __future__ import annotations

import posixpath
import re
from collections.abc import Callable, Hashable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from functools import cached_property
from pathlib import Path
from typing import Any

from repowise.core.config_text import load_json

from ..dotnet_test_projects import TEST_PACKAGES as _TEST_PACKAGES
from ..ingestion.external_systems.maven_model import load_maven_reactor
from ..ingestion.package_roots import module_for, owning_package
from ..ingestion.resolvers.dotnet.msbuild import MSBuildProject, parse_csproj
from ..ingestion.resolvers.jvm_gradle import parse_settings
from ..ingestion.workspace_members import (
    declared_workspace_members,
    manifest_package_name,
    read_toml,
)
from ..pytest_roots import PYTEST_CONFIG_SECTIONS, pytest_options
from . import LANGUAGE_SUFFIXES

#: Each test (an id, or the file a capped list collapses to) of a language in
#: :data:`_RUNNERS`, mapped to ``[run, arg]``: the command that runs its package
#: from the repository root, and the argument narrowing it to the test's target,
#: or None to run the whole package. Args of one run are joined with spaces,
#: except ``--flag=value`` args, whose values merge into one ``--flag "a|b"``
#: for a runner that keeps only its last such flag. A test the map does not hold
#: gets no command. Python selector entries from :func:`runs_for_tests` always
#: have a file-keyed sibling whose argument selects the whole file.
TestRuns = Mapping[str, Sequence[str | None]]

#: One test's ``(run, arg)``.
Run = tuple[str, str | None]

_SOLUTIONS = (".sln", ".slnx")


def file_of_test(test: str) -> str:
    """The file of a ``file::name`` test id; a file is its own."""
    return test.split("::", 1)[0]


def is_js_test(test: str) -> bool:
    """Whether *test* is in a JavaScript or TypeScript file."""
    return file_of_test(test).lower().endswith(LANGUAGE_SUFFIXES["javascript"])


def quote_arg(path: str) -> str:
    """*path* as one shell argument."""
    # A path with ``$``, a backtick or ``"`` expands or breaks inside double
    # quotes, so single-quote it; a space alone keeps the double quotes that
    # sh, PowerShell and cmd all understand. Ceiling: a path that also holds
    # ``'`` is left as is; upgrade by quoting per shell once a plan names its
    # shell.
    if re.search(r'["$`]', path):
        return f"'{path}'" if "'" not in path else path
    return f'"{path}"' if re.search(r"\s", path) else path


def relative_to(path: str, owner: str) -> str:
    """*path* relative to its owning package directory *owner* (``""`` is the root)."""
    return path[len(owner) + 1 :] if owner else path


@dataclass
class _Checkout:
    """One repository's package manifests, each extra file read at most once."""

    root: Path
    manifests: Mapping[str, frozenset[str]]
    _memo: dict[tuple[Hashable, ...], Any] = field(default_factory=dict)

    def memo(self, read: Callable[[Path], Any], path: Path) -> Any:
        """*read* of *path*, once per checkout: every test of a package asks again."""
        key = (read, path)
        if key not in self._memo:
            self._memo[key] = read(path)
        return self._memo[key]

    def has(self, directory: str, name: str) -> bool:
        return self.memo(Path.is_file, self.root / directory / name)

    def owner(
        self, path: str, name: str, accepts: Callable[[str], bool] | None = None
    ) -> str | None:
        # The scan leaves the root manifest out, so the default checks the disk.
        return owning_package(
            path, self.manifests, name, accepts or (lambda directory: self.has(directory, name))
        )

    def pytest_owner(self, path: str) -> str | None:
        """The nearest package above *path* that configures pytest, asked once per directory."""
        key = ("pytest_owner", path.replace("\\", "/").rpartition("/")[0])
        if key not in self._memo:

            def configured(directory: str) -> bool:
                return self.memo(_declares_pytest, self.root / directory)

            owners = [
                self.owner(path, manifest, configured)
                for manifest in ("pyproject.toml", "setup.cfg", "pytest.ini", "tox.ini")
            ]
            # A root command remains the safe fallback for repositories without a
            # package-local pytest configuration.
            self._memo[key] = max((o for o in owners if o is not None), key=len, default=None)
        return self._memo[key]

    @cached_property
    def dotnet(self) -> _DotnetLayout:
        return _dotnet_layout(self.root, self.manifests)

    @cached_property
    def cargo_members(self) -> set[str]:
        return declared_workspace_members(self.root).get("Cargo.toml", set())

    @cached_property
    def maven_reactor(self) -> frozenset[str]:
        """Module directories the root POM reaches through ``<modules>``."""
        poms = [self.root / "pom.xml"] + [
            self.root / directory / "pom.xml"
            for directory, names in self.manifests.items()
            if "pom.xml" in names
        ]
        reactor = load_maven_reactor(self.root, poms).declared_manifests
        return frozenset(posixpath.dirname(manifest) for manifest in reactor)

    @cached_property
    def gradle_projects(self) -> dict[str, str]:
        """Each project directory the root settings file includes, to its project path."""
        for name in ("settings.gradle.kts", "settings.gradle"):
            if self.has("", name):
                modules, overrides = parse_settings(self.root / name)
                projects: dict[str, str] = {}
                for module in modules:
                    directory = overrides.get(module) or module.replace(":", "/")
                    projects[posixpath.normpath(directory)] = f":{module}"
                return projects
        return {}


def _declares_test(manifest: Path) -> bool:
    try:
        scripts = load_json(manifest.read_text(encoding="utf-8"), manifest).get("scripts")
    except (OSError, ValueError, AttributeError):
        return False
    script = scripts.get("test") if isinstance(scripts, dict) else None
    # npm init's placeholder exits 1 without running anything.
    return isinstance(script, str) and bool(script) and "no test specified" not in script


def npm_run(owner: str) -> str:
    """``npm test`` in package directory *owner*, from the repository root."""
    return f"npm --prefix {quote_arg(owner)} test --" if owner else "npm test --"


def npm_test_run(path: str, owner: str) -> Run:
    """The run of JS/TS test file *path* through the package in *owner*."""
    return npm_run(owner), quote_arg(relative_to(path, owner))


def _js_run(repo: _Checkout, test: str) -> Run | None:
    """``npm test`` from the nearest package whose package.json declares a
    test script, on the test file's path relative to that package."""
    path = file_of_test(test)
    owner = repo.owner(
        path, "package.json", lambda d: repo.memo(_declares_test, repo.root / d / "package.json")
    )
    return None if owner is None else npm_test_run(path, owner)


def _declares_pytest(folder: Path) -> bool:
    """Whether *folder* configures pytest rather than merely packaging Python."""
    for filename, _ in PYTEST_CONFIG_SECTIONS:
        try:
            text = (folder / filename).read_text(encoding="utf-8")
        except (OSError, UnicodeError):
            continue
        if pytest_options(filename, text) is not None:
            return True
    return False


def _python_run(repo: _Checkout, test: str) -> Run | None:
    """Run a Python test from its nearest pytest-configured package."""
    owner = repo.pytest_owner(file_of_test(test))
    if owner is None:
        return None
    return (f"cd {quote_arg(owner)} && pytest" if owner else "pytest", quote_arg(relative_to(test, owner)))


def js_root_runs(tests: Iterable[str]) -> dict[str, list[str | None]]:
    """Each JS/TS test in *tests* run from the repository root: the guess when
    no checkout is there to read its package from."""
    files = {file_of_test(t) for t in tests if is_js_test(t)}
    return {path: list(npm_test_run(path, "")) for path in files}


#: MSBuild files every project below their directory imports.
_SHARED_BUILD_FILES = ("Directory.Build.props", "Directory.Build.targets")
#: The .NET test project naming convention (``Shop.Tests``, ``Shop.UnitTests``,
#: ``Shop.Test``, ``Shop.Specs``).
_TEST_PROJECT_NAME = re.compile(r"(Tests|\.Test|\.Specs)$", re.IGNORECASE)


def _declares_tests(is_test_project: bool | None, packages: Iterable[str]) -> bool:
    if is_test_project is False:
        return False
    return bool(is_test_project) or not _TEST_PACKAGES.isdisjoint(p.lower() for p in packages)


def _shared_declares_tests(root: Path, directory: str, seen: dict[str, bool]) -> bool:
    """Whether a ``Directory.Build`` file in *directory* declares tests outside
    any ``Condition``, each directory read once per call (*seen*)."""
    if directory not in seen:
        parsed = [
            parse_csproj(root / directory / name)
            for name in _SHARED_BUILD_FILES
            if (root / directory / name).is_file()
        ]
        seen[directory] = any(
            _declares_tests(p.is_test_project, p.unconditional_package_references)
            for p in parsed
            if p is not None
        )
    return seen[directory]


def _declared_test_project(
    root: Path, project: str, parsed: MSBuildProject, seen: dict[str, bool]
) -> bool:
    """Whether *project* (*parsed*) says it runs tests, itself or through a
    shared build file on its path from the repository root."""
    if parsed.is_test_project is False:
        return False
    # A project's own conditioned test package (per-TFM groups) still means it
    # runs tests for some target; only shared build files need the unconditional set.
    if _declares_tests(parsed.is_test_project, parsed.package_references):
        return True
    parts = project.split("/")[:-1]
    return any(
        _shared_declares_tests(root, "/".join(parts[:i]), seen) for i in range(len(parts) + 1)
    )


def _project_graph(root: Path, projects: list[str]) -> tuple[dict[str, set[str]], set[str]]:
    """Over *projects* (repo-relative ``.csproj`` paths): each referenced one
    mapped to the projects whose ``ProjectReference`` names it, and the
    projects that declare tests (:func:`_declared_test_project`).
    Ceiling: one parse per project and shared build file, per call."""
    by_path = {(root / project).resolve(): project for project in projects}
    referrers: dict[str, set[str]] = {}
    declared: set[str] = set()
    seen: dict[str, bool] = {}
    for project in projects:
        parsed = parse_csproj(root / project)
        if parsed is None:
            continue
        if _declared_test_project(root, project, parsed, seen):
            declared.add(project)
        for target in parsed.project_references:
            if target in by_path:
                referrers.setdefault(by_path[target], set()).add(project)
    return referrers, declared


def _root_files(root: Path) -> tuple[list[str], str | None]:
    """The ``.csproj`` files at the repository root, which the package scan
    leaves out, and its solution: the only one, or the one named after the
    checkout; None when there is none or the choice is a guess."""
    try:
        names = sorted(p.name for p in root.iterdir())
    except OSError:
        return [], None
    projects = [name for name in names if name.lower().endswith(".csproj")]
    solutions = [name for name in names if Path(name).suffix.lower() in _SOLUTIONS]
    if len(solutions) > 1:
        solutions = [name for name in solutions if Path(name).stem.lower() == root.name.lower()]
    return projects, solutions[0] if len(solutions) == 1 else None


def _test_project(path: str, layout: _DotnetLayout) -> str | None:
    """The test project that runs C# file *path*: the one project in its
    directory (the root's when no deeper one holds it) when it declares tests
    or is named as a test project, else the only project declaring tests that
    references it (*path* is in a test helper library); None otherwise. An app
    or library with neither signal runs no tests."""
    by_dir = layout.by_dir
    owner = module_for(path, by_dir.keys())
    projects = by_dir.get(owner, []) if owner in by_dir else by_dir.get("", [])
    if len(projects) != 1:
        return None
    if projects[0] in layout.test_projects or _TEST_PROJECT_NAME.search(Path(projects[0]).stem):
        return projects[0]
    users = [u for u in layout.referrers.get(projects[0], ()) if u in layout.test_projects]
    return users[0] if len(users) == 1 else None


@dataclass(frozen=True)
class _DotnetLayout:
    """A checkout's C# projects (``by_dir``: directory to ``.csproj`` paths,
    ``""`` for the root), who references whom, the test projects, and the
    root solution."""

    by_dir: dict[str, list[str]]
    referrers: dict[str, set[str]]
    test_projects: set[str]
    solution: str | None


def _dotnet_layout(root: Path, manifests: Mapping[str, frozenset[str]]) -> _DotnetLayout:
    """The layout from the ``.csproj`` names *manifests* (the package scan)
    records, plus the root's own files, which the scan leaves out."""
    root_projects, solution = _root_files(root)
    by_dir: dict[str, list[str]] = {"": root_projects} if root_projects else {}
    for directory, names in manifests.items():
        for name in sorted(names):
            if name.lower().endswith(".csproj"):
                by_dir.setdefault(directory, []).append(f"{directory}/{name}")
    referrers, test_projects = _project_graph(root, [p for ps in by_dir.values() for p in ps])
    return _DotnetLayout(by_dir, referrers, test_projects, solution)


def _go_run(repo: _Checkout, test: str) -> Run | None:
    """``go test`` on the test's package directory, inside the module owning it."""
    path = file_of_test(test)
    module = repo.owner(path, "go.mod")
    if module is None:
        return None
    package = posixpath.dirname(relative_to(path, module))
    run = f"go -C {quote_arg(module)} test" if module else "go test"
    return run, quote_arg(f"./{package}" if package else ".")


def _declared_target(data: Mapping[str, Any], rel: str) -> str | None:
    """The ``[[test]]`` target of the crate's manifest *data* whose root is *rel*."""
    declared = data.get("test")
    for target in declared if isinstance(declared, list) else ():
        name = target.get("name") if isinstance(target, dict) else None
        if not isinstance(name, str):
            continue
        if posixpath.normpath(target.get("path") or f"tests/{name}.rs") == rel:
            return name
    return None


def _discovered_target(rel: str) -> str | None:
    """The target Cargo makes of ``tests/<name>.rs`` or ``tests/<name>/main.rs``."""
    parts = rel.split("/")
    if len(parts) == 2 and parts[0] == "tests" and parts[1].endswith(".rs"):
        return parts[1][:-3]
    return parts[1] if len(parts) == 3 and parts[0] == "tests" and parts[2] == "main.rs" else None


def _rust_test_target(data: Mapping[str, Any], rel: str) -> str | None:
    """The integration-test target whose root is *rel* (relative to its crate)."""
    package = data.get("package")
    autotests = not (isinstance(package, dict) and package.get("autotests") is False)
    return _declared_target(data, rel) or (_discovered_target(rel) if autotests else None)


def _rust_run(repo: _Checkout, test: str) -> Run | None:
    """``cargo test`` on the crate owning the test; a virtual workspace root is no crate."""
    path = file_of_test(test)

    def name(directory: str) -> str | None:
        return repo.memo(manifest_package_name, repo.root / directory / "Cargo.toml")

    crate = repo.owner(path, "Cargo.toml", lambda directory: name(directory) is not None)
    if crate is None:
        return None
    data = repo.memo(read_toml, repo.root / crate / "Cargo.toml")
    if not crate or crate in repo.cargo_members:
        run = f"cargo test -p {name(crate)}"
    elif "workspace" in data or "workspace" not in repo.memo(read_toml, repo.root / "Cargo.toml"):
        # ``-p`` finds only crates of the workspace at the root; any other needs its manifest.
        run = f"cargo test --manifest-path {quote_arg(crate + '/Cargo.toml')}"
    else:
        # Cargo refuses a crate inside a workspace that does not list it (or excludes it).
        return None
    target = _rust_test_target(data, relative_to(path, crate))
    return run, f"--test {target}" if target else None


def _maven_run(repo: _Checkout, module: str) -> Run:
    # Ceiling: ``./mvnw`` is the sh spelling; cmd runs ``mvnw.cmd``, like ``&&`` in _ruby_run.
    mvn = "./mvnw" if repo.has("", "mvnw") else "mvn"
    if not module:
        return f"{mvn} test", None
    if module in repo.maven_reactor:
        # ``-am`` builds the modules it depends on; bare ``-pl`` would look for
        # them in the local repository and fail on a fresh checkout.
        return f"{mvn} -pl {quote_arg(module)} -am test", None
    return f"{mvn} -f {quote_arg(module + '/pom.xml')} test", None


def _gradle_run(repo: _Checkout, module: str) -> Run | None:
    gradle = "./gradlew" if repo.has("", "gradlew") else "gradle"
    if not module:
        return f"{gradle} test", None
    project = repo.gradle_projects.get(module)
    return (f"{gradle} {project}:test", None) if project else None


_GRADLE_SCRIPTS = ("build.gradle.kts", "build.gradle")


def _jvm_run(repo: _Checkout, test: str) -> Run | None:
    """Maven or Gradle on the deepest module owning the test."""
    path = file_of_test(test)
    maven = repo.owner(path, "pom.xml")
    gradle = max(
        (owner for name in _GRADLE_SCRIPTS if (owner := repo.owner(path, name)) is not None),
        key=len,
        default=None,
    )
    # Both own the same directory when a repo ships both builds; Maven then runs.
    if maven is not None and (gradle is None or len(maven) >= len(gradle)):
        return _maven_run(repo, maven)
    return _gradle_run(repo, gradle) if gradle is not None else None


_RAKE_TEST = re.compile(r"""TestTask|\btask\s*\(?\s*:?['"]?test\b""")
_RSPEC = re.compile(r"""\brspec\b""")


def _declares_rake_test(rakefile: Path) -> bool:
    try:
        return bool(_RAKE_TEST.search(rakefile.read_text(encoding="utf-8", errors="ignore")))
    except OSError:
        return False


def _uses_rspec(directory: Path) -> bool:
    """Whether the gem in *directory* runs RSpec: a ``.rspec`` file, or rspec
    named in its Gemfile or gemspec."""
    if (directory / ".rspec").is_file():
        return True
    for manifest in [directory / "Gemfile", *directory.glob("*.gemspec")]:
        try:
            if _RSPEC.search(manifest.read_text(encoding="utf-8", errors="ignore")):
                return True
        except OSError:
            continue
    return False


def _ruby_run(repo: _Checkout, test: str) -> Run | None:
    """RSpec for a spec file of a gem that uses RSpec, else the Rakefile's test task."""
    path = file_of_test(test)
    owner = repo.owner(path, "Gemfile")
    if owner is None:
        return None
    rel = relative_to(path, owner)
    # Ceiling: ``&&`` fails in Windows PowerShell 5.1, as quoting does in quote_arg.
    cd = f"cd {quote_arg(owner)} && " if owner else ""
    if rel.startswith("spec/") and repo.memo(_uses_rspec, repo.root / owner):
        # A spec helper is no example file, so the whole suite runs.
        return f"{cd}bundle exec rspec", quote_arg(rel) if rel.endswith("_spec.rb") else None
    if repo.memo(_declares_rake_test, repo.root / owner / "Rakefile"):
        return f"{cd}bundle exec rake test", None
    return None


def _dotnet_filter(test: str) -> str | None:
    """``Class.Method`` for a ``file::...::Class::Method`` id: a substring of
    the test's fully qualified name, so a namespace or an outer class in front
    still matches. None for a file, or a name the filter syntax would misread."""
    name = ".".join(test.split("::")[1:][-2:])
    return name if re.fullmatch(r"\w+(\.\w+)?", name) else None


def _dotnet_run(repo: _Checkout, test: str) -> Run | None:
    """``dotnet test`` on the test project holding the test (else the root
    solution), filtered to the named test. Coverage collection is off: a
    coverage gate (coverlet's threshold) fails any filtered run."""
    project = _test_project(file_of_test(test), repo.dotnet) or repo.dotnet.solution
    if project is None:
        return None
    name = _dotnet_filter(test)
    return f"dotnet test {quote_arg(project)} -p:CollectCoverage=false", (
        f"--filter={name}" if name else None
    )


#: Test-file suffixes and the function naming the run, per language whose
#: runner works per package. A runner gets the whole test id, ``::`` name
#: included, so one that can select a single test can narrow to it.
_RUNNERS: tuple[tuple[tuple[str, ...], Callable[[_Checkout, str], Run | None]], ...] = (
    (LANGUAGE_SUFFIXES["python"], _python_run),
    (LANGUAGE_SUFFIXES["go"], _go_run),
    (LANGUAGE_SUFFIXES["rust"], _rust_run),
    (LANGUAGE_SUFFIXES["jvm"], _jvm_run),
    (LANGUAGE_SUFFIXES["ruby"], _ruby_run),
    (LANGUAGE_SUFFIXES["dotnet"], _dotnet_run),
    (LANGUAGE_SUFFIXES["javascript"], _js_run),
)


def runs_for_tests(
    root: Path, manifests: Mapping[str, frozenset[str]], tests: Iterable[str]
) -> dict[str, list[str | None]]:
    """The run (:data:`TestRuns`) of each test in *tests* whose language is in
    :data:`_RUNNERS`, from the package roots in *manifests*. A test whose runner
    or manifest the repository lacks is left out. Python selectors also keep
    their file-wide run for capped lists. Blocking file reads.
    """
    repo = _Checkout(root, manifests)
    runs: dict[str, list[str | None]] = {}
    for test in sorted(set(tests)):
        lowered = file_of_test(test).lower()
        runner = next((run for suffixes, run in _RUNNERS if lowered.endswith(suffixes)), None)
        if runner is not None and (found := runner(repo, test)) is not None:
            runs[test] = list(found)
            # Capped commands and call-graph plans widen selectors to their
            # files. Keep that target too, without discarding the exact run.
            if runner is _python_run and test != file_of_test(test):
                whole = _python_run(repo, file_of_test(test))
                if whole is not None:
                    runs[file_of_test(test)] = list(whole)
    return runs


__all__ = [
    "Run",
    "TestRuns",
    "file_of_test",
    "is_js_test",
    "js_root_runs",
    "npm_run",
    "npm_test_run",
    "quote_arg",
    "relative_to",
    "runs_for_tests",
]

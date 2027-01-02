"""Which project of a repository ships a package, read from its build files.

Two readers share this: the dead-code pass, which keeps an unused export of a
published package below the review floor, and the per-symbol ``public_api``
flag (:mod:`repowise.core.analysis.public_api`), which marks the .NET surface
on the graph from the same reader, so the two cannot disagree about what ships.

Only a build that declares the package counts, never a guess from layout. The
evidence is read per language from :data:`PUBLISHED_ROOTS`, each entry
returning ``{project dir: package name, or None when that project publishes
nothing}``. A file belongs to its innermost project, and only that project's
own build decides: a sample or test project nested in a packaged library's
folder is not part of the package. A reader may also map a directory or file
the ecosystem marks private (Go ``internal/``, a Python ``_module``) to None.

What counts as published, per ecosystem:

- .NET: a project that opts into packing (``IsPackable``, ``PackageId``,
  ``GeneratePackageOnBuild``, an item with ``Pack="true"``), or keeps a public-API baseline
  (``PublicAPI.Shipped.txt``). A library project ships too when the
  ``Directory.Build.props`` it inherits sets ``IsPackable`` true, when a CI
  workflow or build script runs ``dotnet pack`` on it (by name or as a member
  of the solution it names), when a Nuke or Cake build packs it, or when a
  ``.nuspec`` names its package or assembly. Such a project is left out when
  it opts out (``IsPackable`` false, also from ``Directory.Build.targets``), is
  a test project, an executable or web app, a .NET tool or template pack, or
  code that is not production.
- Go: a module whose root package is importable, or that has no ``main``
  package at all; its non-``main`` packages outside ``internal/``.
- Rust: a crate with a library target (``[lib]`` or ``src/lib.rs``) and no
  ``publish = false``.
- Java/Kotlin: a Maven module whose pom, or an enclosing pom, deploys
  (``distributionManagement``, a release-signing or central-publishing plugin,
  an OSS release parent), or that the workspace file lists, for the workspace's
  code contracts alone (the dead-code pass does not read that file); a Gradle
  module that applies a publishing plugin, itself or through a convention plugin
  of the build (``buildSrc``, ``build-logic``) that applies one. When the
  repository releases its Gradle build (CI runs a publishing task, or its build
  logic signs or names a release plugin), every production project of the root
  build that is no app publishes, as the release may be set up by a plugin from
  elsewhere. A Maven build CI runs ``deploy`` or ``release:perform`` on deploys
  as a whole.
  A war, a Spring Boot or an ``application`` module is an app. One that deploys
  its jar all the same is told apart by :data:`PUBLISHED_APPS`. A Maven module
  whose poms skip ``maven-deploy-plugin`` does not count unless the workspace
  file lists it, or they hold what can undo the skip: an ``<execution>``, a
  ``combine`` attribute, a profile, nexus-staging or central-publishing, but no
  other upload plugin. A plugin is matched by ``artifactId`` alone.
  ``maven.deploy.skip`` true in its own pom is undone by the list only. Not
  seen: what ``.mvn/maven.config`` or a parent pom outside the repository sets
  or undoes, and a skip named only in a parent that is no module.
- Python: a ``pyproject.toml`` with a ``[project]`` name and a
  ``[build-system]``, not marked unpackaged or private, and not a Django site.
- TypeScript/JavaScript: a ``package.json`` that is not ``private`` and
  declares a library surface (``exports``, ``module``, ``types``, ``typings``),
  or a ``main`` together with what it uploads (``files``, ``publishConfig``).
- C/C++: a ``CMakeLists.txt`` declaring a library that an ``install(TARGETS)``
  in the repository installs. Every function with external linkage there is
  exported to the library's users, so none is dead for want of a caller here.
"""

from __future__ import annotations

import posixpath
import re
import shlex
import tomllib
from collections import ChainMap
from collections.abc import Callable, Collection, Iterator, Mapping
from dataclasses import dataclass, replace
from functools import cached_property
from itertools import pairwise
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any

from repowise.core.config_text import load_json, load_toml
from repowise.core.fsutils import repo_relative

if TYPE_CHECKING:
    from repowise.core.ingestion.external_systems.maven_model import MavenReactor

#: The public-API analyzer's baseline file, beside the project or in a folder
#: of its own (``.PublicAPI/``).
API_BASELINE = "PublicAPI.Shipped.txt"


@dataclass(frozen=True)
class BuildFacts:
    """What the per-language readers may consult; a new language adds a field."""

    repo_root: Path | None
    dotnet_index: Any | None = None

    @cached_property
    def tree(self) -> Mapping[str, frozenset[str]]:
        """``{repo-relative dir: its file names}``, from one pruned walk."""
        # Deferred: the ingestion package imports analysis modules at load time.
        from repowise.core.fs_walk import walk_repo
        from repowise.core.ingestion.traverser import is_output_dir

        if self.repo_root is None:
            return {}
        root = Path(self.repo_root)
        out: dict[str, frozenset[str]] = {}
        for dirpath, _dirs, filenames in walk_repo(root, prune=is_output_dir):
            rel = repo_relative(dirpath, root)
            if rel is not None:
                out["" if rel == "." else rel] = frozenset(filenames)
        return out

    @cached_property
    def maven_reactor(self) -> MavenReactor:
        """The Maven model of every ``pom.xml`` in the tree."""
        from repowise.core.ingestion.external_systems.maven_model import load_maven_reactor

        root = Path(self.repo_root or ".")
        return load_maven_reactor(root, [root / d / "pom.xml" for d in _dirs_with(self, "pom.xml")])

    @cached_property
    def jvm_builds(self) -> tuple[dict[str, _Build], dict[str, _Build]]:
        """Every Gradle and every Maven module dir, read once."""
        return _jvm_builds(self)

    def read(self, rel_dir: str, name: str, limit: int = -1) -> str | None:
        """The text of *name* in *rel_dir* (its first *limit* chars), or None when unreadable."""
        if self.repo_root is None:
            return None
        try:
            with open(
                Path(self.repo_root) / rel_dir / name, encoding="utf-8", errors="replace"
            ) as f:
                return f.read(limit)
        except OSError:
            return None


def _relative(path: Path, root: Path) -> str | None:
    rel = repo_relative(path, root, resolve=True)
    if rel is None:
        return None
    return "" if rel == "." else rel


def keeps_api_baseline(project_dir: Path) -> bool:
    try:
        folders = [project_dir, *(p for p in project_dir.iterdir() if p.is_dir())]
        return any((folder / API_BASELINE).is_file() for folder in folders)
    except OSError:
        return False


def dotnet_published(facts: BuildFacts) -> dict[str, str | None]:
    """Every .NET project dir, mapped to the package it ships or None."""
    index = facts.dotnet_index
    if index is None:
        return {}
    root = Path(index.repo_path)
    packed = _packed_projects(facts, index, root)
    shared: dict[Path, Any] = {}
    out: dict[str, str | None] = {}
    for project in index.projects.values():
        rel = _relative(project.project_dir, root)
        if rel is None:
            continue
        name = project.published_id
        if name is None and _ships(project, rel, root, packed, shared):
            name = project.assembly_name or project.path.stem
        out[rel] = name
    return out


def _ships(project: Any, rel: str, root: Path, packed: frozenset[Path], shared: dict) -> bool:
    """Whether *project*, silent about packing itself, ships a package all the same.

    It keeps a public-API baseline, or it is packed (by a build, a ``.nuspec``,
    or the ``IsPackable`` its ``Directory.Build.props`` sets) and is a library.
    """
    if keeps_api_baseline(project.project_dir):
        return True
    props = _shared_build_file(project, root, shared, _BUILD_PROPS)
    properties = {**(props.properties if props is not None else {}), **project.properties}
    opted_in = any(
        properties.get(key, "").lower() == "true"
        for key in ("ispackable", "generatepackageonbuild")
    )
    if not opted_in and project.path.resolve() not in packed:
        return False
    return _packed_library(project, rel, root, shared)


#: Where a repository's release is built: CI workflows, root build scripts and
#: the scripts and pipelines in a build folder.
_CI_DIR = ".github/workflows"
#: CircleCI's pipelines and GitHub's composite actions, which a workflow runs.
_CI_STEPS = re.compile(r"^(?:\.circleci/[^/]+|\.github/actions/(?:.+/)?action)\.ya?ml$")
_ROOT_BUILD_FILES = re.compile(
    r"^(?:azure-pipelines[\w.-]*\.ya?ml|\.gitlab-ci\.yml|\.travis\.yml|jenkinsfile|appveyor\.yml"
    r"|build[\w.-]*\.(?:ps1|sh|cake|cmd|bat))$",
    re.IGNORECASE,
)
#: Folders a build keeps its pipelines, scripts and build project in, read two levels deep.
_BUILD_DIRS = ("build", "eng", "ci", ".azure", ".pipelines")
_SCRIPT_SUFFIXES = frozenset({".yml", ".yaml", ".ps1", ".sh", ".cmd", ".bat", ".cake"})
#: ``dotnet pack``, or a ``dotnet build`` that generates packages on the way.
_DOTNET_PACK = re.compile(
    r"\bdotnet\s+(?:pack\b|build\b(?=[^#\n]*\bGeneratePackageOnBuild=true))(.*)", re.IGNORECASE
)
#: A pipeline key that holds a command.
_COMMAND_KEY = re.compile(
    r"(?<![\w-])(?:run|script|command|bash|pwsh|powershell|filePath|scriptPath"
    r"|(?:before|after)_(?:script|success|deploy|install)|install):"
)
#: What may stand before the script a command runs: a shell, a wrapper or a keyword.
_RUNS_A_SCRIPT = frozenset(
    ["if", "then", "do", "sudo", "exec", "env", "source", ".", "call", "bash", "sh", "pwsh", "powershell", "cmd", "-"]
)
_RUN_SCRIPT_SUFFIXES = (".sh", ".bash", ".ps1", ".cmd", ".bat")
#: A variable before a script's path (``$GITHUB_ACTION_PATH/publish.sh``): the path is read after it.
_LEADING_VARIABLE = re.compile(r"(?:\$\{\{.*?\}\}|\$\{\w+\}|\$\([^()]*\)|\$(?:env:)?\w+|%\w+%)[\"']?[/\\]")
#: A quoted string a shell runs: a Jenkins step, ``bash -c`` or a pipeline's value.
_SHELL_STRING = re.compile(
    r"(?:\b(?:sh|bat|powershell|pwsh)\s*\(?\s*(?:script\s*:\s*)?|\s-c\s+"
    r"|\b(?:run|command|script)\s*:\s*|^\s*-\s+)([\"'])(.*?)\1"
)
#: A command kept in a variable for a later step of a GitHub workflow.
_KEPT_COMMAND = re.compile(
    r"\becho\s+([\"'])(\w+)=(.*?)\1\s*>>\s*[\"']?\$\{?(?:env:)?GITHUB_ENV\b"
)
#: A line that only talks about a command: a comment, one that prints it, or the
#: title of a workflow step (``- name: dotnet pack``) or of a Jenkins stage.
_NOT_RUN = re.compile(
    r"^\s*(?:#|//|rem\b|::|-?\s*(?:name|displayName|description|title)\s*:)"
    r"|\b(?:echo|Write-Host|Write-Output)\b|\bstage\s*\(?\s*[\"'][^\"']*$",
    re.IGNORECASE,
)
#: What separates two commands on one line, or a quoted span it may sit in unread.
_COMMAND_SEPARATOR = re.compile(r"(\"[^\"]*\"|'[^']*')|&&|\|\||[;|&]")
#: A shell, PowerShell or cmd line continuation.
_CONTINUATION = re.compile(r"[\\`^][ \t]*\r?\n")
#: A workflow expression, which may hold spaces: ``${{ needs.version.outputs.v }}``.
_EXPRESSION = re.compile(r"\$\{\{.*?\}\}")
#: A literal assignment in a script or pipeline: ``$sln = "All.sln"``,
#: ``SLN=All.sln``, ``solution: All.sln``.
_ASSIGNMENT = re.compile(
    r"^[ \t]*(?:\$|set[ \t]+|export[ \t]+)?([A-Za-z_]\w*)[ \t]*[:=][ \t]*(.+?)[ \t]*$",
    re.IGNORECASE,
)
_QUOTED = re.compile(r"\"([^\"]*)\"|'([^']*)'")
#: A variable reference: ``${name}``, ``$(name)``, ``%name%``, ``$name``.
_REFERENCE = re.compile(r"\$\{(\w+)\}|\$\((\w+)\)|%(\w+)%|\$(\w+)")
#: ``dotnet pack`` options that take the next word as their value.
_PACK_VALUE_OPTIONS = frozenset(
    {
        "-c",
        "--configuration",
        "-o",
        "--output",
        "-r",
        "--runtime",
        "-v",
        "--verbosity",
        "--version-suffix",
        "-s",
        "--source",
        "-f",
        "--framework",
        "-p",
        "--property",
        "-a",
        "--arch",
        "--os",
        "--artifacts-path",
    }
)
_SOLUTION_SUFFIXES = (".sln", ".slnx")
_PROJECT_SUFFIXES = (".csproj", ".vbproj", ".fsproj")
_PROGRAM_OUTPUTS = ("exe", "winexe")
#: SDKs whose projects are apps, not libraries: a web app (also a classic
#: ASP.NET one on ``MSBuild.SDK.SystemWeb``) or a worker service.
_UNPACKED_SDKS = ("microsoft.net.sdk.web", "msbuild.sdk.systemweb", "microsoft.net.sdk.worker")


def _packed_projects(facts: BuildFacts, index: Any, root: Path) -> frozenset[Path]:
    """The project files a build of the repository packs.

    A CI or build script's ``dotnet pack`` names a project, a solution (its
    member projects), or nothing, which packs the solution at the repository
    root when there is exactly one. Paths are read from the repository root; a
    path built from a variable the script does not assign names nothing. A
    Nuke or Cake build packs what its pack target names, and a ``.nuspec``
    packs the project its id or assembly names.
    """
    out: set[Path] = set()
    for arguments in ci_command_arguments(facts, _DOTNET_PACK):
        out |= _pack_target_projects(_pack_target(arguments), root)
    out |= _build_code_packed(root)
    names = _nuspec_names(facts)
    out |= {
        project.path.resolve()
        for project in index.projects.values()
        if (project.assembly_name or project.path.stem).casefold() in names
    }
    return frozenset(out)


def ci_command_arguments(facts: BuildFacts, command: re.Pattern[str]) -> Iterator[str]:
    """What follows *command* on each line of a CI workflow or build script that runs it.

    *command* captures the rest of the line in its first group
    (``\\bdotnet\\s+pack\\b(.*)``). Line continuations are joined first. A
    comment, a printed command (``echo``, ``Write-Host``) or a workflow step's
    title is not a run, judged only within the command the match belongs to:
    ``echo building && dotnet pack`` runs it. Each command on a line is read
    on its own, so the arguments stop at the next ``&&``, ``||``, ``;`` or ``|``.
    A string a shell runs (``sh 'mvn verify && mvn deploy'``) is read once more by itself.
    A variable the same file assigns
    a literal (``$sln = "All.sln"``) is replaced by the value it last held above
    the command, else by its last value in the file (a function defined above
    the assignment). A workflow expression (``${{ ... }}``) is kept as one word.
    Ceiling: a value computed at run time, or assigned in another file, stays unknown.
    """
    for text in _build_scripts(facts):
        lines = _CONTINUATION.sub(" ", text).splitlines()
        assignments = [_literal_assignment(line) for line in lines]
        # The last assignment decides, a computed one (None) included.
        later = {a[0]: a[1] for a in assignments if a is not None}
        held: dict[str, str | None] = {}
        for line, assignment in zip(lines, assignments, strict=True):
            if assignment is not None:
                held[assignment[0]] = assignment[1]
            # An expression may hold ``&&`` or ``||``: make it one word first.
            line = _EXPRESSION.sub("{{expression}}", line)
            for segment in _line_commands(line, text):
                match = command.search(segment)
                if match is None or _NOT_RUN.search(segment[: match.start()]):
                    continue
                yield _bind(match.group(1), ChainMap(held, later))


def _line_commands(line: str, text: str) -> list[str]:
    """The commands of one *line* of *text*, those in a string a shell runs included."""
    return [c for part in (line, *_shell_strings(line, text)) for c in _commands(part)]


def _shell_strings(line: str, text: str) -> list[str]:
    """The quoted strings of *line* a shell runs, now or, kept in a variable, later in *text*."""
    strings = [
        match.group(2)
        for match in _SHELL_STRING.finditer(line)
        if not _NOT_RUN.search(_commands(line[: match.start()])[-1])
    ]
    kept = _KEPT_COMMAND.search(line)
    if kept is not None and re.search(rf"\$\{{?{kept.group(2)}\b", text):
        strings.append(kept.group(3))
    return strings


def _literal_assignment(line: str) -> tuple[str, str | None] | None:
    """``(name, value)`` when *line* assigns a variable, else None.

    The value is None when it is not one literal word (``$(choose)``), so a
    later reference does not bind to an older literal.
    """
    match = _ASSIGNMENT.match(line)
    if match is None:
        return None
    quoted = _QUOTED.findall(match.group(2))
    word = (quoted[-1][0] or quoted[-1][1]) if quoted else match.group(2)
    if not word or re.search(r"[\s$%]", word):
        return match.group(1).casefold(), None
    return match.group(1).casefold(), word


def _bind(arguments: str, variables: Mapping[str, str | None]) -> str:
    def value(match: re.Match[str]) -> str:
        name = next(group for group in match.groups() if group)
        return variables.get(name.casefold()) or match.group(0)

    return _REFERENCE.sub(value, arguments)


def _commands(line: str) -> list[str]:
    """*line* split at each command separator outside quotes (``-p:X="a;b"`` stays whole)."""
    out, start = [], 0
    for match in _COMMAND_SEPARATOR.finditer(line):
        if match.group(1) is None:
            out.append(line[start : match.start()])
            start = match.end()
    return [*out, line[start:]]


def _build_scripts(facts: BuildFacts) -> Iterator[str]:
    """The text of each CI pipeline, root build script and build-folder script,
    then of each script of the repository one of them runs by its path.

    Ceiling: a script without a suffix, or run through a Makefile or a package
    manager, is not followed.
    """
    if facts.repo_root is None:
        return
    root = Path(facts.repo_root)
    workflows = root / _CI_DIR
    paths = [p for p in _listdir(workflows) if p.suffix in (".yml", ".yaml")]
    paths += [p for p in _listdir(root) if _ROOT_BUILD_FILES.match(p.name)]
    paths += [p for p in _build_dir_files(root) if p.suffix.lower() in _SCRIPT_SUFFIXES]
    todo = [rel for path in paths if (rel := repo_relative(path, root)) is not None]
    todo += [
        _join(d, name)
        for d, names in facts.tree.items()
        if d.startswith((".circleci", ".github/actions/"))
        for name in names
        if _CI_STEPS.match(_join(d, name))
    ]
    seen = set(todo)
    for rel in todo:
        text = _read(root / rel)
        yield text
        called = _called_scripts(text, posixpath.dirname(rel), facts.tree) - seen
        seen |= called
        todo += sorted(called)


def _called_scripts(text: str, folder: str, tree: Mapping[str, frozenset[str]]) -> set[str]:
    """The scripts in *tree* that a build file in *folder* runs by path, from the root or from there."""

    def before_path(variable: re.Match[str]) -> str:
        # An action's own folder is this one, never the root.
        own = "action_path" in variable.group(0).lower()
        return f" {folder or '.'}/" if own else " "

    out: set[str] = set()
    for line in _CONTINUATION.sub(" ", text).splitlines():
        line = _LEADING_VARIABLE.sub(before_path, line)
        # A plain list item of a GitHub file is a path filter, never a command.
        if folder.startswith(".github") and re.match(r"\s*-\s+[^\s:]+$", line):
            continue
        for script in filter(None, map(_script_run, _line_commands(line, text))):
            out.update(_existing(script, folder, tree))
    return out


def _script_run(segment: str) -> str | None:
    """The script one command runs by path. One that is only an argument
    (``shellcheck x.sh``) or an item (``paths: [x.sh]``) is not run."""
    if _NOT_RUN.search(segment):
        return None
    key = _COMMAND_KEY.search(segment)
    for word in segment[key.end() if key else 0 :].split():
        word = word.strip("\"'(){}[],")
        if word.lower().endswith(_RUN_SCRIPT_SUFFIXES) and "=" not in word:
            return word
        # An option of the shell, or an assignment, may come first too.
        if word and word not in _RUNS_A_SCRIPT and word[0] not in "-/" and "=" not in word:
            return None
    return None


def _existing(written: str, folder: str, tree: Mapping[str, frozenset[str]]) -> Iterator[str]:
    """The file of *tree* a path *written* in *folder* names, from the root or from there."""
    for base in ("", folder):
        path = posixpath.normpath(posixpath.join(base, written.replace("\\", "/")))
        if posixpath.basename(path) in tree.get(posixpath.dirname(path), ()):
            yield path


def _build_dir_files(root: Path) -> list[Path]:
    """The files in each of :data:`_BUILD_DIRS` and its direct subfolders."""
    out: list[Path] = []
    for name in _BUILD_DIRS:
        folder = root / name
        out += _listdir(folder)
        for sub in _subdirs(folder):
            out += _listdir(sub)
    return out


def _read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def _listdir(folder: Path) -> list[Path]:
    try:
        return [p for p in folder.iterdir() if p.is_file()]
    except OSError:
        return []


def _subdirs(folder: Path) -> list[Path]:
    try:
        return [p for p in folder.iterdir() if p.is_dir()]
    except OSError:
        return []


#: A Nuke build that takes the packing component, which packs the build's solution.
_NUKE_PACK = re.compile(r"\bclass\s+\w+\s*:[^{;]*\bIPack\b")
_NUKE_BUILD = re.compile(r"\bNukeBuild\b")
#: Where a Nuke target (``Target Pack => _ => _``) or a Cake task (``Task("Pack")``) starts.
_BUILD_TARGET = re.compile(r"^[^\S\n]*(?:Target\s+\w+\s*=>|Task\s*\()", re.MULTILINE)
#: A ``DotNet*`` call other than a pack: ``DotNetBuild(``, ``DotNetTest(``.
_OTHER_DOTNET_CALL = re.compile(r"\bDotNet(?!(?:Core)?Pack\b)\w+\s*\(")
#: A Nuke or Cake pack call: ``DotNetPack(s => s.SetProject(...))``, ``DotNetPack("./src/Lib")``.
_CODE_PACK = re.compile(r"\bDotNet(?:Core)?Pack\s*\(")
#: A C# string literal holding a relative path (``"./src/Lib"``) or a project or solution file.
_PATH_LITERAL = re.compile(
    r"\"((?:\.{1,2}[/\\])*[\w-][\w.-]*[/\\][\w./\\-]*|[\w.-]+\.(?:sln|slnx|csproj|vbproj|fsproj))\""
)
_NUKE_PARAMETERS = ".nuke/parameters.json"


def _build_code_packed(root: Path) -> set[Path]:
    """The project files a Nuke or Cake build packs.

    A target that calls ``DotNetPack`` packs the projects, solutions and project
    folders its string literals name; a build that takes Nuke's ``IPack``
    packs its solution. Ceiling: a pack target that names its project only
    through a variable assigned elsewhere packs nothing that can be checked.
    """
    out: set[Path] = set()
    nuke_packs = False
    for path in _listdir(root) + _build_dir_files(root):
        if path.suffix.lower() in (".cs", ".cake"):
            text = _read(path)
            out |= _named_by_pack_targets(text, root)
            nuke_packs = nuke_packs or (
                _NUKE_BUILD.search(text) is not None and _NUKE_PACK.search(text) is not None
            )
    if nuke_packs:
        out |= _pack_target_projects(_nuke_solution(root), root)
    return out


def _named_by_pack_targets(text: str, root: Path) -> set[Path]:
    """The project files the string literals of each pack target in *text* name.

    Literals inside another ``DotNet*`` call of the target (``DotNetBuild``,
    ``DotNetTest``) name what that call builds, not what is packed.
    """
    return {
        project
        for target in _BUILD_TARGET.split(text)
        if _CODE_PACK.search(target)
        for literal in _PATH_LITERAL.findall(_without_other_calls(target))
        for project in _pack_target_projects(literal, root)
    }


def _without_other_calls(target: str) -> str:
    """*target* with the argument text of each non-pack ``DotNet*`` call cut out."""
    kept, start = [], 0
    for call in _OTHER_DOTNET_CALL.finditer(target):
        if call.start() < start:
            continue
        kept.append(target[start : call.end()])
        start = _closing_paren(target, call.end())
    return "".join(kept) + target[start:]


def _closing_paren(text: str, start: int) -> int:
    """The index just past the parenthesis closing the one before *start*."""
    depth = 1
    for end in range(start, len(text)):
        depth += {"(": 1, ")": -1}.get(text[end], 0)
        if depth == 0:
            return end + 1
    return len(text)


def _nuke_solution(root: Path) -> str | None:
    """The solution a Nuke build names in ``.nuke/parameters.json``, or None."""
    try:
        solution = load_json(_read(root / _NUKE_PARAMETERS) or "{}", _NUKE_PARAMETERS).get(
            "Solution"
        )
    except (ValueError, AttributeError):
        return None
    return solution if isinstance(solution, str) and solution else None


_NUSPEC_ID = re.compile(r"<id>\s*([^<\s]+)\s*</id>", re.IGNORECASE)
_NUSPEC_FILE = re.compile(r"<file\b[^>]*>", re.IGNORECASE)
_NUSPEC_ATTRIBUTE = re.compile(r"\b(src|target)\s*=\s*(?:\"([^\"]*)\"|'([^']*)')", re.IGNORECASE)
#: A tool or template package: what it ships is a program or project templates, not an API.
_NUSPEC_NOT_LIBRARY = re.compile(
    r"<packageType\b[^>]*\bname\s*=\s*[\"'](?:DotnetTool|Template)[\"']", re.IGNORECASE
)


#: Where a ``.nuspec`` is a fixture or an example, not the repository's package.
_NOT_SHIPPED_ORIGINS = frozenset({"test", "docs_example", "vendored"})


def _nuspec_names(facts: BuildFacts) -> set[str]:
    """The package ids and library assembly names the repository's ``.nuspec`` files ship, casefolded."""
    from repowise.core.code_origin import path_origin

    names: set[str] = set()
    for rel_dir, files in facts.tree.items():
        if path_origin(_join(rel_dir, "x.cs")) in _NOT_SHIPPED_ORIGINS:
            continue
        for name in files:
            if name.lower().endswith(".nuspec"):
                names |= _nuspec_ships(name[: -len(".nuspec")], facts.read(rel_dir, name) or "")
    return names


def _nuspec_ships(stem: str, text: str) -> set[str]:
    """What one nuspec ships: its id, its file name, and the assemblies it puts in ``lib/`` or ``ref/``."""
    if _NUSPEC_NOT_LIBRARY.search(text):
        return set()
    names = {stem.casefold(), *(found.casefold() for found in _NUSPEC_ID.findall(text))}
    for element in _NUSPEC_FILE.findall(text):
        attributes = {
            k.lower(): (double or single).replace("\\", "/")
            for k, double, single in _NUSPEC_ATTRIBUTE.findall(element)
        }
        source, target = attributes.get("src", ""), attributes.get("target", "lib")
        if source.lower().endswith(".dll") and target.lower().startswith(("lib", "ref")):
            names.add(PurePosixPath(source).stem.casefold())
    return names


def _pack_target(arguments: str) -> str | None:
    """The path a ``dotnet pack`` command line names, or None when it names none.

    Backslashes are path separators here (Windows runners, PowerShell, cmd),
    so they become ``/`` before the shell split, which would drop them.
    """
    try:
        words = shlex.split(arguments.replace("\\", "/"), comments=True)
    except ValueError:
        words = arguments.split()
    skip = False
    for word in words:
        if skip:
            skip = False
        elif word in _PACK_VALUE_OPTIONS:
            skip = True
        elif word.startswith(("-", "/p:", "/property:")):
            continue
        else:
            return word
    return None


def _pack_target_projects(target: str | None, root: Path) -> set[Path]:
    """The project files *target* packs."""
    if target is None:
        solutions = [p for p in _listdir(root) if p.suffix.lower() in _SOLUTION_SUFFIXES]
        return _solution_projects(solutions[0]) if len(solutions) == 1 else set()
    path = _folder_build_file((root / target.replace("\\", "/")).resolve())
    if path.suffix.lower() in _PROJECT_SUFFIXES:
        return {path} if path.is_file() else set()
    if path.suffix.lower() in _SOLUTION_SUFFIXES:
        return _solution_projects(path)
    return set()


def _folder_build_file(path: Path) -> Path:
    """``dotnet pack src/Lib`` packs the one project or solution in that folder."""
    if not path.is_dir():
        return path
    inside = [
        p for p in _listdir(path) if p.suffix.lower() in _PROJECT_SUFFIXES + _SOLUTION_SUFFIXES
    ]
    return inside[0] if len(inside) == 1 else path


def _solution_projects(solution: Path) -> set[Path]:
    """The project files *solution* (``.sln`` or ``.slnx``) lists."""
    from repowise.core.ingestion.resolvers.dotnet.solution import parse_sln

    if solution.suffix.lower() == ".sln":
        return {entry.csproj for entry in parse_sln(solution)}
    try:
        text = solution.read_text(encoding="utf-8-sig", errors="replace")
    except OSError:
        return set()
    return {
        (solution.parent / rel.replace("\\", "/")).resolve() for rel in _SLNX_PROJECT.findall(text)
    }


_BUILD_PROPS = "Directory.Build.props"
_BUILD_TARGETS = "Directory.Build.targets"


def _shared_build_file(project: Any, root: Path, cache: dict, name: str) -> Any:
    """The nearest *name* (``Directory.Build.props``) above *project*, parsed once per *cache*."""
    from repowise.core.ingestion.resolvers.dotnet.msbuild import _shared_props

    return _shared_props(project, root, cache, name)


def _packable(project: Any, root: Path, cache: dict) -> bool:
    """Whether *project*, with the shared build files it inherits, packs a library.

    Its own literal ``IsPackable`` and ``OutputType`` win over the nearest
    ``Directory.Build.props``. The nearest ``Directory.Build.targets`` is read
    after the project, so its ``IsPackable`` false wins over both.
    """
    targets = _shared_build_file(project, root, cache, _BUILD_TARGETS)
    if targets is not None and targets.is_packable is False:
        return False
    shared = _shared_build_file(project, root, cache, _BUILD_PROPS)
    packable = project.is_packable
    if packable is None and shared is not None:
        packable = shared.is_packable
    return packable is not False and _output_type(project, root, cache) not in _PROGRAM_OUTPUTS


_SLNX_PROJECT = re.compile(r"<Project\b[^>]*?\bPath\s*=\s*\"([^\"]+\.(?:cs|vb|fs)proj)\"")


def _packed_library(project: Any, rel: str, root: Path, cache: dict) -> bool:
    """Whether a packed *project* ships a library.

    Not when it opts out, or is a test, an app, a .NET tool, a template pack
    or code that is not production.
    """
    from repowise.core.code_origin import unscored_origin
    from repowise.core.dotnet_test_projects import is_test_project_csproj

    if project.is_test_project or not _packable(project, root, cache):
        return False
    shared = _shared_build_file(project, root, cache, _BUILD_PROPS)
    if project.sdk.lower().startswith(_UNPACKED_SDKS) or _tool_or_template(project, shared):
        return False
    try:
        if is_test_project_csproj(
            project.path.read_text(encoding="utf-8-sig", errors="replace"), str(project.path)
        ):
            return False
    except OSError:
        return False
    file = f"{rel}/{project.path.name}" if rel else project.path.name
    return unscored_origin(file, root) == "production"


def dotnet_program_dirs(index: Any) -> frozenset[str]:
    """Every .NET project dir that builds a program: an executable, a web app or a worker.

    Its code may be top-level statements, which declare no ``Main`` to find.
    """
    root = Path(index.repo_path)
    shared: dict[Path, Any] = {}
    dirs = {
        _relative(project.project_dir, root)
        for project in index.projects.values()
        if not project.is_test_project
        and (
            project.sdk.lower().startswith(_UNPACKED_SDKS)
            or _output_type(project, root, shared) in _PROGRAM_OUTPUTS
        )
    }
    return frozenset(d for d in dirs if d is not None)


def _output_type(project: Any, root: Path, cache: dict) -> str:
    """The lower-case ``OutputType`` of *project*, else of the ``Directory.Build.props`` it inherits."""
    shared = _shared_build_file(project, root, cache, _BUILD_PROPS)
    inherited = shared.properties.get("outputtype", "") if shared is not None else ""
    return (project.properties.get("outputtype") or inherited).lower()


def _tool_or_template(project: Any, shared: Any) -> bool:
    """A ``PackAsTool`` project ships a program and a ``Template`` package ships project templates.

    Read from the project, else from the *shared* ``Directory.Build.props`` it inherits.
    """
    properties = {**(shared.properties if shared is not None else {}), **project.properties}
    return (
        properties.get("packastool", "").lower() == "true"
        or "template" in properties.get("packagetype", "").lower()
    )


def _join(rel_dir: str, child: str) -> str:
    return f"{rel_dir}/{child}" if rel_dir else child


def _self_and_parents(path: str) -> Iterator[str]:
    """*path*, then each directory enclosing it, up to the root (``""``)."""
    pure = PurePosixPath(path)
    for part in (pure, *pure.parents):
        key = part.as_posix()
        yield "" if key == "." else key


def _innermost(path: str, keys: Mapping[str, Any]) -> str | None:
    return next((key for key in _self_and_parents(path) if key in keys), None)


def _dirs_with(facts: BuildFacts, name: str) -> list[str]:
    return sorted(d for d, names in facts.tree.items() if name in names)


def _toml(text: str | None, source: str) -> dict[str, Any]:
    try:
        data = load_toml(text or "", source)
    except tomllib.TOMLDecodeError:
        return {}
    return data if isinstance(data, dict) else {}


# --- Go ---------------------------------------------------------------------

_GO_MODULE_RE = re.compile(r"^module\s+(\S+)", re.MULTILINE)
_GO_PACKAGE_RE = re.compile(r"^package\s+(\w+)", re.MULTILINE)
#: The package clause follows at most a license header and build tags.
_GO_HEADER_CHARS = 8192


def _go_built(rel_dir: str) -> bool:
    """Whether the go tool builds *rel_dir* (it skips these by name)."""
    return not any(
        part.startswith(("_", ".")) or part in ("testdata", "vendor")
        for part in PurePosixPath(rel_dir).parts
    )


def _go_is_main(facts: BuildFacts, rel_dir: str, name: str) -> bool:
    match = _GO_PACKAGE_RE.search(facts.read(rel_dir, name, _GO_HEADER_CHARS) or "")
    return match is not None and match.group(1) == "main"


def _go_packages(facts: BuildFacts) -> dict[str, bool]:
    """``{package dir: is package main}``. A stray ``main`` file (a generator
    behind a build tag) does not make a library package a program."""
    out: dict[str, bool] = {}
    for rel_dir, names in facts.tree.items():
        sources = [n for n in names if n.endswith(".go") and not n.endswith("_test.go")]
        if sources and _go_built(rel_dir):
            out[rel_dir] = all(_go_is_main(facts, rel_dir, n) for n in sources)
    return out


def go_main_packages(facts: BuildFacts) -> list[str]:
    """The repo-relative directories of Go ``package main`` packages: the programs a repo builds."""
    return sorted(d for d, is_main in _go_packages(facts).items() if is_main)


def _go_unexported(module_dir: str, packages: Mapping[str, bool]) -> dict[str, None]:
    """Packages of a library module no outside importer can reach."""
    prefix = len(module_dir) + 1 if module_dir else 0
    return {
        d: None
        for d, is_main in packages.items()
        if is_main or "internal" in PurePosixPath(d[prefix:]).parts
    }


def _go_library(module_dir: str, packages: Mapping[str, bool]) -> bool:
    """Whether a module's root package is importable, or it builds no program."""
    return packages.get(module_dir) is False or (bool(packages) and not any(packages.values()))


def go_published(facts: BuildFacts) -> dict[str, str | None]:
    """Every Go module dir, mapped to its path when it is a library.

    A module is meant for import when its root package is importable, or when
    it builds no program at all. Its ``main`` and ``internal`` packages are not.
    """
    modules = {
        d: _GO_MODULE_RE.search(facts.read(d, "go.mod") or "") for d in _dirs_with(facts, "go.mod")
    }
    by_module: dict[str, dict[str, bool]] = {d: {} for d in modules}
    for rel_dir, is_main in _go_packages(facts).items():
        owner = _innermost(rel_dir, modules)
        if owner is not None:
            by_module[owner][rel_dir] = is_main
    out: dict[str, str | None] = {}
    for module_dir, match in modules.items():
        own = by_module[module_dir]
        out[module_dir] = match.group(1) if match and _go_library(module_dir, own) else None
        if out[module_dir] is not None:
            out.update(_go_unexported(module_dir, own))
    return out


#: A blank import of net/http/pprof, which registers its handlers on the default mux.
_PPROF_IMPORT = re.compile(r'(?m)^[^\S\n]*(?:import\s+)?_\s+"net/http/pprof"')
#: A Go program serving requests: an HTTP listener or a server's accept loop.
_GO_SERVES = re.compile(r"\bListenAndServe(?:TLS)?\(|\bhttp\.Server\s*\{|\.Serve\(")


def _go_sources(directory: Path, recursive: bool) -> Iterator[str]:
    """The text of each non-test ``.go`` file in *directory* (under it, outside
    ``vendor``, when *recursive*), comments left out: a string holding ``//``
    or ``/*`` is cut too, which only hides a match."""
    from repowise.core.fs_walk import iter_glob

    for path in iter_glob(directory, "*.go") if recursive else directory.glob("*.go"):
        if path.name.endswith("_test.go") or "vendor" in path.relative_to(directory).parts:
            continue
        try:
            text = path.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        if "//go:build" in text:
            # Built only with a tag: not what a plain build or run compiles.
            continue
        yield re.sub(r"//[^\n]*", "", re.sub(r"/\*.*?\*/", "", text, flags=re.S))


def go_imports_pprof(main_dir: Path) -> bool:
    """Whether a file of the ``main`` package at *main_dir* that every build
    compiles blank-imports net/http/pprof. Ceiling: an import in another
    package the program links is not seen."""
    return any(_PPROF_IMPORT.search(text) for text in _go_sources(main_dir, recursive=False))


def go_serves(directory: Path, *, recursive: bool) -> bool:
    """Whether Go code in *directory* (under it when *recursive*) starts a
    server. Ceiling: a server started only through a framework's own method
    name (``r.Run()``) is read as a program that exits."""
    return any(_GO_SERVES.search(text) for text in _go_sources(directory, recursive))


# --- Rust -------------------------------------------------------------------


def cargo_manifest_publishes(data: dict[str, Any]) -> bool:
    """Whether a Cargo manifest's package table publishes to a registry."""
    package = data.get("package")
    if not isinstance(package, dict):
        return False
    return package.get("publish", True) not in (False, [], ["none"])


def cargo_published(facts: BuildFacts) -> dict[str, str | None]:
    """Every crate dir, mapped to its name when it ships a library target."""
    out: dict[str, str | None] = {}
    for rel_dir in _dirs_with(facts, "Cargo.toml"):
        data = _toml(facts.read(rel_dir, "Cargo.toml"), posixpath.join(rel_dir, "Cargo.toml"))
        package = data.get("package")
        if not isinstance(package, dict):
            continue  # a virtual workspace manifest is no crate
        name = package.get("name")
        has_lib = isinstance(data.get("lib"), dict) or "lib.rs" in facts.tree.get(
            _join(rel_dir, "src"), frozenset()
        )
        publishes = cargo_manifest_publishes(data)
        out[rel_dir] = name if isinstance(name, str) and has_lib and publishes else None
        if out[rel_dir] is not None:
            out.update(dict.fromkeys(_cargo_bin_paths(rel_dir, data)))
    return out


def _cargo_bin_paths(rel_dir: str, data: dict[str, Any]) -> list[str]:
    """Binary targets beside the library: programs, not its API."""
    bins = data.get("bin")
    declared = (
        [b.get("path") for b in bins if isinstance(b, dict)] if isinstance(bins, list) else []
    )
    paths = ["src/main.rs", "src/bin", *(p for p in declared if isinstance(p, str))]
    return [_join(rel_dir, p.removeprefix("./")) for p in paths]


# --- Java / Kotlin ----------------------------------------------------------

_POM_COMMENT_RE = re.compile(r"<!--.*?-->", re.DOTALL)
_POM_PARENT_RE = re.compile(r"<parent>(.*?)</parent>", re.DOTALL)
_POM_ARTIFACT_RE = re.compile(r"<artifactId>\s*([^<\s]+)\s*</artifactId>")
_POM_PACKAGING_RE = re.compile(r"<packaging>\s*([^<\s]+)\s*</packaging>")
#: A pom that deploys an artifact: a repository to deploy to, or a plugin a
#: release to a public repository signs with.
_MAVEN_DEPLOYS = ("<distributionManagement>", "maven-gpg-plugin")
#: Parents whose job is releasing to Maven Central.
_MAVEN_RELEASE_PARENTS = frozenset({"oss-parent", "commons-parent", "apache"})
#: The plugin of an app, which ships no library although a parent deploys.
_MAVEN_SPRING_BOOT = "spring-boot-maven-plugin"
_MAVEN_DEPLOYED_PACKAGING = frozenset({"war", "ear"})
_MAVEN_NON_LIBRARY_PACKAGING = _MAVEN_DEPLOYED_PACKAGING | {"pom"}
_GRADLE_PUBLISHES = ("maven-publish", "com.vanniktech.maven.publish")
_GRADLE_APPS = frozenset(
    {
        "application",
        "war",
        "org.springframework.boot",
        # Spring Boot applied by version catalog alias (``alias(libs.plugins.spring.boot)``).
        "spring.boot",
        "spring-boot",
        "com.android.application",
        "android.application",
        "android-application",
    }
)
#: Apps whose artifact (a war, an apk) no other project compiles against.
_GRADLE_NO_JAR = frozenset(
    {"war", "com.android.application", "android.application", "android-application"}
)
#: A module the repository deploys, which no other module depends on: a war or
#: ear a server runs, or a runnable application its build packages.
_MAVEN_RUNS_RE = re.compile(
    r"<plugin>\s*(?:<groupId>[^<]*</groupId>\s*)?"
    r"<artifactId>\s*(?:spring-boot|quarkus)-maven-plugin\s*</artifactId>"
)
_POM_MANAGED_PLUGINS_RE = re.compile(r"<pluginManagement>.*?</pluginManagement>", re.DOTALL)
_GRADLE_DEPLOYED = _GRADLE_APPS | _MAVEN_DEPLOYED_PACKAGING | {
    "io.quarkus",
    "io.micronaut.application",
    "com.google.cloud.tools.jib",
    "io.ktor.plugin",
}
#: A module whose own script names the class it runs, or builds a Spring Boot jar.
_GRADLE_RUNNABLE_RE = re.compile(r"\bmainClass\b|\bbootJar\b")
#: Plugins that stage, sign or upload a release to a public repository, as a
#: build script names them: by plugin id, by artifact coordinate or by version
#: catalog alias, compared with every separator read as a dot
#: (``io.github.gradle-nexus:publish-plugin``, ``libs.io.github.gradle.nexus.publish.plugin``).
_GRADLE_RELEASE_TOKENS = ("nexus.publish", "vanniktech", "jreleaser", "nmcp", "nexus.staging")
#: A URL, read past so a repository host (``https://nexus-staging.example``) names no plugin.
_URL_RE = re.compile(r"\w+://\S+")
_GRADLE_SEPARATOR_RE = re.compile(r"[-:_]")
_GRADLE_SCRIPT_SUFFIXES = (".gradle", ".gradle.kts")
#: A Gradle run in CI: the wrapper or ``gradle`` as a command word, then its
#: tasks and options (not ``uses: gradle/actions/...`` or ``~/.gradle``).
_GRADLE_RUN = re.compile(r"(?:^|[\s(])(?:\./)?gradlew?(?:\.bat)?(?=\s|$)(.*)")
#: A Maven run in CI, by the wrapper or ``mvn``, then its goals and options.
_MAVEN_RUN = re.compile(r"(?:^|[\s(/])mvnw?(?:\.cmd)?(?=\s|$)(.*)")
#: The goals that upload every module of the build.
_MAVEN_RELEASE_GOALS = frozenset({"deploy", "release:perform"})
#: Options that run another build than the root one, or only some of its modules.
_MAVEN_SCOPED_RUN = re.compile(
    r"^(?:(?:-f|--file|--projects|-N|--non-recursive|-rf|--resume-from)(?:=|$)|-pl)"
)
_MAVEN_SKIPS_RUN = re.compile(r"^(?:-D)?maven\.deploy\.skip(?:=true)?$", re.IGNORECASE)
#: Options whose next word is a value, which may be spelled like a goal (``-P deploy``).
_MAVEN_VALUE_OPTIONS = frozenset({"-P", "--activate-profiles", "-D", "--define"})
#: Options whose next word is a task Gradle leaves out.
_GRADLE_EXCLUDE_OPTIONS = frozenset({"-x", "--exclude-task"})
#: Options that run nothing, or run another build than the root one.
_GRADLE_NO_RELEASE_OPTIONS = frozenset({"-m", "--dry-run", "-p", "--project-dir", "-b", "--build-file"})


@dataclass(frozen=True)
class _Build:
    name: str | None
    deploys: bool
    app: bool
    #: Is itself deployed (see ``_MAVEN_RUNS_RE``), so nothing need depend on it.
    deployed: bool = False
    #: Publishes through a convention plugin, or as a module CI deploys: covers this module only,
    #: unlike a parent pom or ``subprojects`` block, it reaches no module below.
    publishes_itself: bool = False
    #: Names the deploy plugin or its skip property, so the Maven model says what skips.
    names_deploy: bool = False
    #: Runs the Spring Boot plugin, which the workspace file cannot list away.
    spring_boot: bool = False
    #: What it deploys is a jar, which another project can depend on.
    ships_jar: bool = True


def _pom(text: str) -> _Build:
    # Deferred: the ingestion package imports analysis modules at load time.
    from repowise.core.ingestion.external_systems.maven_model import (
        DEPLOY_PLUGIN,
        DEPLOY_SKIP_PROPERTY,
        UPLOAD_PLUGINS,
    )

    text = _POM_COMMENT_RE.sub("", text)
    parent = _POM_PARENT_RE.search(text)
    parent_artifact = _POM_ARTIFACT_RE.search(parent.group(1)) if parent else None
    own = _POM_PARENT_RE.sub("", text, count=1)
    artifact = _POM_ARTIFACT_RE.search(own)
    declared = _POM_PACKAGING_RE.search(own)
    packaging = declared.group(1).lower() if declared else "jar"
    release_parent = (
        parent_artifact is not None and parent_artifact.group(1) in _MAVEN_RELEASE_PARENTS
    )
    return _Build(
        name=artifact.group(1) if artifact else None,
        deploys=release_parent or any(m in own for m in (*_MAVEN_DEPLOYS, *UPLOAD_PLUGINS)),
        app=packaging in _MAVEN_NON_LIBRARY_PACKAGING
        or re.search(rf"<{re.escape(DEPLOY_SKIP_PROPERTY)}>\s*true\s*<", own) is not None
        or _MAVEN_SPRING_BOOT in own,
        spring_boot=_MAVEN_SPRING_BOOT in own,
        deployed=packaging in _MAVEN_DEPLOYED_PACKAGING
        or (
            packaging != "pom"
            and _MAVEN_RUNS_RE.search(_POM_MANAGED_PLUGINS_RE.sub("", own)) is not None
        ),
        names_deploy=DEPLOY_PLUGIN in own or DEPLOY_SKIP_PROPERTY in own,
        ships_jar=packaging not in _MAVEN_NON_LIBRARY_PACKAGING,
    )


_GRADLE_BUILD_FILES = frozenset({"build.gradle", "build.gradle.kts"})
#: Where Gradle compiles precompiled script plugins from. A script's file name,
#: less ``.gradle(.kts)``, is the id of the plugin it defines.
_GRADLE_SCRIPT_PLUGIN_DIRS = ("src/main/kotlin", "src/main/groovy")
_GRADLE_SCRIPT_PLUGIN_RE = re.compile(r"^(.+)\.gradle(?:\.kts)?$")
_GRADLE_PACKAGE_RE = re.compile(r"^[^\S\n]*package\s+([\w.]+)", re.MULTILINE)
#: A ``gradlePlugin { plugins { x { id = ...; implementationClass = ... } } }``
#: entry: one innermost block, its two keys in either order.
_GRADLE_INNER_BLOCK_RE = re.compile(r"\{[^{}]*\}")
_GRADLE_PLUGIN_ID_RE = re.compile(r"""\bid\s*(?:=|\.set\s*\()\s*["']([^"'$]+)["']""")
_GRADLE_IMPLEMENTATION_RE = re.compile(r"""\bimplementationClass\s*(?:=|\.set\s*\()\s*["']([\w.]+)["']""")
#: What a binary plugin class applies: ``apply("id")``, ``apply(X.class)``,
#: ``apply(X::class.java)`` or ``apply<X>()``. A mere mention (``withType(X)``)
#: reacts to a plugin and applies nothing.
_GRADLE_APPLY_ID_RE = re.compile(r"""\bapply\s*\(\s*["']([^"']+)["']\s*\)""")
_GRADLE_APPLY_CLASS_RE = re.compile(
    r"\bapply\s*(?:\(\s*(?:[\w]+\.)*(\w+)\s*(?:\.class|::class)|<\s*(?:[\w]+\.)*(\w+)\s*>)"
)
#: Gradle's own plugin classes, by the id a script applies them under.
_GRADLE_PLUGIN_CLASSES = {
    "MavenPublishPlugin": "maven-publish",
    "JavaLibraryPlugin": "java-library",
    "ApplicationPlugin": "application",
    "WarPlugin": "war",
    "SpringBootPlugin": "org.springframework.boot",
}
#: Where a convention plugin's source may sit: a build's own build logic, never
#: a test fixture, a sample or a vendored copy (see :mod:`repowise.core.code_origin`).
_BUILD_LOGIC_ORIGINS = frozenset({"production", "tooling", "build"})
_JVM_SOURCE_DIRS = ("src/main/java", "src/main/kotlin", "src/main/groovy")
_JVM_SOURCE_SUFFIXES = (".java", ".kt", ".groovy")


def _gradle(
    facts: BuildFacts, rel_dir: str, scripts: frozenset[str], conventions: Mapping[str, frozenset[str]]
) -> _Build:
    from repowise.core.ingestion.resolvers.jvm_gradle import (
        plugins_in_script,
        strip_gradle_comments,
    )

    texts = [facts.read(rel_dir, s) or "" for s in scripts]
    declared = frozenset().union(*(plugins_in_script(text) for text in texts))
    plugins = _with_conventions(declared, conventions)
    runnable = any(_GRADLE_RUNNABLE_RE.search(strip_gradle_comments(text)) for text in texts)
    custom = scripts - _GRADLE_BUILD_FILES
    name = _GRADLE_SCRIPT_PLUGIN_RE.sub(r"\1", next(iter(custom))) if custom else PurePosixPath(rel_dir).name
    return _Build(
        name=name or Path(facts.repo_root or ".").name,
        deploys=_gradle_publishes(declared),
        app=bool(plugins & _GRADLE_APPS),
        deployed=runnable or bool(plugins & _GRADLE_DEPLOYED),
        publishes_itself=_gradle_publishes(plugins),
        ships_jar=not plugins & _GRADLE_NO_JAR,
    )


def _gradle_scripts(facts: BuildFacts, rel_dir: str, names: frozenset[str]) -> frozenset[str]:
    """The build script of the Gradle project in *rel_dir*, or nothing when it holds none.

    ``build.gradle(.kts)``, or a project's own script named for it
    (``web/spring-security-web.gradle``, which settings points at with
    ``buildFileName``): the one Gradle script of a folder that holds ``src/``
    and no settings file.
    """
    standard = names & _GRADLE_BUILD_FILES
    if standard:
        return standard
    scripts = [n for n in names if n.endswith(_GRADLE_SCRIPT_SUFFIXES)]
    if (
        len(scripts) == 1
        and not any(n.startswith("settings.gradle") for n in names)
        and _join(rel_dir, "src") in facts.tree
    ):
        return frozenset(scripts)
    return frozenset()


def _gradle_publishes(plugins: frozenset[str]) -> bool:
    return any(p.startswith(_GRADLE_PUBLISHES) for p in plugins)


def _with_conventions(plugins: frozenset[str], conventions: Mapping[str, frozenset[str]]) -> frozenset[str]:
    """*plugins* and every plugin the build's own convention plugins among them apply."""
    seen = set(plugins)
    todo = list(plugins)
    while todo:
        for applied in conventions.get(todo.pop(), ()):
            if applied not in seen:
                seen.add(applied)
                todo.append(applied)
    return frozenset(seen)


def _gradle_conventions(facts: BuildFacts) -> dict[str, frozenset[str]]:
    """``{plugin id: the plugin ids it applies}`` for the convention plugins the
    repository defines (``buildSrc``, an included ``build-logic`` build).

    A module that applies ``build-logic.published-library`` publishes when that
    script applies ``maven-publish``, which its own build script never names.
    Ceiling: a binary plugin is read for the plugins its class applies by id or
    by Gradle's plugin class, not through another of the build's classes.
    """
    out: dict[str, frozenset[str]] = {}
    for rel_dir, names in sorted(facts.tree.items()):
        if not _build_logic(rel_dir):
            continue
        if any(f"/{d}/" in f"/{rel_dir}/" for d in _GRADLE_SCRIPT_PLUGIN_DIRS):
            _merge(out, _script_plugins(facts, rel_dir, names))
        for name in names & _GRADLE_BUILD_FILES:
            _merge(out, _binary_plugins(facts, rel_dir, facts.read(rel_dir, name) or ""))
    return out


def _merge(out: dict[str, frozenset[str]], found: Mapping[str, frozenset[str]]) -> None:
    """Add *found* to *out*. Two builds defining one id (a fixture beside the real
    build logic) agree only on what both apply, so neither can claim a publish alone."""
    for plugin_id, applied in found.items():
        out[plugin_id] = out[plugin_id] & applied if plugin_id in out else applied


def _build_logic(rel_dir: str) -> bool:
    """Whether a source file in *rel_dir* is first-party code by its origin."""
    # Deferred: code_origin reads the language registry, which imports analysis.
    from repowise.core.code_origin import path_origin

    return path_origin(_join(rel_dir, "Plugin.kt")) in _BUILD_LOGIC_ORIGINS


def _script_plugins(facts: BuildFacts, rel_dir: str, names: frozenset[str]) -> dict[str, frozenset[str]]:
    """The precompiled script plugins in *rel_dir*, each mapped to the plugins it applies."""
    from repowise.core.ingestion.resolvers.jvm_gradle import (
        plugins_in_script,
        strip_gradle_comments,
    )

    out: dict[str, frozenset[str]] = {}
    for name in names:
        plugin = _GRADLE_SCRIPT_PLUGIN_RE.match(name)
        text = facts.read(rel_dir, name) if plugin else None
        if plugin is None or text is None:
            continue
        code = strip_gradle_comments(text)
        package = _GRADLE_PACKAGE_RE.search(code)
        plugin_id = f"{package.group(1)}.{plugin.group(1)}" if package else plugin.group(1)
        out[plugin_id] = plugins_in_script(text)
    return out


def _binary_plugins(facts: BuildFacts, rel_dir: str, script: str) -> dict[str, frozenset[str]]:
    """The plugins a ``gradlePlugin`` block in *rel_dir*'s build script declares,
    each mapped to what its implementation class applies."""
    from repowise.core.ingestion.resolvers.jvm_gradle import strip_gradle_comments

    out: dict[str, frozenset[str]] = {}
    for block in _GRADLE_INNER_BLOCK_RE.findall(strip_gradle_comments(script)):
        plugin_id = _GRADLE_PLUGIN_ID_RE.search(block)
        class_name = _GRADLE_IMPLEMENTATION_RE.search(block)
        source = _class_source(facts, rel_dir, class_name.group(1)) if plugin_id and class_name else None
        if source is None:
            continue
        source = strip_gradle_comments(source)
        applied = set(_GRADLE_APPLY_ID_RE.findall(source))
        for by_paren, by_generic in _GRADLE_APPLY_CLASS_RE.findall(source):
            known = _GRADLE_PLUGIN_CLASSES.get(by_paren or by_generic)
            if known:
                applied.add(known)
        out[plugin_id.group(1)] = frozenset(applied)
    return out


def _class_source(facts: BuildFacts, rel_dir: str, class_name: str) -> str | None:
    package, _, simple = class_name.rpartition(".")
    for source_dir in _JVM_SOURCE_DIRS:
        folder = _join(rel_dir, source_dir)
        folder = _join(folder, package.replace(".", "/")) if package else folder
        for suffix in _JVM_SOURCE_SUFFIXES:
            if simple + suffix in facts.tree.get(folder, ()):
                return facts.read(folder, simple + suffix)
    return None


def _publishing(
    builds: Mapping[str, _Build], listed: Collection[str] = (), *, apps: bool = False
) -> dict[str, str | None]:
    """A module publishes when it, or a build enclosing it (a parent pom, a root
    ``subprojects`` block), deploys: the libraries, or the *apps* that ship a jar.
    A *listed* module that ships a jar publishes too, unless it is a Spring Boot app."""
    return {
        d: build.name
        if build.ships_jar
        and (
            (d in listed and not build.spring_boot)
            or (
                build.app is apps
                and (
                    build.publishes_itself
                    or any(builds[k].deploys for k in _self_and_parents(d) if k in builds)
                )
            )
        )
        else None
        for d, build in builds.items()
    }


def _jvm_builds(facts: BuildFacts) -> tuple[dict[str, _Build], dict[str, _Build]]:
    """Every Gradle and every Maven module dir, read once."""
    poms = {d: _pom(facts.read(d, "pom.xml") or "") for d in _dirs_with(facts, "pom.xml")}
    if "" in poms and not poms[""].deploys and _maven_build_releases(facts):
        modules = {posixpath.dirname(m) for m in facts.maven_reactor.declared_manifests}
        poms |= {d: replace(poms[d], publishes_itself=True) for d in modules & poms.keys()}
    scripts = {d: _gradle_scripts(facts, d, names) for d, names in facts.tree.items() if d not in poms}
    gradle_dirs = {d: found for d, found in scripts.items() if found}
    conventions = _gradle_conventions(facts) if gradle_dirs else {}
    gradle = {d: _gradle(facts, d, found, conventions) for d, found in gradle_dirs.items()}
    return gradle, poms


def _deploy_skipped(facts: BuildFacts, poms: Mapping[str, _Build]) -> dict[str, None]:
    if not any(build.names_deploy for build in poms.values()):
        return {}
    # The model also loads parents that are no module here: in an output dir, or under another name.
    skipping = {p.manifest for p in facts.maven_reactor.projects if p.skips_deploy}
    return {d: None for d in poms if _join(d, "pom.xml") in skipping}


def jvm_published(facts: BuildFacts, listed: Collection[str] = ()) -> dict[str, str | None]:
    """Every Maven or Gradle module dir, mapped to its artifact when it publishes.

    *listed* names the Maven module dirs the user says are published: such a
    module publishes too, also where its poms skip deploy, unless it is an app.
    """
    gradle, poms = facts.jvm_builds
    published = _publishing(gradle)
    if gradle and _gradle_build_releases(facts):
        published |= _released_modules(facts, gradle)
    skipped = {d: None for d in _deploy_skipped(facts, poms) if d not in listed}
    return {**published, **_publishing(poms, listed), **skipped}


def jvm_published_apps(facts: BuildFacts) -> dict[str, str | None]:
    """Every Maven or Gradle module dir, mapped to its name when it is an app that also deploys its jar.

    Ceiling: a Gradle build released only by a CI command, or by a plugin from
    elsewhere, says nothing of its apps.
    """
    gradle, poms = facts.jvm_builds
    return {
        **_publishing(gradle, apps=True),
        **_publishing(poms, apps=True),
        **_deploy_skipped(facts, poms),
    }


def _released_modules(facts: BuildFacts, gradle: Mapping[str, _Build]) -> dict[str, str | None]:
    """The modules of a Gradle build that releases, where none of their own
    scripts says so: every project of the root build that is no app, no
    deployed module, and production code by its origin. The root project
    counts only when it is the build's one project.

    The release may be set up where the repository cannot show it (a plugin
    published from another repository applies ``maven-publish``), so the
    repository-level evidence of :func:`_gradle_build_releases` stands in for
    each module's. A project under a settings file of its own (an included
    build, a test fixture) or under ``buildSrc`` is another build. Ceiling:
    only the root build is judged; a nested build is left to its own scripts.
    """
    # Deferred: code_origin reads the language registry, which imports analysis.
    from repowise.core.code_origin import path_origin

    settings = {d: d for d, names in facts.tree.items() if any(n.startswith("settings.gradle") for n in names)}
    projects = [d for d in gradle if _innermost(d, settings) == "" and "buildSrc" not in PurePosixPath(d).parts]
    return {
        d: gradle[d].name
        for d in projects
        # The root project of a multi-project build only aggregates the others.
        if (d or len(projects) == 1)
        and not (gradle[d].app or gradle[d].deployed)
        and path_origin(_join(d, "Module")) == "production"
    }


def _gradle_build_releases(facts: BuildFacts) -> bool:
    """Whether the repository releases its whole Gradle build to a public repository.

    Either a CI workflow (or a root script :data:`_ROOT_BUILD_FILES` lists)
    runs a build-wide publishing task (``./gradlew publishToSonatype``; not one
    that installs locally, one it excludes with ``-x``, a dry run, a run of
    another build (``-p tools``), or one scoped to a single project,
    ``:client:publish``, which is that project's own business),
    or the build logic applies ``signing`` or names a plugin that stages or
    uploads a release (:data:`_GRADLE_RELEASE_TOKENS`). Build logic is the root
    build script, ``buildSrc`` and any build the root settings file composes in
    with ``includeBuild`` (``build-logic``), never a module's own script: one app signing its jar
    says nothing about its siblings.
    """
    if any(_publish_task(arguments) for arguments in ci_command_arguments(facts, _GRADLE_RUN)):
        return True
    logic = _build_logic_roots(facts)
    return any(
        _names_release(facts, d, names)
        for d, names in facts.tree.items()
        if _build_logic(d) and (d == "" or _innermost(d, logic) is not None)
    )


def _build_logic_roots(facts: BuildFacts) -> dict[str, str]:
    """``buildSrc`` and every build the root settings file composes in with ``includeBuild``."""
    from repowise.core.ingestion.resolvers.jvm_gradle import included_builds

    text = "".join(facts.read("", n) or "" for n in ("settings.gradle", "settings.gradle.kts"))
    roots = [posixpath.normpath(d.removeprefix("./")) for d in included_builds(text)] + ["buildSrc"]
    return {d: d for d in roots if d in facts.tree}


def _maven_build_releases(facts: BuildFacts) -> bool:
    """Whether CI uploads the root Maven build, where its poms need not show it: the
    repository to deploy to may stand in a parent from elsewhere or on the command line.

    Ceiling: a run of a few modules (``-pl``) or from another folder (``cd``) is not told apart
    by module: the first counts for none, the second for the root build.
    """
    return any(_deploy_goal(arguments) for arguments in ci_command_arguments(facts, _MAVEN_RUN))


def _deploy_goal(arguments: str) -> bool:
    """Whether a Maven command line uploads every module of the root build."""
    words = _words(arguments)
    values = {at + 1 for at, word in enumerate(words) if word in _MAVEN_VALUE_OPTIONS}
    return any(
        word in _MAVEN_RELEASE_GOALS and at not in values for at, word in enumerate(words)
    ) and not any(_MAVEN_SCOPED_RUN.match(word) or _MAVEN_SKIPS_RUN.match(word) for word in words)


def _words(arguments: str) -> list[str]:
    """The words of one command, up to a comment or the next command, unquoted.
    A quoted value holding spaces is prose or a list, so it is kept as one plain word."""

    def unquoted(match: re.Match[str]) -> str:
        value = match.group(1) or match.group(2) or ""
        return "quoted" if re.search(r"\s", value) else value

    return re.split(r"\s(?:#|//)|&&|\|\||[;|]", _QUOTED.sub(unquoted, arguments))[0].split()


def _publish_task(arguments: str) -> bool:
    """Whether a Gradle command line runs a build-wide publishing task of the root build."""
    words = arguments.partition(" #")[0].split()
    if _GRADLE_NO_RELEASE_OPTIONS.intersection(words):
        return False
    excluded = {word for before, word in pairwise(words) if before in _GRADLE_EXCLUDE_OPTIONS}
    return any(
        # ``publishToSonatype``, a repository plugin's own (``artifactoryPublish``), or
        # the task of Gradle's older ``maven`` plugin.
        (word.startswith("publish") or word.endswith("Publish") or word == "uploadArchives")
        and word not in excluded
        # A ``:client:publish`` task is that project's own; its script says whether it ships.
        and ":" not in word
        and not word.endswith(("MavenLocal", "MavenLocalRepository"))
        for word in words
    )


def _names_release(facts: BuildFacts, rel_dir: str, names: frozenset[str]) -> bool:
    from repowise.core.ingestion.resolvers.jvm_gradle import (
        plugins_in_script,
        strip_gradle_comments,
    )

    for name in names:
        text = facts.read(rel_dir, name) if name.endswith(_GRADLE_SCRIPT_SUFFIXES) else None
        if not text:
            continue
        code = _GRADLE_SEPARATOR_RE.sub(".", _URL_RE.sub("", strip_gradle_comments(text))).lower()
        if any(token in code for token in _GRADLE_RELEASE_TOKENS) or "signing" in plugins_in_script(text):
            return True
    return False


def jvm_deployed_modules(facts: BuildFacts) -> frozenset[str]:
    """Every Maven or Gradle module dir whose build packages an application or a war.

    A fixture or example module is left out: it is not what the repository ships.
    """
    # Deferred: code_origin reads the language registry, which imports analysis.
    from repowise.core.code_origin import path_origin

    return frozenset(
        d
        for builds in facts.jvm_builds
        for d, build in builds.items()
        if build.deployed and path_origin(f"{d}/Module") == "production"
    )


# --- Python -----------------------------------------------------------------


def _python_distribution(data: dict[str, Any], names: frozenset[str]) -> str | None:
    """The distribution's name, unless the project says it ships none."""
    from repowise.core.workspace.code_api import toml_table

    name = toml_table(data, "project").get("name") or toml_table(data, "tool", "poetry").get("name")
    if not isinstance(name, str) or not name or _python_unpackaged(data, names):
        return None
    return name


def _python_unpackaged(data: dict[str, Any], names: frozenset[str]) -> bool:
    """No build backend (an app's pyproject), an opt-out, or a Django site."""
    from repowise.core.workspace.code_api import toml_table

    classifiers = toml_table(data, "project").get("classifiers")
    return (
        not toml_table(data, "build-system")
        or toml_table(data, "tool", "poetry").get("package-mode") is False
        or toml_table(data, "tool", "uv").get("package") is False
        or (isinstance(classifiers, list) and "Private :: Do Not Upload" in classifiers)
        or "manage.py" in names
    )


def _python_package_dirs(
    facts: BuildFacts, rel_dir: str, data: dict[str, Any], name: str
) -> list[str]:
    """The import packages a distribution ships: declared, else the module its
    name spells, in ``src/`` or beside the manifest."""
    from repowise.core.workspace.code_api import pypi_package_dirs

    module = name.replace("-", "_").replace(".", "_")
    # A name that is already lower case spells the same dir twice.
    guess = list(dict.fromkeys([f"src/{module}", module, f"src/{module.lower()}", module.lower()]))
    declared = pypi_package_dirs(data)
    if declared:
        existing = [d for d in (_join(rel_dir, c) for c in declared) if d in facts.tree]
        if existing:
            return existing
        # The declared directories are stale, so the name guess stays the
        # fallback rather than leaving the project unread.
    return [d for d in (_join(rel_dir, c) for c in guess) if d in facts.tree]


def _private_name(name: str) -> bool:
    return name.startswith("_") and not name.startswith("__")


def _python_private(facts: BuildFacts, package_dir: str) -> dict[str, None]:
    """Modules and subpackages under *package_dir* named as private."""
    out: dict[str, None] = {}
    for rel_dir, names in facts.tree.items():
        if rel_dir != package_dir and not rel_dir.startswith(f"{package_dir}/"):
            continue
        if rel_dir != package_dir and _private_name(PurePosixPath(rel_dir).name):
            out[rel_dir] = None
        out.update(
            {
                _join(rel_dir, n): None
                for n in names
                if n.endswith((".py", ".pyi")) and _private_name(n)
            }
        )
    return out


def python_published(facts: BuildFacts) -> dict[str, str | None]:
    """Every ``pyproject.toml`` dir, with the packages it ships mapped to its name."""
    out: dict[str, str | None] = {}
    for rel_dir in _dirs_with(facts, "pyproject.toml"):
        data = _toml(facts.read(rel_dir, "pyproject.toml"), posixpath.join(rel_dir, "pyproject.toml"))
        out[rel_dir] = None
        name = _python_distribution(data, facts.tree.get(rel_dir, frozenset()))
        if name is None:
            continue
        for package_dir in _python_package_dirs(facts, rel_dir, data, name):
            out[package_dir] = name
            out.update(_python_private(facts, package_dir))
    return out


# --- TypeScript / JavaScript ------------------------------------------------

#: Fields only a package meant for import declares. A bare ``main`` is not one
#: (a server or an Electron app names its start file there) unless the
#: manifest also says what it uploads (``files``, ``publishConfig``).
_NPM_LIBRARY_KEYS = ("exports", "module", "types", "typings")
_NPM_UPLOAD_KEYS = ("files", "publishConfig")


def _npm_ships(data: dict[str, Any]) -> bool:
    if data.get("private") is True:
        return False
    if any(data.get(k) for k in _NPM_LIBRARY_KEYS):
        return True
    return bool(data.get("main")) and any(data.get(k) for k in _NPM_UPLOAD_KEYS)


def npm_published(facts: BuildFacts) -> dict[str, str | None]:
    """Every named ``package.json`` dir, mapped to its name when it is a library."""
    out: dict[str, str | None] = {}
    for rel_dir in _dirs_with(facts, "package.json"):
        try:
            data = load_json(
                facts.read(rel_dir, "package.json") or "", posixpath.join(rel_dir, "package.json")
            )
        except ValueError:
            continue
        name = data.get("name") if isinstance(data, dict) else None
        if not isinstance(name, str) or not name:
            continue  # a nameless manifest (``{"type": "module"}``) is no package
        out[rel_dir] = name if _npm_ships(data) else None
    return out


# --- C / C++ ----------------------------------------------------------------

#: Keywords that end the target list of ``install(TARGETS a b ...)``.
_CMAKE_INSTALL_KEYWORDS = frozenset(
    {
        "EXPORT",
        "RUNTIME",
        "LIBRARY",
        "ARCHIVE",
        "OBJECTS",
        "FRAMEWORK",
        "BUNDLE",
        "PUBLIC_HEADER",
        "PRIVATE_HEADER",
        "RESOURCE",
        "FILE_SET",
        "CXX_MODULES_BMI",
        "INCLUDES",
        "DESTINATION",
        "COMPONENT",
        "PERMISSIONS",
        "CONFIGURATIONS",
        "OPTIONAL",
        "EXCLUDE_FROM_ALL",
        "NAMELINK_ONLY",
        "NAMELINK_SKIP",
        "NAMELINK_COMPONENT",
        "RUNTIME_DEPENDENCIES",
        "RUNTIME_DEPENDENCY_SET",
    }
)


#: A build that keeps symbols out of the library unless an export macro marks them.
_CMAKE_HIDDEN_VISIBILITY_RE = re.compile(r"VISIBILITY_PRESET\s+\"?hidden|-fvisibility=hidden")


def cmake_published(facts: BuildFacts) -> dict[str, str | None]:
    """Every ``CMakeLists.txt`` dir that declares a target, mapped to its installed library or None.

    A ``CMakeLists.txt`` declaring no target of its own (one that only adds
    sources or settings) is left out, so its files belong to the enclosing
    project. A build that hides symbols by default (``VISIBILITY_PRESET
    hidden``, ``-fvisibility=hidden``), there or in an enclosing
    ``CMakeLists.txt``, exports only what its export macro marks, which the
    graph already reads, so it publishes nothing here.

    Ceilings: names are matched as written, so ``add_library(${LIB})`` pairs
    with ``install(TARGETS ${LIB})`` but not with the expanded name; every
    ``if()`` branch counts. CMake only: a Meson, Bazel or Makefile build
    declares nothing here yet.
    """
    # Deferred: the ingestion package imports analysis modules at load time.
    from repowise.core.ingestion.external_systems.cmake import _scan_commands, _strip_comments

    libraries: dict[str, list[str]] = {}
    installed: set[str] = set()
    hidden: set[str] = set()
    for rel_dir in _dirs_with(facts, "CMakeLists.txt"):
        text = _strip_comments(facts.read(rel_dir, "CMakeLists.txt") or "")
        if _CMAKE_HIDDEN_VISIBILITY_RE.search(text):
            hidden.add(rel_dir)
        commands = _scan_commands(text)
        if any(c.name in ("add_library", "add_executable") for c in commands):
            libraries[rel_dir] = _built_libraries(commands)
        installed.update(_installed_targets(commands))
    return {
        rel_dir: None
        if hidden.intersection(_self_and_parents(rel_dir))
        else next((name for name in names if name in installed), None)
        for rel_dir, names in libraries.items()
    }


def _built_libraries(commands: list[Any]) -> list[str]:
    """The libraries ``add_library`` builds; an ``ALIAS`` or ``IMPORTED`` one builds nothing."""
    return [
        c.args[0]
        for c in commands
        if c.name == "add_library"
        and c.args
        and not {"ALIAS", "IMPORTED"} & {a.upper() for a in c.args[1:3]}
    ]


def _installed_targets(commands: list[Any]) -> Iterator[str]:
    """The target names each ``install(TARGETS a b ...)`` lists."""
    for c in commands:
        if c.name != "install" or not c.args or c.args[0].upper() != "TARGETS":
            continue
        for arg in c.args[1:]:
            if arg in _CMAKE_INSTALL_KEYWORDS:
                break
            yield arg


#: Language -> reader of the build files that declare a published package.
#: A language without an entry has no published-surface rule yet.
PUBLISHED_ROOTS: dict[str, Callable[[BuildFacts], Mapping[str, str | None]]] = {
    "csharp": dotnet_published,
    "vbnet": dotnet_published,
    "go": go_published,
    "rust": cargo_published,
    "java": jvm_published,
    "kotlin": jvm_published,
    "python": python_published,
    "typescript": npm_published,
    "javascript": npm_published,
    "c": cmake_published,
    "cpp": cmake_published,
}


#: Language -> reader of the applications whose build publishes them too. What one
#: declares is rarely used from outside, so it stays a finding, but not a sure one.
PUBLISHED_APPS: dict[str, Callable[[BuildFacts], Mapping[str, str | None]]] = {
    "java": jvm_published_apps,
    "kotlin": jvm_published_apps,
}


def package_of(path: str, roots: Mapping[str, str | None]) -> str | None:
    """The package of the innermost project enclosing *path*, if it ships one.

    *path* itself is looked up first, so a reader can mark one file private.
    """
    key = _innermost(path, roots)
    return None if key is None else roots[key]

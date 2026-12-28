"""Gradle projects from the resolver's :class:`JvmGradleIndex`.

A project's files are the indexed files under its source-set directories,
which may sit outside the project (``srcDirs("../shared/src")``). Deps are
the ``project(":x")`` arguments of configuration calls in the project's build
script (``implementation(project(":core"))``, ``api project(':api')``,
``"kspTest"(project(":codegen"))``). The root project is a unit whenever it
has a build script, also when settings lists modules, which is when the
resolver's index leaves it out: that index feeds source-set and publishing
stamps, and a root aggregator's script configures its subprojects
(``allprojects { ... }``), so its guesses must not become the root's own.
An edge declared inside a property-gated branch
(``when (testMode) { KSP -> "kspTest"(project(":x")) }``) is kept: an edge
any build mode declares counts, and a static reader does not evaluate
properties.
A settings script may rename its projects
(``rootProject.children.each { it.name = "acme-${it.name}" }``), and build
scripts then refer to the new names. Units keep the path settings includes
them under; a reference to a declared new name is the unit it renames, when
exactly one fits.
Facts are the Java level and Spring versions the project's build script
declares (:class:`~repowise.core.ingestion.external_systems.gradle.DeclaredJvmVersions`).
Ceiling: type-safe accessors (``projects.core``) and dependencies added by a
convention plugin are not read; reading Gradle's own model export is the
upgrade path. So are new names computed from anything but literals, the
root project's name and the project's own.
"""

from __future__ import annotations

import posixpath
import re
from collections import defaultdict
from collections.abc import Callable, Iterable
from pathlib import Path

from repowise.core.build_units.adapters import Found
from repowise.core.build_units.model import BuildUnit, UnitFacts
from repowise.core.ingestion.external_systems.gradle import DeclaredJvmVersions
from repowise.core.ingestion.resolvers.context import ResolverContext
from repowise.core.ingestion.resolvers.jvm_gradle import (
    JvmGradleProject,
    _read_build_script,
    get_or_build_jvm_gradle_index,
    strip_gradle_comments,
)

# ``<configuration>(project(":x"))``, ``<configuration> project(path: ':x')``,
# or a configuration named by a string (``"kspTest"(project(":x"))``). A bare
# ``project(":x") { ... }`` configures a project and is no dependency.
_PROJECT_DEP_RE = re.compile(
    r"""(?<![\w.])(?:[a-z]\w*|"[a-z]\w*"|'[a-z]\w*')\s*(?:\(\s*|\s+)"""
    r"""project\s*\(\s*(?:path\s*[:=]\s*)?["'](:[^"']*)["']"""
)
# ``it.name = "acme-${it.name}"``, ``project(':x').name = 'y'``: who is renamed
# and the text joined with ``+`` that names it.
_TERM = r"""(?:"[^"\n]*"|'[^'\n]*'|[A-Za-z_][\w.]*)"""
_RENAME_RE = re.compile(
    rf"""(?:\bproject\s*\(\s*["'](?P<path>:[^"']+)["']\s*\)|(?<![\w.])(?P<var>\w+))"""
    rf"""\s*\.\s*name\s*=\s*(?P<value>{_TERM}(?:\s*\+\s*{_TERM})*)"""
    r"""(?=[ \t]*(?:[;}\n]|$))"""
)
_VALUE_PART_RE = re.compile(
    r"""'(?P<literal>[^'\n]*)'|"(?P<text>[^"\n]*)"|(?P<ref>[A-Za-z_][\w.]*)"""
)
# ``$it.name`` reads the property in Groovy, and is ``$it`` then text in Kotlin.
_INTERPOLATION_RE = {
    ".gradle": re.compile(r"\$\{([^}$]*)\}|\$([A-Za-z_][\w.]*)"),
    ".kts": re.compile(r"\$\{([^}$]*)\}|\$([A-Za-z_]\w*)"),
}
_MAX_LOOPS = 6
_BUILD_SCRIPTS = ("build.gradle.kts", "build.gradle")
_SETTINGS = ("settings.gradle.kts", "settings.gradle")


def _project_path(project: JvmGradleProject) -> str:
    """Gradle's own project path: ``:`` for the root, ``:app:core`` for a module."""
    return ":" if project.id == "<root>" else f":{project.id}"


def _manifest(repo: Path, root: str) -> str:
    """The project's build script, else the settings script that declares it, else ``""``."""
    for name in _BUILD_SCRIPTS:
        if (repo / root / name).is_file():
            return f"{root}/{name}" if root else name
    return next((name for name in _SETTINGS if (repo / name).is_file()), "")


def _src_dirs(project: JvmGradleProject) -> set[str]:
    """Repo-relative source-set directories of *project* that sit inside the repo."""
    root = project.root_dir
    dirs = {
        posixpath.normpath(f"{root}/{src}" if root else src)
        for source_set in project.source_sets.values()
        for src in source_set.src_dirs
    }
    return {d for d in dirs if d != ".." and not d.startswith("../")}


def _name_text(value: str, names: dict[str, str], interpolation: re.Pattern[str]) -> str | None:
    """The string *value* builds, ``None`` when it uses a name not in *names*."""
    text = ""
    for part in _VALUE_PART_RE.finditer(value):
        if part["literal"] is not None:
            text += part["literal"]
            continue
        written = part["text"] if part["text"] is not None else f"${{{part['ref']}}}"
        used = [(a or b).strip() for a, b in interpolation.findall(written)]
        if any(name not in names for name in used):
            return None
        text += interpolation.sub(lambda m: names[(m[1] or m[2]).strip()], written)
    return text


def _declared_names(repo: Path) -> tuple[dict[str, str], set[tuple[str, str]]]:
    """``(project path -> its new name, {(text before, text after) a project's own name})``."""
    explicit: dict[str, str] = {}
    patterns: set[tuple[str, str]] = set()
    loops = 0
    for file in _SETTINGS:
        if not (repo / file).is_file():
            continue
        settings = strip_gradle_comments((repo / file).read_text(encoding="utf-8", errors="ignore"))
        interpolation = _INTERPOLATION_RE[Path(file).suffix]
        root_name: dict[str, str] = {}
        for rename in _RENAME_RE.finditer(settings):
            path, var = rename["path"], rename["var"]
            own = {} if path else {f"{var}.name": "\0"}
            name = _name_text(rename["value"], root_name | own, interpolation)
            if name is None:
                continue
            if var == "rootProject":
                root_name = {"rootProject.name": name}
            elif path:
                explicit[path] = name
            elif name.count("\0") == 1 and name != "\0":
                before, after = name.split("\0")
                # A loop may rename what one above it already renamed.
                if loops < _MAX_LOOPS:
                    patterns |= {(before + b, a + after) for b, a in patterns - {(before, after)}}
                    patterns.add((before, after))
                loops += 1
    # Every loop can double the names a project may have: past a few, none is read.
    return explicit, patterns if loops <= _MAX_LOOPS else set()


def _project_reader(repo: Path, paths: Iterable[str]) -> Callable[[str], str]:
    """A function from a project path a build script writes to the path settings
    includes that project under; a path no single project fits comes back as written.

    Which projects a loop renames is not evaluated, so every declared pattern is
    tried on every project.
    """
    explicit, patterns = _declared_names(repo)
    if not explicit and not patterns:
        return lambda written: written
    known = set(paths)
    children: dict[str, set[str]] = defaultdict(set)
    for path in known | set(explicit):
        above = ""
        for step in path.split(":")[1:]:
            children[above].add(step)
            above = f"{above}:{step}"

    def fits(above: str, step: str, written: str) -> bool:
        new_name = explicit.get(f"{above}:{step}")
        if new_name is not None:
            return written == new_name
        return written == step or any(written == f"{b}{step}{a}" for b, a in patterns)

    def read(written: str) -> str:
        if written in known and written not in explicit:
            return written
        found = {""}
        for name in written.split(":")[1:]:
            found = {
                f"{above}:{step}"
                for above in found
                for step in children[above]
                if fits(above, step, name)
            }
        return found.pop() if len(found) == 1 else written

    return read


def _unit(
    project_path: str,
    root: str,
    repo: Path,
    versions: DeclaredJvmVersions,
    project: Callable[[str], str],
) -> BuildUnit:
    """The unit of one project; *project* reads the path a script refers to a project by."""
    script = _read_build_script(repo / root)
    java, frameworks = versions.read(repo / root)
    return BuildUnit(
        id=f"gradle:{project_path}",
        ecosystem="gradle",
        name=project_path.rsplit(":", 1)[-1] or ":",
        root=root,
        manifest=_manifest(repo, root),
        source="gradle",
        deps=tuple({f"gradle:{project(path)}" for path in _PROJECT_DEP_RE.findall(script)}),
        facts=UnitFacts(runtimes=(java,) if java else (), frameworks=frameworks),
    )


def _listed_files(projects: list[JvmGradleProject], paths: tuple[str, ...]) -> list[list[str]]:
    """Each project's indexed files under its source-set directories, in *projects* order."""
    by_src_dir: dict[str, list[int]] = {}
    for i, project in enumerate(projects):
        for src_dir in _src_dirs(project):
            by_src_dir.setdefault(src_dir, []).append(i)
    # One pass over the paths: each file looks up the directories above it.
    listed: list[list[str]] = [[] for _ in projects]
    for path in paths:
        parts = path.split("/")
        dirs = ("/".join(parts[:depth]) for depth in range(1, len(parts)))
        for i in {i for d in dirs for i in by_src_dir.get(d, ())}:
            listed[i].append(path)
    return listed


def units(ctx: ResolverContext) -> Found:
    if ctx.repo_path is None:
        return Found([])
    index = get_or_build_jvm_gradle_index(ctx)
    # A projectDir override can point outside the repo; such a project is no unit here.
    projects = [p for p in index.projects.values() if not p.root_dir.startswith("../")]
    if not projects:
        return Found([])

    listed = _listed_files(projects, ctx.sorted_paths)
    versions = DeclaredJvmVersions(ctx.repo_path)
    paths = [_project_path(project) for project in projects]
    project_at = _project_reader(ctx.repo_path, paths)
    claims = [
        (_unit(path, project.root_dir, ctx.repo_path, versions, project_at), tuple(files))
        for path, project, files in zip(paths, projects, listed, strict=True)
    ]
    has_root_script = any((ctx.repo_path / name).is_file() for name in _BUILD_SCRIPTS)
    if has_root_script and all(project.root_dir for project in projects):
        claims.append((_unit(":", "", ctx.repo_path, versions, project_at), ()))
    # The settings script was read and is no unit of its own.
    ruled_out = frozenset(name for name in _SETTINGS if (ctx.repo_path / name).is_file())
    return Found(claims, ruled_out)

"""What a C# file and its project import: ``using`` directives and MSBuild items.

One directive or item brings in a namespace, a type's static members or an
alias. :mod:`.type_scope` looks names up in the result.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import NamedTuple

from ....ids import is_external
from ...models import Import
from ...type_names import strip_type_arguments, type_argument_count
from .global_usings import sdk_implicit_usings
from .index import DotNetProjectIndex
from .msbuild import (
    MSBuildProject,
    SharedProps,
    SharedUsings,
    effective_properties,
    shared_build_usings,
)

_TARGET_FRAMEWORKS = ("targetframework", "targetframeworks", "targetframeworkversion")


@dataclass(frozen=True)
class Usings:
    """What the ``using`` directives of one namespace declaration, or of the file, import."""

    namespaces: tuple[str, ...] = ()
    #: Alias to the namespace or type it stands for, empty when two directives
    #: (the arms of an ``#if``) give it different ones.
    aliases: dict[str, str] = field(default_factory=dict)
    #: The types ``using static`` names.
    statics: tuple[str, ...] = ()

    def merged(self, other: Usings) -> Usings:
        return Usings(
            tuple(dict.fromkeys((*self.namespaces, *other.namespaces))),
            {**other.aliases, **self.aliases},
            tuple(dict.fromkeys((*self.statics, *other.statics))),
        )


class Directive(NamedTuple):
    """One ``using`` directive; *alias* is empty for a plain one."""

    line: int
    #: The namespace or type, a generic one with its arity (``List`1``).
    target: str
    alias: str
    static: bool
    #: The ``external:`` node the directive made, if any.
    node: str

    @property
    def names_type(self) -> bool:
        return bool(self.alias or self.static)


@dataclass(frozen=True)
class ProjectImports:
    """What a project gives every one of its files."""

    usings: Usings = field(default_factory=Usings)
    #: Import target to the ``external:`` node a ``global using`` of it made.
    nodes: dict[str, str] = field(default_factory=dict)
    packages: frozenset[str] = frozenset()
    target_frameworks: tuple[str, ...] = ()


def read_directive(imp: Import) -> Directive | None:
    """The directive *imp* was read from, None for one that names no plain type
    or namespace (``using Pair = (int, int);``)."""
    if not imp.bindings or imp.line is None:
        return None
    binding = imp.bindings[0]
    target = "".join(imp.module_path.split())
    if count := type_argument_count(target):
        target = f"{strip_type_arguments(target)}`{count}"
    if not _is_plain(target):
        return None
    alias = binding.local_name if binding.is_module_alias else ""
    node = imp.resolved_file or ""
    return Directive(
        imp.line, target, alias, binding.is_static_import, node if is_external(node) else ""
    )


def _is_plain(target: str) -> bool:
    """Whether *target* is a dotted name, its generic arity aside."""
    name, _, arity = target.removeprefix("global::").partition("`")
    return all(part.isidentifier() for part in name.split(".")) and (arity.isdigit() or not arity)


def _only_plain(targets: set[str]) -> str:
    """The one plain name in *targets*, else ``""``, an alias that is not read."""
    target = next(iter(targets)) if len(targets) == 1 else ""
    return target.removeprefix("global::") if _is_plain(target) else ""


def usings_of(directives: Iterable[Directive]) -> Usings:
    directives = list(directives)
    aliases: dict[str, str] = {}
    for directive in directives:
        if directive.alias:
            held = aliases.setdefault(directive.alias, directive.target)
            if held != directive.target:
                aliases[directive.alias] = ""
    return Usings(
        tuple(dict.fromkeys(d.target for d in directives if not d.names_type)),
        aliases,
        tuple(dict.fromkeys(d.target for d in directives if d.static)),
    )


def nodes_of(directives: Iterable[Directive]) -> dict[str, str]:
    return {d.target: d.node for d in directives if d.node}


def absolute_target(target: str, around: str, declares: Callable[[str, str], bool]) -> str:
    """*target* from the global namespace: a ``using`` inside ``namespace A.B``
    may name ``A.B.C`` as ``C``, when *declares* finds ``C`` in ``A.B``."""
    if target.startswith("global::"):
        return target.removeprefix("global::")
    head = target.partition(".")[0]
    while around:
        if declares(around, head):
            return f"{around}.{target}"
        around = around.rpartition(".")[0]
    return target


def project_imports(
    index: DotNetProjectIndex, imports: Iterable[tuple[str, Sequence[Import]]]
) -> dict[Path, ProjectImports]:
    """Per project file, what it imports for all of its files. *imports* is each
    C# file's path in the repo and its imports, read for ``global using``."""
    written: dict[Path, list[Directive]] = {}
    for path, found in imports:
        shared = [i for i in found if i.bindings and i.bindings[0].is_global]
        csproj = index.file_to_project.get(index.repo_path / path) if shared else None
        if csproj is not None:
            directives = (read_directive(i) for i in shared)
            written.setdefault(csproj, []).extend(
                d._replace(target=d.target.removeprefix("global::"))
                for d in directives
                if d is not None
            )
    props: SharedProps = {}
    shared_usings: SharedUsings = {}
    out = {}
    for csproj, project in index.projects.items():
        own = written.get(csproj, ())
        properties = effective_properties(project, index.repo_path, props)
        items = shared_build_usings(project, index.repo_path, shared_usings)
        out[csproj] = ProjectImports(
            usings_of(own).merged(_msbuild_usings(project, properties, items)),
            nodes_of(own),
            frozenset(project.package_references),
            _target_frameworks(properties),
        )
    return out


def _target_frameworks(properties: dict[str, str]) -> tuple[str, ...]:
    """The literal target frameworks *properties* set."""
    value = next((properties[name] for name in _TARGET_FRAMEWORKS if properties.get(name)), "")
    return tuple(tfm for tfm in value.split(";") if tfm)


def _msbuild_usings(
    project: MSBuildProject, properties: dict[str, str], shared: Iterable[str]
) -> Usings:
    """The usings of the project's SDK, its ``<Using>`` items and those of *shared* build files."""
    special = project.static_usings.union(*project.using_aliases.values())
    namespaces = set(shared) | (project.project_usings - special)
    namespaces |= sdk_implicit_usings(project.sdk, properties)
    return Usings(
        tuple(sorted(namespaces - project.removed_usings)),
        {alias: _only_plain(targets) for alias, targets in project.using_aliases.items()},
        tuple(sorted(project.static_usings)),
    )

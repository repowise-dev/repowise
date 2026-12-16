"""Java import resolution with package fan-out and wildcard expansion.

Resolves Java imports to repo-relative file paths using the
:class:`JvmWorkspaceIndex` for package-aware resolution.

Handles:
- ``import com.foo.Bar`` → file(s) defining ``Bar`` in package ``com.foo``
- ``import com.foo.*`` → all files in package ``com.foo``
- ``import static com.foo.Bar.*`` → file(s) defining ``Bar``
- ``java.lang.*`` filtering (no edges for builtin types)
- Cross-language resolution (Java importing Kotlin and vice versa)
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import TYPE_CHECKING

from ..external_calls import BoundType
from ..models import Import
from .jvm_gradle import resolve_via_jvm_gradle_index
from .jvm_workspace import JAVA_LANG_IMPLICIT_TYPES, classify_jvm_import, get_or_build_jvm_index

if TYPE_CHECKING:
    from .context import ResolverContext

_STATIC_IMPORT = re.compile(r"\s*import\s+static\b")


def resolve_java_import(
    module_path: str, importer_path: str, ctx: ResolverContext
) -> str | None:
    """Resolve a Java import to a single representative repo-relative file.

    For the graph builder's fan-out path, use :func:`resolve_java_import_all`
    which returns all target files.
    """
    targets = resolve_java_import_all(module_path, importer_path, ctx)
    return targets[0] if targets else None


def resolve_java_import_all(
    module_path: str, importer_path: str, ctx: ResolverContext
) -> tuple[str, ...]:
    """Resolve a Java import to all matching repo-relative file paths.

    Returns a tuple of repo-relative paths (potentially multiple for
    wildcard imports and package fan-out). External packages resolve
    to a single ``external:`` node.
    """
    if not module_path:
        return ()

    jvm_index = get_or_build_jvm_index(ctx)

    # Filter JDK namespaces (java./javax./jdk.) and bare java.lang types
    namespace_class = classify_jvm_import(module_path)
    if namespace_class == "stdlib" or jvm_index.is_java_lang(module_path):
        return ()

    parts = module_path.split(".")

    # Handle wildcard import: import com.foo.*
    if parts[-1] == "*":
        pkg_fqn = ".".join(parts[:-1])
        if not pkg_fqn:
            return ()
        files = jvm_index.wildcard_expand(pkg_fqn)
        if files:
            return files
        # ``import static com.foo.Bar.*`` — the prefix is a type, not a
        # package: resolve the declaring file(s) of Bar.
        files = jvm_index.files_for_fqn(pkg_fqn) or jvm_index.files_for_member_fqn(pkg_fqn)
        if files:
            return files
        # External package
        return (ctx.add_external_node(module_path),)

    # Try direct FQN resolution first
    files = jvm_index.files_for_fqn(module_path)
    if files:
        return files

    # Static member imports: ``import static com.foo.Bar.CONSTANT`` names
    # a member inside a type — resolve the declaring type instead.
    files = jvm_index.files_for_member_fqn(module_path)
    if files:
        return files

    # Try Gradle index (handles cases where workspace index missed something)
    gradle_match = resolve_via_jvm_gradle_index(module_path, ctx)
    if gradle_match is not None:
        return (gradle_match,)

    # Known-external namespaces (e.g. jakarta.) — exact lookups above get
    # first refusal (the repo may BE that library), but the fuzzy stem /
    # directory fallbacks below must not false-match a local file.
    if namespace_class == "external":
        return (ctx.add_external_node(module_path),)

    # Match on the class name alone, but only among the files of the package
    # the import actually names: a repo-wide match discards the package, so a
    # third-party type binds to any same-named repo class.
    local = parts[-1]
    if len(parts) > 1:
        scoped = jvm_index.file_in_package_by_stem(".".join(parts[:-1]), local)
        if scoped and (scoped.endswith(".java") or scoped.endswith(".kt")):
            return (scoped,)
    else:
        # A single-segment import carries no package to check against.
        result = ctx.stem_lookup(local.lower())
        if result and (result.endswith(".java") or result.endswith(".kt")):
            return (result,)

    # Try matching package path as directory structure
    if len(parts) > 1:
        dir_suffix = "/".join(parts[:-1])
        for p in ctx.sorted_paths:
            if (p.endswith(".java") or p.endswith(".kt")) and dir_suffix in p:
                stem = PurePosixPath(p).stem
                if stem.lower() == local.lower():
                    return (p,)

    # External
    return (ctx.add_external_node(module_path),)


# ---------------------------------------------------------------------------
# External type names (``external_call_sites``)
# ---------------------------------------------------------------------------


def java_package_of(fqn: str) -> str:
    """The package of a dotted Java name: its leading lower-case segments
    (``java.util`` of ``java.util.Map.Entry``). Ceiling: a package segment
    written with a capital is read as a type."""
    parts = fqn.split(".")
    package = []
    for part in parts:
        if not part[:1].islower():
            break
        package.append(part)
    return ".".join(package)


def _outside_repo(imp: Import) -> str | None:
    """The ``external:`` node an import of no repo file made, ``""`` for a JDK
    import (no node), None for an import of repo files."""
    resolved = imp.resolved_file
    if resolved and resolved.startswith("external:"):
        return resolved
    if resolved is None and classify_jvm_import(imp.module_path) == "stdlib":
        return ""
    return None


@dataclass(frozen=True)
class JavaImports:
    """What a Java file's imports of non-repo code bind, by the name the file writes."""

    #: Single-type imports: simple name to the type.
    types: dict[str, BoundType]
    #: Single static imports: member name to ``(declaring type, member)``.
    members: dict[str, tuple[BoundType, str]]
    #: On-demand type imports (``p.*``, ``p.Type.*``), each as a
    #: :class:`BoundType` of what precedes the ``*``.
    wildcards: tuple[BoundType, ...]
    #: Whether a static on-demand import (``import static p.Type.*``) is there:
    #: it brings in member types too, so a wildcard's name is not proven.
    static_wildcard: bool
    #: One row per import statement: ``(line, local name, target, member)``.
    rows: tuple[tuple[int, str, BoundType, str], ...]


def java_imports(imports: list[Import]) -> JavaImports:
    """The non-repo imports of a Java file, read off its parsed statements.

    A name two static imports of different types bind is left out of
    ``members``: overload resolution, not read here, picks between them. A
    ``java.lang.*`` import adds nothing to the implicit one.
    """
    types: dict[str, BoundType] = {}
    statics: dict[str, set[BoundType]] = {}
    wildcards: list[BoundType] = []
    static_wildcard = False
    rows: list[tuple[int, str, BoundType, str]] = []
    for imp in imports:
        node = _outside_repo(imp)
        if node is None or imp.line is None:
            continue
        static = _STATIC_IMPORT.match(imp.raw_statement) is not None
        path, _, last = imp.module_path.rpartition(".")
        binding = "wildcard" if last == "*" else "explicit"
        fqn = imp.module_path if binding == "explicit" and not static else path
        target = BoundType(fqn, java_package_of(fqn), binding, node)
        rows.append((imp.line, last, target, last if static and last != "*" else ""))
        if last == "*":
            if static:
                static_wildcard = True
            elif path != "java.lang":
                wildcards.append(target)
        elif static:
            statics.setdefault(last, set()).add(target)
        else:
            types[last] = target
    members = {name: (next(iter(t)), name) for name, t in statics.items() if len(t) == 1}
    return JavaImports(types, members, tuple(wildcards), static_wildcard, tuple(rows))


def bind_java_type_name(written: str, imports: JavaImports) -> BoundType | None:
    """The non-repo type a Java file means by *written*, or None.

    Bound, in Java's order, through a single-type import, ``java.lang``, or the
    one on-demand import of a non-repo package (two leave it ambiguous). A name
    written in full (``javax.persistence.Query``) is its own name. The caller
    has already ruled out a repo type of the name in scope, which wins over
    all of these. ``Map.Entry`` binds ``Map`` and keeps the rest. An
    all-capitals name a static import binds is a constant, never a type.
    Ceiling: a capitalised static method (``import static Expect.That``) reads
    as the member type its name could be, and a type no indexed file declares (a
    generated one) reads as the wildcard's.
    """
    head, _, rest = written.partition(".")
    tail = f".{rest}" if rest else ""
    if head[:1].islower():
        package = java_package_of(written)
        if not package or package == written:
            return None
        return BoundType(written, package, "qualified", "")
    found = imports.types.get(head)
    if found is not None:
        return found._replace(fqn=found.fqn + tail)
    # ``import static java.util.Map.Entry`` imports the member type too.
    member = imports.members.get(head)
    if member is not None:
        if head.isupper() or not head[:1].isupper():
            return None
        return member[0]._replace(fqn=f"{member[0].fqn}.{written}")
    if head in JAVA_LANG_IMPLICIT_TYPES:
        return BoundType(f"java.lang.{written}", "java.lang", "implicit", "")
    if len(imports.wildcards) == 1 and not imports.static_wildcard:
        package = imports.wildcards[0]
        return package._replace(fqn=f"{package.fqn}.{written}")
    return None

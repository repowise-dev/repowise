"""Cohesion edges — file links that assert co-membership, not dependency.

Several languages let a file reference a sibling's declarations with no import
statement at all: Go package siblings, JVM same-package classes, C#
same-namespace types and ``partial`` fragments, Swift same-module files, and the
C/C++ header/implementation pair. Resolver passes synthesise file-level edges for
those relationships so reachability, dead-code, and orphan detection see cohesive
code as connected rather than as a field of isolated nodes.

Those edges are right for reachability and wrong for cycle detection. A Go
package is one compilation unit: its files cannot depend on each other, because
there is no edge to cut and no build order to break. Feed the synthesised edges
to a strongly-connected-component pass and every cohesive package becomes a
fabricated import cycle — and the C++ header pair, emitted in both directions by
construction, fabricates a two-file cycle for every ``foo.h`` / ``foo.c`` in the
repo.

So the split is: keep cohesion edges in the graph, where reachability needs them,
and drop them at the cycle boundary only. Every synthesising pass already stamps
``hint_source``; this module turns that stamp into the predicate
:mod:`.cycles` applies. A new language pass joins by adding its hint to
:data:`COHESION_HINTS` — there is no per-language cycle logic to write.
"""

from __future__ import annotations

from typing import Any, Literal

#: Hint stamped on an edge between two files of one package / build target.
SAME_PACKAGE_HINT = "same_package"

#: Hint stamped on an edge to a type declared in the file's own namespace
#: (C#, VB.NET, PHP), where the language needs no import to name it.
SAME_NAMESPACE_HINT = "same_namespace"

#: Hint stamped on a PHP edge whose only evidence is a class name inside a
#: comment or docblock (``@param \App\Foo $x``). A docblock type keeps its
#: target reachable, but no code depends on it, so it cannot close a cycle.
DOC_COMMENT_HINT = "doc_comment"

#: Hint stamped on a parent module's edge to a child it declares (Rust
#: ``mod child;``). The declaration places the child in the module tree; it uses
#: nothing from it, so the child importing its parent is not a cycle. Any real
#: import or type use between the same two files withdraws the hint
#: (:func:`withdraw_weak_hint`).
MODULE_DECLARATION_HINT = "module_declaration"

#: Hint stamped on a Java, Kotlin or C# ``type_use`` edge whose every type name
#: the source file declares itself (two classes that each nest a ``Node``, an
#: ``expect``/``actual`` pair). The language binds those names to the file's own
#: declaration, so the edge depends on nothing in its target.
OWN_TYPE_NAME_HINT = "own_type_name"

#: Hint stamped on a ``type_use`` edge whose target was found by the type's name
#: alone: nothing in the source file says the name comes from there. It may keep
#: a target reachable, but a library's ``Path`` must not tie a file to
#: ``path.rs`` in a loop. A reference the file does spell out withdraws it.
INFERRED_NAME_HINT = "inferred_name"

#: Hint stamped on an edge from a template path (``import(`./langs/${code}.ts`)``)
#: to each file it matches. Any of them may load, so each stays reachable; none
#: is a proven dependency.
TEMPLATE_PATH_HINT = "template_path"

#: Languages whose import statement names a *compilation unit* that is exactly a
#: directory, so a fan-out landing in the importer's own directory landed on its
#: siblings — and a unit cannot depend on itself.
#:
#: Membership is narrow on purpose, because the test the builder applies is a
#: directory comparison and that is only sound where package identity *is* the
#: directory:
#:   * ``go`` — the package is the directory, by language rule; the resolver's
#:     own package index is keyed by directory.
#:   * ``java`` — javac requires a source file's package to match its directory.
#:
#: Deliberately excluded, each of which would make the directory test lie:
#:   * ``c`` / ``cpp`` — the fan-out unit is a CMake/Bazel target, not a
#:     directory. In a flat ``src/`` layout ``foo.c -> bar.h`` is a genuine,
#:     cuttable dependency between unrelated translation units. The real C/C++
#:     cohesion case (a header and its implementation) is already stamped
#:     ``header_source_pair`` by its own pass.
#:   * ``kotlin`` / ``scala`` — ``package`` need not match the directory, so two
#:     same-directory files can sit in different packages and an import between
#:     them is a real dependency.
#:   * ``python`` — its ``_all`` fan-out crosses real module boundaries
#:     (``from pkg import submodule``), so a sibling import is a genuine
#:     dependency and a genuine cycle if it closes one.
UNIT_FANOUT_LANGUAGES: frozenset[str] = frozenset({"go", "java"})

#: ``hint_source`` values marking an edge as intra-compilation-unit cohesion.
#:
#: Deliberately excluded: ``spec_mirror`` (an rspec file genuinely depends on its
#: subject) and ``compile_order`` (F# compilation order is a real dependency, and
#: acyclic by construction). Both are directional dependencies, not co-membership.
COHESION_HINTS: frozenset[str] = frozenset(
    {
        SAME_PACKAGE_HINT,  # JVM siblings; Go/JVM/C++ unit fan-out onto siblings
        SAME_NAMESPACE_HINT,  # C# / VB.NET / PHP same-namespace types
        "global_using",  # C# project-wide global usings
        "same_module",  # Swift SPM target siblings
        "partial_class",  # C# fragments of one partial type
        "header_source_pair",  # C/C++ foo.h <-> foo.c
        DOC_COMMENT_HINT,  # PHP name seen only in a comment: not co-membership,
        # but the same split applies (reachability yes, cycle no)
        MODULE_DECLARATION_HINT,  # Rust parent module declaring its child
        OWN_TYPE_NAME_HINT,  # JVM / C# name the source file declares itself
        INFERRED_NAME_HINT,  # Rust, C/C++, TS: the target only shares the name
        TEMPLATE_PATH_HINT,  # TS / JS: one of the files a computed path may load
    }
)


#: ``hint_source`` values on an edge that records no use of its target: the
#: synthetic reverse of a header pair, fragments of one partial type, a name
#: seen only in a comment, a name the source declares itself, a parent module
#: declaring its child, and a computed path that may load it. The text-scan
#: hints (JVM ``same_package``, ``same_namespace``, ``global_using``,
#: ``same_module``) are left out: there the hinted edge is the only record of a
#: real use.
NON_USE_HINTS: frozenset[str] = frozenset(
    {
        "header_source_pair",
        "partial_class",
        DOC_COMMENT_HINT,
        OWN_TYPE_NAME_HINT,
        MODULE_DECLARATION_HINT,
        TEMPLATE_PATH_HINT,
    }
)


def records_no_use(data: Any, source: str, target: str) -> bool:
    """True if the edge *data* from *source* to *target* records no use of *target*.

    A Go same-package edge joins two files of one package, which import
    nothing from each other; a JVM one is a resolved type reference and counts.
    """
    hint = data.get("hint_source")
    if hint in NON_USE_HINTS:
        return True
    return hint == SAME_PACKAGE_HINT and source.endswith(".go") and target.endswith(".go")


#: ``hint_source`` values on an ``imports`` edge no import statement names: the
#: link was found by package, namespace, build target, naming convention or a
#: fully qualified name in the code.
UNWRITTEN_IMPORT_HINTS: frozenset[str] = NON_USE_HINTS | {
    SAME_PACKAGE_HINT,
    SAME_NAMESPACE_HINT,
    "global_using",
    "same_module",
    "qualified_name",
    "spec_mirror",
    "compile_order",
}


def is_written_import(edge_type: str | None, hint: str | None) -> bool:
    """True if the source file writes this link as an import statement."""
    return edge_type == "imports" and hint not in UNWRITTEN_IMPORT_HINTS


#: How a source file refers to a target: by an import statement, or otherwise.
ReferenceKind = Literal["imports", "uses"]

#: Hints of a link guessed from a name or an order, where no code names the target.
_GUESSED_HINTS: frozenset[str] = frozenset({INFERRED_NAME_HINT, "spec_mirror", "compile_order"})


def reference_kind(
    edge_type: str | None, hint: str | None, source: str, target: str
) -> ReferenceKind | None:
    """How the code of *source* refers to *target*, ``None`` when the link does not
    show that it does: a framework or configuration link, a guess, or no use."""
    if edge_type not in ("imports", "type_use", "reads") or hint in _GUESSED_HINTS:
        return None
    # Files of one Go package are joined without a use, but a type link names the type used.
    named = edge_type == "type_use" and hint == SAME_PACKAGE_HINT
    if not named and records_no_use({"hint_source": hint}, source, target):
        return None
    return "imports" if is_written_import(edge_type, hint) else "uses"


#: Hints that hold only until a real reference shares the edge.
_WEAK_HINTS: frozenset[str] = frozenset({MODULE_DECLARATION_HINT, INFERRED_NAME_HINT})


def withdraw_weak_hint(data: dict[str, Any]) -> None:
    """Drop a declaration or guess hint once a real reference shares the edge."""
    if data.get("hint_source") in _WEAK_HINTS:
        del data["hint_source"]


def is_cohesion_edge(data: Any) -> bool:
    """True if *data* — a graph edge's attribute dict — is a cohesion edge."""
    return data.get("hint_source") in COHESION_HINTS


def cannot_close_cycle(data: Any) -> bool:
    """True if *data* is an edge no runtime import cycle can run through.

    Applied by :func:`~repowise.core.ingestion.cycles.closes_cycle`, which owns
    the edge types. True for cohesion edges, type-only imports, deferred
    (function-local) imports and guarded imports (a ``try`` body with an
    ``except ImportError`` fallback, so the module survives the import failing).
    The edges stay in the graph for reachability and centrality.
    """
    return (
        is_cohesion_edge(data)
        or bool(data.get("type_only"))
        or bool(data.get("deferred"))
        or bool(data.get("guarded"))
    )

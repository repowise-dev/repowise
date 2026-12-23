"""Godot ``class_name`` global-registry edges.

``class_name Effect`` at the top of a ``.gd`` file registers ``Effect`` as a
**project-global identifier**. Every other script in the project then writes::

    var damage_effect := DamageEffect.new()
    func apply(e: Effect) -> void:

with no import, no path, and no qualifier of any kind. Godot keeps the name
table in ``.godot/global_script_class_cache.cfg`` and the compiler resolves it.
It is the same mechanism as an ``[autoload]`` singleton, one level down: a
name the engine injects rather than one the source declares a dependency on.

So the static graph sees nothing. On the validation corpus this was the single
largest remaining source of dead-code false positives once scene edges landed:
94 of the 180 ``unreachable_file`` findings that survived those edges named a
``.gd`` whose ``class_name`` another file uses by name: every
``src/Classes/*.gd`` in Pixelorama, every ``custom_resources/*.gd`` in
deck_builder_tutorial. Adding these edges cleared all 94; the ``plugin.cfg``
entry point cleared one more, leaving 85.

**Declarations are read from the source text, not from the symbol list.** The
parser emits a ``class`` symbol for ``class_name Effect`` and for an inner
``class Inner:`` alike, and only the first is globally registered. The two are
distinguishable in the symbol list today only by a ``signature`` string that
happens to keep the ``class`` keyword for one of them, which is an artifact of
signature extraction rather than a contract. Godot itself requires
``class_name`` to be a top-level statement at the start of a line, so a
line-anchored match is exact; and this handler has to scan every file's text
anyway to find the *usages*, so reading the declaration from that same pass
keeps the whole mechanism in one place.

**Usage is an identifier-token match**, which counts an occurrence inside a
comment or a string literal. That errs toward "reachable", the safe direction
for dead code, and matches how the dead-code analyzer's own unindexed-token
prepass reads source.

These are *file*-level edges. Which function a call runs is the type engine's answer
(``type_engine/languages/gdscript.py``).

Attached scripts
----------------

A scene, a resource, an autoload or a ``preload`` names a script by its path, and the
engine makes objects of its class: ``script = ExtResource("1")`` is how most classes of
a game are used. The file edge is there already, and the last handler adds the one to
the ``class_name`` symbol, which would otherwise read as a class nobody uses.

Scene signal connections
------------------------

The second handler here closes the symbol-level half for the case that
dominates the residue. A ``.tscn`` records the editor's signal wiring as::

    [connection signal="pressed" from="StartButton" to="." method="_on_start"]

and ``_on_start`` lives in the script attached to the node ``to`` names. No
script mentions the method, so every editor-wired handler reads as an uncalled
private. The scene is the caller, and it is indexed, so the edge can be real:
scene module symbol to handler method symbol, through
:func:`~..framework_edges.base.add_symbol_edge`, the same shape Express uses
for a route argument and Spring for a container-wired bean.

**The node path is resolved, never the method name.** ``to`` is a path from
the scene root (``.`` is the root itself, ``Player/Sprite`` a descendant), and
each ``[node ...]`` block may carry ``script = ExtResource("id")`` naming a
``[ext_resource]`` header already read for its path. A node with no script of
its own runs its nearest ancestor's, so the walk climbs. Four refusals, each
recording no edge rather than a guess:

* the ``to`` path names no node in this scene,
* neither that node nor any ancestor carries a script,
* a node above it is an ``instance=ExtResource(...)`` of another scene (where the node
  itself is the instance, the root of that scene runs the handler),
* the resolved script declares no function by that name.

Matching on the method name alone would be the tempting shortcut and is the
one thing this must not do: ``_on_pressed`` appears in dozens of unrelated
scripts in a repo of many projects, and a wrong edge is worse than no edge.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Any

from ..languages.godot_project import GodotProjects, script_class
from ..languages.godot_scene import parse_scene, resolve_handler_node
from ..symbol_identity import module_symbol_id
from .base import (
    DetectionContext,
    FrameworkHandler,
    _add_edge_if_new,
    add_symbol_edge,
    source_text,
)

if TYPE_CHECKING:
    import networkx as nx

    from ..resolvers import ResolverContext

# ``class_name Effect`` / ``class_name Effect extends RefCounted``. Anchored to
# the start of a line because Godot requires the statement at top level.
_CLASS_NAME_RE = re.compile(r"^class_name[ \t]+([A-Za-z_]\w*)", re.MULTILINE)

_IDENTIFIER_RE = re.compile(r"[A-Za-z_]\w*")


def _has_gdscript(parsed_files: dict[str, Any]) -> bool:
    return any(p.file_info.language == "gdscript" for p in parsed_files.values())


def _has_gdscript_or_csharp(parsed_files: dict[str, Any]) -> bool:
    return any(p.file_info.language in ("gdscript", "csharp") for p in parsed_files.values())


def _add_class_name_edges(
    graph: nx.DiGraph,
    parsed_files: dict[str, Any],
    ctx: ResolverContext,
) -> int:
    from ..resolvers.gdscript import godot_project_root

    source_map = getattr(ctx, "source_map", None) or {}
    texts: dict[str, str] = {}
    roots: dict[str, str] = {}
    # Keyed by (project root, name), not by name alone. Godot's global class
    # table is per *project*, and one repo can hold many: `godot-demo-projects`
    # is dozens of independent projects side by side, several of which declare
    # `class_name Player`. Keying by name alone would collapse them and wire
    # every project's `Player` token to whichever file was parsed last -- the
    # same repo-root mistake resolvers/gdscript.py exists to avoid for res://.
    declared_in: dict[tuple[str, str], str] = {}

    for path, parsed in parsed_files.items():
        if parsed.file_info.language != "gdscript":
            continue
        # utf-8-sig: a BOM on line 1 would otherwise hide a `class_name` there.
        text = source_text(path, parsed, source_map, "utf-8-sig")
        if not text:
            continue
        texts[path] = text
        roots[path] = godot_project_root(path, ctx)
        for match in _CLASS_NAME_RE.finditer(text):
            declared_in[(roots[path], match.group(1))] = path

    if not declared_in:
        return 0

    count = 0
    for path, text in texts.items():
        root = roots[path]
        names = {n for n in _IDENTIFIER_RE.findall(text) if (root, n) in declared_in}
        # Sorted, not raw set order: string hashing is randomised per process,
        # so an unsorted iteration would insert this file's edges in a
        # different order on every run. Same reason ResolverContext exposes
        # sorted_paths rather than path_set.
        for name in sorted(names):
            # A self-reference is the declaration itself; _add_edge_if_new
            # rejects it.
            if _add_edge_if_new(graph, path, declared_in[(root, name)]):
                count += 1
    return count


# ---------------------------------------------------------------------------
# Scene signal connections
# ---------------------------------------------------------------------------

def _add_attached_class_edges(
    graph: nx.DiGraph,
    parsed_files: dict[str, Any],
) -> int:
    count = 0
    for path, parsed in parsed_files.items():
        if parsed.file_info.language not in ("gdscript", "godot_resource"):
            continue
        for held in parsed.imports:
            target = parsed_files.get(held.resolved_file or "")
            if target is None or target.file_info.language != "gdscript":
                continue
            symbol = script_class(target)
            if symbol is not None and add_symbol_edge(graph, module_symbol_id(path), symbol.id):
                count += 1
    return count


def _add_connection_edges(
    graph: nx.DiGraph,
    parsed_files: dict[str, Any],
    ctx: ResolverContext,
) -> int:
    from ..resolvers.gdscript import resolve_gdscript_import

    source_map = getattr(ctx, "source_map", None) or {}
    # `{script path: {function name: symbol id}}`. Methods included: GDScript
    # writes a handler as a plain `func`, but an inner class puts one under a
    # parent, and either is a legitimate target for a connection. C# is a
    # first-class Godot scripting option too, and a scene's `[connection]`
    # block is language-agnostic, so its methods belong in the same lookup.
    functions: dict[str, dict[str, str]] = {}
    for path, parsed in parsed_files.items():
        if parsed.file_info.language not in ("gdscript", "csharp"):
            continue
        table = {
            sym.name: sym.id
            for sym in parsed.symbols
            if sym.kind in ("function", "method")
        }
        if table:
            functions[path] = table
    if not functions:
        return 0

    count = 0
    projects = GodotProjects(parsed_files)
    for path, parsed in parsed_files.items():
        if parsed.file_info.language != "godot_resource":
            continue
        if not path.lower().endswith((".tscn", ".escn")):
            continue
        text = source_text(path, parsed, source_map, "utf-8-sig")
        if "[connection" not in text:
            continue
        resources, nodes, connections = parse_scene(text)
        if not nodes:
            continue
        module_sym = module_symbol_id(path)
        for conn in connections:
            method = conn.get("method")
            if not method:
                continue
            script_id, reason = resolve_handler_node(conn.get("to", "."), nodes)
            if script_id is None:
                continue
            raw_path = resources.get(script_id)
            if raw_path is None:
                continue
            if reason == "instanced_scene":
                _, target_file = projects.resource(path, raw_path)
            else:
                target_file = resolve_gdscript_import(raw_path, path, ctx)
            if target_file is None or target_file not in ctx.path_set:
                continue
            sym_id = functions.get(target_file, {}).get(method)
            if sym_id is not None and add_symbol_edge(graph, module_sym, sym_id):
                count += 1
    return count


class _GodotClassNameHandler:
    def detect(self, dctx: DetectionContext) -> bool:
        return _has_gdscript(dctx.parsed_files)

    def add_edges(
        self,
        graph: nx.DiGraph,
        parsed_files: dict[str, Any],
        ctx: ResolverContext,
        path_set: set[str],
    ) -> int:
        return _add_class_name_edges(graph, parsed_files, ctx)


class _GodotAttachedClassHandler:
    def detect(self, dctx: DetectionContext) -> bool:
        return _has_gdscript(dctx.parsed_files)

    def add_edges(
        self,
        graph: nx.DiGraph,
        parsed_files: dict[str, Any],
        ctx: ResolverContext,
        path_set: set[str],
    ) -> int:
        return _add_attached_class_edges(graph, parsed_files)


class _GodotSceneConnectionHandler:
    def detect(self, dctx: DetectionContext) -> bool:
        return _has_gdscript_or_csharp(dctx.parsed_files) and any(
            p.file_info.language == "godot_resource" for p in dctx.parsed_files.values()
        )

    def add_edges(
        self,
        graph: nx.DiGraph,
        parsed_files: dict[str, Any],
        ctx: ResolverContext,
        path_set: set[str],
    ) -> int:
        return _add_connection_edges(graph, parsed_files, ctx)


HANDLERS: list[FrameworkHandler] = [
    _GodotClassNameHandler(),
    _GodotSceneConnectionHandler(),
    _GodotAttachedClassHandler(),
]

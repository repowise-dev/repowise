"""Dynamic-hint extractor for Alpine.js component registration.

Why this exists
===============
Alpine.js wires components into the runtime by *value*, not by import::

    import explorer from './data/explorer.js'
    Alpine.data('explorer', explorer)
    Alpine.store('search', searchStore)
    Alpine.magic('clipboard', () => ...)
    Alpine.directive('tooltip', tooltipFn)

The registration names a string key and passes a JS identifier. The
module that *defines* ``explorer`` exports it solely to be handed to
``Alpine.data`` — there is no other importer that references the export
by name, so the defining file reads as unreachable and the exported
function reads as an unused export. (In Hugo this is the
``docs/assets/js/alpinejs/**`` cluster: ``explorer`` / ``search`` etc.)

Design
======
A regex scan, so partial and minified sources work without a JS parser: map
each top-level ``function`` / ``const`` / ``class`` name to the files that
define it, then link every ``Alpine.<verb>('key', ident)`` registration to the
definition ``ident`` means in the registering file:

1. imported or required there: the module it comes from, through re-exports;
2. declared there, as a local or a parameter: the file itself, so no edge;
3. neither: a global of another script, when only one file can define it.

A shared name alone is never a link: every view of an app may register its own
``component``.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from pathlib import Path

from ...code_origin import path_origin
from ..framework_routes_js import js_imports, module_key, resolve_module
from .base import DynamicEdge, DynamicHintExtractor

# Ecosystem dirs on top of the shared prune set in _walk.PRUNED_DIRS.
_SKIP_DIRS = {"dist", "build", ".next"}
_JS_EXTS = (".js", ".mjs", ".cjs", ".ts")

# Alpine.data('explorer', explorer) / .store / .magic / .directive — capture
# the identifier passed as the second argument. An inline function/object
# literal (``Alpine.data('x', () => ...)``) has no identifier to resolve and
# is intentionally not matched.
_ALPINE_REGISTER_RE = re.compile(
    r"""Alpine\s*\.\s*(?:data|store|magic|directive)\s*\(\s*"""
    r"""['"][^'"]+['"]\s*,\s*([A-Za-z_$][\w$]*)""",
)

# Top-level definitions, which start their line: an indented one is local to a
# function, and no other file can name it.
_DEF_RE = re.compile(
    r"^(?:export\s+)?(?:default\s+)?(?:(?:async\s+)?function\b\s*\*?|class\b|(?:const|let|var)\b)"
    r"\s*([A-Za-z_$][\w$]*)",
    re.MULTILINE,
)
_MODULE_RE = re.compile(r"^[ \t]*(?:import|export)\b(?!\s*\()", re.MULTILINE)

_DECLARATORS = r"(?:default|async|class|const|let|var)\s+|function\s*\*?\s*"

# Read as the import forms ``js_imports`` knows: a re-export binds like an
# import, an awaited ``import()`` like a ``require``.
_RE_EXPORT_RE = re.compile(r"\bexport(?=\s*\{[^}]*\}\s*from\b)")
_AWAIT_IMPORT_RE = re.compile(r"\bawait\s+import(?=\s*\()")
_STAR_EXPORT_RE = re.compile(r"""\bexport\s*\*\s*from\s*['"]([^'"]+)['"]""")

# Parentheses before ``=>`` or a body, with the word ahead of them: a parameter
# list, unless that word opens a condition.
_PARAMS_RE = re.compile(r"([\w$]*)\s*\(([^()]*)\)\s*(?::[^(){}=;]*)?(?:=>|\{)")
_CONDITIONS = frozenset({"if", "for", "while", "switch", "with"})


def _imports(text: str) -> dict[str, tuple[str, str]]:
    return js_imports(_AWAIT_IMPORT_RE.sub("require", _RE_EXPORT_RE.sub("import ", text)))


def _declares(text: str, name: str) -> bool:
    """Whether *text* declares *name* at any depth, as a variable or a parameter."""
    word = rf"(?<![\w$.]){re.escape(name)}(?![\w$])"
    return bool(
        re.search(rf"\b(?:function\s*\*?|class|const|let|var)\s*{word}", text)
        or re.search(rf"\b(?:const|let|var)\s*[\[{{][^=;]*{word}[^=;]*[\]}}]\s*=", text)
        or re.search(rf"{word}\s*=>", text)
        or any(
            before not in _CONDITIONS and re.search(word, params)
            for before, params in _PARAMS_RE.findall(text)
        )
    )


def _visible_outside(text: str, name: str) -> bool:
    """Whether another file can name *text*'s top-level *name*: any in a plain
    script, only an exported one in an ES module."""
    word = rf"(?<![\w$]){re.escape(name)}(?![\w$])"
    return not _MODULE_RE.search(text) or bool(
        re.search(rf"\bexport\s+(?:{_DECLARATORS})*{word}", text)
        or re.search(rf"\bexport\s*\{{[^}}]*{word}", text)
    )


class _Scripts:
    """The repo's JS/TS files and the top-level names each defines."""

    def __init__(self, texts: dict[str, str]) -> None:
        self.texts = texts
        self._definers: dict[str, list[str]] = {}
        self._modules: dict[str, list[str]] = {}
        for rel, text in texts.items():
            self._modules.setdefault(module_key(rel), []).append(rel)
            for name in dict.fromkeys(_DEF_RE.findall(text)):
                self._definers.setdefault(name, []).append(rel)

    def targets(self, rel: str, name: str) -> list[str]:
        """The files holding the definition *name* means in *rel*."""
        binding = _imports(self.texts[rel]).get(name)
        if binding is not None:
            return self._imported(rel, name, binding, set())
        if _declares(self.texts[rel], name):
            return []
        from_test = path_origin(rel) == "test"
        found = [
            path
            for path in self._definers.get(name, ())
            if (from_test or path_origin(path) != "test")
            and _visible_outside(self.texts[path], name)
        ]
        return found if len(found) == 1 else []

    def _imported(
        self, rel: str, name: str, binding: tuple[str, str], seen: set[tuple[str, str]]
    ) -> list[str]:
        """The files defining what *rel* binds to *name* from another module."""
        spec, exported = binding
        # A default export is known here only by the name it is imported under.
        wanted = name if exported == "default" else exported
        modules = self._modules.get(self._module(rel, spec), [])
        definers = [path for path in modules if path in self._definers.get(wanted, ())]
        if definers:
            return definers
        found: list[str] = []
        for path in modules:
            if (path, wanted) in seen:
                continue
            seen.add((path, wanted))
            for onward in self._forwards(path, wanted, exported):
                found += self._imported(path, wanted, onward, seen)
        return found

    def _forwards(self, path: str, name: str, exported: str) -> Iterator[tuple[str, str]]:
        """Where *path* takes *name* from: its own import, or a star export."""
        text = self.texts[path]
        imports = _imports(text)
        if (binding := imports.get(exported) or imports.get(name)) is not None:
            yield binding
        else:
            yield from ((spec, name) for spec in _STAR_EXPORT_RE.findall(text))

    def _module(self, rel: str, spec: str) -> str:
        """The module key *spec* names from *rel*, "" when none does.

        A path alias or a URL (``@/components/menu``, ``/js/menu.js``) names
        the one module whose path ends with it. Upgrade path: the graph's own
        import resolution, which knows the declared aliases.
        """
        if spec.startswith("."):
            return resolve_module(rel, spec) or ""
        tail = "/" + module_key(re.sub(r"^[@~#]?/", "", spec))
        ending = [key for key in self._modules if f"/{key}".endswith(tail)]
        return ending[0] if len(ending) == 1 else ""


class AlpineDynamicHints(DynamicHintExtractor):
    """Emit ``dynamic_uses`` edges from Alpine registrations to their handlers."""

    name = "alpine"

    def extract(self, repo_root: Path) -> list[DynamicEdge]:
        texts: dict[str, str] = {}
        repo_root_resolved = repo_root.resolve()

        for ext in _JS_EXTS:
            for src in self._rglob(repo_root, f"*{ext}"):
                try:
                    rel_path = src.resolve().relative_to(repo_root_resolved)
                except ValueError:
                    continue
                if any(part in _SKIP_DIRS for part in rel_path.parts):
                    continue
                try:
                    texts[rel_path.as_posix()] = src.read_text(encoding="utf-8", errors="ignore")
                except OSError:
                    continue

        registrations = {
            rel: names
            for rel, text in texts.items()
            if "Alpine" in text and (names := dict.fromkeys(_ALPINE_REGISTER_RE.findall(text)))
        }
        if not registrations:
            return []

        scripts = _Scripts(texts)
        edges: list[DynamicEdge] = []
        for rel, names in registrations.items():
            found = dict.fromkeys(t for name in names for t in scripts.targets(rel, name))
            edges.extend(
                DynamicEdge(
                    source=rel,
                    target=target,
                    edge_type="dynamic_uses",
                    hint_source=f"{self.name}:register",
                )
                for target in found
                if target != rel
            )
        return edges

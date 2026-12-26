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
A regex scan, so partial and minified sources work without a JS parser. Every
file declaring the registered identifier is a candidate, and the link goes to
the one the identifier means where it is registered:

1. a parameter or local of a function around the call: none, no other file can
   hold it;
2. an import: the module it comes from, through re-exports;
3. declared by the registering file: none, there is nothing to link;
4. otherwise a global: the one other script that declares it at its top level.

A shared name alone is never a link: every view of an app may register its own
``component``.
"""

from __future__ import annotations

import posixpath
import re
from functools import cached_property
from pathlib import Path

from ...code_origin import path_origin
from ..framework_routes_js import js_bindings, module_key, resolve_module
from ..js_exports import DEFAULT, JsExports, JsScopes, js_exports
from ..source_mask import mask_source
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

# Any declaration, at any depth: what narrows the files worth a closer look.
_DEF_RE = re.compile(
    r"^[ \t]*(?:export\s+)?(?:default\s+)?"
    r"(?:(?:async\s+)?function\b\s*\*?|class\b|(?:const|let|var)\b)\s*([A-Za-z_$][\w$]*)",
    re.MULTILINE,
)
_ES_MODULE_RE = re.compile(r"^[ \t]*(?:import|export)\b(?!\s*\()", re.MULTILINE)
# ``await import('./x')``, alone or in the parentheses a member read needs.
_AWAIT_IMPORT_RE = re.compile(
    r"""(?P<open>\(\s*)?\bawait\s+import\s*(\(\s*['"][^'"]+['"]\s*\))(?(open)\s*\))"""
)


class _Script:
    """One JS/TS file, each part read when first asked for."""

    def __init__(self, text: str) -> None:
        self.text = text

    @cached_property
    def code(self) -> str:
        return mask_source(self.text, ".js")

    @cached_property
    def scopes(self) -> JsScopes:
        return JsScopes(self.text)

    @cached_property
    def exports(self) -> JsExports:
        return js_exports(self.code)

    @cached_property
    def imports(self) -> dict[str, tuple[str, str]]:
        """``local name -> (spec, exported name)``; an awaited ``import()`` binds like
        the ``require`` the shared reader knows."""
        return js_bindings(_AWAIT_IMPORT_RE.sub(r"require\2", self.code))

    @cached_property
    def is_module(self) -> bool:
        return _ES_MODULE_RE.search(self.code) is not None

    def declares(self, name: str) -> bool:
        """Whether *name* is the file's own, past any function around its use."""
        # In a list of declarations, or with a default: `let a = 1, name = 2`.
        listed = rf"[,{{]\s*{re.escape(name)}\s*=(?![=>])"
        return name in self.scopes.top_level or re.search(listed, self.code) is not None

    def exports_own(self, name: str) -> bool:
        refs = (ref for said in self.exports.names.values() for ref in said)
        return any(ref.spec is None and ref.name == (name,) for ref in refs)


class _Scripts:
    """The repo's JS/TS files, and which of them a registered identifier means."""

    def __init__(self, texts: dict[str, str]) -> None:
        self._scripts = {rel: _Script(text) for rel, text in texts.items()}
        self._declaring: dict[str, dict[str, None]] = {}
        self._modules: dict[str, list[str]] = {}
        for rel, text in texts.items():
            self._modules.setdefault(module_key(rel), []).append(rel)
            for name in _DEF_RE.findall(text):
                self._declaring.setdefault(name, {})[rel] = None

    def targets(self, rel: str) -> list[str]:
        """The files whose definitions *rel* registers."""
        script = self._scripts[rel]
        found: dict[str, None] = {}
        met: set[str] = set()
        for m in _ALPINE_REGISTER_RE.finditer(script.code):
            name = m[1]
            candidates = self._declaring.get(name, {}).keys() - {rel}
            if name in met or not candidates or script.scopes.hides(m.start(1), name):
                continue
            met.add(name)
            if name in script.imports:
                found |= dict.fromkeys(sorted(candidates & self._imported(rel, name)))
            elif not script.declares(name):
                found |= dict.fromkeys(self._global(rel, name, candidates))
        return list(found)

    def _global(self, rel: str, name: str, candidates: set[str]) -> list[str]:
        """The script declaring the global *name*, when only one can. A module's export
        stands in for a script: a bundler may join files that name no import."""
        from_test = path_origin(rel) == "test"
        reachable = [
            path
            for path in candidates
            if (from_test or path_origin(path) != "test")
            and name in self._scripts[path].scopes.top_level
        ]
        found = [path for path in reachable if not self._scripts[path].is_module] or [
            path for path in reachable if self._scripts[path].exports_own(name)
        ]
        return found if len(found) == 1 else []

    def _imported(self, rel: str, name: str) -> set[str]:
        """The files that hold what *rel* imports as *name*, past every re-export."""
        found: set[str] = set()
        asked = [(rel, *self._scripts[rel].imports[name])]
        seen = set(asked)
        while asked:
            importer, spec, exported = asked.pop()
            for path in self._module(importer, spec):
                onward = self._onward(path, exported)
                if onward is None:
                    found.add(path)
                    continue
                new = {(path, *step) for step in onward} - seen
                seen |= new
                asked.extend(new)
        return found

    def _onward(self, path: str, exported: str) -> list[tuple[str, str]] | None:
        """The ``(spec, exported name)`` pairs *path* takes its export from, ``None``
        when it is its own, as for a whole module or exports that cannot be read."""
        script = self._scripts[path]
        refs = script.exports.names.get(exported)
        if refs is None:
            if exported == DEFAULT or script.exports == JsExports():
                return None
            return [(spec, exported) for spec in script.exports.stars]
        steps = []
        for ref in refs:
            local = ref.name[0] if ref.name else DEFAULT
            if ref.spec is not None:
                steps.append((ref.spec, local))
            elif local in script.imports:
                steps.append(script.imports[local])
        return steps or None

    def _module(self, importer: str, spec: str) -> list[str]:
        """The files *spec* can name from *importer*.

        A path alias or a URL (``@/ui/menu``, ``$lib/menu``, ``/js/menu.js``) names the
        module whose path ends with it, the nearest one to the importer. A bare word is
        a package. Upgrade path: the graph's own import resolution, which knows the
        declared aliases.
        """
        spec = spec.partition("?")[0]
        if spec.startswith("."):
            key = resolve_module(importer, spec)
            key = "index" if key == "." else key
        else:
            tail = "/" + module_key(re.sub(r"^[@~#$]?/?", "", spec))
            ending = [k for k in self._modules if f"/{k}".endswith(tail)] if "/" in spec else []
            shared = [len(posixpath.commonprefix([k.split("/"), importer.split("/")])) for k in ending]
            nearest = [k for k, n in zip(ending, shared, strict=True) if n == max(shared)]
            key = nearest[0] if len(nearest) == 1 else None
        paths = self._modules.get(key or "", [])
        # The file as written, then ``ui.js`` before ``ui/index.js``.
        names = {path: posixpath.basename(path) for path in paths}
        return (
            [path for path in paths if names[path] == posixpath.basename(spec)]
            or [path for path in paths if not names[path].startswith("index.")]
            or paths
        )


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

        registering = [
            rel
            for rel, text in texts.items()
            if "Alpine" in text and _ALPINE_REGISTER_RE.search(text)
        ]
        if not registering:
            return []

        scripts = _Scripts(texts)
        return [
            DynamicEdge(
                source=rel,
                target=target,
                edge_type="dynamic_uses",
                hint_source=f"{self.name}:register",
            )
            for rel in registering
            for target in scripts.targets(rel)
        ]

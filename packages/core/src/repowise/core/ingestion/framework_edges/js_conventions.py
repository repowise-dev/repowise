"""Files a JS framework loads by directory convention, anchored to the framework.

A React Email preview under ``emails/``, a Next.js ``pages/`` route or App
Router segment file, a Remix ``app/routes/`` module, a Nuxt page or plugin, a
SvelteKit hook, an Astro page, an Expo Router screen and a ``vite-plugin-pages``
page are loaded by the framework from where they sit, so no file imports them. Each ``package.json`` that depends on one of these
frameworks (:data:`~..framework_facts.JS_FRAMEWORKS`) gets its entry globs
anchored to the framework's ``framework:`` node, relative to the manifest's
directory, the way a TYPO3 or Laravel app's convention files are. Dead-code
liveness then sees the file, and what it imports, as reached.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from ..framework_facts import js_frameworks, npm_manifests
from ..models import TS_JS_LANGUAGES
from ..resolvers import ResolverContext
from .base import DetectionContext, FrameworkHandler, add_entry_edges

if TYPE_CHECKING:
    import networkx as nx

class _JsConventionHandler:
    def detect(self, dctx: DetectionContext) -> bool:
        if dctx.ctx.repo_path is None:
            return False
        return any(p.file_info.language in TS_JS_LANGUAGES for p in dctx.parsed_files.values())

    def add_edges(
        self,
        graph: nx.DiGraph,
        parsed_files: dict[str, Any],
        ctx: ResolverContext,
        path_set: set[str],
    ) -> int:
        if ctx.repo_path is None:
            return 0
        js_paths = [p for p, parsed in parsed_files.items() if parsed.file_info.language in TS_JS_LANGUAGES]
        count = 0
        for manifest in npm_manifests(ctx.repo_path, js_paths):
            for facts, _pkg in js_frameworks(manifest, path_set):
                count += add_entry_edges(graph, facts, manifest.rel_dir, path_set)
                fronts = facts.front_files(manifest.rel_dir, path_set)
                for path in fronts:
                    _stamp_front(graph, parsed_files, path)
                if fronts:
                    _drop_lib_name_guesses(graph, parsed_files, manifest.rel_dir)
        return count


def _stamp_front(graph: nx.DiGraph, parsed_files: dict[str, Any], path: str) -> None:
    """A framework front (the root layout, the middleware) is an entry point,
    ranked with the declared ones: the framework, not its name, says it starts."""
    info = getattr(parsed_files.get(path), "file_info", None)
    if info is None or info.is_test:
        return
    info.is_entry_point = info.is_application_main = True
    node = graph.nodes.get(path)
    if node is not None:
        node["is_entry_point"] = True


#: Helper folders of an app: a ``server.ts`` there makes a server-side client,
#: it does not start one.
_LIB_DIRS = ("lib/", "src/lib/")


def _drop_lib_name_guesses(graph: nx.DiGraph, parsed_files: dict[str, Any], root: str) -> None:
    """Unflag files under an app's ``lib/`` that are entry points by name only.

    The file stays a reachability root, so dead code reads it as before.
    """
    prefixes = tuple(f"{root}/{d}" if root else d for d in _LIB_DIRS)
    for path, parsed in parsed_files.items():
        info = parsed.file_info
        if (
            path.startswith(prefixes)
            and info.is_entry_point
            and not (info.is_manifest_entry or info.is_application_main)
        ):
            info.is_entry_point = False
            node = graph.nodes.get(path)
            if node is not None:
                node["is_entry_point"] = False


HANDLERS: list[FrameworkHandler] = [_JsConventionHandler()]

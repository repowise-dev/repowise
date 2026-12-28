"""The :class:`FrameworkFacts` record and the glob helpers every framework module shares."""

from __future__ import annotations

import fnmatch
import glob
import posixpath
import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass, replace
from functools import cache
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from ..composer import ComposerManifest
    from .npm import NpmManifest


def _parent_globs(globs: tuple[str, ...], root: str) -> tuple[str, ...]:
    out: list[str] = []
    esc_root = glob.escape(root)
    for g in globs:
        if g.startswith("../"):
            norm = posixpath.normpath(posixpath.join(esc_root, g))
            if not norm.startswith(("../", "/")) and norm != "..":
                out.append(norm)
    return tuple(out)


def _matches_entry(
    p: str,
    prefix: str,
    local_pat: re.Pattern[str] | None,
    parent_pat: re.Pattern[str] | None,
) -> bool:
    if local_pat is not None and p.startswith(prefix) and local_pat.match(p, len(prefix)):
        return True
    return parent_pat is not None and bool(parent_pat.match(p))


# A JS string (kept: ``'$lib/*'`` opens no comment), or a comment.
_JS_COMMENT_RE = re.compile(
    r"""("(?:\\.|[^"\\\n])*"|'(?:\\.|[^'\\\n])*'|`(?:\\.|[^`\\])*`)|/\*.*?\*/|//[^\n]*""", re.DOTALL
)


@dataclass(frozen=True, slots=True)
class FrameworkFacts:
    name: str  # tech-stack display name
    anchor: str = ""  # graph node the convention edges hang off
    composer_packages: tuple[str, ...] = ()  # any of these in require marks it
    composer_types: tuple[str, ...] = ()  # or a composer ``type`` value
    #: Files the runtime loads with no importer, relative to the app (or
    #: extension) root. ``*`` spans ``/``, as in the dead-code never-flag globs.
    entry_globs: tuple[str, ...] = ()
    #: npm packages whose presence in a ``package.json`` marks the framework.
    npm_packages: tuple[str, ...] = ()
    #: Files the framework imports by name when a template uses them (Nuxt
    #: auto-imports). Not entries, since an unused one is never loaded, but no
    #: importer is not proof of disuse either, so none is deletion-ready.
    review_globs: tuple[str, ...] = ()
    #: Config files beside the ``package.json`` whose literals move where the
    #: framework looks (Nuxt ``srcDir``, SvelteKit ``kit.files``), first wins.
    config_files: tuple[str, ...] = ()
    #: Files the runtime loads that a glob cannot name, as a predicate over the
    #: path relative to the app root (the App Router's segment conventions).
    entry_match: Callable[[str], bool] | None = None
    #: The few entry files a reader starts from (Next.js ``app/layout``,
    #: ``middleware``), relative to the app root: ranked as entry points, where
    #: the other entry files only stay reachable.
    front_globs: tuple[str, ...] = ()

    def matches(self, manifest: ComposerManifest) -> bool:
        if manifest.type in self.composer_types:
            return True
        requires = manifest.requires
        return any(pkg in requires for pkg in self.composer_packages)

    def matches_npm(self, manifest: NpmManifest) -> str | None:
        """The first of :attr:`npm_packages` *manifest* depends on, or None."""
        return next((pkg for pkg in self.npm_packages if pkg in manifest.dependencies), None)

    def config(self, manifest: NpmManifest) -> str | None:
        """The text of the first of :attr:`config_files` beside *manifest*, less its comments, or None."""
        text = next((manifest.configs[n] for n in self.config_files if n in manifest.configs), None)
        return None if text is None else _JS_COMMENT_RE.sub(lambda m: m.group(1) or "", text)

    def front_files(self, root: str, paths: Iterable[str]) -> list[str]:
        """The members of *paths* that match a front glob under *root*, sorted."""
        if not self.front_globs:
            return []
        return replace(self, entry_globs=self.front_globs, entry_match=None).entry_files(
            root, paths
        )

    def entry_files(self, root: str, paths: Iterable[str]) -> list[str]:
        """The members of *paths* that match an entry glob or :attr:`entry_match` under *root*, sorted.

        The root is matched literally and only the part below it against the
        globs, so a directory named ``ext[old]`` is not read as a pattern.
        """
        if not self.entry_globs and self.entry_match is None:
            return []
        prefix = f"{root}/" if root else ""
        cut = len(prefix)
        norm_globs = tuple(posixpath.normpath(g) for g in self.entry_globs)
        local_globs = tuple(g for g in norm_globs if not g.startswith("../"))
        parent_globs = _parent_globs(norm_globs, root)
        local_pat = _compiled(local_globs) if local_globs else None
        parent_pat = _compiled(parent_globs) if parent_globs else None
        match = self.entry_match
        return sorted(
            p
            for p in paths
            if _matches_entry(p, prefix, local_pat, parent_pat)
            or (match is not None and p.startswith(prefix) and match(p[cut:]))
        )


@cache
def _compiled(globs: tuple[str, ...]) -> re.Pattern[str]:
    # Case-sensitive on every platform, like the paths it is matched against.
    return re.compile("|".join(fnmatch.translate(g) for g in globs))


_JS_EXTS = ("tsx", "ts", "jsx", "js", "mjs", "cjs", "mts", "cts")


def _js(*stems: str, exts: tuple[str, ...] = _JS_EXTS) -> tuple[str, ...]:
    """Each glob stem with every JS/TS extension (``*`` spans ``/``)."""
    return tuple(f"{stem}.{ext}" for stem in stems for ext in exts)


def _under(prefixes: tuple[str, ...], *globs: str) -> tuple[str, ...]:
    return tuple(posixpath.normpath(f"{prefix}{glob}") for prefix in prefixes for glob in globs)


def _inside(path: str) -> str | None:
    """*path* normalised, or None when it leaves the package."""
    norm = posixpath.normpath(path)
    return None if norm == "." or norm.startswith(("..", "/")) else norm

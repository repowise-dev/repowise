"""What a service or component is called: the one rule every surface reads.

A package goes by the last part of the name its manifest declares. Without one it
goes by its folder, or by the folder above when its own only says that it holds
code (``cart/src``). A name another folder already has falls back to the folder's
own, then to that name with an ancestor's added. The shallowest folder keeps the
bare name, so a new folder deeper down renames nothing.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Collection, Iterable, Mapping

from repowise.core.ingestion.languages.registry import REGISTRY

#: A framework route segment that names a parameter or a group, not a place:
#: ``[id]``, ``[...slug]``, ``[[...opt]]``, ``(group)``, ``{id}``, ``:id``, ``$id``.
#: Braces and prefixes take a bare identifier only, so a template directory
#: such as ``{{cookiecutter.name}}`` is not a route.
ROUTE_SEGMENT = re.compile(r"^(\[.*\]|\(.*\)|\{[\w.-]+\}|[:$][\w-]+)$")
#: Layout directories too generic to tell two same-named folders apart.
_LAYOUT_SEGMENTS = frozenset({"src", "lib", "app", "apps", "packages", "pkg", "internal", "source"})
#: Layout directories that hold one codebase (``packages`` or ``apps`` hold several).
CODEBASE_SEGMENTS = frozenset({"src", "source", "lib", "app"})


def assign_names(
    packages: Mapping[str, str], avoid: Iterable[str] = (), taken: Iterable[str] = ()
) -> dict[str, str]:
    """A name per path of *packages*: a folder or a manifest, to the package name it declares.

    No two paths share a name, and none gets one in *taken*. A name in *avoid* is
    given only to a path that has no other of its own.
    """
    avoided = {_fold(name) for name in avoid}
    used = {_fold(name) for name in taken}
    out: dict[str, str] = {}
    for path in sorted(packages, key=lambda p: (REGISTRY.is_package_manifest(p), p.count("/"), p)):
        wanted = _candidates(path, packages[path])
        out[path] = _first_free(wanted, used | avoided) or _first_free(wanted, used) or hashed_name(path)
        used.add(_fold(out[path]))
    return out


def _first_free(names: Iterable[str], used: Collection[str]) -> str:
    return next((name for name in names if _fold(name) not in used), "")


def _candidates(path: str, package: str) -> list[str]:
    own = package_slug(short_package_name(package))
    if REGISTRY.is_package_manifest(path):  # a second package in a folder
        return [own, path] if own else [path]
    *above, leaf = path.split("/")
    if not own and leaf.lower() in CODEBASE_SEGMENTS and above:
        own = "" if above[-1].lower() in _LAYOUT_SEGMENTS else package_slug(above[-1])
    return [n for n in (own or package_slug(leaf), *folder_names(path)) if n]


def former_names(root: str, package: str) -> tuple[str, ...]:
    """What earlier releases called the component at *root*: its folder, or its whole package name."""
    names = [*(folder_names(root) if root else ()), package_slug(package)]
    return tuple(dict.fromkeys(n for n in names if n))


def short_package_name(package: str) -> str:
    """The last part of a package's name, without a Go module's ``/v2``."""
    parts = package.split("/")
    if len(parts) > 1 and re.fullmatch(r"v\d+", parts[-1]):
        parts.pop()
    return parts[-1]


def package_slug(text: str) -> str:
    """*text* as a Backstage name, keeping ``.`` and ``_`` between words."""
    name = re.sub(r"[-_.]{2,}", "-", re.sub(r"[^a-zA-Z0-9_.]+", "-", text))
    return name.strip("-_.")[:63].strip("-_.")


def folder_slug(text: str) -> str:
    """A valid Backstage name made from a path."""
    return re.sub(r"[^a-zA-Z0-9]+", "-", text).strip("-")[:63].strip("-")


def folder_names(root: str) -> list[str]:
    """Candidate names for the folder *root*, best first.

    The last segment that is not a route parameter or group, then that name
    qualified by one ancestor, nearest first and skipping layout directories
    (``packages/web/src/app/workspace`` becomes ``workspace-web``), then the
    whole path. A root made only of route segments is named from them. A layout
    leaf such as ``src`` keeps its name: its parent usually names the parent's
    own component.
    """
    parts = root.split("/")
    places = [p for p in parts if not ROUTE_SEGMENT.match(p)] or parts
    leaf = folder_slug(places[-1])
    qualified = (
        [folder_slug(f"{leaf}-{p}") for p in reversed(places[:-1]) if p.lower() not in _LAYOUT_SEGMENTS]
        if leaf
        else []
    )
    out: list[str] = []
    for name in (leaf, *qualified, folder_slug(root)):
        if name and name.lower() not in {n.lower() for n in out}:
            out.append(name)
    return out


def hashed_name(root: str) -> str:
    """The last resort of the folder *root*: unique, so no root is dropped."""
    leaf = next(iter(folder_names(root)), "")[:56].strip("-")
    return f"{leaf}-{hashlib.sha1(root.encode('utf-8')).hexdigest()[:6]}".lstrip("-")


def _fold(name: str) -> str:
    """Names that differ only by case or separator read as one."""
    return re.sub(r"[-_.]+", "-", name.lower())


__all__ = [
    "CODEBASE_SEGMENTS",
    "ROUTE_SEGMENT",
    "assign_names",
    "folder_names",
    "folder_slug",
    "former_names",
    "hashed_name",
    "package_slug",
    "short_package_name",
]

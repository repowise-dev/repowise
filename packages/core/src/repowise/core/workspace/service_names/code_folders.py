"""Which folder's code a Dockerfile ships.

A Dockerfile often lies away from the code: one at the repo root builds ``api``, one in
``docker/`` builds the repo. What it copies from its build context says which, so that is
read where its own folder does not hold the program. When the copies name several folders,
or none that is known, the nearest folder with code of its own is the answer.
"""

from __future__ import annotations

import posixpath
import re
from collections.abc import Iterable, Iterator
from pathlib import Path

from repowise.core.ingestion.languages.registry import REGISTRY

from .base import Image

#: A script or a Terraform file beside a Dockerfile does not make its folder a program.
_CODE_SUFFIXES = tuple(
    suffix
    for spec in REGISTRY.all_specs()
    if spec.is_code and spec.tag not in REGISTRY.infra_languages()
    for suffix in spec.extensions
)
_SCRIPT_SUFFIXES = tuple(
    suffix
    for spec in REGISTRY.all_specs()
    if spec.is_code and spec.tag in REGISTRY.infra_languages()
    for suffix in spec.extensions
)
#: Folders that hold how the code is deployed, whatever scripts lie in them.
_DEPLOY_FOLDERS = frozenset(
    {
        "build",
        "container",
        "containers",
        "deploy",
        "deployment",
        "docker",
        "dockerfile",
        "dockerfiles",
    }
)
#: Where Quarkus and other Maven projects keep a module's Dockerfiles.
_MAVEN_FOLDER = "/src/main/"
#: Where an image keeps its code: ``/app``, ``/usr/src/app``, ``/home/node/app``.
_IMAGE_ROOT_RE = re.compile(r"^/(?:(?:home/|usr/(?:local/)?|var/)?[^/]+/(?:app/|html/)?|[^/]+$)")
_GLOB_RE = re.compile(r"[*?\[]")


def folder_in(text: str, folders: Iterable[str]) -> str | None:
    """The one of *folders* that a path in *text* (a command, a working directory) goes through.

    A bare word (``uvicorn app:main``) or a URL's host is no path, and the first folder of
    ``/app/main.js`` is the image's own.
    """
    words = [
        w.rpartition("=")[2] for w in re.split(r"[\s'\"]+", text) if "/" in w and "://" not in w
    ]
    paths = [_IMAGE_ROOT_RE.sub("", w).removeprefix("./") for w in words]
    named = [
        f
        for f in folders
        if f and not _is_deploy(f) and any(f"{p}/".startswith(f"{f}/") for p in paths)
    ]
    deepest = [f for f in named if not any(o.startswith(f"{f}/") for o in named)]
    return deepest[0] if len(deepest) == 1 else None


class CodeFolders:
    """The folders of one repo that hold code, and the package each piece of it is in."""

    def __init__(self, root: Path) -> None:
        self._root = root
        self._code: set[str] = set()
        self._scripts: set[str] = set()
        self._packages: set[str] = set()

    def add(self, folder: str, filenames: Iterable[str]) -> None:
        for name in filenames:
            if name.endswith(_CODE_SUFFIXES):
                self._code.add(folder)
            elif name.endswith(_SCRIPT_SUFFIXES):
                self._scripts.add(folder)
            if REGISTRY.is_package_manifest(name):
                self._packages.add(folder)

    def holds(self, folder: str) -> bool:
        """Whether *folder* has code at any depth."""
        return any(c == folder or not folder or c.startswith(f"{folder}/") for c in self._code)

    def shipped_by(self, file: str, image: Image) -> str:
        """The folder of the program the Dockerfile *file* builds."""
        own = posixpath.dirname(file)
        if _MAVEN_FOLDER in f"/{own}/":
            own = f"/{own}/".partition(_MAVEN_FOLDER)[0].strip("/")
        if own and (own in self._packages or (self.holds(own) and not _is_deploy(own))):
            return own if own in self._packages else self._nearest(own)
        folder = self._copied(own, image)
        if folder is None:
            return self._nearest(own)
        return folder or folder_in(f"{image.workdir} {image.command}", self._packages) or ""

    def ships_code(self, file: str, image: Image) -> bool:
        """Whether the Dockerfile *file* copies code of the repo into its image."""
        own = posixpath.dirname(file)
        copies = [*image.copies, *image.stage_copies]
        context = self._context(own, copies)
        if context is None:
            return self.holds(own)
        return any(True for c in copies for _ in self._programs(posixpath.join(context, c)))

    def _nearest(self, folder: str) -> str:
        """*folder* when it holds code, or scripts and is not named for a deployment, else the
        nearest folder above with code, but not one that only groups others: ``src`` is no
        program for holding ``src/cart``."""
        above = folder
        if folder in self._scripts and not any(map(_is_deploy, folder.split("/"))):
            return folder
        while above and not self.holds(above):
            above = posixpath.dirname(above)
        return above if not above or above in self._code else folder

    def _copied(self, own: str, image: Image) -> str | None:
        """The one program folder the copies name, None when they name none or several."""
        context = self._context(own, [*image.copies, *image.stage_copies])
        if context is None:
            return None
        # What the last stage copies itself is the program, what it takes from an earlier
        # stage is often a front end built into it.
        for copies in (image.copies, image.stage_copies):
            found = {f for c in copies for f in self._programs(posixpath.join(context, c))}
            if found:
                [first, *others] = sorted(found)
                return (
                    first if all(o.startswith(f"{first}/") or not first for o in others) else None
                )
        return None

    def _context(self, own: str, copies: list[str]) -> str | None:
        """The build context: the folder at or above the Dockerfile with most of the *copies*."""
        named = [c for c in copies if c]
        best, most = None, 0
        folder = own
        while True:
            there = sum(self._exists(posixpath.join(folder, c)) for c in named)
            if there > most:
                best, most = folder, there
            if not folder:
                break
            folder = posixpath.dirname(folder)
        # ``COPY . .`` alone says nothing, but a folder of Dockerfiles is no context.
        if best is None and len(named) < len(copies) and (not own or _is_deploy(own)):
            return ""
        return best

    def _exists(self, path: str) -> bool:
        try:
            if _GLOB_RE.search(path):
                folder, pattern = posixpath.split(path)
                return any((self._root / folder).glob(pattern))
            return (self._root / path).exists()
        except (OSError, ValueError):
            return False

    def _programs(self, copied: str) -> Iterator[str]:
        """The package the code at *copied* is in, the folder itself where nothing is packaged."""
        path = copied.strip("/")
        folder, last = posixpath.split(path)
        if REGISTRY.is_package_manifest(last) or path.endswith(_CODE_SUFFIXES):
            pass
        elif self.holds(path):
            folder = path
        else:
            return
        above = folder
        while above and above not in self._packages:
            above = posixpath.dirname(above)
        yield above if above or "" in self._packages else folder


def _is_deploy(folder: str) -> bool:
    return posixpath.basename(folder).lstrip(".").lower() in _DEPLOY_FOLDERS

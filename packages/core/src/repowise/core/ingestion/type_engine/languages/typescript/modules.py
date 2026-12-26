"""Which file an import names, as the build's import resolver decided."""

from __future__ import annotations

import posixpath
import re
from collections.abc import Callable, Collection, Iterable
from functools import lru_cache

from ...frontend import LIBRARY, TABLES_HELD
from ...types import Type
from .values import A_MODULE

_EXTERNAL = "external:"
#: How the name of a package starts. ``#lib``, ``~/lib`` and ``@/lib`` are the repo's own.
_PACKAGE = re.compile(r"@?[\w-]")
_ENDINGS = (".ts", ".tsx", ".js", ".jsx", ".d.ts", "/index.ts", "/index.tsx", "/index.js")


class Modules:
    def __init__(
        self,
        files: Collection[str],
        library: Collection[str],
        imports: Callable[[str], Iterable[tuple[str, str | None]]],
        foreign: Callable[[str, str, str], str | None],
    ) -> None:
        self._files = files
        self._library = library
        #: ``(module as written, resolved file)`` of each import statement of a file.
        self._imports = imports
        #: ``(path, module, name)`` to the symbol an import from a file in another language
        #: binds: a component's, or a server method's.
        self.foreign = foreign
        #: Told which files are looked for.
        self.ask: Callable[[tuple[str, str]], None] = lambda _key: None
        self._table = lru_cache(TABLES_HELD)(self._read_table)

    def _read_table(self, path: str) -> dict[str, str | None]:
        table: dict[str, str | None] = {}
        for written, resolved in self._imports(path):
            table[written] = table.get(written) or resolved
        return table

    def _beside(self, path: str, module: str) -> str | None:
        """The file of a relative *module* that no import statement names: a type in a
        comment, or ``import('./a').B``."""
        if not module.startswith("."):
            return None
        at = posixpath.normpath(posixpath.join(posixpath.dirname(path), module))
        stem = at.removesuffix(".js") if at.endswith(".js") else at
        for file in (at, *(stem + end for end in _ENDINGS)):
            self.ask(("file", file))
            if file in self._files:
                return file
        return None

    def target(self, path: str, module: str) -> Type:
        """The module an import written in *path* leads to, None where nobody read it."""
        file = self._table(path).get(module) or self._beside(path, module)
        if file is None:
            return None
        if file.startswith(_EXTERNAL):
            name = file[len(_EXTERNAL) :]
            if _PACKAGE.match(name) is None:
                return None  # a file of the repo that was not found
            return ("m", LIBRARY + name) if LIBRARY + name in self._library else ("x", name, A_MODULE)
        return ("m", file) if file in self._files else None

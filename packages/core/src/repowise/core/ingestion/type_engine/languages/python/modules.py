"""Which file an import names, as the build's import resolver decided."""

from __future__ import annotations

import posixpath
from collections.abc import Callable, Collection, Iterable

from ...frontend import LIBRARY
from ...types import Type
from .values import A_MODULE

#: ``(module as written, resolved file, ((name in the source module or None, source
#: file), ...))`` of one import statement.
PythonImport = tuple[str, str | None, tuple[tuple[str | None, str | None], ...]]

_EXTERNAL = "external:"
#: Modules that declare what a bundled one does.
_SAME = {"typing_extensions": "typing", "collections.abc": "typing", "types": "typing"}


def spellings(module: str) -> tuple[str, ...]:
    """The modules that a bundled one stands for, itself first."""
    return (module, *(name for name, same in _SAME.items() if same == module))


def _folders(files: Collection[str]) -> frozenset[str]:
    """The folders with a file of the repo anywhere below."""
    found: set[str] = set()
    for path in files:
        folder = posixpath.dirname(path)
        while folder and folder not in found:
            found.add(folder)
            folder = posixpath.dirname(folder)
    return frozenset(found)


class Modules:
    def __init__(
        self,
        files: Collection[str],
        library: Collection[str],
        imports: Callable[[str], Iterable[PythonImport]],
    ) -> None:
        self._files = files
        self._folders = _folders(files)
        self._library = library
        self._imports = imports
        #: ``(path without its ending, path)`` of the files by their module's last name.
        self._by_name: dict[str, list[tuple[str, str]]] | None = None
        self._tables: dict[str, dict[tuple[str, str | None], tuple[str | None, str | None]]] = {}
        #: Told which files are looked for.
        self.ask: Callable[[tuple[str, str]], None] = lambda _key: None
        #: Where a special form is a plain name.
        self.typing = frozenset({f"{LIBRARY}typing", f"{LIBRARY}builtins"})

    def _table(self, path: str) -> dict[tuple[str, str | None], tuple[str | None, str | None]]:
        held = self._tables.get(path)
        if held is None:
            held = self._tables[path] = {}
            for module, resolved, bindings in self._imports(path):
                held.setdefault((module, "*"), (resolved, resolved))
                for name, source in bindings:
                    held.setdefault((module, name), (source, resolved))
        return held

    def _module(self, source: str | None) -> Type:
        if source is None:
            return None
        if source.startswith(_EXTERNAL):
            name = source[len(_EXTERNAL) :]
            name = _SAME.get(name, name)
            return ("m", LIBRARY + name) if LIBRARY + name in self._library else ("x", name, A_MODULE)
        return ("m", source)

    def _library_module(self, module: str) -> Type:
        return self._module(_EXTERNAL + module)

    def star(self, path: str, module: str) -> str | None:
        held = self._library_module(module) if path.startswith(LIBRARY) else self._module(
            self._table(path).get((module, "*"), (None, None))[0]
        )
        return held[1] if held is not None and held[0] == "m" else None

    def whole(self, path: str, module: str) -> Type:
        """``import module as x``."""
        if path.startswith(LIBRARY):
            return self._library_module(module)
        return self._module(self._table(path).get((module, None), (None, None))[0])

    def package(self, path: str, module: str) -> Type:
        """What ``import a.b`` binds: the package ``a``."""
        held = self.whole(path, module)
        depth = module.count(".")
        if held is None or held[0] == "x" or held[1].startswith(LIBRARY):
            return self._library_module(module.partition(".")[0])
        at = held[1].removesuffix("/__init__.py").removesuffix(".py")
        for _ in range(depth):
            at = posixpath.dirname(at)
        return ("m", self._file_of(at) or f"{at}/")

    def named(self, path: str, module: str, name: str) -> tuple[Type, str | None]:
        """The module ``from module import name`` reads, and the file to look *name* up
        in; None for the file where *name* is a module itself."""
        if path.startswith(LIBRARY):
            held = self._library_module(module)
            return held, held[1] if held is not None and held[0] == "m" else None
        table = self._table(path)
        found = table.get((module, name))
        if found is None:
            # ``from . import name`` is kept as an import of the module ``.name``.
            beside = None if module.strip(".") else table.get((module + name, name))
            return (None, None) if beside is None else self._beside(path, module, beside[0])
        source = self._module(found[0])
        if source is None or source[0] == "x":
            return source, None
        if source[1].startswith(LIBRARY):
            return source, source[1]
        at = source[1].removesuffix(".py").removesuffix("/__init__")
        written = "/".join([*module.strip(".").split("."), name])
        if f"/{at}".endswith(f"/{written}"):
            # The name is a module, unless the package itself binds it to something else.
            return source, self._file_of(posixpath.dirname(at))
        return source, source[1]

    def _beside(self, path: str, dots: str, target: str | None) -> tuple[Type, str | None]:
        """What ``from . import name`` reads, *target* being the module ``.name``."""
        folder = path
        for _ in dots:
            folder = posixpath.dirname(folder)
        own = self._file_of(f"{folder}/__init__".lstrip("/"))
        inner = self._module(target)
        if own is None or own == path:
            return inner, None
        # What the package itself binds comes before a file of that name.
        return inner or ("m", own), own

    def _file_of(self, base: str) -> str | None:
        for path in (f"{base}/__init__.py", f"{base}.py"):
            self.ask(("file", path))
            if path in self._files:
                return path
        return None

    def ending(self, module: str, whole: bool = False) -> list[str]:
        """The files that ``a.b`` may name: any ``.../a/b.py``. With *whole* only those
        an import could name so, ``a`` being in no package itself."""
        written = module.replace(".", "/")
        for tail in (f"{written}.py", f"{written}/__init__.py"):
            self.ask(("file", f"*/{tail}"))
        if self._by_name is None:
            self._by_name = {}
            for path in self._files:
                at = path.removesuffix(".py").removesuffix("/__init__")
                self._by_name.setdefault(posixpath.basename(at), []).append((at, path))
        found = []
        for at, path in self._by_name.get(posixpath.basename(written), ()):
            if f"/{at}".endswith(f"/{written}"):
                around = at[: -len(written)]
                if not (whole and around and self._file_of(around[:-1])):
                    found.append(path)
        return found

    def inside(self, path: str, name: str) -> Type:
        """The module *name* of the package *path* is."""
        if path.startswith(LIBRARY):
            inner = f"{path}.{name}"
            return ("m", inner) if inner in self._library else None
        if not path.endswith("/__init__.py") and not path.endswith("/"):
            return None
        whole = posixpath.join(posixpath.dirname(path), name)
        found = self._file_of(whole)
        if found is None:
            self.ask(("file", f"{whole}/"))
            found = f"{whole}/" if whole in self._folders else None
        return ("m", found) if found is not None else None

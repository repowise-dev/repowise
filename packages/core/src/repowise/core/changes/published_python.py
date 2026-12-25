"""Which names of a private Python module (``pkg/_client.py``) a public one passes on.

See :mod:`.published_names` for what this follows and why.
"""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from pathlib import PurePosixPath
from typing import Any

from .published_names import (
    ANY,
    MAX_READ,
    WHOLE,
    Edge,
    NameFiles,
    Published,
    UnreadError,
    blank,
    follow,
    frozen,
    handed_out,
)

#: ``from <module> import a, b as c`` or the parenthesised form, at any indent
#: (a guarded or ``TYPE_CHECKING`` import publishes a name too).
_FROM_IMPORT = re.compile(
    r"(?:^|[:;])[ \t]*from[ \t]+(?P<module>[.\w]+)(?:[ \t]|\\\n)+import(?:[ \t]|\\\n)*"
    r"(?:\((?P<many>[^)]*)\)|(?P<one>(?:\\\n|[^\n;])*))",
    re.MULTILINE,
)
_IMPORT = re.compile(r"(?:^|[:;])[ \t]*import[ \t]+(?P<modules>(?:\\\n|[^\n;])+)", re.MULTILINE)
_PY_COMMENT = re.compile(r"#[^\n]*")
_DUNDER_ALL = re.compile(r"^__all__[^=\n]*=\s*[\[(](?P<names>[^\])]*)[\])](?P<more>[^\n]*)", re.M)
_DUNDER_ALL_GROWS = re.compile(
    r"""^__all__\s*(?:\+=|\.)|^[ \t]+__all__\b|["']__all__\b""", re.MULTILINE
)
_ANY_DUNDER_ALL = re.compile(r"__all__[^=\n]*=\s*[\[(]([^\])]*)[\])]")
_QUOTED = re.compile(r"""["'](\w+)["']""")
#: A module that imports by name while it runs, and the names it may mean.
_LAZY = re.compile(
    r"^def __getattr__|\bimport_module\b|\blazy_loader\b|\b__import__\b", re.MULTILINE
)
_QUOTED_MODULE = re.compile(r"""["']([.\w]+)["']""")
#: Lines that may import from a private or a relative module, for ``git grep -E``.
_PRIVATE_IMPORT_LINE = (
    r"(^|[:;])[[:space:]]*(from|import)[[:space:]](.*[^A-Za-z0-9])?_[A-Za-z0-9]"
    r"|(^|[:;])[[:space:]]*from[[:space:]]+[.]"
    r"|^def __getattr__|import_module|lazy_loader|__import__"
    # An import over several lines, which holds the private name on a later one.
    r"|(from|import)[[:space:]].*\\[[:space:]]*$"
    r"|^[[:space:]]*([A-Za-z0-9_ ]+,)*[[:space:]]*_[A-Za-z0-9][A-Za-z0-9_, ]*[)]?[[:space:]]*(#.*)?$"
)
_PY_SUFFIXES = (".py", ".pyi")


def _module_parts(path: str) -> tuple[str, ...]:
    """``pkg/_a/b.py`` as ``("pkg", "_a", "b")``; a package's ``__init__`` is the package."""
    parts = PurePosixPath(path).with_suffix("").parts
    return parts[:-1] if parts[-1:] == ("__init__",) else parts


def is_private_python(path: str) -> bool:
    """Whether a Python module's own name, or a package around it, starts with one ``_``."""
    return path.endswith(_PY_SUFFIXES) and any(
        p.startswith("_") and not p.startswith("__") for p in _module_parts(path)
    )


def python_published(sources: Mapping[str, str], private: Iterable[str]) -> Published:
    """The names of the *private* modules a public one imports or lists in its
    ``__all__``, read from *sources* (``{path: text}`` of the importing files
    and the modules).

    A star import takes the module's plain ``__all__`` when it has one. A
    module is matched by the end of its path, so two of one name both count.
    """
    private = list(private)
    files = _PythonFiles(sources, private)
    public = [path for path in sources if not is_private_python(path)]
    starts = [e for path in public for e in files.imports[path]]
    offered = {
        n for path in public for m in _ANY_DUNDER_ALL.finditer(files.code[path])
        for n in _QUOTED.findall(m[1])
    }  # fmt: skip
    starts += [(p, n, n) for p in private for n in offered]
    out = follow(starts, files)
    return {p: frozen(out.get(p, set())) for p in private}


class _PythonFiles(NameFiles):
    def __init__(self, sources: Mapping[str, str], private: Iterable[str]) -> None:
        self.sources = sources
        self.targets: dict[tuple[str, ...], set[str]] = defaultdict(set)
        for path in {*private, *(p for p in sources if is_private_python(p))}:
            parts = _module_parts(path)
            for i in range(len(parts)):
                self.targets[parts[i:]].add(path)
        self.private = set().union(*self.targets.values())
        self.code = {path: _PY_COMMENT.sub("", text) for path, text in sources.items()}
        self.imports = {path: list(self._imports(path, code)) for path, code in self.code.items()}
        self.known: dict[str, list[Edge]] = {}
        self.leading = self._leading(private)

    def _leading(self, asked: Iterable[str]) -> set[str]:
        """The files whose imports can lead to an *asked* one: no other needs its parse."""
        importers: dict[str, set[str]] = defaultdict(set)
        for path, taken in self.imports.items():
            for target, _there, _here in taken:
                importers[target].add(path)
        out = set(asked)
        todo = list(out)
        while todo:
            new = importers[todo.pop()] - out
            out |= new
            todo += new
        return out

    def edges(self, path: str) -> list[Edge]:
        if path not in self.leading:
            return []
        if path not in self.known:
            self.known[path] = [*self.imports.get(path, ()), *self._handed_out(path)]
        return self.known[path]

    def _handed_out(self, path: str) -> Iterable[Edge]:
        from repowise.core.changes.structure import parse_files

        if path not in self.sources:
            return ()
        parsed = parse_files({path: self.sources[path].encode()})
        if not parsed:
            raise UnreadError(path)
        imported = defaultdict(list)
        for target, there, here in self.imports[path]:
            imported[here].append((target, there))
        # An import in a class body is one of its fields, and stays.
        held = {
            n
            for s in parsed[0].symbols or ()
            if s.kind == "class"
            for n in range(s.start_line, s.end_line + 1)
        }
        text = self.code[path]

        def kept(m: re.Match[str]) -> str:
            return m[0] if m.string.count("\n", 0, m.start()) + 1 in held else blank(m)

        return handed_out(
            path, parsed[0], _IMPORT.sub(kept, _FROM_IMPORT.sub(kept, text)), imported
        )

    def listed(self, path: str) -> list[str] | None:
        """The names ``__all__`` lists; ``None`` without one, or when code adds to it."""
        code = self.code.get(path, "")
        found = _DUNDER_ALL.findall(code)
        if len(found) != 1 or _DUNDER_ALL_GROWS.search(code):
            return None
        ((names, more),) = found
        items = [n.strip() for n in names.split(",") if n.strip()]
        plain = not more.strip() and all(_QUOTED.fullmatch(n) for n in items)
        return [n[1:-1] for n in items] if plain else None

    def _imports(self, importer: str, code: str) -> Iterable[Edge]:
        for m in _FROM_IMPORT.finditer(code):
            names = (m["many"] if m["many"] is not None else m["one"]).replace("\\\n", "")
            for name, here in _items(names):
                yield from self._taken(importer, m["module"], name, here)
        for m in _IMPORT.finditer(code):
            for name, here in _items(m["modules"].replace("\\\n", "")):
                for file in self._within(_dotted(name)):
                    yield file, WHOLE, here if here != name else ANY
        for name in _QUOTED_MODULE.findall(code) if _LAZY.search(code) else ():
            for file in self.targets.get(_dotted(name), ()):
                yield file, WHOLE, ANY

    def _taken(self, importer: str, written: str, name: str, here: str) -> Iterable[Edge]:
        """What ``from written import name as here`` brings *importer*."""
        module = _dotted(written)
        for file in self.targets.get(module, ()) if module else self._around(importer, written):
            if file != importer:
                yield file, name, here
        # ``from ._internal import models``: the module itself, so all of it.
        for file in self.targets.get((*module, name), ()):
            yield file, WHOLE, here

    def _around(self, importer: str, dots: str) -> list[str]:
        """The private package ``from . import a`` names in *importer*, one more
        up for each further dot."""
        folder = PurePosixPath(importer)
        for _dot in dots:
            folder = folder.parent
        found = (str(folder / f"__init__{suffix}") for suffix in _PY_SUFFIXES)
        return [file for file in found if file in self.private]

    def _within(self, module: tuple[str, ...]) -> Iterable[str]:
        """The files ``import a._b.c`` loads: the module's and each package's around it."""
        for i in range(1, len(module) + 1):
            yield from self.targets.get(module[:i], ())


def _items(names: str) -> Iterable[tuple[str, str]]:
    """``(name, name here)`` of an import's ``a, b as c``."""
    for item in names.split(","):
        if words := item.split():
            yield words[0], words[-1]


def _dotted(module: str) -> tuple[str, ...]:
    return tuple(p for p in module.split(".") if p)


def read_python_published(source: Any, sha: str, private: Sequence[str]) -> Published:
    """:func:`python_published` of the *private* modules at commit *sha*; empty
    when git cannot answer or too many files import privately. Blocking."""
    from repowise.core.analysis.git_cli import run_git
    from repowise.core.code_origin import origins_of

    args = ["grep", "-l", "-z", "-E", _PRIVATE_IMPORT_LINE, sha, "--", "*.py", "*.pyi", "*.pyx"]
    proc = run_git(["-C", source.repo_path, *args])
    if proc.returncode not in (0, 1):  # 1: no file matches
        return {}
    importers = [p.split(":", 1)[1] for p in proc.stdout.split("\0") if ":" in p]
    # A test or an example that reaches into a private module publishes nothing.
    origins = origins_of(importers, {})
    importers = [p for p in importers if origins[p] == "production"]
    if len(importers) > MAX_READ:
        return {}
    wanted = sorted({*importers, *private})
    raw = source.read(sha, wanted)
    if len(raw) < len(wanted):
        return {}
    try:
        sources = {p: b.decode("utf-8", "replace") for p, b in raw.items()}
        return python_published({p: s.replace("\r\n", "\n") for p, s in sources.items()}, private)
    except UnreadError:
        return {}

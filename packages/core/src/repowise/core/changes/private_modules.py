"""Which names of a private Python module its package publishes.

``pkg/_client.py`` is private by its name, yet ``from ._client import Client``
in ``pkg/__init__.py`` makes ``pkg.Client`` the public path to it. A name no
public module imports has no public path: removing it breaks nobody outside.
"""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from pathlib import PurePosixPath
from typing import Any

#: Files read for their imports; past it every name reads as published.
MAX_IMPORTERS = 3000

_STAR = "*"
#: ``from <module> import a, b as c`` or the parenthesised form, at any indent
#: (a guarded or ``TYPE_CHECKING`` import publishes a name too).
_FROM_IMPORT = re.compile(
    r"^[ \t]*from[ \t]+(?P<module>[.\w]+)[ \t]+import[ \t]*(?:\((?P<many>[^)]*)\)|(?P<one>(?:\\\n|[^\n])*))",
    re.MULTILINE,
)
_ALL = re.compile(r"^__all__[^=\n]*=\s*[\[(](?P<names>[^\])]*)[\])]", re.MULTILINE)
_ALL_GROWS = re.compile(r"^__all__\s*(?:\+=|\.)", re.MULTILINE)
_QUOTED = re.compile(r"""["'](\w+)["']""")
#: The same, one line at a time, for ``git grep -E``: a private module somewhere in it.
_PRIVATE_IMPORT_LINE = r"^[[:space:]]*from[[:space:]].*(^|[^A-Za-z0-9])_[A-Za-z0-9].*import|^[[:space:]]*from[[:space:]]+[.]"


def module_parts(path: str) -> tuple[str, ...]:
    """``pkg/_a/b.py`` as ``("pkg", "_a", "b")``; a package's ``__init__`` is the package."""
    parts = PurePosixPath(path).with_suffix("").parts
    return parts[:-1] if parts[-1:] == ("__init__",) else parts


def is_private(path: str) -> bool:
    """Whether a Python module's own name, or a package around it, starts with one ``_``."""
    return path.endswith(".py") and any(
        p.startswith("_") and not p.startswith("__") for p in module_parts(path)
    )


def published_names(
    sources: Mapping[str, str], private: Iterable[str]
) -> dict[str, frozenset[str] | None]:
    """``{private module path: names a public module imports from it}``, read
    from *sources* (``{path: text}`` of the importing files and the modules); ``None`` is every
    name (a star import, or an import of the module itself, where the module
    has no plain ``__all__``).

    A name passed on through another private module counts once a public one
    imports it there. A module is matched by the end of its path, so two of one
    name both count as imported: that errs towards published.
    """
    targets: dict[tuple[str, ...], set[str]] = defaultdict(set)
    for path in {*private, *(p for p in sources if is_private(p))}:
        parts = module_parts(path)
        for i in range(len(parts)):
            targets[parts[i:]].add(path)
    # {importer: [(file imported from, the name there, the name here)]}
    edges = {path: list(_imports(path, text, targets)) for path, text in sources.items()}
    listed = {path: _dunder_all(text) for path, text in sources.items()}
    out: dict[str, set[str] | None] = {}
    todo = [e for path, found in edges.items() if not is_private(path) for e in found]
    while todo:
        file, name, _here = todo.pop()
        if name == _STAR and (names := listed.get(file)) is not None:
            todo += [(file, n, n) for n in names]
            continue
        had = out.get(file, set())
        if had is None or name in had:
            continue
        out[file] = None if name == _STAR else had | {name}
        todo += [e for e in edges.get(file, ()) if name == _STAR or e[2] in (name, _STAR)]
    return {
        path: None if (names := out.get(path, set())) is None else frozenset(names)
        for path in private
    }


def _dunder_all(text: str) -> list[str] | None:
    """The names a module's ``__all__`` lists; ``None`` without one, or when
    code adds to it."""
    m = _ALL.search(text)
    return None if m is None or _ALL_GROWS.search(text) else _QUOTED.findall(m["names"])


def _imports(
    importer: str, text: str, targets: Mapping[tuple[str, ...], set[str]]
) -> Iterable[tuple[str, str, str]]:
    for m in _FROM_IMPORT.finditer(text):
        module = tuple(p for p in m["module"].split(".") if p)
        listed = re.sub(r"#[^\n]*|\\\n", "", m["many"] if m["many"] is not None else m["one"])
        for item in listed.split(","):
            words = item.split()
            if not words:
                continue
            name, here = words[0], words[-1]
            for file in targets.get(module, ()) if module else ():
                if file != importer:
                    yield file, name, here
            # ``from ._internal import models``: the module itself, so all of it.
            for file in targets.get((*module, name), ()):
                yield file, _STAR, here


def read_published(source: Any, sha: str, paths: Sequence[str]) -> dict[str, frozenset[str] | None]:
    """:func:`published_names` of the private *paths* at commit *sha*; empty when
    git cannot answer or too many files import privately. Blocking (git reads)."""
    from repowise.core.analysis.git_cli import run_git
    from repowise.core.code_origin import origins_of

    args = [
        "-C",
        source.repo_path,
        "grep",
        "-l",
        "-z",
        "-E",
        _PRIVATE_IMPORT_LINE,
        sha,
        "--",
        "*.py",
    ]
    proc = run_git(args)
    if proc.returncode not in (0, 1):  # 1: no file matches
        return {}
    importers = [p.split(":", 1)[1] for p in proc.stdout.split("\0") if ":" in p]
    # A test or an example that reaches into a private module publishes nothing.
    origins = origins_of(importers, {})
    importers = [p for p in importers if origins[p] == "production"]
    if len(importers) > MAX_IMPORTERS:
        return {}
    raw = source.read(sha, sorted({*importers, *paths}))
    return published_names({p: b.decode("utf-8", "replace") for p, b in raw.items()}, paths)

"""``with Client() as c`` types ``c`` from what ``Client.__enter__`` returns.

Three classes declare ``fetch``, so only the type of ``c`` can pick one. The
bar is no wrong edge: where ``__enter__`` does not say what it returns, ``c``
stays untyped.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.unit.ingestion.test_star_import_barrel import _build_calls

_OTHERS = (
    "from typing import Iterator, Optional, Self\n\n\n"
    "class Other:\n    def __enter__(self): return self\n    def fetch(self): return 2\n\n\n"
    "class Third:\n    def fetch(self): return 3\n\n\n"
)
_RETURNS_SELF = "    def __enter__(self): return self\n"


def _fetched(tmp_path: Path, enter: str, use: str, bases: str = "") -> set[str]:
    """The classes whose ``fetch`` a function in ``use.py`` calls."""
    client = f"{_OTHERS}class Client{bases}:\n{enter}    def fetch(self): return 1\n"
    head = "from client import Client, Other, Third\n\n\n"
    edges = _build_calls(tmp_path, {"client.py": client, "use.py": head + use})
    return {
        dst.split("::")[1]
        for src, dst in edges
        if src.startswith("use.py::") and dst.endswith("::fetch")
    }


_USE = "def managed():\n    with Client() as c:\n        return c.fetch()\n"
_ASYNC_USE = "async def managed():\n    async with Client() as c:\n        return c.fetch()\n"


@pytest.mark.parametrize(
    ("enter", "expected"),
    [
        (_RETURNS_SELF, {"Client"}),
        ("    def __enter__(self):\n        self.n = 1\n        return self\n", {"Client"}),
        ("    def __enter__(self) -> Self: ...\n", {"Client"}),
        ("    def __enter__(self) -> 'Client': ...\n", {"Client"}),
        ("    def __enter__(self) -> Third:\n        return self.third\n", {"Third"}),
        # Nothing says what these hand back.
        ("    def __enter__(self): return Third()\n", set()),
        ("    def __enter__(self) -> Optional[Third]: ...\n", set()),
        (
            "    def __enter__(self):\n        if self.n:\n            return None\n        return self\n",
            set(),
        ),
        ("    def __enter__(self):\n        self = Third()\n        return self\n", set()),
        (
            "    def __enter__(self):\n        def me():\n            return self\n        me()\n",
            set(),
        ),
        ("    def __exit__(self, *exc): pass\n", set()),
        # ``with`` never asks ``__aenter__``.
        ("    async def __aenter__(self): return self\n", set()),
    ],
)
def test_enter_decides_the_type(tmp_path: Path, enter: str, expected: set[str]) -> None:
    assert _fetched(tmp_path, enter, _USE) == expected


@pytest.mark.parametrize(
    ("enter", "expected"),
    [
        ("    async def __aenter__(self): return self\n", {"Client"}),
        ("    def __aenter__(self): return self\n", set()),  # returns no awaitable
        (_RETURNS_SELF, set()),
    ],
)
def test_async_with_asks_aenter(tmp_path: Path, enter: str, expected: set[str]) -> None:
    assert _fetched(tmp_path, enter, _ASYNC_USE) == expected


def test_an_inherited_enter_returns_the_class_entered(tmp_path: Path) -> None:
    assert _fetched(tmp_path, "", _USE, bases="(Other)") == {"Client"}


def test_a_base_outside_the_repository_may_declare_enter(tmp_path: Path) -> None:
    assert _fetched(tmp_path, "", _USE, bases="(Iterator, Other)") == set()


@pytest.mark.parametrize(
    ("use", "expected"),
    [
        (
            "def f():\n    with Client() as c, Other() as o:\n        c.fetch()\n        o.fetch()\n",
            {"Client", "Other"},
        ),
        (
            "def f():\n    with (\n        Third() as t,\n        Client(\n            1\n        ) as c,\n    ):\n        c.fetch()\n",
            {"Client"},
        ),
        (
            "def make() -> Client: ...\n\n\ndef f():\n    with make() as c:\n        c.fetch()\n",
            {"Client"},
        ),
        # One name, two types: neither answers.
        (
            "def f():\n    with Client() as c:\n        c.fetch()\n    with Other() as c:\n        c.fetch()\n",
            set(),
        ),
        ("def f():\n    c = Other()\n    with Client() as c:\n        c.fetch()\n", set()),
        ("def f(c: Other):\n    with Client() as c:\n        c.fetch()\n", set()),
        ("def f(c):\n    c.fetch()\n    with Client() as c:\n        pass\n", set()),
        # One name, one type, bound twice.
        ("def f():\n    c = Client()\n    with Client() as c:\n        c.fetch()\n", {"Client"}),
    ],
)
def test_targets(tmp_path: Path, use: str, expected: set[str]) -> None:
    assert _fetched(tmp_path, _RETURNS_SELF, use) == expected


@pytest.mark.parametrize(
    ("use", "expected"),
    [
        ("def f(c: Client, p):\n    with open(p) as c:\n        c.fetch()\n", set()),
        ("def f(\n    p,\n    c: Client\n):\n    with open(p) as c:\n        c.fetch()\n", set()),
        ("def f(p):\n    c = Client()\n    with open(p) as c:\n        c.fetch()\n", set()),
        # The annotation is there to say what the ``with`` binds.
        (
            "def f(p):\n    c: Client\n    with open(p) as c:\n        c.fetch()\n",
            {"Client"},
        ),
    ],
)
def test_a_target_nothing_types_takes_the_type_from_its_name(
    tmp_path: Path, use: str, expected: set[str]
) -> None:
    assert _fetched(tmp_path, _RETURNS_SELF, use) == expected

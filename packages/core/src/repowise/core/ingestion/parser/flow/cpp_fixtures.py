"""The classes that the test macros of Boost.Test, Catch2 and doctest make a body a member of.

``TEST_F(Fixture, name)`` and its like need nothing from here: the reader takes the class
that a macro with a body names first.
"""

from __future__ import annotations

import re
from bisect import bisect_right
from typing import Any

from ...lang_helpers.preproc_twins import compiled_text
from ...type_engine.facts import Bound, TRef
from .cpp_syntax import text

#: Which argument is the fixture. ``None``: it is that of the suite around.
_FIXTURE_AT: dict[str, int | None] = {
    "TEST_CASE_METHOD": 0,
    "SCENARIO_METHOD": 0,
    "TEST_CASE_FIXTURE": 0,
    "BOOST_FIXTURE_TEST_CASE": 1,
    "BOOST_AUTO_TEST_CASE": None,
    "BOOST_DATA_TEST_CASE": None,
}
_SUITE = b"BOOST_FIXTURE_TEST_SUITE"
_SUITE_RE = re.compile(
    rb"\bBOOST_(?:(FIXTURE|AUTO)_TEST_SUITE[ \t]*\(\s*\w+\s*(?:,\s*([\w:]+)\s*[,)])?|(AUTO_TEST_SUITE_END)\b)"
)
_NAME_RE = re.compile(r"(?:::)?[A-Za-z_]\w*(?:::[A-Za-z_]\w*)*")


class Fixtures:
    """The fixture of each test in a file whose text is *written*."""

    def __init__(self, written: bytes) -> None:
        self._starts: list[int] = []
        self._held: list[TRef] = []
        # The macro lines are gone from what the grammar reads.
        if _SUITE in written:
            self._read_suites(compiled_text(written))

    def _read_suites(self, written: bytes) -> None:
        around: list[TRef] = [None]
        for m in _SUITE_RE.finditer(written):
            if m.group(3):
                del around[max(len(around) - 1, 1) :]
            else:
                own = m.group(1) == b"FIXTURE"
                around.append(_named((m.group(2) or b"").decode()) if own else around[-1])
            self._starts.append(m.end())
            self._held.append(around[-1])

    def of_test(self, macro: str, given: list[Any], at: int) -> tuple[Bound, ...] | None:
        """What the test *macro* with the arguments *given* at the byte *at* derives its body's
        class from, None where it is no macro known here."""
        if macro not in _FIXTURE_AT:
            return None
        position = _FIXTURE_AT[macro]
        if position is None:
            index = bisect_right(self._starts, at) - 1
            fixture = self._held[index] if index >= 0 else None
        else:
            fixture = _named(text(given[position])) if position < len(given) else None
        return (Bound("this", fixture),) if fixture is not None else ()

    def of_block(self, block: Any) -> tuple[Bound, ...]:
        """The same for a *block* whose macro has a text among its arguments: the grammar takes
        it for a call in front of the block."""
        before = block.prev_named_sibling
        call = before.named_children[0] if before is not None and before.type == "expression_statement" else None
        if call is None or call.type != "call_expression":
            return ()
        given = call.child_by_field_name("arguments")
        macro = text(call.child_by_field_name("function"))
        listed = [c for c in given.named_children if c.type != "comment"] if given is not None else []
        return self.of_test(macro, listed, block.start_byte) or ()


def _named(name: str) -> TRef:
    if not _NAME_RE.fullmatch(name):
        return None
    ref: TRef = ("root",) if name.startswith("::") else None
    for part in name.removeprefix("::").split("::"):
        ref = ("n", part, None, ref)
    return ref

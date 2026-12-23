"""The pass table says who owns every edge, and full and patched builds both read it."""

from __future__ import annotations

from itertools import combinations

import pytest

from repowise.core.ingestion.graph._passes import (
    CO_CHANGES,
    DYNAMIC_HINTS,
    IMPORTS,
    PASSES,
    REGISTRATIONS,
    BuildMode,
    pass_of,
)
from repowise.core.ingestion.models import EDGE_TYPE_VALUES, REGISTRATION_HINT, is_dynamic_edge

# Their language never patches, so no patch asks which of the two owns the edge.
_NEVER_IN_SCOPE = {("member_reads", "salesforce_schema")}


def _by_name(name: str):
    return next(p for p in PASSES if p.name == name)


def test_every_edge_type_has_a_pass() -> None:
    named = frozenset().union(*(p.edge_types for p in PASSES))

    assert {t for t in EDGE_TYPE_VALUES if not is_dynamic_edge(t)} == named


def test_names_and_hints_name_one_pass() -> None:
    names = [p.name for p in PASSES]
    hints = [p.hint for p in PASSES if p.hint]

    assert len(set(names)) == len(names)
    assert len(set(hints)) == len(hints)


def test_passes_that_run_in_other_builds_can_be_told_apart() -> None:
    for a, b in combinations(PASSES, 2):
        same_reach = all(a.reach(mode) is b.reach(mode) for mode in BuildMode)
        shared = a.edge_types & b.edge_types
        if not shared or same_reach or (a.name, b.name) in _NEVER_IN_SCOPE:
            continue
        for owner, other in ((a, b), (b, a)):
            for edge_type in shared if owner.hint else ():
                attrs = {"edge_type": edge_type, "hint_source": owner.hint}
                assert pass_of(attrs) is owner
                assert pass_of({"edge_type": edge_type}) is not owner, (owner.name, other.name)
        assert a.hint or b.hint, (a.name, b.name)


@pytest.mark.parametrize(
    ("attrs", "owner"),
    [
        ({"edge_type": "imports"}, IMPORTS),
        ({"edge_type": "imports", "hint_source": "partial_class"}, _by_name("dotnet_partials")),
        ({"edge_type": "references"}, _by_name("calls")),
        ({"edge_type": "references", "hint_source": REGISTRATION_HINT}, REGISTRATIONS),
        # A call the call pass merged onto a registration edge keeps its owner.
        ({"edge_type": "calls", "hint_source": REGISTRATION_HINT}, REGISTRATIONS),
        ({"edge_type": "dynamic_uses", "hint_source": "django"}, DYNAMIC_HINTS),
        ({"edge_type": "co_changes"}, CO_CHANGES),
        ({}, IMPORTS),
        ({"edge_type": "no_such_type"}, IMPORTS),
    ],
)
def test_an_edge_is_owned_by_the_pass_that_drew_it(attrs, owner) -> None:
    assert pass_of(attrs) is owner

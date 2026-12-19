"""The offline end-of-life snapshot and its loader."""

from __future__ import annotations

import json
import re

import pytest

from repowise.core.inventory.eol import EOL_PATH, SCHEMA, cycles, lookup, snapshot_date
from repowise.core.inventory.versions import release_parts

_DATE = re.compile(r"^\d{4}-\d{2}(?:-\d{2})?$")
_PRODUCTS = (
    "java", "dotnet", "dotnet-framework", "python", "node", "spring-boot", "spring-framework",
)  # fmt: skip


def test_the_snapshot_is_dated_versioned_and_sourced():
    data = json.loads(EOL_PATH.read_text(encoding="utf-8"))
    assert data["schema"] == SCHEMA
    assert _DATE.match(snapshot_date())
    assert set(data["products"]) == set(_PRODUCTS)
    for product in _PRODUCTS:
        rows = cycles(product)
        assert rows, product
        names = [r.cycle for r in rows]
        assert len(names) == len(set(names)), product
        for r in rows:
            assert release_parts(r.cycle), (product, r.cycle)
            assert r.source and all(s.startswith("https://") for s in r.source)
            for date in (r.release, r.eol, r.support, r.extended):
                assert date is None or _DATE.match(date), (product, r.cycle, date)
            # Nothing in the snapshot was released after it was taken.
            assert r.release is not None and r.release <= snapshot_date()


@pytest.mark.parametrize(
    ("product", "declared", "cycle", "lowest"),
    [
        # Java: the "1." prefix, Maven and Gradle spellings.
        ("java", "1.8", "8", False),
        ("java", "8", "8", False),
        ("java", "1.7", "7", False),
        ("java", "17.0.2", "17", False),
        ("java", "JavaVersion.VERSION_1_8", "8", False),
        ("java", "VERSION_21", "21", False),
        # .NET target framework monikers.
        ("dotnet", "net8.0", "8.0", False),
        ("dotnet", "netcoreapp3.1", "3.1", False),
        ("dotnet", "net6.0-windows", "6.0", False),
        ("dotnet", "net6.0;net8.0", "6.0", True),
        ("dotnet", "net8.0;netstandard2.0", "8.0", True),
        # .NET Framework: TargetFrameworkVersion and SDK-style monikers.
        ("dotnet-framework", "v4.7.2", "4.7.2", False),
        ("dotnet-framework", "v4.8", "4.8", False),
        ("dotnet-framework", "net48", "4.8", False),
        ("dotnet-framework", "net472", "4.7.2", False),
        ("dotnet-framework", "net481", "4.8.1", False),
        ("dotnet-framework", "v3.5", "3.5", False),
        # Ranges resolve to the lowest cycle they admit.
        ("python", "3.11", "3.11", False),
        ("python", ">=3.8", "3.8", True),
        ("python", ">= 3.9, <4", "3.9", True),
        ("python", "~=3.10", "3.10", True),
        ("python", "^3.9", "3.9", True),
        ("python", ">=3.8,>=3.10", "3.10", True),
        ("node", ">=18", "18", True),
        ("node", "18.x", "18", True),
        ("node", "^20.11.0", "20", True),
        ("node", "16 || 18 || 20", "16", True),
        ("node", ">=16 <21", "16", True),
        ("node", "14.17.0 - 18", "14", True),
        ("node", "14.17.0\t-\t18", "14", True),
        # Spring: release-train qualifiers and milestones stay in their cycle.
        ("spring-boot", "2.7.18", "2.7", False),
        ("spring-boot", "3.2.0-M1", "3.2", False),
        ("spring-framework", "5.3.20.RELEASE", "5.3", False),
    ],
)
def test_lookup_places_a_declared_version_in_its_cycle(product, declared, cycle, lowest):
    match = lookup(product, declared)
    assert match is not None
    assert match.cycle.product == product and match.cycle.cycle == cycle
    assert match.lowest_admitted is lowest and match.declared == declared


@pytest.mark.parametrize(
    ("product", "declared"),
    [
        ("dotnet", "netstandard2.0"),  # a library contract, not a runtime
        ("java", "1.4"),  # older than the first cycle in the snapshot
        ("java", "${java.version}"),  # an unresolved property
        ("python", "<3.12"),  # no lower bound
        ("node", "*"),
        ("node", "lts/*"),
        ("node", ">=18 || <16"),  # one alternative has no lower bound
        ("node", ">18"),  # exclusive: npm starts it at 19, PEP 440 inside 18
        ("python", ">3.8"),
        ("dotnet", "netstandard2.0;netstandard2.1"),
        ("ruby", "3.2"),  # a product the snapshot does not cover
        ("python", ""),
        ("python", None),
    ],
)
def test_lookup_claims_nothing_it_cannot_place(product, declared):
    assert lookup(product, declared) is None


def test_rows_carry_eol_lts_and_support_dates():
    java8 = lookup("java", "1.8").cycle
    assert java8.lts is True and java8.eol and java8.support and java8.extended
    # .NET Framework 4.8 follows the Windows lifecycle: no date of its own.
    assert lookup("dotnet-framework", "net48").cycle.eol is None
    assert lookup("dotnet-framework", "v4.6.1").cycle.eol == "2022-04-26"
    boot27 = lookup("spring-boot", "2.7.18").cycle
    assert boot27.eol < boot27.extended

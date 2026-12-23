"""The C# name lookup answers with the repo type it met, not only with outside ones."""

from __future__ import annotations

import pytest

from repowise.core.ingestion.resolvers.dotnet.type_catalog import (
    TypeCatalog,
    type_catalog,
    with_enclosing,
)
from repowise.core.ingestion.resolvers.dotnet.type_scope import (
    Block,
    FileScope,
    Found,
    FoundInRepo,
    RepoType,
    RepoTypes,
    Scope,
)
from repowise.core.ingestion.resolvers.dotnet.usings import ProjectImports, Usings

_REPO = (
    RepoType("Acme.Core", None, "Order"),
    RepoType("Acme.Core", "Order", "Line"),
    RepoType("Acme.Web", None, "Cache"),
    RepoType("Acme.Api", None, "Cache"),
    RepoType("", None, "Program"),
    RepoType(None, None, "VbHelper"),
)
_NAMESPACES = frozenset({"Acme.Core", "Acme.Web", "Acme.Api"})


def _scope(
    usings: Usings | None = None, *blocks: Block, types: tuple[RepoType, ...] = _REPO
) -> FileScope:
    def named(name: str) -> tuple[RepoType, ...]:
        return tuple(t for t in types if t.name == name)

    repo = RepoTypes(_NAMESPACES, with_enclosing(_NAMESPACES), named)
    return FileScope(type_catalog(), repo, ProjectImports(), blocks, usings or Usings(), {})


def _repo(namespace: str | None, name: str, owner: str | None = None, used: int = 1) -> FoundInRepo:
    return FoundInRepo(RepoType(namespace, owner, name), used)


_IN_CORE = Block(1, 99, "Acme.Core", Usings())


@pytest.mark.parametrize(
    ("written", "scope", "expected"),
    [
        pytest.param(
            "Order", _scope(None, _IN_CORE), _repo("Acme.Core", "Order"), id="own namespace"
        ),
        pytest.param(
            "Order", _scope(Usings(("Acme.Core",))), _repo("Acme.Core", "Order"), id="imported"
        ),
        pytest.param("Program", _scope(), _repo("", "Program"), id="global namespace"),
        pytest.param(
            "Acme.Core.Order", _scope(), _repo("Acme.Core", "Order", used=3), id="full name"
        ),
        pytest.param(
            "global::Program", _scope(), _repo("", "Program"), id="global-qualified, no namespace"
        ),
        pytest.param(
            "Core.Order",
            _scope(None, Block(1, 99, "Acme.Web", Usings())),
            _repo("Acme.Core", "Order", used=2),
            id="part of the namespace is the reader's",
        ),
        pytest.param(
            "O",
            _scope(Usings(aliases={"O": "Acme.Core.Order"})),
            _repo("Acme.Core", "Order"),
            id="alias of a type",
        ),
        pytest.param(
            "C.Order",
            _scope(Usings(aliases={"C": "Acme.Core"})),
            _repo("Acme.Core", "Order", used=2),
            id="alias of a namespace",
        ),
        pytest.param("VbHelper", _scope(), _repo(None, "VbHelper"), id="another language's type"),
        pytest.param(
            "Cache", _scope(Usings(("Acme.Web", "Acme.Api"))), None, id="two imports declare it"
        ),
        pytest.param("Order", _scope(), None, id="not imported"),
    ],
)
def test_lookup_answers_with_the_repo_type(
    written: str, scope: FileScope, expected: FoundInRepo | None
) -> None:
    assert scope.lookup(written, Scope(5), expression=False) == expected
    # A repo type is never one from outside, whichever way it is asked for.
    assert scope.bind(written, Scope(5)) is None
    assert scope.bind_prefix(written, Scope(5)) is None


def test_a_type_nested_in_one_around_the_scope_comes_first() -> None:
    scope = _scope(Usings(("Acme.Core",)))
    inside = Scope(5, owners=frozenset({"Order"}))
    assert scope.lookup("Line", inside, expression=False) == _repo("Acme.Core", "Line", "Order")
    assert scope.lookup("Line", Scope(5), expression=False) is None


def test_a_member_path_stops_at_the_repo_type() -> None:
    found = _scope(Usings(("Acme.Core",))).lookup("Order.Empty", Scope(5), expression=True)
    assert found == _repo("Acme.Core", "Order")


def test_a_full_name_no_type_has_is_not_read_as_its_head() -> None:
    scope = _scope(types=(RepoType(None, None, "Acme"),))
    assert scope.lookup("global::Acme.Core.Order", Scope(5), expression=False) is None
    assert scope.lookup("global::Acme", Scope(5), expression=False) == _repo(None, "Acme")


def test_an_outside_type_is_still_found() -> None:
    scope = _scope(Usings(("System.Text",)))
    found = scope.lookup("StringBuilder", Scope(5), expression=False)
    assert isinstance(found, Found)
    assert found.type.fqn == "System.Text.StringBuilder"
    assert scope.bind("StringBuilder", Scope(5)) == found.type


@pytest.mark.parametrize(
    ("name", "member", "arguments", "expected"),
    [
        pytest.param("System.Collections.Generic.List`1", "Shuffle", 0, False, id="no such member"),
        pytest.param("System.IO.MemoryStream", "ReadAtLeast", 2, True, id="of the base class"),
        pytest.param("System.IO.MemoryStream", "ReadAtLeast", 3, True, id="optional, given"),
        pytest.param("System.IO.MemoryStream", "ReadAtLeast", 4, False, id="more than it takes"),
        pytest.param("System.IO.MemoryStream", "ReadAtLeast", None, True, id="any count"),
        pytest.param(
            "Microsoft.Extensions.DependencyInjection.IServiceCollection",
            "GetEnumerator",
            0,
            True,
            id="of an interface above its interfaces",
        ),
        pytest.param("System.Text.StringBuilder", "AppendFormat", 9, True, id="params"),
        pytest.param("Vendor.Client", "Save", 0, None, id="a type that is not here"),
    ],
)
def test_the_catalog_says_what_a_type_may_have(
    name: str, member: str, arguments: int | None, expected: bool | None
) -> None:
    assert type_catalog().may_have(name, member, arguments) is expected


def test_a_type_with_a_base_that_is_not_here_may_have_anything() -> None:
    types = {"Near": [1, "Acme.Far", "", "Own:0"], "Alone": [1, "", "", "Own:0"]}
    catalog = TypeCatalog({"frames": ["net8.0"], "namespaces": {"Acme": types}})
    assert catalog.may_have("Acme.Near", "Other", 0) is None
    assert catalog.may_have("Acme.Near", "Own", 0) is True
    assert catalog.may_have("Acme.Alone", "Other", 0) is False

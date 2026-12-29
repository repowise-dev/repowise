"""References into third-party packages and the standard library: the record kept for them.

A call whose callee an import binds to an ``external:`` node has no repo symbol
to point at, so it never becomes a graph edge. It is still a fact worth keeping:
"``api/users.py::get_user`` calls ``requests.get`` at line 42". The resolver
writes one :class:`ExternalCallSite` per such call it can prove
(:meth:`CallResolver._external_call_site`), the graph builder collects them, and
they are stored in their own table so no graph metric moves.

For a language whose type names bind to fully qualified ones (Java, C#), the same
record also holds the file's other references to external types, each with its
:data:`ExternalRefKind`: the import itself, a type named in a declaration, an
annotation, a superclass, a construction and a static call. Standard library
types (``java.lang.Thread``) are kept too, with no graph node.
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, fields
from typing import Any, Literal, NamedTuple

#: Bump when what is recorded changes; a store stamped with another version is
#: incomplete, and the next update rebuilds the graph in full to refill it.
#: 2: calls on a module that jest.mock or vi.mock replaced are no longer
#: recorded as calls into the package (#6429).
#: 3: Java and C# references, each row with its ``kind``.
#: 4: Python and JS calls on a value of a library's type, outside test files.
#: 5: a Java call on a variable named like a field is no longer read as the
#: field's where the variable's type is not read.
EXTERNAL_CALL_SITES_VERSION = 5

#: Languages whose references into packages are recorded, to the ecosystem
#: their imports come from.
EXTERNAL_CALL_ECOSYSTEMS: dict[str, str] = {
    "python": "pypi",
    "javascript": "npm",
    "typescript": "npm",
    "java": "maven",
    "csharp": "nuget",
}

#: How a row's reference is written. ``call`` is a call on a value (Python and
#: JS calls, and a Java call on a receiver whose declared type binds), ``new``
#: a construction, ``static_call`` a call on a type name or through a static
#: import. The rest run no code of the package: ``import`` is the statement,
#: ``type`` a type named in a declaration, cast or ``catch`` (in C# also the type
#: a static member is read from, with the member in ``symbol_path``), ``annotation``
#: and ``extends`` (superclasses and implemented interfaces).
ExternalRefKind = Literal["import", "type", "annotation", "extends", "new", "static_call", "call"]

#: The kinds that run the package's code.
CALL_KINDS: frozenset[str] = frozenset({"call", "static_call", "new"})

#: ``named``, ``module`` and ``default`` are Python and JS import bindings. A
#: type name binds ``explicit`` (a single-type or static import), ``wildcard``
#: (the one on-demand import that can supply it), ``implicit`` (``java.lang``),
#: ``namespace`` (the type catalog places it in a namespace the C# file imports
#: or sits in) or ``qualified`` (written out in full).
#:
#: A Python or JS call on a value of a library's type says how that type is known: it is
#: ``declared`` for the value, the value was ``constructed`` by calling the class or
#: ``returned`` by a factory of the library, or the value's own class is the repo's and the
#: method ``inherited`` from the library's.
ExternalBinding = Literal[
    "named",
    "module",
    "default",
    "explicit",
    "wildcard",
    "implicit",
    "namespace",
    "qualified",
    "declared",
    "constructed",
    "returned",
    "inherited",
]

#: The bindings that rest on the type of the receiver, not on an import of the callee.
TYPED_BINDINGS: frozenset[str] = frozenset({"declared", "constructed", "returned", "inherited"})

_TYPES_ONLY = re.compile(r"(mypy_boto3|types_boto3|types_aiobotocore|types_aioboto3)(_\w+)?")


def only_declares_types(package: str) -> bool:
    """Whether *package* holds type declarations and no code. A call on such a type runs the
    library it describes (``boto3``), never this package."""
    return _TYPES_ONLY.fullmatch(package) is not None


class BoundType(NamedTuple):
    """A type name bound to a non-repo type by a language's own rules."""

    fqn: str
    package: str
    binding: ExternalBinding
    #: The ``external:`` node of the import that bound it, empty for none.
    external_node: str


@dataclass(frozen=True, slots=True)
class ExternalCallSite:
    """One reference into a package, bound by an import of the caller's file or by the
    library type of the value it is on."""

    file_path: str
    line: int
    #: The innermost symbol holding the reference, ``<file>::__module__`` outside
    #: every symbol (an import).
    caller_symbol_id: str
    ecosystem: str
    #: The import specifier the resolver keyed (``os.path``, ``lodash/merge``);
    #: for a call on a typed value, the type's full name (``httpx.Client``);
    #: for a bound type name, the type's fully qualified name (``java.lang.Thread``),
    #: a C# generic with its arity (``System.Collections.Generic.List`1``).
    module: str
    #: The root of ``module``: an import name, not always the distribution. For
    #: a type, its package (``java.lang``).
    package: str
    #: ``external:<module>``, the import target's graph node id; empty when the
    #: import made no node (a standard library type).
    external_node: str
    #: The name as the caller's file writes it (``np``, ``thread``, ``Map.Entry``,
    #: ``self.client``), ``make()`` for a call on what another call gave, empty where the
    #: receiver is written another way (``pool[0]``).
    local_name: str
    #: The dotted path inside ``module`` that is called (``linalg.norm``); empty
    #: when the module object itself is called (CommonJS ``express()``) and for
    #: a reference that calls nothing. ``<init>`` for a construction.
    symbol_path: str
    binding: ExternalBinding
    kind: ExternalRefKind = "call"

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Any) -> ExternalCallSite:
        return cls(**{f.name: data[f.name] for f in fields(cls) if f.name in data})


def package_root(ecosystem: str, module: str) -> str:
    """The package an import specifier belongs to: ``os`` for ``os.path``,
    ``@scope/pkg`` for ``@scope/pkg/sub``, ``lodash`` for ``lodash/merge``."""
    if ecosystem == "pypi":
        return module.split(".", 1)[0]
    parts = module.split("/")
    if module.startswith("@") and len(parts) >= 2:
        return "/".join(parts[:2])
    return parts[0]

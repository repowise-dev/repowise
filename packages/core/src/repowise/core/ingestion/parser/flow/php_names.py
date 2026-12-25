"""What the names of one PHP file mean: ``namespace`` and ``use`` settle the full name of
every class and function a file writes, so facts hold full names and need no lookup.
They are lower case: PHP does not tell them apart."""

from __future__ import annotations

from ...languages.php_same_namespace import qualify_php_name
from ...type_engine.facts import UNREAD, TRef

_SCALARS = {
    **dict.fromkeys(
        [
            "int",
            "integer",
            "positive-int",
            "negative-int",
            "non-negative-int",
            "non-positive-int",
            "non-zero-int",
            "int-mask",
            "int-mask-of",
        ],
        "int",
    ),
    **dict.fromkeys(["float", "double", "number", "numeric"], "float"),
    **dict.fromkeys(["bool", "boolean", "true", "false"], "bool"),
    **dict.fromkeys(
        [
            "string",
            "non-empty-string",
            "numeric-string",
            "literal-string",
            "lowercase-string",
            "non-empty-lowercase-string",
            "non-falsy-string",
            "truthy-string",
            "callable-string",
            "array-key",
            "scalar",
            "resource",
            "enum-string",
            "trait-string",
            "key-of",
        ],
        "string",
    ),
}
_LISTS = frozenset(
    [
        "array",
        "list",
        "iterable",
        "non-empty-array",
        "non-empty-list",
        "associative-array",
        "callable-array",
    ]
)
_NOTHING = frozenset({"null", "void"})
_ENDS = frozenset({"never", "never-return", "never-returns", "no-return", "noreturn"})
_ANY = frozenset({"mixed", "object", "value-of", "template-type"})

THIS: TRef = ("static",)


class Names:
    """The names in scope where a type or a call is written."""

    def __init__(self, space: str = "") -> None:
        self.space = space.lower()
        self._classes: dict[str, str] = {}
        self._functions: dict[str, str] = {}
        self._known: dict[str, str] = {}
        #: The type parameters in scope, those of the class and of the function.
        self.tparams: frozenset[str] = frozenset()
        #: Types a class docblock names (``@phpstan-type``).
        self.aliases: dict[str, TRef] = {}
        #: What ``parent`` is, None outside a class with one.
        self.parent: TRef = None

    def use(self, clauses: list[tuple[str, str]], *, functions: bool) -> None:
        if functions:
            self._functions.update((local.lower(), name.lower()) for name, local in clauses)
        else:
            self._classes.update((local.lower(), name.lower()) for name, local in clauses)

    def full(self, name: str) -> str:
        """The full name of the class written *name*."""
        found = self._known.get(name)
        if found is None:
            found = self._known[name] = self._qualified(name.lower())
        return found

    def _qualified(self, name: str) -> str:
        if name.startswith("namespace\\"):
            return f"{self.space}\\{name[10:]}" if self.space else name[10:]
        head, sep, rest = name.partition("\\")
        if head in self._classes:  # which is all but a few
            return self._classes[head] + sep + rest
        return qualify_php_name(name, self.space or None, {})

    def functions(self, name: str) -> tuple[str, ...]:
        """The full names a call of the function *name* may mean, in the order PHP tries."""
        name = name.lower()
        if "\\" in name:
            return (self.full(name),)
        used = self._functions.get(name)
        if used is not None:
            return (used,)
        return (f"{self.space}\\{name}", name) if self.space else (name,)

    def type(self, name: str, args: tuple[TRef, ...] = ()) -> TRef:
        """The type *name* writes."""
        word = name.lower()
        if word in _SCALARS:
            return ("scalar", _SCALARS[word])
        if word in _LISTS:
            return ("arr", args[-1] if args else None)
        if word in _NOTHING:
            return ("null",)
        if word in _ENDS:
            return ("never",)
        if word in ("self", "static"):
            return (word,)
        if word == "parent":
            return self.parent or UNREAD
        if word in ("callable", "closure", "\\closure", "pure-callable"):
            return ("fn", None, None)
        if word in ("class-string", "interface-string"):
            return ("classof", args[0] if args else None)
        if word in _ANY:
            return UNREAD
        if name in self.tparams:
            return ("tparam", name)
        if name in self.aliases:
            return self.aliases[name]
        return ("n", self.full(name), args, None)

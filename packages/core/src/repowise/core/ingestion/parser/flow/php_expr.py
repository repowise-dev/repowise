"""PHP expressions as the forms :mod:`...type_engine.languages.php.reading` evaluates."""

from __future__ import annotations

import re
from collections.abc import Iterable
from typing import Any, ClassVar

from ...language_data import get_builtin_calls
from ...type_engine.facts import Expr, TRef
from ...type_engine.limits import MAX_NESTING
from .definitions import State, Unit, ref
from .php_doc import read_doc
from .php_names import Names

_CLASS_NAMES = frozenset({"name", "qualified_name", "relative_name", "relative_scope"})
_MEMBERS = frozenset({"member_access_expression", "nullsafe_member_access_expression"})
_METHODS = frozenset({"member_call_expression", "nullsafe_member_call_expression"})
_STRING: Expr = ("lit", "string")
_BOOL: Expr = ("lit", "bool")
_INT: Expr = ("lit", "int")
#: Literals with nothing inside to read.
_LEAVES: dict[str, Expr] = {
    "integer": _INT,
    "float": ("lit", "float"),
    "boolean": _BOOL,
    "null": ("null",),
    "nowdoc": _STRING,
    "name": None,  # a constant
    "qualified_name": None,
}
#: Strings that may have expressions inside.
_TEXTS = frozenset({"heredoc", "encapsed_string", "shell_command_expression"})
_TRUTHS = frozenset(
    ["==", "!=", "===", "!==", "<", ">", "<=", ">=", "<>", "&&", "||", "and", "or", "xor", "!"]
)
_CASTS = {"int": "int", "integer": "int", "string": "string", "bool": "bool", "float": "float"}
#: Pieces of a string that are only text.
_PLAIN = frozenset({"string_content", "escape_sequence"})
#: What a class writes for its own object.
_OWN = frozenset({"$this", "self", "static", "parent"})
_CLASS_TEXT = re.compile(r"\\{0,2}(?:[A-Z]\w*\\{1,2})+[A-Z]\w*")
#: Functions whose calls are no edges and are not looked up.
_BUILTINS = get_builtin_calls("php")
_LOGICAL = frozenset({"&&", "and", "||", "or"})
#: What every test has in it that says which class something is.
_TELLS = re.compile(rb"instanceof|is_a|is_subclass_of|get_class|::\s*class", re.IGNORECASE)
#: Operators that say something of their operands, or run only one of them.
_TESTING = _LOGICAL | {"instanceof", "??"}
#: After this many calls in a row, what they give is a definition of its own.
_LINKS = 24
#: Array literals with more entries are read as a plain list of one element type.
_MAX_SHAPE = 24


def text(node: Any) -> str:
    if node is None:
        return ""
    written: str = node.text.decode("utf-8", "replace")
    return written


def named(node: Any) -> list[Any]:
    return [c for c in node.named_children if c.type != "comment"]


# A node keeps its list of children, so these find in one step what takes a lookup for
# each field, which stays the way where a comment or a brace stands in between.


def member(node: Any) -> tuple[Any, Any]:
    """What stands before the arrow or colons of a member read or called, and its name."""
    found = node.children
    if 3 <= len(found) <= 4 and found[1].type != "comment" and found[2].type != "comment":
        return found[0], found[2]
    owner = node.child_by_field_name("object") or node.child_by_field_name("scope")
    return owner, node.child_by_field_name("name")


def operands(node: Any) -> tuple[Any, str, Any]:
    """The left side, the operator and the right side of an operation or assignment."""
    found = node.children
    if len(found) == 3 and not found[1].is_named:
        return found[0], found[1].type.lower(), found[2]
    op = node.child_by_field_name("operator")
    return node.child_by_field_name("left"), text(op).lower(), node.child_by_field_name("right")


def variable(node: Any) -> str | None:
    """``$x`` of a plain variable, None for ``$$x``."""
    name = text(node)
    return None if name[1:2] in ("$", "{") else name


def path_of(node: Any) -> str | None:
    """A variable, or what is read from one with fixed names (``$this.user``,
    ``self::.cache``, ``$x.name()``): what a test or an assignment can say more of."""
    kind = node.type
    if kind == "variable_name":
        return variable(node)
    called = kind in _METHODS
    if kind in _MEMBERS or (called and not named(node.children[-1])):
        owner, name = member(node)
        head = path_of(owner) if name.type == "name" else None
        call = "()" if called else ""
        return f"{head}.{text(name)}{call}" if head else None
    if kind == "scoped_property_access_expression":
        scope, name = member(node)
        own = scope.type in _CLASS_NAMES and text(scope).lower() in ("self", "static")
        held = variable(name) if own and name.type == "variable_name" else None
        return f"self::.{held}" if held else None
    if kind == "subscript_expression" and len(named(node)) == 2:
        base, key = path_of(named(node)[0]), written_key(named(node)[1])
        return f"{base}.[{key}]" if base and key and "." not in key else None
    if kind == "parenthesized_expression" and len(named(node)) == 1:
        return path_of(named(node)[0])
    return None


def written_key(node: Any) -> str | None:
    """An array key that is written out."""
    if node.type == "integer":
        return text(node)
    if node.type in ("string", "encapsed_string"):
        body = named(node)
        if len(body) == 1 and body[0].type == "string_content":
            return text(body[0])
    return None


def readers(cls: type, prefix: str) -> dict[str, Any]:
    """The methods of *cls* that read one kind of node each, by the kind."""
    return {n.removeprefix(prefix): getattr(cls, n) for n in dir(cls) if n.startswith(prefix)}


#: ``(...)`` with room for spaces.
_LONGEST_PLACEHOLDER = 10


def _is_placeholder(arguments: Any) -> bool:
    return any(c.type == "variadic_placeholder" for a in named(arguments) for c in named(a))


class Function:
    """The variables of one function, closure or file while it is read."""

    def __init__(self, up: Function | None = None) -> None:
        self.up = up
        self.state = State()
        #: Every definition of each variable, for what may see any of them.
        self.held: dict[str, list[int]] = {}
        #: Variables a closure takes by reference, and the definition that is all of theirs.
        self.shared: dict[str, int] = {}
        self.returns: list[Expr] = []
        self.yields: list[Expr] = []
        self.breaks: list[list[State]] = []
        self.continues: list[list[State]] = []


class PhpUnit(Unit):
    """The body of one PHP function."""

    def __init__(self) -> None:
        super().__init__()
        self._narrowings: dict[Expr, int] = {}
        self._told: set[int] = set()
        #: Variables handed to a call: ``(name, target, position, label, numbers)``.
        self.handed: list[tuple[str, Expr, int, str | None, tuple[int, ...]]] = []
        #: The variables a member is read of.
        self.owners: set[str] = set()
        #: The properties of its own object the function assigns, ``*`` for any.
        self.writes: set[str] = set()
        #: The methods it calls on its own object.
        self.runs: set[str] = set()

    def narrow(self, value: Expr, wanted: Expr, truth: bool) -> int:
        """The definition of *value* behind a test, one for all tests that say the same."""
        made = ("narrow", value, wanted, truth)
        number = self._narrowings.get(made)
        if number is None:
            number = self._narrowings[made] = self.define(made)
            self._told.add(number)
        return number

    def join(self, states: Iterable[State]) -> State:
        """The state where *states* meet. What a test told apart is one again there."""
        every = list(states)
        first = len(self.defs)
        met = super().join(every)
        if not self._narrowings:
            return met
        for name, ids in list(met.names.items()):
            if len(ids) == 1 and ids[0] >= first:
                made = self.defs[ids[0]]
                assert made is not None
                whole = self._whole(made[1])
                if len(whole) < len(made[1]) // 2:
                    met.names[name] = whole
                continue
            if self._told.isdisjoint(ids):
                continue
            if "." not in name and any(s.live and name not in s.names for s in every):
                ids = (*ids, *self._untested(ids))
            if len(ids) > 1:
                met.names[name] = self._whole(ids)
        return met

    def _untested(self, ids: tuple[int, ...]) -> list[int]:
        """What the tested of *ids* are without a test, where no assignment stands behind
        them: ``$this``, or a variable from elsewhere."""
        found = []
        for number in ids:
            value: Expr = ("use", (number,))
            while value is not None and value[0] == "use" and len(value[1]) == 1:
                made = self.defs[value[1][0]]
                if made is None or made[0] != "narrow":
                    break
                value = made[1]
            else:
                found.append(self.define(value))
        return found

    def _whole(self, ids: tuple[int, ...]) -> tuple[int, ...]:
        """*ids* without a definition that only says more of what others of them hold."""
        held = set(ids)
        pending = sorted(held)
        while pending:
            number = pending.pop()
            made = self.defs[number]
            if number not in held or made is None or made[0] != "narrow":
                continue
            _, value, wanted, truth = made
            if value is not None and value[0] == "use":
                base = set(value[1])
            else:
                base = {i for i in held if self.defs[i] == value}
            other = self._narrowings.get(("narrow", value, wanted, not truth))
            if other in held:
                base = base or {self.define(value)}
                held = held - {number, other} | base
                pending = sorted({*pending, *base})
            elif base and base <= held:
                held.discard(number)
        return tuple(sorted(held))


class ExpressionReader:
    """Reads expressions where they stand, in the state there."""

    #: ``_read_<kind>`` by kind.
    _readers: ClassVar[dict[str, Any]] = {}

    def __init_subclass__(cls) -> None:
        cls._readers = readers(cls, "_read_")

    def __init__(self, names: Names, unit: PhpUnit, function: Function) -> None:
        self.names = names
        self.unit = unit
        self.function = function
        #: The last part of every dotted path bound so far: most reads are of none of them.
        self.ends: set[str] = set()

    @property
    def state(self) -> State:
        return self.function.state

    # -- Hooks -------------------------------------------------------------

    def closure_body(self, node: Any) -> None:
        raise NotImplementedError

    def anonymous_class(self, node: Any) -> Expr:
        raise NotImplementedError

    def called(self, call: Any, name: str, at: int, line: int, owner: str | None) -> None:
        """A call was read: of *name*, which stands at byte *at*, on what *owner* writes."""

    def assigned_property(self, owner: Any, name: str, number: int) -> None:
        """An object's property was assigned."""

    # -- Variables ---------------------------------------------------------

    def bind(self, path: str, value: Expr) -> int:
        number = self.unit.define(value)
        self._note(path, number)
        self.state.bind(path, (number,))
        return number

    def _note(self, path: str, number: int) -> None:
        if "." in path:
            self.ends.add(path.rpartition(".")[2])
        else:
            self.function.held.setdefault(path, []).append(number)

    def _known(self, node: Any, end: str, otherwise: Expr) -> Expr:
        """What is known here of the path *node*, which ends in *end*."""
        path = path_of(node) if end in self.ends else None
        return self._held(path) if path is not None and path in self.state.names else otherwise

    def assign(self, target: Any, value: Expr) -> None:
        """Give *target*, which may come apart, *value*."""
        kind = target.type
        if kind == "variable_name":
            name = variable(target)
            if name is not None:
                self.bind(name, value)
        elif kind in _MEMBERS or kind == "scoped_property_access_expression":
            self._assign_property(target, value)
        elif kind == "subscript_expression":
            self._assign_element(target, value)
        elif kind in ("list_literal", "array_creation_expression"):
            self._assign_parts(target, value)
        elif kind == "by_ref" or kind == "parenthesized_expression":
            self.assign(named(target)[0], value)
        else:
            self.read(target)
            if kind == "dynamic_variable_name":
                self.forget_variables()

    def forget_variables(self) -> None:
        """Any variable may have been assigned."""
        unknown = (self.unit.define(None),)
        names = self.state.names
        self.function.state.names = {
            n: names[n] if n == "$this" else unknown for n in names if "." not in n
        }

    def _assign_property(self, target: Any, value: Expr) -> None:
        held = self._declared(target)
        path = path_of(target)
        if path is None:
            return
        self._assign_twins(target, path, value)
        self.bind(path, ("assigned", held, value))
        owner, name = member(target)
        self.assigned_property(owner, f"${text(name).lstrip('$')}", self.unit.define(value))

    def _assign_twins(self, target: Any, path: str, value: Expr) -> None:
        """Another variable that holds the same object sees its property assigned."""
        root, _, end = path.partition(".")
        ids = self.state.names.get(root)
        if not ids or end not in self.ends:
            return
        for name in [n for n in self.state.names if n.endswith(f".{end}")]:
            twin = name.partition(".")[0]
            if twin != root and self._origin(self.state.names.get(twin, ())) == self._origin(ids):
                self.state.bind(name, (self.unit.define(value),))

    def _origin(self, ids: tuple[int, ...]) -> tuple[int, ...]:
        """The definitions that *ids* only hand on."""
        while len(ids) == 1 and (made := self.unit.defs[ids[0]]) and made[0] == "use":
            ids = made[1]
        return ids

    def _declared(self, target: Any) -> Expr:
        """The property *target* as its class declares it."""
        owner, name = member(target)
        if target.type == "scoped_property_access_expression":
            return ("prop", self.scope(owner), f"${text(name).lstrip('$')}")
        held = self.read(owner)
        self._owns(owner)
        return ("prop", held, f"${text(name)}") if name.type == "name" else self.read(name)

    def _assign_element(self, target: Any, value: Expr) -> None:
        """``$a[k] = value``: *$a* is the array it was, with one more element."""
        inner = named(target)
        base = inner[0]
        key = self.read(inner[1]) if len(inner) > 1 else None
        before = self.read(base)
        if path_of(base) is not None or base.type == "subscript_expression":
            self.assign_quietly(base, ("put", before, key, value))

    def assign_quietly(self, target: Any, value: Expr) -> None:
        """:meth:`assign` where the target was read already, and stays the same object."""
        path = path_of(target)
        if path is not None:
            number = self.unit.define(value)
            self._note(path, number)
            self.state.names[path] = (number,)
            for known in [n for n in self.state.names if n.startswith(f"{path}.[")]:
                del self.state.names[known]
            self._keep_element(target, value)
        elif target.type == "subscript_expression":
            inner = named(target)
            quiet = self._keyed(inner[1]) if len(inner) > 1 else None
            self.assign_quietly(inner[0], ("put", self.read(inner[0]), quiet, value))

    def _keep_element(self, target: Any, value: Expr) -> None:
        """What ``$this->list[] = $x`` says of the property."""
        of = target.type in _MEMBERS or target.type == "scoped_property_access_expression"
        if of and value is not None and value[0] == "put":
            owner, name = member(target)
            alone = ("put", ("shape", (), ()), *value[2:])
            self.assigned_property(owner, f"${text(name).lstrip('$')}", self.unit.define(alone))

    def _assign_parts(self, target: Any, value: Expr) -> None:
        source = ref((self.unit.define(value),))
        position = 0
        key: Any = None
        waiting: Any = None
        for child in target.children:
            if child.type == "array_element_initializer":
                inner = named(child)
                at = self._keyed(inner[0]) if len(inner) == 2 else ("lit", "int", str(position))
                self.assign(inner[-1], ("item", source, at))
            elif child.type == "=>":
                key, waiting = waiting, None
            elif child.type in (",", "]", ")"):
                if waiting is not None:
                    at = self._keyed(key) if key is not None else ("lit", "int", str(position))
                    self.assign(waiting, ("item", source, at))
                position, key, waiting = position + (child.type == ","), None, None
            elif child.is_named and child.type != "comment":
                waiting = child
                continue
            if child.type == "array_element_initializer":
                waiting = None

    def _keyed(self, node: Any) -> Expr:
        """A key as what it selects."""
        key = written_key(node)
        kind = "int" if node.type == "integer" else "string"
        return ("lit", kind, key) if key is not None else self.read(node)

    # -- Expressions -------------------------------------------------------

    def read(self, node: Any) -> Expr:
        if node is None:
            return None
        kind = node.type
        if kind in _LEAVES:
            return _LEAVES[kind]
        unit = self.unit
        if unit.depth >= MAX_NESTING:
            self._too_deep(node)
            return None
        unit.depth += 1
        reader = self._readers.get(kind)
        made: Expr = None
        if reader is not None:
            made = reader(self, node)
        else:
            for child in node.named_children:
                if child.type not in _PLAIN:
                    self.read(child)
            if kind in _TEXTS:
                made = _STRING
        unit.depth -= 1
        return made

    def _too_deep(self, node: Any) -> None:
        """Keep the calls in *node*, which is not read, as calls of nobody knows what."""
        pending = [node]
        while pending:
            at = pending.pop()
            pending += at.named_children
            if at.type in _METHODS or at.type == "scoped_call_expression":
                owner, name = member(at)
                if name.type == "name":
                    self.site(at, name, None, text(owner))
            elif at.type == "function_call_expression" and at.children[0].type in _CLASS_NAMES:
                self.site(at, at.children[0], None)

    def site(self, call: Any, name: Any, target: Expr, owner: str | None = None) -> None:
        """Keep the *call* written with *name*, of a member of what *owner* writes, and
        what it runs."""
        last = named(name)[-1] if name.type in ("qualified_name", "relative_name") else name
        at = last.start_byte
        if at in self.unit.sites:
            return  # read again behind a test
        called = text(last)
        if owner is None and called in _BUILTINS:
            return
        line = call.start_point[0] + 1
        self.unit.sites[at] = (line, target)
        self.called(call, called, at, line, owner)

    def _read_comment(self, _node: Any) -> Expr:
        return None

    def _read_string(self, node: Any) -> Expr:
        """A string that may name a class keeps its text."""
        if b"\\" not in node.text:
            return _STRING
        name = written_key(node)
        return (
            ("lit", "string", name) if name is not None and _CLASS_TEXT.fullmatch(name) else _STRING
        )

    def _read_parenthesized_expression(self, node: Any) -> Expr:
        inner = named(node)
        return self.read(inner[0]) if len(inner) == 1 else None

    def _read_variable_name(self, node: Any) -> Expr:
        name = variable(node)
        if name is None:
            return None
        held = self._held(name)
        return ("this",) if held is None and name == "$this" else held

    _read_by_ref = _read_parenthesized_expression

    def _held(self, path: str) -> Expr:
        function = self.function
        if path in function.shared:
            return ("use", (function.shared[path],))
        ids = function.state.names.get(path)
        return ("use", ids) if ids else None

    def _read_member_access_expression(self, node: Any) -> Expr:
        held = self._declared(node)
        if not self.ends:
            return held
        return self._known(node, text(member(node)[1]), held)

    _read_nullsafe_member_access_expression = _read_member_access_expression
    _read_scoped_property_access_expression = _read_member_access_expression

    def scope(self, node: Any) -> Expr:
        """What stands before ``::`` or behind ``new``: a class, or an object's class."""
        if node is None:
            return None
        if node.type in _CLASS_NAMES:
            return ("class", self.names.type(text(node)))
        return self.read(node)

    def _read_class_constant_access_expression(self, node: Any) -> Expr:
        inner = named(node)
        held = self.scope(inner[0])
        if len(inner) < 2 or inner[1].type != "name":
            return None
        name = text(inner[1])
        return ("classof", held) if name.lower() == "class" else ("const", held, name)

    def _read_subscript_expression(self, node: Any) -> Expr:
        inner = named(node)
        held = self.read(inner[0])
        if len(inner) < 2:
            return None
        key = self._keyed(inner[1])
        end = f"[{key[2]}]" if key is not None and key[0] == "lit" and len(key) > 2 else ""
        return self._known(node, end, ("item", held, key))

    def _read_array_creation_expression(self, node: Any) -> Expr:
        entries: list[tuple[Any, Expr]] = []
        spread = False
        items = named(node)
        # Where nobody is told the keys, those that are written out need no reading.
        unread = ("string", "integer") if len(items) > _MAX_SHAPE else ()
        for item in items:
            inner = named(item)
            if not inner:
                continue
            if inner[0].type == "variadic_unpacking":
                spread = True
                entries.append((None, ("each", self.read(named(inner[0])[0]))))
            elif len(inner) == 2:
                key = None if inner[0].type in unread else self._keyed(inner[0])
                entries.append((key, self.read(inner[1])))
            else:
                entries.append((None, self.read(inner[0])))
        if (
            not spread
            and len(items) <= _MAX_SHAPE
            and all(key is None or (key[0] == "lit" and len(key) > 2) for key, _ in entries)
        ):
            keys = tuple(str(i) if key is None else key[2] for i, (key, _) in enumerate(entries))
            return ("shape", keys, tuple(value for _, value in entries))
        return ("list", tuple(dict.fromkeys(value for _, value in entries)))

    # -- Calls -------------------------------------------------------------

    def _read_function_call_expression(self, node: Any) -> Expr:
        callee, written = node.children[0], node.children[-1]
        if callee.type in ("name", "qualified_name", "relative_name"):
            name = text(callee)
            target: Expr = ("func", self.names.functions(name))
            self.site(node, callee, target)
            plain = name.lower().lstrip("\\")
            if plain == "get_called_class":
                return ("classof", ("class", self.names.type("static")))
        else:
            target, plain = self.read(callee), ""
        made = self._called(target, written)
        if plain == "extract" and b"EXTR_SKIP" not in written.text:
            self.forget_variables()
        return made

    def _read_member_call_expression(self, node: Any) -> Expr:
        links = []
        owner = node
        while owner.type in _METHODS:
            call = owner
            owner, name = member(call)
            links.append((call, name))
        made = self.read(owner)
        self._owns(owner)
        # From the first call of the chain on, so that a long one nests nothing here.
        for i, (call, name) in enumerate(reversed(links), 1):
            if i % _LINKS == 0:
                made = ref((self.unit.define(made),))
            made = self._method_call(call, name, made)
            if self.ends:
                made = self._known(call, f"{text(name)}()", made)
        return made

    _read_nullsafe_member_call_expression = _read_member_call_expression

    def _read_scoped_call_expression(self, node: Any) -> Expr:
        scope, name = member(node)
        parent = scope.type in _CLASS_NAMES and text(scope).lower() == "parent"
        held = self.scope(scope)
        return self._method_call(node, name, ("parent", held) if parent else held)

    def _method_call(self, node: Any, name: Any, owner: Expr) -> Expr:
        target: Expr = None
        on = text(node.children[0])
        if name.type == "name":
            target = ("method", owner, f"{text(name).lower()}()")
            self.site(node, name, target, on)
        else:
            self.read(name)
        made = self._called(target, node.children[-1])
        own = on.lower() in _OWN
        if own and target is not None:
            self.unit.runs.add(target[2])
        if self.ends:
            self._run(node, name, target, own)
        return made

    def _owns(self, node: Any) -> None:
        """A member of *node* is read: keep the variable that is or holds it."""
        while node.type == "subscript_expression":
            node = named(node)[0]
        if node.type == "variable_name":
            self.unit.owners.add(text(node))

    def _run(self, node: Any, name: Any, target: Expr, own: bool) -> None:
        """A method ran, which may have written what is known of its object. *own*: the
        object the code around belongs to."""
        root = "$this" if own else path_of(node.children[0])
        roots = (f"{root}.", "self::.") if own else (f"{root}.",)
        this = f"{root}.{text(name)}()"
        for path in [n for n in self.state.names if n.startswith(roots)]:
            if path.startswith(this):
                continue
            part = path.partition(".")[2] if own else path[len(roots[0]) :]
            part = part.partition(".")[0]
            if not part.startswith("$") and not part.endswith("()"):
                part = f"${part}"
            kept = ("kept", ref(self.state.names[path]), target, part)
            self.state.names[path] = (self.unit.define(kept),)

    def _read_object_creation_expression(self, node: Any) -> Expr:
        inner = named(node)
        if inner[0].type == "anonymous_class":
            return self.anonymous_class(inner[0])
        held = self.scope(inner[0])
        if inner[0].type in ("name", "qualified_name"):
            self.site(node, inner[0], held)
        written = next((c for c in inner if c.type == "arguments"), None)
        return ("new", held, self.arguments(written, held) if written is not None else ())

    def _called(self, target: Expr, written: Any) -> Expr:
        if written.end_byte - written.start_byte < _LONGEST_PLACEHOLDER and _is_placeholder(
            written
        ):
            return target  # ``save(...)`` is the function itself
        return ("call", target, self.arguments(written, target))

    def arguments(self, node: Any, target: Expr) -> tuple[Any, ...]:
        """``(name or None or "...", expression)`` of each argument of a call of *target*.
        A closure among them may take its parameter types from it."""
        read: list[Any] = []
        closures: list[tuple[int, Any]] = []
        for arg in node.named_children:
            if arg.type != "argument":
                continue
            inner = arg.named_children
            label = None
            if len(inner) > 1:
                inner = named(arg)
                label = text(arg.child_by_field_name("name")) or None
            value = inner[-1]
            kind = value.type
            if kind == "variadic_unpacking":
                read.append(("...", self.read(named(value)[0])))
            elif kind in ("anonymous_function", "arrow_function"):
                closures.append((len(read), value))
                read.append((label, None))
            else:
                if kind == "variable_name" and target and target[0] in ("func", "method"):
                    self._hand(value, target, len(read), label)
                read.append((label, self.read(value)))
        plain = tuple(read)
        for at, value in closures:
            read[at] = (read[at][0], self.closure(value, (target, plain, at)))
        return tuple(read)

    def _hand(self, node: Any, target: Expr, at: int, label: str | None) -> None:
        name = text(node)
        ids = self.state.names.get(name)
        if ids and name != "$this" and name not in self.function.shared:
            self.unit.handed.append((name, target, at, label, ids))

    # -- Closures ----------------------------------------------------------

    def _read_anonymous_function(self, node: Any) -> Expr:
        return self.closure(node, None)

    _read_arrow_function = _read_anonymous_function

    def closure(self, node: Any, given_to: Any) -> Expr:
        """A closure, read with what the variables it takes hold where it is written.
        *given_to*: the call it is an argument of, for the types of its parameters."""
        outer = self.function
        inner = Function(outer)
        if node.type == "arrow_function":
            inner.state = outer.state.copy()
            inner.shared = dict(outer.shared)
        else:
            self._captured(node, outer, inner)
        self.function = inner
        if given_to is not None and _rebinds(given_to[0]):
            self.bind("$this", None)
        doc = read_doc(self.comment(node), self.names)
        params: list[TRef] = []
        for i, param in enumerate(named(node.child_by_field_name("parameters") or node)):
            if node.child_by_field_name("parameters") is None or not param.type.endswith(
                "parameter"
            ):
                break
            name = variable(param.child_by_field_name("name")) or ""
            written = self.param_type(param, doc.params.get(name[1:]))
            params.append(written)
            rest = param.type == "variadic_parameter"
            handed = ("handed", *given_to, i) if given_to is not None and written is None else None
            self.bind(name, ("given", written, handed, rest))
        ret = self.written_type(node.child_by_field_name("return_type"), doc.ret)
        body = node.child_by_field_name("body")
        if node.type == "arrow_function":
            value = self.read(body)
        else:
            self.closure_body(body)
            value = returned(inner)
        self.function = outer
        return ("closure", tuple(params), ret, value, bool(inner.yields))

    def _captured(self, node: Any, outer: Function, inner: Function) -> None:
        clause = next((c for c in node.children if c.type == "anonymous_function_use_clause"), None)
        for used in named(clause) if clause is not None else ():
            by_ref = used.type == "by_ref"
            name = variable(named(used)[0] if by_ref else used)
            if name is None:
                continue
            if by_ref and name not in outer.shared:
                # Either side may assign it at any time.
                outer.shared[name] = self.unit.define(None)
            if name in outer.shared:
                inner.shared[name] = outer.shared[name]
                inner.held[name] = outer.held.setdefault(name, [])
            elif name in outer.state.names:
                inner.state.names[name] = outer.state.names[name]
        if clause is None:
            return
        # What was tested or assigned below a variable it takes still stands.
        for path, ids in outer.state.names.items():
            if "." in path and path.partition(".")[0] in inner.state.names:
                inner.state.names[path] = ids

    def comment(self, node: Any) -> str | None:
        before = node.prev_sibling
        while before is not None and before.type == "attribute_list":
            before = before.prev_sibling
        return text(before) if before is not None and before.type == "comment" else None

    # -- Types -------------------------------------------------------------

    def param_type(self, param: Any, doc: TRef) -> TRef:
        return self.written_type(param.child_by_field_name("type"), doc)

    def written_type(self, node: Any, doc: TRef) -> TRef:
        """The type *node* writes and the docblock's of the same thing."""
        native = self.type(node) if node is not None else None
        if doc is None or native is None:
            return doc if native is None else native
        return native if doc == native else ("doc", native, doc)

    def type(self, node: Any) -> TRef:
        kind = node.type
        if kind in ("named_type", "primitive_type", "name", "qualified_name", "relative_name"):
            return self.names.type(text(node))
        inner = [c for c in named(node) if not c.type.endswith("modifier")]
        if kind == "optional_type":
            return ("union", (self.type(inner[0]), ("null",))) if inner else ("unread",)
        if kind in ("union_type", "type_list", "disjunctive_normal_form_type"):
            return ("union", tuple(map(self.type, inner)))
        if kind == "intersection_type":
            return ("both", tuple(map(self.type, inner)))
        return self.type(inner[0]) if len(inner) == 1 else ("unread",)

    # -- Operators ---------------------------------------------------------

    def _read_assignment_expression(self, node: Any) -> Expr:
        left, _, right = operands(node)
        value = self.read(right)
        self.assign(left, value)
        path = path_of(left)
        return self._held(path) if path is not None and path in self.state.names else value

    def _read_reference_assignment_expression(self, node: Any) -> Expr:
        """``$a = &$b``: two names of one variable, which either may assign from here on."""
        left, right = node.child_by_field_name("left"), node.child_by_field_name("right")
        value = self.read(right)
        if left.type == right.type == "variable_name":
            unknown = self.unit.define(None)
            for name in (variable(left), variable(right)):
                if name is not None:
                    self.function.shared.setdefault(name, unknown)
            return value
        self.assign(left, value)
        path = path_of(right)
        while right.type in ("subscript_expression", *_MEMBERS):
            right = named(right)[0]
        root = variable(right) if right.type == "variable_name" else None
        if root is not None and root != "$this":
            self.bind(root, None)
        elif path is not None:
            self.state.forget_paths(path)
            self.state.names.pop(path, None)
        return value

    def _read_augmented_assignment_expression(self, node: Any) -> Expr:
        left, op, right = operands(node)
        before, value = self.read(left), self.read(right)
        if op == "??=":
            made: Expr = ("coalesce", before, value)
        elif op == "+=":
            made = ("sum", before, value)
        else:
            made = ("lit", "string" if op == ".=" else "int")
        self.assign_quietly(left, made) if left.type == "subscript_expression" else self.assign(
            left, made
        )
        return made

    def _read_binary_expression(self, node: Any) -> Expr:
        # ``a . b . c ...`` nests to the left as deep as it is long.
        rest: list[tuple[str, Any]] = []
        left, op, right = operands(node)
        while op not in _TESTING and left.type == "binary_expression":
            rest.append((op, right))
            left, op, right = operands(left)
        made = self._operation(left, op, right)
        for op, right in reversed(rest):
            made = _result(op, made, self.read(right))
        return made

    def _operation(self, left: Any, op: str, right: Any) -> Expr:
        if op == "instanceof":
            self.read(left)
            self.scope(right)
            return ("lit", "bool")
        first = self.read(left)
        if op == "??":
            before = self.state.copy()
            second = self.read(right)
            self.function.state = self.unit.join([before, self.state])
            return ("coalesce", first, second)
        if op in _LOGICAL:
            before = self.state.copy()
            yes, no = self.assumed(left)
            self.function.state = yes if op in ("&&", "and") else no
            self.read(right)
            self.function.state = self._with_new(before, self.state)
            return ("lit", "bool")
        return _result(op, first, self.read(right))

    def _with_new(self, before: State, after: State) -> State:
        """*before*, where what was read since may have bound more."""
        for name, ids in after.names.items():
            known = before.names.get(name, ())
            if "." in name or known == ids:
                continue
            new = {i for i in ids if not self._narrows(i, known)}
            if known or new:
                before.names[name] = tuple(sorted({*known, *new}))
        return before

    def _narrows(self, number: int, known: tuple[int, ...]) -> bool:
        """Whether definition *number* only says more of what *known* holds, or, with
        nothing known, of a variable that nothing here assigns."""
        while (made := self.unit.defs[number]) is not None and made[0] == "narrow":
            inner = made[1]
            if inner is None or inner[0] != "use":
                return not known
            if set(inner[1]) <= set(known):
                return True
            if len(inner[1]) != 1:
                return False
            number = inner[1][0]
        return number in known

    def _read_unary_op_expression(self, node: Any) -> Expr:
        inner = named(node)
        value = self.read(inner[-1]) if inner else None
        sign = node.children[0].type
        return value if sign == "@" else ("lit", "bool" if sign == "!" else "int")

    def _read_error_suppression_expression(self, node: Any) -> Expr:
        return self.read(named(node)[0])

    _read_clone_expression = _read_error_suppression_expression
    _read_print_intrinsic = _read_error_suppression_expression

    def _read_cast_expression(self, node: Any) -> Expr:
        value = self.read(node.child_by_field_name("value"))
        kind = text(node.child_by_field_name("type")).strip("() ").lower()
        if kind in _CASTS:
            return ("lit", _CASTS[kind])
        return ("toarray", value) if kind == "array" else value if kind == "object" else None

    def _read_conditional_expression(self, node: Any) -> Expr:
        test = node.child_by_field_name("condition")
        body, other = node.child_by_field_name("body"), node.child_by_field_name("alternative")
        value = self.read(test)
        self.function.state, otherwise = self.assumed(test)
        first = self.read(body) if body is not None else value
        yes = self.state
        self.function.state = otherwise
        second = self.read(other)
        self.function.state = self.unit.join([yes, self.state])
        return ("coalesce", first, second) if body is None else ("either", (first, second))

    def _read_match_expression(self, node: Any) -> Expr:
        subject = node.child_by_field_name("condition")
        self.read(subject)
        by_truth = text(subject).strip("() ").lower() == "true"
        values: list[Expr] = []
        ends: list[State] = []
        for arm in named(node.child_by_field_name("body")):
            tests = arm.child_by_field_name("conditional_expressions")
            before = self.state
            taken: list[State] = []
            for test in named(tests) if tests is not None else ():
                self.read(test)
                if by_truth:
                    yes, self.function.state = self.assumed(test)
                    taken.append(yes)
            after = self.state
            self.function.state = self.unit.join(taken) if taken else before.copy()
            values.append(self.read(arm.child_by_field_name("return_expression")))
            ends.append(self.state)
            self.function.state = after
        self.function.state = self.unit.join(ends) if ends else self.state
        return ("either", tuple(values))

    def _read_throw_expression(self, node: Any) -> Expr:
        for part in named(node):
            self.read(part)
        self.end()
        return ("never",)

    _read_exit_statement = _read_throw_expression

    def end(self) -> None:
        self.function.state = State(self.state.names, live=False)

    def _read_yield_expression(self, node: Any) -> Expr:
        inner = named(node)
        value: Expr = None
        if inner and inner[0].type == "array_element_initializer":
            parts = [self.read(part) for part in named(inner[0])]
            value = parts[-1] if parts else None
        elif inner:
            value = self.read(inner[0])
        if any(c.type == "from" or text(c).lower() == "yield from" for c in node.children):
            value = ("each", value)
        self.function.yields.append(value)
        return None

    # -- Tests -------------------------------------------------------------

    def assumed(self, test: Any) -> tuple[State, State]:
        """The states behind *test*, which was read here: where it came out true and where
        it came out false. Both at once, so that a nested test is read once. The first may
        be the state before it, which nobody asks for again."""
        if _TELLS.search(test.text) is None:
            return self.state, self.state.copy()
        while test.type == "parenthesized_expression" and named(test):
            test = named(test)[0]
        if test.type == "unary_op_expression" and test.children[0].type == "!":
            yes, no = self.assumed(named(test)[-1])
            return no, yes
        if test.type == "binary_expression":
            return self._assumed_binary(test)
        if test.type == "function_call_expression":
            return self._assumed_call(test)
        if test.type == "assignment_expression":
            return self.assumed(test.child_by_field_name("left"))
        return self.state.copy(), self.state.copy()

    def _assumed_binary(self, test: Any) -> tuple[State, State]:
        left, op, right = operands(test)
        if op in _LOGICAL:
            held, both = self.state, op in ("&&", "and")
            yes, no = self.assumed(left)
            self.function.state = yes if both else no
            then, otherwise = self.assumed(right)
            self.function.state = held
            if both:
                return then, self.unit.join([no, otherwise])
            return self.unit.join([yes, then]), otherwise
        if op == "instanceof":
            subject = named(left)[-1] if left.type == "unary_op_expression" else left
            yes, no = self._told_apart(subject, self.scope(right))
            # ``!$x instanceof A`` as this grammar may read it
            swapped = left.type == "unary_op_expression" and left.children[0].type == "!"
            return (no, yes) if swapped else (yes, no)
        if op in ("===", "==", "!==", "!="):
            for one, other in ((left, right), (right, left)):
                subject = _class_asked(one)
                if subject is not None and other.type.startswith("class_constant"):
                    same = self.narrowed(subject, self.read(other), True)
                    apart = self.state.copy()
                    return (same, apart) if op in ("===", "==") else (apart, same)
        return self.state.copy(), self.state.copy()

    def _assumed_call(self, test: Any) -> tuple[State, State]:
        name = text(test.children[0]).lower().lstrip("\\")
        if name in ("is_a", "is_subclass_of"):
            given = [named(a)[-1] for a in named(test.children[-1]) if named(a)]
            if len(given) >= 2:
                return self._told_apart(given[0], self.read(given[1]))
        return self.state.copy(), self.state.copy()

    def _told_apart(self, subject: Any, wanted: Expr) -> tuple[State, State]:
        return self.narrowed(subject, wanted, True), self.narrowed(subject, wanted, False)

    def narrowed(self, subject: Any, wanted: Expr, truth: bool) -> State:
        after = self.state.copy()
        if subject.type == "assignment_expression":
            subject = subject.child_by_field_name("left")
        while subject.type == "parenthesized_expression" and named(subject):
            subject = named(subject)[0]
            if subject.type == "assignment_expression":
                subject = subject.child_by_field_name("left")
        path = path_of(subject)
        if path is None or path in self.function.shared:
            return after
        value = self._held(path) if path in self.state.names else self.read(subject)
        # What is known below the name stays: it is the same object.
        number = self.unit.narrow(value, wanted, truth)
        if "." in path:
            self.ends.add(path.rpartition(".")[2])
        after.names[path] = (number,)
        return after


def _class_asked(node: Any) -> Any:
    """``$x`` of ``$x::class`` and ``get_class($x)``."""
    if node.type == "class_constant_access_expression":
        inner = named(node)
        if inner[0].type not in _CLASS_NAMES and text(inner[-1]).lower() == "class":
            return inner[0]
    called = node.children[0] if node.type == "function_call_expression" else None
    if text(called).lower().lstrip("\\") == "get_class":
        given = [named(a)[-1] for a in named(node.child_by_field_name("arguments")) if named(a)]
        return given[0] if len(given) == 1 else None
    return None


def _result(op: str, first: Expr, second: Expr) -> Expr:
    """What the operator *op*, which reads both its sides, gives."""
    if op in _TRUTHS:
        return _BOOL
    return ("sum", first, second) if op == "+" else _STRING if op == "." else _INT


def _rebinds(target: Expr) -> bool:
    """Whether *target* runs a closure it is given with another ``$this``: a macro, or
    ``Closure::bind``."""
    if target is None or target[0] != "method" or target[1] is None or target[1][0] != "class":
        return False
    return target[2] == "macro()" or (target[2] == "bind()" and target[1][1] == ("fn", None, None))


def returned(function: Function) -> Expr:
    """What a function without a written return type hands back."""
    ends = [*function.returns, *([("null",)] if function.state.live else [])]
    return ("either", tuple(dict.fromkeys(ends)))

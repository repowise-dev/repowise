"""PHPDoc as types: the tags of one docblock and the types they write."""

from __future__ import annotations

import re
from typing import Any, NamedTuple

from ...type_engine.facts import UNREAD, TRef
from .php_names import THIS, Names

_FRAME = re.compile(r"^[ \t]*(?:/\*\*|\*(?!/))[ \t]?|\*/[ \t]*$", re.MULTILINE)
_TAG = re.compile(r"(?m)^[ \t]*@(?:(?P<tool>phpstan|psalm|phan)-)?(?P<tag>[a-z][\w-]*)")
_TOKEN = re.compile(
    r"\s*(?:(?P<name>\\?[A-Za-z_][\w]*(?:[\\-][A-Za-z_][\w]*)*)|(?P<var>\$\w+)"
    r"|(?P<text>'[^'\n]*'|\"[^\"\n]*\"|-?\d[\d_.]*)|(?P<sign>\.\.\.|::|\[\]|[|&?<>(){}\[\],:=*]))"
)
_NAME = r"\s*(\\?[A-Za-z_]\w*(?:[\\-][A-Za-z_]\w*)*)"
#: One name as a type, as most tags have it, with its variable or in front of prose.
_NAME_OF = re.compile(rf"{_NAME}\s+\$(\w+)")
_NAME_ALONE = re.compile(rf"{_NAME}(?=\s*\Z|\s+[A-Za-z])")
_TEMPLATES = frozenset({"template", "template-covariant", "template-contravariant"})
_USED = _TEMPLATES | frozenset(
    [
        "param",
        "return",
        "var",
        "property",
        "property-read",
        "property-write",
        "method",
        "mixin",
        "extends",
        "implements",
        "use",
        "template-extends",
        "template-implements",
        "template-use",
        "type",
        "import-type",
    ]
)
#: Whether a comment has any of them, before it is taken apart.
_SAYS = re.compile(rf"@(?:(?:phpstan|psalm|phan)-)?(?:{'|'.join(sorted(_USED))})\b")
_MAX_TOKENS = 400
#: A named type of more parts than this is not followed: each may name the one before it
#: several times.
_MAX_PARTS = 400


class Method(NamedTuple):
    name: str
    static: bool
    ret: TRef
    params: tuple[tuple[str, TRef], ...]


class Doc:
    """The tags of a docblock that say something of types."""

    __slots__ = ("bases", "methods", "mixins", "params", "properties", "ret", "tparams", "var")

    def __init__(self) -> None:
        self.params: dict[str, TRef] = {}
        self.ret: TRef = None
        #: ``@var`` by the variable it names, "" for none.
        self.var: dict[str, TRef] = {}
        self.properties: dict[str, TRef] = {}
        self.methods: list[Method] = []
        self.mixins: list[TRef] = []
        #: Generic forms of bases that are written without arguments in the code.
        self.bases: list[TRef] = []
        #: Type parameters with their bounds.
        self.tparams: dict[str, TRef] = {}


_NONE = Doc()


def read_doc(comment: str | None, names: Names) -> Doc:
    """The docblock *comment*. Its type parameters are left in scope in *names*."""
    if comment is None or not comment.startswith("/**") or _SAYS.search(comment) is None:
        return _NONE
    text = _FRAME.sub("", comment)
    tags = list(_TAG.finditer(text))
    if not tags:
        return _NONE
    ends = [m.start() for m in tags[1:]] + [len(text)]
    held = [(m["tag"], m["tool"], text[m.end() : end]) for m, end in zip(tags, ends, strict=True)]
    try:
        return _said(held, names)
    except (IndexError, KeyError, RecursionError, TypeError, ValueError):
        # Prose nobody foresaw costs its own types, never the class it stands on.
        return _NONE


def _said(held: list[tuple[str, str | None, str]], names: Names) -> Doc:
    made = Doc()
    # What a tag names may be written behind its first use, and a tool's tag says more.
    for tag, _tool, body in held:
        if tag in _TEMPLATES:
            _template(made, body, names)
    for tag, tool, body in held:
        if tag == "type" and tool is not None:
            _alias(body, names)
        elif tag == "import-type":
            found = re.match(r"\s*(\w+)\s+from\s+\S+(?:\s+as\s+(\w+))?", body)
            if found is not None:
                names.aliases[found[2] or found[1]] = UNREAD
    for tag, _tool, body in sorted(held, key=lambda one: one[1] is not None):
        reader = _READERS.get(tag)
        if reader is not None:
            reader(made, body, names)
    return made


def _template(made: Doc, body: str, names: Names) -> None:
    found = re.match(r"\s*(\w+)(?:\s+(?:of|as)\s+(.*))?", body, re.DOTALL)
    if found is None:
        return
    names.tparams |= {found[1]}
    made.tparams[found[1]] = _Types(found[2], names).read() if found[2] else None


def _alias(body: str, names: Names) -> None:
    found = re.match(r"\s*(\w+)\s*=?\s*(.*)", body, re.DOTALL)
    if found is not None and found[1] not in names.aliases:
        names.aliases[found[1]] = UNREAD
        made = _Types(found[2], names).read()
        names.aliases[found[1]] = made if _is_small(made) else UNREAD


def _is_small(ref: TRef) -> bool:
    pending: list[Any] = [ref]
    for _ in range(_MAX_PARTS):
        if not pending:
            return True
        pending += [part for part in pending.pop() or () if isinstance(part, tuple)]
    return False


def _named(body: str, names: Names) -> tuple[str | None, TRef]:
    """The variable *body* starts with a type for, and that type."""
    plain = _NAME_OF.match(body)
    if plain is not None:
        return plain[2], names.type(plain[1])
    types = _Types(body, names)
    t = types.read()
    return types.variable(), t


def _param(made: Doc, body: str, names: Names) -> None:
    name, t = _named(body, names)
    if name is not None:
        made.params[name] = t


def _return(made: Doc, body: str, names: Names) -> None:
    plain = _NAME_ALONE.match(body)
    made.ret = names.type(plain[1]) if plain is not None else _Types(body, names).read()


def _var(made: Doc, body: str, names: Names) -> None:
    plain = _NAME_ALONE.match(body)
    if plain is not None:
        made.var[""] = names.type(plain[1])
        return
    types = _Types(body, names)
    first = None if types.value == "$this" else types.variable()
    t = types.read()
    made.var[first or types.variable() or ""] = t


def _property(made: Doc, body: str, names: Names) -> None:
    name, t = _named(body, names)
    if name is not None:
        made.properties[name] = t


def _method(made: Doc, body: str, names: Names) -> None:
    types = _Types(body, names, whole=True)
    static = types.word("static") and not types.sees("name", "(")
    if static is False:
        types.at = 0
    ret: TRef = None
    if not types.sees("name", "("):
        ret = types.read()
    name = types.name()
    if name is None or not types.sign("("):
        return
    params: list[tuple[str, TRef]] = []
    while not types.done and not types.sign(")"):
        t = None if types.kind == "var" else types.read()
        types.sign("...")
        var = types.variable()
        if var is None:
            break
        params.append((var, t))
        while not types.done and types.value not in (",", ")"):
            types.at += 1
        types.sign(",")
    made.methods.append(Method(name, bool(static), ret, tuple(params)))


def _mixin(made: Doc, body: str, names: Names) -> None:
    made.mixins.append(_Types(body, names).read())


def _base(made: Doc, body: str, names: Names) -> None:
    made.bases.append(_Types(body, names).read())


_READERS: dict[str, Any] = {
    "param": _param,
    "return": _return,
    "var": _var,
    "property": _property,
    "property-read": _property,
    "property-write": _property,
    "method": _method,
    "mixin": _mixin,
    **dict.fromkeys(
        ["extends", "implements", "use", "template-extends", "template-implements", "template-use"],
        _base,
    ),
}


_OPENS = frozenset("(<{[")
_CLOSES = frozenset(")>}]")
#: What a type can end in. A name right behind one belongs to the text that follows.
_TYPE_ENDS = frozenset({"name", "text", *_CLOSES, "[]"})


class _Types:
    """Reads types from the start of *text*, stopping where they end."""

    def __init__(self, text: str, names: Names, whole: bool = False) -> None:
        """*whole*: more than a type and a name stand in *text*."""
        self._names = names
        depth, before = 0, ""
        self._tokens: list[tuple[str, str, int, int]] = []
        self.at = at = 0
        while len(self._tokens) < _MAX_TOKENS and (m := _TOKEN.match(text, at)) is not None:
            kind = str(m.lastgroup)
            value = m[kind]
            self._tokens.append((kind, value, m.start(kind), m.end()))
            at = m.end()
            if value in _OPENS:
                depth += 1
            elif value in _CLOSES:
                depth -= 1
            elif kind == "name" and before in _TYPE_ENDS and depth == 0 and not whole:
                break  # the words behind the type
            before = kind if kind != "sign" else value

    @property
    def done(self) -> bool:
        return self.at >= len(self._tokens)

    @property
    def kind(self) -> str:
        return "" if self.done else self._tokens[self.at][0]

    @property
    def value(self) -> str:
        return "" if self.done else self._tokens[self.at][1]

    def _touches(self) -> bool:
        """Whether the next token stands right behind the one before it."""
        return 0 < self.at < len(self._tokens) and (
            self._tokens[self.at][2] == self._tokens[self.at - 1][3]
        )

    def sees(self, *wanted: str) -> bool:
        ahead = self._tokens[self.at : self.at + len(wanted)]
        return len(ahead) == len(wanted) and all(
            w in token[:2] for w, token in zip(wanted, ahead, strict=True)
        )

    def sign(self, sign: str) -> bool:
        if self.kind == "sign" and self.value == sign:
            self.at += 1
            return True
        return False

    def word(self, word: str) -> bool:
        if self.kind == "name" and self.value == word:
            self.at += 1
            return True
        return False

    def name(self) -> str | None:
        if self.kind != "name":
            return None
        self.at += 1
        return self._tokens[self.at - 1][1]

    def variable(self) -> str | None:
        """The variable that follows the type, without its ``$``."""
        while self.kind == "sign" and self.value in ("&", "..."):
            self.at += 1
        if self.kind != "var":
            return None
        self.at += 1
        return self._tokens[self.at - 1][1][1:]

    def read(self) -> TRef:
        arms = [self._both()]
        while self.sign("|"):
            arms.append(self._both())
        return arms[0] if len(arms) == 1 else ("said", tuple(arms))

    def _both(self) -> TRef:
        arms = [self._suffixed()]
        # ``Foo &$x`` is a parameter by reference.
        while self.sees("&") and not self.sees("&", "var") and not self.sees("&", "..."):
            self.at += 1
            arms.append(self._suffixed())
        return arms[0] if len(arms) == 1 else ("both", tuple(arms))

    def _suffixed(self) -> TRef:
        t = self._one()
        while self._touches():
            if self.sign("[]"):
                t = ("arr", t)
            elif self.sign("["):  # ``T[K]``
                self.read()
                self.sign("]")
                t = UNREAD
            else:
                break
        return t

    def _one(self) -> TRef:
        if self.sign("?"):
            return ("union", (self._suffixed(), ("null",)))
        if self.sign("("):
            t = self._condition()
            self.sign(")")
            return t
        if self.kind == "text":
            self.at += 1
            quoted = self._tokens[self.at - 1][1][0] in "'\""
            return ("scalar", "string" if quoted else "int")
        if self.kind == "var":
            if self.value != "$this":
                return UNREAD
            self.at += 1
            return THIS
        name = self.name()
        if name is None:
            return UNREAD
        if self.sign("::"):  # a constant, ``Foo::BAR_*``
            self.name()
            self.sign("*")
            return UNREAD
        if self.value == "{" and self._touches():
            return self._shape()
        if self.value == "(" and self._touches():
            return self._function()
        args = self._arguments() if self.sees("<") else ()
        return self._names.type(name, args)

    def _condition(self) -> TRef:
        """``(T is X ? A : B)``, which may be either, or a type in parentheses."""
        start = self.at
        name = self.value[1:]
        if self.kind == "var" and self.value != "$this":
            self.at += 1
        t = self.read() if self.at == start else None
        if not self.word("is"):
            return t
        negated = self.word("not")
        wanted = self.read()
        if not self.sign("?"):
            return UNREAD
        yes = self._condition()
        self.sign(":")
        no = self._condition()
        if wanted == ("null",) and self.at != start and t is None:
            # What a call passes settles it.
            return ("if", name, no, yes) if negated else ("if", name, yes, no)
        return ("union", (yes, no))

    def _arguments(self) -> tuple[TRef, ...]:
        self.sign("<")
        read: list[TRef] = []
        while not self.done and not self.sign(">"):
            at = self.at
            read.append(self.read())
            self.sign(",")
            if self.at == at:
                break
        return tuple(read)

    def _shape(self) -> TRef:
        """``array{user: User, 1?: int}``"""
        self.sign("{")
        keys: list[str] = []
        types: list[TRef] = []
        while not self.done and not self.sign("}"):
            at = self.at
            if self.sign("..."):
                continue
            key = str(len(keys))
            if self.kind in ("name", "text"):
                step = 2 if self.sees(self.kind, "?") else 1
                if self._tokens[self.at + step : self.at + step + 1] and (
                    self._tokens[self.at + step][1] == ":"
                ):
                    key = self.value.strip("'\"")
                    self.at += step + 1
            keys.append(key)
            types.append(self.read())
            self.sign(",")
            if self.at == at:
                break
        return ("tup", tuple(types), tuple(keys))

    def _function(self) -> TRef:
        """``callable(Foo, int=): Bar``"""
        self.sign("(")
        params: list[TRef] = []
        while not self.done and not self.sign(")"):
            at = self.at
            params.append(self.read())
            while self.sign("=") or self.sign("...") or self.sign("&"):
                pass
            if self.kind == "var":
                self.at += 1
            self.sign(",")
            if self.at == at:
                break
        ret = self._suffixed() if self.sign(":") else None
        return ("fn", tuple(params), ret)

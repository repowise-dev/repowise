"""What a JavaScript or TypeScript module exports under each name, and which names a
function hides, read from its text.

ES exports and CommonJS read alike: ``export { a as b }``, ``exports.b = a``,
``module.exports = { b: a }`` and ``const users = module.exports; users.b = a`` all
say that ``b`` is ``a``. A default export's own members count as the module's.
"""

from __future__ import annotations

import re
from bisect import bisect_right
from dataclasses import dataclass, field

from .framework_routes_js import call_arg_spans
from .source_mask import mask_source

#: The exported name of a default export and of a whole CommonJS module.
DEFAULT = "default"


@dataclass(frozen=True)
class Ref:
    """What an exported name stands for: a dotted *name* of the module, or of the module
    *spec* imports (all of it when *name* is empty), or what is written on *line*."""

    name: tuple[str, ...] = ()
    spec: str | None = None
    line: int | None = None


@dataclass
class JsExports:
    #: exported name -> each thing it is said to be; more than one is not settled.
    names: dict[str, set[Ref]] = field(default_factory=dict)
    #: modules every export of which this one passes on (``export * from``)
    stars: list[str] = field(default_factory=list)

    def add(self, name: str, ref: Ref) -> None:
        self.names.setdefault(name, set()).add(ref)


_IDENT = r"[A-Za-z_$][\w$]*"
_DECLARED_RE = re.compile(
    rf"\bexport\s+(?P<default>default\s+)?(?:declare\s+)?(?:abstract\s+)?(?:async\s+)?"
    rf"(?:function\b\s*\*?|class\b|const\b|let\b|var\b)\s*(?P<name>{_IDENT})"
)
_LIST_RE = re.compile(r"\bexport\s*\{([^{}]*)\}(?:\s*from\s*['\"]([^'\"\n]+)['\"])?")
_STAR_RE = re.compile(rf"\bexport\s*\*\s*(?:as\s+({_IDENT})\s+)?from\s*['\"]([^'\"\n]+)['\"]")
_ENTRY_RE = re.compile(rf"^(?:type\s+)?({_IDENT})(?:\s+as\s+({_IDENT}))?$")
#: ``export default Users = {...}`` names the object as well.
_WHOLE_RE = re.compile(
    rf"(?:\bmodule\s*\.\s*exports\s*=(?![=>])|\bexport\s+default\b)[ \t]*(?:{_IDENT}\s*=(?![=>])\s*)?"
)
_ALIAS_RE = re.compile(rf"\b({_IDENT})\s*=\s*(?:module\s*\.\s*exports|exports)\b(?!\s*[.=\[(])")
_KEY_RE = re.compile(rf"(?:async\s+)?(?:\*\s*)?['\"]?({_IDENT})['\"]?\s*(?P<after>[:(]|$)")
_NAME_RE = re.compile(rf"{_IDENT}(?:\s*\.\s*{_IDENT})*")
_NEW_RE = re.compile(rf"new\s+({_IDENT})\s*(?:\(|$)")
#: ``function list(``, ``class Users``, or either with no name.
_DECLARATION_RE = re.compile(
    rf"(?:abstract\s+)?(?:async\s+)?(?:function|class)\b\s*\*?\s*(?!extends\b)({_IDENT})?"
)
_REQUIRE_RE = re.compile(rf"require\s*\(\s*['\"]([^'\"]+)['\"]\s*\)(?:\s*\.\s*({_IDENT}))?")
#: ``wrap(list)``, ``wrap(auth(list))``: a function of the module passed through another.
_WRAPPED_RE = re.compile(rf"(?:{_IDENT}(?:\.{_IDENT})*\s*\(\s*)+({_IDENT}(?:\.{_IDENT})*)[\s,)]*\)")
_CAST_RE = re.compile(r"\s+(?:as|satisfies)\s+[\w$.<>\[\], ]+$")
#: How far an exported value is read for its shape; a longer one is a function's body.
_VALUE_CHARS = 300


def js_exports(source: str) -> JsExports:
    """The exports of *source*, a module's text with its comments blanked."""
    out = JsExports()
    if "export" not in source:
        return out
    lines = _Lines(source)
    _read_es_exports(source, out)
    # The names the exported object goes by: `module.exports`, and each variable holding it.
    objects = {m[1] for m in _ALIAS_RE.finditer(source)} - {"exports"}
    for m in _WHOLE_RE.finditer(source):
        objects |= _read_whole(source, m, lines, out)
    for name in objects:
        found = re.search(
            rf"\b(?:const|let|var)\s+{re.escape(name)}\s*(?::[^=;\n]{{1,200}})?=\s*(?=\{{)", source
        )
        if found:
            _read_object(source, found.end(), lines, out)
    holders = "|".join([r"module\s*\.\s*exports", "exports", *map(re.escape, sorted(objects))])
    for m in re.finditer(rf"(?<![\w$.])(?:{holders})\s*\.\s*({_IDENT})\s*=(?![=>])\s*", source):
        value = _value_at(source, m.end())
        if not value.endswith("void 0"):  # a compiler's `exports.a = exports.b = void 0`
            out.add(m[1], _ref(value, lines.at(m.start()), m[1]))
    return out


def _read_es_exports(source: str, out: JsExports) -> None:
    """Add ``export const a``, ``export { a as b }`` and ``export * from``."""
    for m in _DECLARED_RE.finditer(source):
        out.add(DEFAULT if m["default"] else m["name"], Ref((m["name"],)))
    for m in _LIST_RE.finditer(source):
        for part in m[1].split(","):
            if entry := _ENTRY_RE.match(part.strip()):
                name = () if m[2] and entry[1] == DEFAULT else (entry[1],)
                out.add(entry[2] or entry[1], Ref(name, m[2]))
    for m in _STAR_RE.finditer(source):
        if m[1]:
            out.add(m[1], Ref(spec=m[2]))
        else:
            out.stars.append(m[2])


def _read_whole(source: str, m: re.Match[str], lines: _Lines, out: JsExports) -> set[str]:
    """Add the default export (or ``module.exports``) *m* opens; the variable it names, if any."""
    value = _value_at(source, m.end())
    if value.startswith("{"):
        _read_object(source, m.end(), lines, out)
        return set()
    if named := _DECLARATION_RE.match(value):
        out.add(DEFAULT, Ref((named[1],)) if named[1] else Ref(line=lines.at(m.start())))
        return set()
    ref = _ref(value, lines.at(m.start()))
    out.add(DEFAULT, ref)
    return {ref.name[0]} if len(ref.name) == 1 and ref.spec is None else set()


def _read_object(source: str, brace: int, lines: _Lines, out: JsExports) -> None:
    """Add each entry of the object literal opened at *brace*."""
    for begin, end in call_arg_spans(source, brace) or ():
        part = source[begin:end]
        text = part.strip()
        start = begin + len(part) - len(part.lstrip())
        key = _KEY_RE.match(text)
        if key is None:
            continue  # a spread or a computed key
        if key["after"] == ":":
            out.add(key[1], _ref(text[key.end() :].strip(), lines.at(start), key[1]))
        elif key["after"] == "(":
            out.add(key[1], Ref(line=lines.at(start)))
        else:
            out.add(key[1], Ref((key[1],)))


#: What a line can end or the next one start with for an expression to go on.
_JOINS = frozenset(".?:+-*/%&|=<>([")


def _ends_at(code: str, newline: int) -> bool:
    """Whether the expression *code* starts, no bracket of it open, ends at *newline*."""
    before, after = code[:newline].rstrip(), code[newline:].lstrip()
    return bool(before) and before[-1] not in _JOINS and after[:1] not in _JOINS


def _value_at(source: str, start: int) -> str:
    """The start of the expression at *start*: up to its ``;`` or the line it ends on."""
    text = source[start : start + _VALUE_CHARS]
    depth = 0
    for i, c in enumerate(text):
        if c in "([{":
            depth += 1
        elif c in ")]}":
            depth -= 1
        elif depth <= 0 and (c == ";" or (c == "\n" and _ends_at(text, i))):
            return text[:i].strip()
    return text.strip()


def _ref(value: str, line: int, exported: str | None = None) -> Ref:
    """What the expression *value*, written on *line* and exported as *exported*, stands for.

    ``list: wrap(list)`` keeps the name, so it is ``list``. In ``list: allow(isAdmin)`` the
    function given only helps to make the handler.
    """
    if len(value) > _VALUE_CHARS:
        return Ref(line=line)
    value = _CAST_RE.sub("", value)
    if _NAME_RE.fullmatch(value):
        return Ref(tuple(p.strip() for p in value.split(".")))
    if m := _NEW_RE.match(value):
        return Ref((m[1],))
    if m := _REQUIRE_RE.fullmatch(value):
        return Ref((m[2],) if m[2] else (), m[1])
    inner = _WRAPPED_RE.fullmatch(value)
    name = tuple(inner[1].split(".")) if inner else ()
    return Ref(name if name and name[-1] == exported else (), line=line)


class _Lines:
    """Line numbers of a text's offsets."""

    def __init__(self, text: str) -> None:
        self._starts = [0, *(m.end() for m in re.finditer("\n", text))]

    def at(self, offset: int) -> int:
        return bisect_right(self._starts, offset)

    def start(self, line: int) -> int:
        return self._starts[min(line, len(self._starts)) - 1]


#: The parameters of an arrow function whose body is an expression.
_BARE_ARROW_RE = re.compile(r"\(([^()]*)\)\s*(?::[^=(){};]{1,200})?=>(?!\s*\{)")


#: A declaration, and what it names: one name or a destructured list. One that requires
#: a module is left out: :func:`js_bindings` reads it wherever it stands.
_DECLARES_RE = re.compile(
    rf"\b(?:const|let|var|function|class)\s+({_IDENT}|[{{\[][^={{}}]*[}}\]])"
    r"(?![\w$])(?![^=;\n]*=\s*(?:\(?\s*await\s+)?(?:require\b|import\s*\())"
)
_LISTED_RE = re.compile(rf"(?<![\w$.])({_IDENT})\s*[,}}\]]")


def _stays_open(code: str) -> bool:
    """Whether the expression *code* starts is still going on at its end."""
    depth = 0
    for i, c in enumerate(code):
        depth += (c in "([{") - (c in ")]}")
        if depth < 0 or (depth == 0 and c in ";,"):
            return False
        if depth == 0 and c == "\n" and _ends_at(code, i):
            return False
    return True


class JsScopes:
    """The blocks of one module, for asking which names a function hides."""

    def __init__(self, text: str) -> None:
        self._code = mask_source(text, ".js", strings=True)
        self._lines = _Lines(self._code)
        self._blocks: list[tuple[int, int]] = []
        #: name declared in a block -> the block's opening and the declaration's line, each time
        self._declared: dict[str, list[tuple[int, int]]] = {}
        #: names declared outside every block, other than by a ``require``
        self.top_level: set[str] = set()
        opened: list[int] = []
        found = [*re.finditer(r"[{}]", self._code), *_DECLARES_RE.finditer(self._code)]
        for m in sorted(found, key=re.Match.start):
            if m[0] == "{":
                opened.append(m.start())
            elif m[0] == "}":
                if opened:
                    self._blocks.append((opened.pop(), m.start()))
            else:
                names = _LISTED_RE.findall(m[1]) if m[1][0] in "{[" else [m[1]]
                if not opened:
                    self.top_level.update(names)
                    continue
                for name in names:
                    self._declared.setdefault(name, []).append(
                        (opened[-1], self._lines.at(m.start()))
                    )
        # A brace that never closes stood in a regex literal, and opens no block.
        unclosed = set(opened)
        for name, found_in in self._declared.items():
            if any(d[0] in unclosed for d in found_in):
                self.top_level.add(name)
            self._declared[name] = [d for d in found_in if d[0] not in unclosed]

    def is_parameter(self, line: int, name: str) -> bool:
        """Whether a function around the use of *name* on *line* takes it as a parameter."""
        return self._takes(self._use(line, name), name)

    def hides(self, at: int, name: str) -> bool:
        """Whether *name*, used at offset *at*, is a parameter or a local of a function there."""
        return self._takes(at, name) or bool(self._locals(at, name))

    def _takes(self, at: int, name: str) -> bool:
        used = re.compile(rf"(?<![\w$.]){re.escape(name)}\s*(?=[,)=:?}}\]]|=>)")
        if any(used.search(self._parameters(b[0])) for b in self._around(at)):
            return True
        # `(app, list) => app.get('/x', list)`: a body with no block of its own.
        return any(
            used.search(m[1] + ")") and _stays_open(self._code[m.end() : at])
            for m in _BARE_ARROW_RE.finditer(self._code, max(0, at - 2000), at)
        )

    def local_lines(self, line: int, name: str) -> list[int]:
        """The lines declaring *name* in the innermost block around its use on *line* that
        does, other than by a ``require``, which :func:`js_bindings` reads wherever it stands."""
        return self._locals(self._use(line, name), name) if name in self._declared else []

    def _locals(self, at: int, name: str) -> list[int]:
        declared = self._declared.get(name)
        if not declared:
            return []
        around = {b[0] for b in self._around(at)}
        inner = max((opened for opened, _ in declared if opened in around), default=None)
        return [at for opened, at in declared if opened == inner]

    def in_block(self, line: int, name: str) -> bool:
        """Whether *line* declares *name* inside a block, not at the top of the module."""
        return any(at == line for _, at in self._declared.get(name, ()))

    def _around(self, at: int) -> list[tuple[int, int]]:
        """The blocks around the offset *at*."""
        return [b for b in self._blocks if b[0] < at <= b[1]]

    def _use(self, line: int, name: str) -> int:
        """Where *name* is an argument: the last time on *line*, past any parameter
        list there, else the first time below it."""
        start = self._lines.start(line)
        argument = re.compile(rf"[(,]\s*{re.escape(name)}\b")
        end = self._code.find("\n", start)
        on_line = list(argument.finditer(self._code, start, end if end >= 0 else len(self._code)))
        used = on_line[-1] if on_line else argument.search(self._code, start)
        return used.end() if used else start

    def _parameters(self, brace: int) -> str:
        """The parameter list of the function whose body opens at *brace*, else empty."""
        head = self._code[max(0, brace - 2000) : brace].rstrip()
        arrow = head.endswith("=>")
        head = head.removesuffix("=>").rstrip()
        if arrow and (lone := re.search(rf"{_IDENT}$", head)):
            return lone[0] + ")"
        if not head.endswith(")"):
            typed = re.search(r"\)\s*:[^(){};]*$", head)
            if typed is None:
                return ""
            head = head[: typed.start() + 1]
        depth = 0
        for i in range(len(head) - 1, -1, -1):
            depth += {")": 1, "(": -1}.get(head[i], 0)
            if depth == 0:
                before = re.search(rf"({_IDENT})\s*$", head[:i])
                control = before and before[1] in ("if", "for", "while", "switch", "with")
                return "" if control else head[i:]
        return ""

"""The text an expression can have, across locals, fields, constants and calls.

A text is a :data:`Template`: written parts, and a hole for each part the code
does not settle. A parameter stays a :class:`Param` of its function, so
:mod:`.resolver` can ask that function's callers.
"""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field, replace
from itertools import islice, product

from ..http.client_calls import VERBS
from ..http.python_libraries import PYTHON_HTTP_LIBRARIES, PYTHON_VERB_MODULES
from .choices import go_together
from .expressions import (
    Assigned,
    Call,
    Choice,
    Class,
    Each,
    Either,
    Equal,
    Expr,
    Function,
    Given,
    Item,
    Joined,
    Member,
    Module,
    Name,
    Table,
    Text,
    This,
    Unread,
    within,
)
from .project import Project
from .templates import (
    FORMATS,
    TRIMS,
    UNSETTLED,
    Hole,
    Param,
    Template,
    is_setting,
    is_unknown,
    merged,
    or_else,
    quoted,
    replaced,
    sliced,
    slots,
    trimmed,
    url_joined,
    written_out,
)

# Alternatives an expression can have before it counts as unknown, how deep one is followed,
# and the steps spent on one.
_MAX_VALUES = 16
_MAX_DEPTH = 16
_MAX_STEPS = 4000
_END = 1 << 30
_ANY = Unread("item")
# What a call that reads a setting is named, or is called on: `getenv`, `env.str`, `conf.get`.
_SETTING_READ_RE = re.compile(r"env|conf|setting|getattr|^get$", re.IGNORECASE)
_NOTHING = Choice(())


@dataclass(frozen=True)
class Library:
    """A name from outside the repo, dotted: ``requests.Session``."""

    dotted: str


@dataclass(frozen=True)
class Client:
    """An HTTP client *call* made: ``httpx.Client(base_url=...)``. Without one, only its type is known."""

    dotted: str
    call: Call | None = None
    frame: Frame | None = None


@dataclass(frozen=True)
class Instance:
    """An object of a repo class. *call* made it, or it is the own object of *method*."""

    cls: Class
    call: Call | None = None
    frame: Frame | None = None
    method: Function | None = None


@dataclass(frozen=True)
class Container:
    """A written table or list, whose entries are read in *frame*."""

    table: Table
    frame: Frame


@dataclass(frozen=True)
class Sender:
    """A library function by its verb: ``getattr(requests, method)``."""

    library: str
    verb: Template


Value = Template | Sender | Library | Client | Instance | Container | Class | Module


@dataclass(frozen=True, eq=False)
class Frame:
    """Where an expression is read: in *fn* at *line*, with what its caller passed."""

    fn: Function
    line: int = _END
    args: dict[str, tuple[Expr, Frame]] = field(default_factory=dict)
    this: Instance | None = None
    #: The class whose body the expression is written in.
    body: Class | None = None

    def at(self, fn: Function, line: int) -> Frame:
        """*line* of *fn*, which is this frame's function or one around it."""
        return Frame(fn, line, self.args if fn is self.fn else {}, self.this)


_CLIENTS = {f"{lib.module}.{name}" for lib in PYTHON_HTTP_LIBRARIES for name in lib.clients}
_TABLE_READS = frozenset({"get", "values"})
# Calls that give back the text of their first argument, or of their receiver.
_SAME_ARGUMENT = frozenset({"str", "URL", "HttpUrl"})
_SAME_RECEIVER = frozenset(
    {"encode", "decode", "geturl"}
    | {"toString", "toUriString", "toUri", "toASCIIString", "trim", "intern"}
)
_QUOTES = frozenset({"quote", "quote_plus"})


def text_of(value: Value) -> Template:
    """*value* written into a text."""
    if isinstance(value, tuple):
        return value
    return (Hole(value.dotted.rpartition(".")[2] if isinstance(value, Library) else "object"),)


def _has_affix(template: Template, affix: str, *, at_start: bool) -> bool | None:
    """Whether *template* starts, or ends, with *affix*; None when its written part does not say."""
    if not template:  # a setting whose default is empty
        return None
    end = template[0 if at_start else -1]
    if not isinstance(end, str) or (len(end) < len(affix) and len(template) > 1):
        return None
    return end.startswith(affix) if at_start else end.endswith(affix)


def in_any_case(expr: Expr) -> Expr:
    """*expr* without a change of its case, which a verb is read without."""
    match expr:
        case Call(callee=Member(of=of, name="lower" | "upper"), args=()):
            return of
    return expr


def _is_given_to_another(value: Value, fn: Function) -> bool:
    """Whether *value* holds a field, or what another method of *fn*'s class is given."""
    return isinstance(value, tuple) and any(
        isinstance(p, Param) and (p.own or p.fn is not fn) and p.fn.owner is fn.owner for p in value
    )


def _may_have_a_path(address: Template) -> bool:
    """Whether *address* has more than a host. One unknown part alone is passed on, not written."""
    if UNSETTLED in address:
        return True
    pieces = written_out(address)
    if len(pieces) == 1 and not isinstance(pieces[0], str):
        return False
    text = "".join(p if isinstance(p, str) else "{}" for p in pieces)
    rest = (text.partition("://")[2] or text).rstrip("/")
    # Two unknown parts are a host and a path, but not in front of a port.
    return "/" in rest or "{}{}" in rest.rpartition(":")[2]


def _whole(template: Template) -> str | None:
    """The text *template* is when all of it is written."""
    written = [p for p in template if isinstance(p, str)]
    return "".join(written) if len(written) == len(template) else None


def _number(expr: Expr) -> int | None:
    written = isinstance(expr, Text) and re.fullmatch(r"-?\d+", expr.text)
    return int(expr.text) if written else None


class Values:
    """Reads the expressions of one :class:`.Project`."""

    def __init__(self, project: Project) -> None:
        self._project = project
        self._budget = project.budget
        self._steps = 0
        # Attribute values being read: `self.url += "/x"` reads the ones before it.
        self._open: set[int] = set()
        self._overridden: dict[tuple[Class, str], bool] = {}
        # A parameter -> whether a caller gives it a record with an address that has a path.
        self._handed: dict[tuple[Function, str], bool] = {}
        self._walking = False  # whether that is being found out
        # A file that a class of another one extends -> each of its classes -> what extends it.
        self._extended: dict[str, dict[Class, list[Class]]] = {}

    def read(self, expr: Expr, frame: Frame) -> list[Value]:
        """The values *expr* can have in *frame*, each once."""
        self._steps = 0
        self._open.clear()
        return self._of(expr, frame, 0)

    def texts(self, expr: Expr, frame: Frame) -> list[Template]:
        return list(dict.fromkeys(text_of(v) for v in self.read(expr, frame)))

    def senders(self, expr: Expr, frame: Frame) -> list[Template]:
        """The library functions that send a request *expr* can be: ``requests.get``.

        Also a parameter that may be one, marked as called.
        """
        out: list[Template] = []
        for value in self.read(expr, frame):
            match value:
                case Sender(library, verb) if (_whole(verb) or "get").lower() in VERBS:
                    out.append(merged((f"{library}.", *verb)))
                case Library(dotted=dotted):
                    library, _, name = dotted.rpartition(".")
                    if library in PYTHON_VERB_MODULES and name in VERBS:
                        out.append((dotted,))
                case (Param() as piece,):
                    out.append((replace(piece, called=True),))
        return list(dict.fromkeys(out))

    def _of(self, expr: Expr, frame: Frame, depth: int) -> list[Value]:
        self._steps += 1
        self._budget.spend()
        if depth > _MAX_DEPTH or self._steps > _MAX_STEPS:
            return [(UNSETTLED,)]
        found = dict.fromkeys(islice(self._read(expr, frame, depth + 1), _MAX_STEPS))
        # In a path, one unknown value is as good as another.
        unknown = [v for v in found if isinstance(v, tuple) and len(v) == 1 and type(v[0]) is Hole]
        for value in unknown[1:]:
            del found[value]
        if len(found) > _MAX_VALUES or (UNSETTLED,) in unknown:
            return [(UNSETTLED,)]
        return list(found) or [(Hole("value"),)]

    def _read(self, expr: Expr, frame: Frame, depth: int) -> Iterable[Value]:
        match expr:
            case Text(text=text):
                return [(text,)]
            case Joined(parts=parts):
                return self._joined(parts, frame, depth)
            case Choice(options=options, test=test):
                holds = self._holds(test, frame, depth) if test is not None else None
                if holds is None and (found := self._with_affix(expr, frame, depth)):
                    return found
                if holds is not None:
                    options = options[:1] if holds else options[1:]
                return self._one_of(((o, frame) for o in options), depth)
            case Either(options=options):
                return self._either(options, frame, depth)
            case Name(name=name):
                return self._name(name, frame, depth)
            case This(above=above):
                fn = frame.fn
                if above:  # `super().url` is what the base has, not this object
                    return [(Hole("super"),)]
                if fn.owner is None:
                    return [(Hole("self"),)]
                return [frame.this or Instance(fn.owner, method=fn if fn.name else None)]
            case Table():
                return [Container(expr, frame)]
            case Member(of=of, name=name):
                if of == This():
                    live, settled = self._budget.reaching(frame.fn, f".{name}", frame.line)
                    if settled and not self._may_be_set_by_a_call(frame, name, live):
                        at = [(a.value, replace(frame, line=a.line)) for a in live]
                        return self._one_of(at, depth) or [(Hole(name),)]
                owners = self._of(of, frame, depth)
                return [v for owner in owners for v in self._member(owner, name, depth)]
            case Item(of=Member(name="config"), key=Text(text=key)):
                stored = self._project.config_values(key)
                found = [v for fn, x in stored for v in self._of(x, Frame(fn), depth)]
                return found or [(Hole(key),)]
            case Item(of=of, key=key):
                return self._item(of, key, frame, depth)
            case Each(of=of):
                return self._each(of, frame, depth)
            case Equal():
                return [(Hole("bool"),)]
            case Call():
                return self._call(expr, frame, depth)
            case Unread(label=label):
                return [(Hole(label),)]
        raise TypeError(expr)

    def _one_of(self, ways: Iterable[tuple[Expr, Frame]], depth: int) -> list[Value]:
        """The values of each of *ways*. ``None`` is no text, so it is left to the others."""
        return [v for x, at in ways if x != _NOTHING for v in self._of(x, at, depth)]

    def _joined(self, parts: Iterable[Expr], frame: Frame, depth: int) -> Iterator[Template]:
        """*parts* written one after the other.

        An empty value after a ``/`` is the unset state of a segment, not one that is sent.
        """
        options: list[list[Template]] = []
        parts = tuple(parts)
        for part in parts:
            texts = self._templates(part, frame, depth)
            if options and all(
                t and isinstance(t[-1], str) and t[-1][-1:] == "/" for t in options[-1]
            ):
                texts = [t for t in texts if any(t)] or texts
            options.append(texts)
        for chosen in self.together([(part, frame) for part in parts], options):
            self._budget.spend()
            yield merged(piece for template in chosen for piece in template)

    def together(
        self, parts: Iterable[tuple[Expr, Frame]], options: list[list[Template]]
    ) -> Iterable[tuple[Template, ...]]:
        """One of the *options* of each of *parts*, in every way.

        Not known when two that have several are chosen together.
        """
        several = [at for at, texts in zip(parts, options, strict=True) if len(texts) > 1]
        if len(several) > 1 and go_together(self._project, several):
            return [((UNSETTLED,),) * len(options)]
        return product(*options)

    def _either(self, options: tuple[Expr, ...], frame: Frame, depth: int) -> list[Value]:
        """The values ``a or b or c`` can have: an unset or unknown one leaves it to the next."""
        out: list[Value] = []
        unknown: list[Template] = []
        for found in (self._of(option, frame, depth) for option in options):
            unset = [v for v in found if self._may_be_unset(v)]
            unknown += [v for v in unset if isinstance(v, tuple) and any(v)]
            settled = [v for v in found if v not in unset]
            if out and len(settled) == 1 and isinstance(settled[0], tuple):
                # Each parameter so far keeps this text for a caller that gives none.
                return [or_else(v, settled[0]) if self._is_param(v) else v for v in out]
            out += settled
            if settled and not any(self._is_param(v) for v in settled):
                break
        return self._with_setting(unknown, out)

    @staticmethod
    def _with_setting(unknown: list[Template], out: list[Value]) -> list[Value]:
        """*out*, the values of an ``or``, with the setting among its *unknown* ones in front."""
        given = [t for t in unknown if isinstance(t[0], Hole) and is_setting(t[0].name)]
        if given and len(out) == 1 and isinstance(out[0], tuple):
            return [or_else(given[0], out[0])]
        return [*(given if out else unknown[:1]), *out]

    @staticmethod
    def _is_param(value: Value) -> bool:
        return isinstance(value, tuple) and len(value) == 1 and isinstance(value[0], Param)

    @staticmethod
    def _may_be_unset(value: Value) -> bool:
        if isinstance(value, Client):
            return value.call is None
        return isinstance(value, tuple) and value != (UNSETTLED,) and is_unknown(value)

    def _may_be_set_by_a_call(self, frame: Frame, name: str, live: list[Assigned]) -> bool:
        """Whether a method that runs between *live* and *frame* may give *name* another value."""
        fn = frame.fn
        fields = fn.owner.fields.get(name, ()) if fn.owner is not None else ()
        setters = {g.fn.name for g in fields if g.fn is not None and g.fn is not fn}
        if not setters:
            return False
        self._budget.spend(len(fn.calls) // 16)
        since = min((a.line for a in live), default=0)
        return any(
            isinstance(c.callee, Member)
            and isinstance(c.callee.of, This)
            and c.name in setters
            and since < c.lines[0] < frame.line
            for c in fn.calls
        )

    def _with_affix(self, choice: Choice, frame: Frame, depth: int) -> list[Value]:
        """``x if x.startswith("/") else "/" + x``, and ``x[:-1] if x.endswith("/") else x``.

        One text whatever *x* is, not one of two. Empty for any other choice.
        """
        match choice:
            case Choice(
                options=(yes, no),
                test=Call(
                    callee=Member(of=of, name="startswith" | "endswith" as at),
                    args=(Text(text=text) as affix,),
                ),
            ):
                first = at == "startswith"
            case _:
                return []
        cut = "removeprefix" if first else "removesuffix"
        bounds = (Text(str(len(text))), _NOTHING) if first else (_NOTHING, Text(str(-len(text))))
        if yes == of and no == Joined((affix, of) if first else (of, affix)):
            texts = [trimmed(t, cut, (text,)) for t in self._templates(of, frame, depth)]
            return [merged((text, *t) if first else (*t, text)) for t in texts]
        if no == of and isinstance(yes, Call) and yes.name == "slice" and yes.args == bounds:
            return [trimmed(t, cut, (text,)) for t in self._templates(of, frame, depth)]
        return []

    def _holds(
        self, test: Expr, frame: Frame, depth: int, *, by_default: bool = True
    ) -> bool | None:
        """Whether *test* holds, when the written parts settle it.

        *by_default*: also when it is the default of a setting that settles it.
        """
        match test:
            case Call(callee=Member(of=of, name="startswith"), args=(Text(text=text),)):
                at_start = True
            case Call(callee=Member(of=of, name="endswith"), args=(Text(text=text),)):
                at_start = False
            case Equal(left=left, right=right):
                sides = [self._templates(side, frame, depth) for side in (left, right)]
                texts = [_whole(side[0]) if len(side) == 1 else None for side in sides]
                return texts[0] == texts[1] if None not in texts else None
            case _:
                return None
        found = self._templates(of, frame, depth)
        if len(found) != 1 or not found[0]:
            return None
        written = written_out(found[0]) if by_default else found[0]
        return _has_affix(written, text, at_start=at_start)

    # -- Tables ------------------------------------------------------------

    def _item(self, of: Expr, key: Expr, frame: Frame, depth: int) -> list[Value]:
        """``of[key]``: the entry written for *key*, or each of them when it is not known."""
        name = key.text if isinstance(key, Text) and not key.text.lstrip("-").isdigit() else "item"
        owners = self._of(of, frame, depth)
        tables = [t for t in owners if isinstance(t, Container)]
        if not tables:
            return [(UNSETTLED if self._is_built_address(of, name, frame, depth) else Hole(name),)]
        found = self._templates(key, frame, depth)
        if any(self._is_param(t) and self._is_written_by_callers(t[0]) for t in found):
            return [(UNSETTLED,)]
        keys = [_whole(t) for t in found]
        return [
            v
            for t in tables
            for x in self._entries(t, keys, depth)
            for v in self._of(x, t.frame, depth)
        ]

    def _is_built_address(self, record: Expr, key: str, frame: Frame, depth: int) -> bool:
        """Whether *key* is an address with a path that code of this repo writes into *record*.

        The path would be lost: ``f"{repo['url']}/forks"``. A key like ``base_url`` says that
        it has none.
        """
        if key != "url" or self._walking:
            return False
        before = self._steps, self._open
        self._walking, self._open = True, set()
        try:
            records = self._of(record, frame, depth)
            return self._writes_a_path(records, key) or any(
                self._is_handed_a_path(p, key) for p in self._params(records)
            )
        finally:
            self._walking = False
            self._steps, self._open = before

    def _params(self, values: list[Value]) -> list[Param]:
        return [v[0] for v in values if self._is_param(v) and not v[0].own]

    def _writes_a_path(self, records: list[Value], key: str) -> bool:
        return any(
            _may_have_a_path(text)
            for record in records
            if isinstance(record, Container)
            for x in self._entries(record, [key], 0)
            for text in self._templates(x, record.frame, 0)
        )

    def _is_handed_a_path(self, param: Param, key: str) -> bool:
        """Whether the callers of *param*'s function, however far up, write one into *param*."""
        waiting = [param]
        # Each parameter met, and the one it is passed on to.
        passed_to: dict[tuple[Function, str], tuple[Function, str] | None]
        passed_to = {(param.fn, param.name): None}
        for p in waiting:  # grows by the parameters that the callers pass on
            at = p.fn, p.name
            known = self._handed.get(at)
            for records in self._given_by_callers(p) if known is None else ():
                known = known or self._writes_a_path(records, key)
                for q in self._params(records):
                    if (q.fn, q.name) not in passed_to:
                        passed_to[q.fn, q.name] = at
                        waiting.append(q)
            if known:
                reached: tuple[Function, str] | None = at
                while reached is not None:
                    self._handed[reached] = True
                    reached = passed_to[reached]
                return True
        self._handed |= dict.fromkeys(passed_to, False)
        return False

    def _given_by_callers(self, param: Param) -> Iterator[list[Value]]:
        for fn in self._declared(param.fn):
            for caller, call in self._project.callers(fn):
                given = fn.bind(call).get(param.name)
                if given is not None:
                    self._steps = 0
                    yield self._of(given, Frame(caller, call.lines[0]), 0)

    def _declared(self, fn: Function) -> list[Function]:
        """*fn*, and the methods of the classes above that it stands in for."""
        out, classes = [fn], [fn.owner] if fn.owner is not None else []
        for cls in classes:  # grows by the bases of each
            if len(classes) < _MAX_DEPTH:
                classes += [c for c in self._bases(cls) if c not in classes]
            if cls is not fn.owner and fn.name in cls.methods:
                out.append(cls.methods[fn.name])
        return out

    def _is_written_by_callers(self, param: Param) -> bool:
        """Whether a call writes a text for *param*: each call then picks an entry of its own.

        Ceiling: such a request is not read. Reading it needs the entry kept beside its key.
        """
        return not param.own and any(
            isinstance(param.fn.bind(call).get(param.name), Text)
            for _, call in self._project.callers(param.fn)
        )

    def _entries(self, of: Container, keys: list[str | None], depth: int) -> list[Expr]:
        entries = of.table.entries
        if None in keys:
            return [value for _, value in entries]
        if all(key is None for key, _ in entries):
            values = [value for _, value in entries]
            at = [_number(Text(k)) for k in keys if k is not None]
            return [values[i] for i in at if i is not None and -len(values) <= i < len(values)]
        written = [
            (_whole(text), value)
            for key, value in entries
            if key is not None
            for text in self._templates(key, of.frame, depth)
        ]
        # A key only known at run time may be the one that is asked for.
        found = [value for key, value in written if key in keys]
        return found or [value for key, value in written if key is None]

    def _each(self, of: Expr, frame: Frame, depth: int) -> list[Value]:
        out: list[Value] = []
        for table in self._of(of, frame, depth):
            for key, value in table.table.entries if isinstance(table, Container) else ():
                taken = value if key is None else key
                out += self._of(taken, table.frame, depth)
        return out or [(Hole("each"),)]

    # -- Names -------------------------------------------------------------

    def _name(self, name: str, frame: Frame, depth: int) -> Iterable[Value]:
        if frame.body is not None and name in frame.body.fields:
            return self._field(Instance(frame.body), name, depth)
        while frame.fn.name:
            if found := self._local(name, frame, depth):
                return found
            if name in frame.fn.imports:
                return self._taken(frame.fn.path, *frame.fn.imports[name], depth)
            if frame.fn.outer is None:
                break
            # The function around it, whose locals may be set after this one is defined.
            frame = Frame(frame.fn.outer, this=frame.this)
        module = self._project.module(frame.fn.path)
        return self._global(module, name, depth) if module is not None else [(Hole(name),)]

    def _local(self, name: str, frame: Frame, depth: int) -> list[Value]:
        """What the local or parameter *name* of *frame*'s function is."""
        fn, args, this = frame.fn, frame.args, frame.this
        live, settled = self._budget.reaching(fn, name, frame.line)
        out = self._one_of(((a.value, Frame(fn, a.line, args, this)) for a in live), depth)
        if settled:
            return out or [(Hole(name),)]
        if name in args:
            given, at = args[name]
            return out + self._of(given, at, depth)
        if name in fn.params:
            declared = self._of(fn.types[name], Frame(fn), depth) if name in fn.types else ()
            named = [t.dotted for t in declared if isinstance(t, Library)]
            clients: list[Value] = [Client(dotted) for dotted in named if dotted in _CLIENTS]
            out += clients or [(Param(fn, name),)]
        return out

    def _global(self, module: Module, name: str, depth: int) -> Iterable[Value]:
        """What *name* is at the top of *module*."""
        if name in module.top.assigned:
            live, _ = self._budget.reaching(module.top, name, _END)
            found = self._one_of(((a.value, Frame(module.top, a.line)) for a in live), depth)
            return found or [(Hole(name),)]
        if name in module.classes:
            return [module.classes[name]]
        if name not in module.top.imports or depth > _MAX_DEPTH:
            return [(Hole(name),)]
        return self._taken(module.path, *module.top.imports[name], depth)

    def _taken(self, path: str, source: str, taken: str | None, depth: int) -> Iterable[Value]:
        """What the file *path* imports from *source*."""
        if taken is None:
            return [self._project.imported(path, source) or Library(source)]
        if found := self._project.imported(path, f"{source}.{taken}"):
            return [found.main or found]
        if (found := self._project.imported(path, source)) and found.path != path:
            return self._global(found, taken, depth + 1)
        return [Library(f"{source}.{taken}")]

    def _member(self, of: Value, name: str, depth: int) -> Iterable[Value]:
        match of:
            case Instance() | Class():
                this = of if isinstance(of, Instance) else Instance(of)
                if this.method is not None and self._is_overridden(this.cls, name):
                    return [(Param(this.method, name, own=True),)]
                found = self._field(this, name, depth)
                if not found and this.method is not None:
                    return [(Param(this.method, name, own=True),)]
                return found or [(Hole(name),)]
            case Module():
                return self._global(of, name, depth)
            case Library(dotted=dotted):
                return [Library(f"{dotted}.{name}")]
        return [(Hole(name),)]

    def forget(self) -> None:
        """Drop what is kept between reads: one that failed may have left half of it."""
        self._overridden.clear()
        self._handed.clear()
        self._extended.clear()

    def _is_overridden(self, cls: Class, name: str) -> bool:
        """Whether a subclass of *cls* gives *name* a value, or a function, of its own."""
        if (cls, name) not in self._overridden:
            self._overridden[cls, name] = False  # for a class that extends itself
            self._overridden[cls, name] = any(
                name in c.fields or name in c.methods or self._is_overridden(c, name)
                for c in self._subclasses(cls)
            )
        return self._overridden[cls, name]

    def _subclasses(self, cls: Class) -> list[Class]:
        if cls.path not in self._extended:
            extended = self._extended[cls.path] = defaultdict(list)
            for path in sorted(self._project.stored.heirs.get(cls.path, ())):
                module = self._project.module(path)
                for c in module.classes.values() if module is not None else ():
                    for base in self._bases(c):
                        extended[base].append(c)
        return self._extended[cls.path].get(cls, [])

    def _bases(self, cls: Class) -> list[Class]:
        """The classes of the repo that *cls* extends, read outside the steps of the value at hand."""
        module = self._project.module(cls.path)
        if module is None:
            return []
        spent, self._steps = self._steps, 0
        found = [v for b in cls.bases for v in self._of(b, Frame(module.top), 0)]
        self._steps = spent
        return [v for v in found if isinstance(v, Class)]

    def _field(self, this: Instance, name: str, depth: int) -> list[Value]:
        """What the attribute *name* of *this* is given, in its class or the nearest base."""
        found = self._inherited(this.cls, name, this, depth)
        return (self._from_constructor(this, name, depth) if found else []) or found

    def _inherited(self, cls: Class, name: str, this: Instance, depth: int) -> list[Value]:
        module = self._project.module(cls.path)
        if module is None or depth > _MAX_DEPTH:
            return []
        out: list[Value] = []
        for given in self._given(cls, name):
            if given.value != _NOTHING and id(given) not in self._open:
                self._open.add(id(given))
                out += self._of(given.value, self._where(given, cls, module, this), depth)
                self._open.discard(id(given))
        for base in cls.bases if not out else ():
            for found in self._of(base, Frame(module.top), depth):
                if isinstance(found, Class) and found is not cls and not out:
                    out = self._inherited(found, name, this, depth + 1)
        return out

    def _given(self, cls: Class, name: str) -> list[Given]:
        """What the attribute *name* can hold: not a value that its constructor writes over."""
        given = cls.fields.get(name, [])
        if any(g.setter for g in given):
            given = [g for g in given if not g.setter or self._is_called(g.fn)] or given
        fn = next((m for m in cls.methods.values() if m.constructs), None)
        if fn is None:
            return given
        live, settled = self._budget.reaching(fn, f".{name}", _END)
        kept = {id(a.value) for a in live}
        return [g for g in given if (id(g.value) in kept if g.fn is fn else g.fn or not settled)]

    def _is_called(self, fn: Function | None) -> bool:
        return fn is not None and next(self._project.callers(fn), None) is not None

    def _from_constructor(self, this: Instance, name: str, depth: int) -> list[Value]:
        """What the field *name* is given by the call that made *this*, of a class that writes no
        constructor: a dataclass, a settings class, a pydantic model."""
        call = this.call
        if call is None or this.frame is None or self._constructor(this.cls) is not None:
            return []
        if name in call.keywords:
            return self._of(call.keywords[name], this.frame, depth)
        in_order = this.cls.is_dataclass and (call.args or "*" in call.keywords)
        return [(Hole(name),)] if in_order or "**" in call.keywords else []

    def _constructor(self, cls: Class | None) -> Function | None:
        for _ in range(_MAX_DEPTH):
            if cls is None:
                break
            if fn := next((m for m in cls.methods.values() if m.constructs), None):
                return fn
            cls = next(iter(self._bases(cls)), None)
        return None

    def _where(self, given: Given, cls: Class, module: Module, this: Instance) -> Frame:
        if given.fn is None:
            return Frame(module.top, this=this, body=cls)
        args = {}
        if this.call is not None and this.frame is not None and given.fn.constructs:
            args = {k: (v, this.frame) for k, v in given.fn.bind(this.call).items()}
        return Frame(given.fn, given.line, args, this)

    # -- Calls -------------------------------------------------------------

    def _call(self, call: Call, frame: Frame, depth: int) -> Iterable[Value]:
        if call.makes is not None and not self._project.callees(frame.fn, call):
            return self._call(call.makes, frame, depth)
        receiver = call.callee.of if isinstance(call.callee, Member) else None
        if receiver is not None and call.name in FORMATS:
            return self._format(call, receiver, frame, depth)
        found = (
            self._built(call, frame, depth)
            or self._made(call, frame, depth)
            or self._returned(call, receiver, frame, depth)
            or self._edited(call, receiver, frame, depth)
        )
        if found:
            return found
        return [self._setting(call, frame, depth) or (Hole(call.name or "call"),)]

    def _setting(self, call: Call, frame: Frame, depth: int) -> Template | None:
        """The setting a call reads: ``getenv("URL", "http://x")``, ``getattr(conf, "URL")``."""
        names = [x.name for x in within(call.callee) if isinstance(x, (Name, Member))]
        if not any(_SETTING_READ_RE.search(name) for name in names):
            return None
        for i, arg in enumerate(call.args[:2]):
            if isinstance(arg, Text) and is_setting(arg.text):
                unset = [
                    *call.args[i + 1 : i + 2],
                    *(v for k, v in call.keywords.items() if k == "default"),
                ][:1]
                texts = [t for x in unset for t in self._templates(x, frame, depth)]
                only = texts[0] if len(texts) == 1 and not is_unknown(texts[0]) else None
                return or_else((Hole(arg.text),), only)
        return None

    def _templates(self, expr: Expr, frame: Frame, depth: int) -> list[Template]:
        return [text_of(v) for v in self._of(expr, frame, depth)]

    def _built(self, call: Call, frame: Frame, depth: int) -> list[Value]:
        """The text a function builds from its arguments: ``str(x)``, ``urljoin(base, path)``."""
        if self._project.callees(frame.fn, call):  # the repo's own of that name
            return []
        if call.name in _SAME_ARGUMENT and call.args:
            return self._of(call.args[0], frame, depth)
        if call.name in _QUOTES and call.args:
            given = call.keywords.get("safe", call.args[1] if len(call.args) > 1 else None)
            safe = given.text if isinstance(given, Text) else None
            if given is None:
                safe = "/" if call.name == "quote" else ""
            texts = self._templates(call.args[0], frame, depth)
            return [quoted(t, safe) if safe is not None else (Hole("quoted"),) for t in texts]
        if call.name == "getattr" and len(call.args) > 1:
            of = [v.dotted for v in self._of(call.args[0], frame, depth) if isinstance(v, Library)]
            if library := next((x for x in of if x in PYTHON_VERB_MODULES), None):
                verbs = self._templates(in_any_case(call.args[1]), frame, depth)
                return [Sender(library, verb) for verb in verbs]
        if call.name == "urljoin" and len(call.args) == 2:
            bases, paths = (self._templates(a, frame, depth) for a in call.args)
            pairs = self.together([(a, frame) for a in call.args], [bases, paths])
            return [url_joined(base, path) for base, path in pairs]
        return []

    def _made(self, call: Call, frame: Frame, depth: int) -> list[Value]:
        """The object or HTTP client *call* constructs, if its callee is a class."""
        for made in self._of(call.callee, frame, depth) if call.name else ():
            if isinstance(made, Class):
                return [Instance(made, call, frame)]
            if isinstance(made, Library) and made.dotted in _CLIENTS:
                return [Client(made.dotted, call, frame)]
        return []

    def _returned(self, call: Call, receiver: Expr | None, frame: Frame, depth: int) -> list[Value]:
        """What the repo function *call* reaches gives back for its arguments."""
        fn = next((g for g in self._project.callees(frame.fn, call) if g.returns), None)
        if fn is None:
            return []
        this = None
        if receiver is not None and fn.owner is not None:
            above = receiver == This(above=True)
            objects = self._of(This() if above else receiver, frame, depth)
            this = next((o for o in objects if isinstance(o, Instance)), None)
            if above:
                if fn.owner is frame.fn.owner:
                    return [(UNSETTLED,)]
            elif this is not None and (own := self._method(this, fn)) is not None:
                fn = own
            elif this is not None:
                # Which one runs is not known, but one of them may be what writes the path.
                all_of_them = self._versions(this.cls, fn) if self._walking else ()
                return [
                    v for g in all_of_them for v in self._given_back(g, call, this, frame, depth)
                ] or [(UNSETTLED,)]
            elif fn.owner is not None and self._is_overridden(fn.owner, fn.name):
                return [(UNSETTLED,)]
        found = self._given_back(fn, call, this, frame, depth)
        if this is not None or receiver is None or not fn.path.endswith(".java"):
            return found
        # An object that is not known, and that Java's setters may have changed since it was made.
        kept = [v for v in found if not _is_given_to_another(v, fn)]
        return found if len(found) == 1 or len(kept) == len(found) else [*kept, (Hole(call.name),)]

    def _given_back(
        self, fn: Function, call: Call, this: Instance | None, frame: Frame, depth: int
    ) -> list[Value]:
        """What *fn* returns for the arguments of *call*, written in *frame*."""
        defaults = {name: value for name, value in fn.params.items() if value is not None}
        args = {k: (v, Frame(fn)) for k, v in defaults.items()}
        args |= {k: (v, frame) for k, v in fn.bind(call).items()}
        returns = self._reached(fn, args, this, depth) if len(fn.returns) > 1 else fn.returns
        return self._one_of(((r.value, Frame(fn, r.line, args, this)) for r in returns), depth)

    def _reached(
        self, fn: Function, args: dict[str, tuple[Expr, Frame]], this: Instance | None, depth: int
    ) -> list[Assigned]:
        """The returns of *fn* that the tests which *args* settle do not rule out."""
        left = [(r, dict(fn.block(r.line))) for r in fn.returns]
        runs: set[tuple[int, int]] = set()  # the arms that are known to be the ones
        for b, branch in enumerate(fn.branches):
            start = branch.arms[0].start
            if branch.test is None:
                continue
            at = Frame(fn, start, args, this)
            holds = self._holds(branch.test, at, depth, by_default=False)
            if holds is None:
                continue
            arm = 0 if holds is not branch.negated else 1
            runs.add((b, arm))
            around = {x for x in fn.block(start) if x[0] != b} - runs
            leaves = arm < len(branch.arms) and branch.arms[arm].leaves
            left = [
                (r, at_return)
                for r, at_return in left
                if not around <= at_return.items()
                or (at_return[b] == arm if b in at_return else r.line < start or not leaves)
            ]
        return [r for r, _ in left]

    def _method(self, this: Instance, fn: Function) -> Function | None:
        """What *this* has in the place of *fn*, a method its class or a base of it declares.

        None when a subclass has its own, and *this* may be one of them.
        """
        if this.method is not None and self._is_overridden(this.cls, fn.name):
            return None
        cls: Class | None = this.cls
        if cls is fn.owner:  # one of several of its name, in Java
            return fn
        for _ in range(_MAX_DEPTH):
            if cls is None or fn.name in cls.methods:
                break
            cls = next(iter(self._bases(cls)), None)
        return cls.methods[fn.name] if cls is not None and fn.name in cls.methods else fn

    def _versions(self, cls: Class, fn: Function) -> list[Function]:
        """*fn* and what the subclasses of *cls* have in its place."""
        out, classes = [fn], [cls]
        for c in classes:  # grows by the subclasses of each
            classes += [s for s in self._subclasses(c) if s not in classes]
            if fn.name in c.methods and c.methods[fn.name] not in out:
                out.append(c.methods[fn.name])
        return out

    def _edited(self, call: Call, receiver: Expr | None, frame: Frame, depth: int) -> list[Value]:
        """What a method of a text or a table gives back; nothing for any other method."""
        if receiver is None:
            return []
        if call.name in _TABLE_READS:
            return self._looked_up(call, receiver, frame, depth)
        if call.name in _SAME_RECEIVER:  # the same text, so no step further from it
            return self._of(receiver, frame, depth - 1)
        match call.args:
            case () if call.name in TRIMS:
                return self._templates(receiver, frame, depth)
            case (what,) if call.name in TRIMS:
                texts, cuts = (self._templates(x, frame, depth) for x in (receiver, what))
                return [trimmed(t, call.name, cut) for t, cut in product(texts, cuts)]
            case (start, stop) if call.name == "slice":
                if any(x != _NOTHING and _number(x) is None for x in (start, stop)):
                    return [(Hole("slice"),)]
                texts = self._templates(receiver, frame, depth)
                return [sliced(t, _number(start) or 0, _number(stop)) for t in texts]
            case (old, new) if call.name == "replace":
                olds, news = (self._templates(x, frame, depth) for x in (old, new))
                was = _whole(olds[0]) if len(olds) == 1 else None
                if was is None or len(news) != 1:
                    return [(UNSETTLED,)]
                return [replaced(t, was, news[0]) for t in self._templates(receiver, frame, depth)]
        return []

    def _looked_up(self, call: Call, of: Expr, frame: Frame, depth: int) -> list[Value]:
        """``table.get(key, other)`` and ``table.values()``."""
        owners = self._of(of, frame, depth)
        tables = [t for t in owners if isinstance(t, Container)]
        if not tables:
            built = any(
                self._is_built_address(of, k.text, frame, depth)
                for k in call.args[:1]
                if isinstance(k, Text)
            )
            return [(UNSETTLED,)] if built else []
        if call.name == "values":
            return [
                Container(Table(tuple((None, value) for _, value in t.table.entries)), t.frame)
                for t in tables
            ]
        key, *other = call.args or (_ANY,)
        found = self._item(of, key, frame, depth)
        if found and isinstance(key, Text):
            return found
        return [v for x in other[:1] for v in self._of(x, frame, depth)] + found

    def _format(self, call: Call, receiver: Expr, frame: Frame, depth: int) -> Iterator[Value]:
        for template in self._templates(receiver, frame, depth):
            match template:
                case (str() as text,):
                    yield from self._joined(slots(call, text), frame, depth)
                case _:
                    # What a template that is not known makes may well have a path.
                    open_ended = self._walking or UNSETTLED in template
                    yield (UNSETTLED if open_ended else Hole("format"),)

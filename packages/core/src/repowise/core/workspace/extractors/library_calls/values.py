"""The text an expression can have, across locals, fields, constants and calls.

A text is a :data:`Template`: written parts, and a hole for each part the code
does not settle. A parameter stays a :class:`Param` of its function, so
:mod:`.resolver` can ask that function's callers.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from itertools import islice, product

from ..http.python_libraries import PYTHON_HTTP_LIBRARIES
from .expressions import (
    Assigned,
    Call,
    Choice,
    Class,
    Expr,
    Function,
    Item,
    Joined,
    Member,
    Module,
    Name,
    Text,
    Unread,
)
from .project import Project
from .templates import (
    FORMATS,
    TRIMS,
    UNSETTLED,
    Hole,
    Param,
    Template,
    replaced,
    slots,
    trimmed,
    url_joined,
)

# Alternatives an expression can have before it counts as unknown, how deep one is followed,
# and the steps spent on one.
_MAX_VALUES = 8
_MAX_DEPTH = 16
_MAX_STEPS = 4000
_END = 1 << 30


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
    """An object of a repo class. *call* made it, or it is a method's own object."""

    cls: Class
    call: Call | None = None
    frame: Frame | None = None


Value = Template | Library | Client | Instance | Class | Module


@dataclass(frozen=True, eq=False)
class Frame:
    """Where an expression is read: in *fn* at *line*, with what its caller passed."""

    fn: Function
    line: int = _END
    args: dict[str, tuple[Expr, Frame]] = field(default_factory=dict)
    this: Instance | None = None
    #: The class whose body the expression is written in.
    body: Class | None = None


_CLIENTS = {f"{lib.module}.{name}" for lib in PYTHON_HTTP_LIBRARIES for name in lib.clients}
_SETTING_RE = re.compile(r"[A-Z][A-Z0-9_]{2,}")
# Calls that give back the text of their first argument, or of their receiver.
_SAME_ARGUMENT = frozenset({"str", "URL", "HttpUrl"})
_SAME_RECEIVER = frozenset({"encode", "decode", "geturl"})


def text_of(value: Value) -> Template:
    """*value* written into a text."""
    if isinstance(value, tuple):
        return value
    return (Hole(value.dotted.rpartition(".")[2] if isinstance(value, Library) else "object"),)


def _mentions(expr: Expr, name: str) -> bool:
    waiting = [expr]
    while waiting:
        match waiting.pop():
            case Name(name=found) if found == name:
                return True
            case Member(of=of) | Item(of=of):
                waiting.append(of)
            case Joined(parts=parts) | Choice(options=parts):
                waiting += parts
            case Call(callee=callee, args=args, keywords=keywords):
                waiting += [callee, *args, *keywords.values()]
    return False


def _reaching(assigned: list[Assigned], name: str, line: int) -> tuple[list[Assigned], bool]:
    """What *name* can hold at *line*, last assignment first, and whether one of them always ran."""
    out: list[Assigned] = []
    for a in reversed(assigned):
        if a.line < line or (a.line == line and not _mentions(a.value, name)):
            out.append(a)
            if a.settled:
                return out, True
    return out, False


class Values:
    """Reads the expressions of one :class:`.Project`."""

    def __init__(self, project: Project) -> None:
        self._project = project
        self._steps = 0

    def read(self, expr: Expr, frame: Frame) -> list[Value]:
        """The values *expr* can have in *frame*, each once."""
        self._steps = 0
        return self._of(expr, frame, 0)

    def texts(self, expr: Expr, frame: Frame) -> list[Template]:
        return list(dict.fromkeys(text_of(v) for v in self.read(expr, frame)))

    def _of(self, expr: Expr, frame: Frame, depth: int) -> list[Value]:
        self._steps += 1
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
            case Choice(options=options):
                return [v for o in options for v in self._of(o, frame, depth)]
            case Name(name=name):
                return self._name(name, frame, depth)
            case Member(of=of, name=name):
                owners = self._of(of, frame, depth)
                return [v for owner in owners for v in self._member(owner, name, depth)]
            case Item(of=Member(name="config"), key=str() as key):
                stored = self._project.config_values(key)
                found = [v for fn, x in stored for v in self._of(x, Frame(fn), depth)]
                return found or [(Hole(key),)]
            case Item(key=key):
                return [(Hole(key or "item"),)]
            case Call():
                return self._call(expr, frame, depth)
            case Unread(label=label):
                return [(Hole(label),)]
        raise TypeError(expr)

    def _joined(self, parts: Iterable[Expr], frame: Frame, depth: int) -> Iterator[Template]:
        """*parts* written one after the other.

        An empty value after a ``/`` is the unset state of a segment, not one that is sent.
        """
        options: list[list[Template]] = []
        for part in parts:
            texts = self._templates(part, frame, depth)
            if options and all(
                t and isinstance(t[-1], str) and t[-1][-1:] == "/" for t in options[-1]
            ):
                texts = [t for t in texts if any(t)] or texts
            options.append(texts)
        for chosen in product(*options):
            yield tuple(piece for template in chosen for piece in template)

    # -- Names -------------------------------------------------------------

    def _name(self, name: str, frame: Frame, depth: int) -> Iterable[Value]:
        if name in ("self", "cls") and frame.fn.owner is not None:
            return [frame.this or Instance(frame.fn.owner)]
        if frame.body is not None and name in frame.body.fields:
            return self._field(Instance(frame.body), name, depth)
        while frame.fn.name:
            if found := self._local(name, frame, depth):
                return found
            if frame.fn.outer is None:
                break
            # The function around it, whose locals may be set after this one is defined.
            frame = Frame(frame.fn.outer, this=frame.this)
        module = self._project.module(frame.fn.path)
        return self._global(module, name, depth) if module is not None else [(Hole(name),)]

    def _local(self, name: str, frame: Frame, depth: int) -> list[Value]:
        """What the local or parameter *name* of *frame*'s function is."""
        fn, args, this = frame.fn, frame.args, frame.this
        live, settled = _reaching(fn.assigned.get(name, []), name, frame.line)
        out = [v for a in live for v in self._of(a.value, Frame(fn, a.line, args, this), depth)]
        if settled:
            return out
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
        if assigned := module.top.assigned.get(name):
            live, _ = _reaching(assigned, name, _END)
            return [v for a in live for v in self._of(a.value, Frame(module.top, a.line), depth)]
        if name in module.classes:
            return [module.classes[name]]
        if name not in module.imports or depth > _MAX_DEPTH:
            return [(Hole(name),)]
        source, taken = module.imports[name]
        if taken is None:
            return [self._project.imported(module.path, source) or Library(source)]
        if found := self._project.imported(module.path, f"{source}.{taken}"):
            return [found]
        if (found := self._project.imported(module.path, source)) and found is not module:
            return self._global(found, taken, depth + 1)
        return [Library(f"{source}.{taken}")]

    def _member(self, of: Value, name: str, depth: int) -> Iterable[Value]:
        match of:
            case Instance() | Class():
                this = of if isinstance(of, Instance) else Instance(of)
                return self._field(this, name, depth) or [(Hole(name),)]
            case Module():
                return self._global(of, name, depth)
            case Library(dotted=dotted):
                return [Library(f"{dotted}.{name}")]
        return [(Hole(name),)]

    def _field(self, this: Instance, name: str, depth: int) -> list[Value]:
        """What the attribute *name* of *this* is given, in its class or the nearest base."""
        cls = self._holder(this.cls, name, depth)
        module = self._project.module(cls.path) if cls is not None else None
        out: list[Value] = []
        for fn, given in cls.fields[name] if cls is not None and module is not None else ():
            if fn is None:
                out += self._of(given, Frame(module.top, this=this, body=cls), depth)
                continue
            args = {}
            if this.call is not None and this.frame is not None and fn.name == "__init__":
                args = {k: (v, this.frame) for k, v in fn.bind(this.call).items()}
            out += self._of(given, Frame(fn, args=args, this=this), depth)
        return out

    def _holder(self, cls: Class, name: str, depth: int) -> Class | None:
        """*cls*, or the nearest class it extends, that gives *name* a value."""
        if name in cls.fields or depth > _MAX_DEPTH:
            return cls if name in cls.fields else None
        module = self._project.module(cls.path)
        for base in cls.bases if module is not None else ():
            for found in self._of(base, Frame(module.top), depth):
                extended = isinstance(found, Class) and found is not cls
                if extended and (holder := self._holder(found, name, depth + 1)):
                    return holder
        return None

    # -- Calls -------------------------------------------------------------

    def _call(self, call: Call, frame: Frame, depth: int) -> Iterable[Value]:
        receiver = call.callee.of if isinstance(call.callee, Member) else None
        if receiver is not None and call.name in FORMATS:
            return self._format(call, receiver, frame, depth)
        if call.name == "super" and frame.fn.owner is not None:
            return self._name("self", frame, depth)
        found = (
            self._built(call, frame, depth)
            or self._made(call, frame, depth)
            or self._returned(call, receiver, frame, depth)
            or self._edited(call, receiver, frame, depth)
        )
        if found:
            return found
        match call.args:
            case (Text(text=setting), *_) if _SETTING_RE.fullmatch(setting):
                return [(Hole(setting),)]  # `os.getenv("API_URL")`
        return [(Hole(call.name or "call"),)]

    def _templates(self, expr: Expr, frame: Frame, depth: int) -> list[Template]:
        return [text_of(v) for v in self._of(expr, frame, depth)]

    def _built(self, call: Call, frame: Frame, depth: int) -> list[Value]:
        """The text a function builds from its arguments: ``str(x)``, ``urljoin(base, path)``."""
        if call.name in _SAME_ARGUMENT and call.args:
            return self._of(call.args[0], frame, depth)
        if call.name == "urljoin" and len(call.args) == 2:
            bases, paths = (self._templates(a, frame, depth) for a in call.args)
            return [url_joined(base, path) for base, path in product(bases, paths)]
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
            objects = self._of(receiver, frame, depth)
            this = next((o for o in objects if isinstance(o, Instance)), None)
        defaults = {name: value for name, value in fn.params.items() if value is not None}
        args = {k: (v, Frame(fn)) for k, v in defaults.items()}
        args |= {k: (v, frame) for k, v in fn.bind(call).items()}
        inside = Frame(fn, args=args, this=this)
        return [v for r in fn.returns for v in self._of(r, inside, depth)]

    def _edited(self, call: Call, receiver: Expr | None, frame: Frame, depth: int) -> list[Value]:
        """The text *receiver* after one of its own methods; nothing for any other method."""
        if receiver is None:
            return []
        if call.name in _SAME_RECEIVER:
            return self._of(receiver, frame, depth)
        match call.args:
            case () if call.name in TRIMS:
                return self._templates(receiver, frame, depth)
            case (what,) if call.name in TRIMS:
                texts, cuts = (self._templates(x, frame, depth) for x in (receiver, what))
                return [trimmed(t, call.name, cut) for t, cut in product(texts, cuts)]
            case (old, new) if call.name == "replace":
                texts = self._templates(new, frame, depth)
                put = texts[0] if len(texts) == 1 else (UNSETTLED,)
                was = old.text if isinstance(old, Text) else ""
                return [replaced(t, was, put) for t in self._templates(receiver, frame, depth)]
        return []

    def _format(self, call: Call, receiver: Expr, frame: Frame, depth: int) -> Iterator[Value]:
        for template in self._templates(receiver, frame, depth):
            match template:
                case (str() as text,):
                    yield from self._joined(slots(call, text), frame, depth)
                case _:
                    yield (Hole("format"),)

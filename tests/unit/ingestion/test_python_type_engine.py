"""Python calls answered from types. A case marks the calls it asks about as ``«n»name(...)``
and says which definitions each one runs."""

from __future__ import annotations

import gc
import random
import re
from datetime import datetime
from pathlib import Path

import pytest

from repowise.core.ingestion import FileTraverser
from repowise.core.ingestion.call_resolver import CallResolver
from repowise.core.ingestion.graph import GraphBuilder
from repowise.core.ingestion.models import FileInfo, ParsedFile
from repowise.core.ingestion.parser import ASTParser
from repowise.core.ingestion.type_engine import evaluate
from repowise.core.ingestion.type_engine.index import MemberInfo
from repowise.core.ingestion.type_engine.languages.python.operations import Operations

_MARK = re.compile("«(\\w+)»")


def _parsed(root: Path, files: dict[str, str]) -> dict[str, ParsedFile]:
    """*files* parsed, with their imports resolved."""
    builder = GraphBuilder(root)
    for path, text in files.items():
        target = root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        plain = _MARK.sub("", text)
        target.write_text(plain, encoding="utf-8")
        info = FileInfo(
            path=path, abs_path=str(target), language="python", size_bytes=len(plain),
            git_hash="", last_modified=datetime.now(), is_test=False, is_config=False,
            is_api_contract=False, is_entry_point=False,
        )
        builder.add_file(ASTParser().parse_file(info, plain.encode()))
    builder.build()
    return dict(builder._parsed_files)


def _resolver(parsed: dict[str, ParsedFile]) -> CallResolver:
    return CallResolver(parsed, {path: set() for path in parsed})


def _ask(root: Path, files: dict[str, str]) -> dict[str, str]:
    """What each marked call runs, as ``Class.method``; ``?reason`` where nobody can say."""
    parsed = _parsed(root, files)
    resolver = _resolver(parsed)
    found: dict[str, str] = {}
    for path, text in files.items():
        for mark in _MARK.finditer(text):
            at = len(_MARK.sub("", text[: mark.start()]).encode())
            answer = resolver._engine_for(path).answers(path)[at]
            names = sorted(s.partition("::")[2].replace("::", ".") for s in answer.symbols)
            unknown = f"?{answer.unknown}" if answer.unknown else "outside"
            found[mark[1]] = " ".join(names) or unknown
    return found


@pytest.fixture
def one(tmp_path: Path):
    return lambda text: _ask(tmp_path, {"m.py": text})


_SHOP = """from __future__ import annotations
from dataclasses import dataclass
from typing import Generic, Iterator, Optional, TypeVar

T = TypeVar("T")

class Line:
    def size(self) -> int: ...

@dataclass
class Order:
    first: Line
    lines: list[Line]
    def next(self): return self
    @property
    def last(self): return self.lines[-1]
    @classmethod
    def make(cls): return cls(Line(), [])
    @staticmethod
    def blank(): return Line()
    def __enter__(self): return self.first
    def __exit__(self, *a): ...
    def __iter__(self) -> Iterator[Line]: ...
    def __add__(self, other): return Line()

class Special(Order):
    def size(self): ...
"""


def test_every_form_of_a_receiver_is_typed(one) -> None:
    found = one(_SHOP + """
class Shop:
    default = Order.make()
    def __init__(self, order: Order, spare=None):
        self.order = order
        self.by_name: dict[str, Order] = {}
        self.spare = spare or Special.make()
    async def load(self) -> Order: ...
    async def run(self, given: Optional[Order], *rest: Line, **named: Line):
        self.order.«attribute»next().«returned»next()
        self.default.«class_attribute»next()
        self.order.last.«computed»size()
        self.order.lines[0].«indexed»size()
        for line in self.order.lines: line.«looped»size()
        for line in self.order: line.«iterated»size()
        with self.order as entered: entered.«entered»size()
        (await self.«own»load()).«awaited»next()
        for key, value in self.by_name.items(): value.«unpacked»next()
        a, (b, c) = 1, (Line(), self.order)
        b.«nested»size(); c.«nested_too»next()
        given.«optional»next()
        rest[0].«rest»size(); named["x"].«named»size()
        [o.«comprehension»next() for o in self.by_name.values()]
        max(self.order.lines, key=lambda l: l.size()).«picked»size()
        (self.order + 1).«operator»size()
        Order.«static»blank().«static_result»size()
        Special.«inherited»make().«as_the_subclass»size()
        self.spare.«either»size()
        sorted(self.order.lines)[0].«sorted»size()
        if (walrus := self.order.first): walrus.«walrus»size()
        print(«builtin»len(self.order.lines))
""")
    line, following = "Line.size", "Order.next"
    assert found == {
        "attribute": following, "returned": following, "class_attribute": following,
        "computed": line, "indexed": line, "looped": line, "iterated": line, "entered": line,
        "own": "Shop.load", "awaited": following, "unpacked": following, "nested": line,
        "nested_too": following, "optional": following, "rest": line, "named": line,
        "comprehension": following, "picked": line, "operator": line,
        "static": "Order.blank", "static_result": line, "inherited": "Order.make",
        "as_the_subclass": "Special.size", "either": "?receiver", "sorted": line,
        "walrus": line, "builtin": "outside",
    }


def test_a_name_holds_what_reaches_it(one) -> None:
    found = one("""class A:
    def go(self): ...
class B:
    def go(self): ...
    def only(self): ...

def assigned(flag):
    x = A()
    x.«first»go()
    x = B()
    x.«second»go()
    if flag: x = A()
    x.«joined»go()

def narrowed(x: A | B):
    if isinstance(x, A):
        x.«tested»go()
    else:
        x.«rest»go()
    if not isinstance(x, B): return
    x.«after»go()

def looped(items):
    held = None
    for item in items:
        if held is not None: held.«carried»go()
        held = A()

def tried():
    try: x = A()
    except ValueError: x = B()
    x.«either»go()

def matched(x: A | B):
    match x:
        case A(): x.«case»go()

def unknown(flag, other):
    x = A()
    if flag: x = other()
    x.«open»go()

def deleted():
    x = A()
    def later(): x.«captured»go()
    x = B()
    return later
""")
    assert found == {
        "first": "A.go", "second": "B.go", "joined": "A.go B.go", "tested": "A.go",
        "rest": "B.go", "after": "B.go", "carried": "A.go", "either": "A.go B.go",
        "case": "A.go", "open": "?receiver", "captured": "A.go B.go",
    }


def test_generics_carry_their_arguments(one) -> None:
    found = one("""from typing import Callable, Generic, Protocol, Self, TypeVar
T = TypeVar("T")
class Item:
    def use(self): ...
class Box(Generic[T]):
    def __init__(self, held: T): self.held = held
    def get(self) -> T: ...
    def same(self) -> Self: ...
class Case[K]:
    def open(self) -> K: ...
class Items(Box[Item]):
    def extra(self): ...
def first(xs: list[T]) -> T: ...
def twice(f: Callable[..., T]) -> T: ...
def made() -> Item: ...
def go(case: Case[Item], items: Items):
    Box(Item()).get().«solved»use()
    Box(Item()).held.«attribute»use()
    case.open().«written»use()
    items.get().«base»use()
    items.same().«self_type»extra()
    first([Item()]).«function»use()
    twice(made).«callback»use()
    twice(lambda: Item()).«lambda_»use()
""")
    assert found == {
        **dict.fromkeys(
            ["solved", "attribute", "written", "base", "function", "callback", "lambda_"],
            "Item.use",
        ),
        "self_type": "Items.extra",
    }


def test_decorators_and_descriptors(one) -> None:
    found = one("""import functools
from typing import Callable, overload
class Item:
    def use(self): ...
def plain(f):
    @functools.wraps(f)
    def inner(*a): return f(*a)
    return inner
def typed(f) -> Callable[..., Item]: ...
def prop(f): return property(f)
class Field:
    def __get__(self, obj, owner=None) -> Item: ...
class Meta(type):
    def register(cls): ...
class Model(metaclass=Meta):
    field = Field()
    @functools.cached_property
    def cached(self): return Item()
    @prop
    def made(self): return Item()
    @overload
    def pick(self, n: int) -> Item: ...
    @overload
    def pick(self, n: str) -> "Model": ...
    def pick(self, n): ...
    def __getattr__(self, name): return Item()
@plain
def wrapped(): return Item()
@typed
def changed(): ...
def go(m: Model):
    «wrapped»wrapped().«wrapped_result»use()
    changed().«changed_result»use()
    m.field.«descriptor»use()
    m.cached.«cached»use()
    m.made.«factory»use()
    m.anything.«computed»use()
    Model.«metaclass»register()
    m.pick(1).«by_number»use()
    m.pick("a").«by_text»pick(1)
""")
    use = "Item.use"
    assert found == {
        "wrapped": "wrapped", "wrapped_result": use, "changed_result": use, "descriptor": use,
        "cached": use, "factory": use, "computed": use, "metaclass": "Meta.register",
        "by_number": use, "by_text": "Model.pick",
    }


def test_the_line_of_classes_decides(one) -> None:
    found = one("""from vendor import Outside
class Base:
    def a(self): ...
    def b(self): ...
class Left(Base):
    def a(self): ...
class Right(Base):
    def a(self): ...
    def b(self): ...
class Both(Left, Right):
    def a(self):
        super().«above»a()
    def c(self):
        super().«skipped»b()
class Late(Outside, Base): ...
class Early(Base, Outside): ...
def go(both: Both, late: Late, early: Early):
    both.«diamond»b()
    late.«behind_unread»a()
    early.«before_unread»a()
    late.«unread»other()
""")
    assert found == {
        "above": "Left.a", "skipped": "Right.b", "diamond": "Right.b",
        "behind_unread": "Base.a", "before_unread": "Base.a", "unread": "outside",
    }


def test_a_scope_sees_what_python_lets_it_see(one) -> None:
    found = one("""def helper(): ...
class Store:
    def save(self): ...
def make():
    class Store:
        def save(self): ...
        def run(self):
            self.«own»save()
            «global_»helper()
            «shadowed»Store().«local»save()
    return Store
class Outer:
    def helper(self): ...
    def run(self):
        «not_the_method»helper()
        Store().«module»save()
def shadow(helper):
    «parameter»helper()
""")
    assert found == {
        "own": "make.Store.save", "global_": "helper", "shadowed": "make.Store",
        "local": "make.Store.save", "not_the_method": "helper", "module": "Store.save",
        "parameter": "?receiver",
    }


def test_nothing_is_guessed(one) -> None:
    found = one("""from typing import Any, Protocol
from vendor import thing
class A:
    def go(self): ...
class Handler(Protocol):
    def __call__(self) -> A: ...
class Shape(Protocol):
    def go(self): ...
def f(untyped, anything: Any, handler: Handler, some: type):
    untyped.«parameter»go()
    anything.«any_»go()
    thing().«library»go()
    A().«missing»absent()
    «handed»handler().«result»go()
    some().«some_class»go()
    getattr(A(), "go")()
""")
    assert found == {
        "parameter": "?receiver", "any_": "?receiver", "library": "?receiver",
        "missing": "?receiver", "handed": "?receiver", "result": "A.go",
        "some_class": "?receiver",
    }


_PACKAGE = {
    "pkg/__init__.py": "from .models import User as Person\nfrom .util import *\n",
    "pkg/models.py": (
        "class Base:\n    def save(self): return self\n    @classmethod\n"
        "    def make(cls): return cls()\n"
        "class User(Base):\n    def name(self): ...\n"
    ),
    "pkg/util/__init__.py": "from .text import slug\n",
    "pkg/util/text.py": "def slug(): ...\ndef _hidden(): ...\n",
}


def test_imports_lead_to_the_definition(tmp_path: Path) -> None:
    use = """import pkg
import pkg.models as models
from pkg import Person, util, models as again
from pkg.models import User
def go(quoted: "models.User", dotted: pkg.models.User):
    Person.«reexported»make().«reexported_result»name()
    pkg.Person().«through_package»save().«self_»name()
    models.User().«alias»name()
    again.«module»User()
    util.«inner»slug()
    pkg.«star»slug()
    quoted.«quoted»name()
    dotted.«dotted»name()
"""
    found = _ask(tmp_path, {**_PACKAGE, "app.py": use})
    assert found == {
        "reexported": "Base.make", "reexported_result": "User.name",
        "through_package": "Base.save", "self_": "User.name", "alias": "User.name",
        "module": "User", "inner": "slug", "star": "slug", "quoted": "User.name",
        "dotted": "User.name",
    }


def test_a_classmethod_builds_the_class_it_is_called_on(tmp_path: Path) -> None:
    shapes = """class Base:
    @classmethod
    def create(cls): return cls()
    @classmethod
    def maybe(cls, flag):
        if not flag: return None
        return cls()
    @classmethod
    def shadowed(cls, config):
        cls = config
        return cls()
    def draw(self): ...
class Sub(Base):
    def draw(self): ...
class Outer:
    class Inner:
        def draw(self): ...
"""
    use = """from shapes import Base, Outer, Sub
def go(inner: Outer.Inner, unread: missing.Base):
    made = Sub.create()
    made.«local»draw()
    Sub.create().«chained»draw()
    Base.create().«base»draw()
    Base.maybe(1).«or_none»draw()
    Base.shadowed(1).«shadowed»draw()
    inner.«nested»draw()
    unread.«unread»draw()
"""
    assert _ask(tmp_path, {"shapes.py": shapes, "use.py": use}) == {
        "local": "Sub.draw", "chained": "Sub.draw", "base": "Base.draw", "or_none": "Base.draw",
        "shadowed": "?receiver", "nested": "Inner.draw", "unread": "?receiver",
    }


_CYCLES = {
    "a.py": """from b import B, back
class A:
    def __init__(self): self.b = B()
    def step(self): return self.b.step()
    def me(self): return self
def there(n): return back(n) if n else A()
def go():
    A().step().«through»me()
    there(3).«mutual»me()
""",
    "b.py": """import a
class B:
    def __init__(self): self.a = a.A()
    def step(self): return self.a.step()
def back(n): return a.there(n - 1)
class Loop(Loop2): ...
class Loop2(Loop): ...
""",
}


def test_answers_that_need_each_other_are_unknown(tmp_path: Path) -> None:
    assert _ask(tmp_path, _CYCLES) == {"through": "?receiver", "mutual": "?receiver"}


def test_the_order_of_files_and_of_questions_changes_nothing(tmp_path: Path) -> None:
    files = {**_PACKAGE, **_CYCLES, "shop.py": _SHOP, "app.py": """from pkg import Person
from shop import Order, Special
from a import A, there
def go(o: Order, p: Person):
    p.save().name(); Person.make().save().name()
    o.next().last.size(); Special.make().size(); o.first.size()
    for line in o: line.size()
    A().step().me(); there(1).me(); A().me().b.step()
"""}
    parsed = _parsed(tmp_path, files)

    def edges(built: list[str], asked: list[str]) -> set[tuple[str, str, int]]:
        resolver = _resolver({path: parsed[path] for path in built})
        return {
            (edge.caller_id, edge.callee_id, edge.line)
            for path in asked
            for edge in resolver.resolve_file(path, parsed[path].calls)
        }

    expected = edges(list(parsed), list(parsed))
    assert len(expected) > 15
    shuffled = random.Random(7)
    for _ in range(12):
        built, asked = list(parsed), list(parsed)
        shuffled.shuffle(built)
        shuffled.shuffle(asked)
        assert edges(built, asked) == expected


def test_a_miss_is_recorded_so_that_adding_the_name_reaches_the_file(tmp_path: Path) -> None:
    files = {
        **_PACKAGE,
        "use.py": "from pkg.models import User\ndef go(): User().missing()\n",
        "other.py": "def alone(): ...\n",
    }
    parsed = _parsed(tmp_path, files)
    engine = _resolver(parsed)._engine_for("use.py")
    for path in parsed:
        engine.answers(path)
    base = "pkg/models.py|Base"
    assert engine.reads.reach([("member", base, "missing")]) == {"use.py"}
    assert "use.py" in engine.reads.reach([("export", "pkg/models.py", "User")])
    assert "other.py" not in engine.reads.reach([("export", "pkg/models.py", "User")])
    assert ("member", base, "missing") in engine.take_reads("use.py")
    assert "use.py" not in engine.reads.reads  # given once, the row is kept elsewhere


def test_an_expression_nested_too_deep_costs_its_own_calls_alone(one) -> None:
    deep = "F()" + ".f()" * 120 + ' + "a"' * 400
    found = one(f"""class F:
    def f(self): return self
def go():
    F().«before»f()
    {deep}
    F().«after»f()
""")
    assert found == {"before": "F.f", "after": "F.f"}


def test_a_body_with_too_many_steps_is_not_read_to_its_end(
    one, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(evaluate, "MAX_STEPS", 40)
    many = "\n".join(f"    x{n} = F().f()" for n in range(60))
    found = one(f"class F:\n    def f(self): return self\ndef go():\n    F().«a»f()\n{many}\n    F().«b»f()\ndef other():\n    F().«c»f()\n")
    assert found == {"a": "F.f", "b": "?limit", "c": "F.f"}


_TWO = """class A:
    def go(self): ...
class B:
    def go(self): ...
def helper(): ...
"""


def test_a_name_may_change_out_of_order(one) -> None:
    found = one(_TWO + """
def comprehension(items):
    x = A()
    [(x := B()) for i in items]
    x.«comprehension»go()

def ternary(flag):
    x = A()
    y = (x := B()) if flag else 0
    x.«ternary»go()

def both(flag):
    if flag and (x := A()): x.«both»go()

def lambda_():
    x = A()
    later = lambda: x.«lambda_»go()
    x = B()
    return later

def nonlocal_():
    x = A()
    def change():
        nonlocal x
        x = B()
    change()
    x.«nonlocal_»go()

held = None
def global_(items):
    global held
    held = A()
    for i in items:
        held.«global_»go()
        held = B()
""")
    either = "A.go B.go"
    assert found == {
        **dict.fromkeys(["comprehension", "ternary", "lambda_", "nonlocal_", "global_"], either),
        "both": "A.go",
    }


def test_a_class_body_hides_its_names_from_what_runs_inside_it(one) -> None:
    found = one(_TWO + """
class K:
    def helper(): ...
    «body»helper()
    made = [«comprehension»helper() for _ in range(3)]
    first = [i for i in «iterable»helper()]
    later = lambda: «lambda_»helper()
""")
    assert found == {
        "body": "K.helper", "iterable": "K.helper", "comprehension": "helper", "lambda_": "helper",
    }


def test_super_starts_behind_the_class_it_names(one) -> None:
    found = one("""class Base:
    def go(self): ...
class Middle(Base):
    def go(self): ...
class Leaf(Middle):
    def go(self):
        super().«own»go()
        super(Leaf, self).«named»go()
        super(Middle, self).«further»go()
        super(unknown, self).«unread»go()
""")
    assert found == {
        "own": "Middle.go", "named": "Middle.go", "further": "Base.go", "unread": "?receiver",
    }


def test_a_pattern_binds_its_names(one) -> None:
    found = one(_TWO + """
def go(pair: tuple[A, B], items):
    match pair:
        case first, second:
            first.«first»go(); second.«second»go()
    held = A()
    for item in items:
        held.«looped»go()
        match item:
            case [B() as held, *_]: pass
""")
    assert found["first"] == "A.go"
    assert found["second"] == "B.go"
    assert found["looped"] in ("A.go B.go", "?receiver")


@pytest.mark.parametrize("test", [
    " or ".join(f"isinstance(x{i}, A)" for i in range(300)),
    "(" * 40 + "x" + "".join(f" {op} y{i})" for i, op in enumerate(["and", "or"] * 20)),
])
def test_a_long_test_is_read_once(one, monkeypatch, test) -> None:
    from repowise.core.ingestion.parser.flow.python_expr import ExpressionReader

    asked = []
    assume = ExpressionReader.assume
    monkeypatch.setattr(
        ExpressionReader, "assume", lambda self, *a: asked.append(1) or assume(self, *a)
    )
    assert one(_TWO + f"def f(x):\n    if {test}:\n        A().«n»go()\n") == {"n": "A.go"}
    assert len(asked) < 3_000


def test_a_number_of_any_length_is_read(one) -> None:
    assert one(_TWO + f"x = 1{'0' * 5_000}\nA().«n»go()\n") == {"n": "A.go"}


def test_the_later_of_a_star_import_and_a_name_wins(tmp_path: Path) -> None:
    files = {
        "a.py": "class A:\n    def run(self): ...\n\none = A()\ntwo = A()\nthree = A()\n",
        "b.py": "class B:\n    def run(self): ...\n\none = B()\ntwo = B()\n",
        # Exports ``one`` alone.
        "c.py": '__all__ = ["one"] + []\nfrom b import one, two\nthree = two\n',
        "use.py": """
from a import one, three
from b import *
from a import two
from c import *
def go():
    one.«starred»run(); two.«named»run(); three.«unlisted»run()
""",
    }
    assert _ask(tmp_path, files) == {"starred": "B.run", "named": "A.run", "unlisted": "A.run"}


def test_a_method_for_the_type_checker_alone_is_no_target(one) -> None:
    found = one("""
from typing import TYPE_CHECKING
class Real:
    def run(self): ...
class Mixin:
    if TYPE_CHECKING:
        def run(self): ...
        def lone(self): ...
        item: Real
    else:
        def both(self): ...
class Whole(Mixin, Real):
    def go(self):
        self.«real»run(); self.«lone»lone(); self.«both»both(); self.item.«item»run()
""")
    assert found["real"] == found["item"] == "Real.run"
    assert found["both"] == "Mixin.both"
    assert "Mixin" not in found["lone"]


def test_a_class_method_types_what_it_hands_back(tmp_path: Path) -> None:
    files = {
        "pkg/__init__.py": "",
        "pkg/shapes.py": '''
class Shape:
    @classmethod
    def make(cls, *a): return cls("(")
    @classmethod
    def maybe(cls, flag): return cls("#") if flag else None
    @classmethod
    def other(cls, factory):
        cls = factory
        return cls()
    def draw(self): ...
    class Inner:
        def go(self): ...
class Tile(Shape):
    def draw(self): ...
''',
        "pkg/use.py": '''
from pkg import shapes
import pkg.shapes
from pkg.shapes import Shape, Tile
def go(dotted: shapes.Shape, quoted: "pkg.shapes.Tile", inner: Shape.Inner, unread: missing.Shape):
    dotted.«dotted»draw(); quoted.«quoted»draw(); inner.«inner»go(); unread.«unread»draw()
    Shape.make().«made»draw(); Tile.make().«sub»draw(); Shape.maybe(1).«maybe»draw()
    Shape.other(dotted).«other»draw()
''',
    }
    found = _ask(tmp_path, files)
    assert found["dotted"] == found["made"] == found["maybe"] == "Shape.draw"
    assert found["quoted"] == found["sub"] == "Tile.draw"
    assert found["inner"] == "Inner.go"
    assert "draw" not in found["unread"] + found["other"]


def test_a_closure_sees_what_the_functions_around_it_import(tmp_path: Path) -> None:
    files = {
        "deco.py": "def command(f): ...\n",
        "files.py": "import typing as t\ndef open_file(name) -> t.IO[t.Any]: ...\nclass Atomic:\n    def close(self): ...\n",
        "core.py": '''
import files
class Group:
    def command(self, *args):
        from deco import command
        def decorator(f):
            return «closure»command(*args)(f)
        return decorator
def go():
    files.open_file("a").«library»close()
''',
    }
    found = _ask(tmp_path, files)
    assert found["closure"] == "command"
    assert "close" not in found["library"]


def test_a_base_is_what_its_name_holds_where_the_class_stands(one) -> None:
    found = one("""
class B:
    def hi(self): ...
def unread(M):
    class C(M, B): ...
    C().«chained»hi()
    c = C()
    c.«held»hi()
def outer():
    class B:
        def inner(self): ...
    def declared():
        global B
        class C(B): ...
        C().«declared»hi()
def again():
    class B:
        def old(self): ...
    class B(B):
        def new(self): self.«own»old()
    B().«above»old(); B().«new»new()
""")
    assert "B" not in found["chained"] + found["held"]
    assert found["declared"] == "B.hi"
    assert found["own"] == found["above"] == "again.B.old"
    assert found["new"] == "again.B.new"


def test_a_value_that_reads_its_own_name_adds_the_rest(one) -> None:
    found = one("""
class A:
    def run(self): ...
class B:
    def run(self): ...
shared = A()
picked = None
def swap():
    global shared, picked
    shared = shared or B()
    picked = A() if picked is None else picked
class Base:
    def __init__(self): self.far = A()
class Holder(Base):
    def __init__(self, given: A): self.item = given; self.only = None
    def late(self):
        self.item = self.item or B()
        self.item = self.item if self.item else B()
        self.only = self.only or A()
        self.far = self.far or B()
def go(h: Holder):
    shared.«shared»run(); picked.«picked»run(); h.item
    h.item.«both»run(); h.only.«only»run(); h.far.«far»run()
""")
    assert found["shared"] == found["both"] == "A.run B.run"
    assert found["picked"] == found["only"] == "A.run"
    assert "run" not in found["far"]


_SHAPES = """
class Shape:
    def draw(self): ...

class Other:
    def draw(self): ...

"""


class TestWhatAnnotatesAName:
    """A colon, a comment or a keyword argument that only looks like a declaration."""

    @pytest.mark.parametrize(
        "body",
        [
            "def run(s: Shape):\n    if s:\n        s.name = 1\n    s.«1»draw()",
            "def run(s: Shape):\n    if s: s.name = 1\n    s.«1»draw()",
            "def run(s: Shape):\n    with s:\n        s.«1»draw()",
            "def run(self, s: Shape):\n    for a in s:\n        self.x = a\n    s.«1»draw()",
            "def run(s: Shape, xs):\n    xs.sort(key=lambda s: s.name)\n    s.«1»draw()",
            "def run(s: Shape, xs):\n    xs.sort(key=lambda a, s: s.name)\n    s.«1»draw()",
            "def run(s: Shape, conf):\n    d = {s: conf.value, 1: 2}\n    s.«1»draw()",
            "def run(s: Shape, conf):\n    d = {\n        s: conf.value,\n    }\n    s.«1»draw()",
            'def run(s: Shape):\n    d = {s: "Name", 1: 2}\n    s.«1»draw()',
            "def run(s: Shape, xs):\n    d = xs[s:xs.end]\n    s.«1»draw()",
            "def run(s: Shape, xs):\n    d = xs[\n        s:xs.end\n    ]\n    s.«1»draw()",
            "def run(s: Shape, key=lambda s: s.name):\n    s.«1»draw()",
            "def run(s: Shape, xs=TABLE[s:conf.end]):\n    s.«1»draw()",
            "def run():\n    s: Shape = caplog.records[0]\n    s.«1»draw()",
            "def run():\n    s = Shape()\n    s.«1»draw()",
            "def run(\n    self,\n    s: Shape,\n):\n    s.«1»draw()",
        ],
    )
    def test_the_declared_type_stands(self, one, body: str) -> None:
        assert one(_SHAPES + body + "\n") == {"1": "Shape.draw"}

    @pytest.mark.parametrize(
        "body",
        [
            "def run(s: shapes.Shape):\n    s.«1»draw()",
            'async def run(\n    a=(1, ")"),\n    *,\n    s: shapes.Shape = None,\n):\n    s.«1»draw()',
            "def run(key=lambda a: a.b, s: shapes.Shape = None):\n    s.«1»draw()",
            "def run[T](s: shapes.Shape) -> T:\n    s.«1»draw()",
            "def run():\n    s: shapes.Shape = make()\n    s.«1»draw()",
        ],
    )
    def test_a_dotted_annotation(self, tmp_path: Path, body: str) -> None:
        files = {"shapes.py": _SHAPES, "m.py": "import shapes\n\n" + body + "\n"}
        assert _ask(tmp_path, files) == {"1": "Shape.draw"}

    @pytest.mark.parametrize(
        "body",
        [
            'def run(s):\n    """Do it.\n\n    s: Shape that owns this run.\n    """\n    s.«1»draw()',
            "def run(s):\n    # s: Shape once lived here\n    s.«1»draw()",
            "def run(s):\n    dispatch(s=Shape())\n    s.«1»draw()",
            "def run(b: list[Shape]):\n    b.«1»draw()",
            "def run():\n    s = build_shape()\n    s.«1»draw()",
        ],
    )
    def test_no_declaration_types_nothing(self, one, body: str) -> None:
        assert not one(_SHAPES + body + "\n")["1"].endswith("draw")

    def test_a_parameter_the_parser_could_not_read_types_nothing(self, one) -> None:
        body = "x = broken(\n\ndef run(s: Shape):\n    s.«1»draw()\n"
        assert one(_SHAPES + body) == {"1": "?receiver"}

    def test_the_last_of_two_values_is_the_one_called(self, one) -> None:
        body = "def run():\n    s = Shape()\n    s = Other()\n    s.«1»draw()\n"
        assert one(_SHAPES + body) == {"1": "Other.draw"}

    def test_an_optional_is_called_as_its_payload(self, one) -> None:
        body = "from typing import Optional\n\ndef run(s: Optional[Shape]):\n    s.«1»draw()\n"
        assert one(_SHAPES + body) == {"1": "Shape.draw"}

    def test_annotations_and_defaults_bind_no_name(self, one) -> None:
        body = "def make(): ...\n\ndef run(a: make, b=make):\n    «1»make()\n"
        assert one(body) == {"1": "make"}


class TestWhatACallAssigns:
    """``x = f(..)`` as a statement, and the shapes that only look like it."""

    _MAKERS = """
class Client:
    def get(self, end) -> Shape: ...

async def later() -> Shape: ...

def g() -> Shape: ...

def pair() -> tuple[Shape, Other]: ...

"""

    @pytest.mark.parametrize(
        ("body", "runs"),
        [
            ("r = c.get(\n        ')'\n    )\n    r.«1»draw()", "Shape.draw"),
            ("r = await later()\n    r.«1»draw()", "Shape.draw"),
            ("r = later()\n    r.«1»draw()", None),
            ("r = Other()\n    r == g()\n    r.«1»draw()", "Other.draw"),
            ("a, r = pair()\n    r.«1»draw()", "Other.draw"),
            ("r = g(); r = Other()\n    r.«1»draw()", "Other.draw"),
        ],
    )
    def test_a_call_types_the_name(self, one, body: str, runs: str | None) -> None:
        found = one(_SHAPES + self._MAKERS + f"async def run(c: Client):\n    {body}\n")["1"]
        assert found == runs if runs else not found.endswith("draw")


_MODELS = """from django.db import models

class Base:
    def label(self): ...

class Doc(models.Model, Base):
    def save(self):
        super().«1»save()

class Open(models.Model):
    def __getattr__(self, name): ...

"""


@pytest.mark.parametrize(
    ("call", "runs"),
    [
        ("d.«2»delete()", "outside"),
        ("Doc.objects.«2»filter()", "outside"),
        ("Doc.objects.«2»label()", "outside"),
        # Whoever set an attribute of an object there decides what it is.
        ("d.owner.group.«2»label()", "?receiver"),
        ("d.owner.group.«2»rename()", "outside"),
        ("d.«2»save()", "Doc.save"),
        ("d.«2»label()", "Base.label"),
        ("o.«2»delete()", "?receiver"),
        ("Doc.objects.first().«2»save()", "?receiver"),
    ],
)
def test_what_only_a_class_outside_the_repo_can_have(one, call: str, runs: str) -> None:
    found = one(_MODELS + f"def run(d: Doc, o: Open):\n    {call}\n")
    assert found == {"1": "outside", "2": runs}


def test_what_a_class_of_the_repo_below_may_have(tmp_path: Path) -> None:
    files = {
        "view.py": """import web
from web import View as Shown

class Page(Shown):
    def go(self):
        self.«hook»part()
        self.«theirs»render()
        super().«above»part()

class Other(Shown):
    def render(self): ...
    def run(self):
        self.«sibling»part()

def show(v: web.View, w: web.Window):
    v.«base»part()
    w.«apart»part()
""",
        "home.py": "from view import Page as P\nclass Home(P):\n    def part(self): ...\n",
    }
    assert _ask(tmp_path, files) == {
        "hook": "?receiver", "theirs": "outside", "above": "outside",
        "sibling": "outside", "base": "?receiver", "apart": "outside",
    }


def test_loops_that_wait_for_each_other(one) -> None:
    """What the outer loop holds is asked for while the inner one is being read, and
    the call after both must not see the answer of a half read turn."""
    found = one(
        "class Node:\n"
        "    def up(self) -> 'Node': ...\n"
        "    def name(self): ...\n"
        "class Alias(Node): ...\n\n"
        "def run(a: Node, b: Node):\n"
        "    while isinstance(a, Alias):\n"
        "        while isinstance(b, Alias):\n"
        "            b = a.«inner»up()\n"
        "        a = b.«outer»up()\n"
        "    a.«after»name()\n"
        "    b.«after_b»name()\n"
    )
    assert found == {
        "inner": "Node.up",
        "outer": "Node.up",
        "after": "Node.name",
        "after_b": "Node.name",
    }


def test_what_the_repo_sets_on_a_library_object_is_not_the_librarys(tmp_path: Path) -> None:
    files = {
        "cams.py": "class Cams:\n    def scan(self): ...\n    def get(self): ...\n",
        "start.py": "from cams import Cams\ndef start(app):\n    app.cams = Cams()\n",
        "use.py": """import web
from web import Request

def use(request: Request):
    request.«set»cams()
    request.«unset»scan()
    request.app.other.«further»scan()
    web.«function»get()

class Own(Request):
    def run(self):
        self.«inherited»cams()
""",
    }
    found = _ask(tmp_path, files)
    assert found == {
        "set": "?receiver", "unset": "outside", "further": "?receiver", "function": "outside",
        "inherited": "?receiver",
    }


def test_an_attribute_set_on_an_object_is_no_name_of_the_module(tmp_path: Path) -> None:
    files = {
        "a.py": "class A:\n    def go(self): ...\ndef f(x):\n    x.made = A()\n",
        "b.py": "import a\nfrom a import *\na.made.«read»go()\nmade.«star»go()\n",
    }
    assert "A.go" not in _ask(tmp_path, files).values()


_PAIR = """class A:
    def go(self): ...
class B:
    def go(self): ...
"""


def test_an_object_another_package_keeps_is_not_known(tmp_path: Path) -> None:
    files = {
        "keeper.py": "from shelf import Keeper\nclass Mine(Keeper):\n    def needed(self): ...\n",
        "use.py": "from shelf import current\ndef use():\n    current.keeper.«kept»needed()\n"
        "    current.«own»needed()\n",
    }
    assert _ask(tmp_path, files) == {"kept": "?receiver", "own": "outside"}


_BEHIND = """from django.forms import ModelForm
from django.test import TestCase
from django.views import View
from django.views.generic import RedirectView
from rest_framework.views import APIView
from rest_framework.viewsets import ModelViewSet
from shelf import Shelf, make_base

class Mixin:
    fixed = 1
    def make(self): ...
    def both(self): ...
    def setUp(self): ...
    def dispatch(self): ...
    def assertTrue(self): ...
    def get(self): ...
    def perform_create(self): ...
    def save(self): ...
    def get_permissions(self): ...
    def __len__(self): ...
    @classmethod
    def build(cls): ...
    @property
    def size(self): ...
class Second:
    def both(self): ...
class Unread(Shelf):
    def own(self): ...
    def both(self): ...

"""


@pytest.mark.parametrize(
    ("bases", "call", "runs"),
    [
        pytest.param("TestCase, Mixin", "self.«1»make()", "Mixin.make", id="library base first"),
        pytest.param("Mixin, TestCase", "self.«1»setUp()", "Mixin.setUp", id="mixin first"),
        pytest.param("Shelf, Mixin", "self.«1»make()", "Mixin.make", id="library class of no known kind"),
        pytest.param("Shelf, Mixin", "self.«1»setUp()", "Mixin.setUp", id="the name is another library's"),
        pytest.param("TestCase, Mixin", "type(self).«1»build()", "Mixin.build", id="on the class"),
        pytest.param("TestCase, Mixin, Second", "self.«1»both()", "?receiver", id="two mixins have it"),
        pytest.param("TestCase, Mixin", "self.«1»setUp()", "?receiver", id="known to be a TestCase's"),
        pytest.param("TestCase, Mixin", "self.«1»assertTrue()", "?receiver", id="an assertion of a TestCase"),
        pytest.param("View, Mixin", "self.«1»dispatch()", "?receiver", id="known to be a View's"),
        pytest.param("RedirectView, Mixin", "self.«1»get()", "?receiver", id="known to be a RedirectView's"),
        pytest.param("ModelViewSet, Mixin", "self.«1»perform_create()", "?receiver", id="a view set's"),
        pytest.param("ModelForm, Mixin", "self.«1»save()", "?receiver", id="a model form's"),
        pytest.param("View, Mixin", "self.«1»save()", "Mixin.save", id="the name is another class's"),
        pytest.param("APIView, Mixin", "self.«1»get_permissions()", "?receiver", id="an API view's"),
        pytest.param("TestCase, Mixin", "self.«1»__len__()", "?receiver", id="dunder"),
        pytest.param("TestCase, Mixin", "self.«1»size()", "?receiver", id="a property is not what runs"),
        pytest.param("TestCase, Mixin", "self.«1»fixed()", "?receiver", id="a value is not what runs"),
        pytest.param("TestCase, Mixin", "super().«1»make()", "?receiver", id="super"),
        pytest.param("Unread, Mixin", "self.«1»make()", "Mixin.make", id="own base with an unread parent"),
        pytest.param("Unread, Mixin", "self.«1»own()", "Unread.own", id="the own base has it"),
        pytest.param("Unread, Mixin", "self.«1»both()", "Unread.both", id="the own base has it before the mixin"),
        pytest.param("dict, Shelf, Mixin", "self.«1»keys()", "outside", id="a library class that was read"),
        pytest.param("make_base(), Mixin", "self.«1»make()", "?receiver", id="any class may be the base"),
        pytest.param("Mixin, make_base()", "self.«1»make()", "Mixin.make", id="any class after the mixin"),
    ],
)
def test_a_method_behind_a_library_class_nobody_read(one, bases: str, call: str, runs: str) -> None:
    text = f"class Case({bases}):\n    def test(self):\n        {call}\n"
    assert one(_BEHIND + text) == {"1": runs}


def test_a_line_of_classes_too_long_to_follow_leaves_the_call_open(one, monkeypatch) -> None:
    def too_long(*_):
        raise evaluate.LimitError

    monkeypatch.setattr(Operations, "behind_unread", too_long)
    text = "class Case(TestCase, Mixin):\n    def test(self):\n        self.«1»make()\n"
    assert one(_BEHIND + text) == {"1": "?receiver"}


def test_a_callback_that_is_held_names_no_function(one) -> None:
    """The protocol says what fits, not what runs."""
    assert one("""from typing import Protocol
from unittest import TestCase
class Act(Protocol):
    def __call__(self): ...
class Held:
    def __init__(self, act: Act):
        self.act = act
    def test(self):
        self.«own»act()
class Case(TestCase, Held):
    def test(self):
        self.«held»act()
""") == {"own": "?receiver", "held": "?receiver"}


def test_a_link_past_a_library_class_says_so(tmp_path: Path) -> None:
    text = "class Case(TestCase, Mixin):\n    def own(self): ...\n    def test(self):\n        self.make()\n        self.own()\n"
    parsed = _parsed(tmp_path, {"m.py": _BEHIND + text})
    calls = [call for call in parsed["m.py"].calls if call.target_name in ("make", "own")]
    found = _resolver(parsed).resolve_file("m.py", calls)
    assert {(c.callee_id.rpartition("::")[2], c.confidence, c.origin) for c in found} == {
        ("make", 0.90, "self_inherited"), ("own", 0.93, "type_engine"),
    }


def test_a_class_beside_an_outside_base_may_have_the_name(one) -> None:
    assert one("""
from web import View
class First(View):
    def run(self):
        self.«beside»build()
        self.«nobody»render()
        super().«behind»go()
class Second(View):
    def build(self): ...
    def go(self): ...
class Both(First, Second): ...
""") == {"beside": "?receiver", "nobody": "outside", "behind": "?receiver"}


def test_an_interface_may_hide_a_class_of_the_repo(one) -> None:
    assert one("""
from collections.abc import Mapping
class Own(Mapping):
    def get(self, key): ...
def use(m: Mapping, d: dict):
    m.«interface»get(1)
    m.«left_alone»keys()
    d.«builtin»get(1)
""") == {"interface": "?receiver", "left_alone": "outside", "builtin": "outside"}


def test_a_factory_gives_what_its_meta_names(one) -> None:
    assert one(_PAIR + """
import maker
class Made(maker.Factory):
    class Meta:
        model = A
Made().«model»go()
Made().«package»build()
""") == {"model": "?receiver", "package": "outside"}


@pytest.mark.parametrize("given", ['"csv"', '"r+b"', '"a much longer text than others"', "True", "3"])
def test_a_literal_picks_its_overload(one, given: str) -> None:
    found = one(_PAIR + f"""
from typing import Literal, overload
@overload
def made(kind: Literal["other"]) -> A: ...
@overload
def made(kind: Literal[{given}]) -> B: ...
def made(kind): return kind
made({given}).«written»go()
def use(kind):
    made(kind).«unknown»go()
""")
    # The text of a long one is not kept.
    assert found == {"written": "A.go B.go" if len(given) > 26 else "B.go", "unknown": "A.go B.go"}


@pytest.mark.parametrize("name", ["Short", "A" + "b" * 40])
def test_all_limits_a_star_however_long_its_names(tmp_path: Path, name: str) -> None:
    files = {
        "shop.py": "class Item: ...\nfrom extra import *\n",
        "extra.py": f"from base import Item\n__all__ = ['{name}', '_hidden']\nclass {name}: ...\n"
        "def _hidden(): ...\ndef _left(): ...\n",
        "base.py": "class Item: ...\nclass Other: ...\n",
        "use.py": "import shop\nshop.«own»Item()\nshop.«listed»_hidden()\nshop.«private»_left()\n",
    }
    resolver = _resolver(_parsed(tmp_path, files))
    assert resolver._engine_for("use.py").answers("use.py")[17].symbols == ("shop.py::Item",)
    found = _ask(tmp_path, files)
    assert found == {"own": "Item", "listed": "_hidden", "private": "?receiver"}


def test_a_package_gives_its_own_names_to_the_files_in_it(tmp_path: Path) -> None:
    files = {
        "pkg/__init__.py": "from .deep import run\nfrom .part import part\nclass Base:\n    def go(self): ...\nbase = Base()\n",
        "pkg/deep.py": "def run(): ...\n",
        "pkg/part.py": "def part(): ...\n",
        "pkg/use.py": """from . import Base, base, deep, part, run
class Own(Base):
    def more(self):
        self.«inherited»go()
        super().«above»go()
base.«value»go()
«exported»run()
«shadowed»part()
deep.«module»run()
""",
        "pkg/sub/__init__.py": "",
        "pkg/sub/use.py": "from .. import run\n«up»run()\n",
    }
    assert _ask(tmp_path, files) == {
        "inherited": "Base.go", "above": "Base.go", "value": "Base.go", "exported": "run",
        "shadowed": "part", "module": "run", "up": "run",
    }


def test_a_package_that_stars_the_file_which_imports_from_it(tmp_path: Path) -> None:
    files = {
        "pkg/__init__.py": "from .use import *\n",
        "pkg/use.py": "from . import tool\ndef use():\n    tool.«1»run()\n",
        "pkg/tool/__init__.py": "from .deep import run\n",
        "pkg/tool/deep.py": "def run(): ...\n",
    }
    assert _ask(tmp_path, files) == {"1": "run"}


def test_a_module_imported_beside_its_star(tmp_path: Path) -> None:
    files = {
        "tools.py": "def run(): ...\n",
        "use.py": "from tools import *\nimport tools\nimport tools as t\n"
        "tools.«whole»run()\nt.«renamed»run()\n«bare»run()\n",
    }
    assert _ask(tmp_path, files) == {"whole": "run", "renamed": "run", "bare": "run"}


def test_folders_without_an_init_are_packages(tmp_path: Path) -> None:
    files = {"top/mid/low.py": "def run(): ...\n", "use.py": "import top.mid.low\ntop.mid.low.«1»run()\n"}
    assert _ask(tmp_path, files) == {"1": "run"}


def test_what_runs_comes_before_what_only_the_type_checker_sees(one) -> None:
    assert one("""
from __future__ import annotations
from typing import TYPE_CHECKING
class Real:
    def go(self): ...
class Seen:
    def go(self): ...
if TYPE_CHECKING:
    Kind = Seen
    def load() -> int: ...
else:
    Kind = Real
    def load(): return «inside»helper()
    def helper(): ...
if not TYPE_CHECKING:
    Turned = Real
else:
    Turned = Seen
if TYPE_CHECKING:
    Named = Seen
else:
    Named = object
Before = After = Alone = Real
if TYPE_CHECKING:
    Before = Seen
else:
    pass
if not TYPE_CHECKING:
    pass
else:
    After = Seen
if TYPE_CHECKING:
    Alone = Seen
Before().«before»go()
After().«after»go()
Alone().«alone»go()
Kind().«kind»go()
Turned().«turned»go()
def use(named: Named):
    named.«annotated»go()
""") == {
        "inside": "helper", "kind": "Real.go", "turned": "Real.go", "annotated": "Seen.go",
        "before": "Real.go", "after": "Real.go", "alone": "Real.go",
    }


def test_tests_that_leave_one_class(one) -> None:
    assert one(_PAIR + """
def use(a: A | B, b: A | B, c: A | B):
    if type(a) is A:
        a.«exact»go()
    match b:
        case A(): return
    b.«left»go()
    match c:
        case A() if c.go(): return
    c.«guarded»go()
""") == {"exact": "A.go", "left": "B.go", "guarded": "A.go B.go"}


def test_a_block_that_suppresses_may_end_anywhere(one) -> None:
    assert one(_PAIR + """
from contextlib import suppress
def use():
    x = A()
    with suppress(ValueError):
        int("a")
        x = B()
    x.«1»go()
""") == {"1": "A.go B.go"}


def test_a_default_is_one_possibility(one) -> None:
    assert one(_PAIR + """
def use(x=A(), run=use_it, size=""):
    x.«object»go()
    «function»run()
    size.«text»strip()
def use_it(): ...
""") == {"object": "?receiver", "function": "?receiver", "text": "outside"}


def test_a_class_whose_call_gives_another(one) -> None:
    assert one(_PAIR + """
class Meta(type):
    def __call__(cls): return B()
class ByMeta(A, metaclass=Meta): ...
class ByNew(A):
    def __new__(cls): return B()
class Plain(A):
    def __new__(cls): return super().__new__(cls)
class Base:
    @property
    def held(self) -> A: ...
class Changed(Base):
    @Base.held.getter
    def held(self) -> B: ...
ByMeta().«meta»go()
ByNew().«new»go()
Plain().«plain»go()
Changed().held.«getter»go()
""") == {"meta": "B.go", "new": "B.go", "plain": "A.go", "getter": "B.go"}


def test_a_call_of_a_lambda_runs_its_variable(one) -> None:
    assert one("""
short = lambda x: x
def use():
    «1»short(1)
""") == {"1": "short"}


_LOADING = """from importlib import import_module
from django.apps import apps
from django.conf import settings
from django.utils.module_loading import import_string
def get_class(label, name, package="shop.apps"):
    return get_classes(label, [name], package)[0]
def the_loader():
    return import_string(settings.LOADER)
def get_classes(label, names, package="shop.apps"):
    loader = the_loader()
    return loader(label, names, package)
def by_parts(module, name):
    try:
        found = import_module(module)
    except ImportError:
        return None
    return getattr(found, name)
def get_model(label, name):
    if (label, name) in MOVED:
        label = MOVED[label, name]
    return apps.get_model(label, name)
def built(path):
    return import_string(path)()
def of_class(path):
    return import_string(path).objects
def remembered(label, name):
    return KNOWN[label, name]
"""
_SHOP_APPS = {
    "src/shop/__init__.py": "",
    "src/shop/loading.py": _LOADING,
    "src/shop/apps/__init__.py": "",
    "src/shop/apps/cart/__init__.py": "",
    "src/shop/apps/cart/tools.py": "class Cart:\n    def go(self): ...\nclass Line:\n    def go(self): ...\n"
    "def make(): ...\nlate = make()\n",
    "src/shop/apps/cart/models.py": "if not known():\n    class Basket:\n        def go(self): ...\n",
    # The same names in another application, which the loader's own package comes before.
    "tests/cart/__init__.py": "",
    "tests/cart/tools.py": "class Cart:\n    def go(self): ...\n",
}


def test_a_class_loaded_by_its_name(tmp_path: Path) -> None:
    files = _SHOP_APPS | {"src/shop/use.py": """
from django.utils.module_loading import import_string
from shop.loading import by_parts, get_class, get_classes, get_model
Cart = get_class("cart.tools", "Cart")
One, Two = get_classes("cart.tools", ["Cart", "Line"])
class Own(Cart):
    def more(self):
        self.«inherited»go()
def use():
    «called»Cart()
    Cart().«method»go()
    Two().«listed»go()
    get_model("cart", "Basket")().«model»go()
    by_parts("shop.apps.cart.tools", "Line")().«parts»go()
    import_string("shop.apps.cart.tools.Line")().«direct»go()
"""}
    assert _ask(tmp_path, files) == {
        "inherited": "Cart.go", "called": "Cart", "method": "Cart.go", "listed": "Line.go",
        "model": "Basket.go", "parts": "Line.go", "direct": "Line.go",
    }


def test_a_text_that_names_no_certain_class(tmp_path: Path) -> None:
    files = _SHOP_APPS | {
        "a/tasks.py": "class Job:\n    def go(self): ...\n",
        "b/tasks.py": "class Job:\n    def go(self): ...\n",
        "src/shop/use.py": """
from django.utils.module_loading import import_string
from shop.loading import built, by_parts, get_class, get_model, of_class, remembered
def use(name):
    get_class("cart.tools", "Missing")().«missing»go()
    get_class("cart.tools", name)().«unwritten»go()
    get_class("cart.tools", "make")().«function»go()
    get_class("cart.tools", "late")().«value»go()
    by_parts("tasks", "Job")().«two»go()
    import_string("tools.Cart")().«part_of_a_path»go()
    built("shop.apps.cart.tools.Cart")().«instance»go()
    of_class("shop.apps.cart.tools.Cart")().«attribute»go()
    remembered("shop.apps.cart.tools", "Cart")().«no_loader»go()
""",
    }
    found = _ask(tmp_path, files)
    assert set(found.values()) == {"?receiver"}, found


_LOADERS = """from importlib import import_module
from django.utils.module_loading import import_string
NAME = "Cart"
def split(path):
    module, name = path.rsplit(".", 1)
    return getattr(import_module(module), name)
def within(path, package="shop"):
    return import_string(package + "." + path)
def constant(module, name=NAME):
    return getattr(import_module(module), name)
def nothing(module, name=None):
    return getattr(import_module(module), name)
def default(module, name="Line"):
    return getattr(import_module(module), name)
def fixed(module):
    return constant(module, NAME)
def written(module):
    return getattr(import_module(module), "Line")
def prefixed(path):
    return import_string("shop." + path)
def renamed(module, name):
    return getattr(import_module(module), "Old" + name)
def module(path):
    return import_module(path)
"""


def test_a_text_is_the_whole_name_only_where_nothing_else_goes_into_it(tmp_path: Path) -> None:
    """``sale.py`` holds what each text means when it is wrongly read as the whole name."""
    cart = "class Cart:\n    def go(self): ...\nclass Line:\n    def go(self): ...\n"
    files = {
        "loads.py": _LOADERS,
        "shop/__init__.py": "",
        "shop/cart.py": cart,
        "cart.py": cart.replace("go", "wrong"),
        "sale.py": cart.replace("go", "wrong").replace("Line", "tools"),
        "use.py": """
from importlib import import_module
import loads
def use(name):
    loads.split("shop.cart.Cart")().«split»go()
    loads.within("cart.Cart")().«within»go()
    loads.constant("shop.cart", "Line")().«both»go()
    loads.constant("sale.tools")().«constant»wrong()
    loads.nothing("sale.tools")().«nothing»wrong()
    loads.default("sale.tools")().«default»wrong()
    loads.constant("sale.tools", name)().«unwritten»wrong()
    loads.fixed("sale.tools")().«fixed»wrong()
    loads.written("sale.tools")().«written»wrong()
    loads.prefixed("cart.Cart")().«prefixed»wrong()
    loads.renamed("cart", "Cart")().«renamed»wrong()
    loads.module("cart.Cart")().«module»wrong()
    import_module("cart.Cart")().«direct»wrong()
""",
    }
    found = _ask(tmp_path, files)
    assert {k: found.pop(k) for k in ("split", "within", "both")} == {
        "split": "Cart.go", "within": "Cart.go", "both": "Line.go",
    }
    assert set(found.values()) == {"?receiver"}, found


def test_a_generator_is_the_one_argument_of_a_call(one) -> None:
    assert one("""
class Sink:
    def take(self, items): ...
def total(items): ...
def cost(x): ...
def go(sink: Sink, xs):
    «plain»total(«inner»cost(x) for x in xs)
    sink.«method»take(x for x in xs)
""") == {"plain": "total", "inner": "cost", "method": "Sink.take"}


@pytest.mark.parametrize(
    "line",
    [
        "x = «n»make() if a \\\n        else 2",
        "x = 1 if a \\\n        else «n»make()",
        "x = a \\\n        and «n»make()",
        "x = a \\\n        < «n»make()",
        "x = a + \\\n        «n»make()",
        "x = not \\\n        «n»make()",
        "x = print(a, \\\n        «n»make())",
        "x = [«n»make() \\\n        for _ in a if \\\n        a]",
        "x = {1: \\\n        «n»make()}",
        "x = a[\\\n        «n»make()]",
        "x = lambda: \\\n        «n»make()",
        "x: \\\n        int = «n»make()",
        "assert a, \\\n        «n»make()",
        "return \\\n        «n»make()",
        "with a as b, \\\n        «n»make() as c: pass",
        "del a, \\\n        b; «n»make()",
    ],
)
def test_a_line_broken_by_a_backslash_keeps_the_calls_of_its_file(one, line: str) -> None:
    found = one(f"def make(): return 1\ndef run(a, b):\n    {line}\ndef other(): «o»make()\n")
    assert found == {"n": "make", "o": "make"}


@pytest.mark.parametrize(
    "parameters",
    ["T: abc.ABC", "T: abc.ABC | Shop", "T: (abc.ABC, Shop)", "T: Shop", "T", "*T", "**T"],
)
def test_a_type_parameter_keeps_the_calls_of_its_file(one, parameters: str) -> None:
    """Its bound is read in the methods too, where the names of the file have other numbers."""
    before = "".join(f"n{i} = {i}\n" for i in range(40))
    found = one(f"""{before}import abc
class Shop:
    def open(self): ...
class Pool[{parameters}]:
    def __init__(self, first: Shop) -> None:
        self.free: list[tuple[T, Shop]] = []
        self.first: Shop = first
    def get(self, one: T) -> T:
        self.first.«a»open()
        return one
def pick[{parameters}](given: list[T], shop: Shop) -> T:
    held: list[T] = given
    shop.«b»open()
    return held[0]
""")
    assert found == {"a": "Shop.open", "b": "Shop.open"}


def test_a_value_of_a_bounded_type_parameter_has_the_members_of_its_bound(one) -> None:
    found = one("""class Shop:
    def open(self): ...
class Pool[T: Shop]:
    def __init__(self, item: T) -> None:
        self.item: T = item
    def run(self):
        self.item.«a»open()
def go[T: Shop](item: T):
    item.«b»open()
""")
    assert found == {"a": "Shop.open", "b": "Shop.open"}


@pytest.mark.parametrize("bound", ["abc.ABC", "(abc.ABC, Shop)", "Shop"])
def test_a_bound_is_read_in_a_body_with_few_names(one, bound: str) -> None:
    found = one(f"""import abc
from typing import cast
class Shop:
    def open(self): ...
def go[T: {bound}](shop: Shop):
    items: list[T] = []
    shop.«a»open()
    return items
def cut[T: {bound}](shop: Shop):
    shop.«b»open()
    return cast(list[T], [])
class Pool:
    @staticmethod
    def make[T: {bound}](shop: Shop) -> list[T]:
        items: list[T] = []
        shop.«c»open()
        return items
""")
    assert found == dict.fromkeys("abc", "Shop.open")


def test_an_argument_named_as_a_form_of_the_facts_is_an_argument(one) -> None:
    found = one("""class Shop:
    def open(self): ...
def same(slice): return slice
shop = Shop()
kept = same(slice=shop)
def go():
    kept.«a»open()
""")
    assert found == {"a": "Shop.open"}


def test_an_engine_is_let_go_after_the_last_file_that_needs_it(tmp_path: Path) -> None:
    files = {"a.py": "def f(): pass\nf()\n", "b.py": "from a import f\nf()\n"}
    parsed = _parsed(tmp_path, files)
    for later in ((), ("a.py",)):
        resolver = CallResolver(parsed, {path: set() for path in parsed})
        resolver.hold_engines_for(files, later=later)
        held = []
        for path in files:
            assert resolver.resolve_file(path, parsed[path].calls)
            resolver.file_done(path)
            held.append(bool(resolver._engines))
        assert held == [True, bool(later)]
        assert ("export", "a.py", "f") in (resolver.engine_reads("b.py") or ())


def test_what_an_engine_held_goes_without_a_collection(tmp_path: Path) -> None:
    files = {"a.py": "class Held:\n    def run(self): pass\n\nHeld().run()\n"}
    parsed = _parsed(tmp_path, files)
    resolver = CallResolver(parsed, {"a.py": set()})
    resolver.hold_engines_for(files, later=())

    def held() -> int:
        return sum(type(o) is MemberInfo and o.place.path == "a.py" for o in gc.get_objects())

    gc.collect()
    gc.disable()
    try:
        assert resolver.resolve_file("a.py", parsed["a.py"].calls)
        assert held()
        resolver.file_done("a.py")
        assert not held()
    finally:
        gc.enable()


def test_a_build_makes_each_engine_once_and_lets_it_go(tmp_path: Path, monkeypatch) -> None:
    files = {
        "a/rules.py": "RULES = []\ndef rule(fn):\n    RULES.append(fn)\n    return fn\n",
        "b/one.js": "export function f() {}\nf();\n",
        "c/two.py": "from a.rules import rule\n\n@rule\ndef check(): pass\n",
        "d/three.ts": "import { f } from '../b/one.js';\nf();\n",
        "e/four.py": "from c.two import check\nTABLE = [check]\n",
        "f/five.ts": "import { f } from '../b/one.js';\nexport const table = [f];\n",
    }
    made: list[str] = []
    done: list[tuple[str, list[str]]] = []
    for name in ("_python_engine", "_typescript_engine"):
        build = getattr(CallResolver, name)
        monkeypatch.setattr(
            CallResolver, name, lambda self, build=build, name=name: made.append(name) or build(self)
        )
    file_done = CallResolver.file_done

    def noted(self: CallResolver, path: str) -> None:
        file_done(self, path)
        done.append((path, sorted(self._engines)))

    monkeypatch.setattr(CallResolver, "file_done", noted)
    builder = GraphBuilder(tmp_path)
    for path, text in files.items():
        target = tmp_path / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
    for info in FileTraverser(tmp_path).traverse():
        builder.add_file(ASTParser().parse_file(info, Path(info.abs_path).read_bytes()))
    graph = builder.build()
    assert graph.has_edge("c/two.py::check", "a/rules.py::rule") or graph.has_edge(
        "a/rules.py::rule", "c/two.py::check"
    )
    assert sorted(made) == ["_python_engine", "_typescript_engine"]
    # The registration of ``check`` still needs the engine of Python.
    assert done[-1] == ("f/five.ts", ["_python_engine"])


def test_a_yield_fixture_with_a_plain_return_type_types_the_test(tmp_path: Path) -> None:
    conftest = (
        "import pytest\n\n"
        "class Shop:\n"
        "    def open(self):\n"
        "        return True\n\n"
        "@pytest.fixture\n"
        "def shop(){suffix}:\n"
        "    yield Shop()\n"
    )
    cases = [("unannotated", ""), ("plain", " -> Shop"), ("iterator", " -> Iterator[Shop]")]
    for label, suffix in cases:
        header = "from collections.abc import Iterator\n" if label == "iterator" else ""
        found = _ask(
            tmp_path / label,
            {
                "conftest.py": header + conftest.format(suffix=suffix),
                "test_a.py": "def test_a(shop):\n    shop.«a»open()\n",
            },
        )
        assert found == {"a": "Shop.open"}, label

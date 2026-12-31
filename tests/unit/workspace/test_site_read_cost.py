"""The shortcuts of the whole-repo statement site read (``workspace.statement_sites``).

Each skips work whose answer is known: these hold it to the answer the work gives.
"""

from __future__ import annotations

import ast

import pytest

from repowise.core.workspace import orm_queries, statement_sites
from repowise.core.workspace.instance_models import _reads_self, _rebinds_self
from repowise.core.workspace.sqlalchemy_models import _attribute_uses
from repowise.core.workspace.statement_sites import _own_nodes, _parse, read_python_sites

MODELS = """
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

class Base(DeclarativeBase):
    pass

class Offer(Base):
    __tablename__ = "offers"
    id: Mapped[int] = mapped_column(primary_key=True)
    price: Mapped[int] = mapped_column()

class Shop(Base):
    __tablename__ = "shops"
    id: Mapped[int] = mapped_column(primary_key=True)
"""


def _walks(monkeypatch: pytest.MonkeyPatch, texts: dict[str, str]) -> tuple[list[str], list]:
    walked: list[str] = []
    init = orm_queries._Walker.__init__

    def counted(self, reader, fn, env, depth):
        walked.append(fn.qualname)
        init(self, reader, fn, env, depth)

    monkeypatch.setattr(orm_queries._Walker, "__init__", counted)
    return walked, read_python_sites(texts)


def _calls_of(callers: int, body: str) -> str:
    """A module of *callers* functions, each handing its own two parameters to ``helper``."""
    lines = ["from sqlalchemy import select", "from app.models import Offer", ""]
    lines += ["def helper(a, b):", *(f"    {line}" for line in body.splitlines()), ""]
    for i in range(callers):
        lines += [f"def caller_{i}(session, x, y):", "    q = helper(x, y)"]
        lines += ["    return session.execute(select(Offer.id).where(Offer.id == q))", ""]
    return "\n".join(lines)


def test_a_helper_without_a_query_is_walked_once_for_all_its_callers(monkeypatch) -> None:
    texts = {"app/models.py": MODELS, "app/service.py": _calls_of(5, "return clean(a, b)")}
    walked, sites = _walks(monkeypatch, texts)
    # Its own read stands for the five callers': each binds two different unknowns.
    assert walked.count("helper") == 1
    assert len([s for s in sites if s.via == "model"]) == 5


def test_the_same_unknown_twice_is_another_read(monkeypatch) -> None:
    text = "def helper(a, b):\n    return clean(a, b)\n\ndef caller(x):\n    return helper(x, x)\n"
    texts = {"app/models.py": MODELS, "app/service.py": "import sqlalchemy\n" + text}
    walked, _ = _walks(monkeypatch, texts)
    assert walked.count("helper") == 2


#: Queries that rest on whose parameter a helper was handed. ``kept`` is handed on where nobody
#: can place its calls, so what waits on its ``q`` stays open beside the calls that are read.
SERVICES = {
    "a parameter handed back": """
def same(q): return q
def sent(session, q): return session.execute(select(Offer.id).select_from(same(q)))
def kept(session, q): return session.execute(select(Offer.price).select_from(same(q)))
def one(session): return sent(session, select(Offer.id).subquery())
def two(session): return kept(session, select(Offer.id).subquery())
register(kept)
""",
    "a query that waits, one call down": """
def outer(session, q): return inner(session, q)
def inner(session, q): return session.execute(select(Offer.id).select_from(q))
def kept(session, q): return outer(session, q)
def one(session): return kept(session, select(Offer.id).subquery())
register(kept)
""",
    "a query handed on to be sent": """
def send(session, stmt): return session.execute(stmt)
def middle(session, q): return send(session, select(Offer.id).select_from(q))
def kept(session, q): return middle(session, q)
def one(session): return kept(session, select(Offer.id).subquery())
register(kept)
""",
    "a helper too deep to be read": """
def last(q): return q
def d6(q): return last(q)
def d5(q): return d6(q)
def d4(q): return d5(q)
def d3(q): return d4(q)
def d2(q): return d3(q)
def d1(q): return d2(q)
def top(session, q):
    stmt = select(Offer.id).select_from(d1(q))
    return session.execute(stmt)
""",
    "a helper read whole after a read that gave up": """
def top(session, q): return session.execute(select(Offer.id).select_from(d1(q)))
def below(session, q):
    stmt = select(Offer.id).select_from(d2(q))
    return session.execute(stmt)
def d1(q): return d2(q)
def d2(q): return d3(q)
def d3(q): return d4(q)
def d4(q): return d5(q)
def d5(q): return d6(q)
def d6(q): return last(q)
def last(q): return q
""",
    "a query built on the last model handed over": """
def build(q, model): select(model).where(clean(q))
def one(q): build(q, Offer)
def two(q): build(q, Shop)
def three(q): build(q, Offer)
""",
}


def _rows(service: str) -> list:
    head = "from sqlalchemy import select\nfrom app.models import Offer, Shop\n"
    return read_python_sites({"app/models.py": MODELS, "app/service.py": head + service})


@pytest.mark.parametrize("service", SERVICES.values(), ids=SERVICES)
def test_no_caller_gets_what_belongs_to_another(service: str, monkeypatch) -> None:
    found = _rows(service)
    monkeypatch.setattr(orm_queries, "_shape", lambda binding: None)  # every caller's own read
    assert found == _rows(service)
    assert any(site.file_path == "app/service.py" for site in found)


def test_a_read_stands_for_another_only_where_it_would_go_the_same_way() -> None:
    trail = orm_queries._Trail({1})
    trail.follow(orm_queries._Trail({2, 3}, height=1))
    assert trail.fits(2, [4])
    assert not trail.fits(1, [4])  # no budget left for the calls below
    assert not trail.fits(2, [4, 3])  # it would come back to a function being read


def test_a_helper_that_builds_a_query_is_walked_for_each_caller(monkeypatch) -> None:
    body = "return select(Offer.id).where(Offer.id == a, Offer.price == b)"
    walked, _ = _walks(
        monkeypatch, {"app/models.py": MODELS, "app/service.py": _calls_of(3, body)}
    )
    assert walked.count("helper") == 4


FUNCTIONS = """
def plain(a, *args, k=1, **kw):
    b = 1
    c: int = 2
    d += 3
    (e, [f, *g]) = a
    obj.not_a_name = 1
    items[h_index] = 1
    for i, j in a:
        with open(i) as k2, open(j) as (m, n):
            pass
    try:
        pass
    except ValueError as err:
        o = [p for p in a if (q := p)]
    if (r := a):
        async def nested(s=(t := 1)):
            u = 1
            def deeper():
                v = 1
            class Inside:
                w = 1
        x = lambda y: (z := y)
    def direct(aa, bb=(cc := 1)):
        dd = 1
        def below():
            ee = 1
    class Direct:
        ff = 1
        def method(self):
            gg = 1
            self = other
    match a:
        case {"k": hh}:
            ii = 1

class Holder:
    def reads(self):
        return self.value

    def rebinds(self):
        self = self.other
        return self.value

    def nested_only(self):
        if True:
            def inner():
                return self.value
        return 1

    def in_lambda(self):
        return lambda: self.value

    @decorate(self.value)
    def decorated(self, default=self.value):
        del self
"""


def _names_one_by_one(fn) -> set[str]:
    """The names a function binds, read from its own nodes alone."""
    names = set(fn.node_params())
    for node in _own_nodes(fn):
        names.update(statement_sites._assigned_names(node))
        names.update(statement_sites._bound_by(node))
        for child in ast.iter_child_nodes(node):
            names.update(filter(None, [statement_sites._local_binding(child)]))
    return names


def _holds_self(node: ast.AST, *, stored: bool) -> bool:
    name = node if stored else getattr(node, "value", None)
    return (
        (stored or isinstance(node, ast.Attribute))
        and isinstance(name, ast.Name)
        and name.id == "self"
        and isinstance(name.ctx, ast.Load) != stored
    )


def test_one_pass_over_a_module_finds_what_each_function_binds() -> None:
    mod = _parse("app/a.py", FUNCTIONS)
    assert mod is not None and len(mod.functions) == 12
    for fn in mod.functions:
        assert set(statement_sites._local_names(mod, fn)) == _names_one_by_one(fn), fn.qualname
        rebinds = any(_holds_self(n, stored=True) for n in _own_nodes(fn))
        reads = any(_holds_self(n, stored=False) for n in _own_nodes(fn))
        assert _rebinds_self(fn) == rebinds, fn.qualname
        assert _reads_self(fn) == (reads and not rebinds), fn.qualname


@pytest.mark.parametrize(
    "text",
    [
        "db.rpc('f')",
        "db.table ('t')",
        "db.from_('t')",
        "db.query(X)",
        "__tablename__ = 't'",
        "t = Table('t')",
        "cron.schedule('x')",
        "import sqlalchemy",
        "from flask_sqlalchemy import x",
        "import sqlmodel",
        "select(1)",
        "delete (x)",
        "q = 'SeLeCt a FROM b'",
        "q = 'insert into t'",
        "q = 'Update t SET a = 1'",
        "q = 'DELETE FROM t'",
        "x = 1",
        "selected = tables",
        "x.update(y)",
    ],
)
def test_the_quick_look_passes_over_no_file_the_prefilter_reads(text: str) -> None:
    found = statement_sites._PREFILTER_RE.search(text) is not None
    assert statement_sites._may_hold_sites(text) == found


@pytest.mark.parametrize(
    ("text", "said", "calls"),
    [
        ("helper(1)", 1, 1),
        ("x.helper (1)", 1, 1),
        ("f(helper)", 1, 0),
        ("helper(helper)", 2, 1),
        ("my_helper(1); helper_x(1); xhelper(1)", 0, 0),
        ("# the helper\nhelper\n(1)", 2, 1),
    ],
)
def test_how_often_a_file_says_and_calls_a_name(text: str, said: int, calls: int) -> None:
    repo = statement_sites._Repo({"app/a.py": text})
    assert repo._said("app/a.py", "helper") == (said, calls)


def test_what_a_file_does_with_a_relationships_name() -> None:
    text = """
import tags
from x import y as aliased

class Offer:
    tags = 1
    def f(self):
        self.shop = 1

class Outer:
    class Inner:
        def g(self):
            self.tags = 1
    def owner(self): ...

offer.tags; Offer.tags; tags.tags; aliased.tags; offer.shop
get().tags
del offer.tags
"""
    owners = {"tags": "Offer", "shop": "Offer", "owner": "Offer", "unused": "Offer"}
    declared, reads = _attribute_uses(ast.parse(text), owners)
    assert declared == {"tags", "owner"}
    assert sorted(reads) == [("shop", 16), ("tags", 16), ("tags", 17)]

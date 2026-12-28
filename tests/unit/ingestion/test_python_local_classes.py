"""Classes that a Python function defines: their symbols, calls, bases and uses."""

from datetime import datetime
from pathlib import Path

import pytest

from repowise.core.analysis.dead_code.analyzer import DeadCodeAnalyzer
from repowise.core.analysis.public_api import public_symbols
from repowise.core.ingestion.graph import GraphBuilder
from repowise.core.ingestion.models import FileInfo
from repowise.core.ingestion.parser import parse_file
from repowise.core.ingestion.symbol_identity import id_holders


def _parse(tmp_path: Path, source: str, name: str = "sample.py"):
    path = tmp_path / name
    path.write_text(source)
    return parse_file(
        FileInfo(
            path=name, abs_path=str(path), language="python", size_bytes=path.stat().st_size,
            git_hash="", last_modified=datetime.now(), is_test=False, is_config=False,
            is_api_contract=False, is_entry_point=False,
        ),
        source.encode(),
    )


def _graph(tmp_path: Path, *files):
    builder = GraphBuilder(tmp_path)
    for file in files:
        builder.add_file(file)
    return builder.build()


def _edges(graph, *kinds):
    return {
        (source.removeprefix("sample.py::"), target.removeprefix("sample.py::"))
        for source, target, data in graph.edges(data=True)
        if data.get("edge_type") in kinds
    }


def _unused(graph):
    return {f.symbol_name for f in DeadCodeAnalyzer(graph, {}).analyze().findings if f.symbol_name}


def test_a_local_class_and_its_methods_are_symbols_of_their_function(tmp_path):
    parsed = _parse(tmp_path, """def make(name):
    class Store:
        def save(self):
            def inner():
                return 1
            return inner()

        @property
        def size(self):
            return 2

        @size.setter
        def size(self, value):
            pass
    return Store()
""")
    found = {s.id.removeprefix("sample.py::"): (s.kind, s.parent_name) for s in parsed.symbols}
    assert found == {
        "make": ("function", None),
        "make::Store": ("class", "make"),
        "make::Store::save": ("method", "make::Store"),
        "make::Store::save::inner": ("function", "make::Store::save"),
        "make::Store::size": ("method", "make::Store"),
        "make::Store::size#setter": ("method", "make::Store"),
    }
    assert len(parsed.symbols) == len(found)
    assert {s.visibility for s in parsed.symbols if s.name != "make"} == {"private"}
    assert next(s for s in parsed.symbols if s.name == "save").qualified_name == (
        "sample.make.Store.save"
    )


def test_classes_nested_in_classes_keep_their_ids(tmp_path):
    parsed = _parse(tmp_path, """class Outer:
    class Inner:
        def run(self):
            pass
    def run(self):
        pass
""")
    assert [s.id for s in parsed.symbols] == [
        "sample.py::Outer", "sample.py::Outer::Inner", "sample.py::Inner::run", "sample.py::Outer::run",
    ]


def test_calls_belong_to_the_method_and_the_class_body_to_the_function(tmp_path):
    parsed = _parse(tmp_path, """def build():
    return 1

def load():
    return 2

def make():
    class Store:
        kind = build()

        def save(self):
            return load()
    return Store()
""")
    assert _edges(_graph(tmp_path, parsed), "calls") == {
        ("make", "build"), ("make::Store::save", "load"), ("make", "make::Store"),
    }


def test_a_local_class_is_found_from_inside_it_and_nowhere_else(tmp_path):
    parsed = _parse(tmp_path, """class Store:
    pass

def make():
    class Store:
        def copy(self):
            return Store()
    return Store

def other():
    return Store()
""")
    far = _parse(tmp_path, "def far():\n    return Local()\n", "far.py")
    local = _parse(tmp_path, "def near():\n    class Local: pass\n    return Local\n", "near.py")
    assert _edges(_graph(tmp_path, parsed, far, local), "calls") == {
        ("make::Store::copy", "make::Store"), ("other", "Store"),
    }


def test_a_method_does_not_call_its_class_s_other_methods_by_bare_name(tmp_path):
    parsed = _parse(tmp_path, """def load():
    return 1

def make():
    class Store:
        def load(self):
            return 2
        def save(self):
            return load()
    return Store
""")
    assert _edges(_graph(tmp_path, parsed), "calls") == {("make::Store::save", "load")}


def test_a_later_assignment_still_hides_a_local_class(tmp_path):
    parsed = _parse(tmp_path, """def make(other):
    class Store:
        pass
    Store = other
    return Store()
""")
    assert _edges(_graph(tmp_path, parsed), "calls") == set()


def test_bases_are_looked_up_where_the_class_stands(tmp_path):
    parsed = _parse(tmp_path, """class Base:
    pass

class Other:
    pass

class Store(Base):
    pass

def make():
    class Store(Other):
        pass
    class Leaf(Store):
        pass
    return Leaf

def two():
    class Store(Store):
        pass
    return Store

class Last(Store):
    pass
""")
    edges = _edges(_graph(tmp_path, parsed), "extends")
    assert edges == {
        ("Store", "Base"),
        ("make::Store", "Other"),
        ("make::Leaf", "make::Store"),
        ("two::Store", "Store"),
        ("Last", "Store"),
    }


def test_a_local_class_is_not_published(tmp_path):
    parsed = _parse(tmp_path, """def make():
    class Store:
        def save(self): pass
    return Store
""", "__init__.py")
    assert set(public_symbols({"__init__.py": parsed})) == {"__init__.py::make"}
    assert parsed.exports == ["make"]


@pytest.mark.parametrize("use", [
    "return made",
    "return [1, made]",
    "register(made)",
    "table['x'] = made",
    "return lambda: made",
    "value: made = 1",
])
@pytest.mark.parametrize("definition", ["def made(): pass", "class made: pass"])
def test_a_local_definition_its_function_reads_is_used(tmp_path, definition, use):
    parsed = _parse(tmp_path, f"def make(register, table):\n    {definition}\n    {use}\n")
    assert "made" not in _unused(_graph(tmp_path, parsed))


@pytest.mark.parametrize("definition", [
    "def made(): return made",
    "class made:\n        def copy(self): return made",
])
def test_a_local_definition_only_it_reads_itself_is_unused(tmp_path, definition):
    parsed = _parse(tmp_path, f"def make():\n    {definition}\n\ndef other(made):\n    return made\n")
    assert "made" in _unused(_graph(tmp_path, parsed))


def test_the_methods_of_a_local_class_are_not_judged(tmp_path):
    parsed = _parse(tmp_path, """def make():
    class Store:
        def save(self): return self._load()
        def _load(self): return 1
    return Store()
""")
    assert not {"save", "_load"} & _unused(_graph(tmp_path, parsed))


_CLIENT = "class Client:\n    def get(self): pass\n"


@pytest.mark.parametrize(("source", "caller"), [
    ("def make():\n    c = Client()\n    class H:\n        def run(self): c.get()\n    return H\n", "run"),
    ("def make(c: Client):\n    class H:\n        def run(self): c.get()\n    return H\n", "run"),
    ("def make(c: Client):\n    class H:\n        def run(self):\n            def go(): c.get()\n"
     "            return go\n    return H\n", "run::go"),
])
def test_a_method_reads_the_variables_of_the_function_around_its_class(tmp_path, source, caller):
    graph = _graph(tmp_path, _parse(tmp_path, _CLIENT + source))
    assert (f"make::H::{caller}", "Client::get") in _edges(graph, "calls")


def test_self_is_the_innermost_method_that_binds_it(tmp_path):
    parsed = _parse(tmp_path, """class A:
    def help(self): pass
    def make(self):
        class H:
            def help(self): pass
            def run(this): self.help()
            def go(self): self.help()
        return H
""")
    assert _edges(_graph(tmp_path, parsed), "calls") == {
        ("A::make::H::run", "A::help"), ("A::make::H::go", "A::make::H::help"),
    }


def test_a_call_on_a_local_class_does_not_reach_a_namesake(tmp_path):
    parsed = _parse(tmp_path, """class Store:
    def save(self): pass
    def load(self): pass

def make():
    class Store:
        def save(self): pass
        def run(self): self.save()
    store = Store()
    store.save()
    store.load()
    return store

def other():
    store = Store()
    store.save()
""")
    assert _edges(_graph(tmp_path, parsed), "calls") == {
        ("make::Store::run", "make::Store::save"),
        ("make", "make::Store"),
        ("make", "make::Store::save"),
        ("other", "Store"),
        ("other", "Store::save"),
    }


def test_self_reaches_an_override_before_the_base(tmp_path):
    parsed = _parse(tmp_path, """class Base:
    def run(self): pass
    def stop(self): pass

def make():
    class Leaf(Base):
        def run(self): pass
        def go(self):
            self.run()
            self.stop()
    return Leaf
""")
    assert _edges(_graph(tmp_path, parsed), "calls") == {
        ("make::Leaf::go", "make::Leaf::run"), ("make::Leaf::go", "Base::stop"),
    }


def test_a_base_is_not_a_name_of_a_class_further_out_nor_another_module_s(tmp_path):
    parsed = _parse(tmp_path, """from other import thing

class Base:
    pass

def make():
    class Outer:
        class Base:
            pass
        class Near(Base):
            pass
        def build(self):
            class Leaf(Base):
                pass
            return Leaf
    return Outer

def two():
    class Mid:
        pass
    class Leaf(thing.Mid):
        pass
    return Leaf, Mid
""")
    assert _edges(_graph(tmp_path, parsed), "extends") == {
        ("make::Outer::Near", "make::Outer::Base"), ("make::Outer::build::Leaf", "Base"),
    }


def test_a_class_nested_in_a_local_class_is_not_judged(tmp_path):
    parsed = _parse(tmp_path, """def make(Model):
    class Form(Model):
        class Meta:
            fields = 1
    return Form
""")
    assert "Meta" not in _unused(_graph(tmp_path, parsed))


_OF_THE_FILE = """class make:
    class Store:
        def load(self):
            return 1
"""
_OF_A_FUNCTION = """def make():
    class Store:
        def save(self):
            return self.save()
    return Store()
"""


@pytest.mark.parametrize("first", [_OF_THE_FILE, _OF_A_FUNCTION])
def test_a_local_class_never_takes_the_id_of_a_class_of_the_file(tmp_path, first):
    second = _OF_A_FUNCTION if first is _OF_THE_FILE else _OF_THE_FILE
    parsed = _parse(tmp_path, first + second)
    holder = "class make:" in first
    line = 2 if holder else 2 + first.count("\n")
    graph = _graph(tmp_path, parsed)
    assert graph.nodes["sample.py::make::Store"]["start_line"] == line
    stored = {s.id: s for s in id_holders(parsed.symbols)}
    assert stored["sample.py::make::Store"].start_line == line
    # Both keep their own methods, under the ids they have on their own.
    assert "sample.py::Store::load" in graph
    assert "sample.py::make::Store::save" in graph


def test_of_two_local_classes_with_one_name_the_later_one_holds_the_id(tmp_path):
    parsed = _parse(tmp_path, """def make(fast):
    if fast:
        class Store:
            def quick(self):
                return 1
    else:
        class Store:
            def slow(self):
                return 2
    return Store()
""")
    graph = _graph(tmp_path, parsed)
    assert graph.nodes["sample.py::make::Store"]["start_line"] == 7
    assert "sample.py::make::Store::quick" in graph
    assert "sample.py::make::Store::slow" in graph
    assert _unused(graph).isdisjoint({"Store", "quick", "slow"})


def test_a_method_only_a_local_class_declares_is_found(tmp_path):
    parsed = _parse(tmp_path, """def make():
    class Store:
        def run(self):
            self.save()

        def save(self):
            return 1
    store = Store()
    store.run()
    return store
""")
    assert _edges(_graph(tmp_path, parsed), "calls") == {
        ("make", "make::Store"),
        ("make", "make::Store::run"),
        ("make::Store::run", "make::Store::save"),
    }


@pytest.mark.parametrize("call", ["Leaf().stop()", "Leaf.stop(1)", "leaf = Leaf()\n    leaf.stop()"])
@pytest.mark.parametrize("base", ["file", "local"])
def test_a_local_class_has_the_methods_of_its_bases(tmp_path, base, call):
    declared = "class Base:\n    def stop(self): pass\n"
    local = "".join(f"    {line}\n" for line in declared.splitlines())
    parsed = _parse(tmp_path, (
        (declared + "def make():\n" if base == "file" else "def make():\n" + local)
        + f"    class Leaf(Base): pass\n    {call}\n"
        + "def other():\n    class Leaf: pass\n    return Leaf\n"
    ))
    stop = "Base::stop" if base == "file" else "make::Base::stop"
    assert ("make", stop) in _edges(_graph(tmp_path, parsed), "calls")


def test_a_method_behind_a_library_base_is_linked_and_one_on_a_function_is_not(tmp_path):
    parsed = _parse(tmp_path, """from elsewhere import Far

class Base:
    def stop(self): pass

def make():
    class Leaf(Far, Base): pass
    def wrap():
        def stop(): pass
        return stop
    leaf = Leaf()
    leaf.stop()
    wrap.stop()
""")
    targets = {target for _, target in _edges(_graph(tmp_path, parsed), "calls")}
    assert "Base::stop" in targets
    assert "make::wrap::stop" not in targets


def test_a_method_behind_a_base_without_a_name_is_not_guessed(tmp_path):
    parsed = _parse(tmp_path, """from elsewhere import far

class Base:
    def stop(self): pass

def make():
    class Leaf(far(), Base): pass
    leaf = Leaf()
    leaf.stop()
""")
    targets = {target for _, target in _edges(_graph(tmp_path, parsed), "calls")}
    assert "Base::stop" not in targets


def test_a_value_in_a_local_class_body_is_the_name_the_function_binds(tmp_path):
    parsed = _parse(tmp_path, """def conv(v):
    return v

class Base: pass

def make():
    def conv(v):
        return 1
    class Base: pass
    class Leaf(Base):
        table = dict(a=conv)
    return Leaf

def shadowed(conv):
    class Leaf:
        table = dict(a=conv)
    return Leaf

def rebound():
    class Leaf:
        table = dict(a=conv)
        conv = 1
    return Leaf

def bound():
    class Leaf:
        conv = 1
        table = dict(a=conv)
    return Leaf
""")
    graph = _graph(tmp_path, parsed)
    used = _edges(graph, "references", "extends")
    assert {edge for edge in used if edge[0].endswith("Leaf")} == {
        ("make::Leaf", "make::conv"), ("make::Leaf", "make::Base"), ("rebound::Leaf", "conv"),
    }


@pytest.mark.parametrize("source", [
    "def make(Base):\n    class Leaf(Base): pass\n    return Leaf\n",
    "def make(*, Base=None):\n    def inner():\n        class Leaf(Base): pass\n    return inner\n",
    "def make():\n    from far import Base\n    class Leaf(Base): pass\n    return Leaf\n",
])
def test_a_base_the_function_binds_is_not_the_class_of_the_file(tmp_path, source):
    far = _parse(tmp_path, "class Base: pass\n", "far.py")
    parsed = _parse(tmp_path, "class Base: pass\n" + source)
    for bound in parsed.imports:
        bound.resolved_file = "far.py"
    bases = {target for _, target in _edges(_graph(tmp_path, far, parsed), "extends")}
    assert bases == ({"far.py::Base"} if "import" in source else set())


def test_local_classes_do_not_cost_a_base_its_other_implementations(tmp_path):
    base = "class Base:\n    def convert(self): pass\nclass Leaf(Base):\n    def convert(self): pass\n"

    def dispatched(count):
        classes = "".join(
            f"    class L{i}(Base):\n        def convert(self): pass\n" for i in range(count)
        )
        graph = _graph(tmp_path, _parse(tmp_path, base + "def make():\n" + classes))
        return {target for source, target in _edges(graph, "dispatches_to")}

    assert dispatched(2) == {"Leaf::convert", "make::L0::convert", "make::L1::convert"}
    assert dispatched(60) == {"Leaf::convert"}


def test_a_member_of_a_class_is_not_used_by_a_function_s_namesake(tmp_path):
    parsed = _parse(tmp_path, """class make:
    class _Store: pass

def make():
    class _Store: size = 1
    return _Store.size
""")
    user = _parse(tmp_path, "from sample import make\nmake()\n", "user.py")
    user.imports[0].resolved_file = "sample.py"
    assert "_Store" in _unused(_graph(tmp_path, parsed, user))

"""Interface and override dispatch — both directions, end to end.

Forward: a base method gains a ``dispatches_to`` edge to each same-named
method a subtype declares, so a traversal that reaches the base reaches the
code that runs.

Reverse: a call the caller's own class cannot answer is looked for on its
ancestors, for an explicit ``self``/``this`` receiver and for the implicit
receiver of a bare call.

The tests weigh toward the refusals. A walk that links a base to an unrelated
same-named method is worse than one that links nothing.
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

import pytest

from repowise.core.ingestion.dispatch_edges import resolve_override_dispatch
from repowise.core.ingestion.graph import GraphBuilder
from repowise.core.ingestion.models import FileInfo
from repowise.core.ingestion.parser import ASTParser

_PARSER = ASTParser()


def _build(tmp_path: Path, sources: dict[str, str], language: str):
    builder = GraphBuilder(tmp_path)
    for rel, text in sources.items():
        abs_path = tmp_path / rel
        abs_path.parent.mkdir(parents=True, exist_ok=True)
        abs_path.write_text(text, encoding="utf-8")
        info = FileInfo(
            path=rel,
            abs_path=str(abs_path),
            language=language,
            size_bytes=len(text),
            git_hash="",
            last_modified=datetime.now(),
            is_test=False,
            is_config=False,
            is_api_contract=False,
            is_entry_point=False,
        )
        builder.add_file(_PARSER.parse_file(info, text.encode("utf-8")))
    return builder.build()


def _dispatch_pairs(graph) -> set[tuple[str, str]]:
    return {
        (u, v) for u, v, d in graph.edges(data=True) if d.get("edge_type") == "dispatches_to"
    }


def _calls_by_origin(graph, origin: str) -> set[tuple[str, str]]:
    return {
        (u, v)
        for u, v, d in graph.edges(data=True)
        if d.get("edge_type") == "calls" and d.get("resolution_origin") == origin
    }


_PY_HIERARCHY = {
    "base.py": (
        "class Handler:\n"
        "    def handle(self):\n"
        "        return self.finish()\n"
        "    def finish(self):\n"
        "        return 1\n"
    ),
    "impl.py": (
        "from base import Handler\n\n\n"
        "class JsonHandler(Handler):\n"
        "    def handle(self):\n"
        "        return 2\n"
    ),
}


def test_a_subtype_method_answers_for_the_base_it_overrides(tmp_path: Path) -> None:
    graph = _build(tmp_path, _PY_HIERARCHY, "python")
    assert ("base.py::Handler::handle", "impl.py::JsonHandler::handle") in _dispatch_pairs(graph)


def test_a_base_method_no_subtype_declares_gains_nothing(tmp_path: Path) -> None:
    graph = _build(tmp_path, _PY_HIERARCHY, "python")
    assert not [
        pair for pair in _dispatch_pairs(graph) if pair[0].endswith("Handler::finish")
    ]


def test_two_classes_sharing_a_method_name_but_no_heritage_are_not_linked(
    tmp_path: Path,
) -> None:
    graph = _build(
        tmp_path,
        {
            "a.py": "class Alpha:\n    def run(self):\n        return 1\n",
            "b.py": "class Beta:\n    def run(self):\n        return 2\n",
        },
        "python",
    )
    assert not _dispatch_pairs(graph)


def test_a_constructor_is_never_a_dispatch_target(tmp_path: Path) -> None:
    """Calling the base's ``__init__`` runs the base's, never the subtype's."""
    graph = _build(
        tmp_path,
        {
            "base.py": "class Base:\n    def __init__(self):\n        self.x = 1\n",
            "impl.py": (
                "from base import Base\n\n\n"
                "class Child(Base):\n"
                "    def __init__(self):\n"
                "        self.x = 2\n"
            ),
        },
        "python",
    )
    assert not _dispatch_pairs(graph)


def test_a_grandchild_answers_for_the_root_it_never_names(tmp_path: Path) -> None:
    graph = _build(
        tmp_path,
        {
            "a.py": "class Root:\n    def run(self):\n        return 0\n",
            "b.py": "from a import Root\n\n\nclass Mid(Root):\n    pass\n",
            "c.py": "from b import Mid\n\n\nclass Leaf(Mid):\n    def run(self):\n        return 1\n",
        },
        "python",
    )
    assert ("a.py::Root::run", "c.py::Leaf::run") in _dispatch_pairs(graph)


def test_an_unregistered_language_gains_no_dispatch_edges(tmp_path: Path) -> None:
    graph = _build(tmp_path, _PY_HIERARCHY, "python")
    assert resolve_override_dispatch(graph, languages=frozenset()) == 0


def test_a_base_with_more_implementations_than_the_cap_is_refused_whole(
    tmp_path: Path,
) -> None:
    sources = {"base.py": "class Base:\n    def run(self):\n        return 0\n"}
    for n in range(4):
        sources[f"i{n}.py"] = (
            f"from base import Base\n\n\nclass Impl{n}(Base):\n    def run(self):\n        return {n}\n"
        )
    graph = _build(tmp_path, sources, "python")
    before = len(_dispatch_pairs(graph))
    assert before == 4
    for u, v in list(_dispatch_pairs(graph)):
        graph.remove_edge(u, v)
    assert resolve_override_dispatch(graph, max_implementations=3) == 0


def test_a_private_implementation_overrides_nothing(tmp_path: Path) -> None:
    """Four of six wrong C# edges were a `private` test helper sharing a name
    with a `virtual` base. Private is not dispatched to."""
    graph = _build(
        tmp_path,
        {
            "Base.cs": (
                "namespace App;\n\npublic class Base\n{\n"
                "    public virtual void Run() { }\n}\n"
            ),
            "Child.cs": (
                "namespace App;\n\npublic class Child : Base\n{\n"
                "    private void Run(int times) { }\n}\n"
            ),
        },
        "csharp",
    )
    assert not _dispatch_pairs(graph)


def test_a_private_python_method_is_still_a_dispatch_target(tmp_path: Path) -> None:
    """Python has no enforced private, so the same refusal there would drop
    real overrides."""
    graph = _build(
        tmp_path,
        {
            "base.py": "class Base:\n    def _run(self):\n        return 0\n",
            "impl.py": (
                "from base import Base\n\n\nclass Child(Base):\n    def _run(self):\n        return 1\n"
            ),
        },
        "python",
    )
    assert ("base.py::Base::_run", "impl.py::Child::_run") in _dispatch_pairs(graph)


# --------------------------------------------------------------------------
# Reverse: the call the caller's own class cannot answer
# --------------------------------------------------------------------------


def test_a_self_call_reaches_a_method_the_base_declares(tmp_path: Path) -> None:
    graph = _build(
        tmp_path,
        {
            "base.py": "class Base:\n    def helper(self):\n        return 1\n",
            "impl.py": (
                "from base import Base\n\n\n"
                "class Child(Base):\n"
                "    def run(self):\n"
                "        return self.helper()\n"
            ),
        },
        "python",
    )
    assert ("impl.py::Child::run", "base.py::Base::helper") in _calls_by_origin(
        graph, "type_engine"
    )


def test_two_python_bases_declaring_the_name_resolve_by_the_mro(tmp_path: Path) -> None:
    """Python's MRO names the branch: ``Left`` comes before ``Right``."""
    graph = _build(
        tmp_path,
        {
            "l.py": "class Left:\n    def helper(self):\n        return 1\n",
            "r.py": "class Right:\n    def helper(self):\n        return 2\n",
            "impl.py": (
                "from l import Left\n"
                "from r import Right\n\n\n"
                "class Child(Left, Right):\n"
                "    def run(self):\n"
                "        return self.helper()\n"
            ),
        },
        "python",
    )
    assert _calls_by_origin(graph, "type_engine") == {("impl.py::Child::run", "l.py::Left::helper")}


def test_a_self_call_the_caller_own_class_declares_keeps_its_own_origin(
    tmp_path: Path,
) -> None:
    """The class's own ``helper`` comes before the inherited one."""
    graph = _build(
        tmp_path,
        {
            "base.py": "class Base:\n    def helper(self):\n        return 1\n",
            "impl.py": (
                "from base import Base\n\n\n"
                "class Child(Base):\n"
                "    def helper(self):\n"
                "        return 3\n"
                "    def run(self):\n"
                "        return self.helper()\n"
            ),
        },
        "python",
    )
    assert _calls_by_origin(graph, "type_engine") == {
        ("impl.py::Child::run", "impl.py::Child::helper")
    }


def test_a_recursive_self_call_does_not_fall_through_to_an_ancestor(
    tmp_path: Path,
) -> None:
    """A call to its own symbol is a self edge, and never reaches the base's
    declaration of the same name, which it never runs."""
    graph = _build(
        tmp_path,
        {
            "base.py": "class Base:\n    def run(self):\n        return 0\n",
            "impl.py": (
                "from base import Base\n\n\n"
                "class Child(Base):\n"
                "    def run(self, n):\n"
                "        return self.run(n - 1) if n else 0\n"
            ),
        },
        "python",
    )
    assert _calls_by_origin(graph, "type_engine") == {("impl.py::Child::run", "impl.py::Child::run")}


def test_an_override_up_one_chain_resolves_to_the_nearest_declaration(tmp_path: Path) -> None:
    """Two declarations on one chain are an override, not an ambiguity: the MRO picks."""
    graph = _build(
        tmp_path,
        {
            "base.py": "class Env:\n    def get_paths(self): ...\n",
            "system.py": (
                "from base import Env\n\n\n"
                "class SystemEnv(Env):\n"
                "    def get_paths(self):\n"
                "        return 1\n"
            ),
            "null.py": (
                "from system import SystemEnv\n\n\n"
                "class NullEnv(SystemEnv):\n"
                "    def paths(self):\n"
                "        return self.get_paths()\n"
            ),
        },
        "python",
    )
    assert _calls_by_origin(graph, "type_engine") == {
        ("null.py::NullEnv::paths", "system.py::SystemEnv::get_paths")
    }


def test_a_self_call_reaches_a_method_five_classes_up(tmp_path: Path) -> None:
    source = "class A0:\n    def m(self):\n        return 1\n"
    for i in range(1, 6):
        source += f"class A{i}(A{i - 1}):\n    pass\n"
    source += "class Leaf(A5):\n    def run(self):\n        return self.m()\n"
    graph = _build(tmp_path, {"a.py": source}, "python")
    assert _calls_by_origin(graph, "type_engine") == {("a.py::Leaf::run", "a.py::A0::m")}


def test_a_mixin_type_checking_stub_is_passed_over_for_the_real_method(tmp_path: Path) -> None:
    graph = _build(
        tmp_path,
        {
            "gen.py": (
                "class Generic[S]:\n"
                "    def _filter(self):\n"
                "        return 1\n"
                "class Household[S](Generic[S]):\n"
                "    pass\n"
            ),
            "mix.py": (
                "from typing import TYPE_CHECKING\n\n\n"
                "class Mixin:\n"
                "    if TYPE_CHECKING:\n"
                "        def _filter(self): ...\n"
            ),
            "rec.py": (
                "from mix import Mixin\n"
                "from gen import Household\n\n\n"
                "class Recipes(Mixin, Household[int]):\n"
                "    def page(self):\n"
                "        return self._filter()\n"
            ),
        },
        "python",
    )
    assert _calls_by_origin(graph, "type_engine") == {
        ("rec.py::Recipes::page", "gen.py::Generic::_filter")
    }


def test_a_mixin_method_that_runs_first_in_the_mro_wins(tmp_path: Path) -> None:
    """Without ``TYPE_CHECKING`` the mixin's own method is the one Python calls."""
    graph = _build(
        tmp_path,
        {
            "gen.py": "class Generic:\n    def _filter(self):\n        return 1\n",
            "mix.py": "class Mixin:\n    def _filter(self):\n        return 2\n",
            "rec.py": (
                "from mix import Mixin\n"
                "from gen import Generic\n\n\n"
                "class Recipes(Mixin, Generic):\n"
                "    def page(self):\n"
                "        return self._filter()\n"
            ),
        },
        "python",
    )
    assert _calls_by_origin(graph, "type_engine") == {
        ("rec.py::Recipes::page", "mix.py::Mixin::_filter")
    }


def test_an_external_base_ahead_in_the_mro_leaves_the_call_unbound(tmp_path: Path) -> None:
    """``LibMixin`` may declare the name itself, so the walk stops there."""
    graph = _build(
        tmp_path,
        {
            "base.py": (
                "class Env:\n    def get(self): ...\n"
                "class Mid(Env):\n    def get(self):\n        return 1\n"
            ),
            "leaf.py": (
                "from lib import LibMixin\n"
                "from base import Mid\n\n\n"
                "class Leaf(LibMixin, Mid):\n"
                "    def run(self):\n"
                "        return self.get()\n"
            ),
        },
        "python",
    )
    assert not _calls_by_origin(graph, "type_engine")


def test_cls_in_a_classmethod_reaches_its_own_and_inherited_methods(tmp_path: Path) -> None:
    graph = _build(
        tmp_path,
        {
            "a.py": (
                "class Base:\n"
                "    @classmethod\n"
                "    def build(cls):\n"
                "        return 1\n"
                "class Child(Base):\n"
                "    @classmethod\n"
                "    def make(cls):\n"
                "        return cls.build(), cls.own()\n"
                "    @classmethod\n"
                "    def own(cls):\n"
                "        return 2\n"
                "    def __new__(cls):\n"
                "        return cls.own()\n"
            ),
        },
        "python",
    )
    assert _calls_by_origin(graph, "type_engine") == {
        ("a.py::Child::make", "a.py::Child::own"),
        ("a.py::Child::__new__", "a.py::Child::own"),
        ("a.py::Child::make", "a.py::Base::build"),
    }


def test_cls_that_is_not_the_first_parameter_is_another_class(tmp_path: Path) -> None:
    graph = _build(
        tmp_path,
        {
            "a.py": (
                "class Registry:\n"
                "    def own(self):\n"
                "        return 1\n"
                "    def register(self, cls):\n"
                "        return cls.own()\n"
                "    @staticmethod\n"
                "    def check(cls):\n"
                "        return cls.own()\n"
            ),
        },
        "python",
    )
    assert not _calls_by_origin(graph, "type_engine")


def test_cls_in_a_metaclass_method_is_the_class_it_made(tmp_path: Path) -> None:
    """``Meta.__call__``'s ``cls`` is a class ``Meta`` made, whose lookups end at ``Meta``;
    ``Meta.__new__``'s is ``Meta`` itself."""
    graph = _build(
        tmp_path,
        {
            "a.py": (
                "class Meta(type):\n"
                "    def create(cls):\n"
                "        return 1\n"
                "    def __call__(cls, *a):\n"
                "        return cls.create()\n"
                "    def __new__(cls, name, bases, ns):\n"
                "        return cls.create()\n"
            ),
        },
        "python",
    )
    assert _calls_by_origin(graph, "type_engine") == {
        ("a.py::Meta::__call__", "a.py::Meta::create"),
        ("a.py::Meta::__new__", "a.py::Meta::create"),
    }


def test_a_decorated_type_checking_stub_is_passed_over(tmp_path: Path) -> None:
    graph = _build(
        tmp_path,
        {
            "base.py": "class Base:\n    def size(self):\n        return 1\n",
            "mix.py": (
                "from typing import TYPE_CHECKING\n\n\n"
                "class Mixin:\n"
                "    if TYPE_CHECKING:\n"
                "        # provided by the host class\n\n"
                "        @property\n"
                "        def size(self): ...\n"
            ),
            "impl.py": (
                "from mix import Mixin\n"
                "from base import Base\n\n\n"
                "class Thing(Mixin, Base):\n"
                "    def run(self):\n"
                "        return self.size()\n"
            ),
        },
        "python",
    )
    assert ("impl.py::Thing::run", "base.py::Base::size") in _calls_by_origin(
        graph, "type_engine"
    )


def test_cls_rebound_in_the_body_is_what_it_was_given(tmp_path: Path) -> None:
    """``cls = B`` makes ``cls.own()`` call ``B.own``, not ``A.own``."""
    graph = _build(
        tmp_path,
        {
            "a.py": (
                "class B:\n"
                "    @classmethod\n"
                "    def own(cls):\n"
                "        return 2\n"
                "class A:\n"
                "    @classmethod\n"
                "    def own(cls):\n"
                "        return 1\n"
                "    @classmethod\n"
                "    def run(cls):\n"
                "        cls = B\n"
                "        return cls.own()\n"
            ),
        },
        "python",
    )
    assert _calls_by_origin(graph, "type_engine") == {("a.py::A::run", "a.py::B::own")}


def test_a_lone_type_checking_stub_is_no_target(tmp_path: Path) -> None:
    """The only declaration in reach does not exist at runtime: no edge."""
    graph = _build(
        tmp_path,
        {
            "a.py": (
                "from typing import TYPE_CHECKING\n\n\n"
                "class Stub:\n"
                "    if TYPE_CHECKING:\n"
                "        if True:\n"
                "            def m(self): ...\n"
                "class Leaf(Stub):\n"
                "    def run(self):\n"
                "        return self.m()\n"
            ),
        },
        "python",
    )
    assert not _calls_by_origin(graph, "type_engine")


def test_the_mro_beats_a_near_branch_past_four_hops(tmp_path: Path) -> None:
    source = "class Far:\n    def m(self):\n        return 1\n"
    source += "class A1(Far):\n    pass\n" + "".join(
        f"class A{i}(A{i - 1}):\n    pass\n" for i in range(2, 6)
    )
    source += "class Near:\n    def m(self):\n        return 2\n"
    source += "class Leaf(A5, Near):\n    def run(self):\n        return self.m()\n"
    graph = _build(tmp_path, {"a.py": source}, "python")
    assert _calls_by_origin(graph, "type_engine") == {("a.py::Leaf::run", "a.py::Far::m")}


def test_a_bare_call_reaches_an_inherited_method_in_an_implicit_receiver_language(
    tmp_path: Path,
) -> None:
    # Two hops, so the file declaring helper is not one the caller imports —
    # where it is, the merged-import tier answers first. A decoy declares the
    # same name so the global-unique guess cannot answer either. Those are the
    # conditions under which the real population misses at all.
    graph = _build(
        tmp_path,
        {
            "base/Base.kt": (
                "package app.base\n\nopen class Base {\n    fun helper(): Int = 1\n}\n"
            ),
            "mid/Mid.kt": (
                "package app.mid\n\nimport app.base.Base\n\nopen class Mid : Base()\n"
            ),
            "web/Child.kt": (
                "package app.web\n\n"
                "import app.mid.Mid\n\n"
                "class Child : Mid() {\n"
                "    fun run(): Int = helper()\n"
                "}\n"
            ),
            "other/Decoy.kt": (
                "package app.other\n\nclass Decoy {\n    fun helper(): Int = 9\n}\n"
            ),
        },
        "kotlin",
    )
    assert ("web/Child.kt::Child::run", "base/Base.kt::Base::helper") in _calls_by_origin(
        graph, "type_engine"
    )


_SAME_PACKAGE_INHERITANCE = {
    "java": {
        "p/A.java": "package p;\n\npublic class A {\n    void helper() {}\n}\n",
        "p/B.java": (
            "package p;\n\npublic class B extends A {\n"
            "    Other field;\n"
            "    void f() {\n        helper();\n        this.field.m();\n    }\n}\n"
        ),
        "p/Other.java": "package p;\n\npublic class Other {\n    void m() {}\n}\n",
    },
    "kotlin": {
        "p/A.kt": "package p\n\nopen class A {\n    fun helper() {}\n}\n",
        "p/B.kt": "package p\n\nclass B : A() {\n    fun f() {\n        helper()\n    }\n}\n",
    },
}
_DECOYS = {
    "java": ("p/Decoy.java", "package p;\n\npublic class Decoy {\n    void helper() {}\n}\n"),
    "kotlin": ("p/Decoy.kt", "package p\n\nclass Decoy {\n    fun helper() {}\n}\n"),
}


@pytest.mark.parametrize("language", ["java", "kotlin"])
@pytest.mark.parametrize("decoy", [False, True])
def test_a_same_package_bare_call_reaches_the_ancestor_it_inherits_from(
    tmp_path: Path, language: str, decoy: bool
) -> None:
    """The same-package tier offers no sibling's member, so the ancestor walk
    answers, ahead of the global-unique guess and with or without a decoy
    declaring the same name. Java's ``this.field.m()`` keeps its receiver, so
    it never reaches this tier as a bare ``m()``."""
    sources = dict(_SAME_PACKAGE_INHERITANCE[language])
    if decoy:
        sources.update([_DECOYS[language]])
    graph = _build(tmp_path, sources, language)
    ext, origin = ("java", "enclosing_inherited") if language == "java" else ("kt", "type_engine")
    assert _calls_by_origin(graph, origin) == {(f"p/B.{ext}::B::f", f"p/A.{ext}::A::helper")}


def test_a_python_bare_call_is_not_read_as_an_implicit_receiver(tmp_path: Path) -> None:
    """Python spells the receiver, so a bare ``helper()`` is a free function
    and binding it to the class hierarchy would be wrong."""
    graph = _build(
        tmp_path,
        {
            "base.py": "class Base:\n    def helper(self):\n        return 1\n",
            "impl.py": (
                "from base import Base\n\n\n"
                "class Child(Base):\n"
                "    def run(self):\n"
                "        return helper()\n"
            ),
        },
        "python",
    )
    assert not _calls_by_origin(graph, "enclosing_inherited")


def test_a_csharp_bare_call_reaches_an_inherited_method(tmp_path: Path) -> None:
    """C# resolves a bare call by neither package nor imported name, so an
    inherited member is only reachable through the ancestor walk. A decoy
    declares the name too, so a global-name guess cannot answer instead."""
    graph = _build(
        tmp_path,
        {
            "Base.cs": (
                "namespace App.Bases;\n\npublic class Base\n{\n"
                "    protected int Helper() => 1;\n}\n"
            ),
            "Mid.cs": (
                "using App.Bases;\n\nnamespace App.Mids;\n\n"
                "public class Mid : Base\n{\n}\n"
            ),
            "Child.cs": (
                "using App.Mids;\n\nnamespace App.Web;\n\npublic class Child : Mid\n{\n"
                "    public int Run() => Helper();\n}\n"
            ),
            "Decoy.cs": (
                "namespace App.Other;\n\npublic class Decoy\n{\n"
                "    public int Helper() => 9;\n}\n"
            ),
        },
        "csharp",
    )
    assert ("Child.cs::Child::Run", "Base.cs::Base::Helper") in _calls_by_origin(
        graph, "type_engine"
    )


def test_a_csharp_inherited_overload_call_lands_on_the_member_it_names(tmp_path: Path) -> None:
    """The inherited members of the name are one set, and the call picks the
    one that takes its arguments."""
    graph = _build(
        tmp_path,
        {
            "Steps.cs": (
                "namespace App;\n\npublic class Steps\n{\n"
                "    protected int Given() => 0;\n"
                "    protected int Given(int a) => a;\n"
                "    protected int Given(int a, int b) => a + b;\n}\n"
            ),
            "Test.cs": (
                "namespace App;\n\npublic class Test : Steps\n{\n"
                "    public int Run() => Given(1, 2);\n}\n"
            ),
        },
        "csharp",
    )
    assert _calls_by_origin(graph, "type_engine") == {
        ("Test.cs::Test::Run", "Steps.cs::Steps::Given#2")
    }


# ``super().m()`` walks the caller's MRO past its own class. It used to reach
# the bare-name tiers as ``m()``, which bound it to whichever same-named method
# the file declared last.


def _calls_from(graph, caller: str) -> set[str]:
    return {
        v for u, v, d in graph.edges(data=True) if d.get("edge_type") == "calls" and u == caller
    }


def test_super_call_resolves_to_the_base_not_the_file_last_same_name(tmp_path: Path) -> None:
    graph = _build(
        tmp_path,
        {
            "base.py": "class Base:\n    def __init__(self, m):\n        self.m = m\n",
            "impl.py": (
                "from base import Base\n\n\n"
                "class Child(Base):\n"
                "    def __init__(self, m):\n"
                "        super().__init__(m)\n\n\n"
                "class Unrelated:\n"
                "    def __init__(self):\n"
                "        pass\n"
            ),
        },
        "python",
    )
    assert _calls_from(graph, "impl.py::Child::__init__") == {"base.py::Base::__init__"}


def test_super_call_skips_a_base_that_does_not_declare_the_method(tmp_path: Path) -> None:
    graph = _build(
        tmp_path,
        {
            "a.py": (
                "class Root:\n    def run(self):\n        return 0\n\n\n"
                "class Middle(Root):\n    def other(self):\n        return 1\n\n\n"
                "class Leaf(Middle):\n    def run(self):\n        return super().run()\n"
            ),
        },
        "python",
    )
    assert _calls_from(graph, "a.py::Leaf::run") == {"a.py::Root::run"}


def test_super_call_follows_c3_order_through_a_diamond(tmp_path: Path) -> None:
    """C3 puts ``Right`` before the shared ``Top``; a depth-first walk would
    reach ``Top`` through ``Left`` first."""
    graph = _build(
        tmp_path,
        {
            "a.py": (
                "class Top:\n    def m(self):\n        return 0\n\n\n"
                "class Left(Top):\n    pass\n\n\n"
                "class Right(Top):\n    def m(self):\n        return 1\n\n\n"
                "class Bottom(Left, Right):\n    def m(self):\n        return super().m()\n"
            ),
        },
        "python",
    )
    assert _calls_from(graph, "a.py::Bottom::m") == {"a.py::Right::m"}


def test_super_call_takes_the_first_declared_base_that_answers(tmp_path: Path) -> None:
    graph = _build(
        tmp_path,
        {
            "a.py": (
                "class Mixin:\n    def greet(self):\n        return 2\n\n\n"
                "class Base:\n    def greet(self):\n        return 1\n\n\n"
                "class Both(Mixin, Base):\n"
                "    def greet(self):\n        return super(Both, self).greet()\n"
            ),
        },
        "python",
    )
    assert _calls_from(graph, "a.py::Both::greet") == {"a.py::Mixin::greet"}


def test_super_call_on_an_external_base_resolves_to_nothing(tmp_path: Path) -> None:
    graph = _build(
        tmp_path,
        {
            "a.py": (
                "class Failure(Exception):\n"
                "    def __init__(self, message):\n"
                "        super().__init__(message)\n\n\n"
                "class Unrelated:\n    def __init__(self):\n        pass\n"
            ),
        },
        "python",
    )
    assert _calls_from(graph, "a.py::Failure::__init__") == set()


def test_super_call_stops_at_an_external_base_ahead_of_a_repo_one(tmp_path: Path) -> None:
    """``dict`` comes first in the MRO and declares ``get`` itself."""
    graph = _build(
        tmp_path,
        {
            "a.py": (
                "class Store:\n    def get(self, key):\n        return None\n\n\n"
                "class Cache(dict, Store):\n"
                "    def get(self, key):\n        return super().get(key)\n"
            ),
        },
        "python",
    )
    assert _calls_from(graph, "a.py::Cache::get") == set()


def test_super_call_in_a_class_without_bases_resolves_to_nothing(tmp_path: Path) -> None:
    graph = _build(
        tmp_path,
        {
            "a.py": (
                "class Plain:\n    def __init__(self):\n        super().__init__()\n\n\n"
                "class Other:\n    def __init__(self):\n        pass\n"
            ),
        },
        "python",
    )
    assert _calls_from(graph, "a.py::Plain::__init__") == set()


def test_only_an_overridable_csharp_member_dispatches(tmp_path: Path) -> None:
    source = (
        "namespace P;\npublic interface IJob {\n"
        "    void Go();\n    static abstract void Make();\n"
        "    static void Shared() { }\n    sealed void Fixed() { }\n}\n"
        "public class Quick : IJob {\n"
        "    public void Go() { }\n    public static void Make() { }\n"
        "    public static void Shared() { }\n    public void Fixed() { }\n}\n"
        # The interface runs ``Quick``'s, which the namesake below it only hides.
        "public class Quicker : Quick {\n    public new void Go() { }\n}\n"
        # Five steps to ``IJob`` through the interfaces, two through ``Quick``.
        "public interface I1 : IJob { }\npublic interface I2 : I1 { }\n"
        "public interface I3 : I2 { }\npublic interface INamed : I3 { }\n"
        "public class Named : Quick, INamed {\n    public new void Go() { }\n}\n"
        "public class Slow : IJob {\n    public virtual void Go() { }\n}\n"
        "public class Slower : Slow {\n    public override void Go() { }\n}\n"
        "public abstract class Job {\n"
        "    public void Plain() { }\n    public static void Shared() { }\n"
        "    public virtual void Open() { }\n    public abstract void Must();\n}\n"
        "public class Print : Job {\n"
        "    public void Plain() { }\n    public static void Shared() { }\n"
        "    public override void Open() { }\n    public sealed override void Must() { }\n}\n"
        "public class Fast : Print {\n"
        "    public override void Open() { }\n    public new void Must() { }\n}\n"
    )
    pairs = _dispatch_pairs(_build(tmp_path, {"J.cs": source}, "csharp"))
    assert {(a.partition("::")[2], b.partition("::")[2]) for a, b in pairs} == {
        ("IJob::Go", "Quick::Go"),
        ("IJob::Go", "Named::Go"),
        ("IJob::Go", "Slow::Go"),
        ("IJob::Go", "Slower::Go"),
        ("Slow::Go", "Slower::Go"),
        ("IJob::Make", "Quick::Make"),
        ("Job::Open", "Print::Open"),
        ("Job::Open", "Fast::Open"),
        ("Print::Open", "Fast::Open"),
        ("Job::Must", "Print::Must"),
    }


def test_a_final_or_static_java_method_does_not_dispatch(tmp_path: Path) -> None:
    source = (
        "package p;\nabstract class Job {\n"
        "    final void done() { }\n    static void shared() { }\n    void open() { }\n}\n"
        "class Print extends Job {\n"
        "    void done() { }\n    static void shared() { }\n    @Override void open() { }\n}\n"
    )
    pairs = _dispatch_pairs(_build(tmp_path, {"p/Job.java": source}, "java"))
    assert pairs == {("p/Job.java::Job::open", "p/Job.java::Print::open")}

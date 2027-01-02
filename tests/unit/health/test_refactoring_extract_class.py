"""Tests for the Extract Class refactoring detector and its LCOM4 data unlock.

Two layers:
- the walker now returns the LCOM4 connected components behind the ``lcom4``
  integer (``ClassComplexity.components``);
- the ``ExtractClassDetector`` turns a multi-component class into a structured
  ``RefactoringSuggestion`` with the concrete split groups.

Fixtures are small real-Python classes with a known split so the expected
groups are unambiguous and the assertions are deterministic.
"""

from __future__ import annotations

import pytest

from repowise.core.analysis.health.complexity import ClassComplexity, FunctionComplexity
from repowise.core.analysis.health.complexity.walker import walk_file
from repowise.core.analysis.health.gain import removal_gain
from repowise.core.analysis.health.refactoring import (
    RefactoringContext,
    detect_refactorings,
    extract_class,
    registered_detectors,
)
from repowise.core.analysis.health.refactoring.extract_class import ExtractClassDetector


@pytest.fixture(autouse=True)
def _no_size_bar(monkeypatch, request):
    """The fixtures here are small classes that test the split's shape; the
    size bar a real class must clear has its own tests (named ``*size_bar*``)."""
    if "size_bar" not in request.node.name:
        monkeypatch.setattr(extract_class, "_MIN_CLASS_NLOC", 0)
        monkeypatch.setattr(extract_class, "_MIN_MOVED_NLOC", 0)

# A class with two disjoint, stateful responsibilities: a "parse" cluster over
# fields ``a``/``a2`` and a "render" cluster over fields ``b``/``b2``. No
# constructor links them, so LCOM4 sees two field-bearing components — a real
# Extract Class shape (high field density).
_TWO_JOB_CLASS = b"""
class TwoJobs:
    def parse_a(self):
        return self.a + self.a2
    def parse_a2(self):
        return self.parse_a() + self.a
    def parse_a3(self):
        return self.a2 + self.parse_a2()
    def render_b(self):
        return self.b + self.b2
    def render_b2(self):
        return self.render_b() * self.b
    def render_b3(self):
        return self.b2 + self.render_b2()
"""

# A cohesive class: every method touches the shared field, so LCOM4 == 1.
_COHESIVE_CLASS = b"""
class Cohesive:
    def a(self):
        return self.shared
    def b(self):
        return self.shared + self.a()
    def c(self):
        return self.shared + self.b()
    def d(self):
        return self.shared + self.c()
    def e(self):
        return self.shared + self.d()
"""


def _walk(src: bytes) -> ClassComplexity:
    fc = walk_file("example.py", "python", src)
    assert fc.classes, "fixture produced no class"
    return fc.classes[0]


class _Finding:
    """Minimal HealthFindingData-like stand-in for a cohesion finding."""

    def __init__(self, name: str, impact: float, biomarker: str = "low_cohesion"):
        self.biomarker_type = biomarker
        self.function_name = name
        self.health_impact = impact
        self.details = {"class_name": name}


def _ctx(cls: ClassComplexity, findings: list | None = None, dependents: int = 0):
    return RefactoringContext(
        file_path="example.py",
        language="python",
        nloc=cls.total_nloc,
        classes=[cls],
        findings=findings or [],
        dependents_count=dependents,
    )


# ---- data unlock: LCOM4 components ---------------------------------------


def test_lcom4_returns_components_for_split_class():
    cls = _walk(_TWO_JOB_CLASS)
    assert cls.lcom4 == 2
    assert len(cls.components) == 2
    # Each component carries its methods + the field(s) it touches.
    groups = {tuple(g.methods): g.fields for g in cls.components}
    assert ["parse_a", "parse_a2", "parse_a3"] in [list(k) for k in groups]
    assert ["render_b", "render_b2", "render_b3"] in [list(k) for k in groups]
    for g in cls.components:
        assert g.fields  # each cluster touches at least one field
        assert g.calls == ()  # sibling calls are edges, not outside calls


def test_cohesive_class_has_single_or_no_component():
    cls = _walk(_COHESIVE_CLASS)
    assert cls.lcom4 == 1
    # lcom4 == 1 means no real split to expose.
    assert len(cls.components) <= 1


def test_components_are_deterministic_and_source_ordered():
    a = _walk(_TWO_JOB_CLASS)
    b = _walk(_TWO_JOB_CLASS)
    sig_a = [(tuple(g.methods), tuple(g.fields)) for g in a.components]
    sig_b = [(tuple(g.methods), tuple(g.fields)) for g in b.components]
    assert sig_a == sig_b
    # Groups read top-to-bottom: the parse cluster (earlier lines) first.
    assert a.components[0].methods[0] == "parse_a"


# ---- detector ------------------------------------------------------------


def test_detector_registered():
    assert "extract_class" in [d.name for d in registered_detectors()]


def test_detector_emits_split_for_god_class():
    cls = _walk(_TWO_JOB_CLASS)
    findings = [_Finding("TwoJobs", 2.4)]
    sugs = detect_refactorings(_ctx(cls, findings, dependents=5))
    assert len(sugs) == 1
    s = sugs[0]
    assert s.refactoring_type == "extract_class"
    assert s.target_symbol == "TwoJobs"
    # The split answers the whole low_cohesion finding, which is advisory: the
    # plan is listed and frees no points.
    assert s.impact_delta == removal_gain(findings, [(findings[0], 1.0)]) == 0.0
    assert s.evidence["recovered_share"] == 1.0
    assert s.source_biomarker == "low_cohesion"
    assert s.blast_radius == {"dependents_count": 5}
    assert s.evidence["lcom4"] == 2
    assert s.evidence["method_count"] == 6
    assert s.evidence["wmc"] == sum(m.ccn for m in cls.methods)
    # The first of two equal groups stays as the class; the other moves.
    assert [g["methods"] for g in s.plan["groups"]] == [["render_b", "render_b2", "render_b3"]]
    assert s.plan["stays"] == ["parse_a", "parse_a2", "parse_a3"]


def test_detector_silent_on_cohesive_class():
    cls = _walk(_COHESIVE_CLASS)
    assert detect_refactorings(_ctx(cls)) == []


def test_detector_silent_below_min_methods():
    # lcom4 >= 2 but only 4 methods — below the cohesion threshold, no suggestion.
    methods = [
        FunctionComplexity(
            name=f"m{i}", start_line=i, end_line=i, ccn=1, max_nesting=0, cognitive=0, nloc=2
        )
        for i in range(4)
    ]
    cls = ClassComplexity(
        name="Small",
        start_line=1,
        end_line=20,
        method_count=4,
        total_nloc=20,
        methods=methods,
        lcom4=2,
    )
    assert detect_refactorings(_ctx(cls)) == []


def test_detector_without_finding_still_emits_with_zero_impact():
    cls = _walk(_TWO_JOB_CLASS)
    sugs = detect_refactorings(_ctx(cls, findings=[]))
    assert len(sugs) == 1
    assert sugs[0].impact_delta == 0.0


def test_no_module_label_is_read():
    """What an index keeps of the graph for this plan holds none (``graph_reads``)."""

    class Unread(dict):
        def _read(self, *_args):
            raise AssertionError("a label was read")

        get = __getitem__ = __iter__ = __contains__ = __len__ = items = values = _read

    ctx = _ctx(_walk(_TWO_JOB_CLASS))
    plans = ExtractClassDetector().detect(ctx)
    ctx.community_label_map = Unread()
    assert ExtractClassDetector().detect(ctx) == plans != []


def test_detector_output_is_stable_ordered():
    # Two splittable classes; output sorts by recovered impact desc, then name.
    src = (
        _TWO_JOB_CLASS
        + b"""
class OtherJobs:
    def load_x(self):
        return self.x + self.x2
    def load_x2(self):
        return self.load_x() + self.x
    def load_x3(self):
        return self.x2 + self.load_x2()
    def save_y(self):
        return self.y + self.y2
    def save_y2(self):
        return self.save_y() * self.y
    def save_y3(self):
        return self.y2 + self.save_y2()
"""
    )
    fc = walk_file("multi.py", "python", src)
    findings = [_Finding("TwoJobs", 1.0), _Finding("OtherJobs", 3.0)]
    ctx = RefactoringContext(
        file_path="multi.py",
        language="python",
        nloc=100,
        classes=fc.classes,
        findings=findings,
    )
    sugs = detect_refactorings(ctx)
    assert [s.target_symbol for s in sugs] == ["OtherJobs", "TwoJobs"]


def test_disabled_detector_yields_nothing():
    cls = _walk(_TWO_JOB_CLASS)
    sugs = detect_refactorings(_ctx(cls, [_Finding("TwoJobs", 2.0)]), disabled=["extract_class"])
    assert sugs == []


def test_detector_is_deterministic():
    cls = _walk(_TWO_JOB_CLASS)
    findings = [_Finding("TwoJobs", 2.4)]
    a = detect_refactorings(_ctx(cls, findings))
    b = detect_refactorings(_ctx(cls, findings))
    assert [(s.target_symbol, s.plan) for s in a] == [(s.target_symbol, s.plan) for s in b]


def test_confidence_high_for_strong_god_class():
    cls = _walk(_TWO_JOB_CLASS)
    # Bump method_count to cross the high-confidence threshold.
    cls.method_count = 16
    det = ExtractClassDetector()
    assert det._confidence(cls) == "high"


# ---- what is not a class to extract ----------------------------------------


def _suggest(path: str, language: str, src: str) -> list[str]:
    fc = walk_file(path, language, src.encode())
    ctx = RefactoringContext(file_path=path, language=language, nloc=0, classes=fc.classes)
    return [s.target_symbol for s in ExtractClassDetector().detect(ctx)]


def test_one_field_counters_and_accessors_are_not_split():
    # Three independent counters, each with its own accessors: a data holder.
    src = """
class Minter {
    private a = 0
    private b = 0
    private c = 0
    nextA() { return ++this.a }
    peekA() { return this.a }
    nextB() { return ++this.b }
    peekB() { return this.b }
    nextC() { return ++this.c }
    peekC() { return this.c }
}
"""
    assert _suggest("minter.ts", "typescript", src) == []


def test_core_with_one_method_offshoots_is_not_split():
    src = """
class Core:
    def a(self):
        return self.x + self.y
    def b(self):
        return self.a() + self.x
    def c(self):
        return self.y + self.b()
    def d(self):
        return self.p + self.q
    def e(self):
        return self.r + self.s
"""
    assert _suggest("core.py", "python", src) == []


def test_members_only_called_are_methods_not_state():
    # ``this.base*()`` come from the base class: calling them is no state, so
    # the class has no second stateful cluster to extract.
    src = """
class Adapter extends Base {
    private opts = {}
    read() { return this.baseParse(this.opts) && this.baseMode() }
    write() { return this.baseParse(this.opts) }
    stop() { return this.baseStop() && this.baseKill() }
    kill() { return this.baseKill() && this.baseStop() }
    list() { return this.baseStop() }
}
"""
    fc = walk_file("adapter.ts", "typescript", src.encode())
    assert {f for g in fc.classes[0].components for f in g.fields} == {"opts"}
    # Still a use of the class: move_method must not read the method as free.
    assert {c for g in fc.classes[0].components for c in g.calls} == {
        "baseKill", "baseMode", "baseParse", "baseStop"
    }
    assert _suggest("adapter.ts", "typescript", src) == []


def test_python_called_only_members_are_not_fields_and_real_clusters_still_split():
    src = """
class Worker(Base):
    def parse(self):
        return self.a + self.a2 + self.log()
    def parse2(self):
        return self.parse() + self.a
    def render(self):
        return self.b + self.b2 + self.log()
    def render2(self):
        return self.render() * self.b
    def reset(self):
        self.b2 = self.log()
"""
    fc = walk_file("worker.py", "python", src.encode())
    cls = fc.classes[0]
    assert {f for g in cls.components for f in g.fields} == {"a", "a2", "b", "b2"}
    # ``log`` is only called: it links the clusters it reaches, it is not state.
    assert all("log" not in g.fields for g in cls.components)


def test_two_clusters_in_a_class_that_extends_another_are_not_split():
    src = """
class Two extends Base {
    p1() { return this.a + this.a2 }
    p2() { return this.p1() + this.a }
    p3() { return this.a2 + this.p2() }
    r1() { return this.b + this.b2 + this.helper() }
    r2() { return this.r1() * this.b }
    r3() { return this.b2 + this.r2() }
}
"""
    # The groups are found, but the class's methods may lean on what ``Base``
    # provides, so neither group is a class of its own.
    assert _suggest("two.ts", "typescript", src) == []
    fc = walk_file("two.ts", "typescript", src.encode())
    assert [sorted(g.fields) for g in fc.classes[0].components] == [["a", "a2"], ["b", "b2"]]


def test_rust_trait_impl_is_not_scored():
    src = """
struct M { a: u8, b: u8, c: u8, d: u8 }

impl Matcher for M {
    fn f1(&self) -> u8 { self.a + self.b }
    fn f2(&self) -> u8 { self.a * self.b }
    fn f3(&self) -> u8 { self.c + self.d }
    fn f4(&self) -> u8 { self.c * self.d }
    fn f5(&self) -> u8 { self.f4() }
}

impl M {
    fn g0(&self) -> u8 { self.a - self.b }
    fn g1(&self) -> u8 { self.a + self.b }
    fn g2(&self) -> u8 { self.a * self.b }
    fn g3(&self) -> u8 { self.c + self.d }
    fn g4(&self) -> u8 { self.c * self.d }
    fn g5(&self) -> u8 { self.g4() }
}
"""
    fc = walk_file("lib.rs", "rust", src.encode())
    trait_impl, inherent = sorted(fc.classes, key=lambda c: c.start_line)
    assert (trait_impl.lcom4, trait_impl.components) == (1, [])
    assert trait_impl.contract_impl and not inherent.contract_impl
    # The inherent impl has the same two stateful clusters, but the trait impl
    # uses those fields too, so no group owns its fields.
    assert inherent.lcom4 == 2
    assert _suggest("lib.rs", "rust", src) == []
    struct, _sep, rest = src.partition("impl Matcher for M")
    alone = struct + "impl M {" + rest.split("impl M {", 1)[1]
    assert _suggest("lib.rs", "rust", alone) == ["M"]


_TWO_JOB_TS = """
class Panel {
    private a = 0
    private a2 = 0
    private b = 0
    private b2 = 0
    parseA() { return this.a + this.a2 }
    parseA2() { return this.parseA() + this.a }
    parseA3() { return this.a2 + this.parseA2() }
    renderB() { return this.b + this.b2 }
    renderB2() { return this.renderB() * this.b }
    renderB3() { return this.b2 + this.renderB2() }
}
"""


def test_a_class_that_extends_another_is_not_split():
    """Its methods may use inherited members the cohesion graph cannot see
    (a web component's ``this.template``, a controller's ``ModelState``)."""
    assert _suggest("panel.ts", "typescript", _TWO_JOB_TS) == ["Panel"]
    extended = _TWO_JOB_TS.replace("class Panel {", "class Panel extends LightningElement {")
    assert _suggest("panel.ts", "typescript", extended) == []


# ---- a group that cannot leave, and the size bar -----------------------------


_TWO_JOB_JAVA = """
class Outer {
    class Panel {
        int a; int a2; int b; int b2;
        int parseA() { return a + a2; }
        int parseA2() { return parseA() + a; }
        int parseA3() { return a2 + parseA2(); }
        int renderB() { return b + b2; }
        int renderB2() { return renderB() * b; }
        int renderB3() { return b2 + renderB2(); }
    }
}
"""


def test_a_class_nested_in_another_is_not_split():
    # An inner class's methods may read the outer class's members.
    fc = walk_file("Outer.java", "java", _TWO_JOB_JAVA.encode())
    panel = next(c for c in fc.classes if c.name == "Panel")
    assert panel.nested and panel.lcom4 == 2
    assert _suggest("Outer.java", "java", _TWO_JOB_JAVA) == []
    top = "class Panel {" + _TWO_JOB_JAVA.split("class Panel {", 1)[1].rsplit("}", 1)[0]
    assert _suggest("Panel.java", "java", top) == ["Panel"]


def test_a_group_with_a_bound_method_stays():
    top = "class Panel {" + _TWO_JOB_JAVA.split("class Panel {", 1)[1].rsplit("}", 1)[0]
    for bound in ("synchronized int renderB2()", "@GET int renderB2()", "@Override int renderB2()"):
        src = top.replace("int renderB2()", bound)
        fc = walk_file("Panel.java", "java", src.encode())
        assert "renderB2" in fc.classes[0].pinned_methods
        assert _suggest("Panel.java", "java", src) == []
    # An annotation that only describes the method does not bind it.
    src = top.replace("int renderB2()", "@Deprecated int renderB2()")
    assert _suggest("Panel.java", "java", src) == ["Panel"]


@pytest.mark.parametrize(
    ("language", "path", "source", "pinned"),
    [
        ("csharp", "A.cs", "class A { int x; [HttpGet] public int G(){return x;} [Obsolete] public void H(){x++;} public virtual void V(){x++;} public void P(){x++;} }", {"G", "V"}),
        ("typescript", "a.ts", "class A { x = 1; @Get() g() { return this.x } h() { return this.x } }", {"g"}),
        ("python", "a.py", "class A:\n    @property\n    def p(self): return self.x\n    @app.route('/')\n    def r(self): return self.x\n", {"r"}),
        # The contract every subclass overrides, like Java's ``abstract``.
        ("python", "a.py", "class A(ABC):\n    @abstractmethod\n    def run(self): return self.x\n    @staticmethod\n    def s(): return 1\n", {"run"}),
    ],
)
def test_bound_methods_are_read_per_language(language, path, source, pinned):
    fc = walk_file(path, language, source.encode())
    assert fc.classes[0].pinned_methods == pinned


def test_size_bar_a_small_class_or_a_small_group_is_not_split():
    # Six one-line methods: a reviewer calls the extra class churn.
    assert _suggest("panel.ts", "typescript", _TWO_JOB_TS) == []


def test_size_bar_a_large_class_with_a_large_group_is_split():
    body = "\n".join(f"        int v{i} = a + a2 + {i};" for i in range(12))
    bodyb = body.replace("a + a2", "b + b2")
    methods = "\n".join(
        f"    int {n}() {{\n{(body if n.startswith('p') else bodyb)}\n        return {f};\n    }}"
        for n, f in [("parseA", "a"), ("parseA2", "a2"), ("parseA3", "a"), ("renderB", "b"),
                     ("renderB2", "b2"), ("renderB3", "b")]
    )
    long_body = "\n".join([body] * 3)
    filler = "\n".join(f"    int pad{i}() {{\n{long_body}\n        return a;\n    }}" for i in range(3))
    src = f"class Panel {{\n    int a; int a2; int b; int b2;\n{methods}\n{filler}\n}}\n"
    fc = walk_file("Panel.java", "java", src.encode())
    assert fc.classes[0].total_nloc >= extract_class._MIN_CLASS_NLOC
    [s] = ExtractClassDetector().detect(
        RefactoringContext(file_path="Panel.java", language="java", nloc=0, classes=fc.classes)
    )
    assert [g["methods"] for g in s.plan["groups"]] == [["renderB", "renderB2", "renderB3"]]
    assert "parseA" in s.plan["stays"]


def test_a_class_another_class_extends_is_not_split():
    import networkx as nx

    fc = walk_file("panel.ts", "typescript", _TWO_JOB_TS.encode())
    g = nx.DiGraph()
    g.add_edge("sub.ts::Sub", "panel.ts::Panel", edge_type="extends")
    ctx = RefactoringContext(
        file_path="panel.ts", language="typescript", nloc=0, classes=fc.classes, graph=g
    )
    assert ExtractClassDetector().detect(ctx) == []


def test_a_group_using_a_static_field_or_a_protocol_method_stays():
    py = """
class Store:
    def parse_a(self):
        return self.a + self.a2
    def parse_a2(self):
        return self.parse_a() + self.a
    def parse_a3(self):
        return self.a2 + self.parse_a2()
    def render_b(self):
        return self.b + self.b2
    def render_b2(self):
        return self.render_b() * self.b
    def render_b3(self):
        return self.b2 + self.render_b2()
"""
    assert _suggest("store.py", "python", py) == ["Store"]
    protocol = py.replace("def render_b2(self):", "def __len__(self):").replace(
        "self.render_b2()", "self.__len__()"
    )
    assert "__len__" in walk_file("store.py", "python", protocol.encode()).classes[0].pinned_methods
    assert _suggest("store.py", "python", protocol) == []
    passes_self = py.replace("return self.render_b() * self.b", "return register(self) * self.b")
    assert _suggest("store.py", "python", passes_self) == []

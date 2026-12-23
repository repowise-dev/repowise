"""What the parser stores for the type engine from a C# file."""

from __future__ import annotations

from datetime import datetime

import pytest

from repowise.core.ingestion import parse_cache
from repowise.core.ingestion.models import FileInfo, ParsedFile
from repowise.core.ingestion.parser import ASTParser
from repowise.core.ingestion.type_engine import facts
from repowise.core.ingestion.type_engine.facts import TypeDecl, unpack_bodies, unpack_header


def _parse(text: str, language: str = "csharp", path: str = "A.cs") -> ParsedFile:
    info = FileInfo(
        path=path,
        abs_path=path,
        language=language,
        size_bytes=len(text),
        git_hash="",
        last_modified=datetime.now(),
        is_test=False,
        is_config=False,
        is_api_contract=False,
        is_entry_point=False,
    )
    return ASTParser().parse_file(info, text.encode())


def _types(text: str) -> dict[str, TypeDecl]:
    flow = _parse(text).flow
    assert flow is not None
    return {t.name: t for t in unpack_header(flow).types}


FORMS = """
namespace Acme;
public class Shop(ILog log) : Base(log.Open()) {
  private readonly Store _s = new Store();
  public Shop() : this(Log.Default()) { _s.Load(); }
  int Total => _s.Sum(1);
  int Size { get { return _s.Count(); } set => _s.Resize(value); }
  void Run(object o) {
    var a = o?.Find<int>(1)?.Next();
    foreach (var (k, v) in Pairs()) { k.Go(); }
    Func<int, int> f = x => Twice(x);
    if (o is Order { Line: Line l }) l.Print();
    var n = o switch { Order p => p.Total(), _ => new Order { Id = Next() }.Total() };
    void Local() { Deep(); }
    var q = from i in Items() where i.Ok() select i.Name();
    string s = $"{o.Show()}";
    using (var d = Open()) { d.Read(); }
    try { Risky(); } catch (Oops e) { e.Log(); }
  }
}
"""


def test_every_call_the_parser_records_has_a_site() -> None:
    parsed = _parse(FORMS)
    assert parsed.flow is not None
    sites = {start for body in unpack_bodies(parsed.flow) or () for start, _ in body.sites}
    missing = [c.target_name for c in parsed.calls if c.start_byte not in sites]
    assert len(parsed.calls) > 20
    assert missing == []


def test_declarations_carry_their_symbols() -> None:
    parsed = _parse(
        "class A { int x, y; void F() {} void F(int i) {} class B { B() {} } enum E { One } }"
    )
    assert parsed.flow is not None
    known = {s.id for s in parsed.symbols}
    named = [d for t in unpack_header(parsed.flow).types for d in (t, *t.members)]
    assert {d.symbol_id for d in named} == known


def test_a_type_stays_as_written() -> None:
    box = _types("namespace N { class Box<in T> : IBox<T?>, M.Base where T : IItem { T[] all; } }")[
        "Box"
    ]
    item = ("n", "T", (), None)
    assert (box.space, box.tparams, box.variance) == ("N", ("T",), ("in",))
    assert box.bases == (
        ("n", "IBox", (("opt", item),), None),
        ("n", "Base", (), ("n", "M", (), None)),
    )
    assert box.bounds[0][:2] == ("T", ("n", "IItem", (), None))
    assert box.members[0].ret == ("arr", item)


def test_a_form_that_is_not_read_differs_from_nothing_written() -> None:
    held = _types("class A { int* at; void F(int* p) {} }")["A"].members
    assert held[0].ret == facts.UNREAD
    assert held[1].params[0].type == facts.UNREAD


def test_an_explicit_implementation_is_not_found_by_its_bare_name() -> None:
    names = [
        m.name for m in _types("class A : IRun { void IRun.Go() {} void Go() {} }")["A"].members
    ]
    assert names == ["IRun.Go", "Go"]


def test_a_nested_type_names_its_outer_one() -> None:
    flow = _parse("namespace A.B { class O { class I { } } class P { } }").flow
    assert flow is not None
    assert [(t.name, t.space, t.outer) for t in unpack_header(flow).types] == [
        ("O", "A.B", None),
        ("I", "A.B", 0),
        ("P", "A.B", None),
    ]


def test_moving_a_body_changes_its_sites_alone() -> None:
    before, after = _parse(FORMS).flow, _parse("\n\n// moved\n" + FORMS).flow
    assert before is not None and after is not None
    old, new = unpack_bodies(before) or (), unpack_bodies(after) or ()
    assert [facts.digest(b.root) for b in old] == [facts.digest(b.root) for b in new]
    assert old[0].sites != new[0].sites


def test_a_body_too_large_is_left_out_alone(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(facts, "MAX_BODY_BYTES", 400)
    long = " ".join(f"Go({n});" for n in range(100))
    flow = _parse(f"class Shop {{ void Go(int n) {{ Go(n); }} void Big() {{ {long} }} }}").flow
    assert flow is not None
    assert [len(body.sites) for body in unpack_bodies(flow)] == [1, 0]
    assert [t.name for t in unpack_header(flow).types] == ["Shop"]


@pytest.mark.parametrize(
    "text", ["class A { int = ; void F( { x. } }", "class { }", "class A { A() : base }"]
)
def test_broken_code_keeps_its_facts(text: str) -> None:
    assert _parse(text).flow is not None


def test_a_language_without_an_engine_stores_nothing() -> None:
    assert _parse("class A:\n    def f(self): g()\n", "python", "a.py").flow is None


@pytest.mark.parametrize("changed", ["csharp_body.py", "facts.py", "limits.py"])
def test_a_changed_lowering_starts_a_new_parse_cache(
    monkeypatch: pytest.MonkeyPatch, changed: str
) -> None:
    def fingerprint() -> str:
        # Sources are read once per process.
        parse_cache.code_digest.cache_clear()
        return parse_cache.parser_fingerprint.__wrapped__()

    before = fingerprint()
    with monkeypatch.context() as patch:
        read = parse_cache.Path.read_bytes
        patch.setattr(
            parse_cache.Path,
            "read_bytes",
            lambda p: read(p) + (b"#" if p.name == changed else b""),
        )
        assert fingerprint() != before
    assert fingerprint() == before

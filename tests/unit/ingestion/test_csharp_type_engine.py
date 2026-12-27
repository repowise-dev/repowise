"""C# calls answered from types: each case writes the calls it asks about as
``/*n*/name(...)`` and says which declaration each one runs."""

from __future__ import annotations

import random
import re
from datetime import datetime
from typing import Any

import pytest

from repowise.core.ingestion.call_resolver import CallResolver
from repowise.core.ingestion.models import FileInfo, ParsedFile
from repowise.core.ingestion.open_calls import OpenCallLog
from repowise.core.ingestion.parser import ASTParser
from repowise.core.ingestion.type_engine import evaluate
from repowise.core.ingestion.type_engine.engine import TypeEngine
from repowise.core.ingestion.type_engine.facts import (
    FlowFacts,
    Header,
    Member,
    Param,
    pack,
    unpack_header,
)
from repowise.core.ingestion.type_engine.index import Index
from repowise.core.ingestion.type_engine.reads import ReadLog

_MARK = re.compile(r"/\*(\w+)\*/")


def _parse(path: str, text: str) -> ParsedFile:
    info = FileInfo(
        path=path,
        abs_path=path,
        language="csharp",
        size_bytes=len(text),
        git_hash="",
        last_modified=datetime.now(),
        is_test=False,
        is_config=False,
        is_api_contract=False,
        is_entry_point=False,
    )
    return ASTParser().parse_file(info, text.encode())


def _edges(resolver: CallResolver, parsed: dict[str, ParsedFile]) -> set[tuple[str, str, str, int]]:
    return {
        (path, e.caller_id, e.callee_id, e.line)
        for path, file in parsed.items()
        for e in resolver.resolve_file(path, file.calls)
    }


def _asked(files: dict[str, str]) -> dict[str, list[str]]:
    """What each marked call runs: declarations as ``Type.Member@line``."""
    parsed = {path: _parse(path, text) for path, text in files.items()}
    resolver = CallResolver(parsed, {path: set() for path in parsed})
    lines = {s.id: s.start_line for file in parsed.values() for s in file.symbols}
    found: dict[str, list[str]] = {}
    for path, text in files.items():
        engine = resolver._engine_for(path)
        for mark in _MARK.finditer(text):
            answer = engine.answers(path)[len(text[: mark.end()].encode())]
            found[mark[1]] = [
                f"{s.partition('::')[2].partition('#')[0].replace('::', '.')}@{lines[s]}"
                for s in answer.symbols
            ] or [f"?{answer.unknown}" if answer.unknown else "outside"]
    return found


def _one(text: str) -> dict[str, list[str]]:
    return _asked({"A.cs": text})


def test_every_form_of_a_receiver_is_typed() -> None:
    found = _one("""using System; using System.Linq; using System.Collections.Generic;
using System.Threading.Tasks;
namespace Acme;
public class Order {
  public Line First;
  public List<Line> Lines { get; }
  public void Print() {}
  public Order Next() => this;
  public static Order Make() => null;
}
public class Line {
  public void Show() {}
  public void Show(int n) {}
  public void Show(string s) {}
  public int Size() => 1;
}
public static class Ext {
  public static void Go(this Order o) {}
  public static T Id<T>(this T t) => t;
}
public class Shop {
  private readonly Order _o = Order./*init*/Make();
  Task<Order> LoadAsync() => null;
  async Task Run(object x, Dictionary<string, Order> map) {
    _o./*field*/Print();
    _o.Lines[0]./*indexed*/Show(1);
    _o.Lines.Select(l => l).First()./*queried*/Show("a");
    var y = await /*own*/LoadAsync();
    y./*awaited*/Next()./*extension*/Go();
    if (x is Order { First: Line q }) q./*pattern*/Size();
    foreach (var (k, v) in map) { v./*deconstructed*/Print(); }
    y./*inferred*/Id()./*through*/Print();
    new List<Order>().Where(o => o./*lambda*/Next() != null).ToList()
      .ForEach(o => o./*action*/Print());
    var z = from o in map.Values from l in o.Lines select l;
    z.First()./*query*/Size();
    map.TryGetValue("a", out var w); w./*out*/Print();
    var c = x as Order ?? new /*made*/Order(); c./*either*/Print();
    System.Console./*library*/WriteLine("a");
    Func<Order, Line> f = o => o.First; f(y)./*invoked*/Size();
    (y.First, 1).Item1./*tuple*/Size();
    var n = y?.First; n?./*conditional*/Size();
  }
}""")
    assert found == {
        "init": ["Order.Make@9"],
        "field": ["Order.Print@7"],
        "indexed": ["Line.Show@13"],
        "queried": ["Line.Show@14"],
        "own": ["Shop.LoadAsync@23"],
        "awaited": ["Order.Next@8"],
        "extension": ["Ext.Go@18"],
        "pattern": ["Line.Size@15"],
        "deconstructed": ["Order.Print@7"],
        "inferred": ["Ext.Id@19"],
        "through": ["Order.Print@7"],
        "lambda": ["Order.Next@8"],
        "action": ["Order.Print@7"],
        "query": ["Line.Size@15"],
        "out": ["Order.Print@7"],
        "made": ["Order@4"],
        "either": ["Order.Print@7"],
        "library": ["outside"],
        "invoked": ["Line.Size@15"],
        "tuple": ["Line.Size@15"],
        "conditional": ["Line.Size@15"],
    }


def test_overloads_are_chosen_by_the_language_s_rules() -> None:
    found = _one("""using System; using System.Collections.Generic; using System.Threading.Tasks;
namespace Acme;
public class Animal { public static implicit operator Tag(Animal a) => null; }
public class Dog : Animal {}
public class Tag {}
public class Kennel {
  void Take(Animal a) {}
  void Take(object o) {}
  void Tagged(Tag t) {}
  void Tagged(string s) {}
  void Many(params int[] n) {}
  void Many(int a, int b) {}
  void Opt(int a, string b = "") {}
  void Opt(int a) {}
  void Named(int a, string b) {}
  void Named(string b, int a) {}
  void Small(byte b) {}
  void Small(string s) {}
  void Does(Action a) {}
  void Does(Func<Task> a) {}
  void Gen<T>(T t) {}
  void Gen<T>(List<T> t) {}
  void Run() {
    /*derived*/Take(new Dog());
    /*boxed*/Take(1);
    /*converted*/Tagged(new Dog());
    /*exact*/Many(1, 2);
    /*expanded*/Many(1, 2, 3);
    /*short*/Opt(1);
    /*labelled*/Named(b: "", a: 1);
    /*constant*/Small(7);
    /*sync*/Does(() => { });
    /*async*/Does(async () => { await Task.Delay(1); });
    /*narrow*/Gen(new List<int>());
  }
}""")
    assert found == {
        "derived": ["Kennel.Take@7"],
        "boxed": ["Kennel.Take@8"],
        "converted": ["Kennel.Tagged@9"],
        "exact": ["Kennel.Many@12"],
        "expanded": ["Kennel.Many@11"],
        "short": ["Kennel.Opt@14"],
        # Both take these names, in any order: the language refuses it too.
        "labelled": ["?overload"],
        "constant": ["Kennel.Small@17"],
        "sync": ["Kennel.Does@19"],
        "async": ["Kennel.Does@20"],
        "narrow": ["Kennel.Gen@22"],
    }


def test_a_lambda_s_parameters_take_the_types_of_the_delegate_it_is_passed_as() -> None:
    found = _one("""using System;
class Builder { public void Add(int n) {} public Builder Inner() => this; }
delegate void Setup(Builder b, int n);
class Host {
  public Host(Action<Builder> a) {}
  public static void Two(Action<Builder, string> a) {}
  public static void Own(Setup s) {}
  public static T Any<T>(Func<T, T> f) => default;
  public static void Tie(Action<Builder> a) {}
  public static void Tie(Action<string> a) {}
  private string b;
  void Run() {
    new Host(b => b./*made*/Add(1));
    Host.Two((b, s) => { b./*two*/Add(2); Host.Two((c, t) => c./*nested*/Inner()); });
    Own((b, n) => b./*custom*/Add(n));
    Any(b => b./*open*/Add(3));
    Tie(b => b./*tie*/Add(4));
  }
}""")
    assert found == {
        "made": ["Builder.Add@2"],
        "two": ["Builder.Add@2"],
        "nested": ["Builder.Inner@2"],
        "custom": ["Builder.Add@2"],
        "open": ["?receiver"],
        # The bodies are not tried against each overload.
        "tie": ["?receiver"],
    }


@pytest.mark.parametrize(
    "call",
    ["/*1*/F(Lost())", "/*1*/F(Lost.Value)", "/*1*/F(default(Lost))"],
)
def test_an_argument_of_unknown_type_refuses_the_choice(call: str) -> None:
    found = _one(f"""class A {{
  void F(int a) {{}}
  void F(string a) {{}}
  void Run() {{ {call}; }}
}}""")
    assert found == {"1": ["?overload"]}


def test_a_property_of_an_unread_base_is_a_value_like_any_unread_one() -> None:
    found = _one("""using Vendor;
class User : VendorUser { }
class Page : VendorPage {
  void Run(User u) { /*1*/Show(u.Email); }
  void Show(string email) {}
}""")
    assert found == {"1": ["Page.Show@5"]}


def test_a_type_of_two_imported_namespaces_is_not_known() -> None:
    files = {
        "Task.cs": "namespace Acme; public class Task { public void Go() {} }",
        "Use.cs": """using System.Threading.Tasks;
using Acme;
namespace App;
class A { void Run(Task t) { t./*1*/Go(); } }""",
    }
    assert _asked(files)["1"][0].startswith("?")
    # In the enclosing namespace it comes before anything imported.
    files["Use.cs"] = files["Use.cs"].replace("namespace App", "namespace Acme.App")
    assert _asked(files) == {"1": ["Task.Go@1"]}


def test_a_polyfill_in_the_framework_s_own_namespace_is_the_repo_type() -> None:
    files = {
        "Task.cs": "namespace System.Threading.Tasks; public class Task { public void Go() {} }",
        "Use.cs": """using System.Threading.Tasks;
class A { void Run(Task t) { t./*1*/Go(); } }""",
    }
    assert _asked(files) == {"1": ["Task.Go@1"]}


def test_an_alias_stands_for_its_target_with_its_type_arguments() -> None:
    files = {
        "Map.cs": """namespace Acme;
public class Item { public void Go() {} }
public class Box<T> { public T Value; public class Lid { public void Shut() {} } }""",
        "Use.cs": """using ItemBox = Acme.Box<Acme.Item>;
using Lid = Acme.Box<Acme.Item>.Lid;
class A { void Run(ItemBox b, Lid l) { b.Value./*1*/Go(); l./*2*/Shut(); } }""",
    }
    assert _asked(files) == {"1": ["Item.Go@2"], "2": ["Lid.Shut@3"]}


def test_the_parts_of_a_partial_method_are_one() -> None:
    files = {
        "A.cs": "partial class A { partial void Hook(int n); void Run() { /*1*/Hook(1); } }",
        "B.cs": "partial class A {\n  partial void Hook(int n) { }\n}",
    }
    assert _asked(files) == {"1": ["A.Hook@2"]}


def test_a_static_extension_member_is_reached_through_its_type() -> None:
    found = _one("""public class Order {}
public static class Ext {
  extension(Order o) { public void Go() {} }
  extension(Order) { public static Order Make() => null; }
}
class A { void Run(Order o) { o./*1*/Go(); Order./*2*/Make(); } }""")
    assert {mark: hits[0].rpartition("@")[2] for mark, hits in found.items()} == {
        "1": "3",
        "2": "4",
    }


def test_a_candidate_whose_type_parameter_nothing_gives_is_out() -> None:
    found = _one("""using System;
class A {
  void F<T>(Func<T> f) {}
  void F(Action f) {}
  void Run() { /*1*/F(() => throw new Exception()); }
}""")
    assert found == {"1": ["A.F@4"]}


def test_answers_that_need_each_other_are_unknown() -> None:
    """Bases that go round end, and nothing is made up."""
    found = _one("""class A : B { void Run() { /*1*/Lost(); this./*2*/Own(); } void Own() {} }
class B : A { void Other() { /*3*/Own(); } }""")
    assert found["2"] == ["A.Own@1"]
    assert found["1"][0].startswith("?") or found["1"] == ["outside"]
    assert len(found["3"]) == 1


def test_headers_read_together_share_their_parts_and_change_none() -> None:
    text = ("n", "string", (), None)
    first, second = (
        pack(FlowFacts(Header((), (Member("F", "method", params=(Param("p", text, None, d),)),))))
        for d in (("lit", 0), ("lit", False))
    )
    known: dict[Any, Any] = {}
    a, b = unpack_header(first, known), unpack_header(second, known)
    # A held member is a record of its own kind, with the same parts.
    held = [repr(header).replace("_HeldMember(", "Member(") for header in (a, b)]
    assert held == [repr(unpack_header(first)), repr(unpack_header(second))]
    assert a.members[0].params[0].type is b.members[0].params[0].type


def test_a_miss_is_recorded_so_that_adding_the_name_reaches_the_file() -> None:
    files = {
        "A.cs": "class A { void Run(Later x) { x.Go(); } }",
        "B.cs": "class B { void Run() { } }",
    }
    parsed = {path: _parse(path, text) for path, text in files.items()}
    lang = CallResolver(parsed, {path: set() for path in parsed})._engine_for("A.cs").index.lang
    packed = [(path, held.flow) for path, held in parsed.items()]
    engine = TypeEngine(lang, Header(), packed, lambda _: "", reads=ReadLog())
    for path in files:
        engine.answers(path)
    assert engine.reads.reach([("type", "Later")]) == {"A.cs"}


def test_the_order_of_files_and_of_questions_changes_nothing() -> None:
    files = {
        "Base.cs": """namespace Acme;
public class Base<T> { public T Value; public T Get() => Value; public void Put(T t) {} }""",
        "Mid.cs": """namespace Acme;
public class Mid : Base<Leaf> { public Leaf Pick() => Get(); }""",
        "Leaf.cs": """namespace Acme;
public class Leaf : Mid { public void End() { Pick().Get().End(); Put(this); Loop().End(); }
  public Leaf Loop() => Turn(); public Leaf Turn() => Loop(); }""",
        "Ring1.cs": "namespace Acme; public class Ring1 : Ring2 { void A() { Hop(); Skip(); } }",
        "Ring2.cs": """namespace Acme;
public class Ring2 : Ring1 { public void Hop() { Skip(); } public void Skip() {} }""",
        "Ext.cs": """namespace Acme;
public static class Ext { public static T Same<T>(this T t) => t.Same().Same(); }""",
        "Use.cs": """using Acme;
class Use { void Run(Leaf l) { l.Same().Pick().End(); l.Turn().Value.Put(l); } }""",
    }
    parsed = {path: _parse(path, text) for path, text in files.items()}
    expected = _edges(CallResolver(parsed, {path: set() for path in parsed}), parsed)
    assert len(expected) > 12
    shuffled = random.Random(7)
    for _ in range(12):
        built, asked = list(parsed), list(parsed)
        shuffled.shuffle(built)
        shuffled.shuffle(asked)
        resolver = CallResolver({p: parsed[p] for p in built}, {p: set() for p in built})
        assert _edges(resolver, {p: parsed[p] for p in asked}) == expected


def test_what_an_unread_library_call_gives_is_unknown() -> None:
    found = _one("""using Vendor.Data; using Vendor.Logging;
public class Order { public void Reload() {} public void Dispose() {} }
public class Shop {
  Store<Order> _orders; Log<Order> _log;
  public void Go(Order o, Services services) {
    _orders.Add(o)./*added*/Reload();
    var scope = _log.Begin("x"); scope./*scope*/Dispose();
    services.Options<Order>()./*options*/Reload();
  }
}""")
    assert found == {"added": ["?receiver"], "scope": ["?receiver"], "options": ["?receiver"]}


def test_a_type_that_implements_an_interface_twice_is_both() -> None:
    found = _one("""using System.Collections.Generic;
public interface INote<T> {} public class A {} public class B {}
public class Both : INote<A>, INote<B> {}
public static class Ext {
  public static void Second(this INote<B> n) {}
  public static T Any<T>(this INote<T> n) => default;
}
public class Use { void Go(Both b) { b./*second*/Second(); b.Any()./*open*/ToString(); } }""")
    assert found == {"second": ["Ext.Second@5"], "open": ["outside"]}


def test_an_argument_known_in_part_does_not_choose() -> None:
    found = _one("""using System.Collections.Generic;
public class Msg {}
public class Use {
  static void Send(IEnumerable<Msg> a) {} static void Send(object a) {}
  void Go() {
    var y = Vendor.Make();
    /*part*/Send(new[] { y }); /*known*/Send(new[] { new Msg() });
  }
}""")
    assert found == {"part": ["?overload"], "known": ["Use.Send@4"]}


def test_an_extension_for_any_type_loses_to_what_an_unread_type_may_have() -> None:
    files = {
        "A.cs": """using Vendor.Sql;
public interface IOwn {}
public static class Ext {
  public static void Open(this object o) {} public static void Go<T>(this T t) {}
  public static void Own(this IOwn o) {} public static void Mine(this Connection c) {}
}
public class Use {
  void Run(Connection c) { c./*any*/Open(); c./*generic*/Go(); c./*other*/Own(); c./*exact*/Mine(); }
}"""
    }
    assert _asked(files) == {
        "any": ["?member"],
        "generic": ["?member"],
        "other": ["?member"],
        "exact": ["Ext.Mine@5"],
    }
    parsed = {path: _parse(path, text) for path, text in files.items()}
    resolver = CallResolver(parsed, {})
    log = OpenCallLog()
    resolver.resolve_file("A.cs", parsed["A.cs"].calls, undecided=log)
    named = {c.name: [s.rpartition("::")[2].partition("#")[0] for s in c.candidates] for c in log.rows()}
    assert named == {"Open": ["Open"], "Go": ["Go"], "Own": []}
    # The unread type may have a member of the name.
    assert not any(call.closed for call in log.rows())


def test_a_type_of_a_namespace_nobody_imports_loses_to_an_unread_import() -> None:
    client = "namespace Far; public class Client { public static void Run() {} }"
    use = "namespace Near; public class S { void Go() { Client./*n*/Run(); } }"
    assert _asked({"A.cs": client, "B.cs": use}) == {"n": ["Client.Run@1"]}
    assert _asked({"A.cs": client, "B.cs": "using Vendor.Http; " + use}) == {"n": ["?receiver"]}


@pytest.mark.parametrize("deep", [250, 1200])
def test_an_expression_nested_too_deep_costs_its_own_calls_alone(deep: int) -> None:
    text = f"""public class S {{
  string F() => "";
  void Go() {{ /*before*/F(); var s = {" + ".join(['"a"'] * deep)}; /*after*/F(); }}
  void Other() {{ F({"F(" * deep}{")" * deep}); /*other*/F(); }}
}}"""

    def below(frames: int) -> dict[str, list[str]]:
        return below(frames - 1) if frames else _one(text)

    expected = {"before": ["S.F@2"], "after": ["S.F@2"], "other": ["S.F@2"]}
    assert _one(text) == expected
    assert below(600) == expected


@pytest.mark.parametrize("declared", ["", "class Box<T> {}"])
def test_a_deeply_nested_type_is_resolved_once_per_level(
    monkeypatch: pytest.MonkeyPatch, declared: str
) -> None:
    deep, asked = 200, 0
    resolve = Index.resolve

    def counted(self: Index, ref: Any, at: Any) -> Any:
        nonlocal asked
        asked += 1
        # Stops a doubling per level, which would not end.
        assert asked < 50 * deep
        return resolve(self, ref, at)

    monkeypatch.setattr(Index, "resolve", counted)
    nested = "Box<" * deep + "int" + ">" * deep
    text = f"""using Vendor; {declared} public class S {{
  void Go({nested} b) {{ var c = new {nested}(); /*n*/Go(b); }}
}}"""
    assert _one(text) == {"n": ["S.Go@2"]}


def test_a_body_with_too_many_steps_loses_what_comes_after(monkeypatch: pytest.MonkeyPatch) -> None:
    """The comparisons of an overload choice are steps too."""
    monkeypatch.setattr(evaluate, "MAX_STEPS", 60)
    many = " ".join(f"void V(N{n} x) {{}}" for n in range(50))
    types = " ".join(f"class N{n} {{}}" for n in range(50))
    text = f"class A {{ {many} void F() {{}} void Go() {{ /*a*/F(); /*b*/V(Z.Q()); /*c*/F(); }}"
    found = _one(f"{text} void Next() {{ /*d*/F(); }} }} {types}")
    assert found == {"a": ["A.F@1"], "b": ["?limit"], "c": ["?limit"], "d": ["A.F@1"]}


def test_a_function_with_an_unknown_result_does_not_choose() -> None:
    found = _one("""using System; using System.Net.Http; using System.Threading.Tasks; using Vendor;
public class Own { public int Number() => 1; public void Nothing() {} }
public class Rule<T> {
  public void Handle(Func<T, bool> test) {}
  public void Handle(T value) {}
}
public class Use {
  static void Exec(Action a) {}
  static void Exec<T>(Func<T> f) {}
  static void Wait(Func<Task> f) {}
  static void Wait<T>(Func<Task<T>> f) {}
  static void Log(Action a, string s) {}
  static void Log(Func<int> f, object s) {}
  void Go(Client c, Own o) {
    /*lambda*/Exec(() => c.Save()); /*group*/Exec(c.Save); /*awaited*/Exec(async () => await c.Save());
    /*task*/Wait(() => c.SaveAsync()); /*other*/Log(() => c.Save(), "x");
    /*value*/Exec(() => o.Number()); /*void*/Exec(() => o.Nothing());
    /*block*/Exec(() => { c.Save(); }); /*throws*/Exec(() => throw new Exception());
    new Rule<Unread>()./*maybe*/Handle(r => true);
    new Rule<HttpResponseMessage>()./*known*/Handle(r => true);
  }
}""")
    assert found == {
        **{n: ["?overload"] for n in ("lambda", "group", "awaited", "task", "other", "maybe")},
        "value": ["Use.Exec@9"],
        "void": ["Use.Exec@8"],
        "block": ["Use.Exec@8"],
        "throws": ["Use.Exec@8"],
        "known": ["Rule.Handle@4"],
    }


def test_a_lambda_may_go_where_any_function_goes() -> None:
    found = _one("""using System; using Vendor;
public class Own { public int Number() => 1; }
public class Use {
  static void Map(Delegate d) {}
  static void Map(Func<int> f) {}
  static void Run(object o) {}
  static void Run(Action a) {}
  static void Only(string s, Delegate d) {}
  void Go(Client c, Own o) {
    /*open*/Map(() => c.Save()); /*known*/Map(() => o.Number()); /*void*/Run(() => c.Save());
    /*only*/Only("/", () => c.Save());
  }
}""")
    assert found == {
        "open": ["?overload"],
        "known": ["Use.Map@5"],
        "void": ["Use.Run@7"],
        "only": ["Use.Only@8"],
    }


def test_an_argument_of_an_unread_type_does_not_choose_what_it_may_be() -> None:
    found = _one("""using System.Diagnostics;
public class Own {}
public static class Show {
  public static void It(Process p) {} 
  public static void It(object o) {}
  public static void Or(Process p) {}
  public static void Or(Own o) {}
}
public class Use {
  void Go(Vendor.Thing t, Process p) { Show./*maybe*/It(t); Show./*only*/Or(t); Show./*known*/It(p); }
}""")
    assert found == {"maybe": ["?overload"], "only": ["Show.Or@6"], "known": ["Show.It@4"]}


def test_an_extension_loses_to_what_an_unread_base_may_have() -> None:
    found = _one("""using Vendor;
public class Foo : VendorBase {}
public class Sub : Foo {}
public static class Ext {
  public static void Open(this object o) {}
  public static void Mine(this Foo f) {}
  public static void Based(this VendorBase f) {}
  public static void Bound<T>(this T f) where T : Foo {}
}
public class Use {
  void Go(Foo f, Sub s, Foo[] many) {
    f./*any*/Open(); f./*own*/Mine(); f./*base*/Based(); f./*bound*/Bound();
    s./*near*/Mine(); s./*far*/Based(); many./*array*/Open();
  }
  void Typed<T>(T t) where T : VendorBase { t./*typed*/Open(); t./*typedBase*/Based(); }
  void Free<T>(T t) { t./*free*/Open(); }
}""")
    assert found == {
        **{n: ["?member"] for n in ("any", "near", "typed")},
        **{n: ["Ext.Open@5"] for n in ("array", "free")},
        **{n: ["Ext.Based@7"] for n in ("base", "far", "typedBase")},
        "own": ["Ext.Mine@6"],
        "bound": ["Ext.Bound@8"],
    }


def test_an_extension_on_a_library_type_loses_only_to_a_member_the_type_has() -> None:
    """The members the signatures leave out are in the catalog, the inherited ones too."""
    found = _one("""using System; using System.IO; using System.Collections.Generic;
using System.Diagnostics; using Microsoft.Extensions.DependencyInjection;
public static class Ext {
  public static void EnsureCapacity<T>(this ICollection<T> s, int n) {}
  public static void EnsureCapacity<T>(this ICollection<T> s, int n, bool b) {}
  public static void Shuffle<T>(this ICollection<T> s) {}
  public static void Kill(this IDisposable p, bool all) {}
  public static void ReadAtLeast(this IDisposable s, byte[] b, int n) {}
  public static void AddOrders(this object s) {}
  public static void WaitForExit(this object s, string n) {}
  public static string ToString(this object s) => "";
}
public class Use {
  void Go(List<int> l, Process p, MemoryStream m, IServiceCollection s, ServiceProvider v) {
    l./*has*/EnsureCapacity(1); l./*count*/EnsureCapacity(1, true); l./*new*/Shuffle();
    p./*other*/Kill(true); m./*inherited*/ReadAtLeast(null, 1);
    s./*services*/AddOrders(); l./*universal*/ToString();
  }
}""")
    assert found == {
        **{n: ["?member"] for n in ("has", "other", "inherited")},
        "count": ["Ext.EnsureCapacity@5"],
        "new": ["Ext.Shuffle@6"],
        "services": ["Ext.AddOrders@9"],
        "universal": ["outside"],
    }


def test_a_member_of_the_wrong_kind_is_not_the_one_a_type_name_selects() -> None:
    """``User`` in a controller is a property of its base, not the entity."""
    found = _one("""using Microsoft.AspNetCore.Mvc;
public class Address { public void Go() {} }
public class User {
  public string GetId() => "";
  public static User Create() => null;
  public Address Home;
  public static Address Office;
}
public class C : ControllerBase {
  void Go(User u) {
    User./*instance*/GetId(); User./*static*/Create(); u./*value*/GetId();
    User.Home./*through*/Go(); User.Office./*shared*/Go(); u.Home./*own*/Go();
  }
}""")
    assert found == {
        "instance": ["?member"],
        "static": ["User.Create@5"],
        "value": ["User.GetId@4"],
        "through": ["?receiver"],
        "shared": ["Address.Go@2"],
        "own": ["Address.Go@2"],
    }


def test_a_bare_name_an_unread_base_may_have_is_not_an_outer_one() -> None:
    files = {
        "H.cs": "namespace Acme; public static class H { public static void Note() {} }",
        "A.cs": """using Vendor; using static Acme.H;
public class Sink { public void Go() {} }
public class Known {}
public class Outer {
  static void Log() {}
  static Sink Out;
  class Unread : VendorBase { void Go() { /*outer*/Log(); /*import*/Note(); Out./*field*/Go(); } }
  class Read : Known { void Go() { /*read*/Log(); /*readImport*/Note(); Out./*readField*/Go(); } }
  class Own : VendorBase { void Log() {} void Go() { /*own*/Log(); } }
}""",
    }
    assert _asked(files) == {
        **{n: ["?member"] for n in ("outer", "import")},
        "field": ["?receiver"],
        "read": ["Outer.Log@5"],
        "readImport": ["H.Note@1"],
        "readField": ["Sink.Go@2"],
        "own": ["Own.Log@9"],
    }


def _grown(step: str, count: int, first: str = "1") -> str:
    lines = " ".join(f"var x{n + 1} = {step.replace('$', f'x{n}')};" for n in range(count))
    return f"var x0 = {first}; {lines}"


@pytest.mark.parametrize(
    ("step", "count"),
    [
        ("($, $)", 60),
        ("new Pair<int, int>().Twice($)", 60),
        ("Run(() => ($, $))", 60),
        ("new[] { $ }", 700),
        ("($, 1)", 700),
    ],
)
def test_a_type_that_grows_without_end_is_unknown(step: str, count: int) -> None:
    found = _one(f"""using System;
public class Pair<A, B> {{ public Pair<T, T> Twice<T>(T t) => null; }}
public class Use {{
  static T Run<T>(Func<T> f) => default;
  static void Take(object o) {{}}
  void Go() {{ {_grown(step, count)} /*end*/Take(x{count}); }}
}}""")
    assert found == {"end": ["Use.Take@5"]}


def test_bases_that_double_are_unknown() -> None:
    chain = " ".join(f"class C{n}<T> : C{n + 1}<Pair<T, T>> {{}}" for n in range(40))
    found = _one(f"""class Pair<A, B> {{}}
{chain} class C40<T> {{ public void End() {{}} }}
class Use {{ void Go(C0<int> c, C38<int> d) {{ c./*far*/End(); d./*near*/End(); }} }}""")
    assert found == {"far": ["?member"], "near": ["C40.End@2"]}


def test_a_library_type_beside_an_unread_import_needs_its_namespace() -> None:
    show = """using System.Diagnostics; namespace Acme; public static class R {
  public static void Show(Process p) {}
}"""
    use = "using Vendor.Flow; using Acme; class U { void Go(Process p, int n) { p./*n*/Kill(); } }"
    assert _asked({"R.cs": show, "U.cs": use}) == {"n": ["?member"]}
    use = f"using System.Diagnostics; {use}"
    assert _asked({"R.cs": show, "U.cs": use}) == {"n": ["outside"]}


def test_an_unfollowed_build_file_may_import_what_every_sdk_does() -> None:
    own = "using Vendor; class A { public void M() {} }"
    use = "class U { void Go(List<A> l) { l[0]./*index*/M(); l.First()./*first*/M(); } }"
    assert _one(f"{own} {use}") == {"index": ["A.M@1"], "first": ["A.M@1"]}
    # A file that names ``System`` itself has no such import.
    found = _one(f"using System; {own} {use}")
    assert found == {"index": ["?receiver"], "first": ["?receiver"]}


def test_a_library_extension_needs_its_using() -> None:
    own = """using System; using Acme; {}
namespace Acme {{ public class Scope {{}}
public static class Ext {{ public static Scope CreateScope(this IServiceProvider p) => null; }} }}
class U {{ void Go(IServiceProvider p) {{ p./*n*/CreateScope(); }} }}"""
    assert _one(own.format("")) == {"n": ["Ext.CreateScope@3"]}
    both = own.format("using Microsoft.Extensions.DependencyInjection;")
    assert _one(both) == {"n": ["?overload"]}


def test_the_scope_a_provider_gives_is_a_struct() -> None:
    found = _one("""using Microsoft.Extensions.DependencyInjection;
public class Use {
  static void Take<T>(T value) where T : struct {}
  static void Take(object value, int n = 0) {}
  void Go(IServiceScopeFactory f, IServiceScope s) {
    /*struct*/Take(f.CreateAsyncScope()); /*interface*/Take(s);
  }
}""")
    assert found == {"struct": ["Use.Take@3"], "interface": ["Use.Take@4"]}

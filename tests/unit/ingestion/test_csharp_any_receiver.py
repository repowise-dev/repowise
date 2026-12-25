"""A C# call is a call site whatever expression it is written on.

``base.M()``, ``items[i].M()`` or ``(await x).M()`` name no receiver, so the site
carries none and only the type of the object binds it, never the method's name.
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

import pytest

from repowise.core.ingestion.call_resolver import CallResolver
from repowise.core.ingestion.models import FileInfo, ParsedFile
from repowise.core.ingestion.parser import ASTParser
from tests.unit._graph_parity import PatchedRepo, parse_in_process

_LIBRARY = """using System; using System.Collections.Generic; using System.Threading.Tasks;
namespace Acme;
public class Base { public virtual Item Draw() => null; }
public class Item {
  public Item Next;
  public void Show() {}
  public static Item operator +(Item a, Item b) => a;
}
public class Box<T> { public static Item Make() => null; }
public static class Ext {
  public static void Mark(this string s) {}
  public static void Mark(this int n) {}
  public static void Kind(this Type t) {}
  public static void Each(this Item[] items) {}
}
public class Other { public void Hide() {} }
"""

#: The call as written, and the declaration it runs (None: nothing in the repo is proven).
_CALLS = {
    "base": ("base.Draw()", "Base::Draw"),
    "element": ("list[0].Show()", "Item::Show"),
    "element of a member": ("this.all[0].Show()", "Item::Show"),
    "parenthesised": ("(item).Show()", "Item::Show"),
    "cast": ("((Item)any).Show()", "Item::Show"),
    "as": ("(any as Item).Show()", "Item::Show"),
    "await": ("(await task).Show()", "Item::Show"),
    "operator": ("(item + item).Show()", "Item::Show"),
    "not null": ("item!.Show()", "Item::Show"),
    "member of not null": ("item!.Next.Show()", "Item::Show"),
    "conditional member": ("item.Next?.Show()", "Item::Show"),
    "conditional chain": ("item?.Next?.Show()", "Item::Show"),
    "conditional element": ("list?[0].Show()", "Item::Show"),
    "conditional call": ("base.Draw()?.Show()", "Item::Show"),
    "string literal": ('"a".Mark()', "Ext::Mark"),
    "typeof": ("typeof(Item).Kind()", "Ext::Kind"),
    "generic type": ("Box<int>.Make()", "Box::Make"),
    "new array": ("new[] { item }.Each()", "Ext::Each"),
    "member of new": ("new Item().Next.Show()", "Item::Show"),
    "library type": ("string.IsNullOrEmpty(null)", None),
    "unknown object": ("(mystery).Hide()", None),
    "unknown element": ("mystery[0].Hide()", None),
}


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


@pytest.mark.parametrize("form", _CALLS)
def test_a_call_on_any_object_is_a_site_its_type_binds(form: str) -> None:
    call, target = _CALLS[form]
    name = call.rpartition(".")[2].partition("(")[0]
    text = f"""using System; using System.Collections.Generic; using System.Threading.Tasks;
namespace Acme;
public class Caller : Base {{
  List<Item> all;
  async Task Run(object any, Item item, List<Item> list, Task<Item> task) {{
    {call};
  }}
}}
"""
    parsed = {"Library.cs": _parse("Library.cs", _LIBRARY), "Caller.cs": _parse("Caller.cs", text)}
    calls = [c for c in parsed["Caller.cs"].calls if c.target_name == name]
    assert [c.line for c in calls] == [6]
    resolver = CallResolver(parsed, {path: set() for path in parsed})
    edges = resolver.resolve_file("Caller.cs", calls)
    found = {e.callee_id.partition("::")[2].partition("#")[0] for e in edges}
    assert found == ({target} if target else set())


def test_a_call_with_a_named_receiver_stays_one_site() -> None:
    text = """class C {
  void Run(D d) { d.A(); this.B(); d.x.C(); d.A().D(); d?.E(); new D().F(); G(); }
}
"""
    calls = _parse("C.cs", text).calls
    names = [c.target_name for c in calls]
    assert sorted(names) == ["A", "A", "B", "C", "D", "D", "E", "F", "G"]
    assert not any(c.on_unnamed_object for c in calls)


def test_a_patch_that_adds_or_removes_such_a_call_equals_a_full_build(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    parse_in_process(monkeypatch)
    text = """namespace Acme;
public class Caller : Base {
  void Run(Item item) { base.Draw(); item!.Next.Show(); }
}
"""
    files = {"Library.cs": _LIBRARY, "Caller.cs": text}
    repo = PatchedRepo(tmp_path, files)
    for edited in (text.replace("base.Draw(); item!.Next.Show();", ""), text):
        plan, wrong, _ = repo.update({**files, "Caller.cs": edited})
        assert plan is not None
        assert wrong == []
    assert ("Caller.cs::Caller::Run", "Library.cs::Base::Draw") in repo.full[1]

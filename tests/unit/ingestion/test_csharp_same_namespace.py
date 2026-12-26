"""Unit tests for C# same-namespace + global-using implicit reference edges."""

from __future__ import annotations

from pathlib import Path
from typing import ClassVar

import networkx as nx
import pytest

from repowise.core.ingestion import ASTParser, FileTraverser, GraphBuilder
from repowise.core.ingestion.languages.csharp_same_namespace import (
    resolve_csharp_same_namespace_refs,
)


def _graph_for(texts: dict[str, str]) -> nx.DiGraph:
    g = nx.DiGraph()
    for p in texts:
        g.add_node(p, node_type="file")
    return g


class TestSameNamespace:
    def test_sibling_type_reference_produces_edge(self) -> None:
        texts = {
            "src/Core/Order.cs": "namespace Acme.Core;\npublic class Order {}\n",
            "src/Core/OrderService.cs": (
                "namespace Acme.Core;\npublic class OrderService {\n"
                "  private Order _pending;\n}\n"
            ),
        }
        g = _graph_for(texts)
        added = resolve_csharp_same_namespace_refs(g, None, texts, None)
        assert added == 1
        edge = g["src/Core/OrderService.cs"]["src/Core/Order.cs"]
        assert edge["edge_type"] == "imports"
        assert edge["hint_source"] == "same_namespace"
        assert edge["imported_names"] == ["Order"]

    def test_zero_using_enum_file_gets_referenced(self) -> None:
        # Polly regression: declaration-only files (enums) have no usings
        # and same-namespace consumers reference them with none either.
        texts = {
            "src/DelayBackoffType.cs": (
                "namespace Polly;\npublic enum DelayBackoffType { Constant }\n"
            ),
            "src/RetryOptions.cs": (
                "namespace Polly;\npublic class RetryOptions {\n"
                "  public DelayBackoffType BackoffType { get; set; }\n}\n"
            ),
        }
        g = _graph_for(texts)
        added = resolve_csharp_same_namespace_refs(g, None, texts, None)
        assert added == 1
        assert g.has_edge("src/RetryOptions.cs", "src/DelayBackoffType.cs")

    def test_ambiguous_type_produces_no_edge(self) -> None:
        texts = {
            "src/A/Thing.cs": "namespace Acme;\npublic partial class Thing {}\n",
            "src/B/Thing.cs": "namespace Acme;\npublic partial class Thing {}\n",
            "src/User.cs": "namespace Acme;\npublic class User { Thing t; }\n",
        }
        g = _graph_for(texts)
        added = resolve_csharp_same_namespace_refs(g, None, texts, None)
        assert added == 0

    def test_bcl_name_produces_no_edge(self) -> None:
        texts = {
            "src/Task.cs": "namespace Acme;\npublic class Task {}\n",
            "src/Runner.cs": "namespace Acme;\npublic class Runner { Task T; }\n",
        }
        g = _graph_for(texts)
        added = resolve_csharp_same_namespace_refs(g, None, texts, None)
        assert added == 0

    def test_alias_using_shadows(self) -> None:
        texts = {
            "src/Helper.cs": "namespace Acme;\npublic class Helper {}\n",
            "src/Consumer.cs": (
                "using Helper = Other.Place.Helper;\n"
                "namespace Acme;\npublic class Consumer { Helper h; }\n"
            ),
        }
        g = _graph_for(texts)
        added = resolve_csharp_same_namespace_refs(g, None, texts, None)
        assert added == 0

    def test_cross_namespace_name_produces_no_edge(self) -> None:
        texts = {
            "src/Core/Widget.cs": "namespace Acme.Core;\npublic class Widget {}\n",
            "src/Web/Page.cs": "namespace Acme.Web;\npublic class Page { Widget w; }\n",
        }
        g = _graph_for(texts)
        added = resolve_csharp_same_namespace_refs(g, None, texts, None)
        assert added == 0

    def test_existing_edge_wins(self) -> None:
        texts = {
            "src/Order.cs": "namespace Acme;\npublic class Order {}\n",
            "src/Svc.cs": "namespace Acme;\npublic class Svc { Order o; }\n",
        }
        g = _graph_for(texts)
        g.add_edge("src/Svc.cs", "src/Order.cs", edge_type="imports", confidence=1.0)
        added = resolve_csharp_same_namespace_refs(g, None, texts, None)
        assert added == 0
        assert "hint_source" not in g["src/Svc.cs"]["src/Order.cs"]


class TestGlobalUsings:
    def _repo(self, tmp_path: Path, files: dict[str, str]) -> Path:
        for rel, text in files.items():
            full = tmp_path / rel
            full.parent.mkdir(parents=True, exist_ok=True)
            full.write_text(text)
        return tmp_path

    def test_csproj_using_items_link_zero_using_test_file(self, tmp_path: Path) -> None:
        # Polly.Specs regression: the test project declares
        # <Using Include="Polly.Specs.Helpers"/> so spec files carry no
        # per-file usings at all — they must still link to the helpers.
        repo = self._repo(
            tmp_path,
            {
                "test/Specs/Specs.csproj": (
                    "<Project Sdk=\"Microsoft.NET.Sdk\">\n  <ItemGroup>\n"
                    "    <Using Include=\"Acme.Specs.Helpers\" />\n"
                    "  </ItemGroup>\n</Project>\n"
                ),
                "test/Specs/Helpers/Doer.cs": (
                    "namespace Acme.Specs.Helpers;\npublic class Doer {}\n"
                ),
                "test/Specs/RetrySpecs.cs": (
                    "namespace Acme.Specs;\npublic class RetrySpecs {\n"
                    "  public void Runs() { var d = new Doer(); }\n}\n"
                ),
            },
        )
        traverser = FileTraverser(repo)
        parser = ASTParser()
        builder = GraphBuilder(repo_path=repo)
        for fi in traverser.traverse():
            builder.add_file(parser.parse_file(fi, Path(fi.abs_path).read_bytes()))
        g = builder.build()
        edge = g.get_edge_data("test/Specs/RetrySpecs.cs", "test/Specs/Helpers/Doer.cs")
        assert edge is not None
        assert edge.get("hint_source") == "global_using"

    def test_explicit_using_namespace_shadows_global_tier(self, tmp_path: Path) -> None:
        # A file that explicitly `using`s a local namespace gets its edges
        # from the explicit-using tier, never the global one: the global
        # tier suppresses the name and the explicit tier answers it.
        texts = {
            "src/Helpers/Doer.cs": "namespace Acme.Helpers;\npublic class Doer {}\n",
            "src/Consumer.cs": (
                "using Acme.Helpers;\n"
                "namespace Acme;\npublic class Consumer { Doer d; }\n"
            ),
        }
        g = _graph_for(texts)

        class _FakeIndex:
            file_to_project: ClassVar[dict[Path, Path]] = {
                (tmp_path / "src/Consumer.cs").resolve(): Path("proj.csproj")
            }

            def globals_for_project(self, csproj):
                return {"Acme.Helpers"}

        added = resolve_csharp_same_namespace_refs(g, _FakeIndex(), texts, tmp_path)
        assert added == 1
        edge = g["src/Consumer.cs"]["src/Helpers/Doer.cs"]
        assert edge["hint_source"] == "explicit_using"


class TestExplicitUsingTier:
    def test_named_type_links_to_its_single_declarer(self) -> None:
        # The #7174 fixture: ``using Demo.Services`` plus a use of one type
        # links Program.cs to that type's file only — not to whichever file
        # sorts first in the namespace.
        texts = {
            "src/Services/AlphaService.cs": (
                "namespace Demo.Services;\npublic class AlphaService {}\n"
            ),
            "src/Services/BetaService.cs": (
                "namespace Demo.Services;\npublic class BetaService {}\n"
            ),
            "src/Services/GammaService.cs": (
                "namespace Demo.Services;\npublic class GammaService {}\n"
            ),
            "src/App/Program.cs": (
                "using Demo.Services;\n"
                "namespace Demo.App;\n"
                "public class Program { BetaService svc; }\n"
            ),
        }
        g = _graph_for(texts)
        added = resolve_csharp_same_namespace_refs(g, None, texts, None)
        assert added == 1
        edge = g["src/App/Program.cs"]["src/Services/BetaService.cs"]
        assert edge["edge_type"] == "imports"
        assert edge["hint_source"] == "explicit_using"
        assert edge["imported_names"] == ["BetaService"]
        assert not g.has_edge("src/App/Program.cs", "src/Services/AlphaService.cs")
        assert not g.has_edge("src/App/Program.cs", "src/Services/GammaService.cs")

    def test_ambiguous_type_in_used_namespace_links_nothing(self) -> None:
        texts = {
            "src/Services/AlphaThing.cs": (
                "namespace Demo.Services;\npublic class Thing {}\n"
            ),
            "src/Services/BetaThing.cs": (
                "namespace Demo.Services;\npublic class Thing {}\n"
            ),
            "src/App/Program.cs": (
                "using Demo.Services;\n"
                "namespace Demo.App;\n"
                "public class Program { Thing t; }\n"
            ),
        }
        g = _graph_for(texts)
        added = resolve_csharp_same_namespace_refs(g, None, texts, None)
        assert added == 0

    def test_own_namespace_beats_explicit_using(self) -> None:
        # C# lookup order: the file's own namespace is the closest scope, so
        # a type declared both locally and in a used namespace resolves to
        # the sibling, not the imported one.
        texts = {
            "src/App/Widget.cs": (
                "using Demo.Other;\n"
                "namespace Demo.App;\npublic class Widget {}\n"
            ),
            "src/App/Holder.cs": (
                "using Demo.Other;\n"
                "namespace Demo.App;\npublic class Holder { Widget w; }\n"
            ),
            "src/Other/Widget.cs": (
                "namespace Demo.Other;\npublic class Widget {}\n"
            ),
        }
        g = _graph_for(texts)
        added = resolve_csharp_same_namespace_refs(g, None, texts, None)
        assert added == 1
        edge = g["src/App/Holder.cs"]["src/App/Widget.cs"]
        assert edge["hint_source"] == "same_namespace"

    def test_file_without_namespace_still_gets_explicit_using_edges(self) -> None:
        # Regression: the early return must not skip a file that declares no
        # namespace but explicitly `using`s one — its named types still link.
        texts = {
            "src/Helpers/Doer.cs": "namespace Acme.Helpers;\npublic class Doer {}\n",
            "src/Top.cs": "using Acme.Helpers;\npublic class Top { Doer d; }\n",
        }
        g = _graph_for(texts)
        added = resolve_csharp_same_namespace_refs(g, None, texts, None)
        assert added == 1
        edge = g["src/Top.cs"]["src/Helpers/Doer.cs"]
        assert edge["hint_source"] == "explicit_using"


class TestQualifiedNames:
    """A dotted name is looked up from each namespace around it, innermost first."""

    _LOADER: ClassVar[dict[str, str]] = {
        "proprietary/LoaderHelper/BackendModules.cs": (
            "namespace Acme.Proprietary.LoaderHelper;\n"
            "public static class BackendModules { public static int[] Licensed = {}; }\n"
        ),
        "src/Backends/BackendModules.cs": (
            "namespace Acme.Library.Backends;\n"
            "public static class BackendModules {\n"
            "  static int[] All => Proprietary.LoaderHelper.BackendModules.Licensed;\n}\n"
        ),
    }

    def test_partly_qualified_name_binds_through_an_enclosing_namespace(self) -> None:
        # ``Proprietary.X`` inside ``Acme.Library.Backends`` is ``Acme.Proprietary.X``,
        # not the same-named class of the file's own namespace.
        texts = dict(self._LOADER)
        g = _graph_for(texts)
        added = resolve_csharp_same_namespace_refs(g, None, texts, None)
        assert added == 1
        edge = g["src/Backends/BackendModules.cs"]["proprietary/LoaderHelper/BackendModules.cs"]
        assert edge["hint_source"] == "qualified_name"
        assert edge["imported_names"] == ["BackendModules"]

    def test_partly_qualified_name_does_not_link_the_local_same_named_class(self) -> None:
        texts = {
            **self._LOADER,
            "src/Backends/Registry.cs": (
                "namespace Acme.Library.Backends;\n"
                "class Registry { object M() => Proprietary.LoaderHelper.BackendModules.Licensed; }\n"
            ),
        }
        g = _graph_for(texts)
        resolve_csharp_same_namespace_refs(g, None, texts, None)
        assert g.has_edge("src/Backends/Registry.cs", "proprietary/LoaderHelper/BackendModules.cs")
        assert not g.has_edge("src/Backends/Registry.cs", "src/Backends/BackendModules.cs")

    def test_fully_qualified_name_binds(self) -> None:
        texts = {
            "src/Core/Widget.cs": "namespace Acme.Core;\npublic class Widget {}\n",
            "src/Web/Page.cs": (
                "namespace Acme.Web;\npublic class Page { Acme.Core.Widget w; }\n"
            ),
        }
        g = _graph_for(texts)
        assert resolve_csharp_same_namespace_refs(g, None, texts, None) == 1
        assert g["src/Web/Page.cs"]["src/Core/Widget.cs"]["hint_source"] == "qualified_name"

    def test_global_alias_binds_from_the_global_namespace_only(self) -> None:
        texts = {
            "src/Core/Widget.cs": "namespace Core;\npublic class Widget {}\n",
            "src/Acme/Core/Widget.cs": "namespace Acme.Core;\npublic class Widget {}\n",
            "src/Acme/Page.cs": (
                "namespace Acme;\npublic class Page { global::Core.Widget w; Core.Widget v; }\n"
            ),
        }
        g = _graph_for(texts)
        resolve_csharp_same_namespace_refs(g, None, texts, None)
        assert g.has_edge("src/Acme/Page.cs", "src/Core/Widget.cs")
        assert g.has_edge("src/Acme/Page.cs", "src/Acme/Core/Widget.cs")

    def test_inner_namespace_shadows_an_outer_one(self) -> None:
        # Inside ``Acme.Web``, ``Core.Widget`` is ``Acme.Core.Widget`` even
        # though a top-level ``Core.Widget`` exists too.
        texts = {
            "src/Core/Widget.cs": "namespace Core;\npublic class Widget {}\n",
            "src/Acme/Core/Widget.cs": "namespace Acme.Core;\npublic class Widget {}\n",
            "src/Acme/Web/Page.cs": (
                "namespace Acme.Web;\npublic class Page { Core.Widget w; }\n"
            ),
        }
        g = _graph_for(texts)
        resolve_csharp_same_namespace_refs(g, None, texts, None)
        assert g.has_edge("src/Acme/Web/Page.cs", "src/Acme/Core/Widget.cs")
        assert not g.has_edge("src/Acme/Web/Page.cs", "src/Core/Widget.cs")

    def test_type_head_is_left_to_the_bare_name_scan(self) -> None:
        # ``Order.Create()`` names the sibling type ``Order``: unchanged.
        texts = {
            "src/Order.cs": "namespace Acme;\npublic class Order { public static Order Create() => new(); }\n",
            "src/Svc.cs": "namespace Acme;\npublic class Svc { object o = Order.Create(); }\n",
        }
        g = _graph_for(texts)
        assert resolve_csharp_same_namespace_refs(g, None, texts, None) == 1
        assert g["src/Svc.cs"]["src/Order.cs"]["hint_source"] == "same_namespace"

    def test_name_used_through_a_using_is_unchanged(self) -> None:
        texts = {
            "src/Helpers/Doer.cs": "namespace Acme.Helpers;\npublic class Doer {}\n",
            "src/App/Top.cs": (
                "using Acme.Helpers;\nnamespace Acme.App;\npublic class Top { Doer d; }\n"
            ),
        }
        g = _graph_for(texts)
        assert resolve_csharp_same_namespace_refs(g, None, texts, None) == 1
        assert g["src/App/Top.cs"]["src/Helpers/Doer.cs"]["hint_source"] == "explicit_using"

    def test_qualified_name_with_two_declarers_links_nothing(self) -> None:
        texts = {
            "src/A/Thing.cs": "namespace Acme.Core;\npublic partial class Thing {}\n",
            "src/B/Thing.cs": "namespace Acme.Core;\npublic partial class Thing {}\n",
            "src/Web/Thing.cs": "namespace Acme.Web;\npublic class Thing {}\n",
            "src/Web/User.cs": "namespace Acme.Web;\npublic class User { Core.Thing t; }\n",
        }
        g = _graph_for(texts)
        resolve_csharp_same_namespace_refs(g, None, texts, None)
        assert not g.has_edge("src/Web/User.cs", "src/A/Thing.cs")
        assert not g.has_edge("src/Web/User.cs", "src/B/Thing.cs")
        # Bound to ``Acme.Core.Thing``, so not the own-namespace ``Thing`` either.
        assert not g.has_edge("src/Web/User.cs", "src/Web/Thing.cs")

    def test_qualified_name_of_the_own_namespace_keeps_the_same_namespace_hint(self) -> None:
        texts = {
            "src/Order.cs": "namespace Acme.Core;\npublic class Order {}\n",
            "src/Svc.cs": "namespace Acme.Core;\npublic class Svc { Acme.Core.Order o; }\n",
        }
        g = _graph_for(texts)
        assert resolve_csharp_same_namespace_refs(g, None, texts, None) == 1
        assert g["src/Svc.cs"]["src/Order.cs"]["hint_source"] == "same_namespace"

    def test_namespace_and_using_lines_name_no_type(self) -> None:
        # ``Acme.Orders`` is a namespace here, though ``Acme`` declares a type ``Orders``.
        texts = {
            "src/Orders.cs": "namespace Acme;\npublic class Orders {}\n",
            "src/Orders/Line.cs": (
                "using Acme.Orders;\nnamespace Acme.Orders;\npublic class Line {}\n"
            ),
        }
        g = _graph_for(texts)
        resolve_csharp_same_namespace_refs(g, None, texts, None)
        assert not g.has_edge("src/Orders/Line.cs", "src/Orders.cs")

    def test_using_static_and_alias_name_a_type(self) -> None:
        texts = {
            "src/Core/Widget.cs": "namespace Acme.Core;\npublic static class Widget {}\n",
            "src/Core/Gadget.cs": "namespace Acme.Core;\npublic class Gadget {}\n",
            "src/Web/Page.cs": (
                "using static Acme.Core.Widget;\nusing G = Acme.Core.Gadget;\n"
                "namespace Acme.Web;\npublic class Page {}\n"
            ),
        }
        g = _graph_for(texts)
        resolve_csharp_same_namespace_refs(g, None, texts, None)
        assert g.has_edge("src/Web/Page.cs", "src/Core/Widget.cs")
        assert g.has_edge("src/Web/Page.cs", "src/Core/Gadget.cs")

    def test_comments_and_strings_name_no_type(self) -> None:
        texts = {
            "src/Core/Widget.cs": "namespace Acme.Core;\npublic class Widget {}\n",
            "src/Core/Gadget.cs": "namespace Acme.Core;\npublic class Gadget {}\n",
            "src/Web/Page.cs": (
                "namespace Acme.Web;\n/// <see cref=\"Acme.Core.Widget\"/>\n"
                "public class Page { string t = \"Acme.Core.Gadget\"; }\n"
            ),
        }
        g = _graph_for(texts)
        assert resolve_csharp_same_namespace_refs(g, None, texts, None) == 0

    def test_member_chain_binds_nothing(self) -> None:
        texts = {
            "src/Core/Widget.cs": "namespace Acme.Core;\npublic class Widget {}\n",
            "src/Web/Page.cs": (
                "namespace Acme.Web;\npublic class Page { object M(dynamic x) => x.Acme.Core.Widget; }\n"
            ),
        }
        g = _graph_for(texts)
        assert resolve_csharp_same_namespace_refs(g, None, texts, None) == 0

    def test_each_namespace_block_looks_up_from_its_own_namespace(self) -> None:
        texts = {
            "src/A/Core/Widget.cs": "namespace A.Core;\npublic class Widget {}\n",
            "src/B/Core/Widget.cs": "namespace B.Core;\npublic class Widget {}\n",
            "src/Both.cs": (
                "namespace A.Web\n{\n  class P { Core.Widget w; }\n}\n"
                "namespace B.Web\n{\n  class Q { Core.Widget w; }\n}\n"
            ),
        }
        g = _graph_for(texts)
        resolve_csharp_same_namespace_refs(g, None, texts, None)
        assert g.has_edge("src/Both.cs", "src/A/Core/Widget.cs")
        assert g.has_edge("src/Both.cs", "src/B/Core/Widget.cs")

    def test_a_using_inside_the_namespace_comes_before_outer_namespaces(self) -> None:
        texts = {
            "src/App/Tools/Widget.cs": "namespace App.Tools;\npublic class Widget {}\n",
            "src/Models/Tools.cs": (
                "namespace Models;\npublic class Tools { public class Widget {} }\n"
            ),
            "src/App/Client/User.cs": (
                "namespace App.Client\n{\n  using Models;\n  class User { Tools.Widget w; }\n}\n"
            ),
        }
        g = _graph_for(texts)
        resolve_csharp_same_namespace_refs(g, None, texts, None)
        assert not g.has_edge("src/App/Client/User.cs", "src/App/Tools/Widget.cs")

    def test_a_global_namespace_comes_before_the_file_usings(self) -> None:
        texts = {
            "src/Tools/Widget.cs": "namespace Tools;\npublic class Widget {}\n",
            "src/Models/Tools.cs": (
                "namespace Models;\npublic class Tools { public class Widget {} }\n"
            ),
            "src/App/User.cs": "using Models;\nnamespace App;\nclass User { Tools.Widget w; }\n",
        }
        g = _graph_for(texts)
        resolve_csharp_same_namespace_refs(g, None, texts, None)
        assert g.has_edge("src/App/User.cs", "src/Tools/Widget.cs")

    def test_a_nested_type_does_not_hide_a_namespace(self) -> None:
        texts = {
            "src/Host.cs": "namespace A;\npublic class Host { public class Models {} }\n",
            "src/Models/Item.cs": "namespace A.Models;\npublic class Item {}\n",
            "src/User.cs": "namespace A;\nclass User { Models.Item value; }\n",
        }
        g = _graph_for(texts)
        resolve_csharp_same_namespace_refs(g, None, texts, None)
        assert g.has_edge("src/User.cs", "src/Models/Item.cs")

    def test_a_name_after_a_one_line_namespace_still_binds(self) -> None:
        texts = {
            "src/Lib/Widget.cs": "namespace Lib;\npublic class Widget {}\n",
            "src/App/User.cs": "namespace App; class User { Lib.Widget w; }\n",
        }
        g = _graph_for(texts)
        resolve_csharp_same_namespace_refs(g, None, texts, None)
        assert g.has_edge("src/App/User.cs", "src/Lib/Widget.cs")

    def test_a_namespace_in_a_comment_does_not_move_the_lookup(self) -> None:
        texts = {
            "src/A/Core/Widget.cs": "namespace A.Core;\npublic class Widget {}\n",
            "src/Wrong/Core/Widget.cs": "namespace Wrong.Core;\npublic class Widget {}\n",
            "src/A/User.cs": (
                "namespace A;\nclass User {\n/*\nnamespace Wrong;\n*/\n  Core.Widget w;\n}\n"
            ),
        }
        g = _graph_for(texts)
        resolve_csharp_same_namespace_refs(g, None, texts, None)
        assert g.has_edge("src/A/User.cs", "src/A/Core/Widget.cs")
        assert not g.has_edge("src/A/User.cs", "src/Wrong/Core/Widget.cs")

    def test_a_target_named_both_ways_keeps_every_name(self) -> None:
        texts = {
            "src/Types.cs": "namespace A;\npublic class First {}\npublic class Second {}\n",
            "src/User.cs": "namespace A;\nclass User { A.First f; Second s; }\n",
        }
        g = _graph_for(texts)
        assert resolve_csharp_same_namespace_refs(g, None, texts, None) == 1
        edge = g["src/User.cs"]["src/Types.cs"]
        assert edge["hint_source"] == "same_namespace"
        assert sorted(edge["imported_names"]) == ["First", "Second"]

    def test_a_later_block_using_does_not_reach_an_earlier_block(self) -> None:
        texts = {
            "src/A/Core/Widget.cs": "namespace A.Core;\npublic class Widget {}\n",
            "src/M/Core.cs": "namespace M;\npublic class Core { public class Widget {} }\n",
            "src/Both.cs": (
                "namespace A.Web\n{\n  class P { Core.Widget w; }\n}\n"
                "namespace B.Web\n{\n  using M;\n  class Q {}\n}\n"
            ),
        }
        g = _graph_for(texts)
        resolve_csharp_same_namespace_refs(g, None, texts, None)
        assert g.has_edge("src/Both.cs", "src/A/Core/Widget.cs")

    def test_a_namespace_named_static_is_still_a_using(self) -> None:
        texts = {
            "src/App/Tools/Widget.cs": "namespace App.Tools;\npublic class Widget {}\n",
            "src/Data/Tools.cs": (
                "namespace Acme.staticdata;\npublic class Tools { public class Widget {} }\n"
            ),
            "src/App/Client/User.cs": (
                "namespace App.Client\n{\n  using Acme.staticdata;\n  class User { Tools.Widget w; }\n}\n"
            ),
        }
        g = _graph_for(texts)
        resolve_csharp_same_namespace_refs(g, None, texts, None)
        assert not g.has_edge("src/App/Client/User.cs", "src/App/Tools/Widget.cs")

    def test_a_file_reached_both_ways_is_a_qualified_dependency(self) -> None:
        texts = {
            "src/X.cs": (
                "namespace N\n{\npublic class Foo {}\n}\nnamespace M\n{\npublic class Bar {}\n}\n"
            ),
            "src/F.cs": "namespace N;\nclass F { N.Foo a; M.Bar b; }\n",
        }
        g = _graph_for(texts)
        resolve_csharp_same_namespace_refs(g, None, texts, None)
        edge = g["src/F.cs"]["src/X.cs"]
        assert edge["hint_source"] == "qualified_name"
        assert sorted(edge["imported_names"]) == ["Bar", "Foo"]


class TestNamesOutsideCode:
    """A name in a comment or a directive is no use of the type."""

    _POINT: ClassVar[dict[str, str]] = {
        "Geo/Point.cs": "namespace Geo;\npublic class Point {}\n",
    }

    def _edge(self, text: str) -> dict | None:
        texts = {**self._POINT, "Geo/PointConverter.cs": text}
        g = _graph_for(texts)
        resolve_csharp_same_namespace_refs(g, None, texts, None)
        return g.get_edge_data("Geo/PointConverter.cs", "Geo/Point.cs")

    def test_a_name_only_in_comments_links_as_doc_comment(self) -> None:
        edge = self._edge(
            "namespace Geo;\n/// Converts a <see cref=\"Point\" />.\nclass PointConverter {}\n"
        )
        assert edge is not None and edge["hint_source"] == "doc_comment"

    def test_a_name_in_code_keeps_its_hint_when_a_comment_repeats_it(self) -> None:
        edge = self._edge("namespace Geo;\n// a Point\nclass PointConverter { Point p; }\n")
        assert edge is not None and edge["hint_source"] == "same_namespace"

    def test_a_qualified_name_in_code_keeps_its_hint_too(self) -> None:
        edge = self._edge("namespace Web;\nusing Geo;\n// a Point\nclass C { Geo.Point p; }\n")
        assert edge is not None and edge["hint_source"] == "qualified_name"

    def test_a_name_in_an_interpolated_string_is_code(self) -> None:
        edge = self._edge('namespace Geo;\nclass C { string s = $"{Point.Zero}"; }\n')
        assert edge is not None and edge["hint_source"] == "same_namespace"

    def test_a_url_in_a_string_opens_no_comment(self) -> None:
        edge = self._edge('namespace Geo;\nclass C { string s = "http://x"; Point p; }\n')
        assert edge is not None and edge["hint_source"] == "same_namespace"

    @pytest.mark.parametrize(
        "literal",
        [
            '@"C:\\dir\\"; var u = "//x"',
            '$@"say ""hi"" /* "',
            '"""\n a " /* \n"""',
            "'\"'; var u = \"//\"",
            "'\\''; var u = '\"'; var v = \"//\"",
        ],
    )
    def test_no_literal_opens_a_comment(self, literal: str) -> None:
        edge = self._edge(f"namespace Geo;\nclass C {{ void F() {{ var s = {literal}; Point p; }} }}\n")
        assert edge is not None and edge["hint_source"] == "same_namespace"

    def test_a_using_or_namespace_line_names_no_type(self) -> None:
        for text in (
            "using Acme.Geo.Point;\nnamespace Geo;\nclass C {}\n",
            "namespace Geo\n{\n  using Acme.Point;\n  class C {}\n}\n",
            "using Geo;\nnamespace Acme.Point { class C {} }\n",
        ):
            assert self._edge(text) is None

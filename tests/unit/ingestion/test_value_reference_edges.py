"""A method, function or class passed as a value, in Go, Rust, Kotlin, TS/JS and Python.

``list.map(Foo::bar)``, ``register(pkg.Handler)`` and ``Config { on_tick:
my_func }`` all name something callable and never call it. Go and Rust already
captured these shapes, but as ``@call.site`` with no argument list, so they
reached the graph as ordinary ``calls`` edges — a value reference
indistinguishable from an invocation, and an execution flow that steps through
a handler nothing has yet run. Java spells it ``Foo::bar`` and has the same
defect; it is untouched here.

Two halves are pinned here. The shapes must produce a ``references`` edge and
must **not** produce a ``calls`` edge; and the receiver decides what may be
named, because a bare identifier sits in a position a local also occupies.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from repowise.core.ingestion import ASTParser, FileTraverser, GraphBuilder


def _build(repo: Path):
    traverser = FileTraverser(repo)
    parser = ASTParser()
    builder = GraphBuilder(repo_path=repo)
    for fi in traverser.traverse():
        builder.add_file(parser.parse_file(fi, Path(fi.abs_path).read_bytes()))
    return builder.build()


def _edges_of_type(graph, kind: str) -> set[tuple[str, str]]:
    return {(u, v) for u, v, d in graph.edges(data=True) if d.get("edge_type") == kind}


def _inbound(graph, symbol_id: str, kind: str) -> set[str]:
    if not graph.has_node(symbol_id):
        return set()
    return {
        pred
        for pred in graph.predecessors(symbol_id)
        if graph[pred][symbol_id].get("edge_type") == kind
    }


class TestKotlinCallableReferences:
    def test_qualified_reference_reaches_a_method(self, tmp_path: Path) -> None:
        (tmp_path / "handlers.kt").write_text(
            "package app\n"
            "class Handlers {\n"
            "    fun onTick(n: Int): Int = n\n"
            "}\n"
            "class Runner {\n"
            "    fun run(h: Handlers, xs: List<Int>) {\n"
            "        xs.map(Handlers::onTick)\n"
            "    }\n"
            "}\n"
        )
        graph = _build(tmp_path)
        assert _inbound(graph, "handlers.kt::Handlers::onTick", "references")
        assert not _inbound(graph, "handlers.kt::Handlers::onTick", "calls")

    def test_unqualified_reference_reaches_a_top_level_function(
        self, tmp_path: Path
    ) -> None:
        (tmp_path / "pipeline.kt").write_text(
            "package app\n"
            "fun transform(n: Int): Int = n + 1\n"
            "fun run(xs: List<Int>) {\n"
            "    xs.map(::transform)\n"
            "}\n"
        )
        graph = _build(tmp_path)
        assert _inbound(graph, "pipeline.kt::transform", "references")

    def test_plain_member_access_is_not_a_reference(self, tmp_path: Path) -> None:
        """``Foo.bar`` and ``Foo::bar`` are one node shape apart from the token.

        The grammar gives them the same tree, so the query matches ``::``
        literally. Without that, every qualified property read would mint an
        edge.
        """
        (tmp_path / "config.kt").write_text(
            "package app\n"
            "object Defaults {\n"
            "    fun timeout(): Int = 30\n"
            "}\n"
            "fun read(): Int = Defaults.timeout()\n"
        )
        graph = _build(tmp_path)
        assert not _edges_of_type(graph, "references")


class TestGoFunctionValues:
    @staticmethod
    def _layout(tmp_path: Path, setup_body: str) -> None:
        (tmp_path / "go.mod").write_text("module example.com/app\n\ngo 1.21\n")
        (tmp_path / "handlers").mkdir()
        (tmp_path / "handlers" / "handlers.go").write_text(
            "package handlers\n\nfunc Index() {}\n"
        )
        (tmp_path / "server.go").write_text(
            "package app\n"
            "\n"
            'import "example.com/app/handlers"\n'
            "\n"
            "func Register(f func()) {}\n"
            "\n"
            "func Setup() {\n"
            f"{setup_body}"
            "}\n"
        )

    def test_qualified_func_value_in_argument_position(self, tmp_path: Path) -> None:
        self._layout(tmp_path, "\tRegister(handlers.Index)\n")
        graph = _build(tmp_path)
        assert _inbound(graph, "handlers/handlers.go::Index", "references")
        assert not _inbound(graph, "handlers/handlers.go::Index", "calls")

    def test_func_value_in_keyed_map_composite_literal(self, tmp_path: Path) -> None:
        (tmp_path / "go.mod").write_text("module example.com/app\n\ngo 1.21\n")
        (tmp_path / "handlers").mkdir()
        (tmp_path / "handlers" / "handlers.go").write_text(
            "package handlers\n\nfunc Index() {}\n"
        )
        (tmp_path / "server.go").write_text(
            "package app\n"
            "\n"
            'import "example.com/app/handlers"\n'
            "\n"
            "func Greet() {}\n"
            "\n"
            "func Setup() {\n"
            '\t_ = map[string]any{"greet": Greet, "handler": handlers.Index}\n'
            "}\n"
        )
        graph = _build(tmp_path)
        assert _inbound(graph, "server.go::Greet", "references")
        assert not _inbound(graph, "server.go::Greet", "calls")
        assert _inbound(graph, "handlers/handlers.go::Index", "references")
        assert not _inbound(graph, "handlers/handlers.go::Index", "calls")

    def test_func_value_in_struct_composite_literal(self, tmp_path: Path) -> None:
        (tmp_path / "go.mod").write_text("module example.com/app\n\ngo 1.21\n")
        (tmp_path / "handlers").mkdir()
        (tmp_path / "handlers" / "handlers.go").write_text(
            "package handlers\n\nfunc Index() {}\n"
        )
        (tmp_path / "server.go").write_text(
            "package app\n"
            "\n"
            'import "example.com/app/handlers"\n'
            "\n"
            "type Config struct {\n"
            "    OnEvent func()\n"
            "    Handler func()\n"
            "}\n"
            "\n"
            "func Greet() {}\n"
            "\n"
            "func Setup() {\n"
            "\t_ = Config{OnEvent: Greet, Handler: handlers.Index}\n"
            "}\n"
        )
        graph = _build(tmp_path)
        assert _inbound(graph, "server.go::Greet", "references")
        assert not _inbound(graph, "server.go::Greet", "calls")
        assert _inbound(graph, "handlers/handlers.go::Index", "references")
        assert not _inbound(graph, "handlers/handlers.go::Index", "calls")

    def test_func_value_in_slice_composite_literal(self, tmp_path: Path) -> None:
        (tmp_path / "go.mod").write_text("module example.com/app\n\ngo 1.21\n")
        (tmp_path / "handlers").mkdir()
        (tmp_path / "handlers" / "handlers.go").write_text(
            "package handlers\n\nfunc Index() {}\n"
        )
        (tmp_path / "server.go").write_text(
            "package app\n"
            "\n"
            'import "example.com/app/handlers"\n'
            "\n"
            "func Greet() {}\n"
            "\n"
            "func Setup() {\n"
            "\t_ = []func(){Greet, handlers.Index}\n"
            "}\n"
        )
        graph = _build(tmp_path)
        assert _inbound(graph, "server.go::Greet", "references")
        assert not _inbound(graph, "server.go::Greet", "calls")
        assert _inbound(graph, "handlers/handlers.go::Index", "references")
        assert not _inbound(graph, "handlers/handlers.go::Index", "calls")

    def test_an_ordinary_qualified_call_is_still_a_call(self, tmp_path: Path) -> None:
        self._layout(tmp_path, "\thandlers.Index()\n")
        graph = _build(tmp_path)
        assert _inbound(graph, "handlers/handlers.go::Index", "calls")
        assert not _inbound(graph, "handlers/handlers.go::Index", "references")


class TestGoFieldChainReferences:
    """A method passed as an argument through a field chain (``app.A.Create``).

    The chain is typed the way calls type it — head from the parameter, each
    hop from its struct field — so the handler gets a ``references`` edge and
    never a ``calls`` edge. The struct is spelled on one line, as gofmt keeps
    it, which the field scan used to miss entirely (#6483).
    """

    @staticmethod
    def _layout(tmp_path: Path, app_struct: str) -> None:
        (tmp_path / "go.mod").write_text("module example.com/app\n\ngo 1.21\n")
        (tmp_path / "handlers").mkdir()
        (tmp_path / "handlers" / "api.go").write_text(
            "package handlers\n\n"
            "type Api struct{}\n\n"
            "func (a *Api) List() {}\n\n"
            "func (a *Api) Create() {}\n"
        )
        (tmp_path / "handlers" / "more.go").write_text(
            "package handlers\n\n"
            'import "net/http"\n\n'
            f"{app_struct}\n\n"
            "func Mount(mux *http.ServeMux, a *Api, app *App) {\n"
            '\tmux.HandleFunc("/list", a.List)\n'
            '\tmux.HandleFunc("/create", app.A.Create)\n'
            "}\n"
        )

    def test_a_chain_typed_handler_gets_one_reference_edge(self, tmp_path: Path) -> None:
        self._layout(tmp_path, "type App struct{ A *Api }")
        graph = _build(tmp_path)
        assert _inbound(graph, "handlers/api.go::Api::List", "references") == {
            "handlers/more.go::Mount"
        }
        assert _inbound(graph, "handlers/api.go::Api::Create", "references") == {
            "handlers/more.go::Mount"
        }
        assert not _inbound(graph, "handlers/api.go::Api::Create", "calls")

    def test_a_multi_line_chain_types_the_same_way(self, tmp_path: Path) -> None:
        self._layout(tmp_path, "type App struct {\n\tA *Api\n}")
        graph = _build(tmp_path)
        assert _inbound(graph, "handlers/api.go::Api::Create", "references") == {
            "handlers/more.go::Mount"
        }
        assert not _inbound(graph, "handlers/api.go::Api::Create", "calls")

    def test_an_untyped_chain_gets_no_edge(self, tmp_path: Path) -> None:
        # No type named ``Other`` is declared anywhere, so the hop types
        # nothing and the reference resolves nowhere.
        self._layout(tmp_path, "type App struct{ A *Other }")
        graph = _build(tmp_path)
        assert not _inbound(graph, "handlers/api.go::Api::Create", "references")
        assert not _inbound(graph, "handlers/api.go::Api::Create", "calls")

    @staticmethod
    def _nested_layout(tmp_path: Path, app_struct: str) -> None:
        """As ``_layout``, but the chain's type is ``Real`` and a decoy ``Api``
        with the same method name exists, so a stolen field shows up as the
        wrong edge."""
        (tmp_path / "go.mod").write_text("module example.com/app\n\ngo 1.21\n")
        (tmp_path / "handlers").mkdir()
        (tmp_path / "handlers" / "api.go").write_text(
            "package handlers\n\ntype Api struct{}\n\nfunc (a *Api) Create() {}\n"
        )
        (tmp_path / "handlers" / "real.go").write_text(
            "package handlers\n\ntype Real struct{}\n\nfunc (r *Real) Create() {}\n"
        )
        (tmp_path / "handlers" / "more.go").write_text(
            "package handlers\n\n"
            'import "net/http"\n\n'
            f"{app_struct}\n\n"
            "func Mount(mux *http.ServeMux, app *App) {\n"
            '\tmux.HandleFunc("/create", app.A.Create)\n'
            "}\n"
        )

    def test_a_nested_single_line_struct_does_not_steal_the_outer_field(
        self, tmp_path: Path
    ) -> None:
        """``Cfg struct{ A *Api }`` nests its field: ``app.A.Create`` is ``Real.Create``."""
        self._nested_layout(tmp_path, "type App struct {\n\tA   *Real\n\tCfg struct{ A *Api }\n}")
        graph = _build(tmp_path)
        assert _inbound(graph, "handlers/real.go::Real::Create", "references") == {
            "handlers/more.go::Mount"
        }
        assert not _inbound(graph, "handlers/api.go::Api::Create", "references")
        assert not _inbound(graph, "handlers/api.go::Api::Create", "calls")

    def test_an_embedded_base_still_types_the_chain_past_a_nested_slice_struct(
        self, tmp_path: Path
    ) -> None:
        """``opts []struct{ A *Api }`` must not reroute ``app.A.Create`` to ``Api``.

        The wrong edge is what this pins: on the branch before the fix the
        nested field typed ``A`` as ``Api`` and the chain resolved there. The
        promoted hop itself (``app.A`` through embedded ``Base``) does not
        resolve yet — that is a separate, pre-existing gap in the chain
        walker, not this fix — so no ``Real.Create`` edge is asserted here.
        """
        self._nested_layout(
            tmp_path,
            "type Base struct {\n\tA *Real\n}\n\n"
            "type App struct {\n\tBase\n\topts []struct{ A *Api }\n}",
        )
        graph = _build(tmp_path)
        assert not _inbound(graph, "handlers/api.go::Api::Create", "references")
        assert not _inbound(graph, "handlers/api.go::Api::Create", "calls")


class TestRustFunctionValues:
    def test_callback_argument_is_a_reference(self, tmp_path: Path) -> None:
        (tmp_path / "main.rs").write_text(
            "fn my_handler() {}\n"
            "fn register(f: fn()) {}\n"
            "fn setup() {\n"
            "    register(my_handler);\n"
            "}\n"
        )
        graph = _build(tmp_path)
        assert _inbound(graph, "main.rs::my_handler", "references")
        assert not _inbound(graph, "main.rs::my_handler", "calls")

    def test_associated_function_as_a_callback_argument(self, tmp_path: Path) -> None:
        """``register(Foo::bar)`` — the shape a bare-identifier pattern misses.

        Rust spells "pass this method" with a path, so the pattern matching a
        lone identifier never sees the idiom the whole change is about.
        """
        (tmp_path / "main.rs").write_text(
            "struct Foo;\n"
            "impl Foo {\n"
            "    fn bar() {}\n"
            "}\n"
            "fn register(f: fn()) {}\n"
            "fn setup() {\n"
            "    register(Foo::bar);\n"
            "}\n"
        )
        graph = _build(tmp_path)
        assert _inbound(graph, "main.rs::Foo::bar", "references")
        assert not _inbound(graph, "main.rs::Foo::bar", "calls")

    def test_struct_field_initialiser_is_a_reference(self, tmp_path: Path) -> None:
        (tmp_path / "main.rs").write_text(
            "fn on_tick() {}\n"
            "struct Config { tick: fn() }\n"
            "fn make() -> Config {\n"
            "    Config { tick: on_tick }\n"
            "}\n"
        )
        graph = _build(tmp_path)
        assert _inbound(graph, "main.rs::on_tick", "references")


class TestRustMacroInvocations:
    """``foo!(..)`` names a ``macro_rules! foo``; a macro is not a function.

    Hand-read across ripgrep, serde and bevy, four of the eight wrong rows in
    the rust precision cell were this one shape, and every one had the *right*
    target: the resolver found the correct ``macro_rules!`` at the correct site
    and filed it under the wrong edge type.

    So the site keeps its resolution and changes only its type. That is a
    deliberate divergence from the value-reference shapes above, which route
    through the ``@reference.name`` capture and so inherit
    ``_add_reference_edges``'s 0.85 confidence floor. That floor was bought by
    a *bare identifier* in argument position, where an ordinary local looks
    exactly like a function name; ``foo!`` is unambiguous. Applying it here
    would delete every macro edge the repo-wide unique-name tier answers -
    160 of 669 across the three repositories - rather than retype them,
    discarding a real dependency to move a precision number.
    """

    def test_a_macro_invocation_is_a_reference_not_a_call(self, tmp_path: Path) -> None:
        (tmp_path / "main.rs").write_text(
            "macro_rules! shout { () => {} }\n"
            "fn run() {\n"
            "    shout!();\n"
            "}\n"
        )
        graph = _build(tmp_path)
        assert _inbound(graph, "main.rs::shout", "references")
        assert not _inbound(graph, "main.rs::shout", "calls")

    def test_an_ordinary_call_beside_it_is_still_a_call(self, tmp_path: Path) -> None:
        """The macro node type decides it, not the absence of an argument capture.

        Reading that absence as "not an invocation" would reclassify every
        ordinary call the argument capture happens to miss.
        """
        (tmp_path / "main.rs").write_text(
            "macro_rules! shout { () => {} }\n"
            "fn helper() {}\n"
            "fn run() {\n"
            "    shout!();\n"
            "    helper();\n"
            "}\n"
        )
        graph = _build(tmp_path)
        assert _inbound(graph, "main.rs::helper", "calls")
        assert _inbound(graph, "main.rs::shout", "references")

    def test_a_macro_edge_below_the_reference_floor_survives(
        self, tmp_path: Path
    ) -> None:
        """The retype must not inherit ``_add_reference_edges``'s 0.85 floor.

        A macro defined in another file resolves on a lower tier than a
        same-file one. That population is the majority of macro invocations in
        the corpus, so a floor here would read as a removal rather than a
        retype.
        """
        (tmp_path / "mac.rs").write_text("macro_rules! only_here { () => {} }\n")
        (tmp_path / "main.rs").write_text("#[macro_use]\nmod mac;\nfn run() {\n    only_here!();\n}\n")
        graph = _build(tmp_path)
        assert _inbound(graph, "mac.rs::only_here", "references")

    def test_a_reclassified_edge_carries_no_call_lines(self, tmp_path: Path) -> None:
        """``call_lines`` is what a call site contributes, and this is not one.

        Every other ``references`` producer omits it, and the persistence layer
        writes the attribute through unconditionally, so setting it here would
        put a shape in the store that no consumer has ever seen.
        """
        (tmp_path / "main.rs").write_text(
            "macro_rules! shout { () => {} }\nfn run() {\n    shout!();\n}\n"
        )
        graph = _build(tmp_path)
        assert "call_lines" not in graph["main.rs::run"]["main.rs::shout"]

    def test_other_languages_keep_their_call_edges(self, tmp_path: Path) -> None:
        """The node-type list is per language and empty everywhere but rust."""
        (tmp_path / "app.py").write_text(
            "def helper():\n    return 1\n\n\ndef run():\n    return helper()\n"
        )
        graph = _build(tmp_path)
        assert _inbound(graph, "app.py::helper", "calls")
        assert not _edges_of_type(graph, "references")


class TestReceiverDecidesWhatMayBeNamed:
    """A bare identifier never reaches a method; a qualified name may.

    This is what keeps the C/C++ rule that bought #1602's precision — there a
    plain name resolving to a method is a collision, since naming a member
    needs ``&Class::method`` — while letting ``Foo::bar`` reach the method it
    plainly names.
    """

    def test_bare_rust_identifier_does_not_reach_a_method(self, tmp_path: Path) -> None:
        (tmp_path / "main.rs").write_text(
            "struct Store;\n"
            "impl Store {\n"
            "    fn value(&self) -> i32 { 1 }\n"
            "}\n"
            "fn take(x: i32) {}\n"
            "fn run(s: &Store) {\n"
            "    let value = s.value();\n"
            "    take(value);\n"
            "}\n"
        )
        graph = _build(tmp_path)
        assert not _inbound(graph, "main.rs::Store::value", "references")

    def test_qualified_kotlin_reference_does_reach_a_method(
        self, tmp_path: Path
    ) -> None:
        (tmp_path / "app.kt").write_text(
            "package app\n"
            "class Store {\n"
            "    fun value(): Int = 1\n"
            "}\n"
            "class Runner {\n"
            "    fun run(xs: List<Store>) {\n"
            "        xs.map(Store::value)\n"
            "    }\n"
            "}\n"
        )
        graph = _build(tmp_path)
        assert _inbound(graph, "app.kt::Store::value", "references")


class TestKotlinCeilings:
    """Shapes `::` reaches that this deliberately does not turn into an edge."""

    def test_a_property_reference_produces_no_edge(self, tmp_path: Path) -> None:
        """`Foo::name` is a handle on a property, and a property is not called.

        Nothing filters it at capture; the symbol kind settles it at
        resolution, which is where the same rule already serves every other
        shape.
        """
        (tmp_path / "app.kt").write_text(
            "package app\n"
            "class Foo {\n"
            "    val name: String = \"\"\n"
            "}\n"
            "fun read(xs: List<Foo>) {\n"
            "    xs.map(Foo::name)\n"
            "}\n"
        )
        graph = _build(tmp_path)
        assert not _edges_of_type(graph, "references")

    def test_a_nested_qualifier_is_not_captured(self, tmp_path: Path) -> None:
        """`A.B::c` puts a navigation_expression in the receiver slot.

        A stated ceiling rather than a defect: it had no capture before either,
        and closing it means matching a receiver of arbitrary depth.
        """
        (tmp_path / "app.kt").write_text(
            "package app\n"
            "object A {\n"
            "    object B {\n"
            "        fun c(): Int = 1\n"
            "    }\n"
            "}\n"
            "fun read() {\n"
            "    listOf(1).map(A.B::c)\n"
            "}\n"
        )
        graph = _build(tmp_path)
        assert not _edges_of_type(graph, "references")


class TestControls:
    def test_languages_without_the_captures_gain_nothing(self, tmp_path: Path) -> None:
        """The pass is self-gating on the captures, not on a language list."""
        (tmp_path / "App.java").write_text(
            "class App {\n"
            "    static void handler() {}\n"
            "    static void setup() { register(handler); }\n"
            "}\n"
        )
        graph = _build(tmp_path)
        assert not _edges_of_type(graph, "references")


def _write(root: Path, files: dict[str, str]) -> None:
    for name, body in files.items():
        (root / name).write_text(body)


class TestTypeScriptValueReferences:
    """A function or class handed over by name: registered, passed, exported."""

    @pytest.mark.parametrize(
        ("body", "caller"),
        [
            ("export function setup() { register(handler); }\n", "setup"),
            ('export function setup(e: any) { e.on("x", handler); }\n', "setup"),
            ("export function setup() { setTimeout(handler, 10); }\n", "setup"),
            ("export function setup() { return { extensions: [handler] }; }\n", "setup"),
            ("export function setup() { return { onMessage: handler }; }\n", "setup"),
            ("export function setup() { return { handler }; }\n", "setup"),
            ("export function setup() { return handler; }\n", "setup"),
            ("export function setup() { let h; h = handler; return h; }\n", "setup"),
            ("export default handler;\n", "__module__"),
        ],
    )
    def test_value_positions_reference_an_imported_function(
        self, tmp_path: Path, body: str, caller: str
    ) -> None:
        _write(
            tmp_path,
            {
                "handler.ts": "export function handler() {}\n",
                "setup.ts": 'import { handler } from "./handler";\n' + body,
            },
        )
        graph = _build(tmp_path)
        assert _inbound(graph, "handler.ts::handler", "references") == {f"setup.ts::{caller}"}
        assert not _inbound(graph, "handler.ts::handler", "calls")

    def test_default_export_registered_by_an_importer(self, tmp_path: Path) -> None:
        _write(
            tmp_path,
            {
                "ext.ts": "function safeguard() {}\nexport default safeguard;\n",
                "runner.ts": (
                    'import safeguard from "./ext";\n'
                    "export function build() { return { extensions: [safeguard] }; }\n"
                ),
            },
        )
        graph = _build(tmp_path)
        assert "runner.ts::build" in _inbound(graph, "ext.ts::safeguard", "references")

    def test_class_and_method_values(self, tmp_path: Path) -> None:
        _write(
            tmp_path,
            {
                "svc.ts": "export class FooService {}\n",
                "mod.ts": (
                    'import { FooService } from "./svc";\n'
                    "export class Panel {\n"
                    "  onClick() {}\n"
                    "  mount(el: any) { el.listen(this.onClick); }\n"
                    "}\n"
                    "export function providers() { return [FooService]; }\n"
                ),
            },
        )
        graph = _build(tmp_path)
        assert _inbound(graph, "svc.ts::FooService", "references") == {"mod.ts::providers"}
        assert _inbound(graph, "mod.ts::Panel::onClick", "references") == {
            "mod.ts::Panel::mount"
        }

    @pytest.mark.parametrize(
        "body",
        [
            # A local of the same name hides the function.
            "export function setup() { const handler = 1; register(handler); }\n",
            # So does a parameter.
            "export function setup(handler: any) { register(handler); }\n",
            # A string names nothing.
            'export function setup() { register("handler"); }\n',
            # A property on an untyped object is not the method of that name.
            "export function setup(cfg: any) { register(cfg.handler); }\n",
        ],
    )
    def test_negatives_produce_no_reference(self, tmp_path: Path, body: str) -> None:
        _write(
            tmp_path,
            {
                "lib.ts": "export function handler() {}\nexport class Store {\n  handler() {}\n}\n",
                "setup.ts": 'import { handler } from "./lib";\n' + body,
            },
        )
        graph = _build(tmp_path)
        assert not _edges_of_type(graph, "references")

    def test_a_call_stays_a_call(self, tmp_path: Path) -> None:
        _write(
            tmp_path,
            {
                "handler.ts": "export function handler() { return 1; }\n",
                "setup.ts": (
                    'import { handler } from "./handler";\n'
                    "export function setup() { register(handler()); }\n"
                ),
            },
        )
        graph = _build(tmp_path)
        assert _inbound(graph, "handler.ts::handler", "calls") == {"setup.ts::setup"}
        assert not _edges_of_type(graph, "references")

    def test_a_getter_handed_over_is_named(self, tmp_path: Path) -> None:
        _write(
            tmp_path,
            {
                "req.ts": "export class Req {\n  get method(): string { return 'x'; }\n}\n",
                "send.ts": (
                    'import { Req } from "./req";\n'
                    "export function send(req: Req) { return { m: req.method }; }\n"
                ),
            },
        )
        graph = _build(tmp_path)
        assert "send.ts::send" in _inbound(graph, "req.ts::Req::method", "references")

    def test_a_component_handed_over_is_named(self, tmp_path: Path) -> None:
        _write(
            tmp_path,
            {
                "Modal.svelte": "<script lang='ts'>let open = true;</script>\n<p>hi</p>\n",
                "show.ts": (
                    "import Dialog from './Modal.svelte';\n"
                    "export function show() { mount(Dialog, {}); }\n"
                ),
            },
        )
        graph = _build(tmp_path)
        assert _inbound(graph, "Modal.svelte::Modal", "references") == {"show.ts::show"}

    def test_a_constant_is_named_by_a_computed_key_a_type_and_a_dynamic_import(
        self, tmp_path: Path
    ) -> None:
        _write(
            tmp_path,
            {
                "keys.ts": "export const KEY = Symbol();\nexport const ALL = 'all';\n",
                "types.ts": (
                    'import type { ALL, KEY } from "./keys";\n'
                    "export interface Held { [KEY]: string }\n"
                    "export type Named = `on${typeof ALL}`;\n"
                ),
                "late.ts": (
                    'export async function late() {\n  const { ALL } = await import("./keys");\n'
                    "  return ALL;\n}\n"
                ),
            },
        )
        graph = _build(tmp_path)
        assert _inbound(graph, "keys.ts::KEY", "references") == {"types.ts::Held"}
        assert _inbound(graph, "keys.ts::ALL", "references") == {"types.ts::Named", "late.ts::late"}


class TestJavaScriptValueReferences:
    @pytest.mark.parametrize(
        ("body", "caller"),
        [
            ("function setup() { app.use(handler); }\n", "setup"),
            ("function setup() { return [handler]; }\n", "setup"),
            ("module.exports.handler = handler;\n", "__module__"),
            ("function View() { return <button onClick={handler} />; }\n", "View"),
        ],
    )
    def test_value_positions_reference_a_same_file_function(
        self, tmp_path: Path, body: str, caller: str
    ) -> None:
        _write(tmp_path, {"app.jsx": "function handler() {}\n" + body})
        graph = _build(tmp_path)
        assert _inbound(graph, "app.jsx::handler", "references") == {f"app.jsx::{caller}"}

    def test_a_shadowing_parameter_produces_no_reference(self, tmp_path: Path) -> None:
        _write(
            tmp_path,
            {"app.js": "function handler() {}\nfunction setup(handler) { app.use(handler); }\n"},
        )
        graph = _build(tmp_path)
        assert not _edges_of_type(graph, "references")


class TestModuleBindingReads:
    """A module-level ``const``/``let`` read in its own file is used, and not called."""

    @pytest.mark.parametrize(
        ("name", "source", "user"),
        [
            # Object shorthand, beside a callback that destructures the same name.
            (
                "id",
                "const id = arg('id');\nexport const cmd = make('d', { id }, ({ id }) => id);\n",
                "cmd",
            ),
            ("id", "const id = arg('id');\nexport default { id };\n", "__module__"),
            ("OP", "const OP = Z.enum;\nexport const opts = () => [{ value: OP.equals }];\n", "opts"),
            ("s3", "const s3 = new S3();\nexport async function put() { await s3.send(1); }\n", "put"),
            ("GT", "const GT = 62;\nexport function f(code: number) { return code === GT; }\n", "f"),
            ("_gen", "const _gen = make();\nexport type P = Params<typeof _gen>;\n", "P"),
            ("base", "const base = { a: 1 };\nexport const o = { ...base, b: 2 };\n", "o"),
            ("KEY", "const KEY = 'k';\nexport const o = { [KEY]: 1 };\n", "o"),
            ("NAME", "const NAME = 'n';\nexport const s = `hi ${NAME}`;\n", "s"),
            ("fmt", "const fmt = make();\nexport const out = [1].map(fmt);\n", "out"),
            ("_py", "const _py = make();\nexport const py = _py.pipe(1);\n", "py"),
            ("user$", "const user$ = new B();\nexport const get = () => user$;\n", "get"),
            ("DEF", "const DEF = 1;\nexport function f(n = DEF) { return n; }\n", "f"),
            # A read left of a same-named callback parameter, a shadowed read after it.
            ("id", "const id = arg('id');\nexport const r = run(id, (id) => id);\n", "r"),
        ],
    )
    def test_reads_reference_the_binding(
        self, tmp_path: Path, name: str, source: str, user: str
    ) -> None:
        _write(tmp_path, {"mod.ts": source})
        graph = _build(tmp_path)
        assert _inbound(graph, f"mod.ts::{name}", "references") == {f"mod.ts::{user}"}
        assert not _inbound(graph, f"mod.ts::{name}", "calls")

    @pytest.mark.parametrize(
        ("file", "name", "source", "user"),
        [
            (
                "view.tsx",
                "handler",
                "const handler = make();\nexport function V() { return <b onClick={handler} />; }\n",
                "V",
            ),
            ("regex.js", "ws", "const ws = make(1);\nexport const regex = { ws };\n", "regex"),
        ],
    )
    def test_jsx_props_and_javascript(
        self, tmp_path: Path, file: str, name: str, source: str, user: str
    ) -> None:
        _write(tmp_path, {file: source})
        graph = _build(tmp_path)
        assert _inbound(graph, f"{file}::{name}", "references") == {f"{file}::{user}"}

    @pytest.mark.parametrize(
        "source",
        [
            # A parameter or local of the name hides the binding.
            "const val = make();\nexport function f(val: number) { return val + 1; }\n",
            "const val = make();\nexport function f() { const val = 2; return val * 2; }\n",
            # A callback parameter hides it in the arrow body on the same line.
            "const val = make();\nexport const out = [1].map((val) => val);\n",
            # A write is not a read.
            "let val = make();\nexport function f() { val = 2; }\n",
            # Nor is setting a property on it.
            "const val = make();\nval.displayName = 'V';\nval['k'] = 1;\nexport { val };\n",
        ],
    )
    def test_shadowed_or_written_names_are_no_reference(
        self, tmp_path: Path, source: str
    ) -> None:
        _write(tmp_path, {"mod.ts": source})
        graph = _build(tmp_path)
        assert not _inbound(graph, "mod.ts::val", "references")

    def test_an_unreadable_source_keeps_a_same_line_binding(self, tmp_path: Path) -> None:
        """No bytes to read a column from: the callback parameter still hides the name."""
        from repowise.core.ingestion.call_receiver_typing import ReceiverTypingMixin

        typing = ReceiverTypingMixin.__new__(ReceiverTypingMixin)
        typing._init_receiver_typing_caches()
        typing._parsed_files = {}
        typing._source_text = {"mod.ts": "export const out = [1].map((val) => val);\n"}
        # The binding sits right of offset 5; with no bytes it must still count.
        assert not typing._bound_only_after("mod.ts", "typescript", "val", 1, 5)

    @pytest.mark.parametrize("newline", ["\n", "\r\n"])
    def test_same_line_rule_counts_columns_not_bytes(self, tmp_path: Path, newline: str) -> None:
        """CRLF line ends and non-ASCII text earlier on the line leave the column right."""
        lines = [f"// filler {n}" for n in range(30)] + [
            "const id = arg('id');",
            "const val = make();",
            "export const cmd = make('é—ü', { id }, ({ id }) => id);",
            "export const out = ['é—ü'].map((val) => val);",
        ]
        (tmp_path / "mod.ts").write_bytes((newline.join(lines) + newline).encode())
        graph = _build(tmp_path)
        assert _inbound(graph, "mod.ts::id", "references") == {"mod.ts::cmd"}
        assert not _inbound(graph, "mod.ts::val", "references")

    def test_a_class_read_through_a_member_keeps_its_calls(self, tmp_path: Path) -> None:
        """``Store.create()`` uses ``Store`` and still calls only ``Store.create``."""
        _write(
            tmp_path,
            {
                "mod.ts": (
                    "class Store {\n  static create() { return 1; }\n}\n"
                    "export function boot() { return Store.create(); }\n"
                )
            },
        )
        graph = _build(tmp_path)
        assert _inbound(graph, "mod.ts::Store::create", "calls") == {"mod.ts::boot"}
        assert _inbound(graph, "mod.ts::Store", "references") == {"mod.ts::boot"}
        assert not _inbound(graph, "mod.ts::Store", "calls")

    def test_other_languages_keep_bindings_out(self, tmp_path: Path) -> None:
        """Python reads still reach functions and classes only."""
        _write(tmp_path, {"mod.py": "LIMIT = 3\ndef f():\n    return g(LIMIT)\n"})
        graph = _build(tmp_path)
        assert not _inbound(graph, "mod.py::LIMIT", "references")


class TestPythonValueReferences:
    @pytest.mark.parametrize(
        ("body", "caller"),
        [
            ("def setup(bus):\n    bus.subscribe(callback=on_message)\n", "setup"),
            ("def setup(xs):\n    return list(map(on_message, xs))\n", "setup"),
            ('def setup():\n    return {"msg": on_message}\n', "setup"),
            ("def setup():\n    return [on_message]\n", "setup"),
            ("def setup():\n    return (on_message,)\n", "setup"),
            ("def setup():\n    return on_message\n", "setup"),
            ("def setup():\n    h = on_message\n    return h\n", "setup"),
            ("def setup(bus):\n    bus.subscribe(handlers.on_message)\n", "setup"),
        ],
    )
    def test_value_positions_reference_an_imported_function(
        self, tmp_path: Path, body: str, caller: str
    ) -> None:
        _write(
            tmp_path,
            {
                "handlers.py": "def on_message(m):\n    return m\n",
                "setup.py": "import handlers\nfrom handlers import on_message\n\n" + body,
            },
        )
        graph = _build(tmp_path)
        assert _inbound(graph, "handlers.py::on_message", "references") == {f"setup.py::{caller}"}
        assert not _inbound(graph, "handlers.py::on_message", "calls")

    def test_a_wildcard_import_still_reaches_its_names(self, tmp_path: Path) -> None:
        """The per-file name prefilter must not drop a name only ``*`` binds."""
        _write(
            tmp_path,
            {
                "handlers.py": "def on_message(m):\n    return m\n",
                "setup.py": "from handlers import *\n\ndef setup(bus):\n    bus.subscribe(on_message)\n",
            },
        )
        graph = _build(tmp_path)
        assert _inbound(graph, "handlers.py::on_message", "references") == {"setup.py::setup"}

    def test_class_and_bound_method_values(self, tmp_path: Path) -> None:
        _write(
            tmp_path,
            {
                "app.py": (
                    "class NotFound(Exception):\n    pass\n\n"
                    "class Panel:\n"
                    "    def on_click(self):\n        pass\n\n"
                    "    def mount(self, el):\n        el.listen(self.on_click)\n\n"
                    "def setup(app):\n    app.register_error_handler(404, NotFound)\n"
                ),
            },
        )
        graph = _build(tmp_path)
        assert _inbound(graph, "app.py::NotFound", "references") == {"app.py::setup"}
        assert _inbound(graph, "app.py::Panel::on_click", "references") == {"app.py::Panel::mount"}

    @pytest.mark.parametrize(
        "body",
        [
            "def setup(on_message):\n    register(on_message)\n",
            "def setup():\n    on_message = 1\n    register(on_message)\n",
            'def setup():\n    register("on_message")\n',
            "def setup(cfg):\n    register(cfg.on_message)\n",
        ],
    )
    def test_negatives_produce_no_reference(self, tmp_path: Path, body: str) -> None:
        _write(
            tmp_path,
            {
                "lib.py": (
                    "def on_message(m):\n    return m\n\n"
                    "class Store:\n    def on_message(self):\n        pass\n"
                ),
                "setup.py": "from lib import on_message\n\n" + body,
            },
        )
        graph = _build(tmp_path)
        assert not _edges_of_type(graph, "references")

    def test_a_call_stays_a_call(self, tmp_path: Path) -> None:
        _write(
            tmp_path,
            {
                "lib.py": "def on_message(m):\n    return m\n",
                "setup.py": (
                    "from lib import on_message\n\n"
                    "def setup():\n    register(on_message(1))\n"
                ),
            },
        )
        graph = _build(tmp_path)
        assert _inbound(graph, "lib.py::on_message", "calls") == {"setup.py::setup"}
        assert not _edges_of_type(graph, "references")

    def test_a_class_declared_in_a_block_of_the_module(self, tmp_path: Path) -> None:
        body = (
            "if (!window.Observer) {\n  class Shim {}\n"
            "  Object.defineProperty(window, 'Observer', { value: Shim });\n}\n"
        )
        _write(tmp_path, {"setup.ts": body})
        graph = _build(tmp_path)
        assert _inbound(graph, "setup.ts::Shim", "references") == {"setup.ts::__module__"}

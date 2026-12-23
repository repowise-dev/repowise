"""What the receiver-type scan reads off a function body, and what it refuses.

The refusals matter more than the matches. Every wrong type this scan returns
is a wrong edge the resolver's validator has to catch.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from repowise.core.ingestion.languages.receiver_types import (
    IMPLICIT_FIELD_LANGUAGES,
    RECEIVER_TYPE_LANGUAGES,
    CallAssignment,
    external_type_name,
    holds_function,
    scan_call_assignments,
    scan_declarations,
    types_by_class,
    types_in_span,
    unwrapped_names_in_span,
)


def declared_types(body: str, language: str) -> dict[str, str | None]:
    """The two halves composed over a whole body, which is what a caller sees."""
    return types_in_span(scan_declarations(body, language), 1, 10_000)


def fields(source: str, language: str, methods: list[tuple[int, int]]) -> dict[str, str | None]:
    """One class spanning the whole text, with *methods* as its bodies."""
    lines = source.count("\n") + 1
    return types_by_class(
        scan_declarations(source, language), {"f.cs::C": (1, lines)}, methods, language
    ).get("f.cs::C", {})


@pytest.mark.parametrize(
    "language, declaration, name",
    [
        ("vbnet", "Public Cb As Action", "Cb"),
        ("vbnet", "Public Convert aS fUnC(oF Integer, String)", "convert"),
        ("vbnet", "Public Convert As Func(Of Integer,\n    String)", "Convert"),
        ("vbnet", "Public Cb As EventHandler", "Cb"),
        ("vbnet", "Public Event Changed(sender As Object)", "Changed"),
        ("pascal", "property OnClick: TNotifyEvent read FOnClick;", "OnClick"),
        ("pascal", "property OnClick { don't inline }: TNotifyEvent read FOnClick;", "OnClick"),
        ("pascal", "PrOpErTy Callback: tthreadmethod ReAd FCallback;", "CALLBACK"),
        ("pascal", "Callback: procedure of object;", "Callback"),
    ],
)
def test_holds_function_recognizes_callable_members(
    language: str, declaration: str, name: str
) -> None:
    assert holds_function(declaration, name, language)


@pytest.mark.parametrize(
    "language, declaration, name",
    [
        ("vbnet", "Public Count As Integer", "Count"),
        ("pascal", "property Items: TStringList read FItems;", "Items"),
        ("pascal", "property Signal: TSimpleEvent read FSignal;", "Signal"),
        ("pascal", "'property OnClick: TNotifyEvent read FOnClick;'", "OnClick"),
    ],
)
def test_holds_function_refuses_ordinary_members(
    language: str, declaration: str, name: str
) -> None:
    assert not holds_function(declaration, name, language)


class TestJavaShapes:
    def test_parameter(self) -> None:
        body = "void run(CacheContext context, int n) { context.original(); }"
        assert declared_types(body, "java")["context"] == "CacheContext"

    def test_local_with_initialiser(self) -> None:
        body = "void run() { LocalCache cache = build(); cache.put(k); }"
        assert declared_types(body, "java")["cache"] == "LocalCache"

    def test_bare_local(self) -> None:
        assert declared_types("void run() { TimerWheel wheel; }", "java")["wheel"] == "TimerWheel"

    def test_var_from_constructor(self) -> None:
        body = "void run() { var buffer = new BoundedBuffer(); }"
        assert declared_types(body, "java")["buffer"] == "BoundedBuffer"

    def test_enhanced_for(self) -> None:
        body = "void run() { for (Node n : nodes) { n.getValue(); } }"
        assert declared_types(body, "java")["n"] == "Node"

    def test_catch_binding(self) -> None:
        body = "void run() { try { go(); } catch (LoadException e) { e.report(); } }"
        assert declared_types(body, "java")["e"] == "LoadException"

    def test_type_arguments_are_stripped(self) -> None:
        body = "void run(AsyncCache<Int, Int> cache) { }"
        assert declared_types(body, "java")["cache"] == "AsyncCache"

    def test_nested_type_arguments(self) -> None:
        body = "void run(Registry<Map<String, Int>> registry) { }"
        assert declared_types(body, "java")["registry"] == "Registry"

    def test_type_arguments_nested_three_deep_are_a_stated_ceiling(self) -> None:
        """Two levels is what the pattern balances; a third yields no type.

        Deliberate. A deeper group would need a real bracket matcher, and
        failing to type a name costs an edge, never a wrong one.
        """
        body = "void run(Registry<Map<String, List<Int>>> registry) { }"
        assert "registry" not in declared_types(body, "java")

    def test_a_lowercase_package_qualifier_is_a_stated_ceiling(self) -> None:
        """A fully-qualified declaration is not matched, and that is measured.

        Admitting one means the type may start lowercase, which costs ~40% of
        the scan's time on a Java-heavy repo and bought six edges on caffeine.
        An uppercase qualifier — C#'s ``Ns.Type x`` — is still matched.
        """
        body = "void run(com.example.cache.Ticker ticker) { }"
        assert "ticker" not in declared_types(body, "java")


class TestCsharpShapes:
    def test_parameter(self) -> None:
        body = "public void Invoke(IOcelotLoggerFactory factory) { }"
        assert declared_types(body, "csharp")["factory"] == "IOcelotLoggerFactory"

    def test_var_from_constructor(self) -> None:
        body = "public void Go() { var builder = new DownstreamRouteBuilder(); }"
        assert declared_types(body, "csharp")["builder"] == "DownstreamRouteBuilder"

    def test_namespace_qualified_local(self) -> None:
        body = "public void Go() { Ocelot.Configuration.Route route = null; }"
        assert declared_types(body, "csharp")["route"] == "Route"

    def test_pattern_match_binding(self) -> None:
        body = "public void Go() { if (thing is Placeholder p) { p.Name(); } }"
        assert declared_types(body, "csharp")["p"] == "Placeholder"

    def test_pascal_case_properties_and_fields_are_class_scope(self) -> None:
        source = (
            "class V {\n"
            "    public TrackingCollection<Rule> Rules { get; } = new();\n"
            "    protected Box? Current { private set; get; }\n"
            "    public Box Shown => _box;\n"
            "    internal readonly ICircuitController<int> BreakerController;\n"
            "    void Run() { }\n"
            "}"
        )
        assert fields(source, "csharp", [(6, 6)]) == {
            "Rules": "TrackingCollection`1",
            "Current": "Box",
            "Shown": "Box",
            "BreakerController": "ICircuitController`1",
        }

    def test_a_type_or_method_header_declares_no_member(self) -> None:
        source = (
            "class V : Base {\n"
            "    public Box Make(int n) => new Box();\n"
            "    public Result Check { get { return Ok; } }\n"
            "    bool Same(Box a) => a == Other;\n"
            "}"
        )
        assert fields(source, "csharp", []) == {"Check": "Result"}

    def test_title_case_words_mid_line_declare_no_member(self) -> None:
        source = (
            "class V {\n"
            '    private const string Label = "Order Items;";\n'
            "    int Area(Shape s) => s switch { Circle C => 1, _ => 0 };\n"
            "}"
        )
        assert fields(source, "csharp", []) == {}


class TestPythonShapes:
    """Python annotates after the name and constructs without a keyword.

    Neither shape is ``T name``, so nothing the C family matches applies here.
    """

    def test_annotated_parameter(self) -> None:
        body = "def run(self, crawler: Crawler):\n    crawler.stop()"
        assert declared_types(body, "python")["crawler"] == "Crawler"

    def test_annotated_assignment(self) -> None:
        body = "def run():\n    record: LogRecord = caplog.records[0]"
        assert declared_types(body, "python")["record"] == "LogRecord"

    def test_construction(self) -> None:
        body = "def run():\n    graph = DependencyGraph()\n    graph.add_arc(x)"
        assert declared_types(body, "python")["graph"] == "DependencyGraph"

    def test_a_parameter_in_a_multi_line_signature(self) -> None:
        body = "def run(\n    self,\n    jar: CookieJar,\n): ..."
        assert declared_types(body, "python")["jar"] == "CookieJar"


class TestPythonRefusals:
    """Prose is the false-positive source the C-family shape never had."""

    def test_a_docstring_is_not_a_declaration(self) -> None:
        """``context: The caller`` reads as an annotation until docstrings go."""
        body = '''def run():
    """Do the thing.

    Args:
        context: Crawler that owns this run.
    """
    context.stop()'''
        assert "context" not in declared_types(body, "python")

    def test_a_hash_comment_is_not_a_declaration(self) -> None:
        body = "def run():\n    # loader: SpiderLoader once lived here\n    pass"
        assert declared_types(body, "python") == {}

    def test_a_generic_annotation_is_refused(self) -> None:
        """``x: Optional[Crawler]`` is an Optional, not a Crawler.

        Unwrapping the payload would type ``x`` as something it provably is
        not, and the validator would happily accept the result.
        """
        body = "def run(a: Optional[Crawler], b: list[Spider]):\n    a.stop()"
        types = declared_types(body, "python")
        assert "a" not in types
        assert "b" not in types

    def test_a_factory_call_is_not_a_construction(self) -> None:
        """``x = Foo.bar()`` calls a class; it does not build a ``Foo``."""
        body = "def run():\n    result = GroupResult.restore(id)\n    result.get()"
        assert "result" not in declared_types(body, "python")

    def test_a_keyword_argument_is_not_a_construction(self) -> None:
        """``f(logger=Emitter())`` binds a parameter of ``f``, not a local.

        Read as a declaration it answers for a ``logger`` that came from
        somewhere else, which is a wrong edge rather than a missed one. The C
        family never had this shape because its equivalent needs ``var``.
        """
        body = "def run():\n    logger = get_logger()\n    dispatch(logger=Emitter())"
        assert declared_types(body, "python") == {}

    def test_a_lowercase_callee_is_not_a_construction(self) -> None:
        body = "def run():\n    spider = build_spider()\n    spider.crawl()"
        assert declared_types(body, "python") == {}

    def test_two_types_for_one_name_yields_neither(self) -> None:
        body = "def run():\n    thing = Crawler()\n    thing = SpiderLoader()"
        assert declared_types(body, "python") == {"thing": None}

    @pytest.mark.parametrize(
        "body",
        [
            "def run(s: Shape):\n    if s:\n        s.name = 1\n    s.draw()",
            "def run(s: Shape):\n    if s: s.name = 1\n    s.draw()",
            "def run(s: Shape):\n    with s:\n        s.name = 1",
            "def run(self, s: Shape):\n    for a in s:\n        self.x = a",
            "def run(s: Shape, xs):\n    xs.sort(key=lambda s: s.name)",
            "def run(s: Shape, xs):\n    xs.sort(key=lambda a, s: s.name)",
            "def run(s: Shape, conf):\n    return {s: conf.value, 1: 2}",
            "def run(s: Shape, conf):\n    return {\n        s: conf.value,\n    }",
            'def run(s: Shape):\n    return {s: "Name", 1: 2}',
            "def run(s: Shape, xs):\n    return xs[s:xs.end]",
            "def run(s: Shape, xs):\n    return xs[\n        s:xs.end\n    ]",
            "def run(s: Shape, key=lambda s: s.name):\n    s.draw()",
            "def run(s: Shape, xs=TABLE[s:conf.end]):\n    s.draw()",
        ],
    )
    def test_a_colon_that_annotates_nothing_leaves_the_parameters_type(self, body: str) -> None:
        assert declared_types(body, "python")["s"] == "Shape"

    @pytest.mark.parametrize(
        "body",
        [
            "def run(s: shapes.Shape):\n    s.draw()",
            "async def run(\n    a=(1, \")\"),\n    *,\n    s: shapes.Shape = None,\n):\n    s.draw()",
            "def run(key=lambda a: a.b, s: shapes.Shape = None):\n    s.draw()",
            "def run[T](s: shapes.Shape) -> T:\n    s.draw()",
            "def run():\n    s: shapes.Shape = make()\n    s.draw()",
            "x = broken(\n\ndef run(s: shapes.Shape):\n    s.draw()",
        ],
    )
    def test_a_dotted_annotation_is_read_where_one_can_stand(self, body: str) -> None:
        assert declared_types(body, "python")["s"] == "shapes.Shape"

    def test_python_never_reaches_class_scope(self) -> None:
        """A Python field is written ``self.foo``, so no bare receiver names one.

        The declaration is still found — it is the resolver that declines to
        ask class scope for a language whose fields are always qualified.
        """
        assert "python" not in IMPLICIT_FIELD_LANGUAGES


class TestRefusals:
    def test_a_member_type_of_a_builtin_is_refused(self) -> None:
        """``Map.Entry`` bare-names to ``Entry``, which some repo class has.

        Discarding a qualifier is right when it is a package and wrong when it
        is a type. A builtin head is the case that can be told apart, and it
        produced real wrong edges before this rule existed.
        """
        body = "void run() { Map.Entry<Object, Object> entry = it.next(); }"
        assert external_type_name(declared_types(body, "java")["entry"]) == "Map.Entry"

    def test_builtin_types_are_refused(self) -> None:
        """Kept only as an external mark, which types nothing and refuses the call."""
        body = "void run(String name, Object value) { }"
        types = declared_types(body, "java")
        assert {name: external_type_name(t) for name, t in types.items()} == {
            "name": "String",
            "value": "Object",
        }

    def test_single_letter_type_parameter_is_refused(self) -> None:
        body = "<T> void run(T item) { item.hash(); }"
        assert "item" not in declared_types(body, "java")

    def test_two_types_for_one_name_yields_neither(self) -> None:
        """And the name stays in the scope, mapped to nothing.

        A caller has to tell "this scope never mentions the name" from "this
        scope mentions it and has no answer", because only the first may fall
        through to a wider scope. Both types here are deliberately repo-shaped:
        with builtins this case never reaches the conflict at all.
        """
        body = "void run() { CacheLoader source = a(); if (x) { NodeFactory source = b(); } }"
        assert declared_types(body, "java") == {"source": None}

    def test_a_cast_is_not_a_declaration(self) -> None:
        assert declared_types("void run() { var n = (Node) raw; }", "java") == {}

    def test_a_qualified_constant_argument_is_not_a_declaration(self) -> None:
        assert declared_types("void run() { call(Config.DEFAULT, other); }", "java") == {}

    def test_a_declaration_in_a_line_comment_is_ignored(self) -> None:
        assert declared_types("void run() { // a Node node; once lived here\n }", "java") == {}

    def test_an_unregistered_language_yields_nothing(self) -> None:
        # Ruby rather than Kotlin: Kotlin registered its shapes and now types
        # `w: TimerWheel`. Ruby is one of the languages P8 left unattempted,
        # and it annotates nothing to begin with.
        body = "def run(w)\n  w.tick\nend"
        assert declared_types(body, "ruby") == {}


class TestKotlinShapes:
    """Kotlin annotates after the name, and one shape reaches almost all of it.

    A typed `val`, a typed `var`, a function parameter and a primary
    constructor's property are all `name: Type`, which is why there is one
    annotation pattern here rather than four. Measured over ktor and exposed,
    it is 6,291 typed `val`s, 1,242 `var`s and roughly 8,800 parameters,
    against 1,183 for the construction shape.
    """

    def test_a_typed_val(self) -> None:
        body = "fun run() {\n    val ctx: PipelineContext = call.context\n}"
        assert declared_types(body, "kotlin")["ctx"] == "PipelineContext"

    def test_a_typed_var(self) -> None:
        body = "fun run() {\n    var engine: HttpEngine = make()\n}"
        assert declared_types(body, "kotlin")["engine"] == "HttpEngine"

    def test_a_parameter(self) -> None:
        body = "fun handle(call: ApplicationCall, n: Int) { call.respond() }"
        assert declared_types(body, "kotlin")["call"] == "ApplicationCall"

    def test_a_parameter_in_a_multi_line_signature(self) -> None:
        body = "fun handle(\n    request: HttpRequest,\n    n: Int,\n) { }"
        assert declared_types(body, "kotlin")["request"] == "HttpRequest"

    def test_a_primary_constructor_property(self) -> None:
        body = "class Server(private val config: ServerConfig) { }"
        assert declared_types(body, "kotlin")["config"] == "ServerConfig"

    def test_a_construction(self) -> None:
        body = "fun run() {\n    val registry = PluginRegistry()\n}"
        assert declared_types(body, "kotlin")["registry"] == "PluginRegistry"

    def test_a_nullable_type_keeps_its_type(self) -> None:
        """``Foo?`` is still a ``Foo`` at the call site, and it is 15% of
        ktor's typed declarations. Refusing it refuses a correct answer."""
        body = "fun run() {\n    val timeout: Duration? = null\n}"
        assert declared_types(body, "kotlin")["timeout"] == "Duration"

    def test_a_generic_keeps_its_outer_type(self) -> None:
        """The reverse of Python's rule, for the same reason spelled
        backwards: Kotlin's ``Column<T>`` *is* a ``Column``, where Python's
        ``Optional[T]`` is not a ``T``."""
        body = "fun run(column: Column<String>) { }"
        assert declared_types(body, "kotlin")["column"] == "Column"


class TestKotlinRefusals:
    def test_a_builtin_generic_is_marked_external(self) -> None:
        """``List<Header>`` bares to ``List``, marked a builtin: the value is a
        List and not a Header, so only a repo extension on ``List`` answers."""
        body = "fun run() {\n    val items: List<Header> = call.headers\n}"
        assert external_type_name(declared_types(body, "kotlin")["items"]) == "List"

    def test_a_named_argument_is_not_a_declaration(self) -> None:
        """Kotlin spells a named argument with ``=``, which is why the
        construction shape is anchored to ``val``/``var`` rather than to the
        start of a statement as Python's is."""
        body = "fun run() {\n    dispatch(logger = Emitter())\n}"
        assert declared_types(body, "kotlin") == {}

    def test_a_factory_call_is_not_a_construction(self) -> None:
        """``Store.of(call)`` is a call on a class. Reading the qualifier's
        last segment types ``cache`` as ``of``, which it briefly did."""
        body = "fun run() {\n    val cache = Store.of(call)\n}"
        assert "cache" not in declared_types(body, "kotlin")

    def test_an_annotation_use_site_target_is_not_a_declaration(self) -> None:
        """``@get:JvmName("x")`` reads as ``get: JvmName``. ``(`` is kept out
        of the closer set precisely to refuse it."""
        body = 'class C {\n    @get:JvmName("x")\n    fun f() { }\n}'
        assert declared_types(body, "kotlin") == {}

    def test_a_builtin_type_is_marked_external(self) -> None:
        types = declared_types("fun run(name: String, n: Int) { }", "kotlin")
        assert {name: external_type_name(t) for name, t in types.items()} == {
            "name": "String",
            "n": "Int",
        }

    def test_a_declaration_in_a_line_comment_is_ignored(self) -> None:
        body = "fun run() { // a val node: Node once lived here\n }"
        assert declared_types(body, "kotlin") == {}

    def test_a_supertype_clause_is_not_a_declaration(self) -> None:
        """Kotlin spells inheritance with the same colon. The name group being
        lowercase-anchored is all that separates the two."""
        assert declared_types("class Server : BaseServer() { }", "kotlin") == {}

    def test_kotlin_reaches_class_scope(self) -> None:
        """Unlike Python's, a Kotlin property is named with no qualifier, so a
        class-scope declaration can answer for a bare receiver. It earned 56 of
        ktor's 1,349 gained edges — small, and measured rather than assumed."""
        assert "kotlin" in IMPLICIT_FIELD_LANGUAGES

    def test_a_class_scope_property_is_a_field(self) -> None:
        source = (
            "class C {\n    private val logger: Logger = make()\n"
            "    fun f() {\n        logger.debug()\n    }\n}"
        )
        assert fields(source, "kotlin", [(3, 5)])["logger"] == "Logger"

    def test_a_local_is_not_a_field(self) -> None:
        source = "class C {\n    fun f() {\n        val local: Logger = make()\n    }\n}"
        assert "local" not in fields(source, "kotlin", [(2, 4)])

    def test_a_chained_construction_types_nothing(self) -> None:
        """``val x = Builder().build()`` makes ``x`` whatever ``build()``
        returns, so typing it as a ``Builder`` is a wrong answer rather than a
        missing one. ``_PY_CONSTRUCTED`` still has this shape; moving Python is
        its own measured change."""
        body = "fun f() {\n    val x = Builder().build()\n}"
        assert declared_types(body, "kotlin") == {}

    def test_a_nested_argument_chain_is_a_stated_ceiling(self) -> None:
        """``[^()]*`` cannot cross a nested call, so this one is still typed.
        The same direction of error as before the guard, not a new one."""
        body = "fun f() {\n    val x = Builder(g(1)).build()\n}"
        assert declared_types(body, "kotlin")["x"] == "Builder"

    def test_a_kdoc_block_comment_is_not_a_declaration(self) -> None:
        """KDoc writes ``@param connection: Store``, which is exactly Kotlin's
        declaration shape -- unlike javadoc's ``@param connection the Store``,
        which is not the C family's. Kotlin needs a block strip where Java does
        not, and this fabricated a type from prose before it had one."""
        body = "/**\n * @param connection: Store\n */\nfun run() { }"
        assert declared_types(body, "kotlin") == {}

    def test_the_java_scan_does_not_need_the_block_strip(self) -> None:
        """The asymmetry is in the shapes, not the languages. Measured on the
        same text, so the Kotlin-only table is a decision rather than an
        oversight."""
        body = "/**\n * @param connection the Store connection\n */\nvoid run() { }"
        assert declared_types(body, "java") == {}


class TestKotlinDelegation:
    def test_a_delegated_property_is_typed(self) -> None:
        """``by`` closes a declaration as well as punctuation does, and without
        it the whole ``by lazy`` idiom types nothing."""
        body = "fun f() {\n    val cache: Store by lazy { make() }\n}"
        assert declared_types(body, "kotlin")["cache"] == "Store"


class TestKotlinFieldScope:
    def test_a_constructor_parameter_with_a_default_is_not_a_field(self) -> None:
        """It closes on ``=`` at class scope exactly as a property does, and it
        is not a property at all -- no ``val``/``var``, so no method body can
        name it. The captured keyword is what tells the two apart."""
        source = (
            "class C(port: Int, timeout: Duration = Duration.seconds(5)) {\n"
            "    fun run() { timeout.toString() }\n}"
        )
        assert "timeout" not in fields(source, "kotlin", [(2, 2)])

    def test_a_constructor_property_with_a_default_is_still_read(self) -> None:
        """The guard must not take the real property beside it."""
        source = (
            "class C {\n    private var timeout: Duration = Duration.seconds(5)\n"
            "    fun run() { timeout.toString() }\n}"
        )
        assert fields(source, "kotlin", [(3, 3)])["timeout"] == "Duration"

    def test_a_parameter_is_never_a_field(self) -> None:
        """A `fun` parameter carries no keyword either, so class scope drops it
        whatever punctuation follows."""
        source = "class C {\n    fun run(timeout: Duration = d) { }\n}"
        assert fields(source, "kotlin", []) == {}

    def test_an_injected_constructor_property_is_a_field(self) -> None:
        """The Hilt shape: each property closes on `,` or `)`, not `=`."""
        source = (
            "class Repo @Inject constructor(\n    private val api: Api,\n"
            "    val dao: Dao\n) {\n    fun f() { api.get() }\n}"
        )
        found = fields(source, "kotlin", [(5, 5)])
        assert (found["api"], found["dao"]) == ("Api", "Dao")

    def test_a_one_line_constructor_property_is_a_field(self) -> None:
        source = "class Repo(private val api: Api) {\n    fun f() { api.get() }\n}"
        assert fields(source, "kotlin", [(2, 2)])["api"] == "Api"

    def test_a_plain_constructor_parameter_is_not_a_field(self) -> None:
        source = "class Repo(api: Api, other: Dao) {\n    fun f() { }\n}"
        assert fields(source, "kotlin", [(2, 2)]) == {}

    def test_an_uninitialised_property_is_a_field(self) -> None:
        source = "abstract class Repo {\n    abstract val api: Api\n}"
        assert fields(source, "kotlin", [])["api"] == "Api"


class TestSwiftShapes:
    """Swift annotates after the name, and one shape reaches 88% of it.

    Measured over swift-nio and Alamofire: 4,001 single-name parameters, 2,876
    stored properties, 2,104 `var`s, 1,356 underscore-label parameters, 1,304
    `let`s and 736 two-name-label parameters are all `name: Type`.
    """

    def test_a_typed_let(self) -> None:
        body = "func run() {\n    let ctx: ChannelContext = loop.context\n}"
        assert declared_types(body, "swift")["ctx"] == "ChannelContext"

    def test_a_typed_var(self) -> None:
        body = "func run() {\n    var channel: ServerChannel = make()\n}"
        assert declared_types(body, "swift")["channel"] == "ServerChannel"

    def test_a_plain_parameter(self) -> None:
        body = "func handle(request: HTTPRequest) { request.body() }"
        assert declared_types(body, "swift")["request"] == "HTTPRequest"

    def test_an_underscore_label_names_the_second_identifier(self) -> None:
        body = "func handle(_ request: HTTPRequest) { request.body() }"
        assert declared_types(body, "swift")["request"] == "HTTPRequest"

    def test_a_two_name_label_names_the_second_identifier(self) -> None:
        """The declared name is `loop`, not `on`. A pattern anchored at `(` or
        `,` takes the label and is wrong 736 times over the two repos; taking
        the identifier adjacent to the colon is right in all three spellings
        with no branch on any of them."""
        body = "func handle(on loop: EventLoop) { loop.execute() }"
        types = declared_types(body, "swift")
        assert types["loop"] == "EventLoop"
        assert "on" not in types

    def test_a_construction(self) -> None:
        body = "func run() {\n    let body = ResponseBody(request)\n}"
        assert declared_types(body, "swift")["body"] == "ResponseBody"

    def test_an_opaque_type_keeps_its_type(self) -> None:
        """`some Foo` is a `Foo` at the call site, as `any Foo` is."""
        body = "func run() {\n    let opaque: some Renderer = make()\n}"
        assert declared_types(body, "swift")["opaque"] == "Renderer"

    def test_an_optional_keeps_its_type(self) -> None:
        body = "func run() {\n    var channel: ServerChannel? = nil\n}"
        assert declared_types(body, "swift")["channel"] == "ServerChannel"

    def test_an_implicitly_unwrapped_optional_keeps_its_type(self) -> None:
        body = "func run() {\n    let session: Session! = current\n}"
        assert declared_types(body, "swift")["session"] == "Session"


class TestSwiftRefusals:
    def test_an_array_types_nothing(self) -> None:
        """The value is an Array of Header, not a Header. The type token starts
        with `[`, so it matches nothing rather than matching wrongly."""
        body = "func run() {\n    let items: [Header] = request.headers\n}"
        assert "items" not in declared_types(body, "swift")

    def test_a_dictionary_types_nothing(self) -> None:
        """`]` is kept out of the closer set precisely so the inner `k: V` of a
        dictionary type cannot close on it."""
        body = "func run() {\n    let lookup: [String: Header] = request.map\n}"
        assert declared_types(body, "swift") == {}

    def test_a_factory_call_is_not_a_construction(self) -> None:
        body = "func run() {\n    let cache = Store.shared(request)\n}"
        assert "cache" not in declared_types(body, "swift")

    def test_a_chained_construction_types_nothing(self) -> None:
        body = "func run() {\n    let x = Builder().build()\n}"
        assert declared_types(body, "swift") == {}

    def test_a_doc_comment_parameter_is_not_a_declaration(self) -> None:
        """swift-nio carries 18,722 `///` lines and 331 `- Parameter Name:`
        ones, which read exactly like `name: Type`. `///` starts with `//`, so
        one line-comment pattern covers them; Swift needs no block strip, since
        genuine `/* */` runs are 15 in swift-nio and 2 in Alamofire."""
        body = "/// - Parameter Handler: the RequestHandler to use\nfunc run() { }"
        assert declared_types(body, "swift") == {}

    def test_an_initialiser_parameter_is_not_a_field(self) -> None:
        """It sits at type scope and closes on `=` exactly as a stored property
        does, and it is a parameter. The captured keyword is what refuses it."""
        source = (
            "class C {\n    init(timeout: Duration = .seconds(5)) { }\n"
            "    func run() { timeout.tick() }\n}"
        )
        assert "timeout" not in fields(source, "swift", [(2, 2), (3, 3)])

    def test_a_stored_property_is_a_field(self) -> None:
        source = (
            "class C {\n    private let logger: Logger = Logger()\n"
            "    func run() {\n        logger.debug()\n    }\n}"
        )
        assert fields(source, "swift", [(3, 5)])["logger"] == "Logger"

    def test_an_init_assigned_stored_property_is_a_field(self) -> None:
        """`let api: Api` has no initialiser; `init` assigns it, so it ends its line."""
        source = (
            "final class Repo {\n    private let api: Api\n"
            "    init(api: Api) { self.api = api }\n    func run() { api.get() }\n}"
        )
        assert fields(source, "swift", [(4, 4)]) == {"api": "Api"}

    def test_a_computed_property_is_a_field(self) -> None:
        source = "class C {\n    var store: Store { Store.shared }\n}"
        assert fields(source, "swift", [])["store"] == "Store"


class TestDartShapes:
    def test_a_typed_local(self) -> None:
        assert declared_types("void f() {\n  Cache cache = make();\n}", "dart")["cache"] == "Cache"

    def test_a_parameter_and_a_named_parameter(self) -> None:
        types = declared_types("void f(Api api, {required Dao dao}) { }", "dart")
        assert (types["api"], types["dao"]) == ("Api", "Dao")

    def test_a_nullable_type_keeps_its_type(self) -> None:
        assert declared_types("void f() {\n  Api? api;\n}", "dart")["api"] == "Api"

    @pytest.mark.parametrize(
        "line",
        ["final store = Store();", "var store = new Store();", "const store = Store<A>();"],
    )
    def test_a_construction(self, line: str) -> None:
        assert declared_types(f"void f() {{\n  {line}\n}}", "dart")["store"] == "Store"

    def test_a_cascade_is_still_the_constructed_type(self) -> None:
        body = "void f() {\n  final paint = Paint()..color = c;\n}"
        assert declared_types(body, "dart")["paint"] == "Paint"

    @pytest.mark.parametrize(
        "line", ["final x = Builder().build();", "final x = Store.instance();"]
    )
    def test_a_chain_or_static_call_types_nothing(self, line: str) -> None:
        assert declared_types(f"void f() {{\n  {line}\n}}", "dart") == {}

    def test_a_doc_comment_is_not_a_declaration(self) -> None:
        body = "/// Returns Foo instance;\n/* Bar other; */\nvoid f() { }"
        assert declared_types(body, "dart") == {}

    def test_dart_reaches_class_scope(self) -> None:
        assert "dart" in IMPLICIT_FIELD_LANGUAGES


class TestDartFieldScope:
    def test_fields_and_initialising_formals(self) -> None:
        """`this.api` spells no type; the field it assigns types `api`."""
        source = (
            "class Repo {\n  final Api api;\n  Dao? _dao;\n  final _store = Store();\n"
            "  Repo(this.api, Dao dao, {Other other}) : _dao = dao;\n"
            "  void load() { api.fetch(); }\n}"
        )
        assert fields(source, "dart", [(6, 6)]) == {"api": "Api", "_dao": "Dao", "_store": "Store"}

    def test_a_method_local_is_not_a_field(self) -> None:
        source = "class C {\n  void f() {\n    final s = Store();\n  }\n}"
        assert fields(source, "dart", [(2, 4)]) == {}

    def test_a_defaulted_constructor_parameter_is_not_a_field(self) -> None:
        """A constructor is no symbol, so `{Dao d = const Dao()}` closes on `=`
        at class scope exactly as a field does. Being inside parentheses is
        what refuses it."""
        source = (
            "class Repo {\n  final Api api;\n  Repo(this.api, {Dao d = const Dao()});\n"
            "  void a() { d.read(); }\n}"
        )
        assert fields(source, "dart", [(4, 4)]) == {"api": "Api"}


class TestGoShapes:
    """Go writes ``name T``, which is the reverse of every other shape here.

    The receiver a method is declared on is the largest share of the reachable
    population — 56.5% over five Go repos — and it needs no scope of its own,
    because a function symbol's span starts at its ``func`` line.
    """

    def test_a_methods_own_receiver(self) -> None:
        body = "func (s *Server) handle() { s.route() }"
        assert declared_types(body, "go")["s"] == "Server"

    def test_a_value_receiver(self) -> None:
        body = "func (c Config) apply() { c.merge() }"
        assert declared_types(body, "go")["c"] == "Config"

    def test_a_parameter(self) -> None:
        body = "func run(d *Detector, n int) { d.Detect() }"
        assert declared_types(body, "go")["d"] == "Detector"

    def test_a_named_return(self) -> None:
        body = "func build() (out *Report, err error) { out.Write() }"
        assert declared_types(body, "go")["out"] == "Report"

    def test_a_composite_literal(self) -> None:
        assert declared_types("func f() { r := Rule{} ; r.Match() }", "go")["r"] == "Rule"

    def test_an_addressed_composite_literal(self) -> None:
        assert declared_types("func f() { r := &Rule{} }", "go")["r"] == "Rule"

    def test_a_qualified_composite_literal_keeps_the_bare_name(self) -> None:
        assert declared_types("func f() { a := config.Allowlist{} }", "go")["a"] == "Allowlist"

    def test_a_type_assertion(self) -> None:
        assert declared_types("func f() { w, ok := r.(*Writer) }", "go")["w"] == "Writer"

    def test_a_var_declaration(self) -> None:
        assert declared_types("func f() { var vc ViperConfig }", "go")["vc"] == "ViperConfig"

    def test_an_unexported_type_is_admitted(self) -> None:
        """A private method hangs off an unexported type, so refusing one on
        case would refuse most of what this mechanism exists to reach."""
        assert declared_types("func (s *startEnd) add() { }", "go")["s"] == "startEnd"

    def test_a_predeclared_type_is_refused(self) -> None:
        """Admitting a lowercase type is only safe because these are dropped."""
        assert declared_types("func f(name string, n int) { }", "go") == {}

    def test_a_constructor_call_names_no_type(self) -> None:
        """``x := NewFoo()`` types ``x`` only via the callee's return type,
        which the resolver reads from ``scan_call_assignments``, not here."""
        assert declared_types("func f() { d := NewDetector() }", "go") == {}

    def test_a_slice_literal_does_not_type_its_element(self) -> None:
        """``x`` is a slice of Rule, not a Rule, so typing it would be wrong."""
        assert declared_types("func f() { rs := []Rule{} }", "go") == {}

    def test_a_map_literal_does_not_type_its_value(self) -> None:
        assert declared_types("func f() { m := map[string]Rule{} }", "go") == {}

    def test_a_multiplication_is_not_a_pointer_declaration(self) -> None:
        """gofmt spaces a binary operator on both sides and binds a pointer
        type tight, which is the whole of what separates these two."""
        assert declared_types("func f() { n := total(count * size) }", "go") == {}

    def test_a_declaration_in_a_line_comment_is_ignored(self) -> None:
        assert declared_types("func f() { // a *Rule rule once lived here\n }", "go") == {}

    def test_two_types_for_one_name_yields_neither(self) -> None:
        body = "func f(r *Rule) { r := Config{} }"
        assert declared_types(body, "go")["r"] is None


def go_fields(source: str) -> dict[str, str | None]:
    """The fields of one struct spanning the whole text; Go methods sit outside it."""
    lines = source.count("\n") + 1
    return types_by_class(scan_declarations(source, "go"), {"f.go::C": (1, lines)}, [], "go").get(
        "f.go::C", {}
    )


class TestGoFields:
    """A struct field ends at its line, so no closer marks it: it is a ``member``."""

    def test_a_pointer_and_a_value_field(self) -> None:
        source = "type C struct {\n\tparent *Command\n\tcfg    Config\n}"
        assert go_fields(source) == {"parent": "Command", "cfg": "Config"}

    def test_an_exported_field(self) -> None:
        assert go_fields("type C struct {\n\tCmd *GitCmd\n}") == {"Cmd": "GitCmd"}

    def test_every_name_of_a_shared_type(self) -> None:
        source = "type C struct {\n\tleft, right *Node\n}"
        assert go_fields(source) == {"left": "Node", "right": "Node"}

    def test_a_tag_is_not_part_of_the_type(self) -> None:
        source = 'type C struct {\n\tCmd GitCmd `json:"cmd,omitempty"`\n}'
        assert go_fields(source) == {"Cmd": "GitCmd"}

    def test_a_generic_keeps_its_head(self) -> None:
        source = "type C struct {\n\tstore Store[K, V]\n\tdeep Store[Pair[K, V]]\n}"
        assert go_fields(source) == {"store": "Store", "deep": "Store"}

    def test_an_embedded_type_is_a_field_of_its_own_name(self) -> None:
        source = "type C struct {\n\t*Base\n\tLogger\n}"
        assert go_fields(source) == {"Base": "Base", "Logger": "Logger"}

    def test_a_package_qualified_type_keeps_its_qualifier(self) -> None:
        """``sftp.File`` is not the ``File`` this file declares: kept whole, a
        chain hop follows ``sftp`` to its package instead of reading ``File``."""
        source = "type C struct {\n\tfd *sftp.File\n\tsync.Mutex\n}"
        assert go_fields(source) == {"fd": "sftp.File"}

    def test_a_trailing_comment_is_ignored(self) -> None:
        assert go_fields("type C struct {\n\tcfg Config // the config\n}") == {"cfg": "Config"}

    def test_a_container_does_not_type_its_element(self) -> None:
        """``c.commands`` is a slice of Command, not a Command."""
        source = (
            "type C struct {\n\tcommands []*Command\n\tbyName map[string]*Command\n"
            "\tch chan Command\n\tgen map[string]Store[K]\n}"
        )
        assert go_fields(source) == {}

    def test_a_predeclared_type_is_refused(self) -> None:
        assert go_fields("type C struct {\n\tname string\n\terr error\n}") == {}

    def test_an_interface_method_is_not_a_field(self) -> None:
        source = "type C interface {\n\tDo(a, b Command) error\n\tClose() error\n}"
        assert go_fields(source) == {}

    def test_a_function_typed_field_is_not_typed_by_its_parameters(self) -> None:
        assert go_fields("type C struct {\n\tcb func(a, b Command) error\n}") == {}

    def test_a_field_never_types_a_local(self) -> None:
        """A body line of the same shape (``return err``) must not bind a local."""
        body = "func f() {\n\tcfg Config\n\treturn err\n}"
        assert declared_types(body, "go") == {}

    def test_a_single_line_struct_field(self) -> None:
        """``type C struct{ A *Api }`` types its field like a multi-line one."""
        assert go_fields("type C struct{ parent *Command }") == {"parent": "Command"}
        assert go_fields("type C struct{ cfg Config }") == {"cfg": "Config"}

    def test_single_line_fields_separated_by_semicolons(self) -> None:
        assert go_fields("type C struct{ a *Api; b *Bee }") == {"a": "Api", "b": "Bee"}

    def test_single_line_fields_sharing_one_type(self) -> None:
        assert go_fields("type C struct{ left, right *Node }") == {
            "left": "Node",
            "right": "Node",
        }

    def test_a_single_line_struct_field_keeps_its_tag(self) -> None:
        assert go_fields('type C struct{ Cmd GitCmd `json:"cmd"` }') == {"Cmd": "GitCmd"}

    def test_a_single_line_embedded_field(self) -> None:
        assert go_fields("type C struct{ *Base }") == {"Base": "Base"}
        assert go_fields("type C struct{ Logger }") == {"Logger": "Logger"}

    def test_a_single_line_package_qualified_type_keeps_its_qualifier(self) -> None:
        assert go_fields("type C struct{ fd *sftp.File }") == {"fd": "sftp.File"}

    def test_a_field_inside_a_nested_single_line_struct_is_not_the_outer_type(self) -> None:
        """``Cfg struct{ A *Api }`` nests its field: ``A`` stays the outer type's."""
        source = "type C struct {\n\tA   *Real\n\tCfg struct{ A *Api }\n}"
        assert go_fields(source) == {"A": "Real"}

    def test_a_field_inside_a_nested_single_line_struct_after_an_embedded_type(self) -> None:
        """An embedded ``Base`` still types ``A``; the slice's anon struct does not."""
        source = "type C struct {\n\tBase\n\topts []struct{ A *Api }\n}"
        assert go_fields(source) == {"Base": "Base"}

    def test_an_embedded_field_inside_a_nested_single_line_struct_is_not_the_outer_type(
        self,
    ) -> None:
        source = "type C struct {\n\tA *Real\n\tCfg struct{ Base }\n}"
        assert go_fields(source) == {"A": "Real"}

    def test_a_generic_single_line_struct_still_types_its_field(self) -> None:
        """The type header's parameters must not read as a nested struct."""
        assert go_fields("type C[T any] struct{ A *Api }") == {"A": "Api"}


class TestKotlinTrailingLambda:
    """A trailing lambda is the call's last argument, not more expression (#3761)."""

    def test_a_call_with_a_trailing_lambda_is_a_call_assignment(self) -> None:
        body = 'fun f() {\n    val n = build(1) { x -> println(")}") }\n    n.go()\n}'
        assert scan_call_assignments(body, "kotlin") == (CallAssignment(2, "n", None, "build"),)

    def test_a_lambda_across_lines_still_ends_the_statement(self) -> None:
        body = 'fun f() {\n    val n = build("a") {\n        println("x")\n    }\n    n.go()\n}'
        assert [a.name for a in scan_call_assignments(body, "kotlin")] == ["n"]

    def test_a_chain_after_the_lambda_is_not_the_call(self) -> None:
        for rest in ("{ }.bar()", "{ } ?: y", "{ }\n        .bar()"):
            body = f"fun f() {{\n    val n = build(1) {rest}\n}}"
            assert scan_call_assignments(body, "kotlin") == (), rest

    def test_a_constructor_with_only_a_trailing_lambda(self) -> None:
        body = 'fun f() {\n    val c = Client {\n        println("}")\n    }\n    c.get()\n}'
        assert declared_types(body, "kotlin")["c"] == "Client"

    def test_a_constructor_lambda_followed_by_a_chain_is_not_a_construction(self) -> None:
        body = "fun f() {\n    val c = Client { }.build()\n}"
        assert "c" not in declared_types(body, "kotlin")

    def test_a_lowercase_lambda_only_call_is_not_a_construction(self) -> None:
        body = "fun f() {\n    val x = remember { Foo() }\n}"
        assert "x" not in declared_types(body, "kotlin")


class TestGoCallAssignments:
    """``x := f(..)``: the call the resolver reads a return type from."""

    def test_a_qualified_call(self) -> None:
        body = "func f() {\n\td := detect.NewDetector(ctx, cfg)\n}"
        assert scan_call_assignments(body, "go") == (
            CallAssignment(2, "d", "detect", "NewDetector"),
        )

    def test_a_multiple_result_call_names_its_first_result(self) -> None:
        body = "func f() {\n\td, err := New()\n}"
        assert scan_call_assignments(body, "go") == (CallAssignment(2, "d", None, "New"),)

    def test_a_generic_call(self) -> None:
        body = "func f() {\n\tx := New[T](cfg)\n}"
        assert scan_call_assignments(body, "go") == (CallAssignment(2, "x", None, "New"),)

    def test_a_generic_qualified_call_with_nested_type_args(self) -> None:
        body = "func f() {\n\tx := pkg.New[Pair[int, string]](cfg)\n}"
        assert scan_call_assignments(body, "go") == (CallAssignment(2, "x", "pkg", "New"),)

    def test_arguments_may_span_lines_and_quote_parens(self) -> None:
        body = 'func f() {\n\td := New(\n\t\t")", `(`,\n\t)\n\td.Run()\n}'
        assert [a.name for a in scan_call_assignments(body, "go")] == ["d"]

    def test_an_if_initialiser_is_a_whole_statement(self) -> None:
        body = "func f() {\n\tif d, err := New(); err != nil {\n\t}\n}"
        assert [a.name for a in scan_call_assignments(body, "go")] == ["d"]

    def test_a_chained_call_is_not_the_head_s_result(self) -> None:
        """``x`` holds what ``g`` returns, not what ``f`` returns."""
        assert scan_call_assignments("func f() {\n\tx := f().g()\n}", "go") == ()

    def test_an_expression_around_the_call_is_refused(self) -> None:
        assert scan_call_assignments("func f() {\n\tn := count() + 1\n}", "go") == ()

    def test_a_composite_literal_is_left_to_scan_declarations(self) -> None:
        assert scan_call_assignments("func f() {\n\tr := Rule{}\n}", "go") == ()

    def test_other_languages_scan_nothing(self) -> None:
        assert scan_call_assignments("x := f()\n", "java") == ()


class TestPythonCallAssignments:
    """``x = f(..)``: a whole-statement call, awaited or not."""

    def test_a_dotted_call_and_an_awaited_one(self) -> None:
        body = "def f():\n    r = self.client.get(\n        ')'\n    )\n    s = await g()\n"
        assert scan_call_assignments(body, "python") == (
            CallAssignment(2, "r", "self.client", "get"),
            CallAssignment(5, "s", None, "g", awaited=True),
        )

    def test_a_comparison_a_chain_and_a_target_list_are_refused(self) -> None:
        body = "def f():\n    x == g()\n    y = g().h()\n    a, b = g()\n    c = g() or d\n"
        assert scan_call_assignments(body, "python") == ()

    def test_a_statement_after_a_semicolon_is_refused(self) -> None:
        """``u = f(); u = 3`` rebinds where no binding scan looks."""
        assert scan_call_assignments("def f():\n    u = g(); u = 3\n", "python") == ()

    @pytest.mark.parametrize(
        "header",
        [
            "with Client(':', x=[1, 2]) as a, pool.get() as b:",
            "with (Client() as a, pool.get() as b):",
            "with (\n        Client() as a,\n        pool.get() as b,\n    ):",
        ],
    )
    def test_with_targets(self, header: str) -> None:
        found = scan_call_assignments(f"def f():\n    {header}\n        pass\n", "python")
        assert [(a.name, a.receiver, a.target, a.enter) for a in found] == [
            ("a", None, "Client", "__enter__"),
            ("b", "pool", "get", "__enter__"),
        ]

    def test_an_async_with_target_below_its_call(self) -> None:
        body = "async def f():\n    async with Client(\n        1\n    ) as c:\n        pass\n"
        assert scan_call_assignments(body, "python") == (
            CallAssignment(4, "c", None, "Client", enter="__aenter__", call_line=2),
        )

    @pytest.mark.parametrize(
        "header",
        [
            "with lock:",
            "with Client():",
            "with Client().open() as c:",
            "with Client() or other as c:",
            "with (Client(), Client()) as c:",
            "with Client() as (a, b):",
            "with Client() as self.c:",
            "with Client() as c: c = 3",
        ],
    )
    def test_with_items_that_bind_no_one_call(self, header: str) -> None:
        assert scan_call_assignments(f"def f():\n    {header}\n        pass\n", "python") == ()


class TestKotlinSwiftDartCallAssignments:
    """``val x = f(..)``, ``let x = try f(..)``, ``final x = await f(..);``."""

    @pytest.mark.parametrize(
        ("language", "statement", "expected"),
        [
            ("kotlin", "val r = repo.make(1)", CallAssignment(2, "r", "repo", "make")),
            ("swift", "let r = try await make()", CallAssignment(2, "r", None, "make")),
            ("swift", "var r = try? A.make()", CallAssignment(2, "r", "A", "make")),
            (
                "dart",
                "final r = await make(\n    ')');",
                CallAssignment(2, "r", None, "make", awaited=True),
            ),
            ("dart", "var r = Repo.create();", CallAssignment(2, "r", "Repo", "create")),
        ],
    )
    def test_a_whole_statement_call(
        self, language: str, statement: str, expected: CallAssignment
    ) -> None:
        body = f"f() {{\n  {statement}\n}}"
        assert scan_call_assignments(body, language) == (expected,)

    @pytest.mark.parametrize(
        ("language", "statement"),
        [
            ("kotlin", "val r = make()\n    .other()"),
            ("kotlin", "val r = make()\n    ?.other()"),
            ("kotlin", "val r = make()\n    ?: Other()"),
            ("kotlin", "val r = make()\n    as Other"),
            ("kotlin", "val r = make()\n    && ok"),
            ("kotlin", "val r: Repo = make()"),  # its declaration types it
            ("swift", "let r = make()\n    .other()"),
            ("swift", "let r = make()\n    as! Other"),
            ("dart", "final r = make()\n    .other();"),
            ("dart", "final r = make()\n    ..other();"),
            ("java", "var r = make()\n    .other();"),
        ],
    )
    def test_a_call_continued_on_the_next_line_is_refused(
        self, language: str, statement: str
    ) -> None:
        assert scan_call_assignments(f"f() {{\n  {statement}\n}}", language) == ()

    def test_a_new_statement_on_the_next_line_keeps_the_call(self) -> None:
        body = "f() {\n  val r = make()\n  r.load()\n}"
        assert scan_call_assignments(body, "kotlin") == (CallAssignment(2, "r", None, "make"),)

    @pytest.mark.parametrize(
        ("statement", "expected"),
        [
            ("if let r = findRepo() {", CallAssignment(2, "r", None, "findRepo")),
            ("if var r = findRepo() {", CallAssignment(2, "r", None, "findRepo")),
            ("guard let r = findRepo() else { return }", CallAssignment(2, "r", None, "findRepo")),
            ("while let r = findRepo() {", CallAssignment(2, "r", None, "findRepo")),
        ],
    )
    def test_swift_optional_binding(self, statement: str, expected: CallAssignment) -> None:
        body = f"f() {{\n  {statement}\n}}"
        assert scan_call_assignments(body, "swift") == (expected,)

    def test_swift_optional_binding_multiple_clauses(self) -> None:
        body = "f() {\n  if let o = makeRepo(), let r = findRepo() {\n  }\n}"
        assert scan_call_assignments(body, "swift") == (
            CallAssignment(2, "o", None, "makeRepo"),
            CallAssignment(2, "r", None, "findRepo"),
        )

    @pytest.mark.parametrize(
        "statement",
        [
            "let r = makeRepo() { Other() }",
            "if case let .some(r) = findRepo() {",
        ],
    )
    def test_swift_call_without_a_binding_is_refused(self, statement: str) -> None:
        body = f"f() {{\n  {statement}\n}}"
        assert scan_call_assignments(body, "swift") == ()


class TestClassScope:
    """What counts as a field, given that a class span contains every method.

    The refusals are again the load-bearing half: a local read as a field
    answers for every call in the class rather than for one body.
    """

    def test_a_private_field(self) -> None:
        source = "class C {\nprivate readonly IRouteCreator _creator;\n}"
        assert fields(source, "csharp", [])["_creator"] == "IRouteCreator"

    def test_a_java_field_without_the_underscore_convention(self) -> None:
        source = "class C {\nprivate final CacheLoader loader;\n}"
        assert fields(source, "java", [])["loader"] == "CacheLoader"

    def test_a_java_field_named_by_capitals(self) -> None:
        source = (
            "class C {\npublic static final ImmutableSet<Kind>\n"
            "    KINDS = ImmutableSet.of(Kind.A);\n}"
        )
        assert fields(source, "java", [])["KINDS"] == "ImmutableSet"

    def test_a_local_inside_a_method_is_not_a_field(self) -> None:
        source = "class C {\nvoid run() {\nCacheLoader loader = a();\n}\n}"
        assert fields(source, "java", [(2, 4)]) == {}

    def test_a_parameter_at_class_scope_is_not_a_field(self) -> None:
        """Some constructors and static methods are extracted as no symbol at
        all, so their parameter lists sit at class scope with only the closing
        punctuation to tell them apart from a field."""
        source = "class C {\npublic C(ITestOutputHelper output, IRouteCreator maker) { }\n}"
        assert fields(source, "csharp", []) == {}

    def test_a_field_with_an_initialiser(self) -> None:
        source = "class C {\nstatic final NodeFactory factory = build();\n}"
        assert fields(source, "java", [])["factory"] == "NodeFactory"

    def test_an_inner_class_field_answers_for_the_inner_class(self) -> None:
        source = (
            "class C {\nprivate CacheLoader outer;\nclass D {\nprivate NodeFactory inner;\n}\n}"
        )
        by_class = types_by_class(
            scan_declarations(source, "java"),
            {"f.java::C": (1, 6), "f.java::C::D": (3, 5)},
            [],
        )
        assert by_class["f.java::C"] == {"outer": "CacheLoader"}
        assert by_class["f.java::C::D"] == {"inner": "NodeFactory"}

    def test_a_var_local_is_never_a_field(self) -> None:
        source = "class C {\nvar maker = new RouteCreator();\n}"
        assert fields(source, "csharp", []) == {}

    def test_two_types_for_one_field_name_yields_neither(self) -> None:
        source = "class C {\nprivate CacheLoader thing;\nprivate NodeFactory thing;\n}"
        assert fields(source, "java", []) == {"thing": None}

    def test_a_file_with_no_class_yields_nothing(self) -> None:
        assert types_by_class(scan_declarations("int x;", "java"), {}, []) == {}


def test_the_language_set_is_what_the_patterns_declare() -> None:
    """Excluding a language means removing its shapes, not gating a caller."""
    assert set(RECEIVER_TYPE_LANGUAGES) == {
        "apex",
        "cpp",
        "csharp",
        "dart",
        "go",
        "java",
        "kotlin",
        "pascal",
        "python",
        "rust",
        "swift",
        "typescript",
    }


def test_go_is_not_a_field_language() -> None:
    """A Go field is read through its receiver, never as a bare name.

    Its struct fields reach class scope, where only a chain hop
    (``c.parent.M()``) reads them; the set is the contract that a bare
    ``parent.M()`` does not.
    """
    assert "go" not in IMPLICIT_FIELD_LANGUAGES


@pytest.mark.parametrize("language", ["java", "csharp", "python", "go"])
def test_an_empty_body_is_not_an_error(language: str) -> None:
    assert declared_types("", language) == {}


def unwrapped(body: str) -> frozenset[str]:
    """The names in *body* whose type came from inside a wrapper."""
    return unwrapped_names_in_span(scan_declarations(body, "cpp"), 1, 10_000)


class TestCppDeclarations:
    """The C family's shape with ``::``, a pointer star, and lowercase heads."""

    @pytest.mark.parametrize(
        ("body", "expected"),
        [
            ("Slice key = x;", {"key": "Slice"}),
            ("Status s;", {"s": "Status"}),
            ("DB* db;", {"db": "DB"}),
            ("DB *db;", {"db": "DB"}),
            ("Options& opt = o;", {"opt": "Options"}),
            ("const Options& opt = o;", {"opt": "Options"}),
            ("leveldb::Slice key;", {"key": "Slice"}),
            ("void f(Slice key, DB* db);", {"key": "Slice", "db": "DB"}),
            ("Row scratch{1};", {"scratch": "Row"}),
        ],
    )
    def test_the_shapes_it_reads(self, body: str, expected: dict[str, str]) -> None:
        assert declared_types(body, "cpp") == expected

    @pytest.mark.parametrize(
        ("body", "expected"),
        [
            ("Iterator* const iter_;", {"iter_": "Iterator"}),
            ("Context *const ctx_;", {"ctx_": "Context"}),
            ("class Pool* pool_;", {"pool_": "Pool"}),
            ("const Poly* prev, *poly, *next;", {"prev": "Poly", "poly": "Poly", "next": "Poly"}),
            ("Node* a = nullptr, *b = f(1, 2), c;", {"a": "Node", "b": "Node", "c": "Node"}),
        ],
    )
    def test_the_field_and_declarator_forms_it_reads(
        self, body: str, expected: dict[str, str]
    ) -> None:
        assert declared_types(body, "cpp") == expected

    @pytest.mark.parametrize(
        ("body", "expected"),
        [
            ("void f(Slice key, int n);", {"key": "Slice"}),
            ("Slice a, b(3);", {"a": "Slice"}),
            ("Slice a, b) {", {"a": "Slice"}),
            ("x = y < z, w;", {}),
            ('Label a = "x, q;";', {"a": "Label"}),
            ("typedef Foo a, b;", {"a": "Foo"}),
            ("total = a * b, c;", {"b": "a"}),
            ("Foo a{1}, b;", {"a": "Foo"}),
            ("Peer * factor, item;", {"factor": "Peer"}),
            ("Peer* a = make<int, item == 0>(), *b;", {"a": "Peer"}),
        ],
    )
    def test_a_list_that_ends_no_declaration_adds_no_later_name(
        self, body: str, expected: dict[str, str]
    ) -> None:
        """Only a list closed by ``;`` declares its later names."""
        assert declared_types(body, "cpp") == expected

    def test_a_later_declarator_of_a_field_list_is_a_field(self) -> None:
        source = "class Host {\n  Peer a, *b;\n};\n"
        assert {(d.name, d.closer) for d in scan_declarations(source, "cpp")} == {
            ("a", ";"),
            ("b", ";"),
        }

    def test_a_method_declaration_is_not_a_variable(self) -> None:
        """The commonest line in a C++ header, and the reason ``(`` cannot close.

        ``Status doIt(int x);`` reads as a ``doIt`` of type ``Status`` under any
        closer set that admits the bracket, and a header is mostly these.
        """
        assert declared_types("Status doIt(int x);", "cpp") == {}

    @pytest.mark.parametrize(
        ("body", "expected"),
        [
            ("BtRequestMessage msg(0, 16);", {"msg": "BtRequestMessage"}),
            ("EdgeEnv env(this, EdgeEnv::kShellEscape);", {"env": "EdgeEnv"}),
            ("GraphViz graph(&state_,\n    &disk_);", {"graph": "GraphViz"}),
            ("for (Cursor it(str); it.ok(); it.next()) {}", {"it": "Cursor"}),
            ("for (Node* node : nodes) {}", {"node": "Node"}),
            ("for (const Edge& edge : edges) {}", {"edge": "Edge"}),
            ("auto peer = new Peer(1, 2);", {"peer": "Peer"}),
            ("auto* peer = new Peer;", {"peer": "Peer"}),
            ("auto spec = Spec{1};", {"spec": "Spec"}),
            ("auto buf = detail::counting_buffer<>();", {"buf": "counting_buffer"}),
            ("auto rule = std::unique_ptr<Rule>(new Rule(name));", {"rule": "Rule"}),
        ],
    )
    def test_a_constructed_local_is_typed(self, body: str, expected: dict[str, str]) -> None:
        assert declared_types(body, "cpp") == expected

    @pytest.mark.parametrize(
        "body",
        [
            "Peer make(Config);",
            "Peer make(const Config&);",
            "Peer make(int);",
            "Peer make();",
            "Peer make(config) {",
            "Peer make(x) const;",
            "return a * b(c);",
            "for (auto* node : nodes) {}",
            "auto peer = makePeer(1);",
            "auto peer = makePeer();",
            "auto spec = Spec(s).Clone();",
            "auto spec = Spec{1}.Clone();",
            "auto peer = new Peer(1)\n  ->Next();",
        ],
    )
    def test_a_function_declaration_or_call_is_not_a_construction(self, body: str) -> None:
        """``T name(..)`` also declares a function, and ``auto x = f(..)`` is typed by ``f``."""
        assert declared_types(body, "cpp") == {}

    def test_auto_names_no_type(self) -> None:
        assert declared_types("auto it = m.begin();", "cpp") == {}

    @pytest.mark.parametrize("keyword", ["struct", "class", "namespace", "union", "enum"])
    def test_a_keyword_head_is_not_a_type(self, keyword: str) -> None:
        assert declared_types(f"{keyword} foo {{", "cpp") == {}

    def test_a_builtin_is_refused(self) -> None:
        assert declared_types("int count = 0;", "cpp") == {}

    def test_a_comment_declares_nothing(self) -> None:
        source = "// Slice key is the thing;\n/* Status s; */\nDB* db;"
        assert declared_types(source, "cpp") == {"db": "DB"}


class TestCppWrapperUnwrapping:
    """``shared_ptr<Foo> p`` is a ``Foo`` at every call its arrow can reach."""

    def test_a_smart_pointer_yields_what_it_holds(self) -> None:
        assert declared_types("std::shared_ptr<Request> req;", "cpp") == {"req": "Request"}
        assert unwrapped("std::shared_ptr<Request> req;") == {"req"}

    def test_a_deleter_is_not_what_the_arrow_reaches(self) -> None:
        assert declared_types("std::unique_ptr<Peer, D> peer;", "cpp") == {"peer": "Peer"}

    def test_a_container_keeps_its_head(self) -> None:
        """The control the unwrap has to fail: ``v.size()`` is not ``Entry::size``."""
        assert declared_types("std::vector<Entry> items;", "cpp") == {"items": "vector"}
        assert unwrapped("std::vector<Entry> items;") == frozenset()

    def test_a_repo_wrapper_is_not_assumed_to_forward(self) -> None:
        """Whether ``SharedHandle``'s arrow forwards is not written here."""
        assert declared_types("SharedHandle<Thing> h;", "cpp") == {"h": "SharedHandle"}
        assert unwrapped("SharedHandle<Thing> h;") == frozenset()

    def test_weak_ptr_forwards_nowhere(self) -> None:
        assert unwrapped("std::weak_ptr<Thing> w;") == frozenset()

    def test_another_language_keeps_the_generic_head(self) -> None:
        """The unwrap is C++ only: a Kotlin ``Column<T>`` really is a ``Column``."""
        assert declared_types("val c: Column<Thing> = x", "kotlin") == {"c": "Column"}


def test_cpp_is_a_field_language() -> None:
    """C++ names a field bare, and declares it in a header away from the call.

    An out-of-line body reads its fields from the class its includes declare
    (``CppFieldOwners._field_owner``), so class scope answers for it too.
    """
    assert "cpp" in IMPLICIT_FIELD_LANGUAGES


def test_c_has_no_shapes_of_its_own() -> None:
    """``c`` shares the C++ call strategies and is excluded here instead.

    A struct declares no method, so the pair index the fallback ends in can
    hold nothing for it.
    """
    assert "c" not in RECEIVER_TYPE_LANGUAGES
    assert scan_declarations("Widget* w;", "c") == ()


class TestRustShapes:
    """Rust annotates after the name, and a constructor is an associated fn."""

    def test_a_parameter(self) -> None:
        assert declared_types("fn run(searcher: Searcher) {}", "rust") == {"searcher": "Searcher"}

    def test_a_borrowed_parameter_is_its_referent(self) -> None:
        body = "fn run(a: &Searcher, b: &mut Printer, c: &'a mut Sink<'a>) {}"
        assert declared_types(body, "rust") == {"a": "Searcher", "b": "Printer", "c": "Sink"}

    def test_a_boxed_parameter_is_its_contents(self) -> None:
        assert declared_types("fn run(m: Box<Matcher>) {}", "rust") == {"m": "Matcher"}

    def test_a_typed_let_and_a_closure_parameter(self) -> None:
        body = "fn run() {\n    let w: Walker = make();\n    let f = |p: Printer| p.go();\n}"
        assert declared_types(body, "rust") == {"w": "Walker", "p": "Printer"}

    def test_a_constructor_local(self) -> None:
        body = (
            "fn run() {\n    let b = IgnoreBuilder::new();\n"
            "    let mut e = PartialErrorBuilder::default();\n"
            "    let g = GlobSet::from(x)?;\n    let v = Buf::with_capacity(8);\n}"
        )
        assert declared_types(body, "rust") == {
            "b": "IgnoreBuilder",
            "e": "PartialErrorBuilder",
            "g": "GlobSet",
            "v": "Buf",
        }

    def test_a_crate_relative_path_is_kept(self) -> None:
        assert declared_types("fn run(m: crate::walk::Walker) {}", "rust") == {"m": "Walker"}


class TestRustRefusals:
    def test_a_path_from_outside_the_crate_is_refused(self) -> None:
        """``std::process::Child`` would bare to a ``Child`` the repo may declare."""
        body = "fn run(c: &mut std::process::Child) {\n    let p = io::Path::new(x);\n}"
        assert declared_types(body, "rust") == {}

    def test_a_trait_object_or_impl_type_is_read_as_its_trait(self) -> None:
        """A method call on ``dyn T`` / ``impl T`` names ``T``'s method."""
        body = (
            "use crate::sink::{Matcher, Sink};\ntrait Task {}\n"
            "fn run(w: &mut dyn Sink, b: Box<dyn Sink + Send + 'static>, i: impl Matcher,"
            " a: Arc<dyn Task>) {}"
        )
        assert declared_types(body, "rust") == {
            "w": "Sink",
            "b": "Sink",
            "i": "Matcher",
            "a": "Task",
        }

    def test_a_standard_unnamed_or_pathed_trait_object_is_refused(self) -> None:
        """A glob or the prelude binds ``Write``; a path is not looked up by its tail."""
        body = (
            "use std::io::*;\nuse std::io::Write;\n"
            "fn run(w: &mut dyn Write, i: impl Iterator<Item = u32>, s: &dyn std::io::Write,"
            " t: &dyn crate::other::Task, g: &dyn Globbed) {}"
        )
        assert declared_types(body, "rust") == {}

    def test_builtins_and_type_parameters_are_refused(self) -> None:
        body = "fn run<M>(v: Vec<Foo>, s: String, m: M, me: Self) {\n    let x = Self::new();\n}"
        assert declared_types(body, "rust") == {}

    def test_a_chained_constructor_types_nothing(self) -> None:
        body = "fn run() {\n    let w = WalkBuilder::new(p).hidden(false).build();\n}"
        assert declared_types(body, "rust") == {}

    def test_an_associated_fn_not_named_as_a_constructor_types_nothing(self) -> None:
        """``Glob::compile(..)`` may return anything; only constructor names are read."""
        assert declared_types("fn run() {\n    let g = Glob::compile(p);\n}", "rust") == {}

    def test_a_declaration_in_a_comment_is_ignored(self) -> None:
        assert declared_types("fn run() {\n    // let w: Walker = x;\n}", "rust") == {}

    def test_rust_is_not_a_field_language(self) -> None:
        """A field is read through ``self.``, a dotted receiver not walked yet."""
        assert "rust" not in IMPLICIT_FIELD_LANGUAGES


def test_kotlin_plain_constructor_parameter_used_in_property_initializer(tmp_path: Path) -> None:
    from repowise.core.ingestion.call_resolver import CallResolver
    from repowise.core.ingestion.models import FileInfo
    from repowise.core.ingestion.parser import parse_file

    source = """\
package app

class UserDataRepository {
    fun userData(): String = ""
}

class PlainParamViewModel(
    repository: UserDataRepository,
) {
    val data = repository.userData()

    class Nested(other: UserDataRepository) {
        val nestedData = repository.userData()
    }
}
"""
    path = tmp_path / "App.kt"
    path.write_text(source, encoding="utf-8")
    info = FileInfo(
        path="App.kt",
        abs_path=str(path),
        language="kotlin",
        size_bytes=len(source),
        git_hash="",
        last_modified=None,
        is_test=False,
        is_config=False,
        is_api_contract=False,
        is_entry_point=False,
    )
    parsed = {"App.kt": parse_file(info, source.encode("utf-8"))}
    resolver = CallResolver(parsed, {"App.kt": set()}, repo_path=str(tmp_path))
    calls_by_caller = {
        rc.caller_id: rc.callee_id for rc in resolver.resolve_file("App.kt", parsed["App.kt"].calls)
    }
    assert (
        calls_by_caller.get("App.kt::PlainParamViewModel::data")
        == "App.kt::UserDataRepository::userData"
    )
    # Nested class property does NOT see outer constructor parameter
    assert "App.kt::Nested::nestedData" not in calls_by_caller


def test_kotlin_class_header_ignores_nested_comments_and_quoted_braces() -> None:
    from repowise.core.ingestion.call_receiver_typing import _kotlin_class_body_start

    source = """class ViewModel(
        /* don't treat /* nested { */ this as a body */
        callback: () -> Unit = {},
        param: Repo
    ) /* don't count { */ {
        val result = param.load()
    }"""
    assert _kotlin_class_body_start(source, 10, 16) == 14


def test_kotlin_plain_constructor_parameter_after_default_lambda(tmp_path: Path) -> None:
    """A plain constructor parameter following a default lambda expression is typed for property initializers."""
    from repowise.core.ingestion.call_resolver import CallResolver
    from repowise.core.ingestion.models import FileInfo
    from repowise.core.ingestion.parser import parse_file

    source = """
class UserDataRepository {
    fun userData(): String = "data"
}

class PlainParamLambdaViewModel(
    callback: () -> Unit = {},
    repository: UserDataRepository,
) {
    val data = repository.userData()
}
"""
    path = tmp_path / "App.kt"
    path.write_text(source, encoding="utf-8")
    info = FileInfo(
        path="App.kt",
        abs_path=str(path),
        language="kotlin",
        size_bytes=len(source),
        git_hash="",
        last_modified=None,
        is_test=False,
        is_config=False,
        is_api_contract=False,
        is_entry_point=False,
    )
    parsed = {"App.kt": parse_file(info, source.encode("utf-8"))}
    resolver = CallResolver(parsed, {"App.kt": set()}, repo_path=str(tmp_path))
    calls_by_caller = {
        rc.caller_id: rc.callee_id for rc in resolver.resolve_file("App.kt", parsed["App.kt"].calls)
    }
    assert (
        calls_by_caller.get("App.kt::PlainParamLambdaViewModel::data")
        == "App.kt::UserDataRepository::userData"
    )


class TestTypeScriptShapes:
    def test_parameter(self) -> None:
        body = "function run(service: UserService) { service.start(); }"
        assert declared_types(body, "typescript")["service"] == "UserService"

    def test_annotated_const(self) -> None:
        body = "function run() { const client: Client = make(); client.connect(); }"
        assert declared_types(body, "typescript")["client"] == "Client"

    def test_annotated_let(self) -> None:
        body = "function run() { let manager: TaskManager; }"
        assert declared_types(body, "typescript")["manager"] == "TaskManager"

    def test_class_field(self) -> None:
        source = "class Store {\n    users: Users;\n    private client: Client;\n    run() {}\n}"
        assert fields(source, "typescript", [(4, 4)]) == {
            "users": "Users",
            "client": "Client",
        }


class TestTypeScriptRefusals:
    def test_interface_properties_are_not_declarations(self) -> None:
        source = "interface ServiceConfig {\n    service: UserService;\n    timeout: number;\n}\n"
        assert scan_declarations(source, "typescript") == ()
        assert declared_types(source, "typescript") == {}

    def test_type_alias_properties_are_not_declarations(self) -> None:
        source = "type Options = {\n    client: HttpClient;\n    timeout: number;\n};\n"
        assert scan_declarations(source, "typescript") == ()
        assert declared_types(source, "typescript") == {}

    def test_generic_interface_and_nested_types_are_not_declarations(self) -> None:
        source = (
            "interface Container<T> extends Base<T> {\n"
            "    item: T;\n"
            "    nested: {\n"
            "        handler: EventHandler;\n"
            "    };\n"
            "}\n"
        )
        assert scan_declarations(source, "typescript") == ()

    def test_interface_inside_function_does_not_declare_local_variable(self) -> None:
        source = (
            "function setup() {\n"
            "    interface LocalConfig {\n"
            "        service: UserService;\n"
            "    }\n"
            "    const realService: RealService = make();\n"
            "}\n"
        )
        decls = scan_declarations(source, "typescript")
        assert [d.name for d in decls] == ["realService"]
        types = declared_types(source, "typescript")
        assert "service" not in types
        assert types["realService"] == "RealService"

    def test_inline_object_type_in_parameter_is_not_declaration(self) -> None:
        source = (
            "function run(options: { service: UserService, timeout: number }) {\n"
            "    const realService: RealService = make();\n"
            "}\n"
        )
        decls = scan_declarations(source, "typescript")
        assert [d.name for d in decls] == ["realService"]
        types = declared_types(source, "typescript")
        assert "service" not in types
        assert types["realService"] == "RealService"

    @pytest.mark.parametrize(
        "prefix", ["", "service: UserService,\n    ", "other: { value: Other },\n    "]
    )
    @pytest.mark.parametrize("closing", ["})", "}\n)"])
    def test_multiline_inline_object_parameter_properties_are_not_declarations(
        self, prefix: str, closing: str
    ) -> None:
        source = (
            f"function run(\n    {prefix}options: {{\n"
            "        client: HttpClient;\n"
            "        nested: { handler: EventHandler };\n"
            f"    {closing} {{\n"
            "    const realService: RealService = make();\n"
            "}\n"
        )
        expected = {"realService": "RealService"}
        if prefix.startswith("service:"):
            expected["service"] = "UserService"
        assert {d.name: d.type_name for d in scan_declarations(source, "typescript")} == expected
        assert declared_types(source, "typescript") == expected

    def test_label_after_automatic_semicolon_insertion_keeps_runtime_declarations(self) -> None:
        source = (
            "function run() {\n"
            "    const setup = make()\n"
            "    outer: {\n"
            "        const inner: Item = getItem();\n"
            "    }\n"
            "}\n"
        )
        assert declared_types(source, "typescript") == {"inner": "Item"}

    @pytest.mark.parametrize("pattern", ["/'/g", "/['\"]/g"])
    def test_quotes_in_regex_do_not_hide_type_bodies(self, pattern: str) -> None:
        source = (
            f"const apostrophe = {pattern};\n"
            "interface Options {\n    client: HttpClient;\n}\n"
            "const real: RealService = make();"
        )
        assert declared_types(source, "typescript") == {"real": "RealService"}

    def test_parenthesis_in_string_does_not_turn_label_into_type(self) -> None:
        source = (
            'function run() {\n    const marker = "("\n'
            "    outer: {\n        const inner: Item = getItem();\n    }\n}"
        )
        assert declared_types(source, "typescript") == {"inner": "Item"}

    @pytest.mark.parametrize(
        "prefix, suffix, expected",
        [
            (
                "function run() {\n    const options = (enabled ?\n    fallback : {\n",
                "    });\n}",
                {"client": "HttpClient", "service": "UserService"},
            ),
            (
                "switch (value) { case (enabled ? fallback : {\n",
                "}): { const real: RealService = make(); } }",
                {"client": "HttpClient", "service": "UserService"},
            ),
        ],
    )
    def test_parenthesized_conditional_object_is_not_a_type(
        self, prefix: str, suffix: str, expected: dict[str, str]
    ) -> None:
        source = prefix + "        client: HttpClient,\n        service: UserService\n" + suffix
        assert declared_types(source, "typescript") == expected

    def test_runtime_object_literal_properties_are_still_scanned(self) -> None:
        source = (
            "const options = {\n    first: make(),\n"
            "    nested: {\n        client: HttpClient,\n        service: UserService\n    }\n};"
        )
        assert declared_types(source, "typescript") == {
            "client": "HttpClient",
            "service": "UserService",
        }

    def test_inline_object_type_in_variable_is_not_declaration(self) -> None:
        source = (
            "function run() {\n"
            "    const config: { client: HttpClient; timeout: number } = { client: make(), timeout: 1 };\n"
            "    const realService: RealService = make();\n"
            "}\n"
        )
        decls = scan_declarations(source, "typescript")
        assert [d.name for d in decls] == ["realService"]
        types = declared_types(source, "typescript")
        assert "client" not in types
        assert types["realService"] == "RealService"

    def test_switch_case_braced_blocks_and_labels_are_not_treated_as_types(self) -> None:
        source = (
            "function handle(action: string) {\n"
            "    switch (action) {\n"
            "        case 'connect': {\n"
            "            const client: Client = makeClient();\n"
            "            client.connect();\n"
            "            break;\n"
            "        }\n"
            "        case 1: {\n"
            "            const numClient: Client = makeClient();\n"
            "            numClient.connect();\n"
            "            break;\n"
            "        }\n"
            "        default: {\n"
            "            const fallback: Client = makeClient();\n"
            "            fallback.connect();\n"
            "            break;\n"
            "        }\n"
            "    }\n"
            "    outer: {\n"
            "        const inner: Item = getItem();\n"
            "    }\n"
            "}\n"
        )
        decls = scan_declarations(source, "typescript")
        assert [d.name for d in decls] == ["client", "numClient", "fallback", "inner"]
        types = declared_types(source, "typescript")
        assert types["client"] == "Client"
        assert types["numClient"] == "Client"
        assert types["fallback"] == "Client"
        assert types["inner"] == "Item"

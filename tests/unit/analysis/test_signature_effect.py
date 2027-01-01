"""What a signature change does to a caller, decided from the two indexed signatures.

Signatures are written the way the indexer emits them (``def f(...) -> T``,
``function f(...) -> T``, ``fn f(...)``, ``func (r *T) M(...)``, ``f(int a) -> T``).
"""

from __future__ import annotations

import pytest

from repowise.core.analysis.signature_effect import (
    EFFECT_BREAKING,
    EFFECT_COMPATIBLE,
    EFFECT_NONE,
    EFFECT_UNKNOWN,
    bound_names,
    classify_signature_change,
    parameter_names,
)


@pytest.mark.parametrize(
    ("before", "after", "language", "effect"),
    [
        ("f(String s) -> void", "f(@Nonnull final String s) -> void", "java", EFFECT_NONE),
        ("f(@Size(min = max(1, 2)) int n) -> int", "f(int n) -> int", "java", EFFECT_NONE),
        ("F(string s) -> Foo", "F(string? s) -> Foo?", "csharp", EFFECT_NONE),
        ("F(List<string> s) -> T", "F([NotNull] List<string?>? s) -> T", "csharp", EFFECT_NONE),
        ("F(Int32 n) -> String", "F(int n) -> string", "csharp", EFFECT_NONE),
        # On a value type the mark is another type.
        ("F(int n) -> void", "F(int? n) -> void", "csharp", EFFECT_BREAKING),
        ("F(KeyValuePair<K, V>? n)", "F(KeyValuePair<K, V> n)", "csharp", EFFECT_BREAKING),
        ("F(List<KeyValuePair<K, V>>? n)", "F(List<KeyValuePair<K, V>> n)", "csharp", EFFECT_NONE),
        ("F() -> DateTime", "F() -> DateTime?", "csharp", EFFECT_BREAKING),
        ("f(@A String s) -> void", "f(@A String s, int n) -> void", "java", EFFECT_BREAKING),
    ],
)
def test_annotations_and_nullable_hints_are_no_change(before, after, language, effect):
    assert classify_signature_change(before, after, language, "method").effect == effect


BREAKS = {EFFECT_BREAKING, EFFECT_UNKNOWN}


def _effect(before: str, after: str, lang: str | None, kind: str | None = "function"):
    return classify_signature_change(before, after, lang, kind)


@pytest.mark.parametrize(
    ("before", "after", "lang"),
    [
        ("def run(self, x, y) -> int", "def run(\n    self,\n    x,\n    y\n) -> int", "python"),
        ("def run(x, y)", "def run(x, y,)", "python"),
        # Comments, including an inline one with an apostrophe.
        ("def f(a, b=1)", "def f(\n  a,  # the drawer's row\n  b=1,\n)", "python"),
        ("def f(\n  a,  # it's\n  b=1,\n)", "def f(\n  a,\n  # b's default\n  b=1,\n)", "python"),
        # Rust lifetimes are not string quotes.
        ("fn f(x: &'a str) -> &'a str", "fn f(\n    x: &'a str,\n) -> &'a str", "rust"),
        # Go's grouped parameters are the same parameters.
        ("function F(a, b int)", "function F(a int, b int)", "go"),
        # Reordering keyword-only parameters moves nothing a caller passes by position.
        ("def f(a, *, b=1, c=2)", "def f(a, *, c=2, b=1)", "python"),
        ("void f(String a, Integer b)", "void f(\n    String a,\n    Integer b\n)", "apex"),
        # A formatter ends a long type with a comma when it breaks it over lines.
        ("fn f(m: HashMap<String, u8>)", "fn f(m: HashMap<String, u8,>)", "rust"),
        (
            "fn f() -> (A, Map<K, V>)",
            "fn f() -> (\n    A,\n    Map<\n        K,\n        V,\n    >,\n)",
            "rust",
        ),
        (
            "function f(cb: (a: string, b: number) => void): void",
            "function f(cb: (a: string, b: number,) => void): void",
            "typescript",
        ),
        ("function f(p: [string, number])", "function f(p: [string, number,])", "typescript"),
        (
            "fun f(m: Map<String, Int>): List<Int>",
            "fun f(m: Map<String, Int,>): List<Int,>",
            "kotlin",
        ),
    ],
)
def test_text_only_changes_have_no_effect(before, after, lang):
    assert _effect(before, after, lang).effect == EFFECT_NONE


@pytest.mark.parametrize(
    ("before", "after", "lang", "reason"),
    [
        ("def run(x)", "def run(x, y=None)", "python", "added optional `y`"),
        (
            "function run(a: string)",
            "function run(a: string, b?: number)",
            "typescript",
            "added optional `b`",
        ),
        ("def run(x, y)", "def run(x, y=1)", "python", "`y` is now optional"),
        ("def run(x)", "def run(x: int)", "python", "annotated `x`"),
        ("def run(x) -> int", "def run(x) -> str", "python", "changed its return annotation"),
        ("def f(a, t=30)", "def f(a, t='30s')", "python", "changed the default of `t`"),
        ("def f(mode='async')", "def f(mode='sync')", "python", "changed the default of `mode`"),
        (
            "def f(a, b, /)",
            "def f(a, b)",
            "python",
            "`a` can now be passed by name and `b` can now be passed by name",
        ),
        # Callers of these languages never name an argument.
        (
            "function f(a)",
            "function f(b)",
            "javascript",
            "renamed `a` to `b`, which callers never name",
        ),
        (
            "function F(a int)",
            "function F(b int)",
            "go",
            "renamed `a` to `b`, which callers never name",
        ),
        (
            "f(int a) -> void",
            "f(int b) -> void",
            "java",
            "renamed `a` to `b`, which callers never name",
        ),
        (
            "void f(String a) -> void",
            "void f(String b) -> void",
            "apex",
            "renamed `a` to `b`, which callers never name",
        ),
        ("function F(a int)", "function F(a int, opts ...Opt)", "go", "added `...opts`"),
        ("f(String[] a) -> void", "f(String... a) -> void", "java", "now takes `a` as varargs"),
        # A Kotlin parameter that also takes ``null``.
        (
            "fun f(name: String)",
            "fun f(name: String?)",
            "kotlin",
            "widened the type of `name` from `String` to `String?`",
        ),
        (
            "fun f(xs: List<String>)",
            "fun f(xs: List<String>?)",
            "kotlin",
            "widened the type of `xs` from `List<String>` to `List<String>?`",
        ),
        (
            "fun f(done: () -> Unit)",
            "fun f(done: (() -> Unit)?)",
            "kotlin",
            "widened the type of `done` from `() -> Unit` to `(() -> Unit)?`",
        ),
        (
            "fun f(load: suspend (Int) -> A?)",
            "fun f(load: (suspend (Int) -> A?)? = null)",
            "kotlin",
            "`load` is now optional and widened the type of `load` "
            "from `suspend (Int) -> A?` to `(suspend (Int) -> A?)?`",
        ),
        (
            "function C({a, b}: {a: string; b: number})",
            "function C({a, b}: {a: string; b?: number})",
            "typescript",
            "member `b` is now optional",
        ),
        (
            "function C({a}: {a: string})",
            "function C({a}: {a: string; b?: number})",
            "typescript",
            "added optional member `b`",
        ),
        ("func (t *T) M(a int)", "func (t T) M(a int)", "go", "moved to a value receiver"),
        # A C# array is each of these interfaces.
        *[
            (
                f"F({old} a) -> void",
                f"F({new} a) -> void",
                "csharp",
                f"widened the type of `a` from `{old}` to `{new}`",
            )
            for old, new in [
                ("string[]", "IEnumerable<string>"),
                ("string[]", "IReadOnlyCollection<string>"),
                ("string[]", "IReadOnlyList<string>"),
                ("string[]", "ICollection<string>"),
                ("string[]", "IList<string>"),
                ("this string[]", "this IEnumerable<string>"),
                ("Map<A, B>[]", "IList< Map<A,B> >"),
                ("int[][]", "IEnumerable<int[]>"),
                ("int[][,][]", "IEnumerable<int[,][]>"),
            ]
        ],
        (
            "F(string[] a)",
            "F(IList<string> a = null)",
            "csharp",
            "widened the type of `a` from `string[]` to `IList<string>` and `a` is now optional",
        ),
    ],
)
def test_changes_every_existing_call_survives_are_compatible(before, after, lang, reason):
    effect = _effect(before, after, lang)
    assert effect.effect == EFFECT_COMPATIBLE
    assert effect.reason == reason


@pytest.mark.parametrize(
    ("before", "after", "lang", "reason"),
    [
        ("def run(x, y)", "def run(x)", "python", "removed the required `y`"),
        ("def run(x)", "def run(x, y)", "python", "added the required `y`"),
        ("def run(x, y=1)", "def run(x, y)", "python", "`y` is now required"),
        ("def run(x, y)", "def run(y, x)", "python", "reordered its parameters"),
        (
            "def f(a, timeout=1)",
            "def f(a, deadline=1)",
            "python",
            "renamed `timeout` to `deadline`",
        ),
        ("F(int count) -> void", "F(int n) -> void", "csharp", "renamed `count` to `n`"),
        (
            "def run(x)",
            "async def run(x)",
            "python",
            "became async, so its callers' await changes",
        ),
        # An optional parameter inserted ahead of one callers pass by position.
        ("def f(a, b=1)", "def f(a, c=None, b=1)", "python", "inserted `c` before `b`"),
        (
            "function f(a: string, b?: number)",
            "function f(a: string, c?: string, b?: number)",
            "typescript",
            "inserted `c` before `b`",
        ),
        ("def f(a, *args)", "def f(a, b=None, *args)", "python", "inserted `b` before `*args`"),
        # Variadics are told apart by kind.
        ("def f(a, *args, **kw)", "def f(a, **kw)", "python", "removed `*args`"),
        ("def f(a, *args, **kw)", "def f(a, *args)", "python", "removed `**kw`"),
        ("def f(a, *args)", "def f(a, **kw)", "python", "removed `*args`"),
        ("def f(a, b=1)", "def f(a, *args, b=1)", "python", "made `b` keyword-only"),
        ("def f(a, b=1)", "def f(a, *, b=1)", "python", "made `b` keyword-only"),
        (
            "def f(a, b)",
            "def f(a, b, /)",
            "python",
            "made `a` positional-only and made `b` positional-only",
        ),
        # Shifts in a default value are operators, not generics.
        ("def f(a=1 << 4, b=2, c=8 >> 1)", "def f(a=1 << 4, c=8 >> 1)", "python", "removed `b`"),
        ("func (t T) M(a int)", "func (t *T) M(a int)", "go", "moved to a pointer receiver"),
        # Typed languages: a retype or a new return type breaks the call.
        (
            "function f(x: string)",
            "function f(x: number)",
            "typescript",
            "changed the type of `x` from `string` to `number`",
        ),
        (
            "function f() -> Promise<void>",
            "function f() -> void",
            "typescript",
            "changed its return type from `Promise<void>` to `void`",
        ),
        (
            "fn f(x: &str)",
            "fn f(x: &mut str)",
            "rust",
            "changed the type of `x` from `&str` to `&mut str`",
        ),
        (
            "fn f(x: u32) -> u32",
            "fn f(x: u32) -> Result<u32, E>",
            "rust",
            "changed its return type from `u32` to `Result<u32, E>`",
        ),
        (
            "function F(a int) -> int",
            "function F(a int) -> (int, error)",
            "go",
            "changed its return type from `int` to `(int, error)`",
        ),
        (
            "func (s *S) F(a int) -> int",
            "func (s *S) F(a int) -> (int, error)",
            "go",
            "changed its return type from `int` to `(int, error)`",
        ),
        (
            "foo(int a) -> int",
            "foo(int a) -> String",
            "java",
            "changed its return type from `int` to `String`",
        ),
        (
            "Foo(int a) -> int",
            "Foo(int a) -> string",
            "csharp",
            "changed its return type from `int` to `string`",
        ),
        (
            "F(int n) -> void",
            "F(int? n) -> void",
            "csharp",
            "changed the type of `n` from `int` to `int?`",
        ),
        (
            "fun f(name: String?)",
            "fun f(name: String)",
            "kotlin",
            "changed the type of `name` from `String?` to `String`",
        ),
        # The mark belongs to the result of the function, not to the parameter.
        (
            "fun f(done: () -> Unit)",
            "fun f(done: () -> Unit?)",
            "kotlin",
            "changed the type of `done` from `() -> Unit` to `() -> Unit?`",
        ),
        (
            "fun f(xs: MutableList<String>)",
            "fun f(xs: MutableList<String?>)",
            "kotlin",
            "changed the type of `xs` from `MutableList<String>` to `MutableList<String?>`",
        ),
        (
            "fun f(name: String)",
            "fun f(name: Label?)",
            "kotlin",
            "changed the type of `name` from `String` to `Label?`",
        ),
        (
            "fun f() -> String",
            "fun f() -> String?",
            "kotlin",
            "changed its return type from `String` to `String?`",
        ),
        (
            "fun f() -> String?",
            "fun f() -> String",
            "kotlin",
            "changed its return type from `String?` to `String`",
        ),
        (
            "foo(String a) -> void",
            "foo(String a) -> Integer",
            "apex",
            "changed its return type from `void` to `Integer`",
        ),
        (
            "foo(String[] a) -> void",
            "foo(String a) -> void",
            "apex",
            "changed the type of `a` from `String[]` to `String`",
        ),
        (
            "function C({a}: {a: string})",
            "function C({a, b}: {a: string; b: number})",
            "typescript",
            "added the required member `b`",
        ),
        (
            "operator()(int a) -> int",
            "operator()(int a, int b) -> int",
            "cpp",
            "added the required `b`",
        ),
        # A lone comma in parentheses makes a Rust tuple, however many its element holds.
        (
            "fn f(a: (u8))",
            "fn f(a: (u8,))",
            "rust",
            "changed the type of `a` from `(u8)` to `(u8,)`",
        ),
        (
            "fn f(a: (Map<K, V>))",
            "fn f(a: (Map<K, V>,))",
            "rust",
            "changed the type of `a` from `(Map<K, V>)` to `(Map<K, V>,)`",
        ),
        # These commas are part of the type.
        ("F(int[] a)", "F(int[,] a)", "csharp", "changed the type of `a` from `int[]` to `int[,]`"),
        (
            'function f(a: Join<",)">)',
            'function f(a: Join<")">)',
            "typescript",
            'changed the type of `a` from `Join<",)">` to `Join<")">`',
        ),
        (
            "fn f(m: HashMap<String, u8>)",
            "fn f(m: HashMap<String, u16,>)",
            "rust",
            "changed the type of `m` from `HashMap<String, u8>` to `HashMap<String, u16,>`",
        ),
        *[
            (
                f"F({old} a)",
                f"F({new} a)",
                "csharp",
                f"changed the type of `a` from `{old}` to `{new}`",
            )
            for old, new in [
                ("int[]", "IEnumerable<long>"),
                ("int[]", "List<int>"),
                ("IEnumerable<int>", "int[]"),
                ("List<int>", "IEnumerable<int>"),
                ("ref int[]", "ref IEnumerable<int>"),
                ("out int[]", "out IEnumerable<int>"),
                ("in int[]", "in IEnumerable<int>"),
                ("int[,]", "IEnumerable<int>"),
                # Two dimensions that hold ``int[]``.
                ("int[,][]", "IEnumerable<int[,]>"),
                ("int[]", "IList<int>[]"),
                ("this int[]", "IEnumerable<int>"),
            ]
        ],
        (
            "F(params int[] a)",
            "F(params IEnumerable<int> a)",
            "csharp",
            "changed the type of `...a` from `int[]` to `IEnumerable<int>`",
        ),
        (
            "F() -> int[]",
            "F() -> IEnumerable<int>",
            "csharp",
            "changed its return type from `int[]` to `IEnumerable<int>`",
        ),
        (
            "F() -> IEnumerable<int>",
            "F() -> int[]",
            "csharp",
            "changed its return type from `IEnumerable<int>` to `int[]`",
        ),
        (
            "f(int[] a)",
            "f(IList<int> a)",
            "java",
            "changed the type of `a` from `int[]` to `IList<int>`",
        ),
    ],
)
def test_changes_that_can_break_a_call_are_breaking(before, after, lang, reason):
    effect = _effect(before, after, lang)
    assert effect.effect == EFFECT_BREAKING
    assert effect.reason == reason


def test_a_static_method_gaining_self_breaks_calls_through_the_class():
    effect = _effect("def f(a)", "def f(self, a)", "python", kind="method")
    assert effect.effect == EFFECT_BREAKING
    assert effect.reason == "became an instance method, so calls through the class break"


def test_a_classmethod_becoming_static_is_compatible():
    effect = _effect("def f(cls, a)", "def f(a)", "python", kind="method")
    assert effect.effect == EFFECT_COMPATIBLE


def test_a_leading_self_is_a_parameter_of_a_module_function():
    effect = _effect("def f(self, a)", "def f(a)", "python", kind="function")
    assert effect.effect == EFFECT_BREAKING


@pytest.mark.parametrize(
    "before",
    [
        "fun f(vararg xs: Int)",
        "fun f(a: String, vararg xs: Int)",
        "class A(vararg val xs: Int)",
        "class A(private vararg val xs: Int)",
    ],
)
def test_a_kotlin_vararg_of_a_nullable_type_does_not_take_a_spread_array(before):
    # ``f(*intArrayOf(1))`` fits ``vararg Int``, not ``vararg Int?``.
    effect = _effect(before, before.replace("Int)", "Int?)"), "kotlin")
    assert effect.effect == EFFECT_BREAKING


def test_a_named_type_swapped_for_another_is_unknown_not_safe():
    effect = _effect("function C({a}: OldProps)", "function C({a}: NewProps)", "typescript")
    assert effect.effect == EFFECT_UNKNOWN


def test_an_unbalanced_parameter_list_is_unknown_not_safe():
    effect = _effect("def run(x, y)", "def run(x, y: Dict[str, int)", "python")
    assert effect.effect == EFFECT_UNKNOWN


def test_without_a_language_types_and_names_both_count():
    assert _effect("f(x: A)", "f(x: B[])", None).effect in BREAKS
    assert _effect("f(a)", "f(b)", None).effect in BREAKS


def test_async_is_read_from_the_signature_prefix_only():
    effect = _effect("def f(mode='async')", "def f(mode='async', x=1)", "python")
    assert effect.effect == EFFECT_COMPATIBLE


def test_an_arrow_type_does_not_unbalance_the_list():
    before = "function run(cb: (a: number) => void)"
    after = "function run(cb: (a: number) => void, opts?: Options)"
    assert _effect(before, after, "typescript").effect == EFFECT_COMPATIBLE


def test_a_lambda_default_does_not_split_the_list():
    before = "def f(a, key=lambda x, y: x)"
    after = "def f(a, key=lambda x, y: x, b=2)"
    assert _effect(before, after, "python").reason == "added optional `b`"


def test_a_block_comment_inside_the_signature_does_not_make_it_unparseable():
    before = "function Drawer({\n  row,\n}: {\n  /** The drawer's row. */\n  row: Row;\n})"
    after = (
        "function Drawer({\n  row,\n  onClose,\n}: {\n  /** The drawer's row. */\n"
        "  row: Row;\n  onClose?: () => void;\n})"
    )
    assert _effect(before, after, "typescript").effect == EFFECT_COMPATIBLE


def test_a_widened_parameter_or_narrowed_return_type_is_compatible():
    widened = _effect("function f(x: string)", "function f(x: string | null)", "typescript")
    assert widened.effect == EFFECT_COMPATIBLE
    narrowed = _effect("function f() -> string | null", "function f() -> string", "typescript")
    assert narrowed.effect == EFFECT_COMPATIBLE
    # The reverse promises callers something new to handle.
    widened_return = _effect(
        "function f() -> string", "function f() -> string | null", "typescript"
    )
    assert widened_return.effect == EFFECT_BREAKING


def test_apex_parameter_and_bound_names():
    sig = "findByName(String name, List<Id> ids) -> List<Account>"
    assert parameter_names(sig, "apex") == (None, ["name", "ids"])
    assert bound_names(sig, "apex") == {"name", "ids"}


def test_go_any_is_the_empty_interface():
    same = _effect(
        "func (b *ByteSize) UnmarshalYAML(unmarshal func(interface{}) error) error",
        "func (b *ByteSize) UnmarshalYAML(unmarshal func(any) error) error",
        "go",
    )
    assert same.effect == EFFECT_NONE
    assert _effect("func F(x interface {})", "func F(x int)", "go").effect == EFFECT_BREAKING


@pytest.mark.parametrize(
    ("before", "after"),
    [
        # Naming or unnaming a result keeps the function type.
        (
            "func (h *Hydrator) Restore(ctx context.Context, infos []*ltx.FileInfo) -> error",
            "func (h *Hydrator) Restore(ctx context.Context, infos []*ltx.FileInfo) -> (retErr error)",
        ),
        (
            "func (r *Replica) restore(ctx context.Context, opt RestoreOptions) -> (err error)",
            "func (r *Replica) restore(ctx context.Context, opt RestoreOptions) -> error",
        ),
        ("function F() -> (n int, err error)", "function F() -> (int, error)"),
        ("function F() -> (a, b int)", "function F() -> (x int, y int)"),
        ("function F() -> (error)", "function F() -> error"),
        ("function F() -> (ch chan int, err error)", "function F() -> (chan int, error)"),
        ("function F() -> (ch chan<- int, err error)", "function F() -> (chan<- int, error)"),
    ],
)
def test_go_result_names_are_not_contract(before, after):
    assert _effect(before, after, "go").effect == EFFECT_NONE


def test_go_result_types_still_count_once_names_are_dropped():
    changed = _effect(
        "function F() -> (n int, err error)", "function F() -> (n int64, err error)", "go"
    )
    assert changed.effect == EFFECT_BREAKING
    assert "`(int, error)` to `(int64, error)`" in changed.reason
    added = _effect("function F() -> (err error)", "function F() -> (n int, err error)", "go")
    assert added.effect == EFFECT_BREAKING
    unnamed = _effect(
        "function F() -> (chan int, error)", "function F() -> (chan string, error)", "go"
    )
    assert unnamed.effect == EFFECT_BREAKING
    generic = _effect("function F() -> (Foo [int])", "function F() -> (Bar [int])", "go")
    assert generic.effect != EFFECT_NONE
    send = _effect("function F() -> (c chan<- int)", "function F() -> (c chan<- string)", "go")
    assert send.effect == EFFECT_BREAKING


@pytest.mark.parametrize(
    ("before", "after", "lang"),
    [
        ("fn f(x: RangedI8<-10, 10>)", "fn f(x: RangedI8<-10, 5>)", "rust"),
        ("function f(x: Range<-1, 1>)", "function f(x: Range<-1, 2>)", "typescript"),
    ],
)
def test_a_generic_with_a_negative_first_argument_stays_one_parameter(before, after, lang):
    # Only Go reads ``<-`` as the channel arrow.
    effect = _effect(before, after, lang)
    assert effect.effect == EFFECT_BREAKING
    assert effect.reason.startswith("changed the type of `x`")


def test_a_negative_comparison_in_a_default_still_parses():
    # ``a<-1`` does not balance as a generic, so it reads as a comparison.
    with_comparison = _effect("function f(x = a<-1, y)", "function f(x = a<-1, z)", "typescript")
    plain = _effect("function f(x = a, y)", "function f(x = a, z)", "typescript")
    assert with_comparison == plain
    assert with_comparison.reason == "renamed `y` to `z`, which callers never name"


def test_a_negative_comparison_leaves_an_earlier_negative_generic_whole():
    # Only the ``<-`` that does not close is read again as a comparison.
    before = "function f(x: Range<-1, 1>, y = a<-1)"
    effect = _effect(before, "function f(x: Range<-1, 2>, y = a<-1)", "typescript")
    assert effect.effect == EFFECT_BREAKING
    assert effect.reason.startswith("changed the type of `x`")
    renamed = _effect(before, "function f(x: Range<-1, 1>, z = a<-1)", "typescript")
    assert renamed.reason == "renamed `y` to `z`, which callers never name"


def test_go_parameter_renames_are_compatible():
    renamed = _effect("function F(a, b int)", "function F(x int, y int)", "go")
    assert renamed.effect == EFFECT_COMPATIBLE
    unnamed = _effect(
        "func (s *S) F(ctx context.Context)", "func (s *S) F(_ context.Context)", "go"
    )
    assert unnamed.effect == EFFECT_COMPATIBLE
    send = _effect("function F(out chan<- int)", "function F(sink chan<- int)", "go")
    assert send.effect == EFFECT_COMPATIBLE


@pytest.mark.parametrize(
    ("before", "after", "lang", "effect"),
    [
        # Positional parameters are never passed by name in Ruby or Dart.
        ("def f(a, b = 1)", "def f(x, b = 1)", "ruby", EFFECT_COMPATIBLE),
        ("void f(int a)", "void f(int x)", "dart", EFFECT_COMPATIBLE),
        # A Ruby keyword and a Dart named group still bind by name.
        ("def f(a, key:)", "def f(a, other:)", "ruby", EFFECT_BREAKING),
        (
            "void f(int a, {required int b})",
            "void f(int a, {required int c})",
            "dart",
            EFFECT_BREAKING,
        ),
        # Where callers can name arguments, a rename still breaks them.
        ("def f(a, b)", "def f(a, c)", "python", EFFECT_BREAKING),
        ("fun f(a: Int)", "fun f(b: Int)", "kotlin", EFFECT_BREAKING),
        ("func f(a: Int)", "func f(b: Int)", "swift", EFFECT_BREAKING),
        ("void F(int a)", "void F(int b)", "csharp", EFFECT_BREAKING),
        ("function f($a)", "function f($b)", "php", EFFECT_BREAKING),
    ],
)
def test_parameter_renames_follow_whether_callers_can_name_them(before, after, lang, effect):
    assert _effect(before, after, lang).effect == effect


def test_a_constraint_tuple_in_the_type_parameters_is_not_the_parameter_list():
    before = "def first[T: (int, str)](x: T) -> T"
    assert (
        _effect(before, "def first[T: (int, str)](x: T, n: int) -> T", "python").effect
        == EFFECT_BREAKING
    )
    assert (
        _effect(before, "def first[T: (int, str)](x: T, n=1) -> T", "python").effect
        == EFFECT_COMPATIBLE
    )


@pytest.mark.parametrize(
    ("before", "after", "effect"),
    [
        ("void f(Map<K,V> m)", "void f(Map<K, V> m)", EFFECT_NONE),
        ("void f(Map<K, V> m)", "void f(Map<? extends K, ? extends V> m)", EFFECT_COMPATIBLE),
        ("void f(Map<? extends K, V> m)", "void f(Map<K, V> m)", EFFECT_BREAKING),
        ("void f(Map<K, V> m)", "void f(Map<? extends K, W> m)", EFFECT_BREAKING),
        # One bound turned round, another added: ``Map<Integer, V>`` no longer fits.
        ("void f(Map<? extends K, V> m)", "void f(Map<? super K, ? extends V> m)", EFFECT_BREAKING),
        (
            "void f(Map<? extends K, V> m)",
            "void f(Map<? extends K, ? super V> m)",
            EFFECT_COMPATIBLE,
        ),
        ("void f(List<List<K>> m)", "void f(List<List<? extends K>> m)", EFFECT_BREAKING),
    ],
)
def test_a_java_wildcard_added_to_a_parameter_keeps_every_call(before, after, effect):
    assert _effect(before, after, "java").effect == effect


@pytest.mark.parametrize(
    ("before", "after", "lang"),
    [
        ("f(onPen: (c:Pen)=>void): void", "f(onPen: (c: Pen) => void%): void", "typescript"),
        ("f(xs: [number,string][])", "f(xs: [number, string][]%)", "typescript"),
        ("f(xs: A): Map<string,number>", "f(xs: A%): Map<string, number>", "typescript"),
        ("f(xs: {[k:string]:A|B})", "f(xs: { [k: string]: A | B }%)", "typescript"),
        ("f(xs: Array<A>=[])", "f(xs: Array<A> = []%)", "typescript"),
        ("func f(m M, g func(a,b int)) error", "func f(m M, g func(a, b int)%) error", "go"),
        ("func f(c chan <- int)", "func f(c chan<- int%)", "go"),
        ("func (r * T) f(a []*A)", "func (r *T) f(a [] *A%)", "go"),
        ("fn f(& self, x: Box<dyn A+'a>)", "fn f(&self, x: Box<dyn A + 'a>%)", "rust"),
        ("fn f(x: & &A)", "fn f(x: &&A%)", "rust"),
        ("fn f((a,b): (A,B))", "fn f((a, b): (A, B)%)", "rust"),
        ("f(vector<vector<int> > a, char * * b)", "f(vector<vector<int>> a, char** b%)", "cpp"),
        ("f(Map<A,List<B>> a) -> int", "f(Map<A, List<B>> a%) -> int", "java"),
        ("F(Dictionary<A,int ?> a)", "F(Dictionary<A, int?> a%)", "csharp"),
        ("F(string ? a)", "F(string? a%)", "csharp"),
        ("F(A a)->int?", "F(A a%) -> int?", "csharp"),
        ("F(List <A>? a)", "F(List<A> a%)", "csharp"),
        ("fun f(a: (Int)->Unit)", "fun f(a: (Int) -> Unit%)", "kotlin"),
        ("f({required int a,int b=1})", "f({ required int a, int b = 1 }%)", "dart"),
        ("def f(a:dict[str,int]=1)->int", "def f(a: dict[str, int] = 1%) -> int", "python"),
    ],
)
def test_spacing_around_punctuation_is_no_change(before, after, lang):
    assert _effect(before, after.replace("%", ""), lang).effect == EFFECT_NONE
    # With a trailing comma at the ``%``, each parameter is compared on its own.
    assert _effect(before, after.replace("%", ","), lang).effect == EFFECT_NONE


@pytest.mark.parametrize(
    ("before", "after", "lang"),
    [
        ("f(a: 'a b')", "f(a: 'ab')", "typescript"),
        ("f(a: 'a  b')", "f(a: 'a b')", "typescript"),
        ("f(a: 'a, b')", "f(a: 'a,b')", "typescript"),
        ("f(a: `${A} , b`)", "f(a: `${A},b`)", "typescript"),
        ("f(a: keyof T)", "f(a: keyofT)", "typescript"),
        ("f(a: readonly string[])", "f(a: string[])", "typescript"),
        ("func f(a <-chan int)", "func f(a chan<- int)", "go"),
        ("func f(a chan (<-chan int))", "func f(a chan<- chan int)", "go"),
        ("func f(a struct{A int `x, y`})", "func f(a struct{A int `x,y`})", "go"),
        ("f(int & a)", "f(int && a)", "cpp"),
        ("fn f(&self)", "fn f(& mut self)", "rust"),
        ("fn f(x: & &A)", "fn f(x: &A)", "rust"),
        ("F(int a)", "F(int ? a)", "csharp"),
        ("F(List<int?> a)", "F(List<int> a)", "csharp"),
        ("F(KeyValuePair <A,B>? a)", "F(KeyValuePair <A,B> a)", "csharp"),
        ("F(KeyValuePair < A, B >? a)", "F(KeyValuePair < A, B > a)", "csharp"),
    ],
)
def test_strings_words_and_real_types_still_count(before, after, lang):
    assert _effect(before, after, lang).effect == EFFECT_BREAKING


@pytest.mark.parametrize(
    ("before", "after", "lang"),
    [
        ('F(string a = "System.String ")', 'F(string a = "string ")', "csharp"),
        ('F(string a = "x? ")', 'F(string a = "x ")', "csharp"),
        ('fun f(a: String = "@a b")', 'fun f(a: String = "@c b")', "kotlin"),
    ],
)
def test_a_default_string_that_reads_like_code_stays_exact(before, after, lang):
    assert _effect(before, after, lang).reason == "changed the default of `a`"


def test_an_unclosed_quote_before_many_escapes_stays_fast():
    # Exponential matching would run into the suite's timeout here.
    default = '/["' + r"\w" * 60 + "]/"
    assert _effect(f"f(a = {default})", f"f(a={default})", "typescript").effect == EFFECT_NONE


@pytest.mark.parametrize(("old", "new"), [("x + ++y", "x++ + y"), ("x & &y", "x && y")])
def test_a_space_that_makes_another_operator_is_another_default(old, new):
    effect = _effect(f"f(int a = {old})", f"f(int a = {new})", "cpp")
    assert effect.reason == "changed the default of `a`"


def test_a_respaced_type_beside_a_real_change_is_not_named():
    effect = _effect(
        "f(a: Map<string,X>, b: {c:X})", "f(a: Map<string, X>, b: { c: X; d?: X })", "typescript"
    )
    assert (effect.effect, effect.reason) == (EFFECT_COMPATIBLE, "added optional member `d`")

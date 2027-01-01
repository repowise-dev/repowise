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


@pytest.mark.parametrize(
    ("before", "after"),
    [
        # Basic T[] <-> Array<T> and readonly T[] <-> ReadonlyArray<T> (params & returns).
        ("function f(x: string[])", "function f(x: Array<string>)"),
        ("function f(x: Array<string>)", "function f(x: string[])"),
        ("function f(): string[]", "function f(): Array<string>"),
        ("function f() -> string[]", "function f() -> Array<string>"),
        ("function f(x: string[]): number[]", "function f(x: Array<string>): Array<number>"),
        ("function f(x: readonly string[])", "function f(x: ReadonlyArray<string>)"),
        ("function f() -> readonly string[]", "function f() -> ReadonlyArray<string>"),
        # Nested mutable, readonly, and mixed array spellings.
        ("function f(x: string[][])", "function f(x: Array<Array<string>>)"),
        ("function f(x: Array<string[]>)", "function f(x: string[][])"),
        ("function f(x: Array<string>[])", "function f(x: Array<Array<string>>)"),
        (
            "function f(x: readonly (readonly string[])[])",
            "function f(x: ReadonlyArray<ReadonlyArray<string>>)",
        ),
        ("function f(x: readonly string[][])", "function f(x: ReadonlyArray<Array<string>>)"),
        ("function f(x: readonly Array<string>[])", "function f(x: ReadonlyArray<string[]>)"),
        ("function f(x: (readonly string[])[])", "function f(x: Array<ReadonlyArray<string>>)"),
        ("function f(x: ReadonlyArray<string>[])", "function f(x: Array<readonly string[]>)"),
        # Unions, intersections, and parenthesized element types.
        ("function f(x: string[] | null)", "function f(x: Array<string> | null)"),
        ("function f(x: A[] & B)", "function f(x: Array<A> & B)"),
        ("function f(x: A | B[])", "function f(x: A | Array<B>)"),
        ("function f(x: A | readonly B[])", "function f(x: A | ReadonlyArray<B>)"),
        ("function f(x: (A | B)[])", "function f(x: Array<A | B>)"),
        ("function f(x: readonly (A | B)[])", "function f(x: ReadonlyArray<A | B>)"),
        ("function f(x: (A & B)[])", "function f(x: Array<A & B>)"),
        ("function f(x: readonly (A & B)[])", "function f(x: ReadonlyArray<A & B>)"),
        ("function f(x: Array<(A | B)>)", "function f(x: (A | B)[])"),
        # Inside generics, functions, tuples, objects, variadics, and indexed access.
        ("function f() -> Promise<string[]>", "function f() -> Promise<Array<string>>"),
        (
            "function f(x: Record<string, number[]>)",
            "function f(x: Record<string, Array<number>>)",
        ),
        ("function f(x: Promise<string>[])", "function f(x: Array<Promise<string>>)"),
        ("function f(x: MyArray<string[]>)", "function f(x: MyArray<Array<string>>)"),
        (
            "function f(cb: (x: string[]) => number[])",
            "function f(cb: (x: Array<string>) => Array<number>)",
        ),
        ("function f(cb: (() => void)[])", "function f(cb: Array<() => void>)"),
        ("function f(cb: () => void[])", "function f(cb: () => Array<void>)"),
        ("function f(x: [string, number][])", "function f(x: Array<[string, number]>)"),
        (
            "function f(x: readonly [string, number][])",
            "function f(x: ReadonlyArray<[string, number]>)",
        ),
        (
            "function f(x: readonly [string[], number[]])",
            "function f(x: readonly [Array<string>, Array<number>])",
        ),
        (
            "function f(x: { a: string[]; readonly b: number[] })",
            "function f(x: { a: Array<string>; readonly b: Array<number> })",
        ),
        ("function f(x: { a: string }[])", "function f(x: Array<{ a: string }>)"),
        ("function f(...xs: string[])", "function f(...xs: Array<string>)"),
        ('function f(x: Foo["bar"][])', 'function f(x: Array<Foo["bar"]>)'),
        ("function f(x: T[number][])", "function f(x: Array<T[number]>)"),
        ("function f(x: T[][number])", "function f(x: Array<T>[number])"),
        ("function f(x: ns.Item[])", "function f(x: Array<ns.Item>)"),
        ("function f(x: string [] = [])", "function f(x: Array < string > = [])"),
        # Variadic readonly tuple spreads (ellipsis before readonly).
        ("function f(x: [...readonly string[]])", "function f(x: [...ReadonlyArray<string>])"),
        (
            "function f(x: [number, ...readonly (A | B)[]])",
            "function f(x: [number, ...ReadonlyArray<A | B>])",
        ),
        ("function f(x: [...(readonly string[])])", "function f(x: [...ReadonlyArray<string>])"),
        # Parenthesized readonly indexed access and grouping forms.
        ("function f(x: (readonly T[])[number])", "function f(x: ReadonlyArray<T>[number])"),
        ('function f(x: (readonly T[])["length"])', 'function f(x: ReadonlyArray<T>["length"])'),
        (
            "function f(x: (readonly (A | B)[])[number])",
            "function f(x: ReadonlyArray<A | B>[number])",
        ),
        ("function f(x: (T[])[number])", "function f(x: Array<T>[number])"),
        (
            "function f(x: (readonly T[])[number][])",
            "function f(x: Array<ReadonlyArray<T>[number]>)",
        ),
        ("function f(x: (readonly T[]) | null)", "function f(x: ReadonlyArray<T> | null)"),
        ("function f(x: (readonly T[]) & Extra)", "function f(x: ReadonlyArray<T> & Extra)"),
    ],
)
def test_typescript_array_spellings_are_equivalent(before, after):
    assert _effect(before, after, "typescript").effect == EFFECT_NONE


def test_typescript_array_equivalence_works_with_widening_and_inline_objects():
    assert (
        _effect(
            "function f(x: string[])", "function f(x: Array<string> | null)", "typescript"
        ).effect
        == EFFECT_COMPATIBLE
    )
    assert (
        _effect(
            "function f() -> Array<string> | null", "function f() -> string[]", "typescript"
        ).effect
        == EFFECT_COMPATIBLE
    )
    inline = _effect(
        "f(a: { items: string[] })",
        "f(a: { items: Array<string>; limit?: number })",
        "typescript",
    )
    assert (inline.effect, inline.reason) == (EFFECT_COMPATIBLE, "added optional member `limit`")


@pytest.mark.parametrize(
    ("before", "after", "lang"),
    [
        # Mutable <-> readonly array changes stay breaking.
        ("function f(x: string[])", "function f(x: readonly string[])", "typescript"),
        ("function f(x: readonly string[])", "function f(x: string[])", "typescript"),
        ("function f(x: Array<string>)", "function f(x: ReadonlyArray<string>)", "typescript"),
        ("function f(x: ReadonlyArray<string>)", "function f(x: Array<string>)", "typescript"),
        ("function f(x: string[])", "function f(x: ReadonlyArray<string>)", "typescript"),
        ("function f(x: readonly string[])", "function f(x: Array<string>)", "typescript"),
        ("function f() -> string[]", "function f() -> ReadonlyArray<string>", "typescript"),
        (
            "function f(x: readonly string[][])",
            "function f(x: readonly (readonly string[])[])",
            "typescript",
        ),
        (
            "function f(x: readonly string[][])",
            "function f(x: (readonly string[])[])",
            "typescript",
        ),
        (
            "function f(x: readonly [string, number][])",
            "function f(x: (readonly [string, number])[])",
            "typescript",
        ),
        ("function f(x: readonly Array<string>)", "function f(x: readonly string[])", "typescript"),
        # Precedence differences stay breaking.
        ("function f(x: A | B[])", "function f(x: Array<A | B>)", "typescript"),
        ("function f(x: (A | B)[])", "function f(x: A | B[])", "typescript"),
        ("function f(x: A & B[])", "function f(x: Array<A & B>)", "typescript"),
        ("function f(x: (() => void)[])", "function f(x: () => void[])", "typescript"),
        ("function f(x: () => void[])", "function f(x: Array<() => void>)", "typescript"),
        # Different element types, custom generics, indexed access, literals, tuples.
        ("function f(x: string[])", "function f(x: number[])", "typescript"),
        ("function f(x: Array<string>)", "function f(x: Map<string, number>)", "typescript"),
        ("function f(x: string[])", "function f(x: MyArray<string>)", "typescript"),
        (
            "function f(x: readonly string[])",
            "function f(x: MyReadonlyArray<string>)",
            "typescript",
        ),
        ("function f(x: string[])", "function f(x: ns.Array<string>)", "typescript"),
        ('function f(x: T["foo"])', "function f(x: Array<T>)", "typescript"),
        ("function f(x: T[number])", "function f(x: Array<T>)", "typescript"),
        ('function f(x: Foo["a[]"])', 'function f(x: Foo["Array<a>"])', "typescript"),
        ("function f(x: [])", "function f(x: Array<unknown>)", "typescript"),
        (
            "function f(x: readonly [string, number])",
            "function f(x: ReadonlyArray<string | number>)",
            "typescript",
        ),
        (
            "function f(x: { readonly a: string[] })",
            "function f(x: { a: ReadonlyArray<string> })",
            "typescript",
        ),
        ("function f(x: obj.readonly[])", "function f(x: ReadonlyArray<obj>)", "typescript"),
        ("function f(x: (A | B)[number])", "function f(x: A | B[number])", "typescript"),
        (
            "function f(x: (Array<A> | Array<B>) & C)",
            "function f(x: Array<A> | Array<B> & C)",
            "typescript",
        ),
        # Non-TypeScript languages must not equate T[] with generic list/array types.
        ("void f(String[] a)", "void f(List<String> a)", "java"),
        ("void f(String[] a)", "void f(ArrayList<String> a)", "java"),
        ("void f(String[] a)", "void f(Array<String> a)", "java"),
        ("void F(string[] a)", "void F(List<string> a)", "csharp"),
        ("void F(string[] a)", "void F(Array<string> a)", "csharp"),
        ("f(x: string[])", "f(x: Array<string>)", None),
    ],
)
def test_real_array_type_changes_and_other_languages_stay_breaking(before, after, lang):
    assert _effect(before, after, lang).effect == EFFECT_BREAKING


@pytest.mark.parametrize(
    ("before", "after", "effect"),
    [
        ("function f(): Array<string", "function f(): string[]", EFFECT_BREAKING),
        ("function f(): Array<string>>", "function f(): string[]", EFFECT_BREAKING),
        ("function f(): (A | B[]", "function f(): Array<A | B>", EFFECT_BREAKING),
        ("function f(): string[", "function f(): Array<string>", EFFECT_BREAKING),
        ("function f(): string]", "function f(): Array<string>", EFFECT_BREAKING),
        ("function f(): Array<'unclosed>", "function f(): string[]", EFFECT_BREAKING),
        ("function f(x: Array<string)", "function f(x: string[])", EFFECT_UNKNOWN),
        ("function f(): Array<string", "function f(): Array<string", EFFECT_NONE),
    ],
)
def test_unbalanced_brackets_in_typescript_types_keep_safe_result(before, after, effect):
    assert _effect(before, after, "typescript").effect == effect


def test_deeply_nested_typescript_types_do_not_raise_recursion_error():
    deep_generic = "Array<" * 250 + "string" + ">" * 250
    deep_brackets = "string" + "[]" * 250
    effect = _effect(
        f"function f(): {deep_generic}", f"function f(): {deep_brackets}", "typescript"
    )
    assert effect.effect in {EFFECT_NONE, EFFECT_BREAKING}

    deep_parens = "(" * 450 + "string" + ")" * 450 + "[]"
    assert (
        _effect(f"function f(): {deep_parens}", "function f(): Array<string>", "typescript").effect
        == EFFECT_NONE
    )

    deep_typeof = "typeof " * 500 + "x[]"
    deep_typeof_arr = "Array<" + "typeof " * 500 + "x>"
    assert (
        _effect(
            f"function f(): {deep_typeof}", f"function f(): {deep_typeof_arr}", "typescript"
        ).effect
        == EFFECT_NONE
    )

    deep_readonly = "readonly " * 500 + "string[]"
    deep_readonly_arr = "readonly " * 499 + "ReadonlyArray<string>"
    assert (
        _effect(
            f"function f(): {deep_readonly}", f"function f(): {deep_readonly_arr}", "typescript"
        ).effect
        == EFFECT_NONE
    )


def test_adversarial_nested_parens_unwrap_in_linear_time():
    # Quadratic rescanning in _unwrap_ts_parens would slow down sharply at depth 1000+.
    wrapped = "Array<" + "(" * 1000 + "A | B" + ")" * 1000 + ">"
    assert (
        _effect(f"function f(): {wrapped}", "function f(): (A | B)[]", "typescript").effect
        == EFFECT_NONE
    )


@pytest.mark.parametrize(
    ("before", "after"),
    [
        # Shadowed Array type parameter in function/method/arrow/type-alias headers.
        ("function f<Array>(x: Array<string>)", "function f<Array>(x: string[])"),
        ("function f<Array>(x: string[])", "function f<Array>(x: Array<string>)"),
        ("function f<Array>(): Array<string>", "function f<Array>(): string[]"),
        ("function f<Array>(...xs: Array<string>)", "function f<Array>(...xs: string[])"),
        ("m<Array>(x: Array<string>): void", "m<Array>(x: string[]): void"),
        ("const f = <Array>(x: Array<string>) => void", "const f = <Array>(x: string[]) => void"),
        (
            "const f = async <Array,>(x: Array<string>) => void",
            "const f = async <Array,>(x: string[]) => void",
        ),
        ("type Fn<Array> = (x: Array<string>) => void", "type Fn<Array> = (x: string[]) => void"),
        (
            "function f<T, Array extends Foo>(x: Array<T>)",
            "function f<T, Array extends Foo>(x: T[])",
        ),
        (
            "function f<const Array = unknown>(x: Array<string>)",
            "function f<const Array = unknown>(x: string[])",
        ),
        (
            "function f<Array extends (a: number) => void>(x: Array<string>)",
            "function f<Array extends (a: number) => void>(x: string[])",
        ),
        (
            "const f: Box<T> = <Array>(x: Array<string>) => void",
            "const f: Box<T> = <Array>(x: string[]) => void",
        ),
        # Shadowed ReadonlyArray type parameter.
        (
            "function f<ReadonlyArray>(x: ReadonlyArray<string>)",
            "function f<ReadonlyArray>(x: readonly string[])",
        ),
        (
            "function f<ReadonlyArray>(): ReadonlyArray<string>",
            "function f<ReadonlyArray>(): readonly string[]",
        ),
        (
            "function f<in out ReadonlyArray>(x: ReadonlyArray<string>)",
            "function f<in out ReadonlyArray>(x: readonly string[])",
        ),
        # Shadowed on only one side must not equate shadowed Array with built-in array.
        ("function f<Array>(x: Array<string>)", "function f(x: string[])"),
        ("function f<Array>(x: Array<string>)", "function f(x: Array<string>)"),
        # Widening a shadowed Array to built-in string[] | null is breaking.
        ("function f<Array>(x: Array<string>)", "function f<Array>(x: string[] | null)"),
        # Inline object types and generic methods/call-signatures/mapped types.
        (
            "function f<Array>(x: { items: Array<string> })",
            "function f<Array>(x: { items: string[] })",
        ),
        (
            "function f(x: { m<Array>(a: Array<string>): void })",
            "function f(x: { m<Array>(a: string[]): void })",
        ),
        (
            "function f(x: { <Array>(a: Array<string>): void })",
            "function f(x: { <Array>(a: string[]): void })",
        ),
        (
            "function f(cb: <Array>(x: Array<string>) => void)",
            "function f(cb: <Array>(x: string[]) => void)",
        ),
        (
            "function f(cb: <ReadonlyArray>(x: ReadonlyArray<string>) => void)",
            "function f(cb: <ReadonlyArray>(x: readonly string[]) => void)",
        ),
        (
            "function f(ctor: new <Array>(x: Array<string>) => Foo)",
            "function f(ctor: new <Array>(x: string[]) => Foo)",
        ),
        (
            "function f(x: { [Array in keyof T]: Array<string> })",
            "function f(x: { [Array in keyof T]: string[] })",
        ),
        (
            "function f(x: { [ReadonlyArray in keyof T]: ReadonlyArray<string> })",
            "function f(x: { [ReadonlyArray in keyof T]: readonly string[] })",
        ),
        # Audit item 1: mapped types with -? / +? / -readonly ... -? and nested object properties.
        (
            "function f(x: { [Array in keyof T]-?: Array<string> })",
            "function f(x: { [Array in keyof T]-?: string[] })",
        ),
        (
            "function f(x: { [Array in keyof T]+?: Array<string> })",
            "function f(x: { [Array in keyof T]+?: string[] })",
        ),
        (
            "function f(x: { -readonly [Array in keyof T]-?: Array<string> })",
            "function f(x: { -readonly [Array in keyof T]-?: string[] })",
        ),
        (
            "function f(x: { [ReadonlyArray in keyof T]-?: ReadonlyArray<string> })",
            "function f(x: { [ReadonlyArray in keyof T]-?: readonly string[] })",
        ),
        (
            "function f(x: { [Array in keyof T]-?: { items: Array<string> } })",
            "function f(x: { [Array in keyof T]-?: { items: string[] } })",
        ),
        # Audit item 2: type aliases with inner generics, declare type, class, abstract class, interface.
        (
            "type Fn<T> = <Array>(x: Array<T>) => void",
            "type Fn<T> = <Array>(x: T[]) => void",
        ),
        (
            "declare type Fn<Array> = (x: Array<string>) => void",
            "declare type Fn<Array> = (x: string[]) => void",
        ),
        (
            "export declare type Fn<Array> = (x: Array<string>) => void",
            "export declare type Fn<Array> = (x: string[]) => void",
        ),
        (
            "class Box<Array> { m(x: Array<string>): void }",
            "class Box<Array> { m(x: string[]): void }",
        ),
        (
            "abstract class Box<Array> { abstract m(x: Array<string>): void }",
            "abstract class Box<Array> { abstract m(x: string[]): void }",
        ),
        (
            "interface Box<Array> { (x: Array<string>): void }",
            "interface Box<Array> { (x: string[]): void }",
        ),
        # Audit item 3 control: method return-type `:` keeps shadowed params.
        (
            "function f(x: { m<Array>(a: Array<string>): Array<number> })",
            "function f(x: { m<Array>(a: Array<string>): number[] })",
        ),
        # Second audit item 2: multi-type-param generic call/construct/optional/computed members.
        (
            "function f(x: { <T, Array>(a: Array<T>): void })",
            "function f(x: { <T, Array>(a: T[]): void })",
        ),
        (
            "function f(x: { new <T, Array>(a: Array<T>): Foo })",
            "function f(x: { new <T, Array>(a: T[]): Foo })",
        ),
        (
            "function f(x: { m?<T, Array>(a: Array<T>): void })",
            "function f(x: { m?<T, Array>(a: T[]): void })",
        ),
        (
            "function f(x: { [Symbol.iterator]<T, Array>(a: Array<T>): void })",
            "function f(x: { [Symbol.iterator]<T, Array>(a: T[]): void })",
        ),
        # Second audit item 4: optional generic method literally named `extends`.
        (
            "function f(x: { extends?<Array>(a: Array<string>): Array<number> })",
            "function f(x: { extends?<Array>(a: Array<string>): number[] })",
        ),
        # Second audit item 5: mapped key `Array` stays shadowed in `as` clause and value type.
        (
            "function f(x: { [Array in keyof T as Array<string>]: number })",
            "function f(x: { [Array in keyof T as string[]]: number })",
        ),
        (
            'function f(x: { [Array in "a" | "b"]: Array<string> })',
            'function f(x: { [Array in "a" | "b"]: string[] })',
        ),
        # Second audit item 6: anonymous `export default class<Array>` / `export default abstract class<Array>`.
        (
            "export default class<Array> { m(x: Array<string>): void }",
            "export default class<Array> { m(x: string[]): void }",
        ),
        (
            "export default abstract class<Array> { abstract m(x: Array<string>): void }",
            "export default abstract class<Array> { abstract m(x: string[]): void }",
        ),
    ],
)
def test_shadowed_typescript_array_type_parameters_are_not_equivalent(before, after):
    assert _effect(before, after, "typescript").effect == EFFECT_BREAKING


@pytest.mark.parametrize(
    ("before", "after"),
    [
        # Non-shadowed type parameters preserve equivalence.
        ("function f<T>(x: T[])", "function f<T>(x: Array<T>)"),
        ("function f<T>(x: readonly T[])", "function f<T>(x: ReadonlyArray<T>)"),
        # Shadowing one built-in array name does not shadow the other.
        ("function f<Array>(x: readonly string[])", "function f<Array>(x: ReadonlyArray<string>)"),
        ("function f<ReadonlyArray>(x: string[])", "function f<ReadonlyArray>(x: Array<string>)"),
        (
            "function f<Array>(x: readonly string[][])",
            "function f<Array>(x: ReadonlyArray<string[]>)",
        ),
        # Array mentioned in constraints/defaults/strings/annotations does not shadow.
        (
            "function f<T extends Array<string>>(x: T[])",
            "function f<T extends Array<string>>(x: Array<T>)",
        ),
        ("function f<T = Array<string>>(x: T[])", "function f<T = Array<string>>(x: Array<T>)"),
        (
            "function f<T extends (a: number) => void>(x: string[])",
            "function f<T extends (a: number) => void>(x: Array<string>)",
        ),
        (
            'function f<T extends "a, Array">(x: string[])',
            'function f<T extends "a, Array">(x: Array<string>)',
        ),
        (
            "const f: Box<Array> = (x: string[]) => void",
            "const f: Box<Array> = (x: Array<string>) => void",
        ),
        # Audit item 2: type alias with inner generic whose constraint has parens.
        (
            "type Fn<U> = <T extends (a: number) => void>(x: T[]) => void",
            "type Fn<U> = <T extends (a: number) => void>(x: Array<T>) => void",
        ),
        (
            "class Box<T> { m(x: T[]): void }",
            "class Box<T> { m(x: Array<T>): void }",
        ),
        # Audit item 3: unparenthesized generic call signatures in conditional types do not leak.
        (
            "function f(x: T extends <Array>(a: Array<string>) => void ? string[] : number[])",
            "function f(x: T extends <Array>(a: Array<string>) => void ? Array<string> : Array<number>)",
        ),
        (
            "function f(x: T extends U ? <Array>(a: Array<string>) => void : string[])",
            "function f(x: T extends U ? <Array>(a: Array<string>) => void : Array<string>)",
        ),
        # Audit item 4: computed method names containing `[...]` before `(`.
        (
            "[a < b](x: string[]): void",
            "[a < b](x: Array<string>): void",
        ),
        (
            '["a]b"](x: string[]): void',
            '["a]b"](x: Array<string>): void',
        ),
        # Second audit item 1: quoted method names containing `<` or `[`.
        (
            '"a<b"(x: string[]): void',
            '"a<b"(x: Array<string>): void',
        ),
        (
            '"a[b"(x: string[]): void',
            '"a[b"(x: Array<string>): void',
        ),
        # Second audit item 3: generic constraint shadowing resets on bare `=` default.
        (
            "function f(): <T extends <Array>(a: Array<string>) => void = Array<string>>(x: T) => void",
            "function f(): <T extends <Array>(a: Array<string>) => void = string[]>(x: T) => void",
        ),
        # Second audit item 5: mapped key `Array` does not shadow the `in` constraint.
        (
            "function f(x: { [Array in keyof Array<string>]: number } | null)",
            "function f(x: { [Array in keyof string[]]: number } | null)",
        ),
        (
            "function f(x: { [Array in keyof Array<string> as Array<number>]: number })",
            "function f(x: { [Array in keyof string[] as Array<number>]: number })",
        ),
        # Nested shadowing stays scoped to its generic function/method/tuple element.
        (
            "function f(cb: (<Array>(x: Array<string>) => void) | string[])",
            "function f(cb: (<Array>(x: Array<string>) => void) | Array<string>)",
        ),
        (
            "function f(x: { m<Array>(a: Array<string>): void; y: string[] })",
            "function f(x: { m<Array>(a: Array<string>): void; y: Array<string> })",
        ),
        (
            "function f(x: [<Array>(a: Array<string>) => void, string[]])",
            "function f(x: [<Array>(a: Array<string>) => void, Array<string>])",
        ),
        (
            "function f(x: { [K in keyof T]: string[] })",
            "function f(x: { [K in keyof T]: Array<string> })",
        ),
        (
            "function f(cb: <T>(x: T[]) => void)",
            "function f(cb: <T>(x: Array<T>) => void)",
        ),
        (
            "function f(x: { m<T>(a: T[]): void })",
            "function f(x: { m<T>(a: Array<T>): void })",
        ),
    ],
)
def test_non_shadowed_typescript_generic_signatures_keep_array_equivalence(before, after):
    assert _effect(before, after, "typescript").effect == EFFECT_NONE


def test_typescript_computed_method_names_parse_parameter_lists():
    assert (
        _effect(
            "[getKey()](x: string): void",
            "[getKey()](x: string, y?: number): void",
            "typescript",
        ).effect
        == EFFECT_COMPATIBLE
    )
    assert parameter_names("[getKey()](a: string, b: number)", "typescript") == (None, ["a", "b"])
    assert (
        _effect(
            "[unclosed(x: string): void",
            "[unclosed(x: string, y?: number): void",
            "typescript",
        ).effect
        == EFFECT_UNKNOWN
    )
    assert (
        _effect(
            '"unclosed(x: string): void',
            '"unclosed(x: string, y?: number): void',
            "typescript",
        ).effect
        == EFFECT_UNKNOWN
    )
    # Quoted method names with `<` or `[` inside inline object types.
    assert (
        _effect(
            'function f(x: { "a<b"(y: string[]): void; z: number })',
            'function f(x: { "a<b"(y: Array<string>): void; z?: number })',
            "typescript",
        ).effect
        == EFFECT_COMPATIBLE
    )
    assert (
        _effect(
            'function f(x: { "a[b"(y: string[]): void; z: number })',
            'function f(x: { "a[b"(y: Array<string>): void; z?: number })',
            "typescript",
        ).effect
        == EFFECT_COMPATIBLE
    )
    # Computed member with `<` comparison operator inside inline object type.
    assert (
        _effect(
            "function f(x: { [a < b]: string[]; z: number })",
            "function f(x: { [a < b]: Array<string>; z?: number })",
            "typescript",
        ).effect
        == EFFECT_COMPATIBLE
    )


def test_unbalanced_typescript_generic_header_is_unknown():
    assert (
        _effect(
            "function f<Array(x: string[])",
            "function f<Array>(x: string[])",
            "typescript",
        ).effect
        == EFFECT_UNKNOWN
    )


@pytest.mark.parametrize(
    ("before", "after"),
    [
        # Import types (and bare `import` property names without call parens).
        ('function f(x: import("./mod").Foo[])', 'function f(x: Array<import("./mod").Foo>)'),
        (
            'function f(x: readonly import("./mod").Foo[])',
            'function f(x: ReadonlyArray<import("./mod").Foo>)',
        ),
        ("function f(x: { import: string[] })", "function f(x: { import: Array<string> })"),
        # Escaped quotes inside string literal types.
        (r'function f(x: Foo["a\"b"][])', r'function f(x: Array<Foo["a\"b"]>)'),
        # Multi-character numeric literal types (decimal, hex, float/separator, scientific, negative).
        ("function f(x: 42[])", "function f(x: Array<42>)"),
        ("function f(x: 0xff[])", "function f(x: Array<0xff>)"),
        ("function f(x: 1_000.5[])", "function f(x: Array<1_000.5>)"),
        ("function f(x: 1e5[])", "function f(x: Array<1e5>)"),
        ("function f(x: (-42)[])", "function f(x: Array<-42>)"),
        # Parenthesized types with leading/trailing whitespace and empty parens.
        ("function f(x: ( A | B )[])", "function f(x: Array<A | B>)"),
        ("function f(x: ( readonly string[] )[])", "function f(x: Array<ReadonlyArray<string>>)"),
        ("function f(x: ()[])", "function f(x: Array<()>)"),
        ("function f(x: (())[])", "function f(x: Array<()>)"),
        # Mapped-type +/-readonly modifiers and trailing `readonly` contextual type name.
        (
            "function f(x: { -readonly [K in keyof T]: T[K][] })",
            "function f(x: { -readonly [K in keyof T]: Array<T[K]> })",
        ),
        (
            "function f(x: { +readonly [K in keyof T]: string[] })",
            "function f(x: { +readonly [K in keyof T]: Array<string> })",
        ),
        (
            "function f(x: Box<readonly>, y: string[])",
            "function f(x: Box<readonly>, y: Array<string>)",
        ),
    ],
)
def test_typescript_array_canonicalizer_edge_constructs_preserve_equivalence(before, after):
    assert _effect(before, after, "typescript").effect == EFFECT_NONE


@pytest.mark.parametrize(
    ("before", "after"),
    [
        # Readonly modifier changes on mapped types and `.readonly` member access stay breaking.
        (
            "function f(x: { -readonly [K in keyof T]: string[] })",
            "function f(x: { +readonly [K in keyof T]: Array<string> })",
        ),
        ("function f(x: (obj).readonly[])", "function f(x: ReadonlyArray<obj>)"),
        (r'function f(x: Foo["a\"[]"])', r'function f(x: Foo["a\"Array<>"])'),
    ],
)
def test_typescript_readonly_blocked_and_escaped_literal_changes_stay_breaking(before, after):
    assert _effect(before, after, "typescript").effect == EFFECT_BREAKING

"""Byte-preserving source sanitizers for grammar gaps in Pascal, Objective-C, Apex, C, C++, Swift and GDScript."""

from __future__ import annotations

import re

from ..extractors.synthetic_symbols.cpp_macros import _FAST_REJECT_TOKENS as _SYNTHESIZED_MACROS
from .preproc_arms import _TOKEN_RE, blank_unbalanced_preproc_arms

_PASCAL_USES_IN_CLAUSE_RE = re.compile(rb"\bin\b[ \t]*'(?:[^'\r\n]|'')*'")


def _sanitize_pascal_project_source(source: bytes) -> bytes:
    """Blank Delphi/FPC project-file ``unit in 'path.pas'`` clauses.

    ``.dpr``/``.dpk``/``.lpr`` files map units to paths in the ``uses``
    clause (``uses MyUnit in 'src\\MyUnit.pas';``), and the Delphi IDE writes
    that form for every unit it adds. tree-sitter-pascal has no rule for it:
    error recovery folds the ``in``, the path and every later unit into one
    corrupt ``moduleName`` node, so the rest of the ``uses`` list is lost before
    any query runs. The regex keeps a doubled ``''`` inside the literal.
    """
    return _blank_matches(source, _PASCAL_USES_IN_CLAUSE_RE)


def _blank_matches(source: bytes, pattern: re.Pattern[bytes]) -> bytes:
    """Overwrite every match of *pattern* with spaces, keeping the length.

    The shared half of every byte-preserving source sanitizer: a construct the
    grammar has no rule for is replaced in place, never removed, so line
    numbers and byte offsets for everything else in the file survive.
    """
    return _blank_spans(source, [match.span() for match in pattern.finditer(source)])


_NOT_LINE_BREAK_RE = re.compile(rb"[^\r\n]")


def _blank_spans(source: bytes, spans: list[tuple[int, int]]) -> bytes:
    """Overwrite each ``(start, end)`` span with spaces, keeping the length
    and every line break inside it, so a span that crosses lines moves none."""
    if not spans:
        return source
    out = bytearray(source)
    for start, end in spans:
        out[start:end] = _NOT_LINE_BREAK_RE.sub(b" ", out[start:end])
    return bytes(out)


_PASCAL_PROJECT_EXTENSIONS = (".dpr", ".dpk", ".lpr")


def prepare_pascal_source(source: bytes, path: str | None) -> bytes:
    """Single entry point for every Pascal byte-preserving sanitizer.

    Called through :func:`~.sfc_source.prepare_source`, the hook the parser and
    the health walkers already run before parsing, so ``parser.py`` needs no
    Pascal branch. Gated on *path*'s extension because the ``in '...'`` syntax
    is invalid in a plain unit file.

    An anonymous ``array[...] of record`` element type still parses badly and
    is not blanked here: its ERROR spans can cover the class's own closing
    ``end;``, so blanking them breaks the structure they meant to fix. That
    case degrades to a wrong parent for the one class, like any grammar gap.
    """
    if path and path.lower().endswith(_PASCAL_PROJECT_EXTENSIONS):
        return _sanitize_pascal_project_source(source)
    return source


# Whole-line macros that expand to nothing a parser needs but which this
# grammar reads as the start of a C declaration, swallowing whatever follows
# into an ERROR node. Only bare whole-line forms are listed: a macro that
# opens a real declaration (``FOUNDATION_EXPORT NSString *const kFoo;``) must
# stay, and a call-shaped one (``NS_ENUM(NSInteger, Kind)``) is a different
# problem that blanking a line cannot fix.
_OBJC_BARE_MACRO_LINE_RE = re.compile(
    rb"^[ \t]*(?:NS_ASSUME_NONNULL_BEGIN|NS_ASSUME_NONNULL_END"
    rb"|NS_HEADER_AUDIT_BEGIN\([^)\r\n]*\)|NS_HEADER_AUDIT_END"
    rb"|CF_ASSUME_NONNULL_BEGIN|CF_ASSUME_NONNULL_END"
    rb"|NS_REFINED_FOR_SWIFT|NS_SWIFT_UI_ACTOR)[ \t]*(?=\r?\n|$)",
    re.MULTILINE,
)


# Availability / naming attributes written call-shaped after a declaration
# (``- (void)done NS_SWIFT_NAME(done())``). The grammar reads the macro as a
# declarator it cannot close, recovery fails to resync at the ``;``, and every
# later call in the file loses its enclosing method.
#
# Enumerated by name because ``NS_ENUM(NSInteger, Kind)`` and
# ``NSLog(@"%@", x)`` share the ``IDENT(...)`` shape. Only a form that ends a
# declaration qualifies: followed by ``;``, a body's ``{``, or end of line. The
# same name before a ``,`` or ``)`` is left alone.
_OBJC_TRAILING_MACRO_RE = re.compile(
    rb"(?<![A-Za-z0-9_])(?:AF_API_AVAILABLE|API_AVAILABLE|API_DEPRECATED"
    rb"|NS_SWIFT_NAME|NS_AVAILABLE|NS_DEPRECATED)"
    rb"\((?:[^()\r\n]|\([^()\r\n]*\))*\)[ \t]*(?=[;{]|\r?$)",
    re.MULTILINE,
)


def _blank_objc_trailing_macros(source: bytes) -> bytes:
    """Blank trailing call-shaped attribute macros, keeping the terminator.

    The ``;``/``{`` the pattern looks ahead to stays in place so the
    declaration itself still ends where it always did; only the macro's own
    span is overwritten. Same offset contract as every other sanitizer here.
    """
    return _blank_matches(source, _OBJC_TRAILING_MACRO_RE)


def prepare_objectivec_source(source: bytes) -> bytes:
    """Blank nullability-audit macros, bare and call-shaped, preserving offsets.

    ``NS_ASSUME_NONNULL_BEGIN`` is not a preprocessor directive and this
    grammar has no rule for it, so it parses as the opening of a C declaration
    and error recovery folds the whole ``@interface … @end`` block after it
    into one ERROR node. The macro wraps almost every modern Objective-C
    header, so this is the dominant parse failure in real source.

    The same failure has a second shape: a declaration whose *last* token is a
    call-shaped availability attribute (``API_AVAILABLE(ios(10))``,
    ``NS_SWIFT_NAME(...)``). There the recovery never resyncs at the closing
    ``;``, so one trailing attribute derails the remainder of the file. Both
    passes blank in place, so every offset outside a match is unchanged.
    """
    return _blank_objc_trailing_macros(_blank_matches(source, _OBJC_BARE_MACRO_LINE_RE))


# CumulusCI ``%%%NAMESPACE%%%`` tokens, rewritten at deploy; the grammar errors on them.
_APEX_NAMESPACE_TOKEN_RE = re.compile(rb"%%%[A-Z_]+%%%")


def prepare_apex_source(source: bytes) -> bytes:
    """Blank CumulusCI namespace tokens in place, preserving offsets."""
    return _blank_matches(source, _APEX_NAMESPACE_TOKEN_RE)


# Strings and comments match as whole tokens so a ``catch (`` inside one is
# never read as code. Ceiling: a string template holding a quote
# (``"${f("x")}"``) or a nested block comment can end a token early; the
# ``catch (`` that follows must still end in a trailing comma to be touched.
_KOTLIN_STRING_OR_COMMENT = (
    rb'"""[\s\S]*?"""+|"(?:\\.|[^"\\\r\n])*"|\'(?:\\.|[^\'\\\r\n])*\''
    rb"|//[^\r\n]*|/\*[\s\S]*?\*/"
)
_KOTLIN_CATCH_RE = re.compile(_KOTLIN_STRING_OR_COMMENT + rb"|(?P<catch>\bcatch[ \t\r\n]*\()")
_KOTLIN_STRING_OR_COMMENT_RE = re.compile(_KOTLIN_STRING_OR_COMMENT)
# A comma with only whitespace and comments between it and the end.
_KOTLIN_TRAILING_COMMA_RE = re.compile(rb",(?=(?:\s|//[^\r\n]*|/\*[\s\S]*?\*/)*\Z)")


def prepare_kotlin_source(source: bytes) -> bytes:
    """Blank the trailing comma of a ``catch (e: E,)`` parameter in place.

    Kotlin allows it, and ktlint's official style writes it on every
    multi-line catch. tree-sitter-kotlin 1.x has no rule for it: the ERROR
    node closes the enclosing class early, so every later method is indexed
    as a top-level function and loses its class. Only the comma is blanked;
    the parameter, its annotations and every offset stay as they are.
    """
    if b"catch" not in source:
        return source
    spans: list[tuple[int, int]] = []
    for match in _KOTLIN_CATCH_RE.finditer(source):
        if match["catch"] is None:
            continue  # a string or comment
        close = _kotlin_close_paren_of(source, match.end() - 1)
        if close < 0:
            continue
        # The lookahead's \Z must see the paren's inside only, so search a slice.
        inner = source[match.end() : close]
        comma = _KOTLIN_TRAILING_COMMA_RE.search(inner)
        # A comma that ends a ``// note,`` comment is the comment's own text.
        if comma is not None and b"//" not in inner[inner.rfind(b"\n", 0, comma.start()) + 1 : comma.start()]:
            spans.append((match.end() + comma.start(), match.end() + comma.end()))
    return _blank_spans(source, spans)



def _kotlin_close_paren_of(source: bytes, open_: int) -> int:
    """Index of the ``)`` matching the ``(`` at *open_*, or -1.

    Like ``_close_paren_of``, but a paren inside a string or comment does not
    count, so ``@Suppress(")")`` does not end the parameter list early.
    """
    depth = 0
    i = open_
    end = min(open_ + _CPP_PAREN_SCAN_LIMIT, len(source))
    while i < end:
        token = _KOTLIN_STRING_OR_COMMENT_RE.match(source, i)
        if token is not None:
            i = token.end()
            continue
        if source[i] == ord("("):
            depth += 1
        elif source[i] == ord(")"):
            depth -= 1
            if depth == 0:
                return i
        i += 1
    return -1

# ``class LEVELDB_EXPORT DB {``: tree-sitter-cpp reads the ALL-CAPS export
# macro as the class name and ``DB`` as a declarator, so the class node is
# lost and its first method is dropped. Group 1 is the macro run; it must be
# followed by the real name (template arguments allowed) and a body or base
# clause, so ``class DB {``, ``class DB final {`` and a bodyless forward
# declaration, which already parses, never match. Call-shaped forms like
# ``CAPABILITY("mutex")`` qualify too. The body brace must follow whitespace,
# so a brace-initialized variable (``struct TM tm{0};``) keeps its type.
# ``[[attr]]`` and ``alignas(..)`` join the run: the grammar takes one of them,
# not two (``class [[nodiscard]] alignas(16) Vec3`` loses the whole class).
# The run may span lines and line comments, as a head split by ``#if`` lines
# does once those go.
_CPP_CLASS_HEAD_SPECIFIER = (
    rb"(?:\[\[[^\[\]\r\n]*\]\]"
    rb"|alignas[ \t]*\((?:[^()\r\n]|\([^()\r\n]*\))*\)"
    rb"|[A-Z][A-Z0-9_]*(?:\([^()\r\n]*\))?)"
)
# Possessive: a comment that could end anywhere would let a specifier start
# inside any word of it, and the scan of a commented header goes exponential.
_CPP_HEAD_GAP = rb"(?:\s|//[^\r\n]*+)++"
_CPP_CLASS_HEAD_MACRO_RE = re.compile(
    rb"\b(?:class|struct)("
    + _CPP_HEAD_GAP
    + rb"(?:"
    + _CPP_CLASS_HEAD_SPECIFIER
    + _CPP_HEAD_GAP
    + rb")+)"
    rb"(?!final\b)[A-Za-z_]\w*(?:<[^;{}]*>)?(?:[ \t]+final)?(?=\s+\{|\s*:(?!:))"
)
_CPP_MACRO_NAME_RE = re.compile(rb"[A-Z][A-Z0-9_]*")
_CPP_CLASS_HEAD_SPECIFIER_RE = re.compile(_CPP_CLASS_HEAD_SPECIFIER)


def _class_head_spans(source: bytes) -> list[tuple[int, int]]:
    """Class-head runs with a macro or two specifiers; one alone already parses."""
    spans = []
    for m in _CPP_CLASS_HEAD_MACRO_RE.finditer(source):
        run = _CPP_CLASS_HEAD_SPECIFIER_RE.findall(m.group(1))
        if len(run) > 1 or run[0][:1].isupper():
            spans.append(m.span(1))
    return spans


# A call-shaped macro alone on the first member line of a class body, at any
# indent (``DECLARE_SERIALIZABLE(EXPORT, Settings)``, ``GENERATED_BODY()``):
# with no ``;`` the grammar reads it as the type of the next member and can
# lose the class. Only a class body's first member qualifies (an access label
# and comments may come first): there a call is never a statement. A head with
# a paren (a function returning ``struct T``) never matches, nor does a
# constructor whose initializer list or body starts on the next line. Group 2
# is the name.
_CPP_FIRST_MEMBER_MACRO_RE = re.compile(
    rb"(?<!enum )\b(?:class|struct)\b[^;{}()]{0,512}\{"
    rb"(?:[ \t]*+(?:\r?\n|//[^\r\n]*+|(?:public|protected|private)[ \t]*:))*+"
    rb"[ \t]*+(([A-Z][A-Z0-9_]+)\((?:[^()\r\n]|\([^()\r\n]*\))*\))[ \t]*(?=//|\r?\n)"
    rb"(?![ \t]*(?://[^\r\n]*)?\r?\n\s*[:{])"
)

# Clang thread-safety annotations written after a declarator
# (``int x_ GUARDED_BY(mu_);``, ``void F() EXCLUSIVE_LOCKS_REQUIRED(mu_);``).
# The grammar reads them as a second declarator, which hides the field and
# renames the method after the macro. Enumerated by name because the plain
# ``IDENT(...)`` shape is also an ordinary call.
_CPP_TRAILING_ANNOTATION_RE = re.compile(
    rb"(?<!\w)(?:ABSL_)?(?:"
    rb"(?:PT_GUARDED_BY|GUARDED_BY|ACQUIRED_AFTER|ACQUIRED_BEFORE"
    rb"|REQUIRES|REQUIRES_SHARED|EXCLUSIVE_LOCKS_REQUIRED|SHARED_LOCKS_REQUIRED"
    rb"|LOCKS_EXCLUDED|EXCLUDES|ACQUIRE|ACQUIRE_SHARED|RELEASE|RELEASE_SHARED"
    rb"|RELEASE_GENERIC|TRY_ACQUIRE|TRY_ACQUIRE_SHARED|EXCLUSIVE_LOCK_FUNCTION"
    rb"|SHARED_LOCK_FUNCTION|UNLOCK_FUNCTION|EXCLUSIVE_TRYLOCK_FUNCTION"
    rb"|SHARED_TRYLOCK_FUNCTION|ASSERT_CAPABILITY|ASSERT_SHARED_CAPABILITY"
    rb"|ASSERT_EXCLUSIVE_LOCK|ASSERT_SHARED_LOCK|RETURN_CAPABILITY|LOCK_RETURNED)"
    rb"\((?:[^()\r\n]|\([^()\r\n]*\))*\)"
    rb"|NO_THREAD_SAFETY_ANALYSIS\b)"
    rb"(?=[ \t]*(?:[;{=,:\w]|//|/\*|\r?$))",
    re.MULTILINE,
)

# An attribute macro before a constructor (``FMT_CONSTEXPR Foo(int x) : x_(x)
# {}``). The grammar reads the macro as a return type, a typed function may not
# have a member-initializer list, and recovery then leaves the class open to
# the end of the file, so every later function loses its symbol. Group 1 is
# the macro run; the ``: init`` after the parameter list, checked in code, is
# what makes the declaration a constructor and not ``TYPE var(args);``.
_CPP_CTOR_MACRO_RE = re.compile(
    rb"^[ \t]*(?:(?:constexpr|explicit|inline)[ \t]+)*"
    rb"((?:[A-Z][A-Z0-9_]+[ \t]+)+)"
    rb"(?:(?:constexpr|explicit|inline)[ \t]+)*[A-Za-z_]\w*[ \t]*\(",
    re.MULTILINE,
)
_CPP_CTOR_INIT_RE = re.compile(rb"\s*(?:noexcept\b\s*(?:\([^()]*\))?\s*)?:(?!:)")

# An attribute macro at the head of a function (``JPH_INLINE Vec3 GetAxisX()``,
# ``static FORCE_INLINE int f()``, ``API_EXPORT std::string Name()``). The
# grammar takes the macro for the return type and the real type for an error,
# and an out-of-line ``JPH_INLINE Vec3 Quat::f()`` lands in class ``Vec3``.
# Group 1 or 2 is the macro run. After ``static`` or ``inline`` a macro may take
# arguments and end its line, as no statement starts so
# (``static inline PRINTF_LIKE(1)\nconst char *f(``). What follows must be a
# whole typed declarator: a
# type with a lowercase letter (or a one-letter template parameter), then the
# function's name and ``(``; or ``explicit`` and a constructor's name. So a
# macro that is itself the type keeps its place: ``UINT32 Size()``,
# ``HRESULT WINAPI Run()`` and ``HRESULT __stdcall Run()`` never match.
_CPP_HEAD_WORDS = rb"(?:static|inline|constexpr|consteval|virtual|explicit|extern|friend)"
_CPP_FUNCTION_HEAD_MACRO_RE = re.compile(
    rb"^[ \t]*(?:template[ \t]*<[^;{}()\r\n]*>[ \t]*)?(?:" + _CPP_HEAD_WORDS + rb"[ \t]+)*"
    rb"(?:((?:[A-Z][A-Z0-9_]+[ \t]+)+)"
    rb"|(?<=[a-z][ \t])((?:[A-Z][A-Z0-9_]+(?:\([^()\r\n]*\))?(?:[ \t]+(?:\r?\n[ \t]*)?|\r?\n[ \t]*))+))"
    rb"(?:(?:" + _CPP_HEAD_WORDS + rb"|const|volatile|unsigned|signed|typename)[ \t]+)*"
    rb"(?:explicit[ \t]+"
    rb"|(?!(?:return|else|case|goto|throw|new|delete|co_return|const|volatile|operator"
    rb"|and|or|not|xor|bitand|bitor|compl|and_eq|or_eq|xor_eq|not_eq)\b"
    rb"|" + _CPP_HEAD_WORDS + rb"\b)"
    rb"(?:[A-Z]\b|(?!__)(?=\w*[a-z])[A-Za-z_]\w*)(?:::\w+)*(?:<[^;{}()\r\n]*>)?"
    rb"(?:[ \t]*[*&]+[ \t]*|[ \t]+)(?:\r?\n)?)"
    rb"(?:\w+::)*(?:operator[ \t]*(?:\(\)|\[\]|[^\w\s()]+)|~?[A-Za-z_]\w*(?:::~?\w+)*)[ \t]*\(",
    re.MULTILINE,
)

# A macro alone on its line (``FMT_BEGIN_NAMESPACE``, ``FMT_EXPORT``, ``Q_OBJECT``,
# ``FMT_PRAGMA_CLANG(diagnostic push)``) expands to a namespace opener, an
# attribute or nothing. With no ``;`` the grammar reads it as the type of the
# declaration after it, which renames or swallows that declaration. Group 1 is
# a bare name at any indent; group 2 is a call-shaped one at column 0 that a
# declaration follows, so an indented ``LOG(x)`` statement, a ``TEST(a, b)``
# opening a body and a last enumerator before ``}`` all stay. Neither is
# blanked before a typeless function head (``BOOL\nWINAPI\nDllMain(...)``),
# where the macro is the return type, nor is a registration macro whose
# text the synthetic-symbol pass reads (``NAPI_MODULE(name, Init)``). A head
# has a lowercase letter, so another macro line (``FMT_PRAGMA(x)``) is none.
# A call-shaped macro the file defines itself stays too: it may wrap a
# ``push_macro``/``pop_macro`` pragma the macro-state pass reads.
_CPP_TYPELESS_HEAD = (
    rb"[ \t]*\r?\n(?:[\r\n \t]*[A-Z][A-Z0-9_]+[ \t]*\r?\n)*"
    rb"[\r\n \t]*~?(?=[\w:]*[a-z])[A-Za-z_][\w:]*[ \t]*\("
)
_CPP_MACRO_LINE_RE = re.compile(
    rb"^(?<!\\\n)(?<!\\\r\n)(?:[ \t]*([A-Z][A-Z0-9_]+)(?=[ \t]*\r?\n[\r\n \t]*[A-Za-z_#/])"
    rb"|(?!" + b"|".join(re.escape(t.encode()) for t in _SYNTHESIZED_MACROS) + rb")"
    rb"(([A-Z][A-Z0-9_]+)\((?:[^()\r\n]|\([^()\r\n]*\))*\))(?=[ \t]*\r?\n[\r\n \t]*[A-Za-z_]))"
    rb"(?!" + _CPP_TYPELESS_HEAD + rb")",
    re.MULTILINE,
)
# A macro ahead of ``extern`` or ``static``: ``APP_API extern Handler handler;``. Alone it
# would read as the type. ``UINT static x;`` keeps its own.
_CPP_STORAGE_MACRO_RE = re.compile(
    rb"^[ \t]*([A-Z][A-Z0-9_]+)(?=[ \t]+(?:extern|static|inline|virtual)[ \t]+"
    rb"(?:(?:const|volatile|constexpr|inline)[ \t]+)*(?!const\b|volatile\b|constexpr\b)"
    rb"[A-Za-z_][\w:]*[ \t*&]+[A-Za-z_])",
    re.MULTILINE,
)
# What only a compiler of managed C++ reads: the grammar takes ``T^ e`` for no parameter.
_CPP_MANAGED_RE = re.compile(
    rb"^[ \t]*#[ \t]*if(?!ndef)[^\n]*(?<!!)(?<!!defined\()(?<!!defined )\b(?:_MANAGED|__cplusplus_cli)\b",
    re.MULTILINE,
)
_CPP_ARM_END_RE = re.compile(rb"^[ \t]*#[ \t]*(?:else|elif|endif)\b", re.MULTILINE)
_CPP_HANDLE_RE = re.compile(rb"(?<=[\w>])[ \t]*\^(?=\s*(?:(\w)|[>,)]))")
_CPP_NO_CODE_RE = re.compile(rb"//[^\n]*|/\*.*?\*/|^[ \t]*#[^\n]*", re.DOTALL | re.MULTILINE)
#: Nothing but types and names, as ahead of the ``(`` of a declared function.
_CPP_TYPES_RE = re.compile(rb"(?!.*\b(?:return|throw|case|else|new|delete)\b)[\w:<>,*&^\s]+", re.DOTALL)
# A call-shaped macro at the head of a statement or member with more code
# after it on the line (``IF_ASSERTS(bool ok =) Insert(k);``, ``ALIGN(16) float
# v;``). No call is followed by a name, so the macro is a prefix whose argument
# may not even be an expression, and the grammar can lose the enclosing class
# over it. Group 2 is the name. A declarator's own trailing words
# (``JSON(int a) noexcept;``) are no code after a prefix.
_CPP_PREFIX_MACRO_RE = re.compile(
    rb"(?:^[ \t]*|[{;}][ \t]*)"
    rb"(([A-Z][A-Z0-9_]+)\((?:[^()\r\n]|\([^()\r\n]*\))*\))(?=[ \t]+[A-Za-z_])"
    rb"(?![ \t]+(?:noexcept|const|volatile|override|final|throw|try|requires|mutable|and|or|xor|bitand|bitor|not_eq|and_eq|or_eq|xor_eq)\b)",
    re.MULTILINE,
)
# A call-shaped macro statement in a class body whose arguments hold a string
# or a parenthesized group (``RTTI(Widget, "{guid}", Base);``,
# ``RTTI((Box, "{guid}", T), Base)``): the grammar reads it as a member
# declaration whose parameters cannot parse and loses the whole class. The
# arguments may span lines. Group 2 is the name.
_CPP_ARG_STRING = rb'"(?:[^"\\\r\n]|\\.)*"'
_CPP_MEMBER_MACRO_RE = re.compile(
    rb"^[ \t]*(([A-Z][A-Z0-9_]+)\((?:"
    + _CPP_ARG_STRING
    + rb"|[^()\";{}]|\((?:"
    + _CPP_ARG_STRING
    + rb"|[^()\";{}])*\))*\)[ \t]*;?)[ \t]*(?=//|\r?$)",
    re.MULTILINE,
)
# Qt's word in front of a signal (``emit done(1);``), which expands to nothing: the grammar
# reads a declaration of a ``done`` of the type ``emit``. Only with a name behind it: a function
# ``emit`` may be called as ``emit (x)``, and a value stand in front of ``and``.
_CPP_EMIT_RE = re.compile(
    rb"(?:^|[;{}):]|\belse\b)[ \t]*\b(Q_EMIT|emit)(?=[ \t]+(?:/\*[^\r\n]*?\*/[ \t]*)?"
    rb"(?!(?:and|or|xor|bitand|bitor|not_eq|and_eq|or_eq|xor_eq)\b)(?:::)?[A-Za-z_][^;{}=\r\n]*\()",
    re.MULTILINE,
)
# Macros without a ``;`` that nothing but others and the ``}`` of their scope follow. Not the
# first thing behind a ``{``, which may be a list of values.
_CPP_BLANK = rb"(?:\s|//[^\r\n]*+|/\*.*?\*/)*+"
_CPP_LAST_MACRO_RE = re.compile(
    rb"(?:^|(?<=[;}):/]))[ \t]*(([A-Z][A-Z0-9_]+)[ \t]*\([^()\";{}]*\))"
    rb"(?=(?:" + _CPP_BLANK + rb"[A-Z][A-Z0-9_]+[ \t]*\([^()\";{}]*\)){0,8}+" + _CPP_BLANK + rb"\})",
    re.DOTALL | re.MULTILINE,
)
# What precedes a class body's ``{``: no parens or ``=`` once head runs are gone.
_CPP_CLASS_OPENER_RE = re.compile(rb"(?<!enum )\b(?:class|struct|union)\b[^()=;{}]*\Z")
# Every name a ``class``/``struct``/``union`` keyword introduces: an all-caps
# class (``struct RGB``) has constructors shaped like a call-shaped macro.
_CPP_TYPE_NAME_RE = re.compile(rb"\b(?:class|struct|union)\s+(?:[A-Z][A-Z0-9_]*\s+)*(\w+)")
_CPP_FUNCTION_MACRO_DEFINE_RE = re.compile(rb"^[ \t]*#[ \t]*define[ \t]+(\w+)\(", re.MULTILINE)
# The same macros written ahead of a template on its line (``FMT_EXPORT template <...>``).
_CPP_TEMPLATE_PREFIX_MACRO_RE = re.compile(
    rb"^[ \t]*((?:[A-Z][A-Z0-9_]+[ \t]+)+)(?=template\b)", re.MULTILINE
)

# ``extern template T f<int>(int);`` declares nothing new, and the grammar reads it and what
# follows as one broken declaration. That of a class it reads.
_CPP_EXTERN_TEMPLATE_RE = re.compile(
    rb"^[ \t]*(extern\s+template\s+(?!class\b|struct\b|union\b)[^;{}#<(][^;{}#(]*\([^;{}#]*;)",
    re.MULTILINE,
)

# A macro called as a statement with a type of the language as its first argument.
_CPP_TYPE_ARGUMENT_RE = re.compile(
    rb"^[ \t]*([A-Z][A-Z0-9_]+)\([ \t]*(int|bool|char|float|double|void|auto|unsigned|signed)[ \t]*,"
    rb"(?=[^;{}]*\)[ \t]*;)",
    re.MULTILINE,
)

# A macro with its continued lines.
_DEFINE_RE = re.compile(rb"^[ \t]*#[ \t]*define\b(?=[^\r\n]*(?:\\\r?\n|/\*))(?:\\\r?\n|[^\r\n])*", re.MULTILINE)

# Words that put a following ``RELEASE(p)`` in statement position, where it
# is a real call and must stay.
_CPP_STATEMENT_WORDS = frozenset(
    {b"return", b"else", b"do", b"case", b"throw", b"co_return", b"co_yield", b"goto"}
    | {b"if", b"while", b"for", b"switch", b"catch", b"sizeof", b"new", b"delete"}
)
# How far back a ``)`` looks for its ``(``: longer than any parameter list,
# short enough that a stray paren in a comment cannot scan the whole file.
_CPP_PAREN_SCAN_LIMIT = 4096


def _skip_space_back(source: bytes, end: int) -> int:
    while end > 0 and source[end - 1] in b" \t\r\n":
        end -= 1
    return end


def _word_before(source: bytes, end: int) -> bytes:
    """Return the identifier that ends at *end*, skipping whitespace before it."""
    end = _skip_space_back(source, end)
    start = end
    while start > 0 and (chr(source[start - 1]).isalnum() or source[start - 1] == ord("_")):
        start -= 1
    return source[start:end]


def _open_paren_of(source: bytes, close: int) -> int:
    """Index of the ``(`` matching the ``)`` at *close*, or -1."""
    depth = 0
    for i in range(close, max(close - _CPP_PAREN_SCAN_LIMIT, -1), -1):
        if source[i] == ord(")"):
            depth += 1
        elif source[i] == ord("("):
            depth -= 1
            if depth == 0:
                return i
    return -1


def _close_paren_of(source: bytes, open_: int) -> int:
    """Index of the ``)`` matching the ``(`` at *open_*, or -1."""
    depth = 0
    for i in range(open_, min(open_ + _CPP_PAREN_SCAN_LIMIT, len(source))):
        if source[i] == ord("("):
            depth += 1
        elif source[i] == ord(")"):
            depth -= 1
            if depth == 0:
                return i
    return -1


def _ctor_macro_spans(source: bytes) -> list[tuple[int, int]]:
    """Macro runs before a constructor that has a member-initializer list."""
    spans = []
    for m in _CPP_CTOR_MACRO_RE.finditer(source):
        close = _close_paren_of(source, m.end() - 1)
        if close >= 0 and _CPP_CTOR_INIT_RE.match(source, close + 1):
            spans.append(m.span(1))
    return spans


def _function_head_macro_spans(source: bytes) -> list[tuple[int, int]]:
    """Function-head macro runs, outside ``#define`` bodies and comments."""
    return [
        m.span(m.lastindex or 0)
        for m in _CPP_FUNCTION_HEAD_MACRO_RE.finditer(source)
        if _is_code_line(source, *m.span(m.lastindex or 0))
    ]


def _is_code_line(source: bytes, start: int, end: int) -> bool:
    """Whether the line holding ``source[start:end]`` is code: not a directive, a
    comment, a ``#define`` body (continued from the line above or onto the next)
    or inside a block comment still open."""
    line_start = source.rfind(b"\n", 0, start) + 1
    line_end = source.find(b"\n", end)
    line = source[line_start : len(source) if line_end < 0 else line_end].rstrip()
    if line.lstrip().startswith((b"#", b"*", b"/")) or line.endswith(b"\\"):
        return False
    above = line_start - 2
    if above >= 0 and source[above] == ord("\r"):
        above -= 1
    if above >= 0 and source[above] == ord("\\"):
        return False
    return source.rfind(b"/*", 0, line_start) <= source.rfind(b"*/", 0, line_start)


# -- C -------------------------------------------------------------------------

# A C function definition's head at column 0: words (and ``*``) up to the
# function's name and ``(``, across at most one line break (a head that puts
# the return type on a line of its own). Group 1 is the head before the name.
_C_DEFINITION_HEAD_RE = re.compile(
    rb"^([A-Za-z_][\w \t*]*?(?:\r?\n[\w \t*]*?)?)\b([A-Za-z_]\w*)[ \t]*\(", re.MULTILINE
)
_C_WORD_RE = re.compile(rb"[A-Za-z_]\w*")
# Words C itself puts in a function head: storage, qualifiers and the built-in
# types, with the compilers' spellings of ``inline`` and ``restrict``.
_C_HEAD_KEYWORDS = frozenset(
    b"static extern inline const volatile restrict register auto signed unsigned short long "
    b"int char void float double _Bool _Complex _Noreturn _Thread_local __inline __inline__ "
    b"__restrict __restrict__ __extension__".split()
)
_C_TAG_KEYWORDS = frozenset({b"struct", b"union", b"enum"})
# A name that reads as a calling convention or attribute macro, not a type.
# Matched by name, not by shape: an all-capital name is as often a type
# (``BOOL``, ``UINT``, ``DWORD``) as a convention.
_C_CALLING_CONVENTION_RE = re.compile(
    rb"__(?:stdcall|cdecl|fastcall|thiscall|vectorcall|pascal)|WINAPI|APIENTRY|CALLBACK|PASCAL|CDECL|STDCALL|FASTCALL|NTAPI|WSAAPI|STDMETHODCALLTYPE"
    rb"|ZEXPORT|ZEXPORTVA|PNGAPI|PNGCBAPI|XMLCALL|SQLITE_STDCALL"
)
# A restrict macro after a pointer's ``*`` in a parameter (``b2Vec2* B2_RESTRICT v``,
# ``CacheView *magick_restrict view``): the grammar reads it as the parameter's
# name and loses the definition.
_C_RESTRICT_MACRO_RE = re.compile(
    rb"\*[ \t]*([A-Z][A-Z0-9_]*RESTRICT|[A-Za-z]\w*_restrict)(?=[ \t]+[A-Za-z_])"
)
# How far a definition's ``(`` looks for its ``)`` and ``{``.
_C_PARAMS_SCAN_LIMIT = 4096


def _c_head_macro_spans(source: bytes) -> list[tuple[int, int]]:
    """The export or attribute macros ahead of a C function definition's type.

    ``MagickExport MagickBooleanType GetImageStatistics(...) {``, ``PNG_EXPORT
    png_uint_32 png_get_x(...) {``: two names ahead of the function's where C
    allows one type, so every name but the last is a macro the grammar cannot
    see expanded. The grammar takes the first for the type, fails on the
    second and loses the definition. A struct, union or enum tag belongs to its
    keyword, so ``struct node *f()`` has one type name. A head whose last name
    is a known calling convention (``png_voidp PNGAPI f(``,
    ``HRESULT __stdcall f(``) is the type then that macro, which the grammar
    reads already, so it is left alone. Only a definition (its parameters
    close and ``{`` follows) is touched, at column 0 and in code.
    """
    spans: list[tuple[int, int]] = []
    for m in _C_DEFINITION_HEAD_RE.finditer(source):
        names = _c_head_names(m.group(1))
        if len(names) < 2 or _C_CALLING_CONVENTION_RE.fullmatch(names[-1].group()):
            continue
        if _opens_definition(source, m.end() - 1) and _is_code_line(source, m.start(), m.end()):
            spans += [(m.start(1) + w.start(), m.start(1) + w.end()) for w in names[:-1]]
    return spans


def _c_head_names(head: bytes) -> list[re.Match[bytes]]:
    """The names in a definition's *head* that are neither C keywords nor a
    ``struct``/``union``/``enum`` tag; none for a ``typedef``."""
    names: list[re.Match[bytes]] = []
    tagged = False
    for word in _C_WORD_RE.finditer(head):
        text = word.group()
        if text == b"typedef":
            return []
        if text in _C_TAG_KEYWORDS:
            tagged = True
        elif text not in _C_HEAD_KEYWORDS:
            if not tagged:
                names.append(word)
            tagged = False
    return names


def _opens_definition(source: bytes, paren: int) -> bool:
    """Whether the ``(`` at *paren* closes and a ``{`` follows: a definition, not a prototype."""
    depth = 0
    for i in range(paren, min(len(source), paren + _C_PARAMS_SCAN_LIMIT)):
        c = source[i]
        if c == ord("("):
            depth += 1
        elif c == ord(")"):
            depth -= 1
            if depth == 0:
                rest = source[i + 1 : i + 1 + 256].lstrip()
                return rest.startswith(b"{")
        elif c in b";{}":
            return False
    return False


def _name_type_arguments(source: bytes) -> bytes:
    """Make a name of the ``int`` in ``CHECK_EQ(int, a, b);``. The grammar has no type as an
    argument, and may read nothing right behind one. ``RGB(int, int)`` of a class ``RGB``
    stays, and so does a head whose type stands on the line above."""
    out = types = None
    for m in _CPP_TYPE_ARGUMENT_RE.finditer(source):
        above = _skip_space_back(source, m.start(1))
        line = source[source.rfind(b"\n", 0, above) + 1 : above].partition(b"//")[0].strip()
        if line and not line.startswith(b"#") and not line.endswith((b";", b"{", b"}", b":", b"*/")):
            continue
        types = set(_CPP_TYPE_NAME_RE.findall(source)) if types is None else types
        if m[1] in types:
            continue
        out = out or bytearray(source)
        out[m.start(2)] = ord("_")
    return source if out is None else bytes(out)


def _blank_define_comments(source: bytes) -> bytes:
    """Blank each ``/* .. */`` inside the text of a macro. The grammar ends the macro at the
    first one, and reads what is behind it as code."""
    spans = []
    for define in _DEFINE_RE.finditer(source):
        at = define.start()
        for line in define[0].splitlines(keepends=True):
            start = line.find(b"/*")
            while start >= 0 and (end := line.find(b"*/", start + 2) + 2) > 1:
                before, behind = line[:start], line[end:].lstrip()
                is_code = b"//" not in before and not (before.count(b'"') - before.count(b'\\"')) % 2
                if is_code and behind and not behind.startswith(b"/"):
                    spans.append((at + start, at + end))
                start = line.find(b"/*", end)
            at += len(line)
    return _blank_spans(source, spans)


def prepare_c_source(source: bytes) -> bytes:
    """Blank what C's grammar cannot read past without the preprocessor: the
    losing arms of ``#if`` groups that do not balance their braces or that
    split one construct (:mod:`.preproc_arms`),
    macros ahead of a function's type (:func:`_c_head_macro_spans`,
    :func:`_function_head_macro_spans`)
    and restrict macros in its parameters. Spans are blanked in place, so
    offsets and line numbers are unchanged."""
    source = blank_unbalanced_preproc_arms(_blank_define_comments(source), split_constructs=True)
    spans = _c_head_macro_spans(source) + _function_head_macro_spans(source)
    return _blank_spans(source, spans + _restrict_macro_spans(source))


def _restrict_macro_spans(source: bytes) -> list[tuple[int, int]]:
    """Restrict macros after a pointer's ``*`` (:data:`_C_RESTRICT_MACRO_RE`), in
    code and outside a string literal or a line comment on their line."""
    spans = []
    for m in _C_RESTRICT_MACRO_RE.finditer(source):
        if not _is_code_line(source, m.start(1), m.end(1)):
            continue
        before = source[source.rfind(b"\n", 0, m.start()) + 1 : m.start()]
        if b"//" in before or (before.count(b'"') - before.count(b'\\"')) % 2:
            continue
        spans.append(m.span(1))
    return spans


def _macro_line_spans(source: bytes) -> list[tuple[int, int]]:
    """Macro-only lines, less call-shaped ones naming a macro this file defines."""
    matches = list(_CPP_MACRO_LINE_RE.finditer(source))
    if not matches:
        return []
    local = set(_CPP_FUNCTION_MACRO_DEFINE_RE.findall(source))
    return [m.span(1) if m.group(1) else m.span(2) for m in matches if m.group(3) not in local]


def _handle_spans(source: bytes, start: int, end: int) -> list[tuple[int, int]]:
    """The ``^`` of managed types between the line of *start* and *end*."""
    start = source.find(b"\n", start, end) + 1 or end
    code = _CPP_NO_CODE_RE.sub(lambda m: b" " * len(m.group()), source[start:end])
    return [
        (start + m.start(), start + m.end())
        for m in _CPP_HANDLE_RE.finditer(code)
        if not m.group(1) or _declares(code[: m.start()])
    ]


def _declares(head: bytes) -> bool:
    """Whether a name that follows *head* is declared: ``T ^x`` alone or as a parameter, where
    ``go(a ^b)`` and ``x = a ^b`` calculate."""
    head = re.split(rb"[;{}]", head)[-1]
    depth, at = 0, len(head) - 1
    while at >= 0 and depth >= 0:
        depth += (head[at] == ord(")")) - (head[at] == ord("("))
        at -= 1
    if depth >= 0:
        return _CPP_TYPES_RE.fullmatch(head) is not None
    function, written = head[: at + 1].strip(), head[at + 2 :].rpartition(b",")[2]
    if _CPP_TYPES_RE.fullmatch(written) is None:
        return False
    is_typed = re.search(rb"[\w>*&^]\s+[\w:~]+\Z|[*&^][\w:~]+\Z", function) is not None
    return function == b"catch" or (is_typed and _CPP_TYPES_RE.fullmatch(function) is not None)


def _first_member_macro_spans(source: bytes) -> list[tuple[int, int]]:
    """First-member macro lines, less a constructor of a class the file names."""
    matches = list(_CPP_FIRST_MEMBER_MACRO_RE.finditer(source))
    if not matches:
        return []
    types = set(_CPP_TYPE_NAME_RE.findall(source))
    return [m.span(1) for m in matches if m.group(2) not in types]


def _member_macro_spans(source: bytes) -> list[tuple[int, int]]:
    """Member-macro statements whose innermost enclosing brace is a class body."""
    candidates = [
        m
        for m in _CPP_MEMBER_MACRO_RE.finditer(source)
        if any(c in m.group(1)[len(m.group(2)) + 1 :] for c in b'"(')
    ]
    candidates = sorted([*candidates, *_CPP_LAST_MACRO_RE.finditer(source)], key=lambda m: m.start(1))
    if not candidates:
        return []
    types = set(_CPP_TYPE_NAME_RE.findall(source))
    in_class = _in_class_body(source, [m.start(1) for m in candidates])
    return [
        m.span(1)
        for m, inside in zip(candidates, in_class, strict=True)
        if inside and m.group(2) not in types
    ]


def _in_class_body(source: bytes, positions: list[int]) -> list[bool]:
    """For each sorted position, is its innermost enclosing ``{`` a class body?"""
    result: list[bool] = []
    i = 0
    for at, in_class in _scope_changes(source):
        while i < len(positions) and positions[i] < at:
            result.append(in_class)
            i += 1
    return result + [False] * (len(positions) - i)


def _scope_changes(source: bytes):
    """Yield ``(offset, in class body)`` at each brace, then once at the end."""
    stack: list[bool] = []
    head_start = 0
    for match in _TOKEN_RE.finditer(source):
        brace = match["brace"]
        if brace is not None:
            yield match.start(), bool(stack) and stack[-1]
            if brace == b"{":
                opener = _CPP_CLASS_OPENER_RE.search(source, head_start, match.start())
                stack.append(opener is not None)
            elif stack:
                stack.pop()
        if brace is not None or match["dir"] is not None:
            head_start = match.end()
    yield len(source) + 1, bool(stack) and stack[-1]


def _prefix_macro_spans(source: bytes) -> list[tuple[int, int]]:
    """Statement-head prefix macros, outside ``#define`` bodies and less local ones."""
    spans = []
    local: set[bytes] | None = None
    for m in _CPP_PREFIX_MACRO_RE.finditer(source):
        line_start = source.rfind(b"\n", 0, m.start(1)) + 1
        line_end = source.find(b"\n", m.end(1))
        line = source[line_start : len(source) if line_end < 0 else line_end].rstrip()
        if line.lstrip().startswith(b"#") or line.endswith(b"\\"):
            continue
        if local is None:
            local = set(_CPP_FUNCTION_MACRO_DEFINE_RE.findall(source))
            local |= set(_CPP_TYPE_NAME_RE.findall(source))
        if m.group(2) not in local:
            spans.append(m.span(1))
    return spans


def _ends_declarator(source: bytes, end: int) -> bool:
    """True when the text before *end* is a declarator, not a statement head.

    ``void F() REQUIRES(mu)`` and ``int x_ GUARDED_BY(mu)`` qualify;
    ``if (p) RELEASE(p);`` and ``return RELEASE(p);`` do not, and neither
    does a macro at the start of a statement or on a preprocessor line. The
    annotation may sit on the line after its declarator.
    """
    line_start = source.rfind(b"\n", 0, end) + 1
    if source[line_start:end].lstrip().startswith(b"#"):
        return False
    end = _skip_space_back(source, end)
    if end == 0:
        return False
    prev = source[end - 1 : end]
    if prev == b")":
        end = _open_paren_of(source, end - 1)
        if end < 0:
            return False
    elif not (prev.isalnum() or prev in b"_]"):
        return False
    return _word_before(source, end) not in _CPP_STATEMENT_WORDS


_CALL_ARGS_RE = re.compile(rb"\([^()]*\)")
_LINE_COMMENT_RE = re.compile(rb"//[^\r\n]*")


def cpp_class_head_macros(source: bytes) -> frozenset[str]:
    """Names of the class-head macros :func:`prepare_cpp_source` blanks.

    The parser reads the blanked bytes, so it takes these from the original
    source to keep hiding each macro's own ``#define`` like other export macros.
    """
    source = blank_unbalanced_preproc_arms(source, split_constructs=True)
    return frozenset(
        name.decode("ascii")
        for start, end in _class_head_spans(source)
        for name in _CALL_ARGS_RE.sub(b" ", _LINE_COMMENT_RE.sub(b" ", source[start:end])).split()
        if _CPP_MACRO_NAME_RE.fullmatch(name)
    )


def prepare_cpp_source(source: bytes) -> bytes:
    """Blank class-head specifier runs, constructor attribute macros,
    macro-only and prefix macros, Qt's ``emit``, trailing thread-safety annotations and
    ``extern template`` lines of functions.

    All but the last are macros the grammar cannot see expanded, and all make it build the
    wrong tree: a missing class and a lost first method, a class left open
    over the rest of the file, a declaration read as typed by the macro before
    it, or a hidden field and a method named after the annotation. Spans are
    blanked in place, so offsets and line numbers outside them are unchanged.

    First, the losing arms and directive lines of ``#if`` groups whose arms do
    not balance their braces, or that split one construct, go (see
    :mod:`.preproc_arms`), so the macro scans below read the one arm the
    parser will.
    """
    source = _name_type_arguments(source)
    source = blank_unbalanced_preproc_arms(_blank_define_comments(source), split_constructs=True)
    spans = _class_head_spans(source)
    # Read with the head runs gone, so a head's ``alignas(..)`` is no paren.
    headless = _blank_spans(source, spans)
    spans += _first_member_macro_spans(headless)
    spans += _member_macro_spans(headless)
    spans += _ctor_macro_spans(source)
    spans += _function_head_macro_spans(source)
    spans += _macro_line_spans(source)
    spans += _prefix_macro_spans(source)
    spans += [m.span(1) for m in _CPP_TEMPLATE_PREFIX_MACRO_RE.finditer(source)]
    spans += [m.span(1) for m in _CPP_EXTERN_TEMPLATE_RE.finditer(source)]
    spans += [m.span(1) for m in _CPP_STORAGE_MACRO_RE.finditer(source)]
    spans += [m.span(1) for m in _CPP_EMIT_RE.finditer(source)]
    for managed in _CPP_MANAGED_RE.finditer(source):
        end = _CPP_ARM_END_RE.search(source, managed.end())
        stop = end.start() if end is not None else managed.end()
        spans += _handle_spans(source, managed.end(), stop)
    spans += [
        m.span()
        for m in _CPP_TRAILING_ANNOTATION_RE.finditer(source)
        if _ends_declarator(source, m.start())
    ]
    spans += _restrict_macro_spans(source)
    return _blank_spans(source, spans)


#: Words of Swift the grammar has no rule for, or a wrong one. Comments and strings are
#: matched first and stay, but for a string that opens a comment in the grammar's eyes.
#: One that nothing closes goes on to the end of the file.
_SWIFT_UNREAD_RE = re.compile(
    rb'''"(?P<opener>/\*+!?|\*+/)"'''
    rb'''|"""[\s\S]*?(?:"""|\Z)|"(?:\\.|[^"\\\r\n])*"|//[^\r\n]*|/\*[\s\S]*?(?:\*/|\Z)'''
    # To the grammar the word would be the type of the parameter.
    rb"|(?P<owned>\b__(?:owned|shared|consuming)\b(?=\s))"
    # The block behind ``if unsafe a.b {`` would be a closure that ``a.b`` is called with.
    rb"|(?P<unsafe>(?<![\w@.`])unsafe(?=[ \t]+(?!(?:as|is|in|else|where)\b)(?:[\w(\[$&!~]|[-.](?=[\w(]))))"
    rb"|@_?lifetime(?P<lifetime>\([^()]*\))"
    # The parameters of the function type would be the arguments of the attribute.
    rb"|func(?<=\bfunc)[ \t]+(?P<range>\.\.[.<])(?=[ \t]*[(<])"
    rb"|(?P<attribute>@[A-Z]\w*(?=\s+(?:@escaping\s+)?\((?:[^()]|\([^()]*\))*\)\s*(?:async|throws|->)))"
)
_SWIFT_UNREAD_WORDS = (
    b"__owned",
    b"__shared",
    b"__consuming",
    b"unsafe ",
    b"lifetime(",
    b'"/*',
    b'*/"',
    b"@Sendable",
    b"@MainActor",
    b"func ..",
)
#: A word that waits, but for one in front of a call. In a condition the grammar would take
#: the block for a closure: ``if await a.b == c {`` calls ``c`` with it.
_SWIFT_WAITING_RE = re.compile(
    rb"(?<![\w@.`])(?:await|try[?!]?)(?=[ \t])"
    rb"(?![ \t]+(?:(?:await|try[?!]?)[ \t]+)*[\w.?!]*[\w?!][(\[])"
)
#: In a ``case``, behind another statement, the function would end the ``switch``.
_SWIFT_LOCAL_ATTRIBUTE_RE = re.compile(
    rb"@(?:MainActor|Sendable|discardableResult)\b(?=\s+(?:@\w+\s+)*func\b)"
)
#: What tells the blocks of Swift code apart. Texts and comments are matched first and left out.
_SWIFT_BLOCK_TOKEN_RE = re.compile(
    rb"""(?P<hash>#+)"[\s\S]*?"(?P=hash)|"{3}[\s\S]*?(?:"{3}|\Z)|"(?:\\.|[^"\\\r\n])*"|//[^\n]*"""
    rb"|/\*[\s\S]*?(?:\*/|\Z)|(?P<open>[({\[])|(?P<close>[)}\]])|(?P<end>;)|(?P<waits>"
    + _SWIFT_WAITING_RE.pattern
    + rb")|(?P<attribute>"
    + _SWIFT_LOCAL_ATTRIBUTE_RE.pattern
    + rb")|(?<![\w#.`@$])(?P<word>repeat|if|while|switch|for(?:[ \t]+try)?(?:[ \t]+await)?)\b(?![ \t]*:)"
)
#: What shows that the braces in front of it were those of a closure in a condition.
_SWIFT_CONDITION_GOES_ON_RE = re.compile(rb"[ \t]*(?:[!=<>]=|&&|\|\||\?\?|[,.<>])")
#: ``{ (self: Self, _) in``: the grammar loses the class around a parameter of the name.
_SWIFT_SELF_PARAMETER_RE = re.compile(
    rb"\{\s*(?:\[[^\[\]{}]*\]\s*)?(?:@\w+\s+)*\((?:[^(){}]*,)?\s*(self)(?=\s*:[^{}]*?\bin\b)"
)
#: What it is read as, a name of as many bytes.
SWIFT_SELF = "\u017f\u017f"
#: The mark that joins two lines of a string, with blanks or a carriage return behind it. The
#: grammar reads it at the very end of a line only, and loses the types around the string.
_SWIFT_JOINED_LINES_RE = re.compile(rb"(?<!\\)\\(?=[ \t\r]+\n)")
_SWIFT_DIRECTIVE_RE = re.compile(rb"^[ \t]*#(if|elseif|else|endif)\b[^\r\n]*", re.MULTILINE)
#: What goes on with the value in front of an ``#if``, and what such a value ends with.
_SWIFT_GOES_ON_RE = re.compile(rb"(?:\s|//[^\n]*\n|#if\b[^\n]*\n)*\.[A-Za-z_]")
_SWIFT_VALUE_END_RE = re.compile(rb"(?:[)\]}\"?!>`]|\b(?!(?:in|return|else)\s*\Z)\w+)\s*\Z")
#: The declared operators the grammar has no rule for, by one of as many bytes it reads.
SWIFT_RANGES = {"\u2026": "...", "\u2025": "..<"}


def _is_first(source: bytes, at: int) -> bool:
    """Whether only blanks stand between *at* and the colon of a ``case``."""
    return source[max(0, at - 200) : at].rstrip().endswith(b":")


def _swift_block_spans(source: bytes) -> list[tuple[int, int]]:
    """The words that make the grammar misread a block: those of :data:`_SWIFT_WAITING_RE`
    between an ``if``, ``while``, ``switch`` or ``for`` and its block, in no brackets, and
    those of :data:`_SWIFT_LOCAL_ATTRIBUTE_RE` in a ``switch``."""
    if not _SWIFT_WAITING_RE.search(source) and not (
        b"switch" in source and _SWIFT_LOCAL_ATTRIBUTE_RE.search(source)
    ):
        return []
    spans: list[tuple[int, int]] = []
    #: What is open: a bracket, or a condition that waits for its block. With each the word
    #: it belongs to and what waits in the condition.
    held: list[tuple[bytes, bytes, list[tuple[int, int]]]] = []
    repeated = False
    for m in _SWIFT_BLOCK_TOKEN_RE.finditer(source):
        kind = m.lastgroup
        mark, word, waiting = held[-1] if held else (b"", b"", [])
        if kind == "word" and not (repeated and m[0] == b"while"):
            held.append((b"", m[0], []))
        elif kind == "waits" and word and not mark:
            waiting.append(m.span())
        elif kind == "attribute" and word == b"switch" and mark and not _is_first(source, m.start()):
            spans.append(m.span())
        elif kind == "end" and word and not mark:
            held.pop()
        elif kind == "open" and m[0] == b"{" and word and not mark:
            held[-1] = (m[0], word, waiting)
        elif kind == "open":
            held.append((m[0], b"", []))
        elif kind == "close":
            while held and not held[-1][0]:
                held.pop()
            _, word, waiting = held.pop() if held else (b"", b"", [])
            if word and word != b"repeat" and _SWIFT_CONDITION_GOES_ON_RE.match(source, m.end()):
                held.append((b"", word, []))
            else:
                spans += waiting
        repeated = kind == "close" and word == b"repeat"
    return spans + [span for mark, _, waiting in held if mark for span in waiting]


def _swift_chained_arm_spans(source: bytes) -> list[tuple[int, int]]:
    """The directives of each ``#if`` whose arms go on with the value in front of it:
    ``Text(a)``, ``#if os(iOS)``, ``.bold()``, ``#endif``. The grammar ends the value there."""
    if b"#if" not in source:
        return []
    spans: list[tuple[int, int]] = []
    around: list[bool] = []
    for m in _SWIFT_DIRECTIVE_RE.finditer(source):
        if m[1] == b"if":
            before = source[max(0, m.start() - 200) : m.start()]
            around.append(
                _SWIFT_GOES_ON_RE.match(source, m.end()) is not None
                and _SWIFT_VALUE_END_RE.search(before) is not None
            )
        if around and around[-1]:
            spans.append(m.span())
        if m[1] == b"endif" and around:
            around.pop()
    return spans


def prepare_swift_source(source: bytes) -> bytes:
    """Blank what the grammar misreads, and the directives in the middle of a value, at the
    same offsets."""
    joined = [m.span() for m in _SWIFT_JOINED_LINES_RE.finditer(source)]
    spans = [*joined, *_swift_block_spans(source), *_swift_chained_arm_spans(source)]
    source = _blank_spans(source, spans)
    if b"(self" in source or b", self" in source:
        source = _SWIFT_SELF_PARAMETER_RE.sub(
            lambda m: m[0][: m.start(1) - m.start()] + SWIFT_SELF.encode(), source
        )
    if not any(word in source for word in _SWIFT_UNREAD_WORDS):
        return source
    held = [m for m in _SWIFT_UNREAD_RE.finditer(source) if m.lastgroup is not None]
    made = bytearray(_blank_spans(source, [m.span(m.lastgroup or 0) for m in held]))
    for m in held:
        if m.lastgroup == "range":
            read_as = next(r for r, op in SWIFT_RANGES.items() if op.encode() == m["range"])
            made[m.start("range") : m.end("range")] = read_as.encode()
    return bytes(made)


def prepare_gdscript_source(source: bytes) -> bytes:
    """Blank comments that stand further out than the code they are in, at the same
    offsets. Godot ignores their indentation, the grammar ends the function there."""
    lines = source.split(b"\n")
    below = b""  # The indentation of the next line of code.
    for at in range(len(lines) - 1, -1, -1):
        line = lines[at]
        code = line.lstrip(b" \t")
        indent = line[: len(line) - len(code)]
        if code.startswith(b"#"):
            if len(below) > len(indent) and below.startswith(indent):
                text = line.rstrip(b"\r")
                lines[at] = b" " * len(text) + line[len(text) :]
        elif code.strip():
            below = indent
    return b"\n".join(lines)

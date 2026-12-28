"""Call sites as a table-driven dialect reads them.

A recogniser (topic, socket, HTTP, data) is a table of call shapes: a *head*
regex ending at the call's opening parenthesis, the extensions it applies to,
and the substrings one of which the file must contain (the library's import)
before the head is tried at all. :func:`call_sites` walks one file through such a
table and yields each call's argument list with the file's
:class:`FileStrings`, which reads the file's constants once, on first use.
:func:`call_chain` reads the calls chained onto one (``X::dispatch(...)
->onQueue('q')``, ``Echo.private(c).listen(e)``).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Protocol, TypeVar

from .js_scopes import constants_at
from .strings import (
    call_arguments,
    inline_names,
    match_paren,
    resolve_argument,
    resolve_string,
    string_constants,
    syntax_for_suffix,
    url_on_base,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Iterator

    from .base import ScanContext
    from .strings import Arg, StringSyntax


class _HasOffset(Protocol):
    offset: int


_Located = TypeVar("_Located", bound=_HasOffset)


class CallShape(Protocol):
    """What :func:`call_sites` reads from a table row."""

    head: re.Pattern[str]
    extensions: frozenset[str]
    requires: tuple[str, ...]


@dataclass(frozen=True)
class Call:
    """A table row for :func:`call_sites` with nothing but the shape."""

    head: re.Pattern[str]
    extensions: frozenset[str]
    requires: tuple[str, ...] = ()


class FileStrings:
    """One file's string syntax, and its constants, read the first time they are needed.

    ``settled`` holds names whose text is already resolved elsewhere (an
    imported module's member, a class field), holes allowed. They are inlined
    after the file's own constants have had their turn, so a local binding
    still wins.
    """

    __slots__ = ("_code", "_constants", "_pos", "_whole", "content", "settled", "syntax")

    def __init__(
        self,
        content: str,
        syntax: StringSyntax,
        code: str | None = None,
        settled: dict[str, str] | None = None,
    ) -> None:
        self.content = content
        self.syntax = syntax
        self._code = code
        self._constants: dict[str, str] | None = None
        self.settled = settled if settled is not None else {}
        self._whole: FileStrings | None = None
        self._pos = 0

    def at(self, pos: int) -> FileStrings:
        """These strings as a use at *pos* reads them (:func:`..js_scopes.constants_at`)."""
        here = FileStrings(self.content, self.syntax, self._code, self.settled)
        here._whole, here._pos = self, pos
        return here

    @property
    def constants(self) -> dict[str, str]:
        if self._constants is None:
            self._constants = (
                string_constants(self.content, self.syntax, self._code)
                if self._whole is None
                else constants_at(self._whole.constants, self.content, self._pos, self.syntax)
            )
        return self._constants

    def resolve(
        self, args: list[str], arg: Arg, normalize: Callable[[str], str | None] | None = None
    ) -> tuple[list[str], bool]:
        """:func:`..strings.resolve_argument` against this file's constants."""
        return resolve_argument(args, arg, self.syntax, self.constants, normalize)

    def text(self, expr: str) -> str | None:
        """:func:`..strings.resolve_string` for *expr*, holes allowed.

        The constants are read only when the expression alone leaves a hole
        or does not resolve, so a plain literal never pays for them.
        """
        text = resolve_string(expr, self.syntax)
        if text is None or "${" in text:
            text = resolve_string(expr, self.syntax, self.constants)
            if text is not None:
                text = url_on_base(text, self.syntax, self.constants, self.content)
        if self.settled:
            if text is None:
                return self.settled.get(expr.strip())
            if "${" in text:
                return inline_names(text, self.settled)
        return text


def file_strings(ctx: ScanContext) -> FileStrings | None:
    """The :class:`FileStrings` for *ctx*, or ``None`` for a language with no string syntax."""
    syntax = syntax_for_suffix(ctx.suffix)
    return FileStrings(ctx.content, syntax) if syntax is not None else None


def code_matches(ctx: ScanContext, pattern: re.Pattern[str]) -> Iterator[re.Match[str]]:
    """Every match of *pattern* in *ctx*'s file that does not start in a comment.

    The one match loop a recogniser should use instead of a bare ``finditer``:
    the comment check is the file's, built once and only when something matched.
    """
    for m in pattern.finditer(ctx.content):
        if not ctx.in_comment(m.start()):
            yield m


def outside_comments(ctx: ScanContext, found: Iterable[_Located]) -> Iterator[_Located]:
    """The matches in *found* (a shared recogniser's, carrying ``offset``) not in a comment."""
    for item in found:
        if not ctx.in_comment(item.offset):
            yield item


def call_arguments_uncommented(ctx: ScanContext, paren: int) -> list[str] | None:
    """The arguments of the call opening at *paren*, read with its comments blanked.

    The blanked text keeps every offset, so the scan sees the same call. A mask
    that takes ``//`` in JSX text for a comment can cost an argument, so the raw
    text is read when the blanked one yields nothing.
    """
    args = call_arguments(ctx.uncommented, paren)
    return args if args is not None else call_arguments(ctx.content, paren)


def call_sites(
    ctx: ScanContext,
    calls: Iterable[CallShape],
    strings: FileStrings | None = None,
    *,
    empty: bool = False,
    uncommented: bool = False,
) -> Iterator[tuple[CallShape, list[str], re.Match[str], FileStrings]]:
    """Each call in *ctx* one of *calls* recognises, with its argument list.

    A row is tried only on a file holding one of its ``requires`` tokens,
    each looked up once per file across every dialect, and a call in a
    comment is skipped. A call with no arguments is skipped unless *empty* is
    set: for a decorator such as ``@Get()`` the missing argument is the
    answer. Pass *strings* when the caller already holds the file's, so its
    constants are read once. The strings given back are those :meth:`FileStrings.at` the call.

    *uncommented* reads the arguments from the file's comment-blanked text,
    which the bracket scan needs: an apostrophe in a comment opens a string
    that never closes, and a comment in front of a key hides it. The raw text
    is still read when the blanked one yields no arguments, so a mask that
    takes ``//`` in JSX text for a comment costs nothing.
    """
    for call in calls:
        if ctx.suffix not in call.extensions:
            continue
        if call.requires and not ctx.has_any(call.requires):
            continue
        for m in code_matches(ctx, call.head):
            if uncommented:
                args = call_arguments_uncommented(ctx, m.end() - 1)
            else:
                args = call_arguments(ctx.content, m.end() - 1)
            if args is None or not (args or empty):
                continue
            if strings is None:
                strings = file_strings(ctx)
                if strings is None:
                    return
            yield call, args, m, strings.at(m.start())


# One link of a method chain: `->name(` (PHP) or `.name(` / `?.name(` (JS).
_CHAIN_LINK_RE = re.compile(r"\s*(?:->|\?->|\??\.)\s*(?P<name>[A-Za-z_]\w*)\s*\(")


@dataclass(frozen=True)
class ChainLink:
    """One call chained onto another: its method name, arguments and offset."""

    name: str
    args: list[str]
    offset: int


def call_chain(content: str, close: int) -> Iterator[ChainLink]:
    """The calls chained onto the one whose ``)`` is at *close*, in order."""
    pos = close + 1
    while True:
        m = _CHAIN_LINK_RE.match(content, pos)
        if m is None:
            return
        end = match_paren(content, m.end() - 1)
        if end < 0:
            return
        args = call_arguments(content, m.end() - 1, end) or []
        yield ChainLink(m.group("name"), args, m.start("name"))
        pos = end + 1


def receiver_at(content: str, start: int, qualifiers: re.Pattern[str] | None = None) -> bool:
    """Whether a name matched at *start* stands alone rather than ending another name.

    Read here rather than by a lookbehind, which would cost a head regex its
    literal start. A ``x.name`` member counts only when *qualifiers* matches
    the text before the dot (``this.``, ``window.``).
    """
    if start == 0:
        return True
    before = content[start - 1]
    if before.isalnum() or before in "_$":
        return False
    head = content[max(0, start - 16) : start]
    if not head.rstrip().endswith("."):
        return True
    return qualifiers is not None and qualifiers.search(head) is not None


_RECEIVER_NAME_RE = re.compile(r"(?<![\w$.])(?:this\s*\.\s*)?(?P<name>[A-Za-z_$][\w$]*)\s*$")


def receiver_name(content: str, dot: int) -> str | None:
    """The name a member call is made on, read back from its ``.`` at *dot*.

    ``api`` for ``api.get`` and ``this.api.get``; ``None`` for a longer chain
    (``window.api.get``) or no name at all.
    """
    m = _RECEIVER_NAME_RE.search(content, max(0, dot - 80), dot)
    return m.group("name") if m else None


# What stands before a type to declare a receiver of it: `http: ` (a parameter,
# parameter property or field) or `http = inject(` (a field).
_TYPED_RE = re.compile(r"(?P<name>[A-Za-z_$][\w$]*)\s*[?!]?\s*:\s*$")
_INJECTED_RE = re.compile(r"(?P<name>[A-Za-z_$][\w$]*)\s*(?::[^=\n]+)?=\s*inject\s*\(\s*$")
_DECLARATION_WINDOW = 120


def typed_receivers(content: str, type_re: re.Pattern[str]) -> list[str]:
    """TypeScript names declared with a type *type_re* matches, or injected with it.

    ``private http: HttpClient``, ``http = inject(HttpClient)``,
    ``@Inject('X') billing: ClientKafka``. The type must stand alone: not a
    longer name, a member (``ns.HttpClient``) or a generic.
    """
    names: list[str] = []
    for m in type_re.finditer(content):
        after = content[m.end() : m.end() + 1]
        if after and (after.isalnum() or after in "_$.<"):
            continue
        if not receiver_at(content, m.start()):
            continue
        before = content[max(0, m.start() - _DECLARATION_WINDOW) : m.start()]
        found = _TYPED_RE.search(before) or _INJECTED_RE.search(before)
        if found is not None and found.group("name") not in names:
            names.append(found.group("name"))
    return names


# `KafkaTemplate<String, Order> template;` (Java, C#): the type's generics (two
# levels deep), then the name, then what ends a field, parameter or local.
_GENERIC_ARGS_RE = re.compile(r"<(?:[^<>()]|<(?:[^<>()]|<[^<>()]*>)*>)*>")
_DECLARED_NAME_RE = re.compile(r"\??[ \t]+(?P<name>[A-Za-z_]\w*)[ \t]*[;,)=]")
# `producer = Producer(conf)`, `self._p = Producer(conf)`,
# `var p = new ProducerBuilder<K, V>(cfg)`: a constructed client assigned to a name.
_ASSIGNED_RE = re.compile(
    r"(?<![\w$.])(?:(?:this|self)\s*\.\s*)?(?P<name>[A-Za-z_$][\w$]*)\s*(?::[^=\n]+)?"
    r"(?<![=!<>])=\s*(?:await\s+)?(?:new\s+)?$"
)
_CONSTRUCTED_RE = re.compile(r"\s*(?:<(?:[^<>()]|<[^<>()]*>)*>)?\s*\(")


def declared_receivers(content: str, type_re: re.Pattern[str]) -> list[str]:
    """Names declared with, or assigned a new instance of, a type *type_re* matches.

    The Java / C# declaration ``KafkaTemplate<K, V> template``, the assignment
    ``p = Producer(conf)`` / ``var p = new ProducerBuilder<K, V>(cfg)``, and the
    annotation ``producer: Producer`` (Python, Kotlin, TypeScript). *type_re*
    bounds its own names (``\\bProducer\\b``) and spells any module qualifier
    it accepts (``(?:confluent_kafka\\.)?``): a type reached through another
    member (``other.Producer``) is not the client's. A member of an instance
    (``self.p = ...``) is named without its qualifier.

    Ceiling: a name holds for the whole file, so a second variable of the same
    name in another method is read as the client too. The caller's gate (the
    client's import) and its verbs keep that rare; scoping names to the
    declaring method is the upgrade path.
    """
    names: dict[str, None] = {}
    for m in type_re.finditer(content):
        start, end = m.start(), m.end()
        before = content[max(0, start - _DECLARATION_WINDOW) : start]
        if before.endswith("."):
            continue
        generics = _GENERIC_ARGS_RE.match(content, end)
        declared = _DECLARED_NAME_RE.match(content, generics.end() if generics else end)
        if declared is not None:
            found = declared
        elif _CONSTRUCTED_RE.match(content, end):
            found = _ASSIGNED_RE.search(before)
        else:
            found = _TYPED_RE.search(before)
        if found is not None:
            names[found.group("name")] = None
    return list(names)


# Whitespace and comments between decorators and the member they decorate.
_GAP_RE = re.compile(r"(?:\s+|//[^\n]*|/\*.*?\*/)*", re.DOTALL)
_DECORATOR_NAME_RE = re.compile(r"@[\w$.]+")
_MEMBER_RE = re.compile(
    r"(?:(?:export|default|declare|abstract|public|private|protected|static|async|readonly"
    r"|override)\s+)*(?:(?P<cls>class)\s+)?(?P<name>[A-Za-z_$][\w$]*)"
)


def decorated_member(content: str, pos: int) -> re.Match[str] | None:
    """The TypeScript class or method a decorator run continuing at *pos* decorates.

    Further decorators, their arguments and comments are stepped over. The
    match names the member (``name``) and says whether it is a class (``cls``).
    TypeScript only: Java annotation runs are read by ``framework_routes``.
    """
    while True:
        pos = _GAP_RE.match(content, pos).end()
        name = _DECORATOR_NAME_RE.match(content, pos)
        if name is None:
            return _MEMBER_RE.match(content, pos)
        pos = _GAP_RE.match(content, name.end()).end()
        if content.startswith("(", pos):
            close = match_paren(content, pos)
            if close < 0:
                return None
            pos = close + 1


__all__ = [
    "Call",
    "CallShape",
    "ChainLink",
    "FileStrings",
    "call_chain",
    "call_sites",
    "code_matches",
    "declared_receivers",
    "decorated_member",
    "file_strings",
    "outside_comments",
    "receiver_at",
    "receiver_name",
    "typed_receivers",
]

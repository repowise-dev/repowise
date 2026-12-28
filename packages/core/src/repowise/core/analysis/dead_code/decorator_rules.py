"""Decorator and annotation rules: framework registration, deprecation, deliberate disuse.

A Java or Kotlin ``modifiers`` node delivers every annotation of a declaration
as one blob (``@Override @Deprecated public``), so each rule blanks quoted
arguments and splits the blob on ``@`` before reading annotation bases. Rust,
C# and C++ attributes arrive with their brackets already stripped by the parser.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Mapping
from collections.abc import Set as AbstractSet

from ...ingestion.decorator_names import decorator_base as _decorator_base
from ...ingestion.source_mask import mask_source
from ..security.masking import mask_comments_and_strings, mask_dialect
from .constants import (
    _DELIBERATELY_UNUSED_ANNOTATIONS,
    _FRAMEWORK_DECORATOR_SUFFIXES,
    _FRAMEWORK_DECORATORS,
    _PURE_WRAPPER_DECORATOR_ATTRS,
    _PURE_WRAPPER_DECORATOR_MODULES,
)

#: Annotation bases (``@`` and any ``(...)`` tail stripped) that mark a symbol deprecated.
_DEPRECATED_DECORATOR_BASES: frozenset[str] = frozenset(
    {
        # Python / TypeScript / Scala / Swift
        "deprecated",
        "typing.deprecated",
        "warnings.deprecated",
        # Java / Kotlin (case-sensitive annotation names)
        "Deprecated",
        "kotlin.Deprecated",
        "java.lang.Deprecated",
        # C# (inner attr text after stripping [ ])
        "Obsolete",
        "System.Obsolete",
        "System.ObsoleteAttribute",
    }
)


#: Quoted literals, blanked before splitting on ``@`` so an argument such as
#: ``"/deprecated"`` or ``"@x"`` never becomes a token of its own.
_QUOTED_STR_RE: re.Pattern[str] = re.compile(r'"[^"]*"')
#: The innermost arguments, taken off again and again.
_ARGUMENTS_RE: re.Pattern[str] = re.compile(r"\([^()]*\)|<[^<>]*>")


_DOTNET_INERT: frozenset[str] = frozenset({
    "AggressiveInlining", "CanBeNull", "CanIgnoreReturnValue", "Conditional", "DebuggerHidden",
    "DebuggerNonUserCode", "DebuggerStepThrough", "DoesNotReturn", "ExcludeFromCodeCoverage",
    "Flags", "MemberNotNull", "MemberNotNullWhen", "MethodImpl", "MustUseReturnValue", "NotNull",
    "Obsolete", "Pure", "SuppressMessage", "SupportedOSPlatform",
    "UnsupportedOSPlatform",
})  # fmt: skip
_JAVA_INERT: frozenset[str] = frozenset({
    "Deprecated", "FunctionalInterface", "NonNull", "Nonnull", "Nullable", "Override", "SafeVarargs",
    "SuppressWarnings",
})  # fmt: skip
_C_INERT: frozenset[str] = frozenset({
    "always_inline", "deprecated", "fallthrough", "format", "likely", "maybe_unused", "nodiscard",
    "noinline", "noreturn", "packed", "unlikely", "unused",
})  # fmt: skip
#: Marks (attributes, annotations, decorators) that make nobody look for what they sit on, by
#: language. Any other one may: a route, a test, a command, a serializer hook. A missing entry
#: withholds a right finding; a wrong one makes "safe to delete" wrong, so leave the unsure out.
_INERT_MARKS: Mapping[str, frozenset[str]] = {
    "c": _C_INERT,
    "cpp": _C_INERT,
    "csharp": _DOTNET_INERT,
    "dart": frozenset({"Deprecated", "deprecated", "immutable", "mustCallSuper", "override", "protected"}),
    "java": _JAVA_INERT,
    "kotlin": _JAVA_INERT | {
        "Composable", "Immutable", "JvmField", "JvmOverloads", "JvmStatic", "OptIn",
        "ReadOnlyComposable", "Stable", "Suppress", "Throws",
    },
    "python": _PURE_WRAPPER_DECORATOR_ATTRS | {
        "abstractmethod", "contextmanager", "dataclass", "final", "lru_cache", "overload",
        "runtime_checkable", "total_ordering", "wraps",
    },
    # A derive counts as the traits it names.
    "rust": frozenset({
        "Clone", "Copy", "Debug", "Default", "Eq", "Hash", "Ord", "PartialEq", "PartialOrd",
        "allow", "cfg", "cold", "deny", "deprecated", "doc", "expect", "inline", "must_use",
        "repr", "track_caller", "warn",
    }),
    "vbnet": _DOTNET_INERT,
}  # fmt: skip

_AT_MARK = re.compile(r"(?<![\w$.])(@(?:\w+:)?(?:[\[(]|(?!interface\b)[A-Za-z_$][\w$.]*))")


def _js_code(path: str, text: str) -> str:
    # ArkTS is TypeScript under its own suffix.
    suffix = path[path.rfind(".") :]
    return mask_source(text, ".ts" if suffix == ".ets" else suffix, strings=True)


def _c_like_code(path: str, text: str) -> str:
    return mask_comments_and_strings(text, hash_comments=False, **mask_dialect(path))


def _as_written(_path: str, text: str) -> str:
    return text


#: How a mark is written, and what blanks a file's comments and strings first, for the languages
#: whose symbol nodes do not carry every mark: the parser keeps none of a TypeScript class, and a
#: Java field is no symbol. Python and C# nodes carry them all. Text no masker reads for certain
#: stays as written, which only finds more.
_WRITTEN_MARKS: Mapping[str, tuple[re.Pattern[str], Callable[[str, str], str]]] = {
    **dict.fromkeys(("arkts", "javascript", "typescript"), (_AT_MARK, _js_code)),
    **dict.fromkeys(("dart", "java", "kotlin"), (_AT_MARK, _c_like_code)),
    **dict.fromkeys(("astro", "gdscript", "svelte", "vue"), (_AT_MARK, _as_written)),
    **dict.fromkeys(
        ("c", "cpp"),
        (
            re.compile(
                r"\[\[([^\[\]]*)"
                r"|\b(?:__attribute__\s*\(|__declspec\s*)\(((?:[^()]|\([^()]*\))*)"
            ),
            _as_written,
        ),
    ),
    "pascal": (re.compile(r"^[ \t]*\[([A-Za-z_][^\]]{0,500})\]", re.MULTILINE), _as_written),
    "rust": (re.compile(r"#!?\[([^\]]*)"), _c_like_code),
    "vbnet": (re.compile(r"^[ \t]*<([A-Za-z_][^>]{0,500})>", re.MULTILINE), _as_written),
}
#: Languages whose marks are ``@name``. In any other one a list in brackets may hold several.
_AT_LANGUAGES: frozenset[str] = frozenset(
    {"python", *(tag for tag, (mark, _) in _WRITTEN_MARKS.items() if mark is _AT_MARK)}
)


def written_marks(path: str, language: str, read: Callable[[], str]) -> list[tuple[int, str]]:
    """``(line, mark)`` of what the source at *path* carries beyond its symbol nodes'
    ``decorators``, spelled as those are. *read* is called only where nodes miss some."""
    if language not in _WRITTEN_MARKS:
        return []
    mark, code_of = _WRITTEN_MARKS[language]
    code = code_of(path, read())
    marks: list[tuple[int, str]] = []
    line, read_to = 1, 0
    for match in mark.finditer(code):
        start = match.start(match.lastindex or 0)
        line += code.count("\n", read_to, start)
        read_to = start
        marks.append((line, match[match.lastindex or 0]))
    return marks


def unknown_mark(
    language: str, marks: Iterable[str], looked_for: AbstractSet[str] = frozenset()
) -> str | None:
    """The first of *marks* not known to be inert, or in *looked_for*, as its language writes it.

    Something may look for what carries it: a reflection scan, a container, a build step.
    """
    inert = _INERT_MARKS.get(language, frozenset()) - looked_for
    if language in _AT_LANGUAGES:
        names = {base.rpartition(":")[2] for base in _decorator_bases(marks)}
        if language == "python":
            names = {n for n in names if n.partition(".")[0] not in _PURE_WRAPPER_DECORATOR_MODULES}
        shown = "@{}"
    else:
        names, shown = attribute_names(marks, on_return=True), "[{}]"
    if language in ("c", "cpp"):
        names = {re.sub(r"^__(\w+)__$", r"\1", n) for n in names}
    first = min((n for n in names if n.rpartition(".")[2] not in inert), default=None)
    return None if first is None else shown.format(first)


#: C# attributes on a type whose reader reaches members that carry no mark of their own.
_CSHARP_MEMBER_READERS: frozenset[str] = frozenset({
    "ApiController", "ComImport", "ComVisible", "Guid", "HubName", "InterfaceType",
    "InterpolatedStringHandler", "JsonSerializable", "Mapper", "McpServerPromptType", "McpServerToolType", "MemoryDiagnoser", "ServiceContract",
})  # fmt: skip


#: ``derive(Debug, Clone)``: the names inside are the marks.
_DERIVE_RE: re.Pattern[str] = re.compile(r"\s*derive\s*\((.*)\)\s*", re.DOTALL)


def attribute_names(decorators: Iterable[str], *, on_return: bool = False) -> set[str]:
    """Each bracketed attribute's own name, ``Route`` for
    ``[Microsoft.AspNetCore.Mvc.RouteAttribute("x")]`` and two for ``[ComImport, Guid("x")]``.
    One on the return value is left out unless *on_return*."""
    out: set[str] = set()
    for raw in decorators:
        text = _DERIVE_RE.sub(r"\1", _QUOTED_STR_RE.sub("", str(raw)))
        while (bare := _ARGUMENTS_RE.sub("", text)) != text:
            text = bare
        if on_return or not text.lstrip().startswith("return:"):
            for one in text.split(","):
                name = one.rpartition(":")[2].strip()
                out.add(name.rpartition(".")[2].removesuffix("Attribute"))
    return out - {""}


def csharp_attribute_caller(method: Iterable[str], owner: Iterable[str]) -> str | None:
    """The attribute of a C# *method*, or of the type around it, whose reader may call it."""
    calling = attribute_names(method) - _DOTNET_INERT
    calling |= attribute_names(owner) & _CSHARP_MEMBER_READERS
    return min(calling, default=None)


def _declared_deliberately_unused(decorators: Iterable[str]) -> bool:
    """True when the author has written that the symbol is deliberately uncalled.

    Distinct from the framework lists, which infer a caller we cannot see.
    Read from the raw token because the base name is shared with every other
    use of the same annotation.
    """
    for blob in decorators:
        # Split per annotation: ``@Named("unused-legacy-bean")`` beside an
        # unrelated ``@SuppressWarnings`` is not the author's statement.
        for token in str(blob).split("@"):
            if not token.strip():
                continue
            base = _decorator_base(token)
            if any(
                base == name and _carries_argument(token, argument, whole)
                for name, argument, whole in _DELIBERATELY_UNUSED_ANNOTATIONS
            ):
                return True
    return False


def _carries_argument(token: str, argument: str, whole: bool) -> bool:
    """*argument* in the annotation *token*: a substring, or one whole quoted argument."""
    if not whole:
        return argument in token
    return argument in (q[1:-1].lower() for q in _QUOTED_STR_RE.findall(token))


def _is_framework_registered(
    decorators: list[str], meta_annotations: frozenset[str] = frozenset()
) -> bool:
    """Whether any decorator wires the symbol into a framework dispatcher.

    Shared by the export and internal passes so the rule cannot drift between
    them. Four spellings of one fact:

    * a known base name or dotted prefix (``@Component``, ``@app.route``);
    * a known trailing attribute on a locally named receiver (``@my_group.command``);
    * any other attribute of a receiver that is not a pure wrapper
      (``@nox.session``), see :func:`_is_receiver_registration`;
    * a registration verb as the final segment, dotted or bare: ``register``
      exactly or a ``register_`` stem (``@register_drainer``), never a past
      participle such as ``@registered_only``.

    A qualified annotation is also matched by its type name, and
    *meta_annotations* names the repo's own annotation classes that carry one
    of these (a Compose multipreview).
    """
    bases = _decorator_bases(decorators)
    type_names = [n for n in (b.rsplit(".", 1)[-1] for b in bases) if n[:1].isupper()]
    if any(b.startswith(_FRAMEWORK_DECORATORS) for b in (*bases, *type_names)):
        return True
    if not meta_annotations.isdisjoint(bases):
        return True
    if any(b.endswith(_FRAMEWORK_DECORATOR_SUFFIXES) for b in bases):
        return True
    if any(_is_receiver_registration(b) for b in bases):
        return True
    return any(
        segment == "register" or segment.startswith("register_")
        for segment in (b.rsplit(".", 1)[-1] for b in bases)
    )


def _decorator_bases(decorators: Iterable[str]) -> list[str]:
    """The base name of every annotation in *decorators*, one per ``@`` token."""
    return [
        _decorator_base(token)
        for blob in decorators
        for token in _QUOTED_STR_RE.sub('""', str(blob)).split("@")
        if token.strip()
    ]


def _is_receiver_registration(base: str) -> bool:
    """Whether a dotted decorator hands the symbol to a receiver object.

    ``@nox.session`` or ``@mcp.tool()``: any ``recv.attr`` is a registration
    unless it is a pure wrapper (functools, typing, ``@x.setter``), which
    returns the function for an ordinary caller. A capitalised last segment is
    a qualified type name (``@java.lang.Deprecated``), not a receiver method.

    Ceiling: matched on the text, so an aliased wrapper module
    (``import functools as ft``) reads as a registration, which only hides a finding.
    """
    receiver, _, attr = base.rpartition(".")
    if not receiver or not (attr[:1].islower() or attr.startswith("_")):
        return False
    if receiver.split(".", 1)[0] in _PURE_WRAPPER_DECORATOR_MODULES:
        return False
    return attr not in _PURE_WRAPPER_DECORATOR_ATTRS


def _is_symbol_deprecated(sym_name: str, decorators: list[str]) -> bool:
    """True when the name ends ``_DEPRECATED``/``_LEGACY``/``_COMPAT`` or an annotation says deprecated."""
    if any(sym_name.endswith(s) for s in ("_DEPRECATED", "_LEGACY", "_COMPAT")):
        return True
    for raw in decorators:
        cleaned = _QUOTED_STR_RE.sub('""', raw)
        # A bare attribute (Rust/C#/C++ ``deprecated``) is one token.
        for token in cleaned.split("@"):
            token = token.strip()
            if not token:
                continue
            base = _decorator_base(token)
            if base in _DEPRECATED_DECORATOR_BASES or base.lower() == "deprecated":
                return True
    return False

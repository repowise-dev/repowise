"""C/C++ registration-macro symbol synthesis.

A swathe of C++ idioms wire functions and types into a runtime registry
at static-initialisation time. The compiler emits no call edge, so the
referenced symbols look orphaned to a static analyzer that only sees
the tree-sitter AST:

  - ``PYBIND11_MODULE(name, m) { m.def("foo", &foo); }`` — Python
    binding entry point.
  - ``BOOST_PYTHON_MODULE(name) { ... }`` — Boost.Python equivalent.
  - ``DEFINE_string(NAME, DEFAULT, HELP)`` / ``ABSL_FLAG(T, NAME, ...)``
    — gflags / Abseil flag definitions which materialise a
    ``FLAGS_NAME`` global at static-init time.
  - ``DECLARE_LOG_CATEGORY_EXTERN(NAME, ...)`` /
    ``DECLARE_LOG_CATEGORY_CLASS(NAME, ...)`` / ``DEFINE_LOG_CATEGORY(NAME)`` /
    ``DEFINE_LOG_CATEGORY_STATIC(NAME, ...)`` — Unreal Engine log categories.
  - ``IMPLEMENT_MODULE(Impl, Name)`` / ``IMPLEMENT_GAME_MODULE(Impl, Name)`` /
    ``IMPLEMENT_PRIMARY_GAME_MODULE(Impl, Name, "Game")`` — Unreal Engine
    module entry points.

This module emits the *symbols* those macros materialise so the rest of
the graph treats them like the parser had seen them in source. File-
level reachability (e.g. marking the whole TU as an entry point because
``PYBIND11_MODULE`` is present) lives in :mod:`graph_warmups` — it can
mutate graph node attributes; the synthesis pass can only add Symbol
records the parser appends to its symbol list.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

from ...models import FileInfo, Symbol
from ._helpers import build_synthetic_symbol

if TYPE_CHECKING:
    from tree_sitter import Node


# Regex catalog — every match emits one synthetic symbol.
#
# Each entry: (pattern, kind, name_group, parent, signature_template).
# We use plain regex instead of walking the AST: most of these macros
# look like function calls to tree-sitter (``call_expression`` whose
# function is an ``identifier``), and traversing the AST adds nothing
# over a precompiled regex on the source text.

_PYBIND11_MODULE_RE = re.compile(
    r"\bPYBIND11(?:_EMBEDDED)?_MODULE\s*\(\s*([A-Za-z_]\w*)\s*,",
)
_BOOST_PY_MODULE_RE = re.compile(
    r"\bBOOST_PYTHON_MODULE(?:_INIT)?\s*\(\s*([A-Za-z_]\w*)\s*\)",
)
_NAPI_MODULE_RE = re.compile(
    r"\bNAPI_MODULE\s*\(\s*([A-Za-z_]\w*)\s*,",
)

# gflags: DEFINE_bool / DEFINE_string / DEFINE_int32 / DEFINE_double / …
_GFLAGS_DEFINE_RE = re.compile(
    r"\bDEFINE_(?:bool|string|int32|int64|uint32|uint64|double|float)\s*"
    r"\(\s*([A-Za-z_]\w*)\s*,",
)
# Abseil: ABSL_FLAG(type, name, default, help)
_ABSL_FLAG_RE = re.compile(
    r"\bABSL_FLAG\s*\(\s*[^,]+,\s*([A-Za-z_]\w*)\s*,",
)

# Unreal Engine: log categories and module registration macros.
_UE_DECLARE_LOG_RE = re.compile(
    r"\b(DECLARE_LOG_CATEGORY_(?:EXTERN|CLASS))\s*\(\s*([A-Za-z_]\w*)\s*,",
)
_UE_DEFINE_LOG_RE = re.compile(
    r"\bDEFINE_LOG_CATEGORY\s*\(\s*([A-Za-z_]\w*)\s*\)",
)
_UE_DEFINE_LOG_STATIC_RE = re.compile(
    r"\bDEFINE_LOG_CATEGORY_STATIC\s*\(\s*([A-Za-z_]\w*)\s*,",
)
_UE_IMPLEMENT_MODULE_RE = re.compile(
    r"\b(IMPLEMENT_(?:PRIMARY_GAME_|GAME_)?MODULE)\s*\(\s*"
    r"[A-Za-z_][\w:]*(?:\s*<[^;{}()]*>)?\s*,\s*([A-Za-z_]\w*)\s*[,)]",
)

# (pattern, kind, raw_group, name_fmt, sig_fmt, visibility, is_declaration)
_CATALOG: tuple[tuple[re.Pattern[str], str, int, str, str, str, bool], ...] = (
    (_PYBIND11_MODULE_RE, "module", 1, "{raw}", "PYBIND11_MODULE({raw}, ...)", "public", False),
    (_BOOST_PY_MODULE_RE, "module", 1, "{raw}", "BOOST_PYTHON_MODULE({raw})", "public", False),
    (_NAPI_MODULE_RE, "module", 1, "{raw}", "NAPI_MODULE({raw}, ...)", "public", False),
    (_GFLAGS_DEFINE_RE, "variable", 1, "FLAGS_{raw}", "DEFINE_*({raw}, …)", "public", False),
    (_ABSL_FLAG_RE, "variable", 1, "FLAGS_{raw}", "ABSL_FLAG(…, {raw}, …)", "public", False),
    (_UE_DECLARE_LOG_RE, "variable", 2, "{raw}", "{macro}({raw}, ...)", "public", True),
    (_UE_DEFINE_LOG_RE, "variable", 1, "{raw}", "DEFINE_LOG_CATEGORY({raw})", "public", False),
    (
        _UE_DEFINE_LOG_STATIC_RE,
        "variable",
        1,
        "{raw}",
        "DEFINE_LOG_CATEGORY_STATIC({raw}, ...)",
        "private",
        False,
    ),
    (_UE_IMPLEMENT_MODULE_RE, "module", 2, "{raw}", "{macro}(..., {raw})", "public", False),
)


# Tokens that, if absent from the source, mean none of the patterns
# above can match — cheap reject path before running every regex.
_FAST_REJECT_TOKENS = (
    "PYBIND11_MODULE",
    "BOOST_PYTHON_MODULE",
    "NAPI_MODULE",
    "DEFINE_",
    "ABSL_FLAG",
    "DECLARE_LOG_CATEGORY_",
    "IMPLEMENT_MODULE",
    "IMPLEMENT_GAME_MODULE",
    "IMPLEMENT_PRIMARY_GAME_MODULE",
)
_FAST_REJECT_RE = re.compile("|".join(map(re.escape, _FAST_REJECT_TOKENS)))

# Comments, string/char literals and preprocessor directives, scanned from
# file start so ``/*`` or ``//`` inside a string cannot mask later code.
_NON_CODE_RE = re.compile(
    r"^[ \t]*#(?:[^\\\r\n/\"]|\\\r?\n|\\|/\*(?s:.*?)\*/|/(?![/*])|\"(?:[^\"\\\r\n]|\\.)*\"?)*"
    r"|//(?:[^\\\r\n]|\\\r?\n|\\)*"
    r"|/\*(?s:.*?)(?:\*/|\Z)"
    r"|(?<!\w)(?:u8|u|U|L)?R\"(?P<delim>[^()\\ \t\v\f\r\n]{0,16})\((?s:.*?)\)(?P=delim)\""
    r"|\"(?:[^\"\\\r\n]|\\\r?\n|\\.)*\"?"
    r"|(?<!\w)(?:u8|u|U|L)?'(?:[^'\\\r\n]|\\.)*'?",
    re.MULTILINE,
)
_NON_NEWLINE_RE = re.compile(r"[^\r\n]")


def _line_of(src: str, offset: int) -> int:
    """Return 1-based line number for a byte offset within ``src``."""
    return src.count("\n", 0, offset) + 1


def _blank_keeping_newlines(match: re.Match[str]) -> str:
    return _NON_NEWLINE_RE.sub(" ", match.group(0))


def _code_only(src: str) -> str:
    """Blank comments, strings and preprocessor directives while keeping line numbers."""
    return _NON_CODE_RE.sub(_blank_keeping_newlines, src)


def cpp_macro_synthetic_symbols(
    root: Node, src: str, file_info: FileInfo
) -> list[Symbol]:
    """Emit synthetic symbols for static-init registration macros."""
    # Cheap reject — vast majority of C/C++ TUs don't use any of these.
    if _FAST_REJECT_RE.search(src) is None:
        return []

    code = _code_only(src)
    out: list[Symbol] = []
    for pattern, kind, raw_group, name_fmt, sig_fmt, visibility, is_declaration in _CATALOG:
        for m in pattern.finditer(code):
            raw = m.group(raw_group)
            line = _line_of(code, m.start())
            out.append(
                build_synthetic_symbol(
                    name=name_fmt.format(raw=raw),
                    kind=kind,
                    signature=sig_fmt.format(raw=raw, macro=m.group(1)),
                    start_line=line,
                    end_line=line,
                    file_info=file_info,
                    parent_name=None,
                    visibility=visibility,
                    is_declaration=is_declaration,
                )
            )

    return out

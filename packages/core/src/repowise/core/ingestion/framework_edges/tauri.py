"""Tauri frontend-to-Rust command edges.

A Tauri frontend invokes Rust commands by string name through ``invoke(...)``
imported from ``@tauri-apps/api/core`` (v2), ``@tauri-apps/api/tauri`` (v1),
``@tauri-apps/api`` (v1 barrel), or through ``window.__TAURI__``. Each command
is a Rust function carrying ``#[tauri::command]`` (with or without arguments
such as ``(async)``).

Emits a ``framework`` edge from the calling frontend file to the command's
Rust file (naming the invoked commands in ``imported_names``) and a
``framework_binds`` edge from the enclosing frontend symbol to the Rust
command symbol. Dynamic names and command names defined more than once draw
no edge.
"""

from __future__ import annotations

import re
from bisect import bisect_right
from typing import TYPE_CHECKING, Any

from ...symbol_spans import symbol_at
from ..models import TS_JS_LANGUAGES
from ..sfc_source import prepare_source
from ..symbol_identity import module_symbol_id
from .aura import _file_edge, _line_of
from .base import DetectionContext, FrameworkHandler, add_symbol_edge, source_text

if TYPE_CHECKING:
    import networkx as nx

    from ..resolvers import ResolverContext

_TAURI_MODULES = frozenset({"@tauri-apps/api/core", "@tauri-apps/api/tauri", "@tauri-apps/api"})
_SFC_LANGUAGES = frozenset({"svelte", "vue", "astro"})
_TAURI_COMMAND_RE = re.compile(r"^(?:::)?tauri::command(?:\s*\(.*\))?$", re.DOTALL)
_WINDOW_INVOKE_RE = (
    r"(?<![\w.$])window\s*\??\.\s*__TAURI__"
    r"(?:\s*\??\.\s*(?:core|tauri))?\s*\??\.\s*invoke\b"
)
_FIRST_ARG_CMD_RE = re.compile(r"""\s*(["'`])([A-Za-z_]\w*)\1\s*[,)]""")
_TYPE_ARG_TOKEN_RE = re.compile(
    r"""'(?:[^'\\]|\\.)*'|"(?:[^"\\]|\\.)*"|`(?:[^`\\]|\\.)*`|=>|[<>{};]"""
)
_CODE_TOKEN_RE = re.compile(
    r"""//[^\n]*|/\*.*?(?:\*/|\Z)|'(?:[^'\\\n]|\\.)*'|"(?:[^"\\\n]|\\.)*"|[`{}]""",
    re.DOTALL,
)
_TEMPLATE_END_RE = re.compile(r"(?:\\.|[^`$\\]|\$(?!\{))*(`|\$\{)?", re.DOTALL)
_ANGLE_DELTA = {"<": 1, ">": -1}
_BRACE_DELTA = {"{": 1, "}": -1}


def _is_tauri_command(sym: Any) -> bool:
    return sym.kind == "function" and any(
        _TAURI_COMMAND_RE.match(d.strip()) for d in sym.decorators
    )


def _tauri_commands(parsed_files: dict[str, Any]) -> dict[str, tuple[str, str]]:
    """Map uniquely named ``#[tauri::command]`` functions to ``(file, symbol_id)``."""
    seen: dict[str, tuple[str, str] | None] = {}
    rust_commands = (
        (path, sym)
        for path, parsed in parsed_files.items()
        if parsed.file_info.language == "rust"
        for sym in parsed.symbols
        if _is_tauri_command(sym)
    )
    for path, sym in rust_commands:
        seen[sym.name] = None if sym.name in seen else (path, sym.id)
    return {name: target for name, target in seen.items() if target is not None}


def _record_binding(
    module_path: str, binding: Any, direct: set[str], namespaces: set[str]
) -> None:
    if binding.is_module_alias:
        namespaces.add(binding.local_name)
    elif binding.exported_name == "invoke":
        direct.add(binding.local_name)
    elif module_path == "@tauri-apps/api" and binding.exported_name in ("core", "tauri"):
        namespaces.add(binding.local_name)


def _tauri_bindings(parsed: Any) -> tuple[set[str], set[str]]:
    """Return ``(direct_invoke_names, namespace_names)`` imported from ``@tauri-apps/api``."""
    direct: set[str] = set()
    namespaces: set[str] = set()
    for imp in parsed.imports:
        if imp.type_only or imp.module_path not in _TAURI_MODULES:
            continue
        for binding in imp.bindings:
            _record_binding(imp.module_path, binding, direct, namespaces)
    return direct, namespaces


def _blank_comment(text: str) -> str:
    return re.sub(r"[^\n]", " ", text)


def _scan_template_chunk(
    text: str, pos: int, starts: list[int], ends: list[int], brace_stack: list[int]
) -> tuple[str, int]:
    """Consume one literal chunk of a template string up to ``${`` or closing `` ` ``."""
    m = _TEMPLATE_END_RE.match(text, pos)
    if m is None:
        return "", len(text)
    end = m.end()
    starts.append(pos)
    ends.append(end)
    if m.group(1) == "${":
        brace_stack.append(0)
    return text[pos:end], end


def _mask_comments_and_strings(text: str, language: str) -> tuple[str, list[int], list[int]]:
    """Blank comments while keeping newlines; return non-interpolated string spans."""
    if language in _SFC_LANGUAGES:
        text = prepare_source(language, text.encode("utf-8")).decode("utf-8")
    out: list[str] = []
    starts: list[int] = []
    ends: list[int] = []
    brace_stack: list[int] = []
    pos = 0
    n = len(text)
    while pos < n:
        m = _CODE_TOKEN_RE.search(text, pos)
        if m is None:
            out.append(text[pos:])
            break
        out.append(text[pos : m.start()])
        tok = m.group(0)
        pos = m.end()
        if tok.startswith(("//", "/*")):
            out.append(_blank_comment(tok))
        elif tok[0] in "'\"":
            starts.append(m.start())
            ends.append(pos)
            out.append(tok)
        elif tok == "`":
            out.append("`")
            starts.append(m.start())
            ends.append(pos)
            chunk, pos = _scan_template_chunk(text, pos, starts, ends, brace_stack)
            out.append(chunk)
        else:
            out.append(tok)
            pos = _handle_brace(text, tok, pos, out, starts, ends, brace_stack)
    return "".join(out), starts, ends


def _handle_brace(
    text: str,
    tok: str,
    pos: int,
    out: list[str],
    starts: list[int],
    ends: list[int],
    brace_stack: list[int],
) -> int:
    if not brace_stack:
        return pos
    if tok == "{":
        brace_stack[-1] += 1
        return pos
    if brace_stack[-1] > 0:
        brace_stack[-1] -= 1
        return pos
    brace_stack.pop()
    chunk, pos = _scan_template_chunk(text, pos, starts, ends, brace_stack)
    out.append(chunk)
    return pos


def _in_string(pos: int, starts: list[int], ends: list[int]) -> bool:
    idx = bisect_right(starts, pos) - 1
    return idx >= 0 and pos < ends[idx]


def _skip_ws(text: str, pos: int) -> int:
    n = len(text)
    while pos < n and text[pos].isspace():
        pos += 1
    return pos


def _skip_type_args(text: str, pos: int) -> int:
    """Advance past an optional TypeScript ``<...>`` type-argument list."""
    pos = _skip_ws(text, pos)
    if pos >= len(text) or text[pos] != "<":
        return pos
    depth = 0
    braces = 0
    for m in _TYPE_ARG_TOKEN_RE.finditer(text, pos):
        tok = m.group(0)
        depth += _ANGLE_DELTA.get(tok, 0)
        braces = max(0, braces + _BRACE_DELTA.get(tok, 0))
        if tok == ">" and depth == 0:
            return m.end()
        if tok == ";" and braces == 0:
            return len(text)
    return len(text)


def _callee_pattern(direct: set[str], namespaces: set[str]) -> re.Pattern[str]:
    parts = [_WINDOW_INVOKE_RE]
    if direct:
        names = "|".join(re.escape(n) for n in sorted(direct))
        parts.append(rf"(?<![\w.$])(?:{names})\b")
    if namespaces:
        ns = "|".join(re.escape(n) for n in sorted(namespaces))
        parts.append(rf"(?<![\w.$])(?:{ns})(?:\s*\??\.\s*(?:core|tauri))?\s*\??\.\s*invoke\b")
    return re.compile("|".join(parts))


def _iter_invokes(text: str, language: str, direct: set[str], namespaces: set[str]):
    """Yield ``(command_name, line)`` for each literal Tauri ``invoke(...)`` call."""
    masked, starts, ends = _mask_comments_and_strings(text, language)
    for m in _callee_pattern(direct, namespaces).finditer(masked):
        if _in_string(m.start(), starts, ends):
            continue
        pos = _skip_ws(masked, _skip_type_args(masked, m.end()))
        if pos >= len(masked) or masked[pos] != "(":
            continue
        arg = _FIRST_ARG_CMD_RE.match(masked, pos + 1)
        if arg is not None:
            yield arg.group(2), _line_of(masked, m.start())


def _candidate_text(
    path: str, parsed: Any, source_map: dict[str, bytes], has_import: bool
) -> str:
    if not has_import:
        raw = source_map.get(path)
        if raw is not None and b"__TAURI__" not in raw:
            return ""
    text = source_text(path, parsed, source_map)
    return text if has_import or "__TAURI__" in text else ""


def _scan_frontend_file(
    graph: nx.DiGraph,
    path: str,
    parsed: Any,
    commands: dict[str, tuple[str, str]],
    source_map: dict[str, bytes],
    file_edges: dict[tuple[str, str], set[str]],
) -> int:
    direct, namespaces = _tauri_bindings(parsed)
    text = _candidate_text(path, parsed, source_map, bool(direct or namespaces))
    if not text:
        return 0
    count = 0
    for cmd_name, line in _iter_invokes(text, parsed.file_info.language, direct, namespaces):
        target = commands.get(cmd_name)
        if target is None:
            continue
        target_file, target_sym = target
        enclosing = symbol_at(parsed.symbols, line)
        caller_sym = enclosing.id if enclosing is not None else module_symbol_id(path)
        count += add_symbol_edge(graph, caller_sym, target_sym, hint_source="tauri_command")
        file_edges.setdefault((path, target_file), set()).add(cmd_name)
    return count


def _add_tauri_edges(
    graph: nx.DiGraph,
    parsed_files: dict[str, Any],
    ctx: ResolverContext,
) -> int:
    commands = _tauri_commands(parsed_files)
    if not commands:
        return 0
    source_map: dict[str, bytes] = getattr(ctx, "source_map", None) or {}
    file_edges: dict[tuple[str, str], set[str]] = {}
    count = 0
    for path in sorted(parsed_files):
        parsed = parsed_files[path]
        if parsed.file_info.language in TS_JS_LANGUAGES:
            count += _scan_frontend_file(graph, path, parsed, commands, source_map, file_edges)
    for (src, dst), names in sorted(file_edges.items()):
        count += _file_edge(graph, src, dst, names)
    return count


class _TauriHandler:
    def detect(self, dctx: DetectionContext) -> bool:
        has_fe = any(p.file_info.language in TS_JS_LANGUAGES for p in dctx.parsed_files.values())
        return has_fe and any(
            _is_tauri_command(sym)
            for p in dctx.parsed_files.values()
            if p.file_info.language == "rust"
            for sym in p.symbols
        )

    def add_edges(
        self,
        graph: nx.DiGraph,
        parsed_files: dict[str, Any],
        ctx: ResolverContext,
        path_set: set[str],
    ) -> int:
        return _add_tauri_edges(graph, parsed_files, ctx)


HANDLERS: list[FrameworkHandler] = [_TauriHandler()]

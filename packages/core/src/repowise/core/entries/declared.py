"""The commands, tools and public API a repository declares in code.

They are declared, not inferred, so they are read from what declares them:

* Python: the decorators the parser keeps on each symbol (``@x.command("init")``,
  ``@mcp.tool()``), and the names a top-level package re-exports from its
  ``__init__.py``.
* Go: ``cobra.Command{Use: "x", RunE: fn}`` literals, and a ``Name() string``
  method returning a literal on a type that has ``Run`` (simplecobra).

Routes come from the route reader (:mod:`repowise.core.workspace.repo_routes`).

argparse sub-parsers and JS/TS commander commands name no handler where they are
declared, so :func:`text_commands` lists them apart.

Ceiling: decorator and literal patterns per framework family. Not covered:
yargs, Java/C# attributes.
"""

from __future__ import annotations

import re
from collections.abc import Collection, Iterable, Mapping
from typing import Any

from repowise.core.analysis.execution_graph import is_excluded_execution_path
from repowise.core.ingestion.source_mask import mask_source
from repowise.core.ingestion.symbol_identity import file_of_symbol, make_symbol_id

from .model import API, CLI, TOOL, Entry
from .programs import script_for
from .source import LineReader, file_paths

_CLI_DECO = re.compile(
    r"^@(?:\w+\.)*(?:command|group)\s*\(\s*(?:name\s*=\s*)?(?:[\"']([\w-]+)[\"'])?"
)
_TOOL_DECO = re.compile(r"^@(?:\w+\.)*tool\b")
_GO_NAME = re.compile(r"^func \(\w+ \*?(\w+)\) Name\(\) string \{")
_GO_RETURN = re.compile(r'\s*return "([\w-]+)"')
_GO_USE = re.compile(r"\bUse:\s*\"([\w-]+)")
_GO_RUN = re.compile(r"\bRunE?:\s*(?:\w+\.)?(\w+)\s*[,}]?\s*$")
# ``from .mod import a, b`` or the parenthesised multi-line form.
_REEXPORT = re.compile(r"^from \.([\w.]*) import (?:\(([^)]*)\)|([^\n(]+))$", re.M)
_re_comment = re.compile(r"#[^\n]*")
_INIT = re.compile(r"(?:src/)?\w+/__init__\.py")
_CALLABLE = ("function", "method")
# Commands no decorator declares: argparse sub-parsers and JS/TS commander.
_ARGPARSE = re.compile(r"\.add_parser\(\s*[\"']([\w-]+)[\"']")
_COMMANDER = re.compile(r"\.command\(\s*['\"]([\w-]+)")


def text_commands(
    paths: Iterable[str], read: LineReader, program: str = "", named: Collection[str] = ()
) -> list[Entry]:
    """CLI commands declared by a call rather than a decorator, one per declaration.

    The node is the file: the handler a sub-parser dispatches to is not named
    at the declaration, so these are listed for readers and not walked. *named*
    are the files a manifest names, which count wherever they sit.
    """
    out: list[Entry] = []
    for path in sorted(p for p in paths if p in named or not is_excluded_execution_path(p)):
        if not path.endswith((".py", ".js", ".mjs", ".ts")):
            continue
        python = path.endswith(".py")
        lines = read(path)
        text = "\n".join(lines)
        if (".add_parser(" if python else ".command(") not in text:
            continue
        rx = _ARGPARSE if python else _COMMANDER
        found = [(i, m) for i, line in enumerate(lines) for m in rx.finditer(line)]
        if not found:
            continue
        # A declaration quoted in a comment or a string is none.
        code = mask_source(text, ".py" if python else ".js", strings=True).split("\n")
        for i, m in found:
            if code[i][m.start()] == ".":
                out.append(Entry(path, CLI, _cli_name(program, m.group(1)), f"{path}:{i + 1}"))
    return out


def entry_cite(graph: Any, entry: Entry) -> str:
    """``path:line`` where *entry* is declared: its symbol's first line, or its own node."""
    attrs = graph.nodes.get(entry.node, {}) if entry.node in graph else {}
    path, line = attrs.get("file_path"), attrs.get("start_line")
    return f"{path}:{line}" if path and line else entry.source or file_of_symbol(entry.node)


def _cli_name(program: str, command: str) -> str:
    return command if not program or command == program else f"{program} {command}"


def _span(node: str, attrs: Mapping[str, Any]) -> str:
    """``path:line`` of a symbol, or its path when the line is not known."""
    path, line = attrs.get("file_path") or file_of_symbol(node), attrs.get("start_line")
    return f"{path}:{line}" if line else path


def _decorator_entry(node: str, attrs: Mapping[str, Any], program: str) -> Entry | None:
    """The entry a Python decorator declares on *node*, if any."""
    name = attrs.get("name") or ""
    for text in attrs.get("decorators") or ():
        if m := _CLI_DECO.match(text):
            if not m.group(1) and re.search(r"\bgroup\s*\(", text):
                continue  # an unnamed top-level group is the program, not a command
            command = m.group(1) or re.sub(r"_(command|cmd)$", "", name).replace("_", "-")
            return Entry(node, CLI, _cli_name(program, command), _span(node, attrs))
        if _TOOL_DECO.match(text):
            return Entry(node, TOOL, name, _span(node, attrs))
    return None


def _symbols_by_file(graph: Any) -> dict[str, list[tuple[str, str]]]:
    """``file -> [(name, node)]`` for functions and methods, in node order."""
    out: dict[str, list[tuple[str, str]]] = {}
    for node, attrs in graph.nodes(data=True):
        if attrs.get("node_type") == "symbol" and attrs.get("kind") in _CALLABLE:
            out.setdefault(attrs.get("file_path") or "", []).append((attrs.get("name") or "", node))
    return out


def _first_named(symbols: Iterable[tuple[str, str]]) -> dict[str, str]:
    """``name -> node``, the first symbol under each name."""
    out: dict[str, str] = {}
    for name, node in symbols:
        out.setdefault(name, node)
    return out


def _go_named_command(
    path: str, lines: list[str], i: int, graph: Any, program: str
) -> Entry | None:
    """simplecobra: ``func (c *x) Name() string { return "lit" }`` on a type with ``Run``."""
    m = _GO_NAME.match(lines[i])
    lit = _GO_RETURN.match(lines[i + 1]) if m and i + 1 < len(lines) else None
    node = make_symbol_id(path, m.group(1), "Run") if m else ""
    if not lit or node not in graph:
        return None
    return Entry(node, CLI, _cli_name(program, lit.group(1)), f"{path}:{i + 1}")


def _go_line_entry(
    path: str, lines: list[str], i: int, ctx: tuple[Mapping[str, str], Any, str]
) -> Entry | None:
    names, graph, program = ctx
    if _GO_NAME.match(lines[i]):
        return _go_named_command(path, lines, i, graph, program)
    m = _GO_USE.search(lines[i])  # cobra.Command{Use: "x", RunE: fn}
    if m is None:
        return None
    run = next((r for r in map(_GO_RUN.search, _literal_body(lines, i)) if r), None)
    if run is None or run.group(1) not in names:
        return None
    return Entry(names[run.group(1)], CLI, _cli_name(program, m.group(1)), f"{path}:{i + 1}")


def _literal_body(lines: list[str], i: int) -> list[str]:
    """Lines of the command literal opened at *i*: up to the next ``Use:`` (40 at most)."""
    window = lines[i : i + 40]
    nxt = next((k for k in range(1, len(window)) if _GO_USE.search(window[k])), len(window))
    return window[:nxt]


def _go_file_entries(
    path: str, lines: list[str], names: Mapping[str, str], graph: Any, program: str
) -> Iterable[Entry]:
    for i in range(len(lines)):
        entry = _go_line_entry(path, lines, i, (names, graph, program))
        if entry is not None:
            yield entry


def _python_public_api(
    paths: Iterable[str], by_file: Mapping[str, list[tuple[str, str]]], read: LineReader
) -> Iterable[Entry]:
    """Functions and public methods a top-level package re-exports by name."""
    for init in paths:
        if not _INIT.fullmatch(init) or init.split("/")[-2].startswith("test"):
            continue
        pkg = init.rsplit("/", 1)[0]
        for module, wrapped, plain in _REEXPORT.findall("\n".join(read(init))):
            names = _re_comment.sub("", wrapped or plain)
            src = f"{pkg}/{module.replace('.', '/')}.py" if module else init
            if src not in by_file:
                src = f"{pkg}/{module.replace('.', '/')}/__init__.py"
            yield from _reexported(src, names, by_file.get(src, []), init)


def _reexported(src: str, names: str, symbols: list[tuple[str, str]], init: str) -> Iterable[Entry]:
    for part in names.split(","):
        bits = [b.strip() for b in part.strip().split(" as ")]
        if not bits[0].isidentifier() or bits[-1].startswith("_"):
            continue
        name, alias = bits[0], bits[-1]
        prefix = f"{src}::{name}::"
        for method, node in symbols:
            if node == make_symbol_id(src, name):
                yield Entry(node, API, alias, init)
            elif node.startswith(prefix) and not method.startswith("_"):
                yield Entry(node, API, f"{alias}.{method}", init)


def _production(graph: Any, path: str) -> bool:
    is_test = graph.nodes.get(path, {}).get("is_test")
    return bool(path) and not is_excluded_execution_path(path, is_test=is_test)


def _decorated_entries(
    graph: Any, program: str, scripts: Mapping[str, str], named: Collection[str]
) -> Iterable[Entry]:
    for node, attrs in graph.nodes(data=True):
        if attrs.get("node_type") != "symbol" or attrs.get("kind") not in _CALLABLE:
            continue
        path = attrs.get("file_path") or ""
        entry = _decorator_entry(node, attrs, script_for(path, scripts, program))
        if entry and (path in named or _production(graph, path)):
            yield entry


def _go_entries(
    by_file: Mapping[str, list[tuple[str, str]]], graph: Any, read: LineReader, program: str
) -> Iterable[Entry]:
    for path in sorted(p for p in by_file if p.endswith(".go") and _production(graph, p)):
        yield from _go_file_entries(path, read(path), _first_named(by_file[path]), graph, program)


def declared_entries(
    graph: Any,
    read: LineReader,
    program: str = "",
    scripts: Mapping[str, str] | None = None,
    named: Collection[str] = (),
) -> list[Entry]:
    """Every declared command and tool, plus a Python library's public API.

    *scripts* maps each console script to its entry module's package path, so a
    command is named after the script that reaches it; *program* is the fallback.
    *named* are the files a manifest names, which count wherever they sit.
    """
    by_file = _symbols_by_file(graph)
    inits = sorted(p for p in file_paths(graph) if _production(graph, p))
    out: dict[str, Entry] = {}
    for entry in (
        *_decorated_entries(graph, program, scripts or {}, named),
        *_go_entries(by_file, graph, read, program),
        *_python_public_api(inits, by_file, read),
    ):
        out.setdefault(entry.node, entry)
    return sorted(out.values(), key=lambda e: e.node)

"""Live source reads behind every symbol slice get_answer serves.

One bounded disk read per file, and the two views taken of it: a symbol's body
at its indexed bounds, and its full declaration line as written.
"""

from __future__ import annotations

import re
from pathlib import Path

from repowise.server.mcp_server._helpers import read_repo_file_text
from repowise.server.mcp_server.tool_answer.config import (
    _MATCHED_SYMBOL_SOURCE_LINES,
    _MAX_RICH_SIG_LINES,
)


def _read_repo_text(repo_root: Path | None, file_path: str) -> str | None:
    """Read a repo file's live text, refusing paths outside the root.

    The single disk read shared by the bounds gate and the signature/body
    slices below, so a hydrated file is read once rather than once per helper.
    """
    return read_repo_file_text(repo_root, file_path, allow_extracted=False)


def _read_symbol_source(
    repo_root: Path | None,
    file_path: str,
    start_line: int,
    end_line: int,
    max_lines: int = _MATCHED_SYMBOL_SOURCE_LINES,
    *,
    text: str | None = None,
) -> str | None:
    """Return the literal source body for a symbol, bounded to max_lines.

    The code itself, so synthesis can answer "how does X work" without hedging.
    ``text`` passes in source the caller already read, so a file is read once.
    """
    if start_line < 1:
        return None
    if text is None:
        text = _read_repo_text(repo_root, file_path)
    if text is None:
        return None
    lines = text.splitlines()
    if start_line > len(lines):
        return None
    hi = end_line if end_line and end_line >= start_line else start_line + max_lines
    hi = min(hi, start_line + max_lines, len(lines))
    body = "\n".join(lines[start_line - 1 : hi])
    return body


def with_statement(body: str | None, start_line: int, anchor: dict) -> str | None:
    """*body* with its minified line cut to the part that sets the asked value.

    ``_statement`` is the ``(line, part)`` the value stage found (value_lines.py);
    a body without that line is returned as it is, a missing body is the part.
    """
    if not (statement := anchor.get("_statement")):
        return body
    line, part = statement
    if not body:
        return f"... {part} ..."
    lines = body.split("\n")
    if 0 <= line - start_line < len(lines):
        lines[line - start_line] = f"... {part} ..."
    return "\n".join(lines)


# Where a signature stops when it does not end in a Python colon: after the
# closing paren of the parameter list (with an optional return annotation), at a
# trailing brace, or at a semicolon (an abstract/interface member).
_SIG_TERMINATOR_RE = re.compile(r"\)\s*(?:->[^:{]*)?\s*[:{]|\{\s*$|;\s*$")


def _read_signature_from_source(
    repo_root: Path | None, file_path: str, start_line: int, *, text: str | None = None
) -> str | None:
    """Read the symbol's actual signature line from disk.

    Returns the def/class line (or its multi-line continuation) verbatim from
    the source file. Captures everything WikiSymbol.signature strips:
      * base classes for `class Foo(Bar, Baz):`
      * decorators (one line above the def)
      * full type annotations across line continuations

    ``text`` reuses the caller's already-read source (see _read_symbol_source).
    None on any failure — caller falls back to the stored signature.
    """
    if text is None:
        text = _read_repo_text(repo_root, file_path)
    if text is None:
        return None
    lines = text.splitlines()
    if not lines or start_line < 1 or start_line > len(lines):
        return None
    # Walk forward up to _MAX_RICH_SIG_LINES until we close the parenthesis
    # group (Python signatures often span multiple lines for type hints).
    sig_lines: list[str] = []
    paren_depth = 0
    for i in range(start_line - 1, min(start_line - 1 + _MAX_RICH_SIG_LINES, len(lines))):
        line = lines[i]
        sig_lines.append(line.strip())
        paren_depth += line.count("(") - line.count(")")
        stripped = line.rstrip()
        # A trailing colon alone misses one-line bodies and brace languages.
        if paren_depth <= 0 and (
            stripped.endswith(":") or _SIG_TERMINATOR_RE.search(stripped)
        ):
            break
    if not sig_lines:
        return None
    return " ".join(sig_lines)

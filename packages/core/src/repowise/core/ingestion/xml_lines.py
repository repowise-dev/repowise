"""Parse an XML build file into an ``ElementTree`` element, keeping each element's line.

``xml.etree`` drops source positions, and a declared version must cite its
line. This drives expat (the parser ``xml.etree`` itself uses) into a
``TreeBuilder``, so callers keep the ``ElementTree`` API and tag spelling
(``{namespace}tag``). Like ``ET.parse`` it fetches no external entity.
"""

from __future__ import annotations

import re
from pathlib import Path
from xml.etree import ElementTree as ET
from xml.parsers import expat

# The encoding an XML declaration names, for documents expat cannot decode itself.
_DECLARED_ENCODING_RE = re.compile(rb"""^\s*<\?xml[^>]*encoding\s*=\s*["']([\w.:-]+)["']""")


def _qualified(name: str) -> str:
    """expat's ``uri}local`` as ElementTree's ``{uri}local``."""
    return "{" + name if "}" in name else name


def _build(data: bytes, encoding: str | None) -> tuple[ET.Element, dict[ET.Element, int]]:
    parser = expat.ParserCreate(encoding, "}")
    builder = ET.TreeBuilder()
    lines: dict[ET.Element, int] = {}

    def start(tag: str, attrs: dict[str, str]) -> None:
        element = builder.start(_qualified(tag), {_qualified(k): v for k, v in attrs.items()})
        lines[element] = parser.CurrentLineNumber

    parser.StartElementHandler = start
    parser.EndElementHandler = lambda tag: builder.end(_qualified(tag))
    parser.CharacterDataHandler = builder.data
    parser.buffer_text = True
    parser.Parse(data, True)
    return builder.close(), lines


def parse_with_lines(path: Path) -> tuple[ET.Element, dict[ET.Element, int]]:
    """*path*'s root element and each element's 1-based start line.

    Raises ``ET.ParseError`` on malformed XML and ``OSError`` when the file
    cannot be read, as ``ET.parse`` does. A document in an encoding expat
    does not know (``windows-1252``, ``shift_jis``) is decoded through its
    declaration, and one whose declared encoding Python does not know either
    raises ``ET.ParseError``.
    """
    data = path.read_bytes()
    try:
        return _build(data, None)
    except (expat.ExpatError, ValueError, LookupError) as exc:
        # expat raises ValueError for a multi-byte codec it cannot drive (``shift_jis``)
        # and LookupError for an unknown name; both retry through Python's codecs.
        declared = _DECLARED_ENCODING_RE.match(data)
        unknown = (
            not isinstance(exc, expat.ExpatError)
            or exc.code == expat.errors.codes[expat.errors.XML_ERROR_UNKNOWN_ENCODING]
        )
        if not (unknown and declared):
            raise ET.ParseError(str(exc)) from exc
        try:
            text = data.decode(declared.group(1).decode("ascii"))
        except (LookupError, UnicodeDecodeError) as decode_exc:
            raise ET.ParseError(str(decode_exc)) from decode_exc
    try:
        return _build(text.encode("utf-8"), "utf-8")
    except (expat.ExpatError, ValueError) as exc:
        raise ET.ParseError(str(exc)) from exc


__all__ = ["parse_with_lines"]

"""Local Source Map v3 positions for every profile reader, before symbol loading.

Only checkout-relative external maps are read, flat or indexed (``sections``,
as Turbopack writes them). Inline and remote maps are refused explicitly; no
source content embedded in a map is trusted as checkout source. Sources are
checkout-relative paths, or webpack's ``webpack://<namespace>/<path>`` form;
Turbopack's ``turbopack:///[turbopack]/...`` names no checkout file.
Positions remain subject to the normal frame resolver.
"""

from __future__ import annotations

import json
import posixpath
import re
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass, replace
from itertools import pairwise
from urllib.parse import unquote, urlsplit

from repowise.core.code_origin import path_origin
from repowise.core.frame_resolver import ProfileFrame, dirty_path_checker, frame_paths

from .format_v1 import EvidenceFormatError
from .profile_formats.model import ProfileRun, frame_language

_COMMENT = re.compile(r"^\s*//[#@]\s*sourceMappingURL=(\S+)\s*$")
_DIGITS = {c: i for i, c in enumerate(
    "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/"
)}


def _refuse(detail: str) -> EvidenceFormatError:
    return EvidenceFormatError(
        f"cannot use source map: {detail}",
        "provide a local Source Map v3 file with checkout-relative sources and matching positions",
    )


def _relative(base: str, reference: str) -> str:
    try:
        parsed = urlsplit(reference)
    except ValueError:
        raise _refuse("invalid map or source URL") from None
    if parsed.scheme or parsed.netloc or parsed.query or parsed.fragment:
        raise _refuse("only local relative paths are supported")
    decoded = unquote(parsed.path).replace("\\", "/")
    if decoded.startswith("/") or ":" in decoded:
        raise _refuse("an absolute path is outside the map's checkout")
    path = posixpath.normpath(posixpath.join(posixpath.dirname(base), decoded))
    if path == ".." or path.startswith("../"):
        raise _refuse("a path escapes the checkout")
    return path


def _webpack_source(
    map_path: str, reference: str, exists: Callable[[str], bool] | None
) -> str | None:
    """A ``webpack://<namespace>/<path>`` source as a checkout path, else None.

    Webpack names a source relative to its build context, a directory the map
    sits under (the project root, or a package root in a monorepo), not to the
    map. The deepest ancestor of the map where the file exists wins; with none,
    the path reads from the map's directory like a plain relative source.
    A module that names no file (``webpack://_N_E/?abc`` for CSS, a path with
    a drive letter or a NUL) gets a path that is never a checkout file, so a frame in
    it stays unjoined instead of refusing every other source in the map.
    """
    try:
        parsed = urlsplit(reference)
    except ValueError:
        raise _refuse("invalid map or source URL") from None
    if _turbopack_module(parsed.scheme, parsed.path):
        return posixpath.join(posixpath.dirname(map_path), "<turbopack module>")
    if parsed.scheme != "webpack":
        return None
    # A loader's query or fragment (``?vue&type=script``) is ignored: the path joins.
    decoded = unquote(parsed.path).lstrip("/").replace("\\", "/")
    base = posixpath.dirname(map_path)
    if not decoded or ":" in decoded or "\0" in decoded:
        return posixpath.join(base, "<webpack module>")
    candidates: list[str] = []
    while True:
        path = posixpath.normpath(posixpath.join(base, decoded))
        if path != ".." and not path.startswith("../"):
            candidates.append(path)
        if not base:
            break
        base = posixpath.dirname(base)
    if not candidates:
        raise _refuse("a path escapes the checkout")
    return next((c for c in candidates if exists and exists(c)), candidates[0])


def _turbopack_module(scheme: str, path: str) -> bool:
    """Whether a source names a Turbopack module rather than a checkout file.

    Turbopack names its own runtime (``turbopack:///[turbopack]/...``), Next's
    internals (``[next]``) and CSS modules (``[project]/x.module.css
    [app-ssr]``) this way, and a JSON module by a relative path that runs into
    one (``../x.json.[json].cjs/turbopack:///x.json``); the project's own code
    it names by a plain relative path. None is a checkout file, so a frame
    there stays unjoined.
    """
    return scheme == "turbopack" or "/turbopack:///" in unquote(path)


def _named(exc: EvidenceFormatError, rel: str) -> EvidenceFormatError:
    """Name the bundle: one unusable map or position refuses the whole profile."""
    return EvidenceFormatError(f"{exc} (in {rel})", exc.hint)


def _vlq(segment: str) -> list[int]:
    values: list[int] = []
    value = shift = 0
    for char in segment:
        digit = _DIGITS.get(char)
        if digit is None or shift > 35:
            raise _refuse("invalid VLQ mappings")
        value |= (digit & 31) << shift
        if digit & 32:
            shift += 5
        else:
            values.append(-(value >> 1) if value & 1 else value >> 1)
            value = shift = 0
    if shift or len(values) not in (1, 4, 5):
        raise _refuse("invalid mapping segment")
    return values


@dataclass(frozen=True)
class _Position:
    column: int
    source: str | None = None
    line: int = 0
    original_column: int = 0
    name: str = ""


def _decode(
    text: str,
    map_path: str,
    exists: Callable[[str], bool] | None = None,
    widths: list[int] | None = None,
) -> list[list[_Position]]:
    try:
        data = json.loads(text)
    except (ValueError, RecursionError):
        raise _refuse(f"{map_path} is not valid JSON") from None
    if isinstance(data, dict) and data.get("version") == 3 and "sections" in data:
        return _decode_sections(data, map_path, exists, widths)
    return _decode_map(data, map_path, exists)


def _decode_map(
    data: object, map_path: str, exists: Callable[[str], bool] | None
) -> list[list[_Position]]:
    if not isinstance(data, dict) or data.get("version") != 3 or "sections" in data:
        raise _refuse("expected a version 3 map")
    sources, names, mappings = data.get("sources"), data.get("names", []), data.get("mappings")
    source_root = data.get("sourceRoot", "")
    if (not isinstance(sources, list) or not all(isinstance(s, str) for s in sources)
            or not isinstance(names, list) or not all(isinstance(n, str) for n in names)
            or not isinstance(mappings, str) or not isinstance(source_root, str)):
        raise _refuse("invalid sources, names or mappings")
    # Check sourceRoot separately so an absolute source cannot hide it.
    prefix = _relative(map_path, source_root + "/") if source_root else posixpath.dirname(map_path)
    paths = [_webpack_source(map_path, source, exists)
             or _relative(posixpath.join(prefix, "_"), source) for source in sources]
    return _decode_lines(mappings, paths, names)


def _decode_sections(
    data: dict[str, object],
    map_path: str,
    exists: Callable[[str], bool] | None,
    widths: list[int] | None = None,
) -> list[list[_Position]]:
    """An indexed map (``sections``, what Turbopack writes) as one map's lines.

    Each section's own map is decoded as any map and laid at its offset: its
    first line's columns shift by the offset's column, its lines by the
    offset's line, and it runs until the next section starts (the last one to
    the bundle's end, when the bundle's line *widths* are known). A line two
    sections share (one starts mid-line) is left unmapped: a writer that
    counts that offset's column in other units than V8 (Next 16.0 counts a
    four-byte character as one column, V8 as two) would put the boundary in
    the wrong place. Refused: sections out of order or overlapping (a
    section mapping a position at or past the next one's start), a ``url``
    section, a nested index, a ``mappings`` beside ``sections``, and an
    offset outside the bundle's text.
    """
    sections = data["sections"]
    if "mappings" in data or not isinstance(sections, list):
        raise _refuse("invalid indexed map")
    offsets = [_section_offset(section, widths) for section in sections]
    if any(b <= a for a, b in pairwise(offsets)):
        raise _refuse("indexed map sections are not ordered")
    lines: list[list[_Position]] = [[] for _ in widths or ()]
    for i, (start, section) in enumerate(zip(offsets, sections, strict=True)):
        end = offsets[i + 1] if i + 1 < len(offsets) else None
        _lay_section(lines, start, end, _decode_map(section["map"], map_path, exists))
    for line, column in offsets:
        if column and line < len(lines):
            lines[line] = []
    return lines


def _section_offset(section: object, widths: list[int] | None) -> tuple[int, int]:
    """An indexed map section's offset, checked: an inline map, inside the bundle."""
    offset = section.get("offset") if isinstance(section, dict) else None
    if not isinstance(offset, dict) or "url" in section or "map" not in section:
        raise _refuse("an indexed map section needs an offset and an inline map")
    line, column = _offset_value(offset, "line"), _offset_value(offset, "column")
    if widths is not None and (line >= len(widths) or column > widths[line]):
        raise _refuse("an indexed map section starts outside the bundle")
    return line, column


def _offset_value(offset: dict[str, object], key: str) -> int:
    value = offset.get(key)
    if not isinstance(value, int) or isinstance(value, bool) or value < 0:
        raise _refuse("invalid indexed map offset")
    return value


def _lay_section(
    lines: list[list[_Position]],
    start: tuple[int, int],
    end: tuple[int, int] | None,
    decoded: list[list[_Position]],
) -> None:
    """*decoded*, one section's lines, laid into *lines* from *start*; a
    position at or past *end* (the next section's start) refuses the map."""
    line, column = start
    for k, positions in enumerate(decoded):
        row = line + k
        while len(lines) <= row:
            lines.append([])
        for position in positions:
            at = position.column + (column if k == 0 else 0)
            if end is not None and (row, at) >= end:
                raise _refuse("indexed map sections overlap")
            lines[row].append(replace(position, column=at))


def _decode_lines(mappings: str, paths: list[str], names: list[str]) -> list[list[_Position]]:
    source = original_line = original_column = name = 0
    lines: list[list[_Position]] = []
    for encoded_line in mappings.split(";"):
        column = 0
        positions: list[_Position] = []
        for encoded in encoded_line.split(",") if encoded_line else ():
            fields = _vlq(encoded)
            previous_column = column
            column += fields[0]
            if column < previous_column:
                raise _refuse("generated columns are not ordered")
            if len(fields) == 1:
                positions.append(_Position(column))
                continue
            source += fields[1]
            original_line += fields[2]
            original_column += fields[3]
            if not 0 <= source < len(paths) or min(original_line, original_column) < 0:
                raise _refuse("mapping position is out of range")
            label = ""
            if len(fields) == 5:
                name += fields[4]
                if not 0 <= name < len(names):
                    raise _refuse("mapping name is out of range")
                label = names[name]
            positions.append(_Position(column, paths[source], original_line + 1,
                                       original_column + 1, label))
        lines.append(positions)
    return lines


def _load_map(
    rel: str,
    read_lines: Callable[[str], Sequence[str] | None],
    generated: bool,
    exists: Callable[[str], bool],
) -> tuple[str, list[list[_Position]]] | None:
    try:
        return _read_map(rel, read_lines, exists)
    except EvidenceFormatError as exc:
        if generated:
            return None  # Unusable build output stays a library frame, as before.
        raise _named(exc, rel) from None


def _read_map(
    rel: str, read_lines: Callable[[str], Sequence[str] | None],
    exists: Callable[[str], bool],
) -> tuple[str, list[list[_Position]]] | None:
    lines = read_lines(rel)
    tail = [line for line in reversed(lines or ()) if line.strip()][:5]
    match = next((m for line in tail if (m := _COMMENT.fullmatch(line))), None)
    if match is None:
        return None
    map_path = _relative(rel, match[1])
    map_lines = read_lines(map_path)
    if map_lines is None:
        raise _refuse(f"{map_path} is missing")
    widths = [len(line.encode("utf-16-le")) // 2 for line in lines or ()]
    return map_path, _decode("\n".join(map_lines), map_path, exists, widths)


def _position(line: int, column: int | None, lines: list[list[_Position]]) -> _Position | None:
    """The original position of generated *line* and 1-based *column*, or None where the map gives it none.

    A generated position the map leaves unmapped (tsc's shebang line, a helper
    the compiler wrote) has no original source; the frame is skipped, not the
    profile. A column-less frame on a line with several mapped segments is
    refused, since it cannot say which one ran; so is a line past the map's
    end, which says the map was not built from this bundle.
    """
    if not 1 <= line <= len(lines):
        # Past the map's last line: the map was not built from this bundle.
        raise _refuse("the frame's line is outside the map")
    positions = lines[line - 1]
    if all(p.source is None for p in positions):
        return None
    if column is None:
        if len(positions) != 1 or positions[0].column != 0:
            raise _refuse("the frame has no column to distinguish mapped positions")
        position: _Position | None = positions[0]
    else:
        position = next((p for p in reversed(positions) if p.column < column), None)
    return position if position is not None and position.source is not None else None


#: Script files whose original positions are checked as a function's start.
_SCRIPT_SUFFIXES = (".js", ".mjs", ".cjs", ".jsx", ".ts", ".mts", ".cts", ".tsx")
#: What a function's start can read as from its column on: a parameter list,
#: generic parameters, ``async``, ``function``, a generator's ``*``, or one
#: bare arrow parameter.
_FUNCTION_TAIL_RE = re.compile(r"[(<*]|async\b|function\b|[A-Za-z_$][\w$]*\s*=>")
#: A function's or method's own name at its column: after ``function``, or
#: after nothing but modifiers (a method), then its parameter list.
_NAMED_HEAD_RE = re.compile(
    r".*\bfunction\s*\*?\s*|\s*(?:(?:export|default|async|static|public|private|protected"
    r"|override|readonly|abstract|declare|get|set|accessor)\s+)*\*?\s*#?"
)
_NAMED_TAIL_RE = re.compile(r"[\w$]+\s*(?:<[^()]*>\s*)?\(")


def _in_source(lines: Sequence[str] | None, line: int, column: int) -> bool:
    """Whether 1-based *line* and *column* (UTF-16 units, as maps count) lie in
    the original source: a position an error's frame ran at, whatever starts
    there. A stale map points past a line's end."""
    if lines is None or not 1 <= line <= len(lines):
        return False
    return column >= 1 and (column - 1) * 2 <= len(lines[line - 1].encode("utf-16-le"))


def _mapped_name(frame: ProfileFrame, mapped: str | None, executing: bool) -> str:
    """A mapped frame's name: the map's name at a function's start, or the
    frame's own for a position that ran (the map names the token there)."""
    if executing:
        return frame.function
    return mapped or frame.function


def _starts_function_at(lines: Sequence[str] | None, line: int, column: int) -> bool:
    """Whether a function can start at 1-based *line* and *column* of a script.

    A profile names where each function starts; a minifier's map can put an
    inlined function or a bundler's module wrapper on the original position of
    a call or of the statement before it (``return hash(getAppSecret())``), so
    an original position that no function can start at is not that function.
    """
    if lines is None:
        return True  # A source not in the checkout (a dependency) is not read here.
    if not 1 <= line <= len(lines):
        return False
    text = lines[line - 1]
    # Map columns count UTF-16 code units, as V8's do.
    units = text.encode("utf-16-le")
    if (column - 1) * 2 > len(units):
        return False
    head = units[: (column - 1) * 2].decode("utf-16-le", errors="replace")
    tail = units[(column - 1) * 2 :].decode("utf-16-le", errors="replace")
    if _FUNCTION_TAIL_RE.match(tail):
        return True
    return bool(_NAMED_TAIL_RE.match(tail) and _NAMED_HEAD_RE.fullmatch(head))


#: Maps one frame is followed through after its bundle's own: a facade package
#: that re-bundles another package's ``dist`` needs one, a deeper build a few
#: more. Past this the chain is treated as a loop.
MAX_CHAINED_MAPS = 8

#: An inner bundle on a chain: its lines' lengths (UTF-16, as maps count
#: columns) and its map's decoded lines.
_Link = tuple[list[int], list[list[_Position]]]


def _inside(widths: list[int], position: _Position) -> bool:
    """Whether *position* lies within a file whose lines are *widths* long."""
    return 1 <= position.line <= len(widths) and position.original_column <= widths[position.line - 1] + 1


def _follow(position: _Position, load: Callable[[str], _Link | None]) -> _Position | None:
    """*position* carried through the maps its source names in turn, or None.

    A package that re-bundles another's build (a facade over a ``dist/*.mjs``
    that has its own map) maps a frame into JavaScript that is itself
    compiled, so its position is looked up again in that file's map, the way
    a source map composer does. *load* returns the map a source names, None
    when it names none (the chain ends at that source), and raises when it
    names one that cannot be used. Any link that does not hold (an unusable
    map, a position past the inner bundle's text or one its map leaves
    unmapped or does not reach, a cycle, more than :data:`MAX_CHAINED_MAPS`
    maps) gives None: the frame stays unjoined rather than land on a guessed
    position.
    """
    seen: set[str] = set()
    while position.source is not None:
        try:
            mapping = load(position.source)
        except EvidenceFormatError:
            return None
        if mapping is None:
            return position
        if position.source in seen or len(seen) >= MAX_CHAINED_MAPS:
            return None
        seen.add(position.source)
        widths, lines = mapping
        if not _inside(widths, position):
            return None  # The outer map was not built from this inner bundle.
        try:
            inner = _position(position.line, position.original_column, lines)
        except EvidenceFormatError:
            return None
        if inner is None:
            return None
        # The innermost map's name wins; the outer one names the inner bundle's identifier.
        position = replace(inner, name=inner.name or position.name)
    return None


def _chained_map(
    source: str,
    read_lines: Callable[[str], Sequence[str] | None],
    exists: Callable[[str], bool],
    is_dirty: Callable[[str], bool],
    origins: Mapping[str, str] | None,
) -> _Link | EvidenceFormatError | None:
    """The map a mapped *source* names, None when the chain ends there, else the error.

    Only checkout JavaScript is followed; a dependency or a source in another
    language ends the chain as it is. A source or map that differs from the
    indexed commit is an error, as for the bundle itself.
    """
    if frame_language(source) != "javascript":
        return None
    if ((origins or {}).get(source) or path_origin(source)) == "vendored":
        return None
    try:
        mapping = _read_map(source, read_lines, exists)
    except EvidenceFormatError as exc:
        return exc
    if mapping is None:
        return None
    if is_dirty(source) or is_dirty(mapping[0]):
        return _refuse("the bundle or map differs from the indexed commit")
    text = read_lines(source) or ()
    return [len(line.encode("utf-16-le")) // 2 for line in text], mapping[1]


def _generated_position(
    frame: ProfileFrame,
    lines: list[list[_Position]],
    bundle: Sequence[str] | None,
    rel: str,
    executing: bool,
) -> _Position | None:
    """The original position of *frame*'s place in bundle *rel*, or None.

    A column past the end of the bundle's line is no position the bundle
    has: the map would hand it the line's last segment, so it places
    nowhere. A frame the map cannot place refuses a profile, which names
    function starts, and skips an error frame alone.
    """
    if 1 <= frame.line <= len(lines) and _past_line_end(bundle, frame.line, frame.column):
        return None  # a row the map has and the bundle does not, or past the line's end
    try:
        return _position(frame.line, frame.column, lines)
    except EvidenceFormatError as exc:
        if not executing:
            raise _named(exc, rel) from None
        return None  # one error frame the map cannot place: skipped, the rest still map


#: What ends a line of script, as engines and source maps count lines.
_SCRIPT_LINE_END_RE = re.compile("\r\n|[\n\r  ]")


def _script_lines(text: Sequence[str] | None) -> list[str] | None:
    """*text* split where a script's lines end: U+2028 and U+2029 too, which
    V8 and every map count and a checkout reader does not."""
    if text is None:
        return None
    return _SCRIPT_LINE_END_RE.split("\n".join(text))


def _past_line_end(bundle: Sequence[str] | None, line: int, column: int | None) -> bool:
    """Whether *line*, or 1-based *column* (UTF-16 units) on it, lies past the
    end of *bundle*: a line the bundle lacks, or a column beyond the one just
    after the line's last character (where a module wrapper on an empty line
    starts), as :func:`_inside` reads an inner bundle."""
    if bundle is None:
        return False
    if not 1 <= line <= len(bundle):
        return True
    return column is not None and column > len(bundle[line - 1].encode("utf-16-le")) // 2 + 1


def remap_profile(
    run: ProfileRun,
    *,
    root: str,
    read_lines: Callable[[str], Sequence[str] | None] | None,
    origins: Mapping[str, str] | None = None,
    dirty_paths: Collection[str] = (),
    executing: bool = False,
) -> ProfileRun:
    """Map JavaScript frames without changing stack indices or weights.

    A column-less format can use a line only when it has one mapped segment;
    otherwise it cannot distinguish functions on that line and is refused.
    A frame at a position the map leaves unmapped, or at a column past the
    end of the bundle's line, is skipped as ``not_indexed``.
    Generated files with a usable map are included; vendored files stay libraries.

    *executing* maps positions that ran (an error's stack) rather than
    function starts: no function need start at the mapped position, and the
    frame keeps its own name, which the resolver checks
    (:func:`~repowise.core.frame_resolver.resolve_frames`); the map's name at
    a position is the token there, not the function it runs in.
    """
    if read_lines is None:
        return run
    cache: dict[str, tuple[str, list[list[_Position]]] | None] = {}
    known: dict[str, bool] = {}

    def exists(path: str) -> bool:
        # Ceiling: read_lines reads the whole file; a stat-only probe would be
        # cheaper for maps with many sources. Each path is probed once per run.
        if path not in known:
            known[path] = read_lines(path) is not None
        return known[path]

    is_dirty = dirty_path_checker(root, dirty_paths)
    chained: dict[str, _Link | EvidenceFormatError | None] = {}

    def load_chained(source: str) -> _Link | None:
        # A mapped source that is JavaScript naming its own map (a facade's inner bundle).
        if source not in chained:
            chained[source] = _chained_map(source, read_lines, exists, is_dirty, origins)
        found = chained[source]
        if isinstance(found, EvidenceFormatError):
            raise found
        return found

    sources: dict[str, Sequence[str] | None] = {}

    def original(source: str) -> Sequence[str] | None:
        # A dependency's own source is not checked: its frames stay libraries.
        if source not in sources:
            vendored = ((origins or {}).get(source) or path_origin(source)) == "vendored"
            sources[source] = None if vendored else read_lines(source)
        return sources[source]

    scripts: dict[str, list[str] | None] = {}
    # A position that ran need not be where a function starts, but it must exist.
    starts_at = _in_source if executing else _starts_function_at
    frames: list[ProfileFrame] = []
    for frame in run.frames:
        paths = frame_paths([frame], root=root) if frame.language == "javascript" else set()
        rel = next(iter(paths), None)
        origin = ((origins or {}).get(rel) or path_origin(rel)) if rel else None
        if rel is None or origin == "vendored":
            frames.append(frame)
            continue
        if rel not in cache:
            cache[rel] = _load_map(rel, read_lines, origin == "generated", exists)
        mapping = cache[rel]
        if mapping is None:
            frames.append(frame)
            continue
        map_path, lines = mapping
        if is_dirty(rel) or is_dirty(map_path):
            raise _refuse("the bundle or map differs from the indexed commit")
        if rel not in scripts:
            scripts[rel] = _script_lines(original(rel))
        position = _generated_position(frame, lines, scripts[rel], rel, executing)
        if position is not None:
            position = _follow(position, load_chained)
        if (
            position is not None
            and position.source is not None
            and position.source.lower().endswith(_SCRIPT_SUFFIXES)
            and frame.column is not None
            and not starts_at(original(position.source), position.line, position.original_column)
        ):
            position = None  # No function starts there: not this frame's function.
        base = root.replace("\\", "/").rstrip("/") + "/"
        if position is None or position.source is None:
            # A path that is never a checkout file: the frame counts as
            # ``not_indexed`` and the rest of the profile still joins.
            unmapped = posixpath.join(posixpath.dirname(rel), "<unmapped position>")
            frames.append(replace(frame, path=base + unmapped))
            continue
        frames.append(replace(frame, path=base + position.source,
                              line=position.line, column=position.original_column,
                              function=_mapped_name(frame, position.name, executing)))
    return replace(run, frames=tuple(frames))

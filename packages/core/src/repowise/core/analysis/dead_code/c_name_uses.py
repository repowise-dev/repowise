"""A C/C++ symbol whose name is written outside its own declaration is used.

A C or C++ symbol needs no import to be used, and most of its uses carry no
graph edge either: a callback passed to ``SetTimer``, a function reached
through a ``#define`` alias, a P/Invoke export named in a C# attribute, an
icall registered in a table header, a ``.def`` EXPORTS line, a member defined
in the ``.cpp`` beside its header. So for these languages a name written
anywhere outside a declaration of it, in any indexed file or in a file ingestion
could not read, is a use, and the finding is dropped. It is the C/C++
counterpart of Python's ``local_refs``, widened to every file because a C/C++
name is global to the program.

One declaration can introduce several names.
``typedef struct _ARM64_VFP_STATE {...} ARM64_VFP_STATE, *PARM64_VFP_STATE;``
declares four for one struct, and code uses whichever it likes; an enum is used
through its enumerators. Those names come from the declaration's own text,
because the grammar emits one symbol per declaration and pointer declarators
never become symbols at all.

What does not count: the declaration itself, any other declaration of the same
name (the header prototype of a ``.cpp`` function, an overload's header line),
comments and prose strings in C-family code (a ``// FunctionName`` banner is
not a call) and documentation files. Everything else counts, so an unrelated symbol sharing the name costs a
true finding. That is the direction precision asks for.

A macro can also build a name that no file writes whole
(``&api_##name``). Which names it builds is not known, so a symbol such a
macro may name is in doubt (:func:`doubt_macro_built_names`).
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from collections.abc import Set as AbstractSet
from functools import lru_cache
from pathlib import PurePosixPath

from ...ingestion.languages.registry import REGISTRY
from ...ingestion.traverser import CYTHON_EXTENSIONS
from .constants import _NON_CODE_LANGUAGES, _PREPROCESSED_LANGUAGES
from .mentions import IDENTIFIER_RE, Mentions, searchable_token
from .models import DeadCodeFindingData, drop_used
from .risk_factors import Doubt
from .token_cache import scanned

#: Kinds a C/C++ type declaration's finding can carry.
TYPE_KINDS: frozenset[str] = frozenset({"struct", "class", "enum", "union", "type_alias"})

#: Lines read past a declaration's recorded end for the ``} Alias, *PAlias;``
#: tail, which a struct specifier's span stops short of when the closing brace
#: and the declarators sit on separate lines.
_TAIL_LINES = 3

#: Lines of a definition, from its first, that may still be its header: the
#: name sits one line below a return type written on its own line.
DEFINITION_HEADER_LINES = 3

_IDENT = re.compile(r"[A-Za-z_]\w*")
_COMMENT = re.compile(r"/\*.*?\*/|//[^\n]*", re.DOTALL)
#: Comments, skipping string literals so ``"http://x"`` is not read as one.
_COMMENT_OR_STRING = re.compile(
    rb'"(?:\\.|[^"\\\n])*"|\'(?:\\.|[^\'\\\n])*\'|/\*.*?\*/|//[^\n]*', re.DOTALL
)
_NOT_NEWLINE = re.compile(rb"[^\n]")
_WHITESPACE = re.compile(rb"\s")
_TAG = re.compile(r"\b(?:struct|union|enum|class)\s+([A-Za-z_]\w*)")
_ENUMERATOR = re.compile(r"^\s*([A-Za-z_]\w*)\s*(?:=|$)")

#: A ``#define`` with its continuation lines: the name, the parameters, the body.
_DEFINE = re.compile(
    rb"^[ \t]*#[ \t]*define[ \t]+(\w+)(?:\(([^)]*)\))?((?:\\\r?\n|[^\n])*)", re.MULTILINE
)
#: A run starts at a word's first letter only: a long word is read once, not from each letter.
_PASTED = re.compile(rb"(?<!\w)\w++(?:[\s\\]*+##[\s\\]*+\w++)+")
_WORD = re.compile(rb"\w+")
#: A macro invoked at the start of a line, up to its first nested parenthesis.
_FILE_SCOPE_MACRO = re.compile(rb"^([A-Z][A-Z0-9_]{2,})[ \t]*\(([^()]*)", re.MULTILINE)
#: Shortest fixed part that tells the names a macro builds from any other name.
_MIN_PASTED_LEN = 3

#: ``{name: [(path, first line, last line), ...]}``: where a symbol of that name
#: is declared, so an occurrence there is not a use.
DeclarationSites = Mapping[str, list[tuple[str, int, int]]]


def is_preprocessed(path: str) -> bool:
    """Whether *path* is in a language the preprocessor reaches into."""
    return REGISTRY.from_extension(PurePosixPath(path).suffix) in _PREPROCESSED_LANGUAGES


@lru_cache(maxsize=1)
def _lines(blob: bytes) -> list[bytes]:
    """Split once for the many findings of one header, which come in a row."""
    return blob.split(b"\n")


def declared_names(finding: DeadCodeFindingData, blob: bytes) -> list[str]:
    """The finding's name plus the tag, typedef aliases and enumerators it adds."""
    names = [finding.symbol_name or ""]
    if finding.symbol_kind not in TYPE_KINDS or finding.start_line is None:
        return names
    lines = _lines(blob)[finding.start_line - 1 : (finding.end_line or 0) + _TAIL_LINES]
    text = _COMMENT.sub(" ", b"\n".join(lines).decode("utf-8", "ignore"))
    text = "\n".join(line for line in text.split("\n") if not line.lstrip().startswith("#"))
    open_at = text.find("{")
    close_at = _matching_brace(text, open_at)
    if close_at >= 0:
        names.extend(_typedef_names(text, open_at, close_at))
        if finding.symbol_kind == "enum":
            names.extend(_enumerators(text[open_at + 1 : close_at]))
    return list(dict.fromkeys(names))


def _typedef_names(text: str, open_at: int, close_at: int) -> list[str]:
    """The tag and declarator names of a ``typedef struct _X {...} X, *PX;``."""
    head = text[:open_at]
    if "typedef" not in head:
        return []
    semicolon = text.find(";", close_at)
    tail = text[close_at + 1 : semicolon if semicolon >= 0 else None]
    # A declarator's name is its last identifier: ``*PX``, ``ALIGNED(8) X``.
    declarators = (_IDENT.findall(piece) for piece in tail.split(","))
    return [*_TAG.findall(head), *(ids[-1] for ids in declarators if ids)]


def _enumerators(body: str) -> list[str]:
    """The enumerator names of an enum body."""
    return [m.group(1) for m in (_ENUMERATOR.match(piece) for piece in body.split(",")) if m]


def _matching_brace(text: str, open_at: int) -> int:
    """Index of the ``}`` closing the ``{`` at *open_at*, or -1."""
    if open_at < 0:
        return -1
    depth = 0
    for index in range(open_at, len(text)):
        char = text[index]
        if char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                return index
    return -1


def _blank_prose(match: re.Match[bytes]) -> bytes:
    """Blank a comment, or a string holding a space; keep a one-word string.

    ``dlsym(h, "SymbolName")`` names a symbol; ``"505 Version Not Supported"``
    is prose that happens to contain one.
    """
    text = match.group()
    if text[:1] in (b'"', b"'") and not _WHITESPACE.search(text):
        return text
    return _NOT_NEWLINE.sub(b" ", text)


def _is_code(path: str) -> bool:
    """Not documentation: a README naming a function does not call it."""
    suffix = PurePosixPath(path).suffix
    return (
        REGISTRY.from_extension(suffix) not in _NON_CODE_LANGUAGES
        or suffix.lower() in CYTHON_EXTENSIONS
    )


def _code_text(path: str, blob: bytes) -> bytes:
    """*blob* with C-family comments and prose blanked. Line numbers still hold."""
    return _COMMENT_OR_STRING.sub(_blank_prose, blob) if is_preprocessed(path) else blob


def _name_lines(blob: bytes, wanted: set[bytes]) -> dict[bytes, list[int]]:
    """Line numbers of each wanted name in *blob*."""
    found: dict[bytes, list[int]] = {}
    for lineno, line in enumerate(blob.split(b"\n"), start=1):
        for token in IDENTIFIER_RE.findall(line):
            if token in wanted:
                found.setdefault(token, []).append(lineno)
    return found


class _UseIndex:
    """Where the candidate names are written, and where they are declared.

    A C-family file that writes a name is read again without its comments and
    prose, and line by line when it also declares that name, to tell its
    declaration lines apart from its uses.
    """

    def __init__(
        self, mentions: Mentions, wanted: set[bytes], declarations: DeclarationSites
    ) -> None:
        self._source = mentions.source_map
        self._wanted = wanted
        self._declarations = declarations
        self._writers = mentions.writers(wanted, parts=True)
        self._lines: dict[str, dict[bytes, list[int]]] = {}

    def written_outside_declarations(self, finding: DeadCodeFindingData, name: str) -> bool:
        """Whether *name* is written somewhere that is not a declaration of it."""
        token = name.encode()
        sites = [
            *self._declarations.get(name, ()),
            (finding.file_path, finding.start_line or 0, finding.end_line or 0),
        ]
        for path in self._writers.get(token, ()):
            if not _is_code(path) or token not in self._code_identifiers(path):
                continue
            spans = [(start, end) for site, start, end in sites if site == path]
            if not spans or any(
                not any(start <= line <= end for start, end in spans)
                for line in self._lines_of(path).get(token, ())
            ):
                return True
        return False

    def _code_identifiers(self, path: str) -> AbstractSet[bytes]:
        """Those a C-family file writes in code; every wanted name for another file."""
        if not is_preprocessed(path):
            return self._wanted
        blob = self._source[path]
        return scanned(
            "code_identifiers", blob, lambda: IDENTIFIER_RE.findall(_code_text(path, blob))
        )

    def _lines_of(self, path: str) -> dict[bytes, list[int]]:
        if path not in self._lines:
            self._lines[path] = _name_lines(_code_text(path, self._source[path]), self._wanted)
        return self._lines[path]


def drop_preprocessed_named_elsewhere(
    findings: list[DeadCodeFindingData],
    mentions: Mentions,
    declarations: DeclarationSites,
    unread_tokens: AbstractSet[str] = frozenset(),
) -> list[DeadCodeFindingData]:
    """Drop C/C++ symbol findings whose names are written outside a declaration.

    *declarations* lists the declaration sites of the candidate names;
    *unread_tokens* are the identifiers of files ingestion could not read (a
    ``.def`` EXPORTS list), any of which is a use. Returns a new list.
    """
    candidates = [f for f in findings if f.is_spanned_symbol and is_preprocessed(f.file_path)]
    if not candidates or not mentions.source_map:
        return findings
    names = {
        id(f): declared_names(f, mentions.source_map.get(f.file_path, b"")) for f in candidates
    }
    wanted = {searchable_token(n) for group in names.values() for n in group}
    uses = _UseIndex(mentions, wanted, declarations)

    def is_used(finding: DeadCodeFindingData) -> bool:
        own = names[id(finding)]
        if not unread_tokens.isdisjoint(own):
            return True
        return any(uses.written_outside_declarations(finding, n) for n in own)

    return drop_used(findings, candidates, is_used)


def _pasted_affixes(blob: bytes) -> dict[tuple[bytes, bytes], bytes]:
    """``{(prefix, suffix): macro}`` for each name the macros of *blob* paste together."""
    found: dict[tuple[bytes, bytes], bytes] = {}
    for macro, params, body in _DEFINE.findall(blob):
        if b"##" not in body:
            continue
        varying = {*_WORD.findall(params), b"__VA_ARGS__"}
        for pasted in _PASTED.findall(body):
            first, *_, last = _WORD.findall(pasted)
            affixes = (b"" if first in varying else first, b"" if last in varying else last)
            if max(map(len, affixes)) >= _MIN_PASTED_LEN:
                found.setdefault(affixes, macro)
    return found


def doubt_macro_built_names(
    findings: list[DeadCodeFindingData], source_map: Mapping[str, bytes]
) -> None:
    """Doubt each C/C++ symbol whose name a macro may build out of parts.

    Two shapes: a ``#define`` in any file pastes a fixed part to an argument
    (``prefix_##name``), or a macro at file scope is given the start of the name
    (``G_DEFINE_TYPE (Foo, foo, ...)`` calls ``foo_init``), whose own body the
    index has often not read.
    """
    candidates = [f for f in findings if f.is_spanned_symbol and is_preprocessed(f.file_path)]
    if not candidates:
        return
    pasted: dict[bytes, dict[bytes, str]] = {}
    for path, blob in sorted(source_map.items()):
        if b"##" in blob and is_preprocessed(path):
            for (prefix, suffix), macro in _pasted_affixes(blob).items():
                line = f"The macro {macro.decode()} in {path}"
                pasted.setdefault(prefix, {}).setdefault(suffix, line)
    given: dict[str, dict[bytes, bytes]] = {}
    for finding in candidates:
        path, name = finding.file_path, (finding.symbol_name or "").encode()
        if path not in given:
            given[path] = {
                word: macro
                for macro, arguments in _FILE_SCOPE_MACRO.findall(source_map.get(path, b""))
                for word in _WORD.findall(arguments)
                if len(word) >= _MIN_PASTED_LEN
            }
        if builder := _macro_building(name, pasted, given[path]):
            finding.doubt(Doubt.NAMED_ELSEWHERE, f"{builder} may build its name out of parts")


def _macro_building(
    name: bytes, pasted: Mapping[bytes, Mapping[bytes, str]], given: Mapping[bytes, bytes]
) -> str | None:
    """The macro that may build *name*, from ``{prefix: {suffix: macro}}`` or ``{prefix: macro}``."""
    for cut in range(len(name)):
        if endings := pasted.get(name[:cut]):
            for end in range(cut + 1, len(name) + 1):
                if macro := endings.get(name[end:]):
                    return macro
        if name[cut : cut + 1] == b"_" and name[:cut] in given:
            return f"The macro {given[name[:cut]].decode()} in its file"
    return None

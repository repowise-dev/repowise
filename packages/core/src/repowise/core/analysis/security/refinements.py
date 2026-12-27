"""Per-kind checks that drop a pattern match the line's syntax shows is not a finding."""

from __future__ import annotations

import re
from collections.abc import Callable, Iterator
from pathlib import Path

from .credentials import _assignment_name, _is_secret_value, _string_end, _value_span

# ``fstring_sql`` asks for a query (``SELECT`` with its ``FROM``) that
# interpolates a value where a bound parameter belongs: after a comparison or
# ``LIKE``. A table, a column, a fragment or a placeholder list cannot be bound,
# so building those into the text is the only way to write them, and a value
# interpolated there has no parameter fix to offer. Ceiling: ``IN ({ids})`` of
# joined values, and an identifier taken from a request, are not seen.
_SQL_FROM = re.compile(r"\bFROM\b")
_SQL_VALUE = re.compile(r"""(?:[=<>]|\b(?i:LIKE|ILIKE))\s*['"%]*\{(?!\{)""")
# A string literal continuing the one before it (implicit concatenation).
_STRING_CONTINUATION = re.compile(r"""\A\s*[rRbBfFuU]{0,2}['"]""")


def _interpolates_sql_value(line: str, start: int, lines: list[str], lineno: int) -> bool:
    """Whether the f-string query opening at *start* on *line* puts a value in its text.

    Only the literal is read, and the one opening the next line when the query
    runs on into it.
    """
    triple = line[start + 1 : start + 4]
    if triple in ('"""', "'''"):
        # A triple-quoted query runs to its closing delimiter, often lines on.
        text = "\n".join(lines[lineno - 1 : lineno + 29])
        end = text.find(triple, start + 4)
        query = text[text.find("SELECT", start) : end if end != -1 else len(text)]
        return bool(_SQL_FROM.search(query) and _SQL_VALUE.search(query))
    body = start + 2  # past ``f`` and the opening quote
    query = line[line.find("SELECT", start) : _string_end(line, body)]
    following = lines[lineno] if lineno < len(lines) else ""
    if (cont := _STRING_CONTINUATION.match(following)) is not None:
        query += "\n" + following[cont.end() : _string_end(following, cont.end())]
    return bool(_SQL_FROM.search(query) and _SQL_VALUE.search(query))


# A tag right before a template literal (``sql`...```, ``db.sql<Row>`...```,
# ``Prisma.sql`...```, ``tx?.sql`...```, ``this.getSql(tx)`...```,
# ``tags["sql"]`...```, ``this.sql!`...```): the tag receives the interpolations
# as separate values, and an SQL tag binds them as parameters. In JS a template
# right after ``)`` or ``]`` is tagged by the call or element result before it,
# unless the ``)`` closes an ``if``/``while``/``for`` head. A keyword before the
# backtick (``return `...```) is not a tag. ``String.raw`` is the one standard
# tag that joins the values back into plain text, so it stays reported.
# Ceiling: the last :data:`_TAG_WINDOW` characters of one line are read, so a
# tag split across lines is seen only from its last line, a comment holding a
# paren inside a condition, or between ``if`` and its ``(``, makes it read as a
# call, type arguments nest one level, and ``String["raw"]`` passes as a tag.
_TEMPLATE_TAG_MEMBER = r"\s*!?\??\.\s*[A-Za-z_$][\w$]*"
_TEMPLATE_TAG_NAME = re.compile(rf"(?<![\w$.])[A-Za-z_$][\w$]*(?:{_TEMPLATE_TAG_MEMBER})*\Z")
_TEMPLATE_TAG_RESULT = re.compile(rf"[)\]](?:{_TEMPLATE_TAG_MEMBER})*\Z")
# The tag's type arguments, nested one level (``db.sql<Map<K, V>>``).
_TEMPLATE_TAG_ARGS = re.compile(r"<(?:[^<>`]|<[^<>`]*>)*>\Z")
_CONTROL_HEAD = re.compile(r"(?<![\w$.])(?:if|while|for(?:\s+await)?|with|switch)\s*\Z")
# A quoted string, blanked before parens are matched: its ``(`` is not code.
_QUOTED = re.compile(r"""(?:"(?:[^"\\]|\\.)*"|'(?:[^'\\]|\\.)*')""")
# The member chain is matched from each name on the line, so a line of
# thousands of ``.x`` would cost quadratic time; a real tag is far shorter.
_TAG_WINDOW = 256
_NOT_A_TAG = frozenset(
    {
        "await", "case", "delete", "do", "else", "in", "instanceof", "new", "of",
        "return", "throw", "typeof", "void", "yield",
    }
)  # fmt: skip


def _opening_paren(text: str) -> int:
    """Where the ``(`` matching the ``)`` ending *text* sits, or -1 when it is
    not on this line. Parens inside quoted strings are skipped."""
    text = _QUOTED.sub(lambda m: " " * len(m.group()), text)
    depth = 0
    for i in range(len(text) - 1, -1, -1):
        if text[i] == ")":
            depth += 1
        elif text[i] == "(":
            depth -= 1
            if depth == 0:
                return i
    return -1


def _is_tagged_template(line: str, start: int) -> bool:
    """Whether the template literal opening at *start* on *line* follows a tag."""
    # Peeled off the end one part at a time: one pattern with a run of optional
    # parts, each allowing spaces around it, backtracks badly on a long line.
    # Matches start in the window but their lookbehinds see the whole line, so
    # a word the window cuts is not read as a name.
    head = line[:start].rstrip()
    floor = max(0, len(head) - _TAG_WINDOW)
    if (args := _TEMPLATE_TAG_ARGS.search(head, floor)) is not None:
        head = head[: args.start()].rstrip()
    head = head.removesuffix("!").rstrip()  # TS's non-null assertion
    if _TEMPLATE_TAG_RESULT.search(head, floor) is not None:
        if not head.endswith(")"):
            return True
        opening = _opening_paren(head)
        return opening == -1 or _CONTROL_HEAD.search(head, max(0, opening - 64), opening) is None
    tag = _TEMPLATE_TAG_NAME.search(head, floor)
    if tag is None:
        return False
    name = re.sub(r"[\s?!]", "", tag.group(0))
    return name not in _NOT_A_TAG and name != "String.raw"


def _match_untagged_template(pattern: re.Pattern, line: str) -> re.Match | None:
    """The first *pattern* match on *line* whose template literal has no tag."""
    pos = 0
    while (match := pattern.search(line, pos)) is not None:
        if not _is_tagged_template(line, match.start()):
            return match
        pos = match.start() + 1
    return None


# Python's own declaration that a digest is a checksum or a cache key, not a
# security control (``hashlib.sha1(data, usedforsecurity=False)``).
_NOT_FOR_SECURITY = re.compile(r"\busedforsecurity\s*=\s*False\b")


def _call_text(masked: list[str], lineno: int, start: int, limit: int = 600) -> str:
    """The code from *start* on line *lineno* through the first call's closing paren.

    Read from *masked* (strings and comments blanked, offsets kept), so a ``)``
    or the keyword inside a string neither ends the call nor counts as code.
    Bounded by *limit* characters.
    """
    code = "\n".join(masked[lineno - 1 : lineno + 9])[start : start + limit]
    depth = 0
    for i, char in enumerate(code):
        if char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
            if depth <= 0:
                return code[: i + 1]
    return code


# ``.hexdigest()[:8]`` or ``.digest("hex").slice(0, 8)`` right after the call.
_TRUNCATED_DIGEST = re.compile(
    r"\A(?:\s*\.\s*update\s*\([^()]*(?:\([^()]*\)[^()]*)*\))*"
    r"\s*\.\s*(?:hex)?digest\s*\([^()]*\)\s*"
    r"(?:\[\s*0?\s*:\s*(\d{1,2})\s*\]|\.\s*(?:slice|substring|substr)\s*\(\s*0\s*,\s*(\d{1,2})\s*\))"
)
_ID_PREFIX_MAX = 16  # longer is most of the digest
# The assignment target of a digest that names content.
_DIGEST_KEY_NAME = re.compile(
    r"(?i)(?<![a-z])(?:e_?tag|cache_?key|slug)s?"
    r"""(?:["']?\s*:\s*|(?:\s*:\s*[\w.|<>\[\] ]+)?\s*=(?!=))[^=:]*\Z"""
)
_CREDENTIAL_WORD = re.compile(
    r"(?i)passw|pwd|\bpw\b|\bpass\b|salt|\botp\b|bearer|secret|token|credential"
    r"|api_?key|auth(?!or)"
)


def _weak_hash_is_an_id(line: str, masked: list[str], lineno: int, start: int) -> bool:
    """Whether the weak hash at *start* on *line* is a declared non-security
    use: ``usedforsecurity=False``, a digest truncated to a short prefix where
    it is computed, or one assigned to a cache key, ETag or slug. A line that
    names a credential is only ever exempt by ``usedforsecurity=False``."""
    call = _call_text(masked, lineno, start)
    if _NOT_FOR_SECURITY.search(call):
        return True
    # ``hashlib.md5`` passed to ``hmac.new`` names a MAC's algorithm, not an id.
    if _CREDENTIAL_WORD.search(line) or "(" not in call:
        return False
    if "\n" not in call:
        code = masked[lineno - 1] if lineno <= len(masked) else line
        cut = _TRUNCATED_DIGEST.match(code[start + len(call) :])
        if cut and int(cut.group(1) or cut.group(2)) <= _ID_PREFIX_MAX:
            return True
    return bool(_DIGEST_KEY_NAME.search(line[:start]))


_TS_TYPE_VALUE = re.compile(
    r"(?:string|number|boolean|any|unknown|never|undefined|null|TrustedHTML)\b"
    r"(?:\s*\|\s*[\w$.]+)*\s*"
)
# What opens an object type on the line: an annotation ``:``, a generic ``<``,
# ``as``, ``interface X`` or ``type X =``. A ternary's ``:`` reads the same; the
# rare ``c ? a : {__html: string}`` is the accepted miss.
_TYPE_OPENER = re.compile(
    r"(?:[:<]|\bas|\binterface\s+[\w$]+[^{=]*|\btype\s+[\w$]+[^=]*=)\s*$"
)


def _is_html_type_annotation(line: str, match: re.Match) -> bool:
    """Whether ``__html: <type keyword>`` sits in a type, not an object value.

    A type keyword counts only in a type position: a member closed by ``;``, or
    an object type opened by ``_TYPE_OPENER``. ``{{__html: string}}`` and
    ``= {__html: string}`` read a variable named ``string`` and stay findings.
    """
    keyword = _TS_TYPE_VALUE.match(line, match.end())
    if keyword is None:
        return False
    if line.startswith(";", keyword.end()):
        return True
    depth = 0
    for i in range(match.start() - 1, -1, -1):
        if line[i] == "}":
            depth += 1
        elif line[i] == "{":
            if depth == 0:
                return bool(_TYPE_OPENER.search(line[:i]))
            depth -= 1
    return False


def _matches_starting_in(pattern: re.Pattern, line: str, kept: str) -> Iterator[re.Match]:
    """The matches of *pattern* on *line* whose first character survived masking in *kept*."""
    for match in pattern.finditer(line):
        start = match.start()
        if start < len(kept) and not kept[start].isspace():
            yield match


def _match_starting_in(pattern: re.Pattern, line: str, kept: str) -> re.Match | None:
    """The first of :func:`_matches_starting_in`."""
    return next(_matches_starting_in(pattern, line, kept), None)


def _match_keyword_secret(
    pattern: re.Pattern, kind: str, line: str, kept: str
) -> re.Match | None:
    """The first match of a keyword *kind* that starts in code and holds a credential.

    An empty default or a placeholder earlier on the line hides nothing after it.
    """
    for match in _matches_starting_in(pattern, line, kept):
        start, end = _value_span(kind, match, line)
        if _is_secret_value(kind, line[start:end], _assignment_name(line[:start])):
            return match
    return None


# A Gradle signing block that names its keystore by a literal path, Kotlin DSL
# (``storeFile = file("$rootDir/tools/debug.jks")``) or Groovy
# (``storeFile file('debug.keystore')``).
_GRADLE_STORE_FILE = re.compile(r"""\bstoreFile\s*=?\s*\(?\s*file\(\s*["']([^"']+)["']""")
_GRADLE_DIR_VARS = re.compile(r"\$\{?(rootDir|projectDir)\b\}?/?")


def _lower_committed_keystore_passwords(
    findings: list[dict],
    file_path: str,
    lines: list[str],
    code_lines: Callable[[], list[str]],
    repo_root: str | None,
) -> None:
    """Lower a Gradle signing block's password when its keystore is committed to this repository.

    A keystore checked in beside its password is public with it, so the
    password guards nothing: a debug keystore, or the fallback one a project
    ships so forks can build a release. *code_lines* gives the lines with
    comments and strings blanked, so a brace in either does not move a block's
    end. Without *repo_root* nothing is read from disk and nothing changes.
    """
    passwords = [f for f in findings if f["kind"] == "hardcoded_password"]
    if not (passwords and repo_root and file_path.endswith((".gradle", ".gradle.kts"))):
        return
    root = Path(repo_root).resolve()
    committed = _committed_keystore_lines(lines, code_lines(), root, (root / file_path).parent)
    for finding in passwords:
        if finding["line"] in committed:
            finding["severity"] = "low"


def _walk_braces(text: str, depth: int) -> tuple[int, int]:
    """The brace depth after *text*, and the lowest it reached on the way."""
    lowest = depth
    for char in text:
        if char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            lowest = min(lowest, depth)
    return depth, lowest


def _committed_keystore_lines(
    lines: list[str], code_lines: list[str], root: Path, project_dir: Path
) -> set[int]:
    """Lines inside a block whose ``storeFile`` names a committed keystore.

    The block runs from the ``storeFile`` line to the brace that closes the
    block holding it. A line holding that brace counts only when it also opened
    the block, so ``} else { storePassword = ... }`` stays out. Ceiling: a
    password written above its ``storeFile`` line is not covered.
    """
    committed: set[int] = set()
    depth = 0
    block = -1  # depth of the block a committed keystore opened; -1 when none is open
    for lineno, (line, code) in enumerate(zip(lines, code_lines, strict=False), start=1):
        opened = False
        if match := _GRADLE_STORE_FILE.search(line):
            depth = _walk_braces(code[: match.start()], depth)[0]
            committed_file = _is_committed_file(match.group(1), root, project_dir)
            block = depth if depth > 0 and committed_file else -1
            code = code[match.start() :]
            opened = block >= 0
        inside = 0 <= block <= depth
        depth, lowest = _walk_braces(code, depth)
        if lowest < block:
            block = -1
            inside = opened
        if inside:
            committed.add(lineno)
    return committed


def _gradle_root(project_dir: Path, root: Path) -> Path:
    """Gradle's ``rootDir``: the nearest folder up from *project_dir* holding a settings file.

    A build can sit in a subfolder of the repository; *root* when none is found.
    """
    for folder in (project_dir, *project_dir.parents):
        if (folder / "settings.gradle").is_file() or (folder / "settings.gradle.kts").is_file():
            return folder
        if folder == root:
            break
    return root


def _is_committed_file(written: str, root: Path, project_dir: Path) -> bool:
    """Whether the Gradle ``file(...)`` path *written* names a file inside *root* git keeps.

    A keystore the root ``.gitignore`` leaves out is a developer's own release
    key, however it got onto the disk.
    """

    def base(match: re.Match[str]) -> str:
        return f"{_gradle_root(project_dir, root) if match.group(1) == 'rootDir' else project_dir}/"

    path = _GRADLE_DIR_VARS.sub(base, written)
    if "$" in path:
        return False  # built from a property or an environment value
    target = (project_dir / path).resolve()
    if not (target.is_relative_to(root) and target.is_file()):
        return False
    # Imported here: ingestion imports the analysis packages.
    from repowise.core.ingestion.traverser import load_gitignore_spec

    return not load_gitignore_spec(root).match_file(target.relative_to(root).as_posix())

"""The facts a file page opens with, reduced to what a sentence can carry.

A file page is rendered without a model, so its first paragraph is the one
place a reader, the wiki list and ``get_context`` meet the file in prose. That
paragraph leads with the author's own words when the file has a docstring and
otherwise says what the file defines and who imports it. The sentences live in
``file_page.j2`` so they stay in the label catalog; this module only counts,
picks and orders, which the template language does badly.

Every value is derived from the parse, the import graph or the knowledge graph,
and every ordering is fixed (by name, or by kind then declaration order), so the
same index renders the same bytes.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Collection, Iterable, Mapping
from typing import Any

from repowise.core.ingestion.languages.registry import REGISTRY
from repowise.core.test_paths import is_test_related_path

from .structural import api_symbols, as_markdown, code_span, oneline, signature

# Names quoted in a sentence before it switches to "and N more"; one more
# than this is named in full, since "and 1 more" is longer than the name.
_NAMED_IN_SENTENCE = 3
# A dependency list this short is named in full, not counted.
_LIST_IN_FULL = 3
# One line of a symbol's docstring beside its signature.
_SYMBOL_DOC_LIMIT = 140
_SENTENCE_END_RE = re.compile(r"(?<=[.!?])(?<!\be\.g\.)(?<!\bi\.e\.)(?<!\bvs\.)\s")
# The opening names types first, then callables, then values: a module's
# classes say what it is about, its type variables and constants rarely do.
_KIND_ORDER = {
    "class": 0,
    "interface": 0,
    "struct": 0,
    "trait": 0,
    "enum": 0,
    "type_alias": 0,
    "function": 1,
}
# Not definitions in their own right: a Rust ``impl`` block restates its
# type's name, and a Rust field belongs to a struct.
_NOT_DEFINITIONS = frozenset({"impl", "property"})


# Tags that open a docstring and still leave its text to read: ``@internal``, ``\brief``.
_LEADING_TAGS_RE = re.compile(
    r"\A(?:\s*[@\\](?:internal|private|public|protected|async|static|constructor|override"
    r"|remarks|brief|description|summary)(?![\w-]))+",
    re.IGNORECASE,
)
# Where a docstring stops being prose: ``@param x``, ``:returns:``, ``Args:``, swaggo's ``@Router``.
_DOC_TAG_RE = re.compile(
    r"^[ \t]*(?:[@\\](?:params?|tparam|receiver|returns?|throws|exception|see|since|author|version|deprecated"
    r"|template|var|typeParam|remarks|example|internal|private|public|protected|async|static"
    r"|constructor|override|inheritdoc|type|extends|implements|mixin|noinspection|brief"
    r"|description|summary|router|tags|accept|produce|success|failure|security"
    r"|property(?:-read|-write)?\s[^\n]*\$)\b(?!-)"
    r"|(?:Args|Arguments|Parameters|Returns|Raises|Yields|Examples?):[ \t]*$"
    r"|:(?:param|type|returns?|rtype|raises?)\b[^:\n]*:)",
    re.IGNORECASE | re.MULTILINE,
)
# A first tag whose message says something about the function, after the type a return names:
# ``@returns {number} days left``, ``@return array<string, int> plays by song``.
_MESSAGE_TAG_RE = re.compile(
    r"\A\s*[@\\](?:(?P<deprecated>deprecated)\b(?!-)\s*|(?P<throws>throws)\b(?!-)\s*"
    r"|(?P<returns>returns?)\b(?!-)\s*(?:\{(?:[^{}]|\{[^{}]*\})*\}"
    r"|(?:[\w\\|?]+(?:<(?:[^<>\n]|<(?:[^<>\n]|<[^<>\n]*>)*>)*>|\{(?:[^{}]|\{[^{}]*\})*\}))+)?)",
    re.IGNORECASE,
)
# A comment line written for a tool: ``swagger:route GET /x``, ``go:generate ..``, ``pylint: ..``.
_TOOL_LINE_RE = re.compile(r"(?m)^[ \t]*(?:(?:swagger|go|nolint):\S|(?:pylint|eslint|noqa):).*$")
# A code span is matched first, so a tag inside one stays.
_BREAK_TAG_RE = re.compile(r"(`[^`\n]*`)|</?(?:p|br)\s*/?>|\{@?inheritdoc\}", re.IGNORECASE)
# Javadoc and TSDoc: ``{@link Store#save(int, int) the store}``, ``{@code x}``.
_LINK_TAG_RE = re.compile(r"\{@link(?:plain|code)?\s+([^\s{}(|]+)(?:\([^()]*\))?\s*\|?([^{}]*)\}")
_CODE_TAG_RE = re.compile(r"\{@(?:code|literal|value)\s+((?:[^{}]|\{[^{}]*\})+)\}")


def _link_text(match: re.Match[str]) -> str:
    """What a ``{@link}`` shows: its label, else the name it points at, as code."""
    return match.group(2).strip() or f"`{match.group(1).lstrip('#').replace('#', '.')}`"


def first_sentence(text: object, limit: int = _SYMBOL_DOC_LIMIT) -> str:
    """The first sentence of a docstring's prose, without markup, tool lines and ``@param`` blocks.

    A docstring that opens with ``@deprecated Use save.`` has that message for its first sentence.
    """
    prose = _LEADING_TAGS_RE.sub("", str(text or ""))
    label = ""
    if tag := _MESSAGE_TAG_RE.match(prose):
        label = f"{str(tag.lastgroup).capitalize()}: "
        prose = prose[tag.end() :]
    prose = _TOOL_LINE_RE.sub("", _DOC_TAG_RE.split(prose, maxsplit=1)[0])
    prose = _LINK_TAG_RE.sub(_link_text, prose)
    prose = _CODE_TAG_RE.sub(lambda m: f"`{m.group(1).strip()}`", prose)
    prose = _BREAK_TAG_RE.sub(lambda m: m.group(1) or " ", prose)
    sentence = opening(as_markdown(prose), limit - len(label))
    if not sentence or (label == "Returns: " and " " not in sentence):
        return ""  # ``@return string``: a type, not a message
    return label + sentence


def opening(markdown: str, limit: int = _SYMBOL_DOC_LIMIT) -> str:
    """The first sentence of *markdown* below any headings, flattened to one line."""
    prose = "\n".join(ln for ln in markdown.splitlines() if not ln.startswith("#"))
    paragraph = prose.strip().split("\n\n", 1)[0]
    flat = " ".join(paragraph.split())
    sentence = _SENTENCE_END_RE.split(flat, 1)[0]
    line = oneline(sentence, limit)
    if line != sentence and sentence[len(line) - 1 :][:1].strip():  # cut inside a word
        line = f"{line.rpartition(' ')[0].rstrip(' ,;:') or line[:-1]}…"
    # A cut through a code span would leave it open and swallow the rest of
    # the line into code.
    if line.count("`") % 2:
        cut = line.endswith("…")
        line = line.rstrip("…") + "`" + ("…" if cut else "")
    return line


def _largest_group(paths: Iterable[str]) -> tuple[str, int]:
    """The directory holding most of *paths* and how many, or ("", 0).

    Only a clear winner is named: at least two files and more than any other
    directory. A tie or a spread of singletons names nothing, not an arbitrary
    directory.
    """
    counts = Counter(p.rsplit("/", 1)[0] if "/" in p else "." for p in paths)
    ranked = sorted(counts.items(), key=lambda item: (-item[1], item[0]))
    if not ranked or ranked[0][1] < 2:
        return "", 0
    if len(ranked) > 1 and ranked[1][1] == ranked[0][1]:
        return "", 0
    return ranked[0]


def _importers(users: list[str], not_importing: Collection[str]) -> dict[str, Any]:
    """The sentence's facts from the files that import this one; the list's from every user.

    The page counts the test files under the list with the number the sentence
    gives, so a test that uses the file without importing it is listed instead.
    """
    facts = _neighbours([p for p in users if p not in not_importing])
    everyone = _neighbours(users)
    if facts["listed"] or not facts["count"]:  # the sentence gives no test count
        return {**facts, "tests": everyone["tests"], "code_paths": everyone["code_paths"]}
    counted = {p for p in users if p not in not_importing and is_test_related_path(p)}
    return {**facts, "code_paths": [p for p in users if p not in counted]}


def _neighbours(paths: list[str]) -> dict[str, Any]:
    """Count, short list and largest directory of an import neighbourhood."""
    tests = {p for p in paths if is_test_related_path(p)}
    code = [p for p in paths if p not in tests]
    # Where the code that uses it lives says more than where its tests do.
    directory, share = _largest_group(code)
    return {
        "count": len(paths),
        "tests": len(tests),
        "code_paths": code,
        "listed": [code_span(p) for p in sorted(paths)] if len(paths) <= _LIST_IN_FULL else [],
        "directory": code_span(directory) if directory else "",
        "share": share,
        "all_in_one": bool(directory) and share == len(paths),
    }


def file_facts(ctx: Any) -> dict[str, Any]:
    """The values ``file_page.j2`` builds its opening sentences from."""
    api = api_symbols(ctx.symbols)
    # Only the file's own top-level definitions: a method of a class the API
    # does not list is not what the file defines.
    top_level = sorted(
        (s for s in api if not s.get("parent_name") and s.get("kind") not in _NOT_DEFINITIONS),
        key=lambda s: _KIND_ORDER.get(s.get("kind", ""), 2),
    )
    named = len(top_level) if len(top_level) <= _NAMED_IN_SENTENCE + 1 else _NAMED_IN_SENTENCE
    purpose = ""
    if ctx.docstring:
        purpose = as_markdown(ctx.docstring)
    elif ctx.kg_node_summary and (ctx.is_test or "barrel" in ctx.kg_tags):
        # The graph names what a test file tests and that a barrel re-exports;
        # for other code its one-line role only restates the symbols, which
        # the sentences below do better.
        purpose = oneline(ctx.kg_node_summary)
    return {
        "name": code_span(ctx.file_path.rsplit("/", 1)[-1]),
        "purpose": purpose,
        "defines": [code_span(s["name"]) for s in top_level[:named]],
        "defines_more": len(top_level) - len(top_level[:named]),
        "importers": {
            **_importers(list(ctx.dependents), ctx.dependents_not_importing),
            "unit": REGISTRY.import_unit(ctx.file_path),
        },
        "imports": _neighbours(
            [p for p in ctx.dependencies if p not in ctx.dependencies_not_imported]
        ),
    }


def _entry(declared: str, doc: str = "", callers: int = 0) -> dict[str, Any]:
    return {"declared": code_span(declared), "doc": doc, "members": [], "callers": callers}


def _symbol_entry(sym: Mapping[str, Any]) -> dict[str, Any]:
    """One API-list entry: the declaration, its first docstring sentence, its callers."""
    name = sym["name"]
    declared = signature(sym.get("signature") or "") or name
    if name not in declared:
        declared = f"{name}: {declared}"
    doc = first_sentence(sym.get("docstring")) if sym.get("docstring") else ""
    return _entry(declared, doc, sym.get("callers") or 0)


def _by_use(entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """*entries* most-used first (a type counts its members' callers), ties in
    declaration order; members ranked the same way under their type."""
    for entry in entries:
        entry["members"] = sorted(entry["members"], key=lambda m: -m["callers"])
    return sorted(entries, key=lambda e: -(e["callers"] + sum(m["callers"] for m in e["members"])))


def symbol_entries(symbols: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """The API list: one entry per symbol, members nested under their type,
    the symbols other code calls most first.

    A method whose class the API does not list is nested under that class's
    bare name, so it neither reads as a module function nor leaves the page.
    An ``impl`` block folds into the type it implements and is listed once.
    """
    entries: list[dict[str, Any]] = []
    by_name: dict[str, dict[str, Any]] = {}
    for sym in api_symbols(symbols):
        name = sym["name"]
        entry = _symbol_entry(sym)
        parent_name = sym.get("parent_name") or ""
        if parent_name:
            parent = by_name.get(parent_name)
            if parent is None:
                parent = by_name[parent_name] = _entry(parent_name)
                entries.append(parent)
            parent["members"].append(entry)
            continue
        if sym.get("kind") == "impl" and name in by_name:
            continue
        if name in by_name and not by_name[name]["doc"] and by_name[name]["declared"] == code_span(name):
            # A stand-in made for members seen before their type: fill it in.
            by_name[name].update({k: entry[k] for k in ("declared", "doc", "callers")})
            continue
        by_name[name] = entry
        entries.append(entry)
    return _by_use(entries)


def with_subject(sentences: Iterable[str], first: str, rest: str) -> list[str]:
    """Fill each sentence's ``{subject}`` slot: *first* once, *rest* after.

    ``str.replace``, not ``format``: the sentences already carry file paths
    and signatures, whose braces ``format`` would read as fields.
    """
    return [s.replace("{subject}", first if i == 0 else rest) for i, s in enumerate(sentences)]

"""The files an ADR's decision names, so the record governs them by path.

An ADR is the one source that states a rule in the repository's own words,
and yet it bound to no file: its module list came from directory names quoted
in its text, which ``get_why`` path mode, staleness and the rule check cannot
use. This reads the files back out of the decision text itself.

Only the decision is read. The context names the code as it stood before the
decision, and the rejected or considered options name what was turned down,
so neither says what the rule governs. The parser already gives the decision
its own field, and a prose-only ADR's decision is whatever that parser lifts.
Inside it, a "Rejected alternatives:" line ends what is read, and a sentence
that names something only to rule it out ("never fall back to ``legacyFallback()``")
binds nothing.

Two kinds of name bind, and both must land on a production code file the
index parsed (``repowise.core.code_origin``; docs, config and test files do
not take a rule's scope):

* **Paths**: backticked paths and Markdown links, read by the doc-drift
  extractor and resolved against the ADR's own folder as a reader would.
* **Identifiers**: the backticked names ``rule_check`` reads out of a rule.
  A plain name binds only when it is code-shaped (snake, camel) and exactly
  one production file defines it at top level (a method or field binds only
  through its owner); ``Owner.member`` binds the one production file where
  ``member`` is a member of ``Owner`` or is defined in a module or package
  named ``Owner`` (a longer qualified name binds nothing). Anything defined
  twice, or nowhere (an external package, a builtin), binds nothing, so a
  symbol id or a package name is never stored as a file.

Ceiling: a name the parser does not index as a symbol (a member of an object
literal, a re-export under another name) does not bind; the ADR then keeps the
module scope its text gave it.
"""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Mapping, Sequence
from pathlib import Path, PurePosixPath
from typing import Any

from repowise.core.analysis.decisions.markers import strip_code_blocks
from repowise.core.analysis.decisions.rule_check import _code_shaped, cited_identifiers
from repowise.core.analysis.decisions.scope import bind_scope_files
from repowise.core.analysis.doc_drift.extractor import extract as extract_references
from repowise.core.analysis.doc_drift.models import DriftKind
from repowise.core.analysis.doc_drift.resolver import readings
from repowise.core.code_origin import code_origin
from repowise.core.git_refs import remote_name
from repowise.core.ingestion.languages.registry import REGISTRY

_PATH_KINDS = (DriftKind.PATH, DriftKind.LINK)

#: A line opening the options a decision turned down inside its Decision
#: section: a label ("Rejected alternatives:", "**Considered:**") or a
#: subsection heading ("### Rejected alternatives"), which the section keeps.
_REJECTED_LABEL_RE = re.compile(
    r"^(?:#{1,6}[ \t]+\W*(?:options?\s+)?(?:rejected|considered|alternatives)\b"
    r"|\W*(?:options?\s+)?(?:rejected|considered|alternatives)\b[^:\n]{0,40}:)",
    re.IGNORECASE | re.MULTILINE,
)
#: A code span, kept whole, or a sentence boundary outside one. A sentence and
#: not a clause, so a negation covers the list it opens ("never call `a`, `b`
#: or `c`", "avoid: `x`, `y`").
_CODE_SPAN_RE = re.compile(r"`[^`\n]*`")
_SENTENCE_RE = re.compile(r"(`[^`\n]*`)|[.;!?](?=\s|$)|[\u3002\uff1b\uff01\uff1f]|\n")
#: A sentence that names something only to rule it out ("never fall back to
#: `legacyFallback()`", "do not touch `src/legacy.ts`"), to compare with it
#: ("the same stance as `mkdirSecure`") or as what came before ("previously
#: `load()` did this") is not about that thing.
_NEGATION_RE = re.compile(
    r"\b(?:never|not|no|nor|cannot|without|instead|rather|avoid\w*|forbid\w*|disallow\w*"
    r"|deprecat\w*|\w+n['\u2019]t|same \w+ as|similar to|akin to|analogous"
    r"|previous\w*|originally|formerly|used to)\b"
    # Chinese ADRs: not / none / forbid / avoid / do not / previous version / formerly.
    r"|\u4e0d|\u6ca1\u6709|\u7981\u6b62|\u907f\u514d|\u52ff|\u522b|\u4e0a\u4e00\u7248|\u539f\u5148",
    re.IGNORECASE,
)


def _affirmed(text: str) -> str:
    """*text* less its rejected options and every sentence that negates what it names."""
    label = _REJECTED_LABEL_RE.search(text)
    if label:
        text = text[: label.start()]
    sentences: list[str] = []
    start = 0
    for m in _SENTENCE_RE.finditer(text):
        if m.group(1):
            continue
        sentences.append(text[start : m.start()])
        start = m.end()
    sentences.append(text[start:])
    return "\n".join(s for s in sentences if not _NEGATION_RE.search(_CODE_SPAN_RE.sub(" ", s)))


class AdrFileBinder:
    """Resolves the names in an ADR's decision to the code files they mean.

    Built once per extractor, on the first ADR, from the parsed files the
    index already holds; no file is read again and no model is called.
    """

    def __init__(
        self,
        repo_path: Path,
        parsed_files: Sequence[Any],
        source_map: Mapping[str, bytes] | None,
    ) -> None:
        self._repo_path = repo_path
        self._source_map = source_map or {}
        code_languages = REGISTRY.code_languages()
        self._code = {
            pf.file_info.path: pf
            for pf in parsed_files
            if pf.file_info.language in code_languages
        }
        # Top-level name -> files defining it. (owner, member) -> files where
        # member sits in class owner, or at the top of a module owner names:
        # the file's stem or any folder above it (a Python package).
        self._defined: dict[str, set[str]] = defaultdict(set)
        self._members: dict[tuple[str, str], set[str]] = defaultdict(set)
        for path, pf in self._code.items():
            pure = PurePosixPath(path)
            modules = {pure.stem, *pure.parent.parts}
            for sym in pf.symbols:
                if sym.is_declaration:
                    continue
                if sym.parent_name:
                    self._members[(sym.parent_name, sym.name)].add(path)
                    continue
                if sym.kind == "property":
                    continue  # a Rust field the parser leaves without its struct
                self._defined[sym.name].add(path)
                for module in modules:
                    self._members[(module, sym.name)].add(path)
        self._origins: dict[str, bool] = {}
        self._project: str | None = None

    def files_for(self, decision_text: str, adr_path: str) -> list[str]:
        """The production code files *decision_text*, from *adr_path*, names."""
        if not decision_text.strip() or not self._code:
            return []
        prose = _affirmed(strip_code_blocks(decision_text))
        named = self._named_paths(prose, adr_path)
        # Backticked names only: a bare camel word is as often a product name
        # ("GitHub", "PostgreSQL") as code.
        spans = " ".join(_CODE_SPAN_RE.findall(prose))
        for name in sorted(cited_identifiers([spans])):
            home = self._home(name)
            if home:
                named.append(home)
        return bind_scope_files(named, self._code)

    def _named_paths(self, text: str, adr_path: str) -> list[str]:
        out: list[str] = []
        for ref in extract_references(text, adr_path):
            if ref.kind not in _PATH_KINDS:
                continue
            paths = readings(adr_path, ref.raw, ref.target, is_link=ref.kind is DriftKind.LINK)
            # The first reading that is indexed code is what the ADR names.
            path = next((p for p in paths if p in self._code), None)
            if path and self._is_production(path):
                out.append(path)
        return out

    def _home(self, name: str) -> str | None:
        """The one production file defining *name*, or None when it is not exactly one."""
        owner, _, member = name.rpartition(".")
        if "." in owner:
            return None  # a qualified owner may be another package's
        if owner:
            files = self._members.get((owner, member), set())
        elif _code_shaped(name):
            files = self._defined.get(name, set())
        else:
            return None
        production = [f for f in files if self._is_production(f)]
        return production[0] if len(production) == 1 else None

    def _is_production(self, path: str) -> bool:
        if path not in self._origins:
            pf = self._code[path]
            if self._project is None:
                self._project = remote_name(str(self._repo_path)) or self._repo_path.name
            # Read as the health pass stores ``health_file_metrics.code_origin``.
            origin = code_origin(
                path,
                self._source_map.get(path),
                is_test=bool(pf.file_info.is_test),
                project=self._project,
                repo_root=self._repo_path,
            )
            self._origins[path] = origin == "production"
        return self._origins[path]

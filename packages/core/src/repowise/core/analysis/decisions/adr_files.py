"""The files an ADR's decision names, so the record governs them by path.

An ADR is the one source that states a rule in the repository's own words,
and yet it bound to no file: its module list came from directory names quoted
in its text, which ``get_why`` path mode, staleness and the rule check cannot
use. This reads the files back out of the decision text itself.

Only the decision is read. The context names the code as it stood before the
decision, and the rejected or considered options name what was turned down,
so neither says what the rule governs. The parser already gives the decision
its own field, and a prose-only ADR's decision is whatever that parser lifts.
Inside it, a "Rejected alternatives:" line ends what is read, and a clause
that names something only to rule it out ("never fall back to ``legacyFallback()``")
binds nothing.

Two kinds of name bind, and both must land on a production code file the
index parsed (``repowise.core.code_origin``; docs, config and test files do
not take a rule's scope):

* **Paths**: backticked paths and Markdown links, read by the doc-drift
  extractor and resolved against the ADR's own folder as a reader would.
* **Identifiers**: the names ``rule_check`` reads out of a rule. A plain name
  binds only when it is code-shaped (snake, camel) and exactly one production
  file defines it; ``Owner.member`` binds the one production file where
  ``member`` is a member of ``Owner`` or is defined in a module named
  ``Owner``. Anything defined twice, or nowhere (an external package, a
  builtin), binds nothing, so a symbol id or a package name is never stored
  as a file.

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

#: A line opening the options a decision turned down, when the ADR lists them
#: inside its Decision section ("Rejected alternatives:", "**Considered:**")
#: rather than under a heading of their own.
_REJECTED_LABEL_RE = re.compile(
    r"^\W*(?:rejected|considered|alternatives)\b[^:\n]{0,40}:", re.IGNORECASE | re.MULTILINE
)
#: A code span, kept whole, or a clause boundary outside one.
_CODE_SPAN_RE = re.compile(r"`[^`\n]*`")
_CLAUSE_RE = re.compile(r"(`[^`\n]*`)|[.;:,!?](?=\s|$)|\n|\u2014|\s-\s")
#: A clause that names something only to rule it out ("never fall back to
#: `legacyFallback()`", "do not touch `src/legacy.ts`") is not about that thing.
_NEGATION_RE = re.compile(
    r"\b(?:never|not|no|nor|without|instead|rather|avoid|don't|doesn't|won't)\b", re.IGNORECASE
)


def _affirmed(text: str) -> str:
    """*text* less its rejected options and every clause that negates what it names."""
    label = _REJECTED_LABEL_RE.search(text)
    if label:
        text = text[: label.start()]
    clauses: list[str] = []
    start = 0
    for m in _CLAUSE_RE.finditer(text):
        if m.group(1):
            continue
        clauses.append(text[start : m.start()])
        start = m.end()
    clauses.append(text[start:])
    return "\n".join(c for c in clauses if not _NEGATION_RE.search(_CODE_SPAN_RE.sub(" ", c)))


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
        # name -> files defining it; (owner, member) -> files where member sits in owner.
        self._defined: dict[str, set[str]] = defaultdict(set)
        self._members: dict[tuple[str, str], set[str]] = defaultdict(set)
        for path, pf in self._code.items():
            stem = PurePosixPath(path).stem
            for sym in pf.symbols:
                if sym.is_declaration:
                    continue
                self._defined[sym.name].add(path)
                if sym.parent_name:
                    self._members[(sym.parent_name, sym.name)].add(path)
                else:
                    self._members[(stem, sym.name)].add(path)
        self._origins: dict[str, bool] = {}
        self._project: str | None = None

    def files_for(self, decision_text: str, adr_path: str) -> list[str]:
        """The production code files *decision_text*, from *adr_path*, names."""
        if not decision_text.strip() or not self._code:
            return []
        prose = _affirmed(strip_code_blocks(decision_text))
        named = self._named_paths(prose, adr_path)
        for name in sorted(cited_identifiers([prose])):
            home = self._home(name)
            if home:
                named.append(home)
        return bind_scope_files(named, self._code)

    def _named_paths(self, text: str, adr_path: str) -> list[str]:
        out: list[str] = []
        for ref in extract_references(text, adr_path):
            if ref.kind not in _PATH_KINDS:
                continue
            for path in readings(adr_path, ref.raw, ref.target, is_link=ref.kind is DriftKind.LINK):
                if path in self._code and self._is_production(path):
                    out.append(path)
                    break
        return out

    def _home(self, name: str) -> str | None:
        """The one production file defining *name*, or None when it is not exactly one."""
        owner, _, member = name.rpartition(".")
        if owner:
            files = self._members.get((owner.rpartition(".")[2], member), set())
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

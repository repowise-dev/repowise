"""The unused-method pass: methods nothing in the repository uses, private ones included.

A method is dead when every user of it is dead, a use of a base member being a use of
each override and the other way round. A claim is held back by whatever could run the
method unseen: an undecided call, an attribute, a base outside the repository, a name
written where no call explains it. A held method counts as used, so what it calls is
never reported.

What differs by language stands in its :class:`~..method_rules.MethodRules`. Hand-read
samples on unseen repositories decide which language may join. The other passes leave
methods alone (``symbol_rules``).
"""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Iterator
from collections.abc import Set as AbstractSet
from typing import TYPE_CHECKING, NamedTuple

from repowise.core.code_origin import code_origin
from repowise.core.ingestion.models import NON_DEPENDENCY_EDGE_TYPES

from ..finding_helpers import _symbol_span
from ..mentions import searchable_token
from ..method_families import last_name
from ..method_mentions import NameSearch, Written, repository_texts
from ..models import DeadCodeFindingData, DeadCodeKind
from ..risk_factors import Doubt

if TYPE_CHECKING:
    from ..analyzer import DeadCodeAnalyzer
    from ..method_rules import MethodRules

#: The name is written once in the repository, at the declaration.
WRITTEN_ONCE_CONFIDENCE = 0.8
#: The name is written elsewhere, and each place is another member or a dead method.
EXPLAINED_CONFIDENCE = 0.65

#: ``new Handler(`` as an argument.
_HANDED_OVER = re.compile(rb"[(,]\s*new (\w+)\s*\(")
#: A string or config value that ends in a type: ``"My.App.Handler"``, ``type: app:Handler``.
_TYPE_PATH = re.compile(rb"(?<!\w)\w{1,60}[.:]([A-Z]\w{0,80})\b(?!\.)")


class _Verdict(NamedTuple):
    confidence: float
    evidence: str
    #: *evidence* says what outside the repository may still reach it.
    doubted: bool = False


class UnusedMethodPass:
    """Judges the methods of one language of the graph."""

    def __init__(self, ctx: DeadCodeAnalyzer, rules: type[MethodRules]) -> None:
        self.ctx = ctx
        self.graph = ctx.graph
        self._rules_of = rules

    def run(
        self, dynamic_patterns: tuple[str, ...], whitelist: AbstractSet[str]
    ) -> list[DeadCodeFindingData]:
        """Unused methods. Empty without the sources: names could not be searched."""
        suffix = self._rules_of.families.suffix
        if not any(path.endswith(suffix) for path in self.ctx._source_map):
            return []
        self.rules = self._rules_of(self.ctx)
        self.members = self.rules.members
        judged = self._judged_files(whitelist)
        candidates = {
            node
            for node, data in self.members.methods.items()
            if data.get("file_path") in judged and self._is_judged(node, data)
        }
        self._link_overrides(candidates)
        # Everything after this asks only about what no live code uses.
        dead = {
            node
            for node in self._unreached(candidates)
            if not self._is_held(node, dynamic_patterns)
        }
        verdicts = self._searched(self._unreached(dead))
        dead = self._unreached(verdicts.keys())
        return [
            self._finding(node, verdicts, dead) for node in sorted(dead) if not self._is_listed_above(node)
        ]

    # -- candidates -------------------------------------------------------

    def _judged_files(self, whitelist: AbstractSet[str]) -> set[str]:
        """Production files the parser read whole and the language's rules judge."""
        root = self.ctx._repo_root
        out = set()
        for path, blob in self.ctx._source_map.items():
            if not path.endswith(self.members.suffix) or path in whitelist or path in self._unread:
                continue
            node = self.graph.nodes.get(path, {})
            if node.get("is_test") or node.get("is_never_flag") or not self.rules.judges(path, blob):
                continue
            if code_origin(path, blob, is_test=False, repo_root=root) == "production":
                out.add(path)
        return out

    @property
    def _unread(self) -> frozenset[str]:
        return self.ctx._open.unread_files

    def _is_judged(self, node: str, data: dict) -> bool:
        """Whether a missing use says anything about *node*: a method a call would name,
        declared in a type (not a local function)."""
        name = data["name"]
        return (
            bool(self.members.type_of(node))
            and not data.get("is_synthesized")
            and name != last_name(data.get("parent_name"))
            and name.isidentifier()
            and bool(searchable_token(name, language=self.members.language))
            and not name.startswith("operator")
        )

    # -- uses -------------------------------------------------------------

    def _link_overrides(self, candidates: set[str]) -> None:
        """``node -> what keeps it alive``: its users, its bases, its overrides and its like."""
        self._keeps: dict[str, set[str]] = defaultdict(set)
        for node in candidates:
            for user, _, edge in self.graph.in_edges(node, data=True):
                if user != node and edge.get("edge_type") not in NON_DEPENDENCY_EDGE_TYPES:
                    self._keeps[node].add(user)
        # Every method, not only the candidates: an override in a test keeps its base.
        for node in self.members.methods:
            # Overloads of as many parameters stand together: a call may be read as the wrong one.
            for other in self.members.bases(node) | self.members.overloads(node):
                self._keeps[node].add(other)
                self._keeps[other].add(node)

    def _unreached(self, dead: AbstractSet[str]) -> set[str]:
        """*dead* without each method something outside the set keeps alive, in turn."""
        left = set(dead)
        keeps_alive: dict[str, list[str]] = defaultdict(list)
        for node in left:
            for user in self._keeps.get(node, ()):
                keeps_alive[user].append(node)
        stack = [user for user in keeps_alive if user not in left]
        while stack:
            for node in keeps_alive.get(stack.pop(), ()):
                if node in left:
                    left.discard(node)
                    stack.append(node)
        return left

    # -- holds the graph knows --------------------------------------------

    def _is_held(self, node: str, dynamic_patterns: tuple[str, ...]) -> bool:
        return (
            self.rules.is_held(node)
            or self.ctx._name_matches_dynamic(self.members.methods[node]["name"], dynamic_patterns)
            or self._may_be_called(node)
        )

    def _may_be_called(self, node: str) -> bool:
        """An undecided call, from somewhere else, that could run *node* or stand for it."""
        reach = self.ctx._open
        calls = {*reach.reaching(node), *(c for b in self.members.bases(node) for c in reach.naming(b))}
        return any(call.caller != node for call in calls)

    # -- holds the text knows ---------------------------------------------

    def _searched(self, dead: set[str]) -> dict[str, _Verdict]:
        """What of *dead* is left after a search of every text for its name and its type's."""
        if not dead:
            return {}
        texts = NameSearch(
            repository_texts(self.ctx._source_map, self.ctx._repo_root),
            self.graph,
            self.ctx._parsed_files,
            self.members.suffix,
        )
        methods = self.members.methods
        written = texts.written({methods[node]["name"] for node in dead})
        built = self._built_names(texts)
        embedded = texts.embedded_in_docs()
        left = {
            node
            for node in dead
            if methods[node]["file_path"] not in embedded
            and not self._is_mentioned(node, written[methods[node]["name"]])
            and not methods[node]["name"].startswith(built[0])
            and not methods[node]["name"].endswith(built[1])
        }
        left -= self.rules.bound_by_name(left, texts)
        types = self._type_uses(texts, {self._type_name(node) for node in left})
        return {
            node: self._verdict(node, written[methods[node]["name"]], types)
            for node in left
            if self._type_name(node) not in types.called_by_name
        }

    def _built_names(self, texts: NameSearch) -> tuple[tuple[str, ...], tuple[str, ...]]:
        """The starts and endings of method names some code file builds to look one up."""
        starts: set[str] = set()
        endings: set[str] = set()
        for _, blob, _ in texts.files_with(self.rules.lookups):
            starts.update(m.decode() for m in self.rules.built_start.findall(blob))
            endings.update(m.decode() for m in self.rules.built_end.findall(blob))
        return tuple(sorted(starts)), tuple(sorted(endings))

    def _type_name(self, node: str) -> str:
        return last_name(self.members.methods[node].get("parent_name"))

    def _is_mentioned(self, node: str, written: Written) -> bool:
        """Whether a place no call explains could mean this method."""
        if not written.mentions:
            return False
        near = self.members.family_files(self.members.type_of(node))
        static = "static" in (self.members.methods[node].get("modifiers") or ())
        return any(
            not place.bare
            or place.path in near
            or place.path in self._unread
            or (place.path.endswith(self.members.suffix) and place.path not in self.ctx._parsed_files)
            or static
            or (place.called and self.rules.skips_local_types)
            for place in written.mentions
        )

    def _type_uses(self, texts: NameSearch, names: set[str]) -> _TypeUses:
        """How the types of *names* are used other than by calling them."""
        called: set[str] = set()
        doubts: dict[str, str] = {}
        for path, blob, found in texts.files_with(names):
            here = {name.decode() for name in found}
            if path.endswith(self.members.suffix):
                called |= self.rules.called_types(blob, here)
                reasons = self._handed_over(path, blob, here)
            else:
                reasons = _named_by_path(path, blob, here)
            for name, why in reasons:
                doubts.setdefault(name, why)
        return _TypeUses(frozenset(called), doubts)

    def _handed_over(self, path: str, blob: bytes, types: set[str]) -> Iterator[tuple[str, str]]:
        """Each of *types* whose value a code file gives to a library, and where."""
        for match in _HANDED_OVER.finditer(blob):
            name = match.group(1).decode()
            line = blob.count(b"\n", 0, match.start(1)) + 1 if name in types else 0
            if line and self._leaves(path, line, name):
                yield name, f"{path}:{line} hands a '{name}' to a library"

    def _leaves(self, path: str, line: int, name: str) -> bool:
        """Whether a call on *line*, other than the construction of *name*, runs no code of ours."""
        parsed = self.ctx._parsed_files.get(path)
        for call in parsed.calls if parsed is not None else ():
            if call.line != line or call.target_name == name or call.target_name in self.rules.collects:
                continue
            caller = call.caller_symbol_id
            ours = caller in self.graph and any(
                line in (edge.get("call_lines") or ())
                and self.graph.nodes[target].get("name") == call.target_name
                for _, target, edge in self.graph.out_edges(caller, data=True)
            )
            if not ours:
                return True
        return False

    def _verdict(self, node: str, written: Written, types: _TypeUses) -> _Verdict:
        data = self.members.methods[node]
        doubt = types.doubts.get(self._type_name(node))
        if written.documented and data.get("visibility") == "public":
            doubt = f"{written.documented} documents a call of '{data['name']}'"
        if doubt:
            return _Verdict(
                EXPLAINED_CONFIDENCE, f"May be used from outside: {doubt}", doubted=True
            )
        if why := self.rules.outside_use(node):
            return _Verdict(EXPLAINED_CONFIDENCE, f"May be used from outside: {why}")
        if written.count == 1:
            return _Verdict(
                WRITTEN_ONCE_CONFIDENCE, "Its name is written once in the repository, where it is declared"
            )
        return _Verdict(
            EXPLAINED_CONFIDENCE,
            f"No other place that writes '{data['name']}' is a use of it, or only an unused method's",
        )

    # -- findings ---------------------------------------------------------

    def _is_listed_above(self, node: str) -> bool:
        """Whether the finding on a base of *node* stands for it too."""
        return self.rules.lists_families_once and any(
            self.rules.answers(node, other) for other in self._keeps.get(node, ())
        )

    def _finding(
        self, node: str, verdicts: dict[str, _Verdict], dead: AbstractSet[str]
    ) -> DeadCodeFindingData:
        """The finding on *node*, and on its overrides where it stands for them: then it is
        as sure as the least sure of them, and says where each one is."""
        others = sorted(self._family(node)) if self.rules.lists_families_once else []
        verdict = min((verdicts[one] for one in (node, *others)), key=_sureness)
        places = [self.members.methods[one] for one in others]
        data = self.members.methods[node]
        name, path = data["name"], data["file_path"]
        finding = DeadCodeFindingData(
            kind=DeadCodeKind.UNUSED_METHOD,
            file_path=path,
            symbol_name=name,
            symbol_kind="method",
            confidence=verdict.confidence,
            reason=f"Method '{name}' of '{self._type_name(node)}' {self._why_dead(node, others, dead)}",
            evidence=[
                verdict.evidence,
                *(f"Remove with it: {data['file_path']}:{data.get('start_line')}" for data in places),
            ],
            safe_to_delete=False,
            **_symbol_span(data),
            **self.ctx._git_fields(path),
        )
        if verdict.doubted:
            finding.doubt(Doubt.OUTSIDE_USE)
        return finding

    def _why_dead(self, node: str, others: list[str], dead: AbstractSet[str]) -> str:
        """What the reason says after the method's name: which unused methods go with it.
        What uses one of the *others* the finding stands for uses the method."""
        family = self._family(node)
        users = {
            user
            for user, _, edge in self.graph.in_edges([node, *others], data=True)
            if user in dead and edge.get("edge_type") not in NON_DEPENDENCY_EDGE_TYPES
        } - {node}
        why = "is not used in this repository"
        if users - family:
            why = f"is used only by unused methods: {self._listed(users - family)}"
        if not family:
            return why
        both = "both" if len(family) == 1 else "all"
        return f"{why}. It is one member with {self._listed(family)}: remove {both}"

    def _family(self, node: str) -> set[str]:
        """What compiles only together with *node*: each member it implements or overrides,
        each that implements or overrides it, and theirs in turn."""
        found, stack = {node}, [node]
        while stack:
            one = stack.pop()
            for other in self._keeps.get(one, set()) - found:
                if self.rules.answers(one, other) or self.rules.answers(other, one):
                    found.add(other)
                    stack.append(other)
        return found - {node}

    def _listed(self, nodes: AbstractSet[str]) -> str:
        names = sorted({f"{self._type_name(n)}.{self.members.methods[n]['name']}" for n in nodes})
        more = f" and {len(names) - 3} more" if len(names) > 3 else ""
        return ", ".join(names[:3]) + more


def _sureness(verdict: _Verdict) -> tuple[bool, float]:
    return not verdict.doubted, verdict.confidence


class _TypeUses(NamedTuple):
    #: Types whose members something calls by name: in an attribute, as a JSON-RPC target,
    #: from the script of a page.
    called_by_name: frozenset[str]
    #: ``type -> why its members may be used from outside``.
    doubts: dict[str, str]


def _named_by_path(path: str, blob: bytes, types: set[str]) -> Iterator[tuple[str, str]]:
    """Each of *types* a file that is neither code nor prose names by its full path."""
    if path.endswith((".md", ".txt", ".rst")):
        return
    for match in _TYPE_PATH.finditer(blob):
        if (name := match.group(1).decode()) in types:
            yield name, f"{path} names its type '{name}'"

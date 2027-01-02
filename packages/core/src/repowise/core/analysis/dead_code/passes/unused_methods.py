"""The unused-method pass: C# methods nothing in the repository uses, private ones included.

A method is dead when every user of it is dead, a use of a base member being a use of
each override and the other way round. A claim is held back by whatever could run the
method unseen: an undecided call, an attribute, a base outside the repository, a name
written where no call explains it. A held method counts as used, so what it calls is
never reported.

One language, because one was measured: hand-read samples on unseen repositories decide
which language may join. The other passes leave methods alone (``symbol_rules``).
"""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Collection, Iterator
from collections.abc import Set as AbstractSet
from pathlib import Path
from typing import TYPE_CHECKING, NamedTuple

from repowise.core.code_origin import code_origin
from repowise.core.fs_walk import is_unity_project_root
from repowise.core.ingestion.models import NON_DEPENDENCY_EDGE_TYPES

from ..contract_methods import (
    CSHARP_COLLECTION_MEMBERS,
    is_contract_method,
    is_csharp_runtime_name,
)
from ..csharp_members import CSharpMembers, last_name
from ..csharp_mentions import NameSearch, Written, repository_texts
from ..decorator_rules import csharp_attribute_caller
from ..finding_helpers import _symbol_span
from ..mentions import searchable_token
from ..models import DeadCodeFindingData, DeadCodeKind
from ..risk_factors import Doubt
from ..symbol_rules import _ENTRY_POINT_SYMBOL_NAMES

if TYPE_CHECKING:
    from ..analyzer import DeadCodeAnalyzer

#: The name is written once in the repository, at the declaration.
WRITTEN_ONCE_CONFIDENCE = 0.8
#: The name is written elsewhere, and each place is another member or a dead method.
EXPLAINED_CONFIDENCE = 0.65

#: ``new Handler(`` as an argument, and what puts an object into a collection of ours.
_HANDED_OVER = re.compile(rb"[(,]\s*new (\w+)\s*\(")
_COLLECTS = frozenset({"Add", "AddRange", "Enqueue", "Insert", "Push", "TryAdd"})
#: A JSON-RPC target: the peer calls each public method by its name.
_RPC_TARGET = re.compile(rb"\bAddLocalRpcTarget\b|\bJsonRpc\s*\.\s*Attach\b|\bnew JsonRpc\s*\(")
#: An object a browser control gives to its page, whose script calls it by name, often in
#: another casing: CefSharp, WebView2, the ``WebBrowser`` control and the older web view.
_SCRIPT_TARGET = re.compile(
    rb"(?:\bJavascriptObjectRepository\s*\.\s*Register|\bRegister(?:Async)?JsObject"
    rb"|\bAddHostObjectToScript|\bAddWebAllowedObject)\s*\(\s*[^,;]+,"
    rb"\s*(?:\w+\s*:\s*)?(?P<given>[^,;]+)"
    rb"|\bObjectForScripting\s*=(?!=)\s*(?P<set>[^;]+)"
)
_CREATED = re.compile(rb"^\s*new\s+(?:\w+\.)*(\w+)")
_IN_ATTRIBUTE = re.compile(rb"(?m)^[ \t]*\[[^\n]*?\btypeof\(\s*([\w.]+)")
#: A string or config value that ends in a type: ``"My.App.Handler"``, ``type: app:Handler``.
_TYPE_PATH = re.compile(rb"(?<!\w)\w{1,60}[.:]([A-Z]\w{0,80})\b(?!\.)")
_LOOKUPS = frozenset({"GetMethod", "GetMethods", "GetRuntimeMethod", "InvokeMember"})
_BUILT_PREFIX = re.compile(rb"\"(\w{2,})(?:\{|\"\s*\+)")
_DELEGATE = re.compile(rb"\bdelegate\s[^;{(]*?(\w+)\s*(?:<[^()]*>\s*)?\(")
_BUILT_SUFFIX = re.compile(rb"(?:\}|\+\s*\")(_\w{2,})\"")


class _Verdict(NamedTuple):
    confidence: float
    evidence: str
    #: *evidence* says what outside the repository may still reach it.
    doubted: bool = False


#: A script of a Unity package, which has no project around it.
_UNITY = re.compile(rb"^[^\S\n]*(?:global\s+)?using\s+Unity(?:Engine|Editor)\b", re.MULTILINE)


class UnusedMethodPass:
    """Judges the C# methods of the graph."""

    def __init__(self, ctx: DeadCodeAnalyzer) -> None:
        self.ctx = ctx
        self.graph = ctx.graph

    def run(
        self, dynamic_patterns: tuple[str, ...], whitelist: AbstractSet[str]
    ) -> list[DeadCodeFindingData]:
        """Unused C# methods. Empty without the sources: names could not be searched."""
        sources = self.ctx._source_map
        if not sources or not any(path.endswith(".cs") for path in sources):
            return []
        self.members = CSharpMembers(self.graph, self.ctx._parsed_files, sources)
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
        return [self._finding(node, verdicts[node], dead) for node in sorted(dead)]

    # -- candidates -------------------------------------------------------

    def _judged_files(self, whitelist: AbstractSet[str]) -> set[str]:
        """Production C# files the parser read whole, outside Unity projects and packages,
        where the engine calls methods by name and scenes bind them."""
        sources = self.ctx._source_map
        root = self.ctx._repo_root
        unity: dict[str, bool] = {"": False}

        def in_unity(folder: str) -> bool:
            if folder not in unity:
                above = folder.rpartition("/")[0]
                unity[folder] = in_unity(above) or is_unity_project_root(Path(root) / folder)
            return unity[folder]

        if root is not None:
            unity[""] = is_unity_project_root(Path(root))
        out = set()
        for path, blob in sources.items():
            if not path.endswith(".cs") or path in whitelist or path in self._unread:
                continue
            node = self.graph.nodes.get(path, {})
            if node.get("is_test") or node.get("is_never_flag") or _UNITY.search(blob):
                continue
            if root is not None and in_unity(path.rpartition("/")[0]):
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
            and bool(searchable_token(name, language="csharp"))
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
        data = self.members.methods[node]
        owner = self.graph.nodes[self.members.owner(node)]
        return (
            self._is_named_by_a_host(data, owner)
            or self._answers_a_base(node, data.get("modifiers") or ())
            or self._is_published(data, owner)
            or self._is_attached_property(data)
            or self._is_delegate(data)
            or self.ctx._name_matches_dynamic(data["name"], dynamic_patterns)
            or self._may_be_called(node)
        )

    def _is_named_by_a_host(self, data: dict, owner: dict) -> bool:
        """A method the compiler, the runtime or an attribute's reader finds by its declaration."""
        name, modifiers = data["name"], data.get("modifiers") or ()
        return (
            not {"partial", "extern"}.isdisjoint(modifiers)
            or name in _ENTRY_POINT_SYMBOL_NAMES
            or is_contract_method(name, "method", "csharp", modifiers)
            or is_csharp_runtime_name(name, owner.get("name"))
            or csharp_attribute_caller(data.get("decorators") or (), owner.get("decorators") or ())
        )

    def _answers_a_base(self, node: str, modifiers: Collection[str]) -> bool:
        """A method that code outside the repository may call through a base or interface."""
        data, group = self.members.methods[node], self.members.type_of(node)
        if data.get("explicit_interface"):
            return True
        if "override" in modifiers and not self.members.bases(node):
            return True
        if data["name"] in CSHARP_COLLECTION_MEMBERS and self.members.is_collection(group):
            return True
        inside = data.get("visibility") == "private" or "static" in modifiers
        return not inside and bool(self.members.outside_bases(group))

    def _is_delegate(self, data: dict) -> bool:
        """A delegate type, which the parser reads as a method."""
        start = (data.get("start_line") or 1) - 1
        lines = self.ctx._source_map[data["file_path"]].split(b"\n", start + 3)
        found = _DELEGATE.search(b"\n".join(lines[start : start + 3]))
        return found is not None and found.group(1).decode() == data["name"]

    def _is_published(self, data: dict, owner: dict) -> bool:
        """An open member of an open type in a project that ships as a package. The project
        is asked as well as ``public_api``, which marks no protected member."""
        is_open = all(one.get("visibility") in ("public", "protected") for one in (data, owner))
        file = self.graph.nodes.get(data["file_path"], {})
        return is_open and bool(data.get("public_api") or file.get("package_export"))

    def _is_attached_property(self, data: dict) -> bool:
        """``GetDock`` or ``SetDock`` beside ``DockProperty`` or its registration: XAML calls it."""
        name = data["name"]
        if name[:3] not in ("Get", "Set") or "static" not in (data.get("modifiers") or ()):
            return False
        name = name[3:].encode()
        if not name:
            return False
        field = re.compile(rb"\b" + name + rb'Property\b|RegisterAttached\w*\(\s*"' + name + rb'"')
        return field.search(self.ctx._source_map[data["file_path"]]) is not None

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
        )
        methods = self.members.methods
        written = texts.written({methods[node]["name"] for node in dead})
        built = _built_names(texts)
        embedded = texts.embedded_in_docs()
        left = {
            node
            for node in dead
            if methods[node]["file_path"] not in embedded
            and not self._is_mentioned(node, written[methods[node]["name"]])
            and not methods[node]["name"].startswith(built[0])
            and not methods[node]["name"].endswith(built[1])
        }
        types = self._type_uses(texts, {self._type_name(node) for node in left})
        return {
            node: self._verdict(node, written[methods[node]["name"]], types)
            for node in left
            if self._type_name(node) not in types.called_by_name
        }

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
            or (place.path.endswith(".cs") and place.path not in self.ctx._parsed_files)
            or static
            for place in written.mentions
        )

    def _type_uses(self, texts: NameSearch, names: set[str]) -> _TypeUses:
        """How the types of *names* are used other than by calling them."""
        called: set[str] = set()
        doubts: dict[str, str] = {}
        for path, blob, found in texts.files_with(names):
            here = {name.decode() for name in found}
            if path.endswith(".cs"):
                called |= _called_types(blob, here)
                reasons = self._handed_over(path, blob, here)
            else:
                reasons = _named_by_path(path, blob, here)
            for name, why in reasons:
                doubts.setdefault(name, why)
        return _TypeUses(frozenset(called), doubts)

    def _handed_over(self, path: str, blob: bytes, types: set[str]) -> Iterator[tuple[str, str]]:
        """Each of *types* whose value a C# file gives to a library, and where."""
        for match in _HANDED_OVER.finditer(blob):
            name = match.group(1).decode()
            line = blob.count(b"\n", 0, match.start(1)) + 1 if name in types else 0
            if line and self._leaves(path, line, name):
                yield name, f"{path}:{line} hands a '{name}' to a library"

    def _leaves(self, path: str, line: int, name: str) -> bool:
        """Whether a call on *line*, other than the construction of *name*, runs no code of ours."""
        parsed = self.ctx._parsed_files.get(path)
        for call in parsed.calls if parsed is not None else ():
            if call.line != line or call.target_name == name or call.target_name in _COLLECTS:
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
        if written.count == 1:
            return _Verdict(
                WRITTEN_ONCE_CONFIDENCE, "Its name is written once in the repository, where it is declared"
            )
        return _Verdict(
            EXPLAINED_CONFIDENCE,
            f"No other place that writes '{data['name']}' is a use of it, or only an unused method's",
        )

    # -- findings ---------------------------------------------------------

    def _finding(self, node: str, verdict: _Verdict, dead: AbstractSet[str]) -> DeadCodeFindingData:
        data = self.members.methods[node]
        name, path = data["name"], data["file_path"]
        finding = DeadCodeFindingData(
            kind=DeadCodeKind.UNUSED_METHOD,
            file_path=path,
            symbol_name=name,
            symbol_kind="method",
            confidence=verdict.confidence,
            reason=f"Method '{name}' of '{self._type_name(node)}' {self._why_dead(node, dead)}",
            evidence=[verdict.evidence],
            safe_to_delete=False,
            **_symbol_span(data),
            **self.ctx._git_fields(path),
        )
        if verdict.doubted:
            finding.doubt(Doubt.OUTSIDE_USE)
        return finding

    def _why_dead(self, node: str, dead: AbstractSet[str]) -> str:
        """What the reason says after the method's name: which unused methods go with it."""
        family = self._family(node)
        users = {
            user
            for user, _, edge in self.graph.in_edges(node, data=True)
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
                if self._answers(one, other) or self._answers(other, one):
                    found.add(other)
                    stack.append(other)
        return found - {node}

    def _answers(self, node: str, base: str) -> bool:
        """Whether *node* implements or overrides *base*. ``CSharpMembers.bases`` goes by name,
        so a namesake with other parameters, or one that only hides the base's, is left out."""
        methods = self.members.methods
        if base not in self.members.bases(node) or _parameters(methods[node]) != _parameters(
            methods[base]
        ):
            return False
        owner = self.graph.nodes[self.members.owner(base)]
        return owner.get("kind") == "interface" or "override" in (methods[node].get("modifiers") or ())

    def _listed(self, nodes: AbstractSet[str]) -> str:
        names = sorted({f"{self._type_name(n)}.{self.members.methods[n]['name']}" for n in nodes})
        more = f" and {len(names) - 3} more" if len(names) > 3 else ""
        return ", ".join(names[:3]) + more


def _parameters(data: dict) -> list[str]:
    """The parameter types a method's signature writes, without their names and defaults."""
    written = (data.get("signature") or "").partition("(")[2].rpartition(")")[0]
    # A comma inside ``Dictionary<K, V>`` splits it the same way on both sides.
    return [part.partition("=")[0].rpartition(" ")[0].strip() for part in written.split(",")]


class _TypeUses(NamedTuple):
    #: Types whose members something calls by name: in an attribute, as a JSON-RPC target,
    #: from the script of a page.
    called_by_name: frozenset[str]
    #: ``type -> why its members may be used from outside``.
    doubts: dict[str, str]


def _called_types(blob: bytes, types: set[str]) -> set[str]:
    """Which of *types*, all named in this C# file, something calls the members of by name."""
    if _RPC_TARGET.search(blob):
        return types
    scripted = _script_targets(blob, types)
    return scripted | (types & {m.rpartition(b".")[2].decode() for m in _IN_ATTRIBUTE.findall(blob)})


def _script_targets(blob: bytes, types: set[str]) -> set[str]:
    """Which of *types* a C# file gives to the script of a page: the type it creates, or
    declares the given variable with. Every one the file names when it does not show that."""
    found: set[str] = set()
    for match in _SCRIPT_TARGET.finditer(blob):
        given = (match["given"] or match["set"]).strip()
        created = _CREATED.match(given)
        names = {created.group(1).decode()} if created else _declared_types(blob, given)
        found |= types & names if names else types
    return found


def _declared_types(blob: bytes, variable: bytes) -> set[str]:
    """Each type *blob* declares *variable* with or creates for it."""
    name = re.escape(variable.removeprefix(b"this.").rstrip(b") \t\r\n"))
    declared = re.findall(rb"\b(\w+)\??\s+" + name + rb"\s*[;=,){]", blob)
    created = re.findall(rb"\b" + name + rb"\s*=\s*new\s+(?:\w+\.)*(\w+)", blob)
    return {found.decode() for found in (*declared, *created)} - {"var", "return"}


def _named_by_path(path: str, blob: bytes, types: set[str]) -> Iterator[tuple[str, str]]:
    """Each of *types* a file that is neither C# nor prose names by its full path."""
    if path.endswith((".md", ".txt", ".rst")):
        return
    for match in _TYPE_PATH.finditer(blob):
        if (name := match.group(1).decode()) in types:
            yield name, f"{path} names its type '{name}'"


def _built_names(texts: NameSearch) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """The starts and endings of method names some C# file builds to look one up."""
    starts: set[str] = set()
    endings: set[str] = set()
    for _, blob, _ in texts.files_with(_LOOKUPS):
        starts.update(m.decode() for m in _BUILT_PREFIX.findall(blob))
        endings.update(m.decode() for m in _BUILT_SUFFIX.findall(blob))
    return tuple(sorted(starts)), tuple(sorted(endings))

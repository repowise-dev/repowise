"""Name-granular reachability for Apex.

Apex has no imports, and the platform enters code no Apex source names (a
trigger on DML, an ``@AuraEnabled`` call from Lightning, a scheduled job). So a
``.cls`` file is live when it is a root (a test, an entry annotation or
``global`` member, a platform interface) or when a live file names one of its
types, compared case-folded, or lands a use edge on it. Every non-Apex file
except docs, access grants and package manifests counts as live, which is how
Lightning, Visualforce, flows and custom metadata reach a class.

Apex has no method reflection, so a method is judged by the same name search
(:func:`settle_apex_findings`), less the ones dispatch or the platform reaches
(:meth:`ApexLiveness.reached_by_runtime`).

A fixpoint like the Swift pass: it only rescues, and two dead classes naming
each other stay dead. Ceiling: a name in a comment or string counts as a use
(strings because ``Type.forName('Foo')`` reaches classes that way).
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from functools import cached_property
from pathlib import Path, PurePosixPath
from typing import Any

from repowise.core.fs_walk import PRUNED_DIRS, walk_repo
from repowise.core.ids import file_path_of, is_external
from repowise.core.support_paths import DOC_EXTENSIONS

from ...entry_candidacy import is_reachability_root
from ...ingestion.decorator_names import decorator_base
from ...ingestion.models import REACHABILITY_USE_EDGE_TYPES
from ...ingestion.traverser import is_output_dir
from .constants import never_flag_path
from .contract_methods import APEX_PLATFORM_TYPES
from .file_reachability import has_dependency_importer
from .mentions import IDENTIFIER_RE, MIN_ANSWERABLE_NAME_LEN
from .models import DeadCodeFindingData, DeadCodeKind
from .risk_factors import Doubt

APEX_LANGUAGE = "apex"

#: Folded annotations whose member the platform or the test runner calls.
_ENTRY_ANNOTATIONS: frozenset[str] = frozenset(
    {
        "auraenabled",
        "invocablemethod",
        "invocablevariable",
        "restresource",
        "httpget",
        "httppost",
        "httpput",
        "httppatch",
        "httpdelete",
        "future",
        "remoteaction",
        "readonly",
        "namespaceaccessible",
        "istest",
        "testsetup",
    }
)

#: Opens a private member to tests in other files; a member rule, never a root.
_TEST_VISIBLE = "testvisible"

#: Modifiers that make a member callable from outside the org's source.
_ENTRY_MODIFIERS: frozenset[str] = frozenset({"global", "webservice", "testmethod"})

#: Top-level kinds a name use reaches (a trigger is a ``function``, never judged).
_TYPE_KINDS: frozenset[str] = frozenset({"class", "interface", "enum"})

#: Methods the runtime calls on any object: maps and sets hash and compare
#: keys, and string concatenation prints.
_OBJECT_METHODS: frozenset[str] = frozenset({"equals", "hashcode", "tostring"})

#: A member called through its base type's name, not its own.
_DISPATCH_MODIFIERS: frozenset[str] = frozenset({"override", "abstract"})

#: Visualforce binds ``{!total}`` to ``getTotal()`` and ``assignTo`` to ``setTotal()``.
_ACCESSOR_PREFIXES: tuple[bytes, ...] = (b"get", b"set")

#: Salesforce CLI state, and metadata types that cannot name an Apex class.
_SKIP_DIRS: frozenset[str] = PRUNED_DIRS | frozenset(
    {
        ".sfdx", ".sf",
        "fields", "layouts", "listViews", "compactLayouts", "recordTypes",
        "objectTranslations", "translations", "reports", "reportTypes", "dashboards",
        "standardValueSets", "standardValueSetTranslations", "globalValueSets",
        "globalValueSetTranslations", "sharingRules", "matchingRules", "duplicateRules",
    }
)

#: Unindexed metadata, markup and project configs that can name an Apex class.
_METADATA_SUFFIXES: tuple[str, ...] = (
    ".xml", ".page", ".component", ".cmp", ".app", ".evt", ".intf", ".design",
    ".flow", ".object", ".email", ".workflow", ".tokens", ".yml", ".yaml", ".json",
)

#: Access grants and package manifests list classes without using them.
_LISTING_SUFFIXES: tuple[str, ...] = (
    ".profile-meta.xml", ".permissionset-meta.xml", ".permissionsetgroup-meta.xml",
    ".mutingpermissionset-meta.xml", ".profile", ".permissionset", ".cls-meta.xml",
    ".trigger-meta.xml",
)
_LISTING_NAMES: frozenset[str] = frozenset({"package.xml"})
_LISTING_PREFIXES: tuple[str, ...] = ("destructivechanges",)

#: Prose whose class names describe rather than use.
_PROSE_SUFFIXES: tuple[str, ...] = tuple(DOC_EXTENSIONS | {".markdown", ".html", ".htm"})

#: Read budget; past it the metadata is unread, so no Apex file is judged.
_PER_FILE_BYTES = 2 * 1024 * 1024
_TOTAL_BYTES = 256 * 1024 * 1024


def _folded(name: str) -> bytes:
    """*name* as the identifier scan yields it, folded."""
    return name.casefold().encode("ascii", "ignore")


def _folded_annotations(decorators: Iterable[str]) -> set[str]:
    """Each annotation base in a modifiers blob, folded (``@IsTest`` -> ``istest``)."""
    return {
        decorator_base(token).casefold()
        for blob in decorators
        for token in str(blob).split("@")
        if token.strip()
    }


def is_apex_entry_member(sym: Mapping[str, Any], *, as_root: bool = False) -> bool:
    """Whether the runtime, a test or a subscriber reaches this Apex member by itself.

    *as_root* asks whether the member also makes its class an entry point,
    which ``@TestVisible`` does not.
    """
    if sym.get("language") != APEX_LANGUAGE:
        return False
    annotations = _folded_annotations(sym.get("decorators") or ())
    if annotations & _ENTRY_ANNOTATIONS or (not as_root and _TEST_VISIBLE in annotations):
        return True
    return not _ENTRY_MODIFIERS.isdisjoint(sym.get("modifiers") or ())


def _bound_names(name: bytes) -> tuple[bytes, ...]:
    """The folded names a use of method *name* may be written as: its own and,
    for an accessor, the property a Visualforce expression binds."""
    for prefix in _ACCESSOR_PREFIXES:
        if name.startswith(prefix) and len(name) > len(prefix):
            return (name, name[len(prefix) :])
    return (name,)


def _dispatched_by_shape(sym: Mapping[str, Any], parent: str) -> bool:
    """A method the runtime or a base type's call reaches whatever its name.

    A function outside any type (an anonymous-Apex script's, which the config
    that runs the file calls), a constructor, ``equals``/``hashCode``/
    ``toString``, and an ``override`` or ``abstract`` member.
    """
    name = (sym.get("name") or "").casefold()
    return (
        not parent
        or name == parent
        or name in _OBJECT_METHODS
        or not _DISPATCH_MODIFIERS.isdisjoint(sym.get("modifiers") or ())
    )


def _with_foreign_ancestor(parents: Mapping[str, set[str]], declared: set[str]) -> frozenset[str]:
    """The types in *parents* (``type -> base types``) with a platform base or
    one outside *declared*, directly or through a declared base.

    Heritage drops the qualifier, so ``System.Comparator`` counts as the
    platform's even when some class declares a nested ``Comparator``.
    """
    local = declared - APEX_PLATFORM_TYPES
    contract: set[str] = set()
    changed = True
    while changed:
        changed = False
        for child, bases in parents.items():
            if child not in contract and any(b not in local or b in contract for b in bases):
                contract.add(child)
                changed = True
    return frozenset(contract)


def _is_page_bound(sym: Mapping[str, Any]) -> bool:
    """A Visualforce shape: an action returning ``PageReference``, or an extension
    constructor taking a standard controller.

    Ceiling: until Visualforce pages are parsed, a page naming the class may sit
    outside the repository, so the shape alone keeps the class live. A helper
    that merely returns a ``PageReference`` is kept live with it.
    """
    if sym.get("visibility") != "public":
        return False
    _head, arrow, returns = (sym.get("signature") or "").casefold().rpartition("->")
    if arrow:
        return returns.strip().rsplit(".", 1)[-1] == "pagereference"
    # A constructor's signature has no return arrow.
    return sym.get("kind") == "function" and (
        "standardcontroller" in returns or "standardsetcontroller" in returns
    )


def _is_listing(path: str) -> bool:
    lowered = PurePosixPath(path).name.lower()
    return (
        lowered in _LISTING_NAMES
        or lowered.startswith(_LISTING_PREFIXES)
        or lowered.endswith(_LISTING_SUFFIXES)
    )


def _is_metadata_record(lowered: str) -> bool:
    # mdapi custom metadata records are ``customMetadata/<Type>.<Record>.md``.
    return lowered.endswith(".md") and "/custommetadata/" in f"/{lowered}"


def _is_doc(path: str) -> bool:
    lowered = path.lower()
    return lowered.endswith(_PROSE_SUFFIXES) and not _is_metadata_record(lowered)


def _is_metadata(path: str) -> bool:
    lowered = path.lower()
    return lowered.endswith(_METADATA_SUFFIXES) or _is_metadata_record(lowered)


def _mentions(blob: bytes, names: frozenset[bytes]) -> set[bytes]:
    """The folded Apex type *names* written in *blob*."""
    return {t for m in IDENTIFIER_RE.finditer(blob.lower()) if (t := m.group()) in names}


def _metadata_paths(repo_root: Path, indexed: Mapping[str, bytes]) -> Iterable[str]:
    """Repo-relative paths of unindexed Salesforce metadata, sorted for a stable budget."""
    found: list[str] = []
    for current, _dirs, files in walk_repo(repo_root, prune_dirs=_SKIP_DIRS, prune=is_output_dir):
        rel_dir = current.relative_to(repo_root).as_posix()
        for name in files:
            rel = name if rel_dir == "." else f"{rel_dir}/{name}"
            if rel not in indexed and _is_metadata(rel):
                found.append(rel)
    return sorted(found)


class _ApexFacts:
    """Declared top-level type names and folded name mentions, read once."""

    def __init__(
        self,
        graph: Any,
        files: list[str],
        source_map: Mapping[str, bytes],
        repo_root: Path | None,
        unread: frozenset[bytes],
    ) -> None:
        self.declared: dict[str, set[bytes]] = {}  # apex file -> folded top-level type names
        self.nested: set[bytes] = set()  # folded nested type names
        members = self._read_declarations(graph, files)
        names = frozenset(members.union(self.nested, *self.declared.values()))
        apex = set(files)
        self.users: dict[bytes, set[str]] = {}  # folded name -> apex files writing it
        self.external: set[bytes] = set()  # folded names written outside Apex
        for path, blob in source_map.items():
            if path in apex:
                for name in _mentions(blob, names):
                    self.users.setdefault(name, set()).add(path)
            elif not _is_listing(path) and not _is_doc(path):
                self.external |= _mentions(blob, names)
        # A name in a file ingestion skipped may be a use we could not read.
        self.external |= names & unread
        # Without the repository the metadata is unread, so nothing is judged.
        self.complete = repo_root is not None and self._read_metadata(repo_root, source_map, names)

    def _read_declarations(self, graph: Any, files: list[str]) -> set[bytes]:
        """Fill :attr:`declared` and :attr:`nested`; return the folded names a
        method use may be written as."""
        members: set[bytes] = set()
        for path in files:
            # The stem names the class, and a script kept as ``.cls`` that a config runs by path.
            self.declared[path] = {_folded(PurePosixPath(path).stem)}
            for data in _defined(graph, path):
                name = _folded(data.get("name") or "")
                if not name:
                    continue
                if data.get("kind") == "method":
                    members.update(_bound_names(name))
                elif data.get("kind") not in _TYPE_KINDS:
                    continue
                elif data.get("parent_name"):
                    self.nested.add(name)
                else:
                    self.declared[path].add(name)
        return members

    def _read_metadata(
        self, repo_root: Path, source_map: Mapping[str, bytes], names: frozenset[bytes]
    ) -> bool:
        """Read metadata mentions; False when the budget ran out first."""
        budget = _TOTAL_BYTES
        for rel in _metadata_paths(repo_root, source_map):
            if budget <= 0:
                return False
            if _is_listing(rel):
                continue
            try:
                with open(repo_root / rel, "rb") as handle:
                    blob = handle.read(min(_PER_FILE_BYTES, budget))
            except OSError:
                continue
            budget -= len(blob)
            self.external |= _mentions(blob, names)
        return True


def _defined(graph: Any, path: str) -> Iterable[dict]:
    return (graph.nodes.get(symbol, {}) for symbol in _defined_ids(graph, path))


def _defined_ids(graph: Any, path: str) -> Iterable[str]:
    for _path, symbol, edge in graph.out_edges(path, data=True):
        if edge.get("edge_type") == "defines":
            yield symbol


def _apex_files(graph: Any) -> list[str]:
    return [
        node
        for node, data in graph.nodes(data=True)
        if isinstance(node, str)
        and data.get("node_type", "file") == "file"
        and data.get("language") == APEX_LANGUAGE
    ]


def _extends_platform_type(parsed: Any) -> bool:
    """A class in the parsed file extends or implements a platform-instantiated type."""
    return any(
        (relation.parent_name or "").casefold() in APEX_PLATFORM_TYPES
        for relation in getattr(parsed, "heritage", None) or ()
    )


def _is_root(graph: Any, path: str, parsed_files: Mapping[str, Any]) -> bool:
    node = graph.nodes[path]
    if (
        is_reachability_root(node)
        or node.get("is_test", False)
        or never_flag_path(path)
        or has_dependency_importer(graph, path)
    ):
        return True
    parsed = parsed_files.get(path)
    # Without the parse its heritage is unknown, which is not evidence of death.
    if parsed is None or _extends_platform_type(parsed):
        return True
    return any(
        is_apex_entry_member(data, as_root=True) or _is_page_bound(data)
        for data in _defined(graph, path)
    )


class _Reach:
    """The fixpoint: which candidates a live file reaches."""

    def __init__(self, graph: Any, facts: _ApexFacts, candidates: set[str]) -> None:
        self.graph = graph
        self.facts = facts
        self.candidates = candidates
        self.reached: set[str] = set()

    def run(self) -> frozenset[str]:
        changed = True
        while changed:
            changed = False
            for path in sorted(self.candidates - self.reached):
                if self._named(path) or self._used(path):
                    self.reached.add(path)
                    changed = True
        return frozenset(self.reached)

    def _live(self, path: str) -> bool:
        return path not in self.candidates or path in self.reached

    def _named(self, path: str) -> bool:
        """A live file writes a type name *path* declares (or the name cannot be searched)."""
        facts = self.facts
        for name in facts.declared.get(path, ()):
            if len(name) < MIN_ANSWERABLE_NAME_LEN or name in facts.external:
                return True
            if any(user != path and self._live(user) for user in facts.users.get(name, ())):
                return True
        return False

    def _used(self, path: str) -> bool:
        """A use edge from a live file lands on a symbol *path* declares."""
        for symbol in _defined_ids(self.graph, path):
            for user, _symbol, use in self.graph.in_edges(symbol, data=True):
                if use.get("edge_type") not in REACHABILITY_USE_EDGE_TYPES or is_external(user):
                    continue
                source = file_path_of(user)
                if source != path and self._live(source):
                    return True
        return False


class ApexLiveness:
    """Which Apex files are live, and the folded name facts behind that answer."""

    def __init__(
        self,
        graph: Any,
        source_map: Mapping[str, bytes],
        parsed_files: Mapping[str, Any],
        repo_root: Path | None,
        unread: frozenset[bytes] = frozenset(),
    ) -> None:
        """*unread* holds the folded identifiers of files ingestion skipped."""
        files = _apex_files(graph)
        self.files = frozenset(files)
        self._graph = graph
        self._parsed_files = parsed_files
        self.facts: _ApexFacts | None = None
        self.live = self.files
        # Unread means unjudged: an Apex file, or the metadata, we could not read.
        if not files or any(path not in source_map for path in files):
            return
        facts = _ApexFacts(graph, files, source_map, Path(repo_root) if repo_root else None, unread)
        if not facts.complete:
            return
        self.facts = facts
        candidates = {path for path in files if not _is_root(graph, path, parsed_files)}
        self.live = self.files - candidates | _Reach(graph, facts, candidates).run()

    def named_outside(self, name: str, path: str, *, method: bool = False) -> bool:
        """Whether a live file other than *path*, or any non-Apex file, writes
        *name* (or, for an accessor *method*, the property it binds)."""
        if self.facts is None:
            return True
        facts = self.facts
        folded = _folded(name)
        return any(
            written in facts.external
            or any(user != path and user in self.live for user in facts.users.get(written, ()))
            for written in (_bound_names(folded) if method else (folded,))
        )

    def reached_by_runtime(self, sym: Mapping[str, Any]) -> bool:
        """Whether something other than a name use reaches this Apex symbol.

        An entry member (:func:`is_apex_entry_member`), a method its shape says
        is called by dispatch (:func:`_dispatched_by_shape`), an interface's own
        method, a non-private method of a type with a platform ancestor, which
        may implement that contract (``execute`` of a ``Queueable``), and one of
        a controller whose page is not in the repository.
        """
        if is_apex_entry_member(sym):
            return True
        if sym.get("language") != APEX_LANGUAGE or sym.get("kind") != "method":
            return False
        parent = (sym.get("parent_name") or "").casefold()
        return (
            _dispatched_by_shape(sym, parent)
            or (sym.get("file_path"), parent) in self._interfaces
            or (
                sym.get("visibility") != "private"
                and (
                    parent in self._contract_types
                    or sym.get("file_path") in self._unseen_page_controllers
                )
            )
        )

    @cached_property
    def _unseen_page_controllers(self) -> frozenset[str]:
        """Apex files with a Visualforce shape that nothing outside Apex names:
        the page, and so the members it binds, sits outside the repository."""
        facts = self.facts
        if facts is None:
            return self.files
        return frozenset(
            path
            for path in self.files
            if facts.external.isdisjoint(facts.declared[path])
            and any(_is_page_bound(data) for data in _defined(self._graph, path))
        )

    @cached_property
    def _interfaces(self) -> frozenset[tuple[str, str]]:
        """``(file, folded interface name)`` of every Apex interface."""
        return frozenset(
            (path, (data.get("name") or "").casefold())
            for path in self.files
            for data in _defined(self._graph, path)
            if data.get("kind") == "interface"
        )

    @cached_property
    def _contract_types(self) -> frozenset[str]:
        """Folded names of Apex types with an ancestor declared outside the
        repository (a platform interface or class), directly or through a
        repository parent."""
        declared = {
            (data.get("name") or "").casefold()
            for path in self.files
            for data in _defined(self._graph, path)
            if data.get("kind") in _TYPE_KINDS
        }
        parents: dict[str, set[str]] = {}
        for path in self.files:
            for relation in getattr(self._parsed_files.get(path), "heritage", None) or ():
                parents.setdefault((relation.child_name or "").casefold(), set()).add(
                    (relation.parent_name or "").casefold()
                )
        return _with_foreign_ancestor(parents, declared)


def _token_lines(blob: bytes) -> dict[bytes, list[int]]:
    """``{folded identifier: line numbers}`` of one file, lines counted as the parser counts them."""
    lines: dict[bytes, list[int]] = {}
    for lineno, line in enumerate(blob.lower().split(b"\n"), start=1):
        for token in {m.group() for m in IDENTIFIER_RE.finditer(line)}:
            lines.setdefault(token, []).append(lineno)
    return lines


def settle_apex_findings(
    findings: list[DeadCodeFindingData],
    liveness: ApexLiveness,
    source_map: Mapping[str, bytes],
) -> list[DeadCodeFindingData]:
    """Drop Apex symbol findings a case-folded name use answers; returns a new list.

    A top-level type of a live file is used (that is what made the file live),
    and a method of a dead file is left to its class's finding. Any other type
    or member is used when its own file writes its name, any case, outside its
    declaration (an overload's header line is not a use), and a nested type or
    public method also when a live file or any metadata names it (a method also
    by the property a Visualforce expression binds to its accessor).
    What survives stays below deletion-ready: with no import statement, no
    importer can show an Apex class unused.
    """
    token_lines: dict[str, dict[bytes, list[int]]] = {}
    headers: dict[tuple[str, str], set[int]] = {}
    for f in findings:
        if f.symbol_name and f.file_path in liveness.files and f.start_line is not None:
            headers.setdefault((f.file_path, f.symbol_name.casefold()), set()).add(f.start_line)

    kept: list[DeadCodeFindingData] = []
    for f in findings:
        if not _is_apex_symbol_finding(f, liveness):
            kept.append(f)
            continue
        if _apex_symbol_used(f, liveness, source_map, headers, token_lines):
            continue
        if f.kind is DeadCodeKind.UNUSED_EXPORT:
            f.doubt(
                Doubt.UNPROVEN_ABSENCE,
                "Apex has no imports, so it is judged by its name alone",
            )
            if f.symbol_kind == "method":
                # Nothing imports a method, so state the search that was made.
                f.reason = f"Public method '{f.symbol_name}' is not named by any live code or metadata"
                f.evidence[0] = f"No live Apex file, markup, flow or config names '{f.symbol_name}'"
        kept.append(f)
    return kept


def _is_apex_symbol_finding(f: DeadCodeFindingData, liveness: ApexLiveness) -> bool:
    return (
        f.file_path in liveness.files
        and bool(f.symbol_name)
        and f.kind in (DeadCodeKind.UNUSED_EXPORT, DeadCodeKind.UNUSED_INTERNAL)
    )


def _apex_symbol_used(
    f: DeadCodeFindingData,
    liveness: ApexLiveness,
    source_map: Mapping[str, bytes],
    headers: dict[tuple[str, str], set[int]],
    token_lines: dict[str, dict[bytes, list[int]]],
) -> bool:
    assert f.symbol_name is not None
    facts = liveness.facts
    folded = _folded(f.symbol_name)
    if len(folded) < MIN_ANSWERABLE_NAME_LEN:
        return True  # too short for the identifier scan, so unchecked
    top_level = facts is not None and folded in facts.declared.get(f.file_path, ())
    if f.kind is DeadCodeKind.UNUSED_EXPORT and top_level:
        return f.file_path in liveness.live
    method = f.symbol_kind == "method"
    if method and f.file_path not in liveness.live:
        return True  # the class's own finding covers its methods
    blob = source_map.get(f.file_path)
    if blob is None or f.start_line is None or f.end_line is None:
        return True  # unread, so unchecked
    if f.file_path not in token_lines:
        token_lines[f.file_path] = _token_lines(blob)
    own = headers.get((f.file_path, f.symbol_name.casefold()), set())
    # Written outside its own lines and outside a same-named sibling's header.
    if any(
        not f.start_line <= lineno <= f.end_line and lineno not in own
        for lineno in token_lines[f.file_path].get(folded, ())
    ):
        return True
    return f.kind is DeadCodeKind.UNUSED_EXPORT and liveness.named_outside(
        f.symbol_name, f.file_path, method=method
    )

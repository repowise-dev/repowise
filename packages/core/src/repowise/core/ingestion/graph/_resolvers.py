"""Heritage / member-read / call edge resolution for :class:`GraphBuilder`.

Each pass reads ``self._parsed_files`` and mutates ``self._graph`` in place,
emitting EXTENDS/IMPLEMENTS, ``reads``, and ``calls`` edges respectively.
"""

from __future__ import annotations

from bisect import bisect_left
from collections import defaultdict
from collections.abc import Iterable, Iterator
from dataclasses import replace
from functools import cache
from typing import Any

import structlog

from ...cancellation import check_cancelled
from ..celery_jobs import CeleryTasks, starts_a_task
from ..decorator_names import decorator_base
from ..external_calls import ExternalCallSite
from ..languages.specs.cpp import INCLUDE_FRAGMENT_EXTENSIONS
from ..models import (
    CELERY_HINT,
    CONTAINMENT_EDGE_TYPES,
    REGISTRATION_HINT,
    UNPLACED,
    CallSite,
    ParsedFile,
)
from ..open_calls import OpenCallLog, add_open_references, stamp_open_calls
from ..resolution_containment import Failure, resolve_contained
from ..resolved_call import ResolvedCall
from ..symbol_identity import file_of_symbol, make_symbol_id, module_symbol_id

log = structlog.get_logger(__name__)

#: Lowest call-resolution confidence a ``references`` edge may be built from.
#: Set above the resolver's global-unique tier (0.50), which binds a name to
#: the only symbol that carries it anywhere in the repo. That tier is a guess
#: even for a call; for a bare identifier it bound ordinary words to unrelated
#: files. See ``_add_reference_edges``.
_MIN_REFERENCE_CONFIDENCE = 0.85

#: Symbol kinds a resolved reference may land on, by how the name was spelled.
#: See ``_add_reference_edges`` for why a bare name never reaches a method. A
#: class is admitted: handing one over (``[FooService]``, ``isinstance(x, Foo)``)
#: is a use, and no grammar lets a bare class name stand for a local.
_BARE_REFERENCE_KINDS = frozenset({"function", "class"})
_QUALIFIED_REFERENCE_KINDS = frozenset({"function", "method", "class"})

#: Languages where a bare name may also land on a module-level binding
#: (``const OP = ...``, ``let cache = ...``). Their symbol tables hold only
#: top-level bindings, the shadow scan drops a name a parameter or local
#: binds, and their queries capture read positions (``OP.equals``, ``x === GT``,
#: ``{ id }``, ``typeof x``). Ceiling: other languages keep functions and
#: classes only until their read positions and shadow scan are checked the same way.
_BINDING_REFERENCE_LANGUAGES = frozenset({"typescript", "javascript"})
# Languages where a bare name reaches the methods of the class around it as values.
_BARE_METHOD_LANGUAGES = frozenset({"gdscript"})
_BINDING_REFERENCE_KINDS = _BARE_REFERENCE_KINDS | {"variable", "constant"}

#: Languages that share the MSBuild project graph, so the namespace and
#: partial-class passes below serve both. Call resolution and receiver typing
#: stay per-language and are deliberately not gated on this.
_DOTNET_LANGUAGES = frozenset({"csharp", "vbnet"})


def _keep_line(lines: list[int], line: int) -> None:
    """Put *line* in its place in the sorted *lines*, once."""
    at = bisect_left(lines, line)
    if at == len(lines) or lines[at] != line:
        lines.insert(at, line)


class ResolveMixin:
    """Symbol-level edge resolution passes run during ``build()``."""

    def _shared_import_maps(self) -> Any:
        """Build the import-name maps once per build; both resolvers share them."""
        maps = getattr(self, "_import_name_maps", None)
        if maps is None:
            from ..import_index import build_import_name_maps

            maps = build_import_name_maps(self._parsed_files, self._implicit_imports)
            self._import_name_maps = maps
        return maps

    def _resolve_heritage(
        self,
        import_targets: dict[str, set[str]],
        progress: Any | None = None,
        scope: frozenset[str] | None = None,
        jvm_index: Any | None = None,
    ) -> None:
        """Resolve heritage relations and add EXTENDS/IMPLEMENTS edges."""
        from ..heritage_resolver import HeritageResolver

        resolver = HeritageResolver(
            self._parsed_files,
            import_targets,
            import_maps=self._shared_import_maps(),
            jvm_index=jvm_index,
        )
        total_resolved = 0

        files_with_heritage = [(p, pf) for p, pf in self._scoped_items(scope) if pf.heritage]
        if progress:
            progress.on_phase_start("graph.heritage", len(files_with_heritage))
        for path, parsed in files_with_heritage:
            resolved = resolve_contained(
                self.resolve_failures,
                "heritage",
                path,
                resolver.resolve_file,
                path,
                parsed.heritage,
            )
            for rh in resolved or ():
                if rh.child_id in self._graph and rh.parent_id in self._graph:
                    if not self._graph.has_edge(rh.child_id, rh.parent_id):
                        self._graph.add_edge(
                            rh.child_id,
                            rh.parent_id,
                            edge_type=rh.edge_type,
                            confidence=rh.confidence,
                        )
                        total_resolved += 1
                    else:
                        existing = self._graph[rh.child_id][rh.parent_id]
                        if rh.confidence > existing.get("confidence", 0):
                            existing["confidence"] = rh.confidence
            check_cancelled()
            if progress:
                progress.on_item_done("graph.heritage")

        if progress:
            _phase_done = getattr(progress, "on_phase_done", None)
            if _phase_done is not None:
                _phase_done("graph.heritage")
        log.info("Heritage edges resolved", total=total_resolved)

    def _resolve_member_reads(
        self, progress: Any | None = None, scope: frozenset[str] | None = None
    ) -> None:
        """Phase 1c: emit ``reads`` edges for C# property / member access.

        Runs after type-use resolution so the dead-code analyser sees
        member access as evidence of reachability. The pass is C#-only
        today (the lever is largest there); the helper module is set
        up to receive other languages via additional strategies.
        """
        from ..languages.csharp_member_reads import (
            build_csharp_type_to_file,
            collect_csharp_source_texts,
            resolve_csharp_member_reads,
        )

        has_csharp = any(
            pf.file_info.language == "csharp" for pf in self._parsed_files.values()
        )
        if not has_csharp:
            return

        phase = "graph.member_reads"
        if progress:
            progress.on_phase_start(phase, None)
        try:
            cs_texts = collect_csharp_source_texts(self._parsed_files, self._source_map)
            if scope is not None:
                cs_texts = {path: text for path, text in cs_texts.items() if path in scope}
            type_to_file = build_csharp_type_to_file(self._parsed_files)
            added = resolve_csharp_member_reads(self._graph, cs_texts, type_to_file)
            log.info("member_read_edges", language="csharp", added=added)
        except Exception as exc:
            log.warning("member_reads_failed", error=str(exc))
        finally:
            if progress:
                done = getattr(progress, "on_phase_done", None)
                if callable(done):
                    done(phase)

    def _resolve_jvm_same_package(
        self, ctx: Any, progress: Any | None = None, scope: frozenset[str] | None = None
    ) -> None:
        """Emit same-package ``imports`` edges for JVM files.

        JVM languages reference same-package types without an import
        statement, so cohesive packages otherwise produce zero edges
        between sibling files. Conservative text-level scan against the
        JVM workspace index (already built — cached on *ctx* — by the
        import resolution phase). Imports that only a comment uses are
        hinted first, off the same texts.
        """
        from ..languages.jvm_comment_imports import mark_comment_only_imports
        from ..languages.jvm_same_package import (
            collect_jvm_source_texts,
            resolve_jvm_same_package_refs,
        )
        from ..resolvers.jvm_workspace import get_or_build_jvm_index

        has_jvm = any(
            pf.file_info.language in ("java", "kotlin", "scala")
            for pf in self._parsed_files.values()
        )
        if not has_jvm:
            return

        phase = "graph.same_package"
        if progress:
            progress.on_phase_start(phase, None)
        try:
            jvm_index = get_or_build_jvm_index(ctx)
            texts = collect_jvm_source_texts(self._parsed_files, self._source_map)
            if scope is not None:
                texts = {path: text for path, text in texts.items() if path in scope}
            mark_comment_only_imports(self._graph, self._parsed_files, texts)
            added = resolve_jvm_same_package_refs(
                self._graph, jvm_index, texts, build_units=self.build_units
            )
            log.info("same_package_edges", added=added)
        except Exception as exc:
            log.warning("jvm_same_package_failed", error=str(exc))
        finally:
            if progress:
                done = getattr(progress, "on_phase_done", None)
                if callable(done):
                    done(phase)

    def _resolve_dotnet_same_namespace(
        self, ctx: Any, progress: Any | None = None, scope: frozenset[str] | None = None
    ) -> None:
        """Emit same-namespace ``imports`` edges for C# and VB.NET files.

        Both languages reference same-namespace types with no import
        directive, and project-wide ``global using`` / ``<Using>`` /
        ``<Import>`` items widen that further, so cohesive code (and whole
        test suites) otherwise read as zero-edge orphans. VB.NET adds the
        harder case: most .vb files declare no namespace at all and sit in
        the project's ``<RootNamespace>``. Conservative text-level scan,
        same shape as the JVM same-package pass.
        """
        from ..languages.csharp_member_reads import collect_csharp_source_texts
        from ..languages.csharp_same_namespace import (
            resolve_csharp_same_namespace_refs,
        )
        from ..languages.scope_scan import collect_source_texts
        from ..languages.vbnet_same_namespace import (
            resolve_vbnet_same_namespace_refs,
        )
        from ..resolvers.dotnet import get_or_build_index

        languages = {
            pf.file_info.language
            for pf in self._parsed_files.values()
            if pf.file_info.language in _DOTNET_LANGUAGES
        }
        if not languages:
            return

        phase = "graph.same_namespace"
        if progress:
            progress.on_phase_start(phase, None)
        try:
            index = get_or_build_index(ctx)
            repo = getattr(index, "repo_path", None) if index is not None else None
            if "csharp" in languages:
                cs_texts = collect_csharp_source_texts(
                    self._parsed_files, self._source_map
                )
                added = resolve_csharp_same_namespace_refs(
                    self._graph, index, cs_texts, repo, set(scope) if scope is not None else None
                )
                if index is not None:
                    self._csharp_project_usings = _project_usings_by_file(index, cs_texts)
                log.info("same_namespace_edges", language="csharp", added=added)
            if "vbnet" in languages:
                vb_texts = collect_source_texts(
                    self._parsed_files, ("vbnet",), self._source_map
                )
                added = resolve_vbnet_same_namespace_refs(
                    self._graph, index, vb_texts, repo, set(scope) if scope is not None else None
                )
                log.info("same_namespace_edges", language="vbnet", added=added)
        except Exception as exc:
            log.warning("dotnet_same_namespace_failed", error=str(exc))
        finally:
            if progress:
                done = getattr(progress, "on_phase_done", None)
                if callable(done):
                    done(phase)

    def _resolve_ruby_spec_mirrors(
        self,
        progress: Any | None = None,
        scope: frozenset[str] | None = None,
    ) -> None:
        """Link rspec files to their subjects by the directory-mirror convention.

        RSpec loads ``spec_helper`` through ``.rspec`` and resolves the
        subject constant at runtime, so a typical spec file contains *no*
        require at all — every ``spec/lib/rack/protection/base_spec.rb``
        reads as a zero-edge orphan. The rspec convention mirrors the
        source tree: ``<root>/spec/<sub>/<name>_spec.rb`` tests
        ``<root>/<sub>/<name>.rb`` (or ``<root>/lib/<sub>/<name>.rb``).
        """
        ruby_files = [
            p
            for p, pf in self._parsed_files.items()
            if pf.file_info.language == "ruby" and (scope is None or p in scope)
        ]
        if not ruby_files:
            return

        phase = "graph.spec_mirrors"
        if progress:
            progress.on_phase_start(phase, None)
        try:
            added = 0
            for p in sorted(ruby_files):
                if not p.endswith("_spec.rb") or "/spec/" not in f"/{p}":
                    continue
                prefix, _, sub = f"/{p}".rpartition("/spec/")
                root = prefix.lstrip("/")
                subject_rel = sub[: -len("_spec.rb")] + ".rb"
                candidates = []
                for mid in ("", "lib/"):
                    joined = "/".join(s for s in (root, mid.rstrip("/"), subject_rel) if s)
                    candidates.append(joined)
                for cand in candidates:
                    if cand == p or cand not in self._parsed_files:
                        continue
                    if not self._graph.has_node(p) or not self._graph.has_node(cand):
                        continue
                    if self._graph.has_edge(p, cand):
                        break
                    self._graph.add_edge(
                        p,
                        cand,
                        edge_type="imports",
                        imported_names=[],
                        hint_source="spec_mirror",
                    )
                    added += 1
                    break
            log.info("spec_mirror_edges", language="ruby", added=added)
        except Exception as exc:
            log.warning("ruby_spec_mirrors_failed", error=str(exc))
        finally:
            if progress:
                done = getattr(progress, "on_phase_done", None)
                if callable(done):
                    done(phase)

    def _resolve_cpp_header_pairs(
        self, progress: Any | None = None, cpp_index: Any | None = None
    ) -> None:
        """Pair C/C++/Objective-C headers with their same-stem implementations.

        ``foo.c`` → ``foo.h`` exists via the #include, but nothing ever
        points ``foo.h`` → ``foo.c`` — so a consumer that includes the
        header can never reach the implementation and every ``.c`` whose
        only relationship is "implements its header" reads as orphaned.
        The pairing edge makes BFS transit headers into implementations.

        Same directory pairs always. Across directories (``include/x/foo.h``
        with ``src/foo.cc``) a pair needs a build target from *cpp_index*
        that owns both and no other file of that stem and kind.
        """
        header_exts = (".h", ".hpp", ".hxx", ".hh", ".h++")
        # An include fragment pairs as the implementation side: ``vector.inl``
        # holds what ``vector.h`` declares, which is the relationship this edge
        # exists to carry. The reachability pass groups fragments with headers
        # instead, because the question there is "who imports this", and a
        # fragment has no importer of its own either. Different questions.
        source_exts = (
            ".c",
            ".cc",
            ".cpp",
            ".cxx",
            ".c++",
            # Objective-C and Objective-C++. Both carry ``language ==
            # "objectivec"`` (``specs/objectivec.py`` claims ``.m`` and
            # ``.mm``; nothing maps ``.mm`` to cpp), so without them the
            # language gate below has nothing to admit for an ObjC repo.
            ".m",
            ".mm",
            *sorted(INCLUDE_FRAGMENT_EXTENSIONS),
        )

        cpp_files = [
            p
            for p, pf in self._parsed_files.items()
            if pf.file_info.language in ("c", "cpp", "objectivec")
        ]
        if not cpp_files:
            return

        phase = "graph.header_pairs"
        if progress:
            progress.on_phase_start(phase, None)
        try:
            from pathlib import PurePosixPath

            by_dir_stem: dict[tuple[str, str], dict[str, list[str]]] = {}
            for p in cpp_files:
                pp = PurePosixPath(p)
                suffix = pp.suffix.lower()
                if suffix in header_exts:
                    kind = "header"
                elif suffix in source_exts:
                    kind = "source"
                else:
                    continue
                key = (pp.parent.as_posix(), pp.stem.lower())
                by_dir_stem.setdefault(key, {}).setdefault(kind, []).append(p)

            pairs: set[tuple[str, str]] = set()
            for _key, kinds in by_dir_stem.items():
                pairs.update(
                    (h, s) for h in kinds.get("header", []) for s in kinds.get("source", [])
                )
            pairs |= _target_header_pairs(cpp_index, self._parsed_files, header_exts, source_exts)

            added = 0
            for h, s in sorted(pairs):
                for a, b in ((h, s), (s, h)):
                    if not self._graph.has_node(a) or not self._graph.has_node(b):
                        continue
                    if self._graph.has_edge(a, b):
                        continue
                    self._graph.add_edge(
                        a,
                        b,
                        edge_type="imports",
                        imported_names=[],
                        hint_source="header_source_pair",
                    )
                    added += 1
            log.info("header_pair_edges", added=added)
        except Exception as exc:
            log.warning("cpp_header_pairs_failed", error=str(exc))
        finally:
            if progress:
                done = getattr(progress, "on_phase_done", None)
                if callable(done):
                    done(phase)

    def _resolve_dotnet_partials(self, ctx: Any, progress: Any | None = None) -> None:
        """Link ``partial`` co-fragments of one type bidirectionally.

        Fragments of a partial class across files are literally one
        class — without these edges the secondary fragment files read as
        disconnected from their own type. VB.NET leans on this far harder
        than C#: every WinForms designer splits ``Form.vb`` from
        ``Form.Designer.vb`` as a ``Partial Class``.
        """
        from ..resolvers.dotnet import get_or_build_index

        has_dotnet = any(
            pf.file_info.language in _DOTNET_LANGUAGES
            for pf in self._parsed_files.values()
        )
        if not has_dotnet:
            return

        phase = "graph.partials"
        if progress:
            progress.on_phase_start(phase, None)
        try:
            index = get_or_build_index(ctx)
            added = 0
            # Present (even empty) once the index has said which types are
            # split, so health can tell "not split" from "not known". Published
            # only when complete: a map cut short by an error would read as
            # "not split" for the types it missed.
            self._graph.graph.pop("split_partial_types", None)  # a rebuild starts over
            split: dict[str, list[str]] | None = {} if index is not None else None
            if index is not None and index.partial_types:
                repo = index.repo_path
                for fqn, files in sorted(index.partial_types.items()):
                    rels = []
                    for f in files:
                        try:
                            rel = f.resolve().relative_to(repo).as_posix()
                        except (OSError, ValueError):
                            continue
                        if self._graph.has_node(rel):
                            rels.append(rel)
                    # ``Policy`1`` is the generic ``Policy<T>``; symbol ids and
                    # imported names spell it ``Policy``.
                    local_name = fqn.rsplit(".", 1)[-1].split("`", 1)[0]
                    fragments = tuple(sorted(rels))
                    for rel in rels:
                        # Two partial types sharing a bare name in one file
                        # (``Policy`` and ``Policy<T>``, or two namespaces) are
                        # told apart by nothing the call resolver sees, so
                        # neither lends that file its fragments.
                        key = (rel, local_name)
                        self._partial_fragments[key] = (
                            () if key in self._partial_fragments else fragments
                        )
                    # One edge per file pair holds one name, and a pair that
                    # already had an edge gets none, so the split names are
                    # kept on the graph as well (``build_split_partial_types``).
                    # A part outside the graph (``Form1.Designer.cs``, ``.g.cs``)
                    # still makes the type split.
                    if split is not None and len(files) >= 2:
                        for rel in rels:
                            names = split.setdefault(rel, [])  # a list: to_json dumps it
                            if local_name not in names:
                                names.append(local_name)
                    if len(rels) < 2:
                        continue
                    for a in rels:
                        for b in rels:
                            if a == b or self._graph.has_edge(a, b):
                                continue
                            self._graph.add_edge(
                                a,
                                b,
                                edge_type="imports",
                                imported_names=[local_name],
                                hint_source="partial_class",
                            )
                            added += 1
            if split is not None:
                self._graph.graph["split_partial_types"] = split
            log.info("partial_class_edges", added=added)
        except Exception as exc:
            log.warning("dotnet_partials_failed", error=str(exc))
        finally:
            if progress:
                done = getattr(progress, "on_phase_done", None)
                if callable(done):
                    done(phase)

    def _resolve_swift_same_module(
        self, ctx: Any, progress: Any | None = None, scope: frozenset[str] | None = None
    ) -> None:
        """Emit same-module ``imports`` edges for Swift files.

        Swift has no intra-module imports by design — every file in an
        SPM target sees every sibling's top-level declarations — so
        targets otherwise read as edge deserts. Conservative text-level
        scan against the per-target declared-type map.
        """
        from ..languages.swift_same_module import (
            collect_swift_source_texts,
            resolve_swift_same_module_refs,
        )
        from ..resolvers.swift_spm import get_or_build_swift_targets

        has_swift = any(
            pf.file_info.language == "swift" for pf in self._parsed_files.values()
        )
        if not has_swift:
            return

        phase = "graph.same_module"
        if progress:
            progress.on_phase_start(phase, None)
        try:
            swift_targets = get_or_build_swift_targets(ctx)
            texts = collect_swift_source_texts(self._parsed_files, self._source_map)
            added = resolve_swift_same_module_refs(
                self._graph, swift_targets, texts, set(scope) if scope is not None else None
            )
            log.info("same_module_edges", language="swift", added=added)
        except Exception as exc:
            log.warning("swift_same_module_failed", error=str(exc))
        finally:
            if progress:
                done = getattr(progress, "on_phase_done", None)
                if callable(done):
                    done(phase)

    def _resolve_php_same_namespace(
        self, progress: Any | None = None, scope: frozenset[str] | None = None
    ) -> None:
        """Emit same-namespace ``imports`` edges for PHP files.

        An unqualified class name resolves against the file's own namespace
        with no ``use``, so a subclass never imported its base class (the
        Laravel ``Controller`` every controller extends read as unreachable).
        """
        from ..languages.php_same_namespace import resolve_php_same_namespace_refs
        from ..languages.scope_scan import collect_source_texts

        if not any(pf.file_info.language == "php" for pf in self._parsed_files.values()):
            return

        phase = "graph.same_namespace_php"
        if progress:
            progress.on_phase_start(phase, None)
        try:
            texts = collect_source_texts(self._parsed_files, ("php",), self._source_map)
            added = resolve_php_same_namespace_refs(
                self._graph, self._parsed_files, texts, set(scope) if scope is not None else None
            )
            log.info("same_namespace_edges", language="php", added=added)
        except Exception as exc:
            log.warning("php_same_namespace_failed", error=str(exc))
        finally:
            if progress:
                done = getattr(progress, "on_phase_done", None)
                if callable(done):
                    done(phase)

    def _resolve_fsharp_compile_order(self, ctx: Any, progress: Any | None = None) -> None:
        """Emit fsproj compile-order ``imports`` hint edges for F# files.

        F# compiles project files in fsproj declaration order and a file
        may only reference earlier files — the order is a real dependency
        constraint. Adjacent pairs contribute ``later → earlier`` edges so
        projects whose files rarely ``open`` their own namespaces don't
        read as edge deserts.
        """
        from ..languages.fsharp_compile_order import add_fsharp_compile_order_edges

        has_fsharp = any(
            pf.file_info.language == "fsharp" for pf in self._parsed_files.values()
        )
        if not has_fsharp or ctx.repo_path is None:
            return

        phase = "graph.compile_order"
        if progress:
            progress.on_phase_start(phase, None)
        try:
            added = add_fsharp_compile_order_edges(
                self._graph, ctx.repo_path, prune_nested_git=ctx.prune_nested_git
            )
            log.info("compile_order_edges", language="fsharp", added=added)
        except Exception as exc:
            log.warning("fsharp_compile_order_failed", error=str(exc))
        finally:
            if progress:
                done = getattr(progress, "on_phase_done", None)
                if callable(done):
                    done(phase)

    def _resolve_go_interface_satisfaction(self, progress: Any | None = None) -> None:
        """Emit ``method_implements`` edges for Go structural interface
        satisfaction.

        Go has no nominal ``implements`` clause, so interfaces reached only
        through their concrete implementors look like unreferenced exports.
        This pass connects each concrete type to the interfaces its method
        set satisfies, landing a usage signal on the interface symbol. Runs
        after heritage so the interface / type symbols already exist as nodes.
        """
        from ..languages.go_interface_satisfaction import (
            resolve_go_interface_satisfaction,
        )

        has_go = any(
            pf.file_info.language == "go" for pf in self._parsed_files.values()
        )
        if not has_go:
            return

        phase = "graph.go_interfaces"
        if progress:
            progress.on_phase_start(phase, None)
        try:
            added = resolve_go_interface_satisfaction(
                self._graph, self._parsed_files, self._source_map
            )
            log.info("interface_satisfaction_edges", language="go", added=added)
        except Exception as exc:
            log.warning("go_interface_satisfaction_failed", error=str(exc))
        finally:
            if progress:
                done = getattr(progress, "on_phase_done", None)
                if callable(done):
                    done(phase)

    def _resolve_override_dispatch(self, progress: Any | None = None) -> None:
        """Emit ``dispatches_to`` edges from base methods to implementations.

        Runs last: it reads the heritage edges Phase 2 resolved and the
        ``has_method`` edges ``add_file`` laid down, and nothing else.
        """
        from ..dispatch_edges import resolve_override_dispatch

        phase = "graph.dispatch"
        if progress:
            progress.on_phase_start(phase, None)
        try:
            resolve_override_dispatch(self._graph)
        except Exception as exc:
            log.warning("override_dispatch_failed", error=str(exc))
        finally:
            if progress:
                done = getattr(progress, "on_phase_done", None)
                if callable(done):
                    done(phase)

    def _heritage_parents(self) -> dict[str, set[str]]:
        """``{type symbol id: parent type symbol ids}`` from the built graph.

        Symbol ids, not type names: a name-keyed map unions the parents of
        every same-named class in the repo and reaches ancestors that are not
        this class's.
        """
        parents: dict[str, set[str]] = defaultdict(set)
        for child, parent, data in self._graph.edges(data=True):
            if data.get("edge_type") not in ("extends", "implements"):
                continue
            if (
                self._graph.nodes[child].get("node_type") == "symbol"
                and self._graph.nodes[parent].get("node_type") == "symbol"
            ):
                parents[child].add(parent)
        return parents

    def _resolve_calls(
        self,
        import_targets: dict[str, set[str]],
        progress: Any | None = None,
        scope: frozenset[str] | None = None,
        registrations: bool = True,
        framework: bool = True,
        cpp_index: Any | None = None,
        rails_index: Any | None = None,
        jvm_index: Any | None = None,
        dotnet_index: Any | None = None,
    ) -> None:
        """Run three-tier call resolution and add CALLS edges to the graph.

        *registrations* also links registering decorators to what they
        decorate, over every file. *framework* keeps the call resolver for the
        framework edges also where no file is re-resolved. *cpp_index* is the
        C/C++ workspace index the build already made, so the call resolver does
        not make another; *rails_index* is the Zeitwerk index, *jvm_index* the
        Java and Kotlin package index and *dotnet_index* the .NET project
        index, on the same terms.
        """
        from ..call_resolver import CallResolver

        @cache
        def call_resolver() -> CallResolver:
            return CallResolver(
                self._parsed_files,
                import_targets,
                repo_path=str(self._repo_path) if self._repo_path else None,
                import_maps=self._shared_import_maps(),
                heritage_parents=self._heritage_parents(),
                partial_fragments=self._partial_fragments,
                csharp_project_usings=self._csharp_project_usings,
                dotnet_index=dotnet_index,
                cpp_index=cpp_index,
                rails_index=rails_index,
                jvm_index=jvm_index,
                source_map=self._source_map,
                patch=scope is not None,
            )

        sites = self._registration_sites() if registrations else None
        if scope is not None and not scope and not sites and self._seeded_pairings is not None:
            self._skip_call_resolution(scope, registrations)
            self._call_resolver = call_resolver if framework else None
            return

        self._call_resolver = call_resolver
        resolver = call_resolver()

        # Record which C/C++ declarations were paired with a definition. The
        # dead-code pass suppresses a declaration only when one was found: a
        # prototype whose body exists nowhere in the repo is real dead code,
        # and the header that declares it is the only place left to report it.
        for decl_id, def_id in resolver.declaration_definitions.items():
            if decl_id in self._graph:
                self._graph.nodes[decl_id]["defined_by"] = def_id

        total_resolved = 0
        total_referenced = 0
        # Edges whose line lists are this pass's own: a seeded edge shares its
        # lists with the snapshot the graph is compared with later.
        own_lines: set[tuple[str, str]] = set()

        files_with_calls = [(p, pf) for p, pf in self._scoped_items(scope) if pf.calls]
        # Package calls are kept beside the graph, never in it, so no metric moves.
        external_sites: dict[str, list[ExternalCallSite]] = {}
        self.external_call_sites, self.external_call_scope = external_sites, scope
        # Each file's references are resolved right after its calls, while the
        # resolver's per-file caches still hold that file; a second sweep found
        # them evicted and rescanned every file. Their edges are still added
        # after every call edge, in file order, so the graph is built the same.
        early_references: dict[str, tuple[list[ResolvedCall], list[Failure]]] = {}
        if progress:
            progress.on_phase_start("graph.calls", len(files_with_calls))
        asked = [(p, pf) for p, pf in self._scoped_items(scope) if pf.calls or pf.references]
        if scope is None:
            resolver.hold_engines_for(
                (path for path, _ in asked), later=(path for path, _ in sites or ())
            )
        for path, parsed in asked:
            if not parsed.calls:
                stamp_open_calls(self._graph, path, ())
                early_references[path] = self._reference_candidates(resolver, path, parsed)
                resolver.file_done(path)
                check_cancelled()
                continue
            external: list[ExternalCallSite] = []
            undecided = OpenCallLog()
            resolved = resolve_contained(
                self.resolve_failures,
                "calls",
                path,
                resolver.resolve_file,
                path,
                parsed.calls,
                external,
                undecided,
            )
            if resolved is None:
                # The file's package calls are missing, so the stored set is incomplete.
                resolver.external_call_failures += 1
            elif external:
                external_sites[path] = external
            if resolved is not None:
                stamp_open_calls(self._graph, path, undecided.rows())
            # While the resolver's per-file caches still hold this file.
            self._add_external_refs(resolver, (path,), external_sites)
            for rc in _from_use_source(self._graph, resolved or ()):
                if rc.caller_id not in self._graph or rc.callee_id not in self._graph:
                    continue
                if not self._graph.has_edge(rc.caller_id, rc.callee_id):
                    attrs = (
                        {
                            "edge_type": "calls",
                            "call_lines": [rc.line],
                            "supplied_props": rc.supplied_props,
                            **({"spawn_lines": [rc.line]} if rc.spawned else {}),
                        }
                        if rc.edge_type == "calls"
                        else {"edge_type": "references"}
                    )
                    self._graph.add_edge(
                        rc.caller_id,
                        rc.callee_id,
                        confidence=rc.confidence,
                        resolution_origin=rc.origin,
                        **attrs,
                    )
                    if rc.edge_type == "calls":
                        total_resolved += 1
                    else:
                        total_referenced += 1
                    continue
                existing = self._graph[rc.caller_id][rc.callee_id]
                if rc.edge_type != "calls":
                    # A pair reached by both an invocation and a non-invoking
                    # site keeps the call: it is the stronger claim, and the
                    # same rule ``_add_reference_edges`` applies.
                    continue
                if existing.get("edge_type") == "references":
                    existing["edge_type"] = "calls"
                    total_referenced -= 1
                    total_resolved += 1
                # Several call sites collapse onto one edge; the strongest
                # wins, and the origin has to follow the confidence it
                # explains.
                if (rc.caller_id, rc.callee_id) not in own_lines:
                    own_lines.add((rc.caller_id, rc.callee_id))
                    for name in ("call_lines", "spawn_lines"):
                        if name in existing:
                            existing[name] = list(existing[name])
                _keep_line(existing.setdefault("call_lines", []), rc.line)
                if rc.spawned:
                    _keep_line(existing.setdefault("spawn_lines", []), rc.line)
                if rc.confidence > existing.get("confidence", 0):
                    existing["confidence"] = rc.confidence
                    existing["resolution_origin"] = rc.origin
                ex_props = existing.get("supplied_props")
                if ex_props is None or rc.supplied_props is None:
                    existing["supplied_props"] = None
                else:
                    existing["supplied_props"] = frozenset(ex_props | rc.supplied_props)
            if parsed.references:
                early_references[path] = self._reference_candidates(resolver, path, parsed)
            resolver.file_done(path)
            check_cancelled()
            if progress:
                progress.on_item_done("graph.calls")

        called = {path for path, _ in files_with_calls}
        uncalled = [path for path, _ in self._scoped_items(scope) if path not in called]
        for path in uncalled:
            if path not in early_references:
                stamp_open_calls(self._graph, path, ())
        self._add_external_refs(resolver, uncalled, external_sites)
        # A check that raised leaves the record set short; stored, it is unstamped.
        self.external_calls_complete = resolver.external_call_failures == 0
        if not self.external_calls_complete:
            log.warning("external_call_sites_incomplete", failures=resolver.external_call_failures)
        if progress:
            _phase_done = getattr(progress, "on_phase_done", None)
            if _phase_done is not None:
                _phase_done("graph.calls")
        log.info(
            "Call edges resolved",
            total=total_resolved,
            non_invoking=total_referenced,
        )

        self._add_reference_edges(resolver, scope, early_references)
        # Taken when each file was done, its references included (``file_done``).
        for path, _ in self._scoped_items(scope):
            if (row := resolver.engine_reads(path)) is not None:
                self.engine_reads[path] = row
        if registrations:
            # A body-only patch cannot change registrar identities or
            # decorators, so it keeps the snapshot's registration edges.
            self._add_registration_edges(resolver, sites or [])

    def _add_external_refs(
        self,
        resolver: Any,
        paths: Iterable[str],
        external_sites: dict[str, list[ExternalCallSite]],
    ) -> None:
        """Add each file's imports and type names into packages, ahead of its
        calls, where its language binds them by type (Java, C#)."""
        for path in paths:
            refs = resolver.external_refs_of_file(path)
            if refs:
                external_sites[path] = refs + external_sites.get(path, [])

    def _skip_call_resolution(self, scope: frozenset[str], registrations: bool) -> None:
        """Finish the call pass of a patch that re-resolves no file, without a resolver.

        The resolver's index over every symbol is the pass's cost, and here it
        would answer no call site and no registration. Its one whole-repo
        output, the declaration pairing, reads only the parses and the import
        targets, which a patch that re-resolves and removes no file leaves as
        the snapshot's (the seed keeps no stamps when it drops files): so the
        snapshot's stamps are the ones it would make.
        """
        assert self._seeded_pairings is not None
        for decl_id, def_id in self._seeded_pairings.items():
            if decl_id in self._graph:
                self._graph.nodes[decl_id]["defined_by"] = def_id
        self.external_call_sites, self.external_call_scope = {}, scope
        self.external_calls_complete = True
        log.info("Call edges resolved", total=0, non_invoking=0, resolver="skipped")
        if registrations:
            log.info("Registration edges resolved", total=0)

    def _add_reference_edges(
        self,
        resolver: Any,
        scope: frozenset[str] | None = None,
        resolved_early: dict[str, tuple[list[ResolvedCall], list[Failure]]] | None = None,
    ) -> None:
        """Emit ``references`` edges for functions named but never called.

        Shares the ``CallResolver`` built for calls: resolving "which symbol
        does this name mean" is the same problem and the same three tiers, and
        building a second index over every parsed file would double that cost
        for nothing.

        **What may be named depends on how it was written, not on the
        language.** A receiver-less name produces an edge only to a free
        function or a class: a bare identifier cannot name a member in the languages that
        spell a reference that way, so a plain name resolving to a method is a
        collision rather than a reference, and C++ names its getters exactly
        like the locals that feed them. Measured on leveldb, admitting methods
        there turned ``value``, ``status``, ``level``, ``key`` and ``offset``
        into fifteen edges, every one of them wrong. TS/JS also let a bare name
        reach a module-level ``const``/``let`` (``_BINDING_REFERENCE_LANGUAGES``):
        their symbol tables hold only top-level bindings and the shadow scan
        drops a name a parameter or local binds, so a bare read of one is a use.

        A name that arrived with a receiver went through an operator only a
        callable accepts — ``Foo::bar``, ``pkg.Handler`` in argument position —
        so a method is the expected target and refusing one would discard the
        whole idiom.

        A ``calls`` edge already covering the same pair wins and is left alone:
        it is the stronger claim, and downgrading it here would lose the fact
        that the function is genuinely invoked.

        The confidence floor drops the resolver's last tier, which fires when a
        name happens to be globally unique. That is already a guess for a call;
        for a bare identifier it reached across the repo to bind common words
        like ``output`` to an unrelated file's function. A real dispatch table
        names something in its own file or in a header it includes, which the
        earlier tiers cover.

        *resolved_early* holds files the call pass already resolved
        (:meth:`_reference_candidates`); their failures are recorded here, in
        file order, as if resolved now.
        """
        total = 0
        early = resolved_early or {}
        for path, parsed in self._scoped_items(scope):
            if not parsed.references:
                continue
            found = early.pop(path, None)
            candidates, failures = found or self._reference_candidates(resolver, path, parsed)
            self.resolve_failures.extend(failures)
            for rc in _from_use_source(self._graph, candidates):
                total += self._add_reference_edge(rc.caller_id, rc.callee_id, rc)
        log.info("Reference edges resolved", total=total)

    def _reference_candidates(
        self, resolver: Any, path: str, parsed: ParsedFile
    ) -> tuple[list[ResolvedCall], list[Failure]]:
        """One file's reference sites that may become edges, and the failures resolving them.

        Every filter here reads only node attributes, which no edge pass
        changes; whether the pair already has an edge is asked when adding.
        """
        bare = [r for r in parsed.references if not r.receiver_name]
        qualified = [r for r in parsed.references if r.receiver_name]
        bare_kinds = (
            _BINDING_REFERENCE_KINDS
            if parsed.file_info.language in _BINDING_REFERENCE_LANGUAGES
            else _QUALIFIED_REFERENCE_KINDS
            if parsed.file_info.language in _BARE_METHOD_LANGUAGES
            else _BARE_REFERENCE_KINDS
        )
        batches = (
            (bare, bare_kinds),
            (qualified, _QUALIFIED_REFERENCE_KINDS),
        )
        failures: list[Failure] = []
        candidates = []
        # Where a bare name is a method, a function is handed over as often as it is called.
        undecided = OpenCallLog() if bare_kinds is _QUALIFIED_REFERENCE_KINDS else None
        resolved_batches = self._resolve_reference_batches(
            resolver, path, batches, failures, undecided
        )
        if undecided is not None:
            add_open_references(self._graph, path, undecided.rows())
        for resolved, allowed_kinds in resolved_batches:
            for rc in resolved:
                if rc.confidence < _MIN_REFERENCE_CONFIDENCE:
                    continue
                if rc.caller_id not in self._graph or rc.callee_id not in self._graph:
                    continue
                if self._graph.nodes[rc.callee_id].get("kind") not in allowed_kinds:
                    continue
                candidates.append(rc)
        return candidates, failures

    def _resolve_reference_batches(
        self,
        resolver: Any,
        path: str,
        batches: Iterable[tuple[list[CallSite], frozenset[str]]],
        failures: list[Failure],
        undecided: OpenCallLog | None = None,
    ) -> list[tuple[list[Any], frozenset[str]]]:
        """Every batch resolved, or none: a raise in one adds none of the file's edges."""
        out = []
        for sites, allowed_kinds in batches:
            if not sites:
                continue
            resolved = resolve_contained(
                failures, "references", path, resolver.resolve_file, path, sites, None, undecided
            )
            if resolved is None:
                return []
            out.append((resolved, allowed_kinds))
        return out

    def _add_reference_edge(
        self, source: str, target: str, rc: Any, hint_source: str | None = None
    ) -> int:
        """Add a ``references`` edge between two graph nodes unless the pair has one."""
        if source not in self._graph or target not in self._graph:
            return 0
        if self._graph.has_edge(source, target):
            return 0
        self._graph.add_edge(
            source,
            target,
            edge_type="references",
            confidence=rc.confidence,
            resolution_origin=rc.origin,
            **({"hint_source": hint_source} if hint_source else {}),
        )
        return 1

    def _registrar_ids(self) -> set[str]:
        return {
            make_symbol_id(path, name)
            for path, parsed in self._parsed_files.items()
            for name in parsed.registrars
        }

    def _registration_sites(self) -> list[tuple[str, list[CallSite]]]:
        """``(file, decorator sites)`` that may name a registrar, empty when none can."""
        registrar_ids = self._registrar_ids()
        if not registrar_ids:
            return []
        names = {node_id.rsplit("::", 1)[1] for node_id in registrar_ids}
        found = []
        for path, parsed in self._parsed_files.items():
            sites = _decorator_sites(parsed, names)
            if sites:
                found.append((path, sites))
        return found

    def _add_registration_edges(
        self, resolver: Any, sites: list[tuple[str, list[CallSite]]]
    ) -> None:
        """Link each registering decorator to the functions it decorates.

        The decorated function is reached through the registry, never by name.
        A mention, not a call: running the decorator does not run the function.
        *sites* are :meth:`_registration_sites`.
        """
        registrar_ids = self._registrar_ids() if sites else set()
        total = 0
        for path, file_sites in sites:
            resolved = resolve_contained(
                self.resolve_failures, "registrations", path, resolver.resolve_file, path, file_sites
            )
            for rc in resolved or ():
                if rc.confidence < _MIN_REFERENCE_CONFIDENCE or rc.callee_id not in registrar_ids:
                    continue
                total += self._add_reference_edge(
                    rc.callee_id, rc.caller_id, rc, hint_source=REGISTRATION_HINT
                )
        log.info("Registration edges resolved", total=total)


    def _add_job_edges(self, scope: frozenset[str] | None, everything: bool) -> None:
        """Link each function to the Celery tasks it starts (``starts_job``) and
        to those it only builds a signature of (``references``).

        Read from the imports, not by the call resolver: a typed ``x.delay``
        belongs to the package. A pair has one edge: a direct call keeps
        ``calls``, and a start replaces a mention.
        """
        users = [
            (path, parsed)
            for path, parsed in self._scoped_items(None if everything else scope)
            if parsed.task_uses
        ]
        tasks = CeleryTasks(self._parsed_files, self._shared_import_maps()) if users else None
        started = named = 0
        for path, parsed in users:
            uses = resolve_contained(
                self.resolve_failures, "celery_jobs", path, _task_uses, tasks, path, parsed
            )
            for call, rc in uses or ():
                source = use_source(self._graph, rc.caller_id, rc.callee_id)
                rc = replace(rc, caller_id=source)
                if starts_a_task(call):
                    started += self._add_start_edge(rc)
                else:
                    named += self._add_reference_edge(
                        rc.caller_id, rc.callee_id, rc, hint_source=CELERY_HINT
                    )
        log.info("Celery job edges resolved", started=started, named=named)

    def _add_start_edge(self, rc: ResolvedCall) -> int:
        if rc.caller_id not in self._graph or rc.callee_id not in self._graph:
            return 0
        held = self._graph.get_edge_data(rc.caller_id, rc.callee_id)
        if held is not None and held["edge_type"] == "starts_job":
            held["call_lines"] = sorted({*held["call_lines"], rc.line})
            return 0
        if held is not None:
            # A registration is the target's own edge: a body-only patch does not redraw it.
            if held["edge_type"] != "references" or held.get("hint_source") == REGISTRATION_HINT:
                return 0
            self._graph.remove_edge(rc.caller_id, rc.callee_id)
        self._graph.add_edge(
            rc.caller_id,
            rc.callee_id,
            edge_type="starts_job",
            confidence=rc.confidence,
            resolution_origin=rc.origin,
            hint_source=CELERY_HINT,
            call_lines=[rc.line],
        )
        return 1


def _task_uses(
    tasks: CeleryTasks, path: str, parsed: ParsedFile
) -> list[tuple[CallSite, ResolvedCall]]:
    """Each use of a task in *parsed*, by the function or the module that holds it."""
    found = []
    for call in parsed.task_uses:
        if (rc := tasks.used(path, call)) is not None:
            found.append((call, replace(rc, caller_id=rc.caller_id or module_symbol_id(path))))
    return found


def use_source(graph: Any, caller: str, callee: str) -> str:
    """The node an edge for *caller* using *callee* starts at: *caller*, or the module
    symbol of its file where the pair already holds a containment edge.

    The graph has one edge per pair, so a class body that calls a method of its own
    class (a field initialiser) would lose the call to ``has_method``. Class bodies run
    outside every function, which is what the module symbol stands for.
    """
    held = graph.get_edge_data(caller, callee)
    if held is None or held.get("edge_type") not in CONTAINMENT_EDGE_TYPES:
        return caller
    module = module_symbol_id(file_of_symbol(caller))
    return module if module in graph else caller


def _from_use_source(graph: Any, uses: Iterable[ResolvedCall]) -> Iterator[ResolvedCall]:
    """Each use with its :func:`use_source` as the caller."""
    for use in uses:
        source = use_source(graph, use.caller_id, use.callee_id)
        yield use if source == use.caller_id else replace(use, caller_id=source)


def _decorator_sites(parsed: ParsedFile, registrar_names: set[str]) -> list[CallSite]:
    """One site per Python decorator that may name a registrar, called from the decorated symbol.

    A name imported under an alias (``import rule as r``) is matched by its alias;
    the resolver then binds it back through the same import.
    """
    if parsed.file_info.language != "python":
        return []
    names = registrar_names | {
        b.local_name
        for imp in parsed.imports
        for b in imp.bindings
        if b.exported_name in registrar_names
    }
    sites: list[CallSite] = []
    for sym in parsed.symbols:
        for text in sym.decorators:
            receiver, _, name = decorator_base(text).rpartition(".")
            if name in names:
                sites.append(
                    CallSite(
                        target_name=name,
                        receiver_name=receiver or None,
                        caller_symbol_id=sym.id,
                        line=sym.start_line,
                        argument_count=None,
                        start_byte=UNPLACED,
                        edge_type="references",
                    )
                )
    return sites


def _project_usings_by_file(index: Any, paths: Iterable[str]) -> dict[str, frozenset[str]]:
    """``{C# file: what its project's global usings bring in}``, one set per project."""
    per_project: dict[Any, frozenset[str]] = {}
    out: dict[str, frozenset[str]] = {}
    for path in paths:
        csproj = index.file_to_project.get((index.repo_path / path).resolve())
        if csproj is None:
            continue
        if csproj not in per_project:
            per_project[csproj] = frozenset(index.globals_for_project(csproj))
        out[path] = per_project[csproj]
    return out


def _target_header_pairs(
    cpp_index: Any | None,
    parsed_files: dict[str, ParsedFile],
    header_exts: tuple[str, ...],
    source_exts: tuple[str, ...],
) -> set[tuple[str, str]]:
    """``(header, source)`` pairs one build target owns, unambiguous by stem."""
    from pathlib import PurePosixPath

    pairs: set[tuple[str, str]] = set()
    for target in getattr(cpp_index, "targets", {}).values():
        by_stem: dict[str, tuple[list[str], list[str]]] = {}
        for path in (*target.public_headers, *target.private_headers, *target.sources):
            if path not in parsed_files:
                continue
            pp = PurePosixPath(path)
            suffix = pp.suffix.lower()
            headers, sources = by_stem.setdefault(pp.stem.lower(), ([], []))
            if suffix in header_exts:
                headers.append(path)
            elif suffix in source_exts:
                sources.append(path)
        for headers, sources in by_stem.values():
            if len(set(headers)) == 1 and len(set(sources)) == 1:
                pairs.add((headers[0], sources[0]))
    return pairs

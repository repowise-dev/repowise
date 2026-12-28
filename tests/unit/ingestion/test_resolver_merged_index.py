"""Unit tests for Tier-2b merged-import-symbol resolution and the
trait-dispatch global method index (perf refactor: O(imports) scan → O(1)
lookup with deterministic precedence).

Destination: tests/unit/ingestion/test_resolver_merged_index.py
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

from repowise.core.ingestion.call_resolver import CallResolver
from repowise.core.ingestion.heritage_resolver import HeritageResolver
from repowise.core.ingestion.models import FileInfo, ParsedFile
from repowise.core.ingestion.parser import parse_file


def _file_info(rel: str, abs_: Path, lang: str) -> FileInfo:
    return FileInfo(
        path=rel,
        abs_path=str(abs_),
        language=lang,  # type: ignore[arg-type]
        size_bytes=abs_.stat().st_size,
        git_hash="",
        last_modified=datetime.now(),
        is_test=False,
        is_config=False,
        is_api_contract=False,
        is_entry_point=False,
    )


def _parse_all(tmp_path: Path, files: dict[str, tuple[str, str]]) -> dict[str, ParsedFile]:
    out: dict[str, ParsedFile] = {}
    for rel, (lang, content) in files.items():
        abs_ = tmp_path / rel
        abs_.parent.mkdir(parents=True, exist_ok=True)
        abs_.write_text(content)
        fi = _file_info(rel, abs_, lang)
        out[rel] = parse_file(fi, content.encode("utf-8"))
    return out


def _resolve(parsed, tmp_path, import_targets):
    resolver = CallResolver(parsed, import_targets, repo_path=str(tmp_path))
    edges = []
    for path, pf in parsed.items():
        for rc in resolver.resolve_file(path, pf.calls):
            edges.append((rc.caller_id, rc.callee_id, rc.confidence))
    return edges


def _vue(script: str) -> str:
    """A component of only a script: its calls are resolved by the shared tiers."""
    return f"<script>\n{script}</script>\n"


class TestTier2bFreeCall:
    """Tier-2b: name not import-bound, but defined in an imported file."""

    def test_resolves_via_import_targets(self, tmp_path: Path) -> None:
        # caller.vue has no parseable import binding for `helper` (the
        # import_targets edge is supplied directly, mimicking a resolved
        # wildcard/module import), so Tier-2a misses and Tier-2b must hit.
        files = {
            "lib.vue": ("vue", _vue("export function helper() { return 1; }\n")),
            "caller.vue": ("vue", _vue("function run() { return helper(); }\n")),
        }
        parsed = _parse_all(tmp_path, files)
        edges = _resolve(parsed, tmp_path, {"caller.vue": {"lib.vue"}, "lib.vue": set()})
        assert ("caller.vue::run", "lib.vue::helper", 0.85) in edges, edges

    def test_external_imports_skipped(self, tmp_path: Path) -> None:
        files = {
            "caller.py": ("python", "def run():\n    return helper()\n"),
        }
        parsed = _parse_all(tmp_path, files)
        edges = _resolve(parsed, tmp_path, {"caller.py": {"external:numpy"}})
        assert edges == [], edges

    def test_shadowed_name_resolves_deterministically(self, tmp_path: Path) -> None:
        """Two imported files export the same name → sorted-path-first wins.

        (Pre-refactor this iterated a set → hash-randomized winner; the
        merged index pins the winner to the lexicographically first path.)
        """
        files = {
            "a_lib.vue": ("vue", _vue("export function helper() { return 'a'; }\n")),
            "z_lib.vue": ("vue", _vue("export function helper() { return 'z'; }\n")),
            "caller.vue": ("vue", _vue("function run() { return helper(); }\n")),
        }
        parsed = _parse_all(tmp_path, files)
        edges = _resolve(
            parsed,
            tmp_path,
            {"caller.vue": {"z_lib.vue", "a_lib.vue"}, "a_lib.vue": set(), "z_lib.vue": set()},
        )
        tier2b = [e for e in edges if e[2] == 0.85]
        assert tier2b == [("caller.vue::run", "a_lib.vue::helper", 0.85)], edges


class TestTier2bMemberCall:
    def test_class_method_in_imported_file(self, tmp_path: Path) -> None:
        files = {
            "models.vue": ("vue", _vue("class User { static save() { return 1; } }\n")),
            "caller.vue": ("vue", _vue("function run() { return User.save(); }\n")),
        }
        parsed = _parse_all(tmp_path, files)
        edges = _resolve(parsed, tmp_path, {"caller.vue": {"models.vue"}, "models.vue": set()})
        assert ("caller.vue::run", "models.vue::User::save", 0.88) in edges, edges

    def test_shadowed_method_pair_deterministic(self, tmp_path: Path) -> None:
        files = {
            "a_mod.vue": ("vue", _vue("class User { static save() { return 1; } }\n")),
            "z_mod.vue": ("vue", _vue("class User { static save() { return 2; } }\n")),
            "caller.vue": ("vue", _vue("function run() { return User.save(); }\n")),
        }
        parsed = _parse_all(tmp_path, files)
        edges = _resolve(
            parsed,
            tmp_path,
            {"caller.vue": {"z_mod.vue", "a_mod.vue"}, "a_mod.vue": set(), "z_mod.vue": set()},
        )
        hits = [e for e in edges if e[2] == 0.88]
        assert hits == [("caller.vue::run", "a_mod.vue::User::save", 0.88)], edges


class TestTraitDispatchGlobalIndex:
    """Strategy 2b: (class, method) found in a NON-imported file → 0.75 edge."""

    def test_resolves_without_import_edge(self, tmp_path: Path) -> None:
        files = {
            "impls.vue": ("vue", _vue("class Walker { static visit() { return 1; } }\n")),
            "caller.vue": ("vue", _vue("function run() { return Walker.visit(); }\n")),
        }
        parsed = _parse_all(tmp_path, files)
        # no import_targets edge at all — forces the global fallback
        edges = _resolve(parsed, tmp_path, {p: set() for p in parsed})
        assert ("caller.vue::run", "impls.vue::Walker::visit", 0.75) in edges, edges

    def test_same_file_occurrence_skipped(self, tmp_path: Path) -> None:
        """The global fallback must skip the caller's own file (the same-file
        case is Tier-1/Strategy-2 territory and was already missed there)."""
        files = {
            # `visit` is nested under a DIFFERENT class in caller.py, so the
            # same-file (receiver, method) lookup misses; the global index
            # must not return caller.vue's own entry for another class either.
            "caller.vue": ("vue", _vue("class Other { helper() { return 1; } }\nfunction run() { return Walker.visit(); }\n")),
            "impls.vue": ("vue", _vue("class Walker { static visit() { return 1; } }\n")),
        }
        parsed = _parse_all(tmp_path, files)
        edges = _resolve(parsed, tmp_path, {p: set() for p in parsed})
        assert ("caller.vue::run", "impls.vue::Walker::visit", 0.75) in edges, edges


class TestHeritageTier2b:
    def test_parent_in_imported_file(self, tmp_path: Path) -> None:
        files = {
            "base.py": ("python", "class Base:\n    pass\n"),
            "child.py": ("python", "class Child(Base):\n    pass\n"),
        }
        parsed = _parse_all(tmp_path, files)
        resolver = HeritageResolver(parsed, {"child.py": {"base.py"}, "base.py": set()})
        results = []
        for path, pf in parsed.items():
            results.extend(resolver.resolve_file(path, pf.heritage))
        hits = [(r.child_id, r.parent_id, r.confidence) for r in results]
        # Tier 3 (global unique) would also find Base at 0.50 — assert the
        # 2b path wins with its higher confidence.
        assert ("child.py::Child", "base.py::Base", 0.85) in hits, hits

    def test_shadowed_parent_deterministic(self, tmp_path: Path) -> None:
        files = {
            "a_base.py": ("python", "class Base:\n    pass\n"),
            "z_base.py": ("python", "class Base:\n    pass\n"),
            "child.py": ("python", "class Child(Base):\n    pass\n"),
        }
        parsed = _parse_all(tmp_path, files)
        resolver = HeritageResolver(
            parsed,
            {"child.py": {"z_base.py", "a_base.py"}, "a_base.py": set(), "z_base.py": set()},
        )
        results = []
        for path, pf in parsed.items():
            results.extend(resolver.resolve_file(path, pf.heritage))
        hits = [(r.child_id, r.parent_id, r.confidence) for r in results if r.confidence == 0.85]
        assert hits == [("child.py::Child", "a_base.py::Base", 0.85)], hits


class TestHeritageChildAnchor:
    """The edge's source must name a symbol the file actually declares."""

    def test_child_inside_a_mod_keeps_its_module_segment(self, tmp_path: Path) -> None:
        files = {
            "lib.rs": (
                "rust",
                "pub trait Greet {}\n"
                "pub mod inner {\n"
                "    pub struct Speaker;\n"
                "    impl super::Greet for Speaker {}\n"
                "}\n",
            ),
        }
        parsed = _parse_all(tmp_path, files)
        resolver = HeritageResolver(parsed, {"lib.rs": set()})
        results = []
        for path, pf in parsed.items():
            results.extend(resolver.resolve_file(path, pf.heritage))
        child_ids = [r.child_id for r in results]
        declared = {s.id for pf in parsed.values() for s in pf.symbols}
        assert "lib.rs::inner::Speaker" in child_ids, child_ids
        # And the anchor is a node that exists, which is the point.
        assert all(c in declared for c in child_ids), (child_ids, sorted(declared))

    def test_ambiguous_name_keeps_the_composed_id(self, tmp_path: Path) -> None:
        # Two `Speaker` types in different mods. The name-keyed table answers
        # with whichever came last, so neither is trustworthy: an anchor that
        # dangles beats one that points confidently at the wrong type.
        files = {
            "lib.rs": (
                "rust",
                "pub trait Greet {}\n"
                "pub mod a {\n"
                "    pub struct Speaker;\n"
                "    impl super::Greet for Speaker {}\n"
                "}\n"
                "pub mod b {\n"
                "    pub struct Speaker;\n"
                "}\n",
            ),
        }
        parsed = _parse_all(tmp_path, files)
        resolver = HeritageResolver(parsed, {"lib.rs": set()})
        results = []
        for path, pf in parsed.items():
            results.extend(resolver.resolve_file(path, pf.heritage))
        child_ids = [r.child_id for r in results]
        assert "lib.rs::b::Speaker" not in child_ids, child_ids
        assert "lib.rs::Speaker" in child_ids, child_ids

    def test_composed_id_that_already_exists_is_kept(self, tmp_path: Path) -> None:
        # `Speaker` is declared at file scope, so the composed id is already
        # right. A same-named type inside a `mod` must not steal the anchor.
        files = {
            "lib.rs": (
                "rust",
                "pub trait Greet {}\n"
                "pub struct Speaker;\n"
                "impl Greet for Speaker {}\n"
                "pub mod tests {\n"
                "    pub struct Speaker;\n"
                "}\n",
            ),
        }
        parsed = _parse_all(tmp_path, files)
        resolver = HeritageResolver(parsed, {"lib.rs": set()})
        results = []
        for path, pf in parsed.items():
            results.extend(resolver.resolve_file(path, pf.heritage))
        child_ids = [r.child_id for r in results]
        assert "lib.rs::Speaker" in child_ids, child_ids
        assert "lib.rs::tests::Speaker" not in child_ids, child_ids

    def test_a_function_of_the_same_name_does_not_capture_the_anchor(
        self, tmp_path: Path
    ) -> None:
        # The composed id names a top-level FUNCTION here, not a type. The
        # nested struct is the real child, so the function must not hold the
        # anchor just by existing.
        files = {
            "lib.rs": (
                "rust",
                "pub trait Greet {}\n"
                "pub fn Speaker() {}\n"
                "pub mod inner {\n"
                "    pub struct Speaker;\n"
                "    impl super::Greet for Speaker {}\n"
                "}\n",
            ),
        }
        parsed = _parse_all(tmp_path, files)
        resolver = HeritageResolver(parsed, {"lib.rs": set()})
        results = []
        for path, pf in parsed.items():
            results.extend(resolver.resolve_file(path, pf.heritage))
        child_ids = [r.child_id for r in results]
        assert "lib.rs::inner::Speaker" in child_ids, child_ids

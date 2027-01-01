"""Central language registry — single source of truth.

Every language-specific constant previously scattered across models.py,
parser.py, language_data.py, traverser.py, page_generator.py, cli/ui.py,
git_indexer.py, and others is consolidated here.

This module is a **leaf dependency** — it imports nothing from the
ingestion pipeline (no parser, graph, traverser, etc.) to avoid circular
imports.

Frontend language colours are maintained in parallel in
``packages/web/src/lib/utils/confidence.ts`` and
``packages/web/src/components/``.  A Phase 2 build task will generate
the TypeScript file from this registry.
"""

from __future__ import annotations

import fnmatch
import os
import re
from collections.abc import Iterable

from .spec import LanguageSpec
from .specs import ALL_SPECS as _SPECS

# Entry-point filename stems that are conventional across languages rather
# than owned by any one of them ("bootstrap.php", "cli.py", "server.go",
# "main.rs", "app.py", "index.js" …). Language-unique stems
# (manage/wsgi/asgi/__main__ → python, mod → rust) live on their specs.
_GENERIC_ENTRY_STEMS: frozenset[str] = frozenset(
    {"main", "index", "app", "server", "cli", "bootstrap"}
)

# Stems that are entry-point evidence on their own, for any language. The
# traverser flags on this *unioned* with the tour-bonus stems above (see
# ``traverser._ENTRY_POINT_STEMS``): the two were hand-kept and disagreed both
# ways, so this one keeps run/start, which the tour set lacks, and inherits
# cli/bootstrap, which it lacked. Per-language flag stems (wsgi/asgi →
# python) live on the specs.
#
# ``entry`` is no generic stem: it is a bundler convention, so the JS and TS
# specs carry it (see their ``entry_flag_stems``). Elsewhere ``entry.rs`` and
# ``Entry.java`` name a type (tokio's timer entry, aeron's annotation entry).
_GENERIC_ENTRY_FLAG_STEMS: frozenset[str] = frozenset(
    {"main", "index", "app", "run", "server", "start"}
)

def _basename(path: str) -> str:
    return path.replace("\\", "/").rsplit("/", 1)[-1]


def _build_config_languages(specs: tuple[LanguageSpec, ...]) -> dict[str, frozenset[str]]:
    """Map each build-config file name to the tags of every spec that lists it."""
    names = {fn for spec in specs for fn in spec.build_config_manifests}
    return {
        fn: frozenset(spec.tag for spec in specs if fn in spec.build_config_manifests)
        for fn in names
    }


# =========================================================================
# LanguageRegistry
# =========================================================================


class LanguageRegistry:
    """Central registry.  All language-specific lookups go through here.

    Instantiated once at module level as ``REGISTRY``.  The registry is
    immutable after construction — all data comes from ``_SPECS``.
    """

    __slots__ = (
        "_build_config_langs",
        "_ext_map",
        "_filename_map",
        "_manifest_glob",
        "_manifest_names",
        "_package_manifest_names",
        "_specs",
    )

    def __init__(self, specs: tuple[LanguageSpec, ...] = _SPECS) -> None:
        self._specs: dict[str, LanguageSpec] = {s.tag: s for s in specs}

        # Build extension → tag map (first spec wins if extensions overlap)
        self._ext_map: dict[str, str] = {}
        for spec in specs:
            for ext in spec.extensions:
                if ext not in self._ext_map:
                    self._ext_map[ext] = spec.tag

        # Build special filename → tag map
        self._filename_map: dict[str, str] = {}
        for spec in specs:
            for fn in spec.special_filenames:
                if fn not in self._filename_map:
                    self._filename_map[fn] = spec.tag

        self._manifest_names: frozenset[str] = frozenset(
            f for s in specs for f in s.manifest_files
        )
        self._package_manifest_names: frozenset[str] = frozenset(
            f for s in specs for f in s.manifest_files if f not in s.build_config_manifests
        )
        self._build_config_langs = _build_config_languages(specs)
        globs = sorted({g for s in specs for g in s.manifest_globs})
        self._manifest_glob: re.Pattern[str] | None = (
            re.compile("|".join(map(fnmatch.translate, globs)), re.IGNORECASE) if globs else None
        )

    # -- Single-spec lookups ---------------------------------------------

    def get(self, tag: str) -> LanguageSpec | None:
        """Return the spec for a language tag, or None."""
        return self._specs.get(tag)

    def display_name(self, tag: str) -> str:
        """How a reader sees a language: ``csharp`` reads ``C#``. An unregistered tag stays as it is."""
        spec = self._specs.get(tag)
        return spec.display_name if spec is not None else tag

    def from_extension(self, ext: str) -> str:
        """Return the language tag for a file extension, or ``'unknown'``."""
        return self._ext_map.get(ext, "unknown")

    def import_unit(self, path: str) -> str:
        """What an import of *path* names instead of the file, or ``""``."""
        spec = self.get(self.from_extension(os.path.splitext(path)[1].lower()))
        return spec.import_unit if spec is not None else ""

    def from_filename(self, name: str) -> str | None:
        """Return the language tag for a special filename, or None."""
        return self._filename_map.get(name)

    # -- Aggregated lookups ----------------------------------------------

    def all_extensions(self) -> dict[str, str]:
        """Return ``{ext: tag}`` for all registered extensions."""
        return dict(self._ext_map)

    def all_name_suffixes(self) -> dict[str, str]:
        """Return ``{lowercase name ending: tag}`` for multi-dot endings."""
        return {sfx: s.tag for s in self._specs.values() for sfx in s.name_suffixes}

    def all_special_filenames(self) -> dict[str, str]:
        """Return ``{filename: tag}`` for all special filenames."""
        return dict(self._filename_map)

    def all_code_extensions(self) -> frozenset[str]:
        """Return extensions for all ``is_code=True`` languages."""
        return frozenset(
            ext for spec in self._specs.values() if spec.is_code for ext in spec.extensions
        )

    def non_infra_code_extensions(self) -> frozenset[str]:
        """Extensions of code languages that are not infra (typing guard).

        Shell/terraform are code *and* infra — their files may still be
        promoted to infra/CI presentation types by name and path; genuine
        source extensions (.py … .dart .hs .clj) never are.
        """
        return frozenset(
            ext
            for spec in self._specs.values()
            if spec.is_code and not spec.is_infra
            for ext in spec.extensions
        )

    def code_languages(self) -> frozenset[str]:
        """Return tags for code languages (not config/markup/data)."""
        return frozenset(s.tag for s in self._specs.values() if s.is_code and not s.is_passthrough)

    def config_languages(self) -> frozenset[str]:
        """Return tags for non-code languages (config/markup/data)."""
        return frozenset(s.tag for s in self._specs.values() if not s.is_code)

    def passthrough_languages(self) -> frozenset[str]:
        """Return tags for languages with no AST parser."""
        return frozenset(s.tag for s in self._specs.values() if s.is_passthrough)

    def dead_code_exempt_languages(self) -> frozenset[str]:
        """Languages whose external runtime makes static reachability unsound."""
        return frozenset(s.tag for s in self._specs.values() if s.dead_code_exempt)

    def unparseable_data_languages(self) -> frozenset[str]:
        """Config/markup/data plus infra passthrough tags, without ``openapi``
        and ``unknown``.

        The question is "we cannot extract structure from it, and there is none
        to extract". That is narrower than :meth:`passthrough_languages`, which
        also catches real code languages still awaiting a grammar (clojure,
        elixir, haskell). For those, zero symbols is a gap in us rather than a
        property of the file, so they must stay eligible for the analyses this
        set exempts.

        ``openapi`` is excluded because ``special_handlers`` extracts from it
        without a tree-sitter grammar. ``unknown`` is excluded because it is not
        a data format at all: it is the registry's "no idea what this is"
        fallback, carrying ``is_passthrough=True`` only because there is no
        grammar to point at. Callers that do want it say so, via
        :meth:`unparseable_or_unknown_languages`.

        Three call sites inlined this comprehension before it landed here (the
        parser's passthrough skip, the traverser's generated-marker skip, and
        dead code's non-code exemption) and they had already drifted on whether
        ``unknown`` belonged. Same reasoning as ``core.test_paths``: one
        spelling, so they cannot disagree.
        """
        return frozenset(
            s.tag
            for s in self._specs.values()
            if s.is_passthrough
            and (not s.is_code or s.is_infra)
            and s.tag not in ("openapi", "unknown")
        )

    def unparseable_or_unknown_languages(self) -> frozenset[str]:
        """:meth:`unparseable_data_languages` plus ``unknown``.

        For callers that must not act on a file whose language was never
        identified. Dead code is the one today: there, "unknown" means "no
        evidence of reachability either way", so flagging it would be a guess.
        """
        return self.unparseable_data_languages() | {"unknown"}

    def infra_languages(self) -> frozenset[str]:
        """Return tags for infrastructure languages."""
        return frozenset(s.tag for s in self._specs.values() if s.is_infra)

    def entry_point_names(self) -> frozenset[str]:
        """Return the union of all entry-point filename patterns."""
        return frozenset(p for s in self._specs.values() for p in s.entry_point_patterns)

    # -- Manifest names, by role -------------------------------------------
    #
    # The only place that knows manifest file names. A *package manifest*
    # marks its directory as the root of a distributable unit; *build config*
    # configures a build without marking one; a *lockfile* pins resolved
    # versions. Callers that need extra non-manifest names (Dockerfile, runner
    # configs) compose them onto these sets rather than restating the names.
    #
    # Matching rules: exact names compare as the tool spells them (``Gemfile``,
    # ``Cargo.toml``); globs (``*.csproj``) ignore case, as MSBuild does.

    def manifest_filenames(self) -> frozenset[str]:
        """Every exact manifest name: package manifests and build config."""
        return self._manifest_names

    def package_manifest_filenames(self) -> frozenset[str]:
        """Filenames that mark their directory as the root of a package.

        The single source of truth for "is this directory a package". Both
        monorepo detection (:mod:`..traverser`) and health's ``module``
        attribution read this, so registering a language grants a repo in that
        language monorepo bucketing with no second edit.

        This is :meth:`manifest_filenames` minus each spec's
        ``build_config_manifests`` — the whole union is not usable directly
        because it also carries build configuration (``vite.config.js``, the
        .NET ``Directory.Build.*`` family, ``CMakeLists.txt``) that appears in
        directories which are not packages, and a false root fragments the
        module rollup.
        """
        return self._package_manifest_names

    def package_manifest_globs(self) -> frozenset[str]:
        """Glob patterns that mark their directory as a package root (``*.csproj``)."""
        return frozenset(g for s in self._specs.values() for g in s.manifest_globs)

    def matches_package_manifest_glob(self, name: str) -> bool:
        """Whether file *name* matches a package-manifest glob, ignoring case."""
        return self._manifest_glob is not None and self._manifest_glob.match(name) is not None

    def is_package_manifest(self, path: str) -> bool:
        """Whether *path*'s file name marks its directory as a package root."""
        name = _basename(path)
        return name in self._package_manifest_names or self.matches_package_manifest_glob(name)

    def package_manifest_languages(self, path: str) -> frozenset[str]:
        """The tags of the languages packaged by *path*'s kind of manifest, empty when none.

        ``package.json`` gives JavaScript, TypeScript, Vue, Svelte and Astro.
        """
        name = _basename(path)
        return frozenset(
            s.tag
            for s in self._specs.values()
            if (name in s.manifest_files and name not in s.build_config_manifests)
            or any(fnmatch.fnmatch(name.lower(), g.lower()) for g in s.manifest_globs)
        )

    def build_config_languages(self, path: str) -> frozenset[str]:
        """The tags of the languages whose build config *path*'s file name is, empty when none.

        ``CMakeLists.txt`` gives ``{"c", "cpp"}``: a directory holding one is
        build configuration for those languages, not a package of its own.
        """
        return self._build_config_langs.get(_basename(path), frozenset())

    def is_manifest(self, path: str) -> bool:
        """Whether *path*'s file name is any manifest: a package manifest or build config."""
        name = _basename(path)
        return name in self._manifest_names or self.matches_package_manifest_glob(name)

    def blocked_dirs(self) -> frozenset[str]:
        """Return the union of all per-language blocked directories."""
        return frozenset(d for s in self._specs.values() for d in s.blocked_dirs)

    def generated_suffixes(self) -> frozenset[str]:
        """Return the union of all generated-file suffixes."""
        return frozenset(sf for s in self._specs.values() for sf in s.generated_suffixes)

    def lock_filenames(self) -> frozenset[str]:
        """Every language's lockfile names (``Cargo.lock``, ``go.sum``), lowercased."""
        return frozenset(f.lower() for s in self._specs.values() for f in s.lock_files)

    def extensions_for(self, tags: Iterable[str]) -> frozenset[str]:
        """Return extensions for a specific set of language tags."""
        tag_set = set(tags)
        return frozenset(
            ext for spec in self._specs.values() if spec.tag in tag_set for ext in spec.extensions
        )

    # -- Knowledge-graph capability lookups --------------------------------

    def import_support_map(self) -> dict[str, str]:
        """Return ``{tag: "full" | "partial" | "none"}`` for every language."""
        return {s.tag: s.import_support for s in self._specs.values()}

    def import_support_for(self, tag: str) -> str:
        """Return the import-support tier for *tag* (``"none"`` if unknown)."""
        spec = self._specs.get(tag)
        return spec.import_support if spec else "none"

    def entry_filename_stems(self) -> frozenset[str]:
        """Generic + per-language entry-point filename stems.

        Read by the tour's stem bonus and, minus the glue stems, by
        :func:`repowise.core.entry_candidacy.conventional_entry_stems` — which
        both the wiki ranking and the traverser's flag consume.
        """
        return _GENERIC_ENTRY_STEMS | frozenset(
            stem for s in self._specs.values() for stem in s.entry_stems
        )

    def entry_flag_stems(self, language: str | None = None) -> frozenset[str]:
        """Generic stems for the traverser's is_entry_point flag, plus
        *language*'s own, or every language's when *language* is ``None``."""
        specs = self._specs.values() if language is None else [self._specs.get(language)]
        return _GENERIC_ENTRY_FLAG_STEMS | frozenset(
            stem for s in specs if s is not None for stem in s.entry_flag_stems
        )

    def test_stem_prefixes(self) -> tuple[str, ...]:
        """Union of test filename-stem prefixes, sorted for determinism."""
        return tuple(sorted({p for s in self._specs.values() for p in s.test_stem_prefixes}))

    def test_stem_suffixes(self) -> tuple[str, ...]:
        """Union of test filename-stem suffixes, sorted for determinism."""
        return tuple(sorted({p for s in self._specs.values() for p in s.test_stem_suffixes}))

    def test_infixes(self) -> tuple[str, ...]:
        """Union of test filename infixes, sorted for determinism."""
        return tuple(sorted({p for s in self._specs.values() for p in s.test_infixes}))

    def test_support_extensions(self) -> frozenset[str]:
        """Extensions of a language whose runnable tests use their own extension.

        Perl's runner collects ``.t`` only, so a ``.pm`` / ``.pl`` in its test
        tree is support code a test loads, never a test itself.
        """
        return frozenset(
            e for s in self._specs.values() if s.test_extensions for e in s.extensions
        ) - self.test_extensions()

    def test_extensions(self) -> frozenset[str]:
        """Union of extensions that mark a file as a test by themselves."""
        return frozenset(e for s in self._specs.values() for e in s.test_extensions)

    def test_fixture_stems(self) -> frozenset[str]:
        """Union of test-fixture filename stems (conftest, spec_helper, …)."""
        return frozenset(p for s in self._specs.values() for p in s.test_fixture_stems)

    def descriptor_filenames(self) -> frozenset[str]:
        """Union of declaration-descriptor filenames (module-info.java, …)."""
        return frozenset(f for s in self._specs.values() for f in s.descriptor_filenames)

    def camel_test_res_by_extension(self) -> dict[str, re.Pattern[str]]:
        """Per-extension case-sensitive camel-boundary test-suffix regexes.

        Each language's ``test_camel_suffixes`` compile to one anchored
        pattern (``(?<=[a-z0-9])(?:Tests|Test|IT)$``) keyed by that
        language's own extensions — the lowercase-boundary lookbehind is what
        keeps ``latest.java``/``contest.cs`` and bare ``Test.java`` out.
        """
        result: dict[str, re.Pattern[str]] = {}
        for spec in self._specs.values():
            if not spec.test_camel_suffixes:
                continue
            # Longest-first so "Tests" wins over "Test" inside the alternation.
            alternation = "|".join(
                sorted(spec.test_camel_suffixes, key=lambda sfx: (-len(sfx), sfx))
            )
            pattern = re.compile(rf"(?<=[a-z0-9])(?:{alternation})$")
            for ext in spec.extensions:
                result.setdefault(ext, pattern)
        return result

    def camel_test_prefix_res_by_extension(self) -> dict[str, re.Pattern[str]]:
        """Per-extension case-sensitive camel-boundary test-prefix regexes.

        The mirror of :meth:`camel_test_res_by_extension` for languages
        whose test-program convention names the file ``Test<Subject>``
        rather than ``<Subject>Test``. Each language's ``test_camel_prefixes``
        compile to one anchored pattern (``^(?:Test)(?=[A-Z])``) keyed by
        that language's own extensions — the uppercase-boundary lookahead is
        what keeps ``Testing.dpr`` and bare ``Test.dpr`` out.
        """
        result: dict[str, re.Pattern[str]] = {}
        for spec in self._specs.values():
            if not spec.test_camel_prefixes:
                continue
            # Longest-first so a longer prefix wins inside the alternation.
            alternation = "|".join(
                sorted(spec.test_camel_prefixes, key=lambda pfx: (-len(pfx), pfx))
            )
            pattern = re.compile(rf"^(?:{alternation})(?=[A-Z])")
            for ext in spec.extensions:
                result.setdefault(ext, pattern)
        return result

    def camel_fixture_res_by_extension(self) -> dict[str, re.Pattern[str]]:
        """Per-extension case-sensitive camel-boundary fixture-suffix regexes.

        Same compilation rules as :meth:`camel_test_res_by_extension`, for
        ``fixture_camel_suffixes`` — files holding test support data
        (``FooFixtures.java``) rather than tests.
        """
        result: dict[str, re.Pattern[str]] = {}
        for spec in self._specs.values():
            if not spec.fixture_camel_suffixes:
                continue
            alternation = "|".join(
                sorted(spec.fixture_camel_suffixes, key=lambda sfx: (-len(sfx), sfx))
            )
            pattern = re.compile(rf"(?<=[a-z0-9])(?:{alternation})$")
            for ext in spec.extensions:
                result.setdefault(ext, pattern)
        return result

    def test_dir_paths(self) -> tuple[str, ...]:
        """Union of multi-segment test-root dir paths, sorted for determinism."""
        return tuple(sorted({p for s in self._specs.values() for p in s.test_dir_paths}))

    def test_dir_tokens_by_language(self) -> dict[str, frozenset[str]]:
        """Per-language single-segment test-dir tokens (unambiguous for
        that language's files — ruby's ``spec/``)."""
        return {
            s.tag: frozenset(s.test_dir_tokens)
            for s in self._specs.values()
            if s.test_dir_tokens
        }

    def test_dir_suffixes(self) -> tuple[str, ...]:
        """Union of case-sensitive test-project dir suffixes, sorted."""
        return tuple(sorted({p for s in self._specs.values() for p in s.test_dir_suffixes}))

    def layer_dir_hints_by_language(self) -> dict[str, tuple[tuple[str, str], ...]]:
        """Per-language (dir_hint, layer_name) hints, sorted for determinism.

        Keys are language tags; hints apply only to that language's files —
        never another's. See ``LanguageSpec.layer_dir_hints`` for the shapes.
        """
        return {
            s.tag: tuple(sorted(s.layer_dir_hints))
            for s in self._specs.values()
            if s.layer_dir_hints
        }

    def all_specs(self) -> list[LanguageSpec]:
        """Return all registered specs."""
        return list(self._specs.values())


# Module-level singleton
REGISTRY = LanguageRegistry()

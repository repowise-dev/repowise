"""What a stored graph was built by: the parser and the resolvers."""

from __future__ import annotations

import hashlib
from functools import lru_cache

import structlog

from repowise.core import __version__
from repowise.core.code_digest import code_digest

from .parse_cache import parser_fingerprint

log = structlog.get_logger(__name__)

#: Code whose change can change a graph built from the same parses. Every module
#: ``ingestion`` imports from outside itself is here or in the guard test's list
#: of modules that decide nothing about the graph.
GRAPH_SOURCES = (
    "ingestion",
    # Data a resolver loads. The ``.scm`` queries are in ``parser_fingerprint()``.
    "ingestion/resolvers/dotnet/_data/types.json.gz",
    "ingestion/type_engine/stubs/cpp.h",
    "ingestion/type_engine/stubs/csharp.cs",
    "ingestion/type_engine/stubs/java/android_app.java",
    "ingestion/type_engine/stubs/java/android_content.java",
    "ingestion/type_engine/stubs/java/android_data.java",
    "ingestion/type_engine/stubs/java/android_location.java",
    "ingestion/type_engine/stubs/java/android_net.java",
    "ingestion/type_engine/stubs/java/android_os.java",
    "ingestion/type_engine/stubs/java/android_resources.java",
    "ingestion/type_engine/stubs/java/android_support.java",
    "ingestion/type_engine/stubs/java/android_view.java",
    "ingestion/type_engine/stubs/java/androidx_activity.java",
    "ingestion/type_engine/stubs/java/androidx_appcompat.java",
    "ingestion/type_engine/stubs/java/androidx_core.java",
    "ingestion/type_engine/stubs/java/androidx_documentfile.java",
    "ingestion/type_engine/stubs/java/androidx_fragment.java",
    "ingestion/type_engine/stubs/java/androidx_lifecycle.java",
    "ingestion/type_engine/stubs/java/androidx_preference.java",
    "ingestion/type_engine/stubs/java/androidx_recycler.java",
    "ingestion/type_engine/stubs/java/androidx_test.java",
    "ingestion/type_engine/stubs/java/annotation.java",
    "ingestion/type_engine/stubs/java/atomic.java",
    "ingestion/type_engine/stubs/java/buffers.java",
    "ingestion/type_engine/stubs/java/channels.java",
    "ingestion/type_engine/stubs/java/charset.java",
    "ingestion/type_engine/stubs/java/chrono.java",
    "ingestion/type_engine/stubs/java/collections.java",
    "ingestion/type_engine/stubs/java/concurrent.java",
    "ingestion/type_engine/stubs/java/crypto.java",
    "ingestion/type_engine/stubs/java/date_format.java",
    "ingestion/type_engine/stubs/java/errors.java",
    "ingestion/type_engine/stubs/java/files.java",
    "ingestion/type_engine/stubs/java/formats.java",
    "ingestion/type_engine/stubs/java/functions.java",
    "ingestion/type_engine/stubs/java/io.java",
    "ingestion/type_engine/stubs/java/jakarta_servlet.java",
    "ingestion/type_engine/stubs/java/jakarta_servlet_http.java",
    "ingestion/type_engine/stubs/java/javax_servlet.java",
    "ingestion/type_engine/stubs/java/javax_servlet_http.java",
    "ingestion/type_engine/stubs/java/json.java",
    "ingestion/type_engine/stubs/java/lang.java",
    "ingestion/type_engine/stubs/java/language_elements.java",
    "ingestion/type_engine/stubs/java/language_model.java",
    "ingestion/type_engine/stubs/java/language_types.java",
    "ingestion/type_engine/stubs/java/locks.java",
    "ingestion/type_engine/stubs/java/math.java",
    "ingestion/type_engine/stubs/java/mockito.java",
    "ingestion/type_engine/stubs/java/net.java",
    "ingestion/type_engine/stubs/java/numbers.java",
    "ingestion/type_engine/stubs/java/references.java",
    "ingestion/type_engine/stubs/java/reflect.java",
    "ingestion/type_engine/stubs/java/regex.java",
    "ingestion/type_engine/stubs/java/rxjava_core.java",
    "ingestion/type_engine/stubs/java/rxjava_disposables.java",
    "ingestion/type_engine/stubs/java/rxjava_functions.java",
    "ingestion/type_engine/stubs/java/rxjava_schedulers.java",
    "ingestion/type_engine/stubs/java/security.java",
    "ingestion/type_engine/stubs/java/spring_data.java",
    "ingestion/type_engine/stubs/java/spring_data_util.java",
    "ingestion/type_engine/stubs/java/sql.java",
    "ingestion/type_engine/stubs/java/streams.java",
    "ingestion/type_engine/stubs/java/temporal.java",
    "ingestion/type_engine/stubs/java/text.java",
    "ingestion/type_engine/stubs/java/time.java",
    "ingestion/type_engine/stubs/java/utilities.java",
    "ingestion/type_engine/stubs/java/zip.java",
    "ingestion/type_engine/stubs/kotlin/collections.kt",
    "ingestion/type_engine/stubs/kotlin/comparisons.kt",
    "ingestion/type_engine/stubs/kotlin/compose.kt",
    "ingestion/type_engine/stubs/kotlin/coroutine_context.kt",
    "ingestion/type_engine/stubs/kotlin/coroutines.kt",
    "ingestion/type_engine/stubs/kotlin/coroutines_test.kt",
    "ingestion/type_engine/stubs/kotlin/flow.kt",
    "ingestion/type_engine/stubs/kotlin/io.kt",
    "ingestion/type_engine/stubs/kotlin/jvm.kt",
    "ingestion/type_engine/stubs/kotlin/kotest.kt",
    "ingestion/type_engine/stubs/kotlin/kotlin.kt",
    "ingestion/type_engine/stubs/kotlin/kotlin_test.kt",
    "ingestion/type_engine/stubs/kotlin/mockito.kt",
    "ingestion/type_engine/stubs/kotlin/mockk.kt",
    "ingestion/type_engine/stubs/kotlin/ranges.kt",
    "ingestion/type_engine/stubs/kotlin/reflect.kt",
    "ingestion/type_engine/stubs/kotlin/sequences.kt",
    "ingestion/type_engine/stubs/kotlin/text.kt",
    "ingestion/type_engine/stubs/php/core.php",
    "ingestion/type_engine/stubs/php/laravel.php",
    "ingestion/type_engine/stubs/php/laravel_helpers.php",
    "ingestion/type_engine/stubs/php/symfony.php",
    "ingestion/type_engine/stubs/php/testing.php",
    "ingestion/type_engine/stubs/python/abc.pyi",
    "ingestion/type_engine/stubs/python/asyncio.pyi",
    "ingestion/type_engine/stubs/python/builtins.pyi",
    "ingestion/type_engine/stubs/python/collections.pyi",
    "ingestion/type_engine/stubs/python/contextlib.pyi",
    "ingestion/type_engine/stubs/python/copy.pyi",
    "ingestion/type_engine/stubs/python/dataclasses.pyi",
    "ingestion/type_engine/stubs/python/enum.pyi",
    "ingestion/type_engine/stubs/python/functools.pyi",
    "ingestion/type_engine/stubs/python/itertools.pyi",
    "ingestion/type_engine/stubs/python/typing.pyi",
    "ingestion/type_engine/stubs/rust.rs",
    "ingestion/type_engine/stubs/swift.swift",
    "ingestion/type_engine/stubs/typescript/es.d.ts",
    "ingestion/type_engine/stubs/typescript/react.d.ts",
    # The planner: a graph patched under an older one may lack what it missed.
    "pipeline/incremental",
    "pipeline/phases/ingestion.py",
    "analysis/doc_drift",
    "analysis/git_cli.py",
    "analysis/public_api.py",
    "analysis/published_packages.py",
    "analysis/security_scan.py",
    "analysis/test_case_text.py",
    "analysis/test_selection.py",
    "build_units",
    "co_change.py",
    "code_origin.py",
    "config_text.py",
    "dotnet_test_projects.py",
    "entry_candidacy.py",
    "exclusion.py",
    "fs_walk.py",
    "fsutils.py",
    "ids.py",
    "js_test_roots.py",
    "owned_paths.py",
    "phpunit_roots.py",
    "pyparse.py",
    "pytest_roots.py",
    "repo_config.py",
    "rust_test_code.py",
    "support_paths.py",
    "symbol_spans.py",
    "test_paths.py",
)
#: Git history and document search, which never say how one file resolves another.
GRAPH_SOURCES_SKIPPED = (
    "ingestion/document_sections.py",
    "ingestion/git_commit_index.py",
    "ingestion/git_indexer",
)


@lru_cache(maxsize=1)
def graph_fingerprint() -> str:
    """Fingerprint of everything that decides a graph besides the files' bytes.

    A stored graph is only patched, and its stored edges only trusted, under
    the same value; any other forces one full build. The parse cache keeps
    ``parser_fingerprint()``: a resolver change leaves every parse valid.
    """
    try:
        resolvers = code_digest(*GRAPH_SOURCES, skip=GRAPH_SOURCES_SKIPPED)
    except OSError as exc:
        # An install without its sources: every release then counts as a change.
        log.debug("graph_sources_unreadable", error=str(exc))
        resolvers = f"version:{__version__}"
    return hashlib.sha256(f"{parser_fingerprint()}|{resolvers}".encode()).hexdigest()

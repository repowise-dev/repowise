"""Which paths are support material rather than the system itself.

Sibling of :mod:`repowise.core.test_paths`, and there for the same reason: one
traversal, so callers asking the same question cannot get different answers.

Three predicates, deliberately not one. :func:`is_example_path` covers code that
demonstrates or measures the system; :func:`is_support_path` adds documentation
sites. A docs tree is not a module of the system the way an example crate is,
so callers meaning "written to illustrate the subject" want the former.
:func:`is_example_project_path` is for choosing entry points: it does not take
an application whose package is named ``com.example`` for a sample.
"""

from __future__ import annotations

import re
from pathlib import PurePosixPath
from typing import Literal

from .test_paths import is_test_related_path

__all__ = [
    "CONFIG_EXTENSIONS",
    "DOC_EXTENSIONS",
    "SOURCE_ROOT",
    "FilePopulation",
    "classification_token",
    "file_population",
    "is_compound_example_dir",
    "is_config_path",
    "is_doc_or_config_path",
    "is_example_app_dir",
    "is_example_path",
    "is_example_project_path",
    "is_support_path",
    "is_test_or_example_path",
    "without_jvm_package",
]


# Example/demo/benchmark directories: documentation-by-code and support
# harnesses, not the system itself. Their files carry entry-style names
# (main.go, index.js) by convention, so without demotion they flood entry
# points and the tour on any repo that ships samples or benchmarks.
BENCHMARK_DIR_TOKENS = frozenset({"bench", "benches", "benchmarks"})
EXAMPLE_DIR_TOKENS = BENCHMARK_DIR_TOKENS | {
    "examples",
    "_examples",
    "example",
    "samples",
    "sample",
    "demo",
    "demos",
}


# Documentation directories: static-site trees and runnable doc snippets. Like
# the example dirs above, their files carry entry-style names by convention
# but document the system rather than being it.
DOC_DIR_TOKENS = frozenset({"docs", "doc", "website", "docs_src"})


def _has_dir_token(path: str, tokens: frozenset[str]) -> bool:
    """Whether any directory segment of *path* is one of *tokens*.

    Matched at any depth, not just the repo root, since a workspace member
    keeps its own ``examples/``. The basename is excluded so a file named
    ``examples.py`` stays production code.
    """
    return any(s.lower() in tokens for s in PurePosixPath(path).parts[:-1])


# A compound directory whose last word is one of these names a module of
# samples: ``aeron-samples/``, ``spring-boot-examples/``, ``ws_examples/``. The
# head word decides, as for ``e2e-tests``: ``examples-api/`` is about examples.
# Plural only, as in the tests rule: a singular head (``hello-example/``) names
# one thing as often as a set of samples.
_COMPOUND_EXAMPLE_HEADS = frozenset({"examples", "samples"})
_SEGMENT_WORDS = re.compile(r"[-_.]+")


def _segment_words(segment: str) -> list[str]:
    """A directory segment's lowercased words (``aeron-samples`` -> aeron, samples)."""
    return [word for word in _SEGMENT_WORDS.split(segment.lower()) if word]


# Apps a test or a guide runs against the system (litestar's ``test_apps/``),
# matched with any separator.
_EXAMPLE_APP_DIRS = frozenset({"sample-app", "sample-apps", "test-app", "test-apps"})


def is_example_app_dir(segment: str) -> bool:
    """Whether a directory segment holds sample or test apps (``test_apps``)."""
    return "-".join(_segment_words(segment)) in _EXAMPLE_APP_DIRS


def is_compound_example_dir(segment: str) -> bool:
    """Whether a directory segment is a compound name for samples (``aeron-samples``).

    Any depth: a flip scan over 155 indexed repos moved 8 folders, every one
    samples, docs snippets or test data (``aeron-samples/``,
    ``continue/core/diff/test-examples/``), and no shipped code.
    """
    words = _segment_words(segment)
    return len(words) > 1 and words[-1] in _COMPOUND_EXAMPLE_HEADS


_ROOT_BENCHMARK_DIR = "benchmark"


def _is_root_benchmark(path: str) -> bool:
    """Whether *path* is located inside a root ``benchmark/`` directory."""
    parts = PurePosixPath(path).parts
    return len(parts) > 1 and parts[0].lower() == _ROOT_BENCHMARK_DIR


def is_example_path(path: str) -> bool:
    """Whether *path* is example, demo, or benchmark code.

    It ships in the repo and is worth reading, but it is not a subsystem:
    grouped with the code it imports it inflates that module, and a large
    example tree can dominate a community's label.
    """
    return (
        _is_root_benchmark(path)
        or _has_dir_token(path, EXAMPLE_DIR_TOKENS)
        or any(
            is_compound_example_dir(s) or is_example_app_dir(s)
            for s in PurePosixPath(path).parts[:-1]
        )
    )


SOURCE_ROOT = "src"

# The language folder of a Maven or Gradle source set (``src/main/java``,
# ``src/commonMain/kotlin``). What is below it is a package path.
_JVM_LANGUAGE_DIRS = frozenset({"java", "kotlin", "scala", "groovy"})


def without_jvm_package(path: str) -> str:
    """*path* less its package folders: ``src/main/java/com/acme/A.java`` -> ``src/main/java/A.java``."""
    parts = PurePosixPath(path).parts
    for i in range(len(parts) - 3):
        if parts[i].lower() == SOURCE_ROOT and parts[i + 2].lower() in _JVM_LANGUAGE_DIRS:
            return "/".join((*parts[: i + 3], parts[-1]))
    return path


def is_example_project_path(path: str) -> bool:
    """Whether *path* belongs to an example project or benchmarks, by its folders.

    :func:`is_example_path`, except that a JVM package named after examples
    (``src/main/java/com/example/``, the default of the project generators) is
    the application itself. Use it to choose or rank entry points, and
    :func:`is_example_path` to group files or judge findings.

    Only that layout is read so. A plain ``src/`` proves nothing: .NET and
    TypeScript repos keep real samples in ``src/examples/``.
    """
    return is_example_path(without_jvm_package(path)) or _has_dir_token(path, BENCHMARK_DIR_TOKENS)


def is_test_or_example_path(path: str) -> bool:
    """Whether *path* sits in test material or example/benchmark code.

    A manifest here marks a fixture or sample project, not one of the repo's
    packages.
    """
    return is_test_related_path(path) or is_example_path(path)


# Shared with the knowledge graph's node classifier.
CONFIG_EXTENSIONS = frozenset(
    {
        ".yaml",
        ".yml",
        ".toml",
        ".json",
        ".env",
        ".ini",
        ".cfg",
        ".conf",
        ".properties",
        ".xml",
    }
)
DOC_EXTENSIONS = frozenset({".md", ".mdx", ".rst", ".txt", ".adoc"})
# Text templates (Jinja, Handlebars, Mustache, EJS, Nunjucks, Go and generic
# ``.tmpl``/``.tpl``): rendered by code, never parsed as code here.
TEMPLATE_EXTENSIONS = frozenset(
    {".j2", ".jinja", ".jinja2", ".tmpl", ".tpl", ".hbs", ".mustache", ".ejs", ".njk"}
)


def classification_token(path: str) -> str:
    """The lowercased token *path* is classified by.

    The extension in almost every case.  Pathlib reports **no** suffix for a
    dotfile whose only dot is the leading one — ``PurePosixPath(".env").suffix
    == ""`` — and the sets above name exactly such files (``".env"`` is an
    entry of ``CONFIG_EXTENSIONS``).  The whole name is the token there, so
    falling back to it keeps entries that name a file rather than an extension
    working (#2379).
    """
    parsed = PurePosixPath(path)
    return (parsed.suffix or parsed.name).lower()


def is_config_path(path: str) -> bool:
    """Whether *path* is a configuration file."""
    return classification_token(path) in CONFIG_EXTENSIONS


def is_doc_or_config_path(path: str) -> bool:
    """Whether *path* is documentation or configuration rather than code."""
    token = classification_token(path)
    return token in CONFIG_EXTENSIONS or token in DOC_EXTENSIONS


FilePopulation = Literal["production", "test", "example", "doc"]


def file_population(path: str, *, is_test: bool) -> FilePopulation:
    """Which population a file belongs to, for surfaces that hide non-production.

    Disjoint, in precedence order: ``tests/data/x.json`` is a test, not a doc.
    *is_test* is the flag ingestion stored; the path rules cover the other two.
    """
    if is_test:
        return "test"
    if is_example_path(path):
        return "example"
    if is_doc_or_config_path(path):
        return "doc"
    return "production"


def is_support_path(path: str) -> bool:
    """Whether *path* is support material (examples/benchmarks/docs sites).

    Support files never seed or anchor a tour and never surface as entry
    points: a reader orienting in the repo must land in the system itself,
    not in its documentation or sample harnesses. A JVM package named
    ``samples`` is the system itself; one named ``docs`` holds the snippets of a
    manual (``spring-boot-docs/src/main/java/org/springframework/boot/docs/``).
    """
    return is_example_project_path(path) or _has_dir_token(path, DOC_DIR_TOKENS)

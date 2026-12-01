"""Path and origin rules that lower a finding's severity or narrow it to secrets."""

from __future__ import annotations

from pathlib import PurePosixPath

from repowise.core.code_origin import path_origin
from repowise.core.ingestion.models import EXTENSION_TO_LANGUAGE
from repowise.core.ingestion.ts_declarations import is_declaration_file
from repowise.core.support_paths import DOC_EXTENSIONS
from repowise.core.test_paths import is_test_related_path

from .patterns import SECRET_KINDS

# Broader than ``is_test_related_path`` on purpose. That one asks whether a file
# is a test and keeps bare ``fixtures/``, ``mocks/`` and ``spec/`` as production
# outside a test tree; this asks whether a match there is probably fake, and a
# ``high`` that is only probably real is not one to raise.
_LOW_SEVERITY_PATH_TOKENS: frozenset[str] = frozenset(
    {
        "test",
        "tests",
        "__tests__",
        "__test__",
        "fixtures",
        "__fixtures__",
        "spec",
        "specs",
        "mock",
        "mocks",
        "__mocks__",
        "example",
        "examples",
    }
)


# A test, or a docs page or sample written to show the reader: a value there is
# a demo one, so a match is listed but never raised as a leak to rotate.
_LOW_SEVERITY_ORIGINS = frozenset({"test", "docs_example"})


def _is_low_severity_path(file_path: str, origin: str = "") -> bool:
    """True when *file_path* is test, docs or sample material, or under fixture, spec, mock, or example directories.

    *origin* is the file's ``code_origin``. Without one (a path from git
    history, no longer in the index) the path alone decides it.
    """
    if (origin or path_origin(file_path)) in _LOW_SEVERITY_ORIGINS:
        return True
    posix_path = file_path.replace("\\", "/")
    parts = [p.lower() for p in PurePosixPath(posix_path).parts]
    return any(p in _LOW_SEVERITY_PATH_TOKENS for p in parts) or is_test_related_path(posix_path)


# Code that runs at build or release time, only in docs, or that a data folder
# holds for the product to read by path: a sink there is not a shipped one.
_NON_SHIPPING_ORIGINS = frozenset({"tooling", "docs_example", "data"})
# A bundler's or generator's output, or a copied library: nobody here wrote its
# calls, so only a secret it carries is news.
_MACHINE_ORIGINS = frozenset({"generated", "vendored"})


def _holds_no_written_code(file_path: str, origin: str) -> bool:
    """Whether only secret kinds apply: machine output, or a TS declaration file, which never runs."""
    return origin in _MACHINE_ORIGINS or is_declaration_file(file_path)


# Secrets found by a heuristic: a keyword's value, a URL's userinfo, a PEM block.
# In tests, docs and samples these are demo values. Every other secret kind is a
# provider's own key format (AWS, GitHub, Stripe...), real wherever it sits.
_HEURISTIC_SECRET_KINDS = frozenset(
    {"hardcoded_password", "hardcoded_secret", "git_url_credentials", "private_key_pem"}
)


def is_provider_key(kind: str) -> bool:
    """Whether *kind* is a provider's own key format, as opposed to a heuristic secret."""
    return kind in SECRET_KINDS and kind not in _HEURISTIC_SECRET_KINDS


def _is_low_for_path(kind: str, is_low_sev_file: bool, origin: str) -> bool:
    """Test, fixture, docs and sample material never carries a shipped sink or a real heuristic secret.

    Nor do scripts, tools or a data folder's code carry a shipped sink, though
    a secret there still leaks. A provider key format keeps its severity in
    every origin.
    """
    if kind in SECRET_KINDS:
        return is_low_sev_file and not is_provider_key(kind)
    return is_low_sev_file or origin in _NON_SHIPPING_ORIGINS


# Compiled languages with no ``eval`` and no JavaScript of their own. An
# ``eval(`` there is the project's own function or an expression library's
# method, and ``new Function(`` constructs the project's own type.
_NATIVE_LANGUAGES = frozenset(
    {
        "c",
        "cpp",
        "csharp",
        "dlang",
        "fsharp",
        "go",
        "pascal",
        "rust",
        "swift",
        "vbnet",
        "zig",
    }
)


def _is_native_source(file_path: str) -> bool:
    """Whether *file_path* is written in one of :data:`_NATIVE_LANGUAGES`."""
    suffix = PurePosixPath(file_path.replace("\\", "/")).suffix.lower()
    # ``.inc`` is as often a PHP include, which has an eval.
    return suffix != ".inc" and EXTENSION_TO_LANGUAGE.get(suffix) in _NATIVE_LANGUAGES


# Prose is documentation, not executable code. Only secret kinds scan it,
# because a key pasted into a README is still a leak.
_PROSE_EXTENSIONS = tuple(DOC_EXTENSIONS)


#: Public name for out-of-tree callers; in-tree code uses the private one.
is_low_severity_path = _is_low_severity_path

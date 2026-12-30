"""Path and origin rules that lower a finding's severity or narrow it to secrets."""

from __future__ import annotations

import re
from pathlib import PurePosixPath

from repowise.core.code_origin import path_origin
from repowise.core.ingestion.models import EXTENSION_TO_LANGUAGE
from repowise.core.ingestion.ts_declarations import is_declaration_file
from repowise.core.support_paths import DOC_EXTENSIONS
from repowise.core.test_paths import is_test_related_path

from .patterns import _KEYWORD_KINDS, SECRET_KINDS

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


# A page written for readers, wherever it sits. A ``.txt`` file may be anything.
_DOCUMENT_EXTENSIONS = tuple(DOC_EXTENSIONS - {".txt"})


def _is_low_severity_path(file_path: str, origin: str = "") -> bool:
    """True when *file_path* is test, docs or sample material, or under fixture, spec, mock, or example directories.

    *origin* is the file's ``code_origin``. Without one (a path from git
    history, no longer in the index) the path alone decides it.
    """
    if (origin or path_origin(file_path)) in _LOW_SEVERITY_ORIGINS:
        return True
    posix_path = file_path.replace("\\", "/")
    parts = [p.lower() for p in PurePosixPath(posix_path).parts]
    return (
        any(p in _LOW_SEVERITY_PATH_TOKENS for p in parts)
        or is_test_related_path(posix_path)
        or posix_path.lower().endswith(_DOCUMENT_EXTENSIONS)
        or _is_named_demo_key_file(parts[-1] if parts else "")
    )


# A key file named as a test or demo one (``test-auth-1.key.pem``,
# ``example.com-key.pem``) holds a fixture key wherever its folder sits. The
# name must say it is a key (``.key``, ``-key.pem``): ``test-api.pem`` may be a
# staging server's certificate and key.
_KEY_FILE_SUFFIXES = (".key", ".key.pem", "-key.pem", "_key.pem")
_DEMO_KEY_FILE_NAME = re.compile(r"(?:test|example|sample|dummy|fake|mock)(?:[-_.]|\d)")


# The same in code: ``TEST_FAKE_RSA_KEY = "-----BEGIN...``. ``test`` alone may name
# a staging key.
_DEMO_KEY_NAME = re.compile(r"(?i)(?<![a-z])(?:fake|dummy|mock|example|sample)(?![a-z])")


def _is_demo_key_line(line: str) -> bool:
    """Whether the line a PEM key opens on names it a demo one."""
    return _DEMO_KEY_NAME.search(line.partition("-----BEGIN")[0]) is not None


def _is_named_demo_key_file(name: str) -> bool:
    return name.endswith(_KEY_FILE_SUFFIXES) and bool(_DEMO_KEY_FILE_NAME.match(name))


# Code that runs at build or release time, only in docs, or that a data folder
# holds for the product to read by path: a sink there is not a shipped one.
_NON_SHIPPING_ORIGINS = frozenset({"tooling", "build", "docs_example", "data"})
# A bundler's or generator's output, or a copied library: nobody here wrote its
# calls, so only a secret it carries is news.
_MACHINE_ORIGINS = frozenset({"generated", "vendored"})


def _holds_no_written_code(file_path: str, origin: str) -> bool:
    """Whether only secret kinds apply: machine output, or a TS declaration file, which never runs."""
    return origin in _MACHINE_ORIGINS or is_declaration_file(file_path)


# Secrets found by a heuristic: a keyword's value, a URL's userinfo, a PEM block.
# In tests, docs and samples these are demo values. Every other secret kind is a
# provider's own key format (AWS, GitHub, Stripe...), whose value is real more often.
_HEURISTIC_SECRET_KINDS = frozenset(
    {"hardcoded_password", "hardcoded_secret", "git_url_credentials", "private_key_pem"}
)
# Where a heuristic match is someone else's text, not a credential this repository
# set: a copied library, a generator's output.
_FOREIGN_TEXT_ORIGINS = frozenset({"vendored", "generated"})
# Files of records, logs, baselines or text a program reads, and a data folder's
# content: ``api_key = "..."`` there is quoted data. Keyword matches only: a PEM
# key in a JSON file is a service account's key file. Config formats (YAML, TOML,
# .env), HTML (whose inline script ships), and ``.ipynb`` notebooks (whose code
# cells execute) are not on the list.
_DATA_FILE_EXTENSIONS = (
    ".json",
    ".jsonl",
    ".ndjson",
    ".csv",
    ".tsv",
    ".txt",
    ".log",
    ".baseline",
)


def is_provider_key(kind: str) -> bool:
    """Whether *kind* is a provider's own key format, as opposed to a heuristic secret."""
    return kind in SECRET_KINDS and kind not in _HEURISTIC_SECRET_KINDS


def _is_low_for_path(kind: str, is_low_sev_file: bool, origin: str, file_path: str = "") -> bool:
    """Test, fixture, docs and sample material never carries a shipped sink or a real heuristic secret.

    Nor does a copied library or a generator's output carry a heuristic secret
    of this repository's, nor a data file a keyword secret. Scripts, tools, build files and a data folder's
    code carry no shipped sink, though a secret there still leaks. A provider key
    format is never ``low`` for its path (:func:`_is_med_for_path`).
    """
    if kind in SECRET_KINDS:
        return not is_provider_key(kind) and (
            is_low_sev_file
            or origin in _FOREIGN_TEXT_ORIGINS
            or (
                kind in _KEYWORD_KINDS
                and (origin == "data" or file_path.lower().endswith(_DATA_FILE_EXTENSIONS))
            )
        )
    return is_low_sev_file or origin in _NON_SHIPPING_ORIGINS


def _is_med_for_path(kind: str, origin: str) -> bool:
    """A provider key format in a test, docs page or sample rates ``med``.

    Its value there is usually a fake shaped like a real key, so it is listed
    without failing a gate at the default ``high``. The origin alone decides:
    a key in a root README or a bare ``fixtures/`` folder keeps its severity.
    """
    return origin in _LOW_SEVERITY_ORIGINS and is_provider_key(kind)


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


# JVM languages have none either, but the platform's script engines run source
# text through a method of that name (``engine.eval(script)``).
_JVM_LANGUAGES = frozenset({"java", "kotlin", "scala"})


def _source_language(file_path: str) -> str | None:
    suffix = PurePosixPath(file_path.replace("\\", "/")).suffix.lower()
    # ``.inc`` is as often a PHP include, which has an eval.
    return None if suffix == ".inc" else EXTENSION_TO_LANGUAGE.get(suffix)


def _is_jvm_source(file_path: str) -> bool:
    """Whether *file_path* is written in one of :data:`_JVM_LANGUAGES`."""
    return _source_language(file_path) in _JVM_LANGUAGES


def _is_compiled_source(file_path: str) -> bool:
    """Whether *file_path* is written in a compiled language, native or JVM."""
    return _source_language(file_path) in _NATIVE_LANGUAGES | _JVM_LANGUAGES


# Prose is documentation, not executable code. Only secret kinds scan it,
# because a key pasted into a README is still a leak.
_PROSE_EXTENSIONS = tuple(DOC_EXTENSIONS)


#: Public name for out-of-tree callers; in-tree code uses the private one.
is_low_severity_path = _is_low_severity_path


# A Google API key (``AIza...``) in an app's client config or client code ships
# to every user of the app: Firebase's web and mobile config, a Maps or YouTube
# browser key. Google treats these as public identifiers, guarded by app or
# referrer restrictions and security rules, so the advice is to restrict the
# key, not to rotate it. A server key (Gemini, Cloud) in backend code is not.
_PUBLIC_CLIENT_CONFIG_FILES = frozenset(
    {"firebase_options.dart", "google-services.json", "googleservice-info.plist"}
)
# Mobile app languages and static HTML: every value in them is in the shipped
# app or page. Ceiling: a Kotlin or Swift server reads as client code here; web
# framework files (JSX, Vue, Svelte) also render on servers, so they count only
# through the config shapes below.
_CLIENT_SUFFIXES = frozenset({".dart", ".kt", ".swift", ".m", ".mm", ".html", ".htm"})
_CLIENT_SHELL_PARTS = frozenset({"android", "ios"})
# Around the key: a Firebase web config (two of its fields, as one field name
# alone can sit near a server key) or a Maps JavaScript loader URL, both read by
# the browser.
_FIREBASE_WEB_FIELDS = re.compile(
    r"\b(authDomain|projectId|storageBucket|messagingSenderId|measurementId)\b"
)
_MAPS_JS_URL = re.compile(r"maps\.googleapis\.com/maps/api/js")
#: Lines either side of the key that :func:`is_public_client_key` reads as context.
PUBLIC_CLIENT_CONTEXT_LINES = 6


def is_public_client_key(file_path: str, context: str = "") -> bool:
    """Whether a Google API key at *file_path* is a public client key.

    *context* is the text around the key (up to
    :data:`PUBLIC_CLIENT_CONTEXT_LINES` lines either side). The caller has
    already matched the ``AIza`` key.
    """
    posix = PurePosixPath(file_path.replace("\\", "/"))
    suffix = posix.suffix.lower()
    if posix.name.lower() in _PUBLIC_CLIENT_CONFIG_FILES or suffix in _CLIENT_SUFFIXES:
        return True
    folders = {p.lower() for p in posix.parts[:-1]}
    if folders & _CLIENT_SHELL_PARTS or ("res" in folders and suffix == ".xml"):
        return True
    return bool(
        _MAPS_JS_URL.search(context) or len(set(_FIREBASE_WEB_FIELDS.findall(context))) >= 2
    )

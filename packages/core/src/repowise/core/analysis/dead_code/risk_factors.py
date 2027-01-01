"""Risk factors for dead-code findings — soft signals that a file is more
likely loaded at runtime than a static-reachability graph can observe.

The ``_NEVER_FLAG_PATTERNS`` allowlist in :mod:`constants` removes files we
are *confident* are framework/config/generated (``alembic/versions/*``,
``*.config.*``, ``page.tsx``, …). This module is the softer, complementary
layer: a file that *escaped* that allowlist but still looks like a config /
bootstrap / database / environment / script / runtime-asset file. Such a file
is not removed from the report, since surfacing likely-unused code is the
whole point. It is capped below the deletion-ready threshold and tagged with
the risk factors that explain why, so the UI can present it as a *candidate to
review* rather than as *safe to delete*.

Static reachability cannot *prove* a file is unused; it can only
say nothing imports it. For ordinary modules that is a strong signal. For a
``database/environment.db.js`` bootstrap file — exactly the class of file that
is wired up by a runtime loader, a config key, or a string path rather than a
static import — it is not. This module encodes that asymmetry.

The date of the last commit is no evidence either way, so nothing here reads
it: a loaded asset is written once and then correct forever.

The classifier is pure path inspection, so it can run both at analysis time
(to cap the persisted finding) and at read time (to defensively re-derive
effective safety for findings persisted before this logic existed).
"""

from __future__ import annotations

import re
from enum import Enum, auto
from pathlib import PurePosixPath

from repowise.core.ingestion.languages.specs.aura import aura_bundle

# Findings at or above this confidence, with no risk factors, are presented as
# deletion-ready ("safe to delete"). Anything below — or anything carrying a
# risk factor — is a review candidate. Kept here as the single source of truth
# so the analyzer and every read-time consumer agree.
SAFE_CONFIDENCE_THRESHOLD: float = 0.7

# Confidence of a finding with a weak doubt, and of a whole file with none: still
# listed, never deletion-ready.
WEAK_DOUBT_CONFIDENCE: float = 0.6

# Confidence ceiling of a finding with a real doubt, such as its name written in
# another file. It is stored and counted as "needs a look", under ``LIST_FLOOR``, so
# the default list leaves it out and it never reads as deletion-ready.
RISK_CAP_CONFIDENCE: float = 0.4

# The floor of the default list on every surface, above the stored floor: a
# stored finding under it is counted as "needs a look" and listed on request
# (``serving.split_listed``).
LIST_FLOOR: float = 0.5


class Doubt(Enum):
    """What can speak against a finding. Raised with ``DeadCodeFindingData.doubt``."""

    # Unused exports
    UNPROVEN_ABSENCE = auto()  # no importer names the symbols it takes, so none could show a use
    DEPRECATED = auto()  # kept for callers outside the repository
    NO_IMPLEMENTOR = auto()  # an interface nothing is seen to implement
    CONTRACT_METHOD = auto()
    PROP_GUARD = auto()
    NAMED_ELSEWHERE = auto()  # or its name could not be searched for
    PUBLISHED_BESIDE = auto()  # its own file writes it again, only to comment on or export it
    EXPORT_ONLY = auto()  # used in its own file: only the ``export`` is unneeded
    SERVER_TEMPLATE = auto()
    PLATFORM_DECLARATION = auto()  # a Kotlin ``expect``
    PLATFORM_DECLARATION_USED = auto()
    FILE_IN_DOUBT = auto()  # its file is unreachable and carries a doubt of its own
    # Unreachable files
    NAMESPACE_IMPORT = auto()
    FILE_NAMED = auto()  # another file writes its name, in any casing
    TYPE_NAMED = auto()
    NAMED_BY_PATH = auto()
    ENTRY_SHAPE = auto()
    UNCLAIMED_UNIT = auto()  # a C/C++ source no build file the index reads lists
    FOLDER_UNREACHED = auto()  # nothing in its folder is reached, so something may load the folder
    # Both
    WEAK_LANGUAGE = auto()  # its resolver misses common live shapes
    UNKNOWN_MARK = auto()  # an attribute, annotation or decorator something may look for
    MARKS_UNREAD = auto()
    RUNTIME_FOLDER = auto()
    RUNTIME_PATH = auto()  # ``path_risk_factors``
    NAMED_IN_UNREAD_FILE = auto()
    IMPORTED_BY_UNREAD_FILE = auto()
    UNREAD_USES = auto()
    PUBLISHED_API = auto()
    PUBLISHED_APP = auto()  # its build publishes the application it is part of
    UNCOMPILED = auto()  # no build unit compiles its language there, so it may be data
    # Private symbols and methods
    OWN_FILE_UNCHECKED = auto()
    OUTSIDE_USE = auto()


# The one place that says how far a doubt lowers a finding. From ``LIST_FLOOR`` it
# is still listed, at ``RISK_CAP_CONFIDENCE`` it "needs a look", and 0.3 is under
# what an analysis keeps by default.
DOUBT_CONFIDENCE: dict[Doubt, float] = {
    Doubt.UNPROVEN_ABSENCE: WEAK_DOUBT_CONFIDENCE,
    Doubt.PUBLISHED_BESIDE: WEAK_DOUBT_CONFIDENCE,
    Doubt.NAMESPACE_IMPORT: WEAK_DOUBT_CONFIDENCE,
    Doubt.RUNTIME_FOLDER: WEAK_DOUBT_CONFIDENCE,
    Doubt.RUNTIME_PATH: WEAK_DOUBT_CONFIDENCE,
    Doubt.MARKS_UNREAD: WEAK_DOUBT_CONFIDENCE,
    Doubt.PUBLISHED_APP: WEAK_DOUBT_CONFIDENCE,
    Doubt.WEAK_LANGUAGE: RISK_CAP_CONFIDENCE,
    Doubt.UNCOMPILED: RISK_CAP_CONFIDENCE,
    Doubt.UNKNOWN_MARK: RISK_CAP_CONFIDENCE,
    Doubt.FOLDER_UNREACHED: RISK_CAP_CONFIDENCE,
    Doubt.FILE_IN_DOUBT: RISK_CAP_CONFIDENCE,
    Doubt.FILE_NAMED: RISK_CAP_CONFIDENCE,
    Doubt.NO_IMPLEMENTOR: RISK_CAP_CONFIDENCE,
    Doubt.CONTRACT_METHOD: RISK_CAP_CONFIDENCE,
    Doubt.PROP_GUARD: RISK_CAP_CONFIDENCE,
    Doubt.NAMED_ELSEWHERE: RISK_CAP_CONFIDENCE,
    Doubt.SERVER_TEMPLATE: RISK_CAP_CONFIDENCE,
    Doubt.PLATFORM_DECLARATION: RISK_CAP_CONFIDENCE,
    Doubt.TYPE_NAMED: RISK_CAP_CONFIDENCE,
    Doubt.NAMED_BY_PATH: RISK_CAP_CONFIDENCE,
    Doubt.ENTRY_SHAPE: RISK_CAP_CONFIDENCE,
    Doubt.NAMED_IN_UNREAD_FILE: RISK_CAP_CONFIDENCE,
    Doubt.DEPRECATED: 0.3,
    Doubt.EXPORT_ONLY: 0.3,
    Doubt.PLATFORM_DECLARATION_USED: 0.3,
    Doubt.UNCLAIMED_UNIT: 0.3,
    Doubt.IMPORTED_BY_UNREAD_FILE: 0.3,
    Doubt.UNREAD_USES: 0.3,
    Doubt.PUBLISHED_API: 0.3,
    Doubt.OWN_FILE_UNCHECKED: 0.3,
    Doubt.OUTSIDE_USE: 0.3,
}

# The kinds that can be safe to delete. Any other, an unknown one included, is for review.
DELETABLE_KINDS: frozenset[str] = frozenset({"unused_export"})

# The kinds that are for review at any confidence, each with the reason a reader gets.
# One joins ``DELETABLE_KINDS`` when its hand-read samples on unseen repositories clear
# the bar.
REVIEW_ONLY_REASONS: dict[str, str] = {
    "unreachable_file": "A build script, a manifest or a loader may read a whole file by its path",
    "zombie_package": "A build, a deployment or another repository may use a whole package",
    "unused_internal": "A private symbol may be used in a way the graph does not see",
    "unused_method": "A method may be called in a way the graph does not see",
}
REVIEW_ONLY_KINDS: frozenset[str] = frozenset(REVIEW_ONLY_REASONS)

# Filename-stem tokens → risk-factor tag. Matched against the basename split on
# ``. _ -`` so ``environment.db.js`` yields {environment, db, js} → environment
# + database. Deliberately curated: broad identifiers (app, main, index, core,
# base, util) are excluded because they would cap ordinary modules.
_FILENAME_RISK_TOKENS: dict[str, str] = {
    # config
    "config": "config",
    "configs": "config",
    "configuration": "config",
    "conf": "config",
    "settings": "config",
    "setting": "config",
    "setup": "config",
    # environment
    "env": "environment",
    "environment": "environment",
    "environ": "environment",
    "dotenv": "environment",
    # bootstrap / runtime entry
    "bootstrap": "bootstrap",
    "startup": "bootstrap",
    "entrypoint": "bootstrap",
    # database
    "database": "database",
    "db": "database",
    "schema": "database",
    "seed": "database",
    "seeds": "database",
    "migration": "database",
    "migrations": "database",
    "datastore": "database",
    "sqlite": "database",
    # runtime-loaded web asset
    #
    # The sharpest case in this module. A service worker is registered by URL,
    # so nothing imports it, and it is written once and then correct forever,
    # so it ages into the top confidence tier. Both halves of the evidence
    # point at "delete me" for a file that must not be deleted.
    #
    # Only ``sw``, covering ``sw.js`` and ``firebase-messaging-sw.js``. A bare
    # ``worker`` token would catch every ``queue_worker.py`` and thread-pool
    # module in the world, so the hyphenated ``service-worker`` spelling is
    # handled as a token pair below instead. ``manifest`` is deliberately
    # absent: ``manifest.json`` and ``.webmanifest`` are non-code languages and
    # never become findings, and ``*/manifest.ts`` is already in
    # ``_NEVER_FLAG_PATTERNS``, so the token's only remaining reach would be
    # real modules like ``manifest.rs``.
    "sw": "asset",
}

# Filename token *pairs* → risk-factor tag. ``_SPLIT_RE`` splits on ``. _ -``,
# so ``service-worker.ts`` and ``service_worker.js`` both yield the pair below
# while ``queue_worker.py`` does not.
_FILENAME_RISK_TOKEN_PAIRS: dict[frozenset[str], str] = {
    frozenset({"service", "worker"}): "asset",
}

# Directory-segment tokens → risk-factor tag. A file *inside* one of these
# directories inherits the tag even when its own name is generic.
_DIRECTORY_RISK_TOKENS: dict[str, str] = {
    "config": "config",
    "configs": "config",
    "settings": "config",
    "env": "environment",
    "environments": "environment",
    "bootstrap": "bootstrap",
    "database": "database",
    "db": "database",
    "migrations": "database",
    "scripts": "script",
    "bin": "script",
    "tasks": "script",
    # Served verbatim rather than bundled, so nothing in the tree imports it.
    # ``assets`` is deliberately absent: ``src/assets/`` is the Vite / Vue /
    # Angular convention for *bundled* source, which is imported normally.
    "public": "asset",
    "static": "asset",
    "www": "asset",
    "wwwroot": "asset",
    "webcontent": "asset",
    "_static": "asset",
    "staticresources": "asset",
}

# A script the browser runs as written, so a page or server can load it by URL.
# TypeScript and JSX need a build first, and that build reads their imports.
BROWSER_SCRIPT_SUFFIXES: tuple[str, ...] = (".js", ".mjs")

# Folders a JVM build copies as they are into the jar or war (``src/main/...``,
# and ``src/jsMain/...`` in Kotlin Multiplatform). What is inside is loaded by
# name from the classpath or the web root.
_JVM_PACKAGED_RE = re.compile(r"(?:^|/)src/(?:main|\w+Main)/(?:resources|webapp)/")

# Human-readable one-liners per factor, used to build evidence strings.
_FACTOR_BLURB: dict[str, str] = {
    "config": "configuration",
    "environment": "environment/bootstrap",
    "bootstrap": "bootstrap/entry-point",
    "database": "database/schema",
    "script": "script/task",
    "asset": "runtime-loaded web asset",
    "aura": "Salesforce Aura bundle",
}

_SPLIT_RE = re.compile(r"[._\-]+")


def path_risk_factors(file_path: str) -> tuple[str, ...]:
    """Return the sorted, de-duplicated runtime-load risk factors for *file_path*.

    Empty tuple means no risk factor — an ordinary module. A non-empty result
    means the file looks like the kind of thing that is referenced outside
    normal static imports (config, bootstrap, database, environment, script,
    runtime asset), so a "no importers" finding for it is weaker evidence than
    it looks.
    """
    if not file_path:
        return ()

    norm = file_path.replace("\\", "/")
    p = PurePosixPath(norm)
    factors: set[str] = set()

    # Filename tokens (includes the extension, which never matches a token).
    tokens = set(_SPLIT_RE.split(p.name.lower()))
    for token in tokens:
        tag = _FILENAME_RISK_TOKENS.get(token)
        if tag:
            factors.add(tag)

    # Token pairs, for names whose signal is the combination rather than any
    # one word (``service-worker`` vs an ordinary ``worker``).
    for pair, tag in _FILENAME_RISK_TOKEN_PAIRS.items():
        if pair <= tokens:
            factors.add(tag)

    # Directory segments.
    for segment in p.parent.parts:
        tag = _DIRECTORY_RISK_TOKENS.get(segment.lower())
        if tag:
            factors.add(tag)

    if norm.lower().endswith(BROWSER_SCRIPT_SUFFIXES) and _JVM_PACKAGED_RE.search(norm):
        factors.add("asset")

    # The Lightning runtime loads a whole Aura bundle, so an uncalled function may be load-bearing.
    if aura_bundle(norm) is not None:
        factors.add("aura")

    return tuple(sorted(factors))


def risk_evidence(factors: tuple[str, ...] | list[str]) -> str | None:
    """Build a single human-readable evidence line for *factors*, or None."""
    if not factors:
        return None
    blurbs = ", ".join(_FACTOR_BLURB.get(f, f) for f in factors)
    return (
        f"Runtime-load risk ({blurbs}): files of this kind are often referenced "
        "outside static imports — review before deleting"
    )


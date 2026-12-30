"""The analyzer version, apart from the engine: comparing it with a stored one loads no detector."""

from __future__ import annotations

# Bump when a change to this analyzer makes already-persisted health rows wrong
# — a new or removed biomarker, a changed attribution rule, a different finding
# shape. ``repowise update`` compares it against the value stored in state.json
# and re-scores on mismatch (see ``update_cmd.persistence.full_rescore_due``),
# instead of waiting out the 7-day decay timer. Cached walks and token streams
# do not read it: they key on their own code (``walk_cache.WALK_INPUTS``).
#
# Reach: a single-repo ``repowise update`` checks it before the "already up to
# date" return, so a checkout with no new commits re-scores on its next update
# too, from the graph it re-parses, with no model call. Workspace members and
# the hosted indexer do not run this path at all.
#
# Deliberately *not* folded into ``config_fingerprint``: that fingerprint means
# "this repo's config content changed", and a workspace update answers drift in
# it by full-re-indexing every member repo. An analyzer change invalidates the
# scores, not the parse or the git index, so it routes to the re-score alone.
#
# Not a licence to move a calibrated scoring weight — those are frozen
# independently of this stamp.
#
# v48 (0.64): a file's health_impact is summed with ``math.fsum`` (#7116), a
# COBOL handler's body nests one level like a WHEN arm (#4607), an F# function's
# span and NLOC leave out trailing comments and xml docs (#6721), and a JSX
# attribute on its own line is no assignment (#6554). A Python comprehension
# that reads per item is an ``io_in_loop`` (#7024); a measured hotspot with no
# next step is stored ``investigate`` (#6954, #6968); a production statement
# row's N+1 step confirms its database loop (#6912). Same-symbol
# ``canonical_order`` ties break by line (#7064). Code origin reads Go
# build-ignore tools as tooling (#7178), BMS copybooks as generated (#4493) and
# copied libraries as vendored (#7180). Perf ids name the same causes, so
# ``PERFORMANCE_MODEL_VERSION`` stays.
#
# v49 (0.65): code origin reads a copied library from its folder's README and
# from notices checked against the repository's own, WSDL-generated Apex and
# unminified bundles as generated, a build included for its Gradle plugins as
# tooling, and shared JVM and Robot Framework test helpers as test.
#
# v50 (0.66): code origin reads an ``examples``, ``samples`` or ``demos`` folder
# at any depth, and a component's ``demo`` folder, as examples, and a Rust
# ``*_tests.rs`` file as test. A dead-code finding is no longer scored by the
# date of its last commit, but by what speaks against it: its name or path
# written elsewhere, an unread mark, a folder where nothing is reached, a
# language whose resolution is weak.
#
# v51 (0.67): an update judges the findings of files nobody edited again when what
# they depend on moves: the most used files and functions, the nearest test of a
# function, the call that reaches an asserting helper, a model's relations, the
# ranks of the git history. An index from before may hold such a finding out of
# date, with nothing left that moves, so it is re-scored once.
#
# Earlier bumps and their reasons: ``git log -S"HEALTH_ANALYZER_VERSION =" -p``
# on this file, and before v51 on ``engine.py``.
HEALTH_ANALYZER_VERSION = 51

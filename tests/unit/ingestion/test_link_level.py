"""``link_level`` sorts every resolution origin into guess, unmeasured or proven."""

from __future__ import annotations

import pytest

from repowise.core.ingestion.models import RESOLUTION_ORIGIN_VALUES
from repowise.core.ingestion.resolution_basis import (
    GUESSED_ORIGINS,
    RETIRED_GUESSES,
    STRONG_CALL_ORIGINS,
    STRONG_CALL_ORIGINS_BY_LANGUAGE,
    is_guess,
    link_level,
    supports_claim,
)

#: Written by a language rule, not shown right by a sample. A new origin fails the test
#: below until somebody puts it here or in one of the sets of ``resolution_basis``.
UNMEASURED = {
    "crate_root",
    "enclosing_class",
    "enclosing_inherited",
    "import_merged",
    "package_alias",
    "pascal_property_accessor",
    "receiver_chain_import",
    "receiver_chain_same_file",
    "receiver_extension_import",
    "receiver_extension_same_file",
    "receiver_field_import",
    "receiver_field_same_file",
    "receiver_field_same_package",
    "receiver_import",
    "receiver_same_file",
    "receiver_same_package",
    "receiver_typed_same_package",
    "return_type_same_file",
    "return_type_same_package",
    "same_package",
    "same_target",
    "scoped_name",
    "self_inherited",
}


def test_every_origin_has_a_level() -> None:
    assert GUESSED_ORIGINS - RETIRED_GUESSES | STRONG_CALL_ORIGINS | UNMEASURED == (
        RESOLUTION_ORIGIN_VALUES
    )
    assert not GUESSED_ORIGINS & STRONG_CALL_ORIGINS
    levels = {o: link_level(o) for o in RESOLUTION_ORIGIN_VALUES | RETIRED_GUESSES}
    assert {o for o, level in levels.items() if level == "guess"} == GUESSED_ORIGINS
    assert {o for o, level in levels.items() if level == "proven"} == STRONG_CALL_ORIGINS
    assert {o for o, level in levels.items() if level == "unmeasured"} == UNMEASURED


def test_a_language_may_prove_more() -> None:
    java = STRONG_CALL_ORIGINS_BY_LANGUAGE["java"]
    assert java <= UNMEASURED
    assert {link_level(o, "java") for o in java} == {"proven"}
    assert link_level("same_package", "kotlin") == "unmeasured"
    assert link_level("global_unique", "java") == "guess"
    swift = STRONG_CALL_ORIGINS_BY_LANGUAGE["swift"]
    assert swift <= GUESSED_ORIGINS
    assert {link_level(o, "swift") for o in swift} == {"proven"}
    assert link_level("global_unique", "swift") == "guess"


@pytest.mark.parametrize("origin", [None, "pascal_property_accessor", "a_word_from_a_newer_index"])
def test_an_old_or_undeclared_origin_is_unmeasured(origin: str | None) -> None:
    assert link_level(origin) == "unmeasured"


@pytest.mark.parametrize(
    ("origin", "caller", "holds"),
    [
        ("global_unique", "web/app.tsx::App", False),
        ("global_unique", "web/App.svelte::App", False),
        ("global_unique", "web/util.JS", False),
        ("global_unique", "lib/site.rb::Site::read", True),
        ("global_unique", "src/redis.c::main", True),
        # Only that one kind is mostly wrong; an unknown origin is not.
        ("receiver_global", "web/App.svelte::App", True),
        ("import_scoped", "web/app.tsx::App", True),
        (None, "web/app.tsx::App", True),
    ],
)
def test_a_claim_rests_on_every_link_but_the_kind_mostly_wrong(origin, caller, holds):
    assert supports_claim(origin, caller) is holds


def test_a_reader_marks_every_guess_and_nothing_else() -> None:
    origins = RESOLUTION_ORIGIN_VALUES | RETIRED_GUESSES
    assert {o for o in origins if is_guess(o, "app/job.py::run")} == GUESSED_ORIGINS
    assert not is_guess(None, "app/job.py")
    # The caller's language decides, from a path or a symbol id.
    assert is_guess("receiver_typed_global", "app/Job.java::Job::run")
    assert not is_guess("receiver_typed_global", "Sources/Job.swift::Job::run")
    assert not is_guess("receiver_typed_global", "Sources/Job.swift")

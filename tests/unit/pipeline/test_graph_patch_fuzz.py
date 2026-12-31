"""An updated graph equals a full build, in every language, through edits that move other files.

The patch replay on real commits proves little: ordinary commits rarely change
how an unedited file resolves. These edits do (``tests/unit/_graph_edits.py``),
alone and then in random combinations on top of each other's patched graphs.
"""

from __future__ import annotations

import random
from datetime import UTC, datetime
from pathlib import Path

import pytest

from repowise.core.ingestion import ASTParser
from repowise.core.ingestion.models import FileInfo
from repowise.core.pipeline.incremental.resolution_cache import cpp_facts, field_types
from repowise.core.pipeline.incremental.surface import (
    SURFACE_PATCH_LANGUAGES,
    surface_fingerprint,
)
from tests.unit._graph_edits import KINDS, LANGUAGES, render
from tests.unit._graph_parity import PatchedRepo, parse_in_process

_WALK_STEPS = 6

#: Edits no patch absorbs: those that move what a C or C++ include reaches, or which
#: files make up a Rust crate.
_REBUILT = {
    "c": {"imports", "move_file"},
    "cpp": {"imports", "move_file"},
    "rust": {"add_file", "remove_file", "move_file"},
}

#: Declaration changes the planner does not see, because no resolver reads them
#: across files. One that starts to must also make the planner see it.
_UNREAD = {
    "c": {"return_type", "initialiser"},
    # A field of a class in a component's script types no receiver.
    "svelte": {"field_type"},
    "astro": {"field_type"},
}

#: Languages whose engine reads what a function without a written return gives back
#: from its body, for every file that calls it.
_TYPED_FROM_BODIES = {
    "cpp": {"body"},
    "kotlin": {"body"},
    "php": {"body"},
    "python": {"body"},
    "typescript": {"body"},
    "javascript": {"body"},
}


@pytest.fixture(autouse=True)
def _no_parse_pool(monkeypatch: pytest.MonkeyPatch) -> None:
    parse_in_process(monkeypatch)


def _update(repo: PatchedRepo, name: str, active: set[str]) -> tuple[bool, list[str], set[str]]:
    """Update *repo* to the *active* edits: ``(patched, differences, files moved)``."""
    plan, wrong, moved = repo.update(render(LANGUAGES[name], active))
    where = f"{name} {'patched' if plan.eligible else plan.reason} {sorted(active)} scope={list(plan.scope)}"
    return plan.eligible, [f"{where}: {line}" for line in wrong], moved


@pytest.mark.parametrize("name", LANGUAGES)
def test_every_kind_of_edit_updates_to_the_full_graph(name: str, tmp_path: Path) -> None:
    repo = PatchedRepo(tmp_path, LANGUAGES[name].files)
    wrong: list[str] = []
    rebuilt, reaching = [], []
    for edit in LANGUAGES[name].edits:
        patched, found, moved = _update(repo, name, {edit.kind})
        wrong += found
        rebuilt += [] if patched else [edit.kind]
        reaching += [edit.kind] if moved else []
        repo.rewind()
    assert not wrong, "\n".join(wrong)
    # An edit that moves no other file would pass whatever the planner did.
    assert len(reaching) >= 4, reaching
    # A patch that refuses everything it can handle would pass too.
    if name in SURFACE_PATCH_LANGUAGES:
        assert set(rebuilt) <= _REBUILT.get(name, set())


@pytest.mark.parametrize("name", LANGUAGES)
def test_random_edits_on_top_of_each_other_update_to_the_full_graph(
    name: str, tmp_path: Path
) -> None:
    rnd = random.Random(name)
    kinds = [edit.kind for edit in LANGUAGES[name].edits]
    repo = PatchedRepo(tmp_path, LANGUAGES[name].files)
    active: set[str] = set()
    for _ in range(_WALK_STEPS):
        active ^= set(rnd.sample(kinds, rnd.randint(1, 3)))
        _, wrong, _ = _update(repo, name, active)
        assert not wrong, "\n".join(wrong)


@pytest.mark.parametrize("name", LANGUAGES)
def test_every_language_has_every_kind_of_edit(name: str) -> None:
    language = LANGUAGES[name]
    kinds = [edit.kind for edit in language.edits]
    assert sorted([*kinds, *language.without]) == sorted(KINDS)


def _seen_by_others(language: str, path: str, text: str) -> tuple:
    """What the planner compares of one file to tell whether others may resolve differently."""
    source = text.encode()
    info = FileInfo(
        path=path,
        abs_path=path,
        language=language,
        size_bytes=len(source),
        git_hash="",
        last_modified=datetime.now(UTC),
        is_test=False,
        is_config=False,
        is_api_contract=False,
        is_entry_point=False,
    )
    parsed = ASTParser().parse_file(info, source)
    return surface_fingerprint(parsed), field_types(parsed, source), cpp_facts(parsed, source)


@pytest.mark.parametrize("name", LANGUAGES)
def test_a_changed_declaration_is_seen_and_a_body_is_not(name: str) -> None:
    language = LANGUAGES[name]
    edited = {edit.kind: edit.swap[0][0] for edit in language.edits if edit.swap}
    unseen = {
        kind
        for kind, path in edited.items()
        if _seen_by_others(name, path, language.files[path])
        == _seen_by_others(name, path, render(language, {kind})[path])
    }
    assert unseen == ({"body"} | _UNREAD.get(name, set())) - _TYPED_FROM_BODIES.get(name, set())


@pytest.mark.parametrize(
    ("old", "new", "seen"),
    [
        ("return 1;", "return 1 + 1;", False),
        ("return 1;", "\n\n    return 1;", False),
        ("int n)", "int n = 0)", True),
        ("where T : A", "where T : B", True),
        ("implicit operator A", "implicit operator B", True),
    ],
)
def test_a_csharp_declaration_other_files_type_calls_from_is_seen(
    old: str, new: str, seen: bool
) -> None:
    source = (
        "class A { }\nclass B : A { }\nclass Box<T> where T : A {\n"
        "  public int Size(int n) { return 1; }\n"
        "  public static implicit operator A(Box<T> b) => null;\n}\n"
    )
    assert old in source
    before = _seen_by_others("csharp", "A.cs", source)
    after = _seen_by_others("csharp", "A.cs", source.replace(old, new))
    assert (before != after) is seen

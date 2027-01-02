"""An update keeps the stored dead-code findings when nothing it changed can move them."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from repowise.cli.commands.update_cmd import command


@pytest.fixture(autouse=True)
def _last_index(monkeypatch) -> dict[str, bytes]:
    """What each file held at the last index."""
    stored: dict[str, bytes] = {}
    monkeypatch.setattr(
        "repowise.core.analysis.change_health.sources.read_blobs",
        lambda _root, specs: {
            (rev, path): stored[name]
            for rev, path in specs
            if (name := path.removeprefix("./")) in stored
        },
    )
    return stored


@pytest.fixture(autouse=True)
def _judged(monkeypatch) -> set[bytes]:
    """The names the stored findings are about."""
    names: set[bytes] = set()
    monkeypatch.setattr(command, "_names_judged_dead", lambda _run: names)
    return names


def _run(tmp_path, *paths: str, **overrides) -> SimpleNamespace:
    fields = {
        "repo_path": tmp_path,
        "base_ref": "abc",
        "analyzer_changed": False,
        "extraction_changed": False,
        "coverage_unread": False,
        "renderer_changed": False,
        "wiki_rebuild": False,
        "history_stale": False,
        "refresh_git": False,
        "config": SimpleNamespace(changed=False),
        "file_diffs": [SimpleNamespace(path=p, old_path=None) for p in paths],
        "repair_only": frozenset(),
        "affected": SimpleNamespace(regenerate=[]),
        "stale_deterministic_ids": set(),
        "docs_base_lost": False,
        "graph_builder": None,
        "index_only": False,
        "source_map": {"src/a.py": b""},
        "state": {"docs_mode": "deterministic"},
    }
    return SimpleNamespace(**{**fields, **overrides})


def test_prose_only_change_keeps_stored_findings(tmp_path) -> None:
    assert command._dead_code_unchanged(_run(tmp_path, "README.md", "docs/guide.adoc"))


@pytest.mark.parametrize(
    ("before", "after", "stands"),
    [
        (b"See src/a.py now.", b"Read src/a.py first.", True),
        (b"See src/a.py.", b"See src/b.py.", False),
        (b"Plain words", b"See a.py", False),
        (b"See a.py", None, False),
        (b"Plain words", None, True),
        (None, b"See a.py", False),
        (b"See ./a.py", b"See ./a.py.", False),
    ],
)
def test_prose_that_names_other_files_reruns(tmp_path, _last_index, before, after, stands) -> None:
    if before is not None:
        _last_index["README.md"] = before
    texts = {"src/a.py": b""} | ({} if after is None else {"README.md": after})
    assert command._dead_code_unchanged(_run(tmp_path, "README.md", source_map=texts)) is stands


def test_prose_that_moved_reruns_when_it_names_a_file(tmp_path, _last_index) -> None:
    moved = [SimpleNamespace(path="docs/guide.md", old_path="guide.md")]
    for text, stands in ((b"Plain words", True), (b"See ./a.py", False)):
        _last_index["guide.md"] = text
        run = _run(tmp_path, file_diffs=moved, source_map={"docs/guide.md": text})
        assert command._dead_code_unchanged(run) is stands


@pytest.mark.parametrize(
    ("before", "after", "stands"),
    [
        (b"Plain words", b"Call `old_total` first", False),
        (b"Call `old_total` first", b"Plain words", False),
        (b"Call `old_total` first", b"First call old_total", True),
        (b"Plain words", b"Call `other_total` first", True),
        (b"Plain words", b"Call `old_total_2` first", True),
        (b"Call `old_total` first", None, False),
    ],
)
def test_prose_that_names_a_judged_symbol_reruns(
    tmp_path, _last_index, _judged, before, after, stands
) -> None:
    _judged.add(b"old_total")
    _last_index["README.md"] = before
    texts = {"src/a.py": b""} | ({} if after is None else {"README.md": after})
    assert command._dead_code_unchanged(_run(tmp_path, "README.md", source_map=texts)) is stands


def test_prose_that_moved_reruns_when_it_names_a_judged_symbol(
    tmp_path, _last_index, _judged
) -> None:
    _judged.add(b"old_total")
    _last_index["guide.md"] = text = b"Call `old_total` first"
    moved = [SimpleNamespace(path="docs/guide.md", old_path="guide.md")]
    run = _run(tmp_path, file_diffs=moved, source_map={"docs/guide.md": text})
    assert not command._dead_code_unchanged(run)


def test_prose_reruns_when_the_findings_cannot_be_read(tmp_path, _last_index, monkeypatch) -> None:
    monkeypatch.setattr(command, "_names_judged_dead", lambda _run: None)
    assert not command._dead_code_unchanged(
        _run(tmp_path, "README.md", source_map={"README.md": b"Plain words"})
    )


def test_prose_reruns_when_the_last_index_cannot_be_read(tmp_path) -> None:
    assert not command._dead_code_unchanged(_run(tmp_path, "README.md", base_ref=None))


def test_a_page_of_a_csharp_repository_reruns(tmp_path) -> None:
    run = _run(tmp_path, "README.md", source_map={"src/A.cs": b""})
    assert not command._dead_code_unchanged(run)


def test_no_change_keeps_stored_findings(tmp_path) -> None:
    assert command._dead_code_unchanged(_run(tmp_path))


@pytest.mark.parametrize(
    "overrides",
    [
        {"analyzer_changed": True},
        {"history_stale": True},
        {"refresh_git": True},
        {"wiki_rebuild": True},
        {"config": SimpleNamespace(changed=True)},
        {"affected": SimpleNamespace(regenerate=["src/a.py"])},
        {"stale_deterministic_ids": {"flow_page:x"}},
    ],
)
def test_anything_that_reads_or_moves_findings_reruns(tmp_path, overrides) -> None:
    assert not command._dead_code_unchanged(_run(tmp_path, "README.md", **overrides))


def test_code_or_manifest_change_reruns(tmp_path) -> None:
    assert not command._dead_code_unchanged(_run(tmp_path, "README.md", "src/a.py"))
    assert not command._dead_code_unchanged(_run(tmp_path, "requirements.txt"))
    assert not command._dead_code_unchanged(_run(tmp_path, "package.json"))


@pytest.mark.parametrize("path", ["docs/page.mdx", "docs/api.rst"])
def test_prose_that_names_code_reruns(tmp_path, path) -> None:
    assert not command._dead_code_unchanged(_run(tmp_path, path))


def test_rename_from_code_reruns(tmp_path) -> None:
    run = _run(tmp_path)
    run.file_diffs = [SimpleNamespace(path="notes.md", old_path="src/notes.py")]
    assert not command._dead_code_unchanged(run)


def test_index_only_model_wiki_renders_nothing(tmp_path) -> None:
    run = _run(
        tmp_path,
        "README.md",
        index_only=True,
        state={"docs_mode": "llm"},
        affected=SimpleNamespace(regenerate=["src/a.py"]),
    )
    assert command._dead_code_unchanged(run)
    run.file_diffs = [SimpleNamespace(path="src/a.py", old_path=None)]
    assert not command._dead_code_unchanged(run)


@pytest.mark.parametrize(("path", "stands"), [("docs/guide.adoc", False), ("README.md", True)])
def test_an_include_loads_a_file_only_at_the_start_of_an_asciidoc_line(
    tmp_path, _last_index, path, stands
) -> None:
    texts = [b"include::../src/a.py[]", b"Example include::../src/a.py[]"]
    for before, after in (texts, texts[::-1]):
        _last_index[path] = before
        run = _run(tmp_path, path, source_map={"src/a.py": b"", path: after})
        assert command._dead_code_unchanged(run) is stands


def test_a_salesforce_metadata_record_is_no_document(tmp_path) -> None:
    record = "force-app/main/default/customMetadata/Settings.Default.md"
    assert not command._dead_code_unchanged(_run(tmp_path, record))

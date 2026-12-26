"""A file name git would print quoted keeps its history."""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys

import pytest

from repowise.core.ingestion.git_indexer import GitIndexer


@pytest.fixture
def repo(tmp_path):
    def git(*args: str) -> None:
        identity = ("-c", "user.name=Alice", "-c", "user.email=alice@example.com")
        subprocess.run(["git", *identity, *args], cwd=tmp_path, check=True, capture_output=True)

    git("init", "-q")
    for i in range(3):
        (tmp_path / "café.py").write_text(f"x = {i}\n", encoding="utf-8")
        (tmp_path / "util.py").write_text(f"y = {i}\n", encoding="utf-8")
        git("add", "-A")
        git("commit", "-q", "-m", f"fix: rev {i}")
    return tmp_path


def _partners(row: dict) -> list[str]:
    return [p["file_path"] for p in json.loads(row["co_change_partners_json"])]


def test_a_full_index_reads_the_name_as_it_is(repo):
    _, rows = asyncio.run(GitIndexer(str(repo)).index_repo("r"))
    by_path = {row["file_path"]: row for row in rows}
    assert set(by_path) == {"café.py", "util.py"}
    assert by_path["café.py"]["commit_count_total"] == 3
    assert by_path["café.py"]["prior_defect_count"] == by_path["util.py"]["prior_defect_count"]
    assert _partners(by_path["café.py"]) == ["util.py"]
    assert _partners(by_path["util.py"]) == ["café.py"]


def test_an_incremental_update_reads_the_name_as_it_is(repo):
    rows = asyncio.run(
        GitIndexer(str(repo)).index_changed_files(["café.py"], all_files={"café.py", "util.py"})
    )
    (row,) = [r for r in rows if r["file_path"] == "café.py"]
    assert row["commit_count_total"] == 3
    assert _partners(row) == ["util.py"]


@pytest.mark.parametrize("separator", ["\u2028", "\x85"])
def test_a_name_with_a_unicode_line_separator_stays_whole(repo, separator):
    identity = ("-c", "user.name=Alice", "-c", "user.email=alice@example.com")
    name = f"a{separator}b.py"
    subprocess.run(["git", "mv", "café.py", name], cwd=repo, check=True)
    subprocess.run(["git", *identity, "commit", "-q", "-m", "move"], cwd=repo, check=True)
    for i in range(3):
        (repo / name).write_text(f"x = -{i}\n", encoding="utf-8")
        (repo / "util.py").write_text(f"y = -{i}\n", encoding="utf-8")
        subprocess.run(["git", *identity, "commit", "-qam", f"rev {i}"], cwd=repo, check=True)
    _, rows = asyncio.run(GitIndexer(str(repo)).index_repo("r"))
    by_path = {row["file_path"]: row for row in rows}
    assert set(by_path) == {name, "util.py"}
    assert by_path[name]["commit_count_total"] >= 3
    assert _partners(by_path[name]) == ["util.py"]
    assert _partners(by_path["util.py"]) == [name]


@pytest.mark.skipif(sys.platform != "linux", reason="other systems refuse such a name")
def test_a_name_that_is_not_utf8_gets_no_row(repo):
    with open(os.path.join(os.fsencode(repo), b"caf\xe9.py"), "w") as f:
        f.write("z = 1\n")
    identity = ("-c", "user.name=Alice", "-c", "user.email=alice@example.com")
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True)
    subprocess.run(["git", *identity, "commit", "-q", "-m", "add"], cwd=repo, check=True)
    _, rows = asyncio.run(GitIndexer(str(repo)).index_repo("r"))
    assert {row["file_path"] for row in rows} == {"café.py", "util.py"}
    json.dumps(rows, default=str, ensure_ascii=False).encode("utf-8")

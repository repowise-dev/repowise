from __future__ import annotations

import asyncio
import datetime
import re
from pathlib import Path
from typing import Any

import pytest
from click.testing import CliRunner

from repowise.cli.commands.export_cmd import export_command

TITLE = "a <b> c & d"
ESCAPED_TITLE = "a &lt;b&gt; c &amp; d"

TABLE_CONTENT = "| Name | Kind |\n| --- | --- |\n| alpha | fn |\n| beta | cls |\n"

COLLISION_PAGES = [
    ("file_page", "a/b.py"),
    ("file_page", "a_b.py"),
    ("file_page", "Foo.py"),
    ("file_page", "foo.py"),
    ("file_page", "x"),
    ("module_page", "x"),
    ("file_page", "x-2"),
]


def _row(
    repo_id: str,
    page_type: str,
    target_path: str,
    title: str,
    content: str,
    stamp: datetime.datetime,
) -> dict[str, Any]:
    return {
        "created_at": stamp,
        "updated_at": stamp,
        "id": f"{page_type}:{target_path}",
        "repository_id": repo_id,
        "page_type": page_type,
        "title": title,
        "content": content,
        "summary": "",
        "target_path": target_path,
        "source_hash": "",
        "model_name": "mock",
        "provider_name": "mock",
        "freshness_status": "fresh",
        "input_tokens": 1,
        "output_tokens": 2,
    }


async def _build_repo(tmp_path: Path, pages: list[tuple[str, str, str, str]]) -> Path:
    import git as gitpython
    from sqlalchemy import insert

    from repowise.core.persistence import (
        create_engine,
        create_session_factory,
        get_session,
    )
    from repowise.core.persistence.crud import upsert_repository
    from repowise.core.persistence.database import init_db
    from repowise.core.persistence.models import Page

    repo_path = (tmp_path / "repo").resolve()
    repo_path.mkdir()
    gitpython.Repo.init(repo_path)
    repowise_dir = repo_path / ".repowise"
    repowise_dir.mkdir()

    engine = create_engine(f"sqlite+aiosqlite:///{repowise_dir / 'wiki.db'}")
    await init_db(engine)
    sf = create_session_factory(engine)
    async with get_session(sf) as session:
        repo = await upsert_repository(
            session, name="repo", local_path=str(repo_path), url="https://example.test/repo"
        )
        base = datetime.datetime(2026, 1, 1, tzinfo=datetime.UTC)
        await session.execute(
            insert(Page),
            [
                _row(repo.id, page_type, target, title, content, base)
                for page_type, target, title, content in pages
            ],
        )
        await session.commit()
    await engine.dispose()
    return repo_path


async def _restamp(repo_path: Path, stamp: datetime.datetime) -> None:
    from sqlalchemy import update

    from repowise.core.persistence import (
        create_engine,
        create_session_factory,
        get_session,
    )
    from repowise.core.persistence.models import Page

    engine = create_engine(f"sqlite+aiosqlite:///{repo_path / '.repowise' / 'wiki.db'}")
    sf = create_session_factory(engine)
    async with get_session(sf) as session:
        await session.execute(update(Page).values(updated_at=stamp))
        await session.commit()
    await engine.dispose()


def _export(repo_path: Path, out_dir: Path, fmt: str) -> list[Path]:
    result = CliRunner().invoke(
        export_command,
        [str(repo_path), "--format", fmt, "--output", str(out_dir)],
    )
    assert result.exit_code == 0, result.output
    return sorted(p for p in out_dir.iterdir() if p.is_file())


def _read_all(files: list[Path]) -> dict[str, str]:
    return {f.name: f.read_text(encoding="utf-8") for f in files}


@pytest.fixture
def rich_repo(tmp_path: Path) -> Path:
    pages = [
        ("file_page", "special.py", TITLE, "Body of the special page.\n"),
        (
            "file_page",
            "generics.py",
            "File: generics.py",
            "def load() -> Promise<string>: ...\n\nReturns `Promise<string>` always.\n",
        ),
        (
            "file_page",
            "fenced.py",
            "File: fenced.py",
            "Example:\n\n```html\n<script>alert(1)</script>\n```\n",
        ),
        ("file_page", "tabular.py", "File: tabular.py", TABLE_CONTENT),
        (
            "file_page",
            "dup.py",
            "File: dup.py",
            "# File: dup.py\n\nSome text under the repeated heading.\n",
        ),
        ("file_page", "plain.py", "File: plain.py", "Just text.\n"),
    ]
    return asyncio.run(_build_repo(tmp_path, pages))


@pytest.fixture
def html_files(rich_repo: Path, tmp_path: Path) -> dict[str, str]:
    return _read_all(_export(rich_repo, tmp_path / "site", "html"))


def test_raw_title_appears_in_no_file(html_files: dict[str, str]) -> None:
    assert len(html_files) == 6
    for name, text in html_files.items():
        assert TITLE not in text, name


def test_title_is_escaped_in_title_tag_and_h1(html_files: dict[str, str]) -> None:
    text = html_files["special.py.html"]
    assert f"<title>{ESCAPED_TITLE}</title>" in text
    assert f"<h1>{ESCAPED_TITLE}</h1>" in text


def test_generic_return_type_is_escaped(html_files: dict[str, str]) -> None:
    text = html_files["generics.py.html"]
    assert "-&gt; Promise&lt;string&gt;" in text
    assert "<string>" not in text
    assert "</string>" not in text


def test_fenced_script_is_escaped_inside_pre_code(html_files: dict[str, str]) -> None:
    text = html_files["fenced.py.html"]
    match = re.search(r"<pre><code[^>]*>(.*?)</code></pre>", text, re.DOTALL)
    assert match is not None
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in match.group(1)
    for name, body in html_files.items():
        assert "<script" not in body.lower(), name


def test_table_renders_as_table_not_one_pre(html_files: dict[str, str]) -> None:
    text = html_files["tabular.py.html"]
    assert "<table>" in text
    assert "<th>Name</th>" in text
    assert "<td>alpha</td>" in text
    assert "<pre>" not in text


def test_each_file_has_one_style_block_and_csp_meta(html_files: dict[str, str]) -> None:
    for name, text in html_files.items():
        assert text.count("<style>") == 1, name
        assert text.count("</style>") == 1, name
        assert text.count('http-equiv="Content-Security-Policy"') == 1, name


def test_leading_heading_matching_title_is_not_repeated(html_files: dict[str, str]) -> None:
    text = html_files["dup.py.html"]
    assert text.count("<h1") == 1
    assert "<p>Some text under the repeated heading.</p>" in text
    assert "# File: dup.py" not in text


def test_other_pages_have_exactly_one_h1(html_files: dict[str, str]) -> None:
    for name, text in html_files.items():
        assert text.count("<h1") == 1, name


@pytest.mark.parametrize(("fmt", "ext"), [("html", ".html"), ("markdown", ".md")])
def test_colliding_targets_get_unique_case_insensitive_names(
    tmp_path: Path, fmt: str, ext: str
) -> None:
    pages = [(t, p, f"Title {t} {p}", f"Content for {t} {p}.\n") for t, p in COLLISION_PAGES]
    repo_path = asyncio.run(_build_repo(tmp_path, pages))

    files = _export(repo_path, tmp_path / "out", fmt)

    assert len(files) == len(COLLISION_PAGES)
    assert len({f.name.casefold() for f in files}) == len(COLLISION_PAGES)
    assert all(f.suffix == ext for f in files)
    names = {f.name for f in files}
    assert f"x-2{ext}" in names
    real = (tmp_path / "out" / f"x-2{ext}").read_text(encoding="utf-8")
    assert "Content for file_page x-2." in real
    contents = {f.name: f.read_text(encoding="utf-8") for f in files}
    for t, p in COLLISION_PAGES:
        assert sum(f"Content for {t} {p}." in text for text in contents.values()) == 1, (t, p)


@pytest.mark.parametrize(("fmt", "ext"), [("html", ".html"), ("markdown", ".md")])
def test_suffix_goes_before_extension(tmp_path: Path, fmt: str, ext: str) -> None:
    pages = [
        ("file_page", "a/b.py", "A", "one\n"),
        ("file_page", "a_b.py", "B", "two\n"),
    ]
    repo_path = asyncio.run(_build_repo(tmp_path, pages))

    files = _export(repo_path, tmp_path / "out", fmt)

    assert sorted(f.name for f in files) == [f"a_b.py-2{ext}", f"a_b.py{ext}"]


@pytest.mark.parametrize(("fmt", "ext"), [("html", ".html"), ("markdown", ".md")])
def test_name_mapping_is_stable_across_updated_at_changes(
    tmp_path: Path, fmt: str, ext: str
) -> None:
    pages = [(t, p, f"Title {t} {p}", f"Content for {t} {p}.\n") for t, p in COLLISION_PAGES]
    repo_path = asyncio.run(_build_repo(tmp_path, pages))

    def mapping(out_dir: Path) -> dict[str, str]:
        result: dict[str, str] = {}
        for f in _export(repo_path, out_dir, fmt):
            text = f.read_text(encoding="utf-8")
            marker = re.search(r"Content for (\S+ \S+)\.", text)
            assert marker is not None
            result[marker.group(1)] = f.name
        return result

    first = mapping(tmp_path / "first")
    later = datetime.datetime(2027, 6, 1, tzinfo=datetime.UTC)
    asyncio.run(_restamp(repo_path, later))
    second = mapping(tmp_path / "second")

    assert len(first) == len(COLLISION_PAGES)
    assert first == second


def test_summary_reports_pages_and_files(tmp_path: Path) -> None:
    pages = [
        ("file_page", "a/b.py", "A", "one\n"),
        ("file_page", "a_b.py", "B", "two\n"),
    ]
    repo_path = asyncio.run(_build_repo(tmp_path, pages))

    result = CliRunner().invoke(
        export_command,
        [str(repo_path), "--format", "html", "--output", str(tmp_path / "out")],
    )

    assert result.exit_code == 0, result.output
    assert "Exported 2 pages to 2 files in" in result.output
